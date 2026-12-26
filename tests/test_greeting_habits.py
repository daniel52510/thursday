"""Her greeting habits (2026-12-24): two questions back to back (voice_ws._QuestionGate) and the same nightly topic
in every greeting (mind.thoughts_note, mind.similar_topic)."""
import json
from datetime import datetime

import pytest

import mind
import voice_ws


def _say(text, step=7):
    gate = voice_ws._QuestionGate()
    return "".join(gate.feed(text[i:i + step]) for i in range(0, len(text), step)) + gate.flush()


def test_a_generic_check_in_gives_way_to_the_real_question():
    assert _say("Hey! I'm doing alright. How are you doing? Did you make your flight?") == \
        "Hey! I'm doing alright. Did you make your flight?"
    assert _say("Hey! How's it going?") == "Hey! How's it going?"                      # on its own: it stays
    assert _say("How's it going? I've been thinking about you.") == "How's it going? I've been thinking about you."
    assert _say("Did you eat? How are you doing?") == "Did you eat? How are you doing?"  # a real one first: both stay


def test_what_she_already_shared_is_marked(tmp_path, monkeypatch):
    path = tmp_path / "thoughts.json"
    path.write_text(json.dumps([{"topic": "mechanical clockwork escapements", "day": "2026-12-24", "thought": "Springs!"},
                                {"topic": "deep-sea bioluminescence", "day": "2026-12-23", "thought": "Glowing squid."}]))
    monkeypatch.setattr(mind, "THOUGHTS_PATH", str(path))

    class DB:
        def recent_assistant_messages(self, user_id, exclude, limit):
            return [{"content": "I was thinking about those clockwork escapements again."}]
    note = mind.thoughts_note(DB(), now=datetime(2026, 12, 24, 9))
    assert "Already shared with him: mechanical clockwork escapements" in note
    assert "bioluminescence (2026-12-23)" in note.split("Already shared")[0]


def test_a_near_repeat_topic_counts_as_the_same():
    assert mind.similar_topic("mechanical clockwork complexity", "mechanical clockwork escapements")
    assert not mind.similar_topic("radiohead discography", "deep-sea bioluminescence")


# ---------- clocks again (2026-12-26): "clock mechanics" passed the word check, and nothing ever left her mind ----------
CLOCKS = {"topic": "mechanical clockwork escapements", "day": "2026-12-24",
          "thought": "A tiny anchor lets the gears escape one tooth at a time. Without it the spring would unwind in seconds."}
NOON = datetime(2026, 12, 26, 12)


class Said:
    def __init__(self, *lines):
        self.lines = lines

    def recent_assistant_messages(self, user_id, exclude, limit):
        return [{"content": x} for x in self.lines]


@pytest.fixture
def brain(tmp_path, monkeypatch):
    monkeypatch.setattr(mind, "THOUGHTS_PATH", str(tmp_path / "thoughts.json"))
    monkeypatch.setattr(mind, "JOURNAL_PATH", str(tmp_path / "journal.json"))
    monkeypatch.setattr(mind, "_day_transcripts", lambda *a: "")
    import agent_stream
    monkeypatch.setattr(agent_stream, "_system_prompt", lambda user: "")
    return tmp_path


def _thoughts(brain, *items):
    (brain / "thoughts.json").write_text(json.dumps(items))


@pytest.mark.parametrize("topic", ["clock mechanics", "how clocks work", "pendulum clocks", "clockwork automata"])
def test_clocks_by_any_name_are_the_same_topic(topic):
    assert mind.similar_topic("mechanical clockwork escapements", topic)


@pytest.mark.parametrize("topic", ["quantum mechanics", "history of jazz", "start of the universe", "whale song"])
def test_other_topics_stay_open(topic):
    assert not mind.similar_topic("mechanical clockwork escapements", topic) and not mind.similar_topic("dying stars", topic)


