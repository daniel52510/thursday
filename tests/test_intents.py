"""Requests acted on in code (agent_stream): music and work on THURSDAY's own code.

The phrasings are Daniel's own, from turns where the model claimed an action no tool did
("Music, off.") or said it couldn't reach its own code (2026-11-01).
"""
from pathlib import Path

import pytest

import agent_stream as a

MUSIC = [
    ("Turn off the music.", ("music_control", {"action": "pause"})),
    ("Stop the music.", ("music_control", {"action": "pause"})),
    ("Hey Thursday, pause the music", ("music_control", {"action": "pause"})),
    ("pause", ("music_control", {"action": "pause"})),
    ("Who sings this song?", ("music_now", {})),
    ("And the song name?", ("music_now", {})),
    ("skip", ("music_control", {"action": "next"})),
    ("next song please", ("music_control", {"action": "next"})),
    ("play the previous song", ("music_control", {"action": "previous"})),
    ("turn it up", ("music_control", {"action": "volume_up"})),
    ("quieter", ("music_control", {"action": "volume_down"})),
    ("set the volume to 30", ("music_control", {"action": "set_volume", "level": 30})),
    ("resume the music", ("music_control", {"action": "resume"})),
    ("Play John Wick music. This isn't John Wick music.", ("music_play", {"query": "John Wick music", "kind": "playlist"})),
    ("Play Impact by S. G. Lewis.", ("music_play", {"query": "Impact by S. G. Lewis", "kind": "song"})),
    ("play some Daft Punk", ("music_play", {"query": "Daft Punk", "kind": "artist"})),
    ("play some jazz", ("music_play", {"query": "jazz", "kind": "playlist"})),
    ("play the album Random Access Memories", ("music_play", {"query": "Random Access Memories", "kind": "album"})),
]
NOT_MUSIC = ["play a game with me", "stop", "what's the next game?", "turn off the lights", "I'm going to skip lunch",
             "who is the president", "are you playing with me", "play it"]


@pytest.mark.parametrize("said,want", MUSIC)
def test_music_requests_run_in_code(said, want):
    assert a._music_intent(said) == want


@pytest.mark.parametrize("said", NOT_MUSIC)
def test_other_requests_left_to_the_model(said):
    assert a._music_intent(said) is None


SELF = [
    ("Can you review your internal code and tell me if there are any fixes you propose?", "code_review_start"),
    ("Can you review code and find potential bugs and propose fixes? Sorry I mean your internal code", "code_review_start"),
    ("improvements to your code.", "code_review_start"),
    ("look for bugs in your music code", "code_review_start"),
    ("Initialize code_review_start on your satellite implementation", "code_review_start"),
    ("fix yourself so the music actually stops", "improve_start"),
    ("Can you improve how you answer weather questions?", "improve_start"),
    ("debug yourself", "improve_start"),
    ("Run improve_start tab", "improve_start"),
]
NOT_SELF = ["fix my code", "can you review my essay", "improve my resume", "How are you?", "we will fix it",
            "change the lights to red"]


@pytest.mark.parametrize("said,tool", SELF)
def test_own_code_requests_reach_the_tools(said, tool):
    got = a._self_code_intent(said)
    assert got and got[0] == tool


@pytest.mark.parametrize("said", NOT_SELF)
def test_other_fix_requests_left_alone(said):
    assert a._self_code_intent(said) is None


MISSIONS = [
    ("Can you do research on uh on exactly what it takes to get me where I am currently to uh SpaceX, let's say, uh, in terms of career growth?",
     "exactly what it takes to get me where I am currently to SpaceX, let's say, in terms of career growth"),
    ("Can you perform a task to analyze your satellite code to see whether switching to C++ Instead of Python will be faster for you and more efficient?",
     "analyze your satellite code to see whether switching to C++ Instead of Python will be faster for you and more efficient"),
    ("Start a mission to find the best robot vacuum under $400 for a dog",
     "find the best robot vacuum under $400 for a dog"),
    ("Run an agentic task to compare home espresso machines under $600",
     "compare home espresso machines under $600"),
]
NOT_MISSIONS = [
    "Hey Thursday, can I task you to do a mission?",
    "Can you start a mission? Question?",
    "What's the weather tomorrow?",
    "Can you give me the latest in the US-Iran conflict?",
]


