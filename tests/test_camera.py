"""The camera (2026-12-23): a frame on his turn (Show her), what she saw in words afterwards, and watching (watch.py):
glances only while nobody talks, a text log, and a pause when someone else is in view."""
import asyncio
import time

import pytest

import watch


@pytest.fixture
def log(monkeypatch):
    monkeypatch.setattr(watch, "LOG_PATH", "brain/watch_log.jsonl")


def test_the_log_keeps_changes_only(log):
    now = time.time()
    assert watch.record({"people": 1, "doing": "typing at the desk", "notable": ""}, now) == "seen"
    watch.record({"people": 1, "doing": "typing at the desk", "notable": ""}, now + 60)  # same: not again
    watch.record({"people": 1, "doing": "cooking pasta", "notable": "keys on the counter"}, now + 120)
    assert watch.record({"people": 0, "doing": "empty kitchen", "notable": ""}, now + 180) == "away"
    assert [r["text"] for r in watch._rows(3600)] == ["typing at the desk.", "cooking pasta. keys on the counter.",
                                                      "Nobody in view."]


def test_someone_else_in_view_pauses_and_says_nothing_about_them(log):
    now = time.time()
    assert watch.record({"people": 2, "doing": "two people talking on the couch", "notable": "a woman in red"}, now) == "pause"
    watch.record({"people": 3, "doing": "a party", "notable": ""}, now + 30)
    assert [r["text"] for r in watch._rows(3600)] == ["Someone else was here."]


def test_her_note_is_private_recent_and_not_to_be_recited(log):
    assert watch.watch_note() == ""
    watch.record({"people": 1, "doing": "cooking pasta", "notable": ""}, time.time() - 600)
    watch.record({"people": 1, "doing": "old thing", "notable": ""}, time.time() - 5 * 3600)
    note = watch.watch_note()
    assert "cooking pasta" in note and "old thing" not in note and "never recite" in note


def test_history_replays_what_the_camera_showed_not_the_picture():
    import agent_stream
    turns = agent_stream._conversation_turns([{"role": "user", "content": "What do you think?", "tool_name": None,
                                               "attachments": [{"kind": "camera", "caption": "a blue ceramic mug"}]}],
                                             {"id": "owner"})
    assert turns[0]["content"] == "[His camera showed: a blue ceramic mug]\nWhat do you think?" and "images" not in turns[0]


def test_a_camera_turn_carries_the_frame_and_says_so():
    import agent_stream
    db = agent_stream.initalize_db()
    cid = db.create_conversation("c", "owner")["id"]
    user = {"id": "owner", "display_name": "Daniel", "role": "admin", "username": "daniel"}
    msgs, _ = asyncio.run(agent_stream._turn_messages(db, user, "What's this?", "voice", cid,
                                                      agent_stream.client_context({}), camera="anBlZw=="))
    assert msgs[-1]["images"] == ["anBlZw=="] and "camera is on" in msgs[-1]["content"]
    plain, _ = asyncio.run(agent_stream._turn_messages(db, user, "What's this?", "voice", cid, agent_stream.client_context({})))
    assert "images" not in plain[-1] and "camera is on" not in plain[-1]["content"]


# ---------- the voice session: frames in, glances only when it's quiet ----------
def _session():
    import voice_ws
    s = voice_ws.Session.__new__(voice_ws.Session)
    s.user, s.state, s._cam_on, s._watching = {"id": "owner"}, "idle", True, True
    s._frame, s._glance, s._glanced_at, s._watch_paused_until, s._watch_paused = None, None, 0.0, 0.0, False
    s._considered_at = time.monotonic()  # speaking up is weighed elsewhere: not in these tests
    s.sent = []

    class WS:
        async def send_json(self, ev):
            s.sent.append(ev)
    s.ws = WS()
    return s


def test_glances_wait_while_anyone_is_talking(monkeypatch):
    import voice_ws
    s, busy = _session(), _session()
    busy.state = "speaking"
    looked = []
    monkeypatch.setattr(voice_ws, "SESSIONS", {s, busy})

    async def go():
        monkeypatch.setattr(s, "_look", lambda jpeg: asyncio.sleep(0, looked.append(jpeg)))
        s._maybe_glance("f1")
        busy.state = "idle"
        s._maybe_glance("f2")
        s._maybe_glance("f3")  # too soon after f2
        await asyncio.sleep(0)
    asyncio.run(go())
    assert looked == ["f2"]


