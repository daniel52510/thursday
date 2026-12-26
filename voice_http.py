"""Voice turns over plain HTTPS, for the Apple Watch (2026-12-26).

watchOS cut the /ws/voice socket after ~35 s in testing (it allows low-level networking only in narrow cases), while
plain HTTPS through the iPhone always worked. So the same voice Session (voice_ws.Session: the same rules, messages
and end-of-speech detection) runs behind four requests instead of a socket:

    POST /api/voice/turns {"conversation_id", "timezone"}   -> {"id"}, already listening
    POST /api/voice/turns/{id}/audio?seq=N                    raw 16 kHz mono int16 (~250 ms), in seq order, repeats ignored
    GET  /api/voice/turns/{id}/stream?from=N                  what the socket would send, as items: 1 byte "J" (JSON) or
                                                              "A" (a WAV piece), a 4-byte big-endian length, the bytes;
                                                              items count from 0 and are kept, so a dropped stream
                                                              continues from item N
    POST /api/voice/turns/{id}/control {"type": ...}          interrupt, stop, playback_started, playback_ended

A turn is its owner's alone (anyone else gets 404) and ends IDLE_S after its last request with no stream open.
/ws/voice is untouched: the phone and the web page keep their socket.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("thursday.voice")

IDLE_S = 60.0          # no request and no open stream this long: the turn ends
REAP_EVERY_S = 5.0
WAIT_S = 2.0           # a stream with nothing new checks this often whether the watch is still there
MAX_PENDING = 40       # audio that arrived ahead of a missing piece (~10 s): more and the gap is given up on
MAX_TURNS_PER_USER = 3
DEVICE = "watch"


class _Mailbox:
    """Stands in for the socket: what the Session sends becomes numbered items, kept for the turn's life."""

    headers = {"user-agent": "THURSDAY Watch"}  # Session reads the agent for its device (set to "watch" after)

    def __init__(self):
        self.items: list[tuple[bytes, bytes]] = []
        self._changed = asyncio.Event()

    async def send_json(self, msg: dict) -> None:
        self._add(b"J", json.dumps(msg).encode())

    async def send_bytes(self, data: bytes) -> None:
        self._add(b"A", bytes(data))

    def _add(self, kind: bytes, data: bytes) -> None:
        self.items.append((kind, data))
        self.poke()

    def poke(self) -> None:
        """Wake every stream waiting for news (an item, or the end)."""
        ev, self._changed = self._changed, asyncio.Event()
        ev.set()

    async def wait(self, timeout: float) -> None:
        ev = self._changed
        try:
            await asyncio.wait_for(ev.wait(), timeout)
        except asyncio.TimeoutError:
            pass


class Turn:
    def __init__(self, user: dict, session, box: _Mailbox):
        self.id, self.user_id = secrets.token_urlsafe(12), user["id"]
        self.session, self.box = session, box
        self.next_seq = 0
        self.pending: dict[int, bytes] = {}
        self.lock = asyncio.Lock()  # audio is fed to the Session one piece at a time, in order
        self.streams = 0
        self.seen = time.monotonic()
        self.ended = False

    def touch(self) -> None:
        self.seen = time.monotonic()

    async def audio(self, seq: int, data: bytes) -> None:
        async with self.lock:
            if seq < self.next_seq or seq in self.pending:
                return  # a repeat (the watch retried)
            self.pending[seq] = data
            if len(self.pending) > MAX_PENDING:  # a piece that never came: go on without it
                logger.info("watch turn %s: gave up waiting for audio %d", self.id, self.next_seq)
                self.next_seq = min(self.pending)
            while self.next_seq in self.pending:
                await self.session.on_audio(self.pending.pop(self.next_seq))
                self.next_seq += 1

    async def end(self, why: str) -> None:
        if self.ended:
            return
        self.ended = True
        TURNS.pop(self.id, None)
        try:
            await self.session.close()
        finally:
            self.box.poke()
            logger.info("watch turn %s ended (%s, %d items)", self.id, why, len(self.box.items))


