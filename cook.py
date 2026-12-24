"""Cook mode (2026-12-23): she walks him through a recipe one step at a time, on the stand.

She starts it herself (cook_start) with the recipe broken into steps: what to do, what it needs, and a timer when the
step has one. "Next", "back", "repeat" or "go to step 4" move it (cook_step), and she reads the step out. Every page of
his gets the state ({"type": "cook"}) and draws it; the step's timer is one tap (timers.py). While a cook is going a
short note rides on his turns (note()), so a bare "next" is understood. One cook at a time, gone after COOK_IDLE_S
untouched; it lives in memory only (a restart ends it).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict

logger = logging.getLogger("thursday.voice.cook")

MAX_STEPS = 30
COOK_IDLE_S = 3 * 3600
_cook: dict[str, Any] = {}   # {"title", "steps": [{"text", "needs", "minutes"}], "index", "at"}
_loop: asyncio.AbstractEventLoop | None = None


def current() -> dict | None:
    if _cook and time.monotonic() - _cook["at"] > COOK_IDLE_S:
        _cook.clear()
    return _cook or None


def state() -> dict:
    c = current()
    if not c:
        return {"type": "cook", "active": False}
    return {"type": "cook", "active": True, "title": c["title"], "index": c["index"], "steps": c["steps"]}


def note() -> str:
    """For his turn while he cooks: where he is, so "next" or "how long?" is understood."""
    c = current()
    if not c:
        return ""
    step = c["steps"][c["index"]]
    return (f"(Private: he's cooking {c['title']} with cook mode, on step {c['index'] + 1} of {len(c['steps'])}: "
            f"\"{step['text']}\". 'Next', 'back', 'repeat' or a step number means cook_step; when he's finished or "
            f"stops, cook_stop.)")


def _changed() -> None:
    if _loop is not None and _loop.is_running():
        asyncio.run_coroutine_threadsafe(broadcast(), _loop)


async def broadcast() -> None:
    import voice_ws
    from accounts import OWNER
    msg = state()
    for s in list(voice_ws.SESSIONS):
        if s.user["id"] == OWNER and getattr(s, "role", "") != "satellite":
            try:
                await s.ws.send_json(msg)
            except Exception:
                pass


def bind(loop: asyncio.AbstractEventLoop) -> None:
    """The server's loop, so a tool's thread can tell the pages."""
    global _loop
    _loop = loop


def _clean_steps(raw: Any) -> list[dict]:
    steps = []
    for s in (raw if isinstance(raw, list) else [])[:MAX_STEPS]:
        if isinstance(s, str):
            s = {"text": s}
        if not isinstance(s, dict) or not str(s.get("text") or "").strip():
            continue
        try:
            minutes = float(s.get("minutes") or 0)
        except (TypeError, ValueError):
            minutes = 0
        steps.append({"text": " ".join(str(s["text"]).split())[:300], "needs": " ".join(str(s.get("needs") or "").split())[:120],
                      "minutes": round(minutes, 2) if 0 < minutes <= 24 * 60 else 0})
    return steps


def move(to: str, n: int | None = None) -> dict | None:
    c = current()
    if not c:
        return None
    last = len(c["steps"]) - 1
    if to == "next":
        c["index"] = min(last, c["index"] + 1)
    elif to == "back":
        c["index"] = max(0, c["index"] - 1)
    elif to == "goto" and n is not None:
        c["index"] = max(0, min(last, int(n) - 1))
    c["at"] = time.monotonic()
    _changed()
    return c


def stop() -> None:
    _cook.clear()
    _changed()


def _step_data(c: dict, finished: bool = False) -> dict:
    step = c["steps"][c["index"]]
    return {"step": c["index"] + 1, "of": len(c["steps"]), "text": step["text"], "needs": step["needs"],
            "timer_minutes": step["minutes"], "last_step": c["index"] == len(c["steps"]) - 1,
            "note": "Read him this step in your own words, short. If it has a timer, offer to start it (timer_set)."
                    + (" It's the last step." if c["index"] == len(c["steps"]) - 1 else "")}


# ---- her tools ----
def _owner(name: str):
    import reminders
    return reminders._owner_turn(name)


def _result(name: str, ok: bool, data: dict | None = None, error: str = ""):
    from tools import ToolResult
    return ToolResult(ok=ok, tool_name=name, data=data or {}, error=error or None)


def cook_start(args: Dict[str, Any]):
    _, err = _owner("cook_start")
    if err:
        return err
    steps = _clean_steps(args.get("steps"))
    if len(steps) < 2:
        return _result("cook_start", False, error="give the recipe as at least 2 steps")
    _cook.clear()
    _cook.update(title=" ".join(str(args.get("title") or "the recipe").split())[:60], steps=steps, index=0, at=time.monotonic())
    logger.info("cook: %s, %d steps", _cook["title"], len(steps))
    _changed()
    return _result("cook_start", True, {"title": _cook["title"], **_step_data(_cook)})


def cook_step(args: Dict[str, Any]):
    _, err = _owner("cook_step")
    if err:
        return err
    to = str(args.get("move") or "next")
    c = move(to if to in ("next", "back", "repeat", "goto") else "next", args.get("step"))
    if not c:
        return _result("cook_step", False, error="no cook in progress: cook_start with the recipe's steps")
    return _result("cook_step", True, _step_data(c))


def cook_stop(args: Dict[str, Any]):
    _, err = _owner("cook_stop")
    if err:
        return err
    stop()
    return _result("cook_stop", True, {"stopped": True})


TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "cook_start",
        "description": "Cook along with him: when he wants to cook a recipe step by step ('let's cook it', 'walk me "
                       "through it'). Break the recipe into short steps, in order. The stand shows one step at a time.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "The dish, short"},
            "steps": {"type": "array", "items": {"type": "object", "properties": {
                "text": {"type": "string", "description": "One action, a sentence or two"},
                "needs": {"type": "string", "description": "What this step uses, with amounts ('2 tsp black pepper'); empty if nothing"},
                "minutes": {"type": "number", "description": "If the step is timed (boil 9 minutes): the minutes; else 0"}},
                "required": ["text"]}}},
            "required": ["title", "steps"]}}},
    {"type": "function", "function": {
        "name": "cook_step", "description": "Move through the recipe he's cooking: next, back, repeat, or goto a step.",
        "parameters": {"type": "object", "properties": {
            "move": {"type": "string", "enum": ["next", "back", "repeat", "goto"]},
            "step": {"type": "integer", "description": "For goto: the step number"}},
            "required": ["move"]}}},
    {"type": "function", "function": {
        "name": "cook_stop", "description": "He's done cooking (or wants to stop): close cook mode.",
        "parameters": {"type": "object", "properties": {}}}},
]
