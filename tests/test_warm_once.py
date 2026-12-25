"""One read of her prompt at a time (2026-12-24: three full re-reads at once took 32 s to her first word)."""
import asyncio
import time

import agent_stream as A
import voice_ws


def test_a_turn_waits_for_a_warm_up_in_flight(monkeypatch):
    async def slow_read(user, context=None, conversation_id=None):
        await asyncio.sleep(0.2)
    monkeypatch.setattr(A, "_warm_cache", slow_read)
    monkeypatch.setattr(A, "_warms", {"running": 0, "idle": None})

    async def go():
        assert not A.warming() and await A.warm_settled() == 0.0
        task = asyncio.create_task(A.warm_cache({"id": "owner"}))
        await asyncio.sleep(0)
        assert A.warming()
        waited = await A.warm_settled(5)
        assert 100 < waited < 1000 and not A.warming()
        await task
    asyncio.run(go())


def test_a_read_ahead_doesnt_start_on_top_of_a_warm_up(monkeypatch):
    monkeypatch.setattr(A, "_warms", {"running": 1, "idle": None})
    called = []
    monkeypatch.setattr(A, "_turn_messages", lambda *a, **k: called.append(1))
    asyncio.run(A.prefill_ahead({"id": "owner"}, "c1", "hey what's"))
    assert called == []


def test_opening_the_page_warms_her_prompt_once_a_minute(monkeypatch):
    started = []

    async def spare(user, force=False):
        started.append(force)
    monkeypatch.setattr(voice_ws, "_warm_spare", spare)
    monkeypatch.setattr(voice_ws, "_model_warmed", {"at": -1e9, "task": None})
    monkeypatch.setattr(A, "_warms", {"running": 0, "idle": None})

    async def go():
        assert voice_ws.warm_model({"id": "owner"}, "page")
        assert not voice_ws.warm_model({"id": "owner"}, "page")   # again within a minute: no
        await voice_ws._model_warmed["task"]
    asyncio.run(go())
    assert started == [True]


def test_a_turn_waits_for_a_read_ahead_too(monkeypatch):
    """His turn 1.8 s into a read-ahead landed in an empty cache slot: 17 s re-read (2026-12-24)."""
    monkeypatch.setattr(A, "_warms", {"running": 0, "idle": None})

    async def slow_messages(*a, **k):
        await asyncio.sleep(0.2)
        raise RuntimeError("stop before Ollama")  # the read itself doesn't matter here, only that it's counted
    monkeypatch.setattr(A, "_turn_messages", slow_messages)

    async def go():
        task = asyncio.create_task(A.prefill_ahead({"id": "owner"}, "c1", "hey what's the"))
        await asyncio.sleep(0.05)
        assert A.warming()                       # the read-ahead counts as a read in flight
        assert 50 < await A.warm_settled(5) < 1000
        await task
        assert not A.warming()
    asyncio.run(go())