def test_a_topic_in_other_words_is_refused_and_she_picks_again(brain, monkeypatch):
    _thoughts(brain, {**CLOCKS, "day": "2026-12-20"})
    asked = []

    def model(system, prompt):
        asked.append((system, prompt))
        if system == mind.SAME_SUBJECT:
            return {"same_as": 1 if "watch" in prompt.split("New topic:")[1] else 0}
        if "Pick one or two" in system:
            return {"picks": [{"topic": "whale song" if "Not tonight" in prompt else "watch movements", "query": "q"}]}
        return {"thought": "Whales pass songs across an ocean.", "source": "https://example.org"}
    monkeypatch.setattr(mind, "_ask_json", model)
    import tools
    monkeypatch.setattr(tools, "web_search", lambda args: tools.ToolResult(ok=True, tool_name="web_search", data={"results": [{"title": "x"}]}))
    assert [t["topic"] for t in mind.wonder(None, {"id": "owner"}, datetime(2026, 12, 26, 4))] == ["whale song"]
    assert any("watch movements (you know it already: mechanical clockwork escapements)" in p for _, p in asked)
    assert [t["topic"] for t in mind.load_thoughts()] == ["whale song", CLOCKS["topic"]]


def test_a_night_with_only_old_topics_ends(brain, monkeypatch):
    _thoughts(brain, {**CLOCKS, "day": "2026-12-20"})
    asked = []
    monkeypatch.setattr(mind, "_ask_json", lambda s, p: asked.append(p) or {"picks": [{"topic": "clock mechanics", "query": "q"}]})
    assert mind.wonder(None, {"id": "owner"}, datetime(2026, 12, 26, 4)) == [] and len(asked) == mind.WONDER_TRIES


def test_when_the_comparison_fails_the_words_still_count(monkeypatch):
    def broken(system, prompt):
        raise ValueError("no model")
    monkeypatch.setattr(mind, "_ask_json", broken)
    assert mind.repeat_of("clock mechanics", "q", [CLOCKS["topic"]]) == CLOCKS["topic"]
    assert mind.repeat_of("whale song", "q", [CLOCKS["topic"]]) is None
    monkeypatch.setattr(mind, "_ask_json", lambda s, p: {"same_as": 9})
    assert mind.repeat_of("whale song", "q", [CLOCKS["topic"]]) is None


def test_told_in_other_words_counts_and_is_kept(brain):
    _thoughts(brain, CLOCKS)
    note = mind.thoughts_note(Said("There's this little anchor that lets the gears go one tooth at a time, or the spring just unwinds."), now=NOON)
    assert "tiny anchor" not in note and "Already shared with him: mechanical clockwork escapements" in note
    assert mind.load_thoughts()[0]["shared"] is True
    import proactive
    assert proactive.share_pick(None, NOON) is None  # nor starts a conversation with it


@pytest.mark.parametrize("line", ["It's nine o'clock, and your alarm is set for seven.", "Something about today made me think of you, honestly.",
                                  "Spring training starts in February.", "Your chicken needs ten more minutes. I'll time it."])
def test_ordinary_talk_isnt_telling_it(brain, line):
    _thoughts(brain, CLOCKS)
    assert "tiny anchor" in mind.thoughts_note(Said(line), now=NOON)


def test_a_topic_leaves_her_mind_after_three_days(brain):
    _thoughts(brain, CLOCKS)
    assert "tiny anchor" in mind.thoughts_note(now=NOON)
    assert mind.thoughts_note(now=datetime(2026, 12, 27, 9)) == ""


def test_her_journal_doesnt_carry_it_on(brain, monkeypatch):
    _thoughts(brain, {**CLOCKS, "shared": True})
    (brain / "journal.json").write_text(json.dumps([{
        "day": "2026-12-25", "entry": "He laughed at dinner. I keep thinking about clockwork. I felt close to him.", "mood": "warm",
        "tell_him": "Clocks are braver than they look.", "told": False}]))
    note = mind.journal_note()
    assert "He laughed at dinner. I felt close to him." in note and "lock" not in note
    seen = []
    monkeypatch.setattr(mind, "_ask_json", lambda s, p: seen.append(p) or {"entry": "A quiet night."})
    assert mind.write_journal(None, {"id": "owner"}, datetime(2026, 12, 26, 4))
    assert "leave them be tonight: mechanical clockwork escapements" in seen[0] and "keep thinking" not in seen[0] and "anchor" not in seen[0]
    import proactive
    assert proactive.share_pick(None, datetime(2026, 12, 26, 12)) is None
