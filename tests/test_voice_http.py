"""Voice turns over HTTPS for the Watch (voice_http): the plumbing around the voice Session, with a stand-in Session
that records what reaches it (the real one is the same code as /ws/voice)."""
import asyncio

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import voice_http as vh


class FakeSession:
    def __init__(self, box, user):
        self.box, self.audio, self.controls, self.closed = box, [], [], False

    async def on_audio(self, data):
        self.audio.append(data)

    async def on_control(self, msg):
        self.controls.append(msg)
        if msg["type"] == "start":
            await self.box.send_json({"type": "state", "state": "listening"})
        if msg["type"] == "interrupt":
            await self.box.send_json({"type": "state", "state": "listening"})

    async def close(self):
        self.closed = True


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(vh, "_new_session", lambda box, user: FakeSession(box, user))
    monkeypatch.setattr(vh, "TURNS", {})
    monkeypatch.setattr(vh, "_reaper", None)
    import voice_ws
    monkeypatch.setattr(voice_ws, "warm_fillers", lambda: None)
    monkeypatch.setattr(voice_ws, "warm_tts", lambda why: None)

    def who(request: Request) -> dict:
        return {"id": request.headers.get("x-user", "owner"), "username": "daniel"}
    app = FastAPI()
    app.include_router(vh.routes(who))
    with TestClient(app) as c:
        yield c


def _items(raw: bytes):
    out = []
    while raw:
        kind, n = raw[:1], int.from_bytes(raw[1:5], "big")
        out.append((kind, raw[5:5 + n]))
        raw = raw[5 + n:]
    return out


def _start(client, user="owner"):
    r = client.post("/api/voice/turns", json={"conversation_id": "c1", "timezone": "America/New_York"},
                    headers={"x-user": user})
    assert r.status_code == 200
    return r.json()["id"], vh.TURNS[r.json()["id"]]


def test_a_turn_starts_listening_with_the_sockets_start(client):
    tid, t = _start(client)
    assert t.session.controls == [{"type": "start", "chunked": True, "follow_up": False, "conversation_id": "c1",
                                   "context": {"timezone": "America/New_York"}}]


def test_audio_out_of_order_and_repeated_reaches_the_session_once_in_order(client):
    tid, t = _start(client)
    for seq in (1, 0, 0, 3, 2, 1, 4):
        client.post(f"/api/voice/turns/{tid}/audio?seq={seq}", content=bytes([seq]) * 8000)
    assert [a[0] for a in t.session.audio] == [0, 1, 2, 3, 4]
    assert client.post(f"/api/voice/turns/{tid}/audio?seq=5", content=b"\x00").status_code == 400  # odd bytes


def test_a_dropped_stream_continues_from_item_n(client):
    tid, t = _start(client)
    asyncio.run(t.box.send_bytes(b"RIFF-one"))
    asyncio.run(t.box.send_json({"type": "audio_end", "chunks": 1}))
    t.ended = True  # a finished turn: the stream gives what's kept and closes
    whole = _items(client.get(f"/api/voice/turns/{tid}/stream?from=0").content)
    assert [k for k, _ in whole] == [b"J", b"A", b"J"] and whole[1][1] == b"RIFF-one"
    rest = _items(client.get(f"/api/voice/turns/{tid}/stream?from=2").content)
    assert rest == whole[2:]


def test_interrupt_in_the_middle_of_an_answer(client):
    tid, t = _start(client)
    asyncio.run(t.box.send_json({"type": "state", "state": "speaking"}))
    asyncio.run(t.box.send_bytes(b"RIFF-half-an-answer"))
    assert client.post(f"/api/voice/turns/{tid}/control", json={"type": "interrupt"}).json() == {"ok": True}
    assert t.session.controls[-1] == {"type": "interrupt"}
    t.ended = True
    items = _items(client.get(f"/api/voice/turns/{tid}/stream?from=3").content)
    assert items == [(b"J", b'{"type": "state", "state": "listening"}')]
    assert client.post(f"/api/voice/turns/{tid}/control", json={"type": "explode"}).status_code == 422


def test_someone_elses_turn_is_not_there(client):
    tid, _ = _start(client, user="owner")
    for method, path, kw in (("post", f"/api/voice/turns/{tid}/audio?seq=0", {"content": b"\x00\x00"}),
                             ("post", f"/api/voice/turns/{tid}/control", {"json": {"type": "stop"}}),
                             ("get", f"/api/voice/turns/{tid}/stream", {})):
        assert getattr(client, method)(path, headers={"x-user": "guest"}, **kw).status_code == 404
    assert client.get("/api/voice/turns/nope/stream").status_code == 404


def test_a_turn_ends_after_60_seconds_without_requests(client):
    tid, t = _start(client)
    asyncio.run(vh.reap_idle(now=t.seen + vh.IDLE_S - 1))
    assert tid in vh.TURNS  # not yet
    t.streams = 1
    asyncio.run(vh.reap_idle(now=t.seen + vh.IDLE_S + 1))
    assert tid in vh.TURNS  # a stream is open: it stays
    t.streams = 0
    asyncio.run(vh.reap_idle(now=t.seen + vh.IDLE_S + 1))
    assert tid not in vh.TURNS and t.session.closed and t.ended
    assert client.get(f"/api/voice/turns/{tid}/stream").status_code == 404
