"""A thought of hers waiting on his stand (voice_ws.hold_thought): the dot, and only where his phone is on a stand."""
import asyncio

import voice_ws


class _WS:
    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)


class _Session:
    def __init__(self, user, stand, role=""):
        self.user, self._stand, self.role, self.ws = {"id": user}, stand, role, _WS()


def test_a_thought_waits_on_his_stand_and_nowhere_else(monkeypatch):
    stand, other = _Session("owner", True), _Session("owner", False)
    monkeypatch.setattr(voice_ws, "SESSIONS", {stand, other, _Session("owner", True, role="satellite")})
    monkeypatch.setattr(voice_ws, "THOUGHTS", {})
    assert asyncio.run(voice_ws.hold_thought("owner", "I kept thinking about that song.", [b"wav"], "c1"))
    assert stand.ws.sent == [{"type": "thought", "on": True}] and other.ws.sent == []
    assert voice_ws._pending_thought("owner")["line"].startswith("I kept")


def test_no_stand_means_she_says_it_the_usual_way(monkeypatch):
    monkeypatch.setattr(voice_ws, "SESSIONS", {_Session("owner", False)})
    monkeypatch.setattr(voice_ws, "THOUGHTS", {})
    assert not asyncio.run(voice_ws.hold_thought("owner", "Hm.", [b"wav"], None))


def test_an_old_thought_is_let_go(monkeypatch):
    monkeypatch.setattr(voice_ws, "THOUGHTS", {"owner": {"line": "x", "audio": [b"w"], "cid": None, "at": -1e9}})
    assert voice_ws._pending_thought("owner") is None