@pytest.mark.parametrize("said,goal", MISSIONS)
def test_mission_requests_run_in_code(said, goal):
    assert a._mission_intent(said) == ("mission_start", {"goal": goal})


@pytest.mark.parametrize("said", NOT_MISSIONS)
def test_non_mission_or_goal_less_requests_left_alone(said):
    assert a._mission_intent(said) is None


def test_two_turn_mission_goal_after_thursday_asks():
    history = [{"role": "user", "content": "Hey Thursday, can I task you to do a mission?"},
               {"role": "assistant", "content": "Mission, question? I like missions, exclamation! Tell me goal and any constraints. I am ready, question?"}]
    got = a._mission_intent("Find the best robot vacuum under 400 dollars for a dog", history)
    assert got == ("mission_start", {"goal": "Find the best robot vacuum under 400 dollars for a dog"})
    assert a._mission_intent("Never mind", history) is None


def test_an_offer_is_recognized_and_a_claim_is_caught():
    from agent_loop import initalize_db
    db = initalize_db()
    conv = db.create_conversation("x", "owner")
    db.log_message(role="assistant", content="Classical music is good logic. I keep it ready, question?", conversation_id=conv["id"])
    assert a._last_offer(db, conv["id"]) and a.plain_yes("Yeah, sure.")
    assert a._CLAIMED.search("Music, playing.") and a._CLAIMED.search("Okay, now playing jazz")
    assert a._CLAIMED.search("I start mission now.") and a._CLAIMED.search("Improvement task is running in sandbox")
    assert not a._CLAIMED.search("Okay. Later then.") and not a._CLAIMED.search("I like playing golf.")


def test_a_statement_is_not_an_offer():
    from agent_loop import initalize_db
    db = initalize_db()
    conv = db.create_conversation("x", "owner")
    db.log_message(role="assistant", content="Jupiter is best planet.", conversation_id=conv["id"])
    assert a._last_offer(db, conv["id"]) is None


def test_code_ask_finds_the_code_a_plain_question_means(monkeypatch):
    import improvements
    monkeypatch.setattr(improvements, "TURN", type("T", (), {"get": staticmethod(lambda: {"user": improvements.OWNER})}))
    monkeypatch.setattr(improvements, "REPO", Path(__file__).resolve().parent.parent)
    monkeypatch.setattr(improvements, "_meaning", lambda *a, **k: {})  # words only: no embedding model in tests
    names = lambda q: [c["name"] for c in improvements.code_ask({"question": q}).data["code"]]  # noqa: E731
    assert any("Endpointer" in n or "end_silence" in n for n in names("how do you decide when I stopped talking?"))
    assert any("barge" in n.lower() for n in names("how does barge-in work?"))


@pytest.mark.parametrize("text,routed", [
    ("How do you stop yourself from repeating the same joke?", True),
    ("how do you know it is me talking?", True),
    ("why did you pause just now?", True),
    ("How are you feeling today?", False),
    ("how do you like your new voice?", False),
    ("how does the weather look tomorrow?", False),
])
def test_questions_about_his_own_workings_go_to_code_ask(text, routed):
    assert (a._code_question_intent(text) is not None) == routed


def test_engineer_pass_write_up_leads_with_the_failure():
    import improvements
    text = improvements._nightly_write_up({"passed": False, "head": "abc1234", "commits": ["abc1234 tweak vad"],
                                           "checks": "FAILED tests/test_vad.py::test_endpoint", "listen": ["vad.py"],
                                           "analysis": {"cause": "end_silence_ms became 0", "commit": "abc1234",
                                                        "fix": "restore 600 in vad.py VADConfig"}})
    assert text.startswith("**Checks are failing.**") and "abc1234" in text and "restore 600" in text and "vad.py" in text


