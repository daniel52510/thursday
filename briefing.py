"""The stand's morning card (2026-12-23): the first look after waking, at a glance.

Today's weather (high and low, rain), the first thing on his calendar and when to leave for it, last night's sleep and
today's readiness from his Watch, and one line from her. The facts are gathered fresh (cheap, cached a few minutes);
her line is written once a morning in the background (her full prompt: a few seconds), so the card shows at once and
her line joins it when it's ready. Read-only: unlike night.good_morning it never changes night mode or the lights.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any

logger = logging.getLogger("thursday.voice.briefing")

MORNING = (4, 11)          # local hours the card shows
FACTS_TTL_S = 300
LEAVE_LEAD = timedelta(minutes=20)  # "leave by": this long before a first event that has a location
LINE_TASK = ("(This is for the small card on his stand this morning, not a chat. From these facts, write ONE short line "
             "in your own voice, at most 16 words: the one thing worth his attention today, or a nudge that fits "
             "(move the run before the rain, an early night after a short one). No greeting, no list, no quotes, no "
             "emoji. Facts: {facts})")

_facts: dict[str, Any] = {"at": 0.0, "data": None}
_lines: dict[str, str] = {}          # local date -> her line
_writing: set[str] = set()


def _zone():
    from zoneinfo import ZoneInfo
    return ZoneInfo(os.getenv("THURSDAY_TZ", "America/New_York"))


def _clock(t: datetime) -> str:
    return t.strftime("%-I:%M")


def _weather() -> dict | None:
    """Today's low → high and whether it rains, where his satellite is (else THURSDAY_LOCATION)."""
    try:
        import tools
        import voice_ws
        where = next((s._context.get("location") for s in voice_ws.SATELLITES if s._context and s._context.get("location")),
                     "") or os.getenv("THURSDAY_LOCATION", "")
        if where and (w := tools.get_weather({"location": where, "days": 1})).ok:
            day = w.data.get("today") or {}
            if day.get("temp_max") is not None and day.get("temp_min") is not None:
                rain = day.get("precip_sum") or 0
                return {"temps": f"{round(day['temp_min'])}° → {round(day['temp_max'])}°",
                        "note": "Rain today" if rain >= 0.05 else "Dry today"}
    except Exception as exc:
        logger.info("briefing: no weather (%s)", type(exc).__name__)
    return None


def gather(now: datetime) -> dict:
    """The card's facts: each part only when it's known."""
    out: dict[str, Any] = {}
    if weather := _weather():
        out["weather"] = weather
    try:
        import night
        title, start = night._first_event_at(now)
        if start and start > now:
            out["first"] = {"time": _clock(start), "title": title, "leave": _clock(start - LEAVE_LEAD)}
    except Exception as exc:
        logger.info("briefing: no calendar (%s)", type(exc).__name__)
    try:
        import health
        days = health.daily(31)
        slept = days[-1].get("sleep_minutes") if days else None
        ready = health.readiness(days)
        if slept:
            out["sleep"] = {"slept": f"{int(slept // 60)} h {int(slept % 60)} m",
                            "readiness": ready.get("score") if ready else None}
    except Exception as exc:
        logger.info("briefing: no health (%s)", type(exc).__name__)
    return out


def _write_line(day: str, facts: dict) -> None:
    from accounts import OWNER, shared
    from agent_loop import MODEL, OLLAMA_KEEP_ALIVE, OLLAMA_OPTIONS, _post_ollama
    from agent_stream import _system_prompt, strip_think
    try:
        raw = _post_ollama({"model": MODEL, "system": _system_prompt(shared().get_user(OWNER)),
                            "prompt": LINE_TASK.format(facts=facts), "stream": False, "think": False,
                            "options": OLLAMA_OPTIONS, "keep_alive": OLLAMA_KEEP_ALIVE})
        line = " ".join(strip_think(raw).split()).strip('"')[:160]
        if line:
            _lines[day] = line
            logger.info("briefing: her line for %s: %r", day, line)
    except Exception as exc:
        logger.warning("briefing: no line (%s)", type(exc).__name__)
    finally:
        _writing.discard(day)


def card(now: datetime | None = None) -> dict:
    """The morning card for his stand, or {"show": False} outside the morning."""
    now = now or datetime.now(_zone())
    if not MORNING[0] <= now.hour < MORNING[1]:
        return {"show": False}
    if _facts["data"] is None or time.monotonic() - _facts["at"] > FACTS_TTL_S:
        _facts.update(data=gather(now), at=time.monotonic())
    facts, day = _facts["data"], now.date().isoformat()
    if day not in _lines and day not in _writing and facts:
        _writing.add(day)
        threading.Thread(target=_write_line, args=(day, facts), daemon=True).start()
    return {"show": bool(facts), "date": day, **facts, "line": _lines.get(day, "")}


def spoken(c: dict) -> str:
    """The card read aloud (its ▶): plain sentences."""
    parts = []
    if w := c.get("weather"):
        parts.append(f"It's {w['temps'].replace(' → ', ' to ')} today, {w['note'].lower().replace(' today', '')}.")
    if f := c.get("first"):
        parts.append(f"{f['title']} at {f['time']}, so leave by {f['leave']}.")
    if s := c.get("sleep"):
        parts.append(f"You slept {s['slept'].replace(' h ', ' hours ').replace(' m', ' minutes')}"
                     + (f", readiness {s['readiness']}." if s.get("readiness") is not None else "."))
    if c.get("line"):
        parts.append(c["line"])
    return " ".join(parts)


# The iPhone's Today widget (2026-12-24): the weather and the day's next timed event at any hour, cached as the card's
# facts are, so a widget refreshing every 15 minutes costs one weather and one calendar call per 5 minutes at most.
_today: dict[str, Any] = {"at": 0.0, "data": None}


def _events(now: datetime) -> list[dict]:
    try:
        import calendar_tool
        r = calendar_tool.calendar_events({"start_date": now.date().isoformat(), "days": 1, "timezone": str(_zone())})
        out = []
        for e in ((r.data or {}).get("events", []) if r.ok else []):
            if e.get("all_day") or not e.get("start"):
                continue
            start = datetime.fromisoformat(str(e["start"]))
            start = start if start.tzinfo else start.replace(tzinfo=_zone())
            out.append({"title": str(e.get("title") or "An event"), "start": start.isoformat(), "time": _clock(start)})
        return sorted(out, key=lambda e: e["start"])
    except Exception as exc:
        logger.info("briefing: no calendar for the widget (%s)", type(exc).__name__)
        return []


def today(now: datetime | None = None) -> dict:
    """{"weather": {...} | None, "next": {"title", "start", "time"} | None}: the next event still ahead of now."""
    now = now or datetime.now(_zone())
    if _today["data"] is None or time.monotonic() - _today["at"] > FACTS_TTL_S:
        _today.update(data={"weather": _weather(), "events": _events(now)}, at=time.monotonic())
    data = _today["data"]
    ahead = next((e for e in data["events"] if datetime.fromisoformat(e["start"]) > now), None)
    return {"weather": data["weather"], "next": ahead}
