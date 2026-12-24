"""Timers she runs herself (2026-12-23): "set a pasta timer for 9 minutes", "add a minute", "how long on the laundry?".

Before this, a timer only went to his iPhone through the Siri Shortcut (phone.phone_timer), so she never knew one was
running. Now they live here, in brain/timers.json so a restart doesn't lose them. Every open page of his gets the list
({"type": "timers"}, on change and on connect), and the stand draws them: the soonest as a ring, the rest as cards.
When one finishes it rings where an alarm would (his phone on its stand first, else an idle satellite; alarms.
_ring_targets) with a ping and her line, up to RING_TRIES times while nobody stops or extends it; with nowhere to ring,
his phone gets a push. A finished timer stays on the stand RING_FOR_S, with +1 min and Stop.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from typing import Any, Dict

logger = logging.getLogger("thursday.voice.timers")  # under voice_ws's logger: its handler reaches docker logs

PATH = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "timers.json")
MAX_TIMERS = 8
MAX_SECONDS = 24 * 3600
RING_FOR_S = 120      # a finished timer stays on the stand (with +1 min) this long
RING_TRIES = 3        # she says it this many times, RING_GAP_S apart, until he stops or extends it
RING_GAP_S = 20.0
TICK_S = 0.5

_timers: list[dict] = []   # {"id", "label", "ends", "total", "done"}: unix times; done 0 while running
_loaded = False
_loop: asyncio.AbstractEventLoop | None = None


def _load() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        with open(PATH) as f:
            _timers[:] = [t for t in json.load(f) if isinstance(t, dict) and {"id", "ends", "total"} <= t.keys()]
    except (OSError, ValueError):
        _timers[:] = []


def _save() -> None:
    try:
        tmp = PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(_timers, f)
        os.replace(tmp, PATH)
    except OSError as exc:
        logger.warning("timers not saved: %s", exc)


def active(now: float | None = None) -> list[dict]:
    """Running timers and ones that finished in the last RING_FOR_S, soonest first."""
    _load()
    now = time.time() if now is None else now
    keep = [t for t in _timers if not t.get("done") or now - t["done"] < RING_FOR_S]
    if len(keep) != len(_timers):
        _timers[:] = keep
        _save()
    return sorted(_timers, key=lambda t: t["ends"])


def snapshot() -> dict:
    return {"type": "timers", "now": time.time(),
            "timers": [{k: t.get(k, 0 if k == "done" else "") for k in ("id", "label", "ends", "total", "done")}
                       for t in active()]}


def add(seconds: float, label: str = "") -> dict:
    _load()
    now = time.time()
    t = {"id": uuid.uuid4().hex[:6], "label": " ".join(label.split())[:40], "ends": now + seconds,
         "total": seconds, "done": 0}
    _timers.append(t)
    _save()
    _changed()
    return t


def extend(timer_id: str, seconds: float) -> dict | None:
    """More time on a timer; a finished one starts again with just that much."""
    now = time.time()
    for t in active(now):
        if t["id"] == timer_id:
            if t.get("done"):
                t.update(ends=now + seconds, total=seconds, done=0)
            else:
                t["ends"] += seconds
                t["total"] += seconds
            _save()
            _changed()
            return t
    return None


def stop(timer_id: str) -> bool:
    _load()
    before = len(_timers)
    _timers[:] = [t for t in _timers if t["id"] != timer_id]
    if len(_timers) != before:
        _save()
        _changed()
    return len(_timers) != before


def find(id_or_label: str = "") -> dict | None:
    """By id or by words of its label; with nothing given, the one timer (or the one that finished, or the soonest)."""
    timers = active()
    q = " ".join((id_or_label or "").lower().split())
    if not q:
        done = [t for t in timers if t.get("done")]
        return (done or timers or [None])[0]
    return next((t for t in timers if t["id"] == q), None) or next(
        (t for t in timers if q in t["label"].lower() or t["label"].lower() in q and t["label"]), None)


def say_left(seconds: float) -> str:
    s = max(0, int(round(seconds)))
    if s >= 3600:
        return f"{s // 3600} h {s % 3600 // 60} min"
    if s >= 60:
        return f"{s // 60} min" + (f" {s % 60} s" if s % 60 and s < 600 else "")
    return f"{s} s"


# ---- telling his pages ----
def _changed() -> None:
    """Something changed (from a tool's thread or the loop): send every page the list."""
    if _loop is not None and _loop.is_running():
        asyncio.run_coroutine_threadsafe(broadcast(), _loop)


async def broadcast() -> None:
    import voice_ws
    from accounts import OWNER
    msg = snapshot()
    for s in list(voice_ws.SESSIONS):
        if s.user["id"] == OWNER and getattr(s, "role", "") != "satellite":
            try:
                await s.ws.send_json(msg)
            except Exception:
                pass


# ---- ringing ----
def _line(t: dict) -> str:
    return f"Your {t['label']} timer is done." if t["label"] else "Your timer is done."


async def _ring(t: dict) -> None:
    import alarms
    import httpx
    import mind
    import voice_ws
    from accounts import OWNER
    style = mind.voice_style(OWNER)
    line = _line(t)
    if style.get("voice") != "tara":
        import eridian
        line = eridian.translate(line)
    async with httpx.AsyncClient() as http:
        audio = await voice_ws.synthesize_ahead(http, line, style)
    for attempt in range(RING_TRIES):
        live = next((x for x in active() if x["id"] == t["id"]), None)
        if not live or not live.get("done") or live.get("done") != t["done"]:
            return  # stopped or extended
        spoken = False
        for target in alarms._ring_targets(OWNER):
            if target.state == "idle" and audio and await target.announce(audio=audio, cue="announce"):
                spoken = True
                break
        if not spoken and attempt == 0:
            import approvals
            await asyncio.to_thread(approvals.push, "Timer", line.rstrip("."), tags=("alarm_clock",), priority=4)
        await asyncio.sleep(RING_GAP_S)


async def run() -> None:
    """Every TICK_S: a timer that's due is marked done, every page is told, and it rings."""
    global _loop
    _loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(TICK_S)
        try:
            now = time.time()
            _load()
            before = len(_timers)
            timers = active(now)  # also drops timers that finished more than RING_FOR_S ago
            due = [t for t in timers if not t.get("done") and t["ends"] <= now]
            for t in due:
                t["done"] = now
                logger.info("timer %s (%s) done", t["id"], t["label"] or "no label")
                asyncio.create_task(_ring(dict(t)))
            if due:
                _save()
            if due or len(timers) != before:
                await broadcast()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("timers")


# ---- her tools ----
def _owner(name: str):
    import reminders
    return reminders._owner_turn(name)


def _result(name: str, ok: bool, data: dict | None = None, error: str = ""):
    from tools import ToolResult
    return ToolResult(ok=ok, tool_name=name, data=data or {}, error=error or None)


def timer_set(args: Dict[str, Any]):
    _, err = _owner("timer_set")
    if err:
        return err
    try:
        seconds = float(args.get("minutes") or 0) * 60 + float(args.get("seconds") or 0)
    except (TypeError, ValueError):
        seconds = 0
    if not 1 <= seconds <= MAX_SECONDS:
        return _result("timer_set", False, error="give minutes (and/or seconds), up to 24 hours")
    if len(active()) >= MAX_TIMERS:
        return _result("timer_set", False, error=f"{MAX_TIMERS} timers already running: stop one first")
    t = add(seconds, str(args.get("label") or ""))
    return _result("timer_set", True, {"label": t["label"], "length": say_left(seconds), "id": t["id"],
                                       "note": "Confirm it in a few words. It shows on his stand and rings there."})


def timer_list(args: Dict[str, Any]):
    _, err = _owner("timer_list")
    if err:
        return err
    now = time.time()
    return _result("timer_list", True, {"timers": [
        {"id": t["id"], "label": t["label"] or "(no label)",
         "left": "done" if t.get("done") else say_left(t["ends"] - now)} for t in active(now)]})


def timer_add(args: Dict[str, Any]):
    _, err = _owner("timer_add")
    if err:
        return err
    t = find(str(args.get("id_or_label") or ""))
    if not t:
        return _result("timer_add", False, error="no such timer")
    try:
        seconds = float(args.get("minutes") or 1) * 60
    except (TypeError, ValueError):
        seconds = 60
    t = extend(t["id"], max(1.0, min(seconds, MAX_SECONDS)))
    return _result("timer_add", True, {"label": t["label"], "left": say_left(t["ends"] - time.time())})


def timer_cancel(args: Dict[str, Any]):
    _, err = _owner("timer_cancel")
    if err:
        return err
    q = str(args.get("id_or_label") or "")
    if q.strip().lower() == "all":
        ids = [t["id"] for t in active()]
        for i in ids:
            stop(i)
        return _result("timer_cancel", True, {"stopped": len(ids)})
    t = find(q)
    if not t or not stop(t["id"]):
        return _result("timer_cancel", False, error="no such timer")
    return _result("timer_cancel", True, {"stopped": t["label"] or "the timer"})


TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "timer_set",
        "description": "Start a kitchen-style timer ('a pasta timer for 9 minutes', 'timer for 30 seconds'). It shows "
                       "on his stand and rings there (or on the speaker) when done. For a reminder at a clock time, "
                       "use reminder_set instead.",
        "parameters": {"type": "object", "properties": {
            "minutes": {"type": "number"}, "seconds": {"type": "number"},
            "label": {"type": "string", "description": "What it's for, one or two words ('pasta', 'laundry'); empty if he didn't say"}},
            "required": []}}},
    {"type": "function", "function": {
        "name": "timer_list", "description": "His running timers and how long each has left.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "timer_add", "description": "More time on a timer ('one more minute', 'add 5 to the laundry'); a finished "
                                            "one starts again with that much.",
        "parameters": {"type": "object", "properties": {
            "minutes": {"type": "number", "description": "Default 1"},
            "id_or_label": {"type": "string", "description": "Which one; empty for the one that just finished or the only one"}}}}},
    {"type": "function", "function": {
        "name": "timer_cancel", "description": "Stop a timer, or 'all'. Also how he silences one that's done ('stop', 'got it').",
        "parameters": {"type": "object", "properties": {
            "id_or_label": {"type": "string", "description": "Which one, 'all', or empty for the one that just finished"}}}}},
]