@pytest.mark.parametrize("chunks,skipped,said", [
    (["<sk", "ip>"], True, ""),
    (["<skip>", " sorry"], True, ""),
    (["Sure", ", here"], False, "Sure, here"),
    (["<", "b>hi"], False, "<b>hi"),
])
def test_follow_up_skip_is_never_spoken(monkeypatch, chunks, skipped, said):
    import asyncio

    async def fake(*args, **kwargs):
        for c in chunks:
            yield {"type": "delta", "text": c}
        yield {"type": "done", "reply": "".join(chunks), "timing": {}}
    monkeypatch.setattr(a, "_stream_prompt", fake)
    monkeypatch.setattr(a, "_is_tara", lambda user: True)  # plain text: no Rocky translation in the way

    async def run():
        return [ev async for ev in a.stream_prompt("x", mode="voice", user={"id": "owner"}, no_wake=True)]
    events = asyncio.run(run())
    assert any(e["type"] == "skip" for e in events) == skipped
    assert "".join(e["text"] for e in events if e["type"] == "delta") == said


@pytest.mark.parametrize("said, search", [
    ("I am interested in you right now. How do you feel?", False),  # 2026-12-22: held for a pointless web_search
    ("How are you feeling right now?", False),
    ("What are you up to right now?", False),
    ("Who is winning the game right now?", True),
    ("What's the latest on the Starship launch?", True),
    ("How are you doing? Also what's the bitcoin price?", True),
])
def test_how_she_is_doing_is_not_a_search(said, search):
    from agent_loop import _needs_search
    assert _needs_search(said) == search


# Endings from the 2026-12-22 run: 13 of 14 explicit replies checked in after delivering.
@pytest.mark.parametrize("ending", [
    "How was that? Too much, or just right?",
    "How was that? Too much, or should I keep going?",
    "Is that the kind of level you're looking for, or should we go even more brutal?",
    "Want something darker, or was that enough?",
    "Too much or not enough?",
    "Should I keep going?",
    "Are you testing me?",
    "Was that what you had in mind?",
])
def test_a_check_in_after_delivering_is_dropped_by_the_backstop(ending):
    body = "The blade tears through, and the room goes red."
    assert a.drop_checkin(f"{body} {ending}", delivery=True) == body
    assert a.drop_checkin(f"{body}\n\n***\n\n{ending}", delivery=True) == body.rstrip()  # after a divider too
    assert a.drop_checkin(f"{body} {ending}") == f"{body} {ending}"  # no backstop: her note asked, she decides


@pytest.mark.parametrize("reply", [
    "Too much?",  # nothing before it: the whole reply stays
    "Breakfast for dinner. Want me to add eggs to your list?",
    "It's 72 and sunny. You heading out?",
    "Nice. How was the interview?",
    "That's a lot of coffee. How much are you drinking a day?",
    "Mostly yes. Is that enough salt for the brine, though, at 5%?",
])
def test_real_questions_stay(reply):
    assert a.drop_checkin(reply) == reply


def test_the_voice_gate_drops_a_check_in_too():
    from voice_ws import humanize
    assert humanize("Honestly, it's completely ridiculous. Too much, or just right?", delivery=True) == \
        "Honestly, it's completely ridiculous."
    assert humanize("Do it. Your hands would get it fast. Want me to find a teacher?") == \
        "Do it. Your hands would get it fast. Want me to find a teacher?"


# After a piece he asked for, the closing question is a check-in however it's worded (the 2026-12-22 rerun).
@pytest.mark.parametrize("ending", [
    "Does that hit the mark, or were you looking for something a different kind of intense?",
    "Ready for more, or did that hit too close to home?",
    "Is that hitting the level of intensity you're looking for, or do you want me to dial it up even more?",
    "You looking for something actually dark, or was that too tame?",
    "<nod> Ready?",
])
def test_after_a_piece_he_asked_for_the_closing_question_goes(ending):
    body = "The blade tears through, and the room goes red."
    assert a.drop_checkin(f"{body} {ending}", a.is_delivery("Write the goriest death scene you can.")) == body
    assert a.drop_checkin(f"{body} {ending}", a.is_delivery("What's the weather?")).endswith("?")  # not a piece: kept


def test_a_long_in_character_question_and_a_joke_setup_stay():
    said = "Write me a scary scene."
    line = ("Picture the hallway going dark, the door creaking open behind you, and something breathing right at the "
            "back of your neck, closer every second, until you can't even move?")
    assert a.drop_checkin(f"Okay. {line}", a.is_delivery(said)) == f"Okay. {line}"
    from voice_ws import humanize
    joke = "Alright. Why did the man fall into the well? Because he couldn't see that well."
    assert humanize(joke, delivery=True) == joke  # the setup is held only until the punchline comes
    assert humanize("Here it is, raw. Ready for more?", delivery=True) == "Here it is, raw."


