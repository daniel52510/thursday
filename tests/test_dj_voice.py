"""DJ mode by voice: her dj tool (dj.dj_tool), and his usual music words during a set (music_play, music_control)."""
import pytest

import dj
import dj_mix
import music
from calendar_tool import TURN


@pytest.fixture
def owner(monkeypatch):
    monkeypatch.setattr(dj, "DJ_MODE", True)
    TURN.set({"user": "owner", "conversation": "c"})
    music.DJ.update(on=False, stop=False, skip=False, requests=[], steer=[])
    yield
    music.DJ.update(on=False, stop=False, skip=False, requests=[], steer=[])


def test_only_daniel(monkeypatch, owner):
    TURN.set({"user": "guest", "conversation": "c"})
    assert dj.dj_tool({"action": "start"}).error == "dj_mode_is_daniels_only"
    TURN.set({"user": "owner", "conversation": "c"})
    monkeypatch.setattr(dj, "DJ_MODE", False)
    assert not dj.dj_tool({"action": "status"}).ok


def test_nothing_to_steer_without_a_set(owner):
    r = dj.dj_tool({"action": "skip"})
    assert not r.ok and r.error.startswith("no_set")


def test_skip_steer_and_stop_reach_the_set(monkeypatch, owner):
    monkeypatch.setattr(dj_mix.Live, "on", property(lambda self: True))
    assert dj.dj_tool({"action": "skip"}).ok and music.DJ["skip"]
    assert dj.dj_tool({"action": "steer", "say": "more energy"}).ok and music.DJ["steer"] == ["more energy"]
    assert dj.dj_tool({"action": "stop"}).ok and music.DJ["stop"]


def test_his_usual_words_during_a_set(owner):
    music.DJ["on"] = True
    r = music.music_play({"query": "Levitating Dua Lipa"})
    assert r.ok and r.data["dj_request"] and music.DJ["requests"] == ["Levitating Dua Lipa"]
    assert music.music_control({"action": "next"}).ok and music.DJ["skip"]
    assert music.music_control({"action": "pause"}).data["dj_set"] == "ended" and music.DJ["stop"]


def test_the_tool_is_offered_only_when_dj_mode_is_on():
    assert all(t["function"]["name"] == "dj" for t in dj.TOOL_SCHEMAS)
    assert bool(dj.TOOL_SCHEMAS) == dj.DJ_MODE


def test_a_set_plays_on_the_device_he_asked_from(monkeypatch, owner):
    calls = []
    monkeypatch.setattr(music, "_follow_origin", lambda: calls.append("followed") or "phone")

    async def start(self, vibe):
        calls.append(vibe)
    monkeypatch.setattr(dj_mix.Live, "start", start)
    monkeypatch.setattr(dj, "_loop", __import__("asyncio").new_event_loop())
    import threading
    threading.Thread(target=dj._loop.run_forever, daemon=True).start()
    try:
        assert dj.dj_tool({"action": "start", "vibe": "chill"}).ok
    finally:
        dj._loop.call_soon_threadsafe(dj._loop.stop)
    assert calls == ["followed", "chill"]  # the output follows him first, then the set starts


@pytest.mark.parametrize("asked, gets", [(None, 160), (96, 96), (100, 96), (256, 192), (40, 64)])
def test_the_phone_streams_at_the_bitrate_it_asks_for(asked, gets):
    assert music.phone_kbps(asked) == gets
