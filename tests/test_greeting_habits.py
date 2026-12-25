"""Her greeting habits (2026-12-24): two questions back to back (voice_ws._QuestionGate) and the same nightly topic
in every greeting (mind.thoughts_note, mind.similar_topic)."""
import json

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
    note = mind.thoughts_note(DB())
    assert "Already shared with him: mechanical clockwork escapements" in note
    assert "bioluminescence (2026-12-23)" in note.split("Already shared")[0]


def test_a_near_repeat_topic_counts_as_the_same():
    assert mind.similar_topic("mechanical clockwork complexity", "mechanical clockwork escapements")
    assert not mind.similar_topic("radiohead discography", "deep-sea bioluminescence")