TURNS: dict[str, Turn] = {}
_reaper: asyncio.Task | None = None


async def _reap() -> None:
    while TURNS:
        await asyncio.sleep(REAP_EVERY_S)
        await reap_idle()


async def reap_idle(now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    for t in list(TURNS.values()):
        if t.streams == 0 and now - t.seen > IDLE_S:
            await t.end("idle")


def _new_session(box: _Mailbox, user: dict):
    import voice_ws
    session = voice_ws.Session(box, user)
    session.device = DEVICE
    return session


def _turn(turn_id: str, user: dict) -> Turn:
    t = TURNS.get(turn_id)
    if t is None or t.user_id != user["id"]:
        raise HTTPException(404, "No such turn")  # someone else's looks the same as none
    t.touch()
    return t


class TurnIn(BaseModel):
    conversation_id: str | None = Field(default=None, max_length=64)
    timezone: str | None = Field(default=None, max_length=64)


class ControlIn(BaseModel):
    type: Literal["interrupt", "stop", "playback_started", "playback_ended"]
    underruns: int = 0
    dry_ms: int = 0


def routes(current_user) -> APIRouter:
    """The router, with the server's own sign-in (current_user: cookie or "Authorization: Bearer")."""
    router = APIRouter()

    @router.post("/api/voice/turns")
    async def start_turn(body: TurnIn, user: dict = Depends(current_user)):
        global _reaper
        import voice_ws
        mine = [t for t in TURNS.values() if t.user_id == user["id"]]
        for old in sorted(mine, key=lambda t: t.seen)[:max(0, len(mine) - MAX_TURNS_PER_USER + 1)]:
            await old.end("replaced")
        box = _Mailbox()
        t = Turn(user, _new_session(box, user), box)
        TURNS[t.id] = t
        voice_ws.warm_fillers()
        voice_ws.warm_tts("watch")
        start = {"type": "start", "chunked": True, "follow_up": False}
        if body.conversation_id:
            start["conversation_id"] = body.conversation_id
        if body.timezone:
            start["context"] = {"timezone": body.timezone}
        await t.session.on_control(start)
        if _reaper is None or _reaper.done():
            _reaper = asyncio.create_task(_reap())
        logger.info("watch turn %s opened for %s", t.id, user["username"])
        return {"id": t.id}

    @router.post("/api/voice/turns/{turn_id}/audio")
    async def turn_audio(turn_id: str, request: Request, seq: int = Query(ge=0, le=100_000),
                         user: dict = Depends(current_user)):
        t = _turn(turn_id, user)
        data = await request.body()
        if len(data) > 64_000 or len(data) % 2:
            raise HTTPException(400, "Send 16 kHz mono int16, about 250 ms a piece")
        await t.audio(seq, data)
        return {"next": t.next_seq}

    @router.post("/api/voice/turns/{turn_id}/control")
    async def turn_control(turn_id: str, body: ControlIn, user: dict = Depends(current_user)):
        t = _turn(turn_id, user)
        msg = {"type": body.type}
        if body.type == "playback_ended":
            msg.update(underruns=body.underruns, dry_ms=body.dry_ms)
        await t.session.on_control(msg)
        return {"ok": True}

    @router.get("/api/voice/turns/{turn_id}/stream")
    async def turn_stream(turn_id: str, request: Request, start: int = Query(default=0, ge=0, alias="from"),
                          user: dict = Depends(current_user)):
        t = _turn(turn_id, user)

        async def items():
            t.streams += 1
            i = start
            try:
                while True:
                    while i < len(t.box.items):
                        kind, data = t.box.items[i]
                        yield kind + len(data).to_bytes(4, "big") + data
                        i += 1
                    if t.ended or await request.is_disconnected():
                        return
                    await t.box.wait(WAIT_S)
            finally:
                t.streams -= 1
                t.touch()
        return StreamingResponse(items(), media_type="application/octet-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    return router