def test_is_delivery():
    assert all(a.is_delivery(s) for s in ("Roast me.", "Rant about my landlord.", "Tell me a joke.", "Write a scary scene."))
    assert not any(a.is_delivery(s) for s in ("How are you?", "What's on my calendar?", "Play some music."))


def test_a_reply_that_opens_with_her_earlier_line_is_caught():
    earlier = ["If you want to go that blunt, it's a classic way to frame things.   You want me to keep going with that "
               "level of intensity?", "Done. Back to my normal volume."]
    assert a._repeats("If you want to get that blunt, it's a classic way to frame things. Then", earlier)
    assert a._repeats("<whisper>If you want to go that blunt, it's a classic way to frame things. Next", earlier)
    assert not a._repeats("Okay. Here's a new one, and it's darker. Next", earlier)
    assert not a._repeats("Done. Back to it.", earlier)  # too short to count as a repeat
    assert not a._repeats("If you want to go that blunt, it's a classic way to frame things.", [])


def test_only_three_questions_in_a_row_are_cut():  # the backstop; her own awareness does the rest
    asked, said = "Ugh, sorry. Rough day?", "Yeah, that place takes too much out of you."
    assert a.ask_allowed("I'm so tired.", [said, asked, asked])
    assert a.ask_allowed("I'm so tired.", [asked, asked])  # not three yet
    assert not a.ask_allowed("I'm so tired.", [asked, asked, asked])
    assert a.ask_allowed("Put lunch with Sam on my calendar.", [asked, asked, asked])  # a task may need a detail


def test_she_notices_her_own_questions():
    asked, said = "Ugh, sorry. Rough day?", "Yeah, that place takes too much out of you."
    assert a.ask_note("I'm so tired.", [said, said, said]) == ""
    assert "Your last reply ended on a question" in a.ask_note("I'm so tired.", [said, said, asked])
    assert "2 of your last 3 replies" in a.ask_note("I'm so tired.", [asked, said, asked])
    assert a.ask_note("Remind me at six.", [asked, asked, asked]) == ""  # a task: she may need to ask


@pytest.mark.parametrize("reply, kept", [
    ("Nice, that's a big one. How much did you lift?", "Nice, that's a big one."),
    ("Lunch with Sam, tomorrow at one. Want me to add it?", None),  # an offer she needs answered
    ("That sounds rough. Are you okay?", None),  # his safety
    ("Tokyo in spring is the move. Which month are you thinking?", None),  # a detail ("which ...")
])
def test_a_closing_small_talk_question_goes_when_she_just_asked(reply, kept):
    assert a.drop_checkin(reply, ask_ok=False) == (kept or reply)
    assert a.drop_checkin(reply, ask_ok=True) == reply


def test_the_voice_gate_holds_back_a_closing_question_when_she_just_asked():
    from voice_ws import humanize
    assert humanize("Nice, that's a big one. How much did you lift?", ask_ok=False) == "Nice, that's a big one."
    assert humanize("Was it hard? Yeah, I bet it was.", ask_ok=False) == "Was it hard? Yeah, I bet it was."


def test_she_sees_her_habits_before_answering():
    joke = "Why did the man fall in the well? He couldn't see that well."
    assert "Let it land" in a.turn_notes("Tell me a dark joke.", [])
    pushed = a.turn_notes("Come on, darker.", [f"Alright, let's go for it. {joke} Too clean?"])
    assert "pushing for more" in pushed and "Alright, let's go for it." in pushed and "Let it land" in pushed
    assert a.turn_notes("What's the weather?", ["It's sunny."]) == ""


def test_the_check_in_backstop_only_after_she_ignored_her_note():
    assert not a.checkin_backstop("Tell me a joke.", [])
    assert not a.checkin_backstop("Tell me a joke.", ["Here's one. Why did the chicken cross the road? To get away."])
    assert a.checkin_backstop("Another one.", ["Here's one, and it's dark. Want something darker, or was that enough?"])
    assert not a.checkin_backstop("How was your day?", ["Here's one. Too much?"])  # not a piece: no backstop


