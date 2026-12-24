"""THURSDAY watching, when he turns it on (2026-12-23): his phone's camera on the stand, glanced at now and then, and
what she saw kept as a few lines of text, never a picture.

The page decides when to look (a scene that changed, or every few minutes) and sends a small frame; a glance is one
short call to her own model (~85 tokens of image, ~0.15 s), only while nobody is talking. Each glance gives a count of
people and what's going on; a change goes into brain/watch_log.jsonl. Two or more people in view: she stops watching
and the log says only that someone else was here (his choice, 2026-12-23); she looks again every few minutes and
carries on once it's just him. The latest lines ride into her conversations as a private note (watch_note), so she
can ask how the pasta turned out instead of reciting a log."""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime

import httpx

logger = logging.getLogger("thursday.voice")
LOG_PATH = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "watch_log.jsonl")
KEEP_DAYS = 7
NOTE_HOURS = 3
NOTE_LINES = 12
PAUSE_S = 300  # someone else in view: no watching for this long, then one look to see if they've gone
GLANCE_TASK = (
    "A frame from his phone camera at home. Reply with JSON only: {\"people\": how many people are in view (0 if "
    "none), \"doing\": what is going on in a few plain words (what the person is doing, or the scene if nobody's "
    "there), \"notable\": one short thing worth remembering later (where something was put down, something new), or "
    "\"\"}. Only what you can see; never guess who someone is.")


def glance(jpeg_b64: str) -> dict:
    """What one frame shows: {"people": int, "doing": str, "notable": str}. Raises on a failed call."""
    from agent_stream import CHAT_URL, MODEL, OLLAMA_KEEP_ALIVE
    r = httpx.post(CHAT_URL, timeout=20, json={
        "model": MODEL, "stream": False, "think": False, "format": "json", "keep_alive": OLLAMA_KEEP_ALIVE,
        "messages": [{"role": "user", "content": GLANCE_TASK, "images": [jpeg_b64]}], "options": {"num_predict": 80}})
    r.raise_for_status()
    got = json.loads((r.json().get("message") or {}).get("content") or "{}")
    try:
        people = max(0, int(got.get("people") or 0))
    except (TypeError, ValueError):
        people = 0
    return {"people": people, "doing": " ".join(str(got.get("doing") or "").split())[:120],
            "notable": " ".join(str(got.get("notable") or "").split())[:160]}


def _rows(since_s: float) -> list[dict]:
    try:
        with open(LOG_PATH, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        return []
    cut = time.time() - since_s
    return [r for r in rows if r.get("at", 0) >= cut]


def _write(text: str, now: float) -> None:
    rows = _rows(KEEP_DAYS * 86400) + [{"at": now, "text": text}]
    tmp = LOG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    os.replace(tmp, LOG_PATH)


def record(g: dict, now: float | None = None) -> str:
    """Keep what changed. Returns "pause" (someone else in view), "away" (nobody) or "seen"."""
    now = now or time.time()
    last = (_rows(KEEP_DAYS * 86400)[-1:] or [{"text": ""}])[0]["text"]
    if g["people"] >= 2:
        if last != "Someone else was here.":
            _write("Someone else was here.", now)  # nothing about them: who, what, what they did
        return "pause"
    if g["people"] == 0:
        if last != "Nobody in view.":
            _write("Nobody in view.", now)
        return "away"
    text = g["doing"].rstrip(".") + "." if g["doing"] else ""
    if g["notable"]:
        text = f"{text} {g['notable'].rstrip('.')}.".strip()
    if text and text != last:
        _write(text, now)
    return "seen"


def watch_note(tz=None) -> str:
    """Her last few hours of glances, for the start of his turn: private, hers, not to be recited."""
    rows = _rows(NOTE_HOURS * 3600)[-NOTE_LINES:]
    if not rows:
        return ""
    lines = "\n".join(f"- {datetime.fromtimestamp(r['at'], tz).strftime('%-I:%M %p')}: {r['text']}" for r in rows)
    return ("(Private note to yourself, not from him; never answer or mention it: what you've seen through his camera "
            f"lately, your own glances, oldest first:\n{lines}\nUse it like someone who was in the room: never recite "
            "it, never mention watching or a log; ask about it or bring it up only when it fits.)")


# --- speaking up from what she's seen (2026-12-23) ------------------------------------------------------------
# Watching, she may say something unprompted, the way someone in the room would: a break after hours at the desk, a
# real thought about what he's doing, a hello when he's back. She decides (agent_stream.speak_up_line); code keeps it
# rare: at most once an hour and SPEAK_PER_DAY a day, considered at most every CONSIDER_EVERY_S, only when it's just
# him in view, never at night, never right after they talked, never while he seems to be on a call.
SPOKE_PATH = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "watch_spoke.json")
SPEAK_GAP_S = 3600
SPEAK_PER_DAY = 4
CONSIDER_EVERY_S = 600
QUIET_AFTER_TALK_S = 600
_ON_A_CALL = ("phone call", "on the phone", "on a call", "video call", "talking on", "zoom", "facetime")


def _spoke() -> list[float]:
    try:
        with open(SPOKE_PATH, encoding="utf-8") as f:
            got = json.load(f)
        return [float(t) for t in got] if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def may_speak(g: dict, last_talk_s: float, now: float | None = None) -> bool:
    """Whether to even ask her: the rules that keep unprompted words rare and well-timed."""
    now = now or time.time()
    said = _spoke()
    if g.get("people") != 1 or any(w in (g.get("doing") or "").lower() for w in _ON_A_CALL):
        return False
    if now - last_talk_s < QUIET_AFTER_TALK_S:
        return False
    if said and now - said[-1] < SPEAK_GAP_S:
        return False
    return sum(1 for t in said if now - t < 86400) < SPEAK_PER_DAY


def mark_spoke(now: float | None = None) -> None:
    now = now or time.time()
    keep = [t for t in _spoke() if now - t < 86400] + [now]
    with open(SPOKE_PATH, "w", encoding="utf-8") as f:
        json.dump(keep, f)
