"""Her voice warmed ahead (voice_ws.warm_tts): only when it has gone cold, once at a time, and a real piece wins."""
import asyncio
import time

import voice_ws


def test_only_a_cold_voice_is_warmed_and_once_at_a_time(monkeypatch):
    started = []

    async def fake(reason):
        started.append(reason)
        await asyncio.sleep(0.05)
    monkeypatch.setattr(voice_ws, "_warm_tts", fake)
    monkeypatch.setattr(voice_ws, "_tts_warming", {"task": None})

    async def go():
        monkeypatch.setitem(voice_ws._tts_used, "at", time.monotonic())        # she just spoke: warm
        assert voice_ws.warm_tts("page") is False
        monkeypatch.setitem(voice_ws._tts_used, "at", time.monotonic() - voice_ws.TTS_COLD_S - 1)
        assert voice_ws.warm_tts("page") is True
        assert voice_ws.warm_tts("session") is False                           # one already running
        await voice_ws._tts_warming["task"]
    asyncio.run(go())
    assert started == ["page"]


def test_a_real_piece_cancels_a_warm_up_still_running(monkeypatch):
    monkeypatch.setattr(voice_ws, "_tts_warming", {"task": None})

    async def slow(reason):
        await asyncio.sleep(5)
    monkeypatch.setattr(voice_ws, "_warm_tts", slow)

    async def go():
        monkeypatch.setitem(voice_ws._tts_used, "at", 0.0)
        assert voice_ws.warm_tts("he's talking")
        await asyncio.sleep(0)
        voice_ws._tts_busy()                       # his reply's first piece
        task = voice_ws._tts_warming["task"]
        await asyncio.sleep(0)
        assert task.cancelled() or task.done()
        assert time.monotonic() - voice_ws._tts_used["at"] < 1   # and the voice counts as warm now
    asyncio.run(go())