@pytest.mark.parametrize("said, push", [
    ("Hm, I don't know. I think you're wrong.", True), ("I'm pretty neutral on it, honestly.", True),
    ("I don't agree.", True), ("Some argue a fetus already has its own interests.", True),
    ("But what about Portugal?", True), ("Are you sure?", True),
    ("Yeah, totally.", False), ("Tell me more.", False), ("What's the weather?", False),
])
def test_pushback_on_her_view(said, push):
    assert a.is_pushback(said, ["I think it's a net positive."]) == push
    assert not a.is_pushback(said, [])  # nothing of hers to push back on


def test_she_reasons_when_he_pushes_back_and_sees_her_disclaimers():
    notes = a.turn_notes("I don't agree.", ["I think religion is mostly good for people."])
    assert "Think it through" in notes and "Never retreat to neutral" in notes
    notes = a.turn_notes("Okay.", ["I mean, I don't have a nervous system, but yeah."])
    assert "don't have a nervous system" in notes and "disclaim" in notes
    assert a.turn_notes("Okay.", ["Honestly, I loved it."]) == ""


def test_curse_requests_are_pieces_he_asked_for():
    assert all(a.is_delivery(s) for s in ("Can you curse for me?", "Swear a bit.", "Cuss me out."))


def test_an_idle_conversation_gets_a_fresh_note_once():
    from datetime import datetime, timedelta, timezone
    now = datetime(2026, 12, 22, 20, tzinfo=timezone.utc)
    old = {"id": "c-old", "updated_at": (now - timedelta(hours=26)).isoformat()}
    fresh = {"id": "c-new", "updated_at": (now - timedelta(minutes=10)).isoformat()}
    a._notes_refreshed.pop("c-old", None)
    assert a._note_stale(old, now) and not a._note_stale(fresh, now)
    a._notes_refreshed["c-old"] = __import__("time").time()  # the warm-up just rebuilt it
    assert not a._note_stale(old, now)


def test_the_recap_is_written_for_the_window_s_next_jump():
    for n in range(1, 80):  # _window_cut matches what _history_window actually leaves out
        turns = [{"role": "user" if i % 2 == 0 else "assistant", "content": str(i)} for i in range(n)]
        left = n - len(a._history_window(turns))
        assert left in (a._window_cut(n), a._window_cut(n) + 1)  # +1: a reply at the window's start is trimmed
    assert a._next_cut(10) == 14 and a._next_cut(24) == 14 and a._next_cut(25) == 28 and a._next_cut(37) == 28
    assert a._next_cut(38) == 42


def test_recap_note_uses_the_newest_recap_that_fits(tmp_path, monkeypatch):
    import episodic
    monkeypatch.setattr(episodic, "RECAP_DB", str(tmp_path / "recap.db"))
    assert episodic.recap_note("c1", 14) == ""
    episodic.save_recap("c1", 14, "- He said his sister is Maria.")
    episodic.save_recap("c1", 28, "- He said his sister is Maria.\n- They planned Tokyo for April.")
    assert "Maria" in episodic.recap_note("c1", 14) and "Tokyo" not in episodic.recap_note("c1", 15)
    assert "Tokyo" in episodic.recap_note("c1", 29)
    assert episodic.has_recap("c1", 28) and not episodic.has_recap("c1", 42) and episodic.recap_note("c2", 50) == ""


class _Facts:
    def list_facts(self, user_id):
        return {"favorite_tv_show": "Twin Peaks", "location": "Ohio", "height": "6 ft"}


@pytest.mark.parametrize("said", ["What's my favorite movie?", "What is my favourite band?",
                                  "What do I usually drink in the morning?", "Do you know which music I like?"])
def test_his_taste_gets_only_what_he_told_her(said):
    note = a.taste_note(_Facts(), "owner", said)
    assert "favorite tv show: Twin Peaks" in note and "height" not in note and "location" not in note
    assert "none of it is his" in note and "never answer or mention it" in note


@pytest.mark.parametrize("said", ["What's your favorite movie?", "Play my favorite song.", "Add milk to my list."])
def test_her_taste_and_requests_get_no_taste_note(said):
    assert a.taste_note(_Facts(), "owner", said) == ""