def test_someone_else_in_view_tells_the_page_once(monkeypatch, log):
    s = _session()
    monkeypatch.setattr(watch, "glance", lambda jpeg: {"people": 2, "doing": "two people", "notable": ""})
    asyncio.run(s._look("f"))
    asyncio.run(s._look("f"))
    assert s.sent == [{"type": "watch", "paused": True}]
    monkeypatch.setattr(watch, "glance", lambda jpeg: {"people": 1, "doing": "reading", "notable": ""})
    s._watch_paused_until = 0.0001  # the pause ran out: the next look finds just him
    asyncio.run(s._look("f"))
    assert s.sent == [{"type": "watch", "paused": True}, {"type": "watch", "paused": False}]


# ---------- speaking up from what she's seen (watch.may_speak, agent_stream.speak_up_line) ----------
@pytest.fixture
def spoke(monkeypatch, log):
    monkeypatch.setattr(watch, "SPOKE_PATH", "brain/watch_spoke.json")


def test_rules_keep_speaking_up_rare_and_well_timed(spoke):
    now = time.time()
    him = {"people": 1, "doing": "typing at the desk"}
    assert watch.may_speak(him, now - 3600, now)
    assert not watch.may_speak({"people": 2, "doing": "talking"}, now - 3600, now)  # someone else here
    assert not watch.may_speak({"people": 0, "doing": "empty room"}, now - 3600, now)  # he isn't there
    assert not watch.may_speak({"people": 1, "doing": "on a video call"}, now - 3600, now)
    assert not watch.may_speak(him, now - 120, now)  # they just talked
    watch.mark_spoke(now - 1800)
    assert not watch.may_speak(him, now - 3600, now)  # within the hour
    for h in (5, 4, 3, 2):
        watch.mark_spoke(now - h * 3600)
    assert not watch.may_speak(him, now - 3600, now + 3600)  # four today already


def test_she_decides_and_only_a_yes_with_a_line_counts(spoke, monkeypatch):
    import httpx
    import agent_stream
    watch.record({"people": 1, "doing": "typing at the desk", "notable": ""}, time.time() - 3 * 3600 + 60)
    answers = iter([{"say": False, "line": "Hey"}, {"say": True, "line": "You've been at that desk since noon. Stretch."},
                    {"say": True, "line": ""}])

    class Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None):
            import json as j
            return httpx.Response(200, json={"message": {"content": j.dumps(next(answers))}},
                                  request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    db = agent_stream.initalize_db()
    cid = db.create_conversation("c", "owner")["id"]
    user = {"id": "owner", "display_name": "Daniel", "role": "admin", "username": "daniel"}
    got = [asyncio.run(agent_stream.speak_up_line(user, cid, {}, 45)) for _ in range(3)]
    assert got == [None, "You've been at that desk since noon. Stretch.", None]


def test_his_phone_is_told_when_watching_starts_and_stops(monkeypatch):
    import approvals
    import voice_ws
    sent = []
    monkeypatch.setattr(approvals, "push", lambda title, message, **k: sent.append(title) or True)
    monkeypatch.setattr(voice_ws, "_watch_push", {"at": 0.0, "on": None})
    voice_ws._tell_phone_watching(True)
    voice_ws._tell_phone_watching(True)  # the same again within a minute: once
    voice_ws._tell_phone_watching(False)
    assert sent == ["THURSDAY is watching", "THURSDAY stopped watching"]


def test_her_line_is_spoken_saved_and_counted(spoke, monkeypatch):
    import agent_stream
    import voice_ws
    s = _session()
    db = agent_stream.initalize_db()
    s._conversation_id, s._context, s.http = db.create_conversation("c", "owner")["id"], {}, None
    s._style = lambda: {"voice": "tara"}
    spoken = []

    async def announce(audio=None, cue="", conversation_id=None, **k):
        spoken.append((audio, cue))
        return True
    s.announce = announce

    async def synth(http, text, style=None):
        return [b"wav"]
    monkeypatch.setattr(voice_ws, "synthesize_ahead", synth)
    lines = iter(["Hey, you've been at that desk since noon. Stretch.", None])

    async def decide(user, cid, ctx, quiet):
        return next(lines)
    monkeypatch.setattr(agent_stream, "speak_up_line", decide)
    asyncio.run(s._speak_up(45))
    assert spoken == [([b"wav"], "announce")] and len(watch._spoke()) == 1
    said = db.recent_messages(5, conversation_id=s._conversation_id)
    assert said[-1]["role"] == "assistant" and "Stretch" in said[-1]["content"]
    asyncio.run(s._speak_up(45))  # she says no: nothing spoken, nothing counted
    assert len(spoken) == 1 and len(watch._spoke()) == 1
