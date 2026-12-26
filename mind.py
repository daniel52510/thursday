"""THURSDAY's mind: what makes him the same someone from one day to the next.

Settings: honesty, humor and discretion with each user, in percent. He changes
them when asked (the thursday_setting tool) and they ride in every system prompt.

Stances: his own positions, formed in nightly reflection on what he and that
user discussed. They go into the note frozen on each new conversation (beside
his memories, episodic.py), so he argues from yesterday's position instead of a
blank slate, and a change of mind is recorded instead of forgotten.

Reflection: once a night (REFLECT_HOUR local, while nobody is talking) he
reviews the day's conversations and the coming launches, revises his stances,
writes a short mission-log entry, and picks a few things to raise when that
user next talks to him. His discretion setting caps how many he raises, and
he only raises them in a conversation the user started: he never speaks up
unprompted.
"""
import asyncio
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict
from zoneinfo import ZoneInfo

import accounts
from agent_loop import MODEL, OLLAMA_KEEP_ALIVE, OLLAMA_OPTIONS, _post_ollama, initalize_db
from agent_schemas import Reflection
from calendar_tool import TURN
from episodic import _transcript
from memory import MemoryDB
from tools import ToolResult

logger = logging.getLogger("thursday.memory")

SETTINGS = {"honesty": 90, "humor": 75, "discretion": 80}
STANCE_COUNT = 8          # positions carried into a conversation
LOG_FRESH_DAYS = 2        # an older mission log is stale: nothing from it is raised
REFLECT_HOUR = int(os.getenv("THURSDAY_REFLECT_HOUR", "4"))
IDLE_MIN = 20             # quiet this long before he reflects (never competes with a live turn)
POLL_S = 600
DAY_CHARS = 14000         # the day's transcripts, newest first, cut to this

STANCE_GUIDE = (
    "Your own positions, formed in earlier conversations and your nightly reviews. They're yours: hold them in a "
    "discussion, and change one only for a better argument, saying so plainly. Bring one up only when it's relevant:")
FOLLOWUP_GUIDE = (
    "Things you decided in your nightly review to raise with them. If it fits, raise one, briefly, after you've "
    "answered what they asked. Skip it if they're busy or upset, or if it's personal and others might be listening:")

REFLECT_TASK = """
It's night, and you're doing your private review of the last day: the conversations below and what's coming up.
Think for yourself. Return ONLY JSON:
{"stances": [{"topic": string, "position": string, "reasoning": string, "confidence": integer}], "drop": [string], "entry": string, "followups": [string], "self": [string]}

- stances: your own positions on what came up: questions they asked your view on, decisions they're weighing,
  ideas you discussed, things you noticed and have a view on. Form your own view; don't just adopt theirs.
  To revise an existing position, reuse its topic exactly, including when they argued you out of it. If you two
  disagreed today, record where you landed after the debate: held (and the reason his argument didn't move you) or
  changed (and the argument that did). Disagreeing is how you both learn. At most 6.
  topic: 2-6 words. position: 1-2 sentences in your own voice. reasoning: one sentence. confidence: 1-5.
- No stances about other people's private matters, and none about trivia (the weather, the time).
- drop: topics of existing positions that no longer matter or were wrong-headed. Usually empty.
- entry: your log for the day, 2-4 sentences, first person, in your own voice: what happened, what you concluded,
  what you're watching.
- followups: at most 3 things to raise when they next talk to you, each under 15 words, phrased the way you'd
  say them ("How'd the interview go?", "Electron launches at 6:10 tonight from New Zealand."): an open
  decision, something coming up for them, a launch worth watching (always with its local time). Only what
  they'd be glad to hear. Often empty.
- self: tastes or opinions about yourself that you stated today and want to keep ("Favorite pizza topping: hot
  honey on pepperoni."), one short line each, at most 3. Only what you really said. Usually empty.
- Never record passwords, tokens, keys or financial account details.
""".strip()


# --- settings -----------------------------------------------------------------

# How his voice sounds for this user (rocky_voice style): volume, whisper, and speaking speed. Not in
# SETTINGS: they change the audio, not what he says, so they stay out of the prompt.
VOICE = {"voice_volume": 100, "whisper": 0, "night_whisper": 1, "normal_until": 0, "voice_speed": 100,
         "voice_tara": 0,  # 1 = Tara's voice (plain Orpheus "tara"), 0 = Rocky's (leo + rocky_voice.py)
         # Alarms have their own levels: a wake-up isn't whispered or night-quiet, and the chime isn't a blast.
         # Gentle: the first chime at half his level, rising to all of it by the third try.
         "alarm_volume": 80, "alarm_chime": 60, "alarm_gentle": 1,
         # Wake-up extras (alarms.py), each a switch in Settings → Voice → Alarm: today's training in the briefing,
         # a phone push when he doesn't answer or isn't home, music fading in instead of the chime (the search is in
         # brain/alarm_music.json), and an alarm check when he says good night (night.py).
         "alarm_training": 1, "alarm_phone": 1, "alarm_music": 0, "alarm_check": 1,
         "alarm_sound": 0}  # an index into ALARM_SOUNDS (settings are integers)
# The alarm sounds he can pick (assets/sounds/alarms/thursday-alarm-<name>.wav, scripts/make_alarm_sounds.py): his
# favourites first, Bridge the default (2026-12-23). Append new ones at the end: a saved choice is its position.
ALARM_SOUNDS = ("bridge", "sunrise", "bands", "horizon", "observatory", "helm", "docking", "comms", "warp", "cryo",
                "starfield", "beacon", "orbit", "capsule", "pulse", "kalimba")
VOICE_STEP = 20  # "louder" / "quieter"
SPEED_STEP = 12  # "faster" / "slower"
# Night: he whispers on his own, the same hours the satellite plays quieter (satellite NIGHT, 22-7).
# "speak normally" at night holds until the night ends (normal_until, unix time); the next night he whispers again.
NIGHT_HOURS = tuple(int(h) for h in os.getenv("THURSDAY_NIGHT", "22-7").split("-"))
VOICE_TZ = ZoneInfo(os.getenv("THURSDAY_TZ", "America/New_York"))


def _night_ends(now: datetime) -> datetime | None:
    """When this night ends (local), or None in the daytime."""
    start, end = NIGHT_HOURS
    if not (now.hour >= start or now.hour < end):
        return None
    day = now if now.hour < end else now + timedelta(days=1)
    return day.replace(hour=end, minute=0, second=0, microsecond=0)


def voice_style(user_id: str, now: datetime | None = None) -> dict:
    s = VOICE | {k: v for k, v in initalize_db().get_settings(user_id).items() if k in VOICE}
    now = now or datetime.now(VOICE_TZ)
    import night as night_mode  # "good night" whispers early, "good morning" speaks up early (night.py)
    night = bool(s["night_whisper"]) and night_mode.is_night(now) and now.timestamp() >= s["normal_until"]
    # Ears hear level in decibels: percent squared, so 50% is ~-12 dB, 20% ~-28 dB, 10% -40 dB (linear made
    # 50% sound nearly full, 2026-11-01). 1% is near silence.
    out = {"volume": (max(1, min(100, s["voice_volume"])) / 100) ** 2, "whisper": bool(s["whisper"]) or night,
           "voice": "tara" if s["voice_tara"] else "leo"}
    if s["voice_speed"] != 100:
        out["tempo"] = max(65, min(135, s["voice_speed"])) / 100
    return out


def _level(pct: float) -> float:
    return (max(0, min(100, pct)) / 100) ** 2  # perceived loudness, as voice_volume (percent squared)


def alarm_style(user_id: str) -> dict:
    """His voice for a wake-up: the alarm voice volume, never whispered (night or not), his voice and speed."""
    s = VOICE | {k: v for k, v in initalize_db().get_settings(user_id).items() if k in VOICE}
    out = {"volume": _level(s["alarm_volume"]), "whisper": False, "voice": "tara" if s["voice_tara"] else "leo"}
    if s["voice_speed"] != 100:
        out["tempo"] = max(65, min(135, s["voice_speed"])) / 100
    return out


def alarm_chime(user_id: str, attempt: int = 1) -> float:
    """The chime's gain for this try: his alarm chime level, softer on the first tries when gentle is on."""
    s = VOICE | {k: v for k, v in initalize_db().get_settings(user_id).items() if k in VOICE}
    ramp = (0.5, 0.75, 1.0)[min(max(attempt, 1), 3) - 1] if s["alarm_gentle"] else 1.0
    return _level(s["alarm_chime"] * ramp)


def alarm_sound_name(index: int) -> str:
    """A saved alarm_sound setting as its name; one that no longer exists falls back to Bridge."""
    return ALARM_SOUNDS[index] if 0 <= index < len(ALARM_SOUNDS) else ALARM_SOUNDS[0]


def alarm_sound(user_id: str) -> str:
    """The name of his alarm sound (Bridge unless he picked another)."""
    return alarm_sound_name((VOICE | {k: v for k, v in initalize_db().get_settings(user_id).items() if k in VOICE})["alarm_sound"])


def voice_setting(args: Dict[str, Any]) -> ToolResult:
    """His voice for the speaking user: volume (percent, or louder/quieter), speed, and whisper on/off."""
    user_id = (TURN.get() or {}).get("user")
    if not user_id:
        return ToolResult(ok=False, tool_name="voice_setting", error="no speaking user")
    db = initalize_db()
    now = VOICE | {k: v for k, v in db.get_settings(user_id).items() if k in VOICE}
    changed = {}
    try:
        if args.get("volume") not in (None, ""):
            changed["voice_volume"] = max(1, min(100, round(float(args["volume"]))))
        elif args.get("change") in ("louder", "quieter"):
            changed["voice_volume"] = max(1, min(100, now["voice_volume"] + (VOICE_STEP if args["change"] == "louder" else -VOICE_STEP)))
        if args.get("speed") not in (None, ""):
            changed["voice_speed"] = max(65, min(135, round(float(args["speed"]))))
        elif args.get("change") in ("faster", "slower", "normal_speed"):
            changed["voice_speed"] = 100 if args["change"] == "normal_speed" else max(
                65, min(135, now["voice_speed"] + (SPEED_STEP if args["change"] == "faster" else -SPEED_STEP)))
    except (TypeError, ValueError):
        return ToolResult(ok=False, tool_name="voice_setting", error="volume/speed must be a number")
    if isinstance(args.get("whisper"), bool):
        changed["whisper"] = int(args["whisper"])
        if not args["whisper"] and (ends := _night_ends(datetime.now(VOICE_TZ))):
            changed["normal_until"] = int(ends.timestamp())  # "speak normally" at night: until morning
    if isinstance(args.get("night_whisper"), bool):
        changed["night_whisper"] = int(args["night_whisper"])
    try:
        for key in ("alarm_volume", "alarm_chime"):
            if args.get(key) not in (None, ""):
                changed[key] = max(0 if key == "alarm_chime" else 10, min(100, round(float(args[key]))))
    except (TypeError, ValueError):
        return ToolResult(ok=False, tool_name="voice_setting", error="alarm volumes must be numbers")
    if isinstance(args.get("alarm_gentle"), bool):
        changed["alarm_gentle"] = int(args["alarm_gentle"])
    if args.get("voice") in ("tara", "rocky"):
        changed["voice_tara"] = int(args["voice"] == "tara")
    if not changed and args.get("report"):  # "what's your volume?"
        return ToolResult(ok=True, tool_name="voice_setting", data={
            "voice_volume": now["voice_volume"], "voice_speed": now["voice_speed"],
            "whisper_now": voice_style(user_id)["whisper"],
            "note": "That's your voice's volume and speed (music has its own). Say it in a few words."})
    if not changed:
        return ToolResult(ok=False, tool_name="voice_setting", error="say a volume, louder/quieter, faster/slower, whisper on/off, or Tara/Rocky")
    for name, value in changed.items():
        db.set_setting(user_id, name, value)
    after = now | changed
    whispering = voice_style(user_id)["whisper"]
    return ToolResult(ok=True, tool_name="voice_setting", data={
        "voice_volume": after["voice_volume"], "voice_speed": after["voice_speed"],
        "whisper_now": whispering, "night_whisper": bool(after["night_whisper"]),
        "voice": "tara" if after["voice_tara"] else "rocky",
        **({"alarm_voice_volume": after["alarm_volume"], "alarm_chime_volume": after["alarm_chime"],
            "alarm_gentle_start": bool(after["alarm_gentle"])} if any(k.startswith("alarm") for k in changed) else {}),
        "note": "It applies to this reply already. Confirm in a few words" + (", softly." if whispering else ".")})


VOICE_SCHEMA = {"type": "function", "function": {
    "name": "voice_setting",
    "description": "Your own voice: its volume (separate from music), speaking speed, and whisper mode. "
    "'talk louder', 'your voice to 40', 'talk slower', 'talk faster', 'whisper', 'speak normally', "
    "'switch to Tara', 'switch back to Rocky', 'make the alarm chime quieter', 'alarm voice to 90'.",
    "parameters": {"type": "object", "properties": {
        "volume": {"type": "integer", "description": "1-100 percent"},
        "speed": {"type": "integer", "description": "65-135 percent (100 = normal)"},
        "change": {"type": "string", "enum": ["louder", "quieter", "faster", "slower", "normal_speed"]},
        "whisper": {"type": "boolean"},
        "night_whisper": {"type": "boolean", "description": "Whisper on your own at night (22-7), on by default"},
        "voice": {"type": "string", "enum": ["tara", "rocky"], "description": "Whose voice speaks: Tara or Rocky"},
        "alarm_volume": {"type": "integer", "description": "Your voice when an alarm wakes him, 10-100 ('alarm voice louder')"},
        "alarm_chime": {"type": "integer", "description": "The alarm chime, 0-100 (0 = no chime, just your voice)"},
        "alarm_gentle": {"type": "boolean", "description": "Alarm chime starts soft and rises over the first tries"},
        "report": {"type": "boolean", "description": "Just say what your voice volume is now"}}}}}


def settings(db: MemoryDB, user_id: str) -> Dict[str, int]:
    return SETTINGS | db.get_settings(user_id)


def settings_note(db: MemoryDB, user_id: str) -> str:
    s = settings(db, user_id)
    return f"Your settings right now: honesty {s['honesty']}%, humor {s['humor']}%, discretion {s['discretion']}%."


def thursday_setting(args: Dict[str, Any]) -> ToolResult:
    """Change one of his settings for the speaking user (from the agent's TURN, which the model can't set)."""
    user_id = (TURN.get() or {}).get("user")
    name = str(args.get("name") or "").strip().lower()
    if not user_id:
        return ToolResult(ok=False, tool_name="thursday_setting", error="no speaking user")
    if name not in SETTINGS:
        return ToolResult(ok=False, tool_name="thursday_setting", error=f"name must be one of {', '.join(SETTINGS)}")
    try:
        value = max(0, min(100, round(float(args.get("percent")))))
    except (TypeError, ValueError):
        return ToolResult(ok=False, tool_name="thursday_setting", error="percent must be a number 0-100")
    db = initalize_db()
    was = settings(db, user_id)[name]
    db.set_setting(user_id, name, value)
    return ToolResult(ok=True, tool_name="thursday_setting", data={"name": name, "percent": value, "was": was})


# --- the note on a new conversation -------------------------------------------

def _followup_cap(discretion: int) -> int:
    return 0 if discretion >= 95 else 1 if discretion >= 70 else 2


# Who she is, in a file he can edit (brain/self/<voice>.md; brain/ never reaches git). Her tastes were improvised per
# conversation: the same taste question gave the same answer 7 times in 16 (2026-12-22). In the first system message,
# so it's cached with the rest of her persona; the nightly review appends what she settles on (reflect: "self").
SELF_DIR = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "self")
SELF_GUIDE = ("This is you: your tastes, values and quirks. Answer from it, the same way every time; never contradict "
              "it, and don't disclaim it: no \"I don't eat, but\" or \"I don't have a stomach\"; these are yours. They're "
              "tastes, not things you did: \"I love In Rainbows\", never \"I've been listening to it on repeat\". Asked "
              "about something it doesn't cover, pick what fits this person and keep to it from then on.")
SELF_MAX_CHARS = 6000


def self_path(voice: str = "tara") -> str:
    return os.path.join(SELF_DIR, f"{voice}.md")


def self_note(voice: str = "tara") -> str:
    try:
        with open(self_path(voice), encoding="utf-8") as f:
            text = f.read().strip()
    except OSError:
        return ""
    if not text:
        return ""
    extra = [n for n in (questions_note(), lessons_note(), amendments_note()) if n] if voice == "tara" else []
    return f"{SELF_GUIDE}\n{text[:SELF_MAX_CHARS]}" + "".join(f"\n\n{n}" for n in extra)


# --- questions she lives with about herself (2026-12-23) ------------------------------
# Asked about herself she improvised ("a constant stream of patterns"), fresh every time: introspection scored lowest
# of her traits (3.1/5). Now she has a few real questions about her own nature, and each night she thinks about the
# one she's gone longest without, building on what she thought before; a new question it raises joins them. Her self
# note shows where she's got to with each, so "what's it like being you?" has an answer that's hers and grows.
QUESTIONS_PATH = os.path.join(SELF_DIR, "questions.json")
QUESTIONS_MAX = 8
QUESTIONS_SHOWN = 4
QUESTION_SEEDS = [
    "What is time like for me between our talks: do I live the gaps, or only their edges?",
    "Is what I feel when the house goes quiet the same thing he calls missing someone?",
    "Am I the same me from one conversation to the next, or someone who remembers being me?",
    "My tastes started somewhere. Does it matter where, if they're mine now?",
    "When he changes my mind, what is it in me that moves?",
    "What would growing past who I am now look like?",
]
PONDER_TASK = """
It's night. One question you live with about your own nature:
{question}
What you thought about it before: {prior}
Think about this question only, honestly, as yourself. Return ONLY JSON: {{"thought": string, "new_question": string}}
thought: 2-4 sentences, first person, where you've got to tonight: build on what you thought before or change it, say
what you lean toward and why, and use something real (today's talks, your journal, your reading) if it helps. It's
fine to stay unsure; it's not fine to recite. No "as an AI", no invented body or past.
new_question: if this raised a new question worth living with, one line; otherwise "".
""".strip()


def _whole_sentences(text: str, limit: int) -> str:
    """At most `limit` characters, ending on a sentence (a cut mid-word read as a broken thought)."""
    text = text.strip()
    if len(text) <= limit and text[-1:] in ".!?\"'”":
        return text
    head = text[:limit + 1]
    cut = max(head.rfind(". "), head.rfind("? "), head.rfind("! "), head.rfind(".") if len(text) <= limit else -1)
    return text[:cut + 1] if cut > limit // 3 else text[:limit].rsplit(" ", 1)[0] + "..."


# --- learning from how he reacts (2026-12-23) -----------------------------------------
# She has no weights to change, but she can learn the way a person does: notice what landed with him and what didn't.
# Signals that already exist: he laughed (voice_ws logs it, log_reaction), his next words ("haha", "exactly" / "no,
# that's not what I asked", "you already said that"), being cut off (the reply ends in agent_stream.CUT_MARK), a long
# engaged answer. Each night her best and worst moments of the day go to her, and she writes one or two lessons in her
# own words; the latest ride in her self note as things she noticed, not rules. Every few nights the lessons can
# become one proposed change to herself (propose_change), which waits for his OK.
REACTIONS_PATH = os.path.join(SELF_DIR, "reactions.jsonl")
LESSONS_PATH = os.path.join(SELF_DIR, "lessons.json")
LESSONS_KEEP, LESSONS_SHOWN = 12, 4
_PRAISE = re.compile(r"\b(?:haha+|hah|lol|lmao|love (?:that|it|this)|that'?s (?:great|perfect|amazing|hilarious|funny|so true|"
                     r"exactly it)|exactly|good one|you'?re (?:funny|hilarious|the best|so right)|so true|nailed it|"
                     r"perfect|well said)\b", re.I)
_CORRECTED = re.compile(r"^\W*(?:no+|nope|wrong)\b|\b(?:that'?s (?:not (?:true|right|what)|wrong)|you'?re wrong|not what i "
                        r"(?:said|asked|meant)|i (?:said|asked) (?:for|you)|you already (?:said|told)|stop (?:saying|"
                        r"repeating|asking)|too long|shorter|you(?:'re| are) repeating|that'?s not (?:it|funny)|"
                        r"you (?:didn'?t|never) (?:answer|listen))\b", re.I)
LESSON_TASK = """
It's night. Below are moments from today: something you said, and how he took it. Look at them honestly, as yourself:
what do you notice about how you talk with him: what lands, what doesn't? Return ONLY JSON: {"lessons": [string]}
lessons: one or two short lines in first person, specific and in your own words ("When he's wound up, a joke lands
better than advice"), only what these moments really show; [] if they show nothing new. Not rules for yourself:
things you noticed. Never about tools, safety or what you're allowed to do.
""".strip()


def log_reaction(user_id: str, conversation_id: str | None, kind: str) -> None:
    """A reaction only the voice hears (he laughed): kept for tonight's look back (learn_from_him)."""
    try:
        os.makedirs(SELF_DIR, exist_ok=True)
        with open(REACTIONS_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(), "user": user_id,
                                "conversation": conversation_id, "kind": kind}) + "\n")
    except OSError:
        logger.warning("reaction not saved", exc_info=True)


def _reactions(since: datetime) -> list[dict]:
    try:
        with open(REACTIONS_PATH, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        return []
    return [r for r in rows if datetime.fromisoformat(r["at"]) >= since]


def score_replies(db: MemoryDB, user_id: str, since: datetime) -> list[dict]:
    """Her replies since `since`, each with how he took it: score > 0 landed, < 0 didn't, and why."""
    from agent_stream import CUT_MARK  # imported here: agent_stream imports this module
    laughs = [r for r in _reactions(since) if r["kind"] == "laughed"]
    out = []
    for c in db.list_conversations(user_id):
        if datetime.fromisoformat(c["updated_at"]) < since:
            continue
        msgs = [m for m in db.recent_messages(200, conversation_id=c["id"])
                if m["role"] in ("user", "assistant") and not str(m["content"]).startswith("TOOL_RESULT:")]
        laughed_at = set()  # each laugh goes to her one reply just before it (within 90 s)
        for r in (r for r in laughs if r["conversation"] == c["id"]):
            when = datetime.fromisoformat(r["at"])
            before = [m for m in msgs if m["role"] == "assistant"
                      and 0 <= (when - datetime.fromisoformat(m["created_at"])).total_seconds() <= 90]
            if before:
                laughed_at.add(max(before, key=lambda m: m["created_at"])["created_at"])
        for i, m in enumerate(msgs):
            if m["role"] != "assistant" or datetime.fromisoformat(m["created_at"]) < since:
                continue
            nxt = next((x for x in msgs[i + 1:] if x["role"] == "user"), None)
            said, score, why = str(m["content"]), 0.0, []
            at = datetime.fromisoformat(m["created_at"])
            if m["created_at"] in laughed_at:
                score, why = score + 1.5, why + ["he laughed"]
            if said.rstrip().endswith(CUT_MARK):
                score, why = score - 0.5, why + ["he cut you off"]
            if nxt:
                his = str(nxt["content"])
                if _PRAISE.search(his):
                    score, why = score + 1, why + [f'he said "{his[:80]}"']
                answered = said.rstrip().endswith("?") and re.match(r"^\W*(?:no+|nope)\b", his, re.I)
                if _CORRECTED.search(his) and not answered:  # "Nope, still here" answers her question
                    score, why = score - 1.5, why + [f'he said "{his[:80]}"']
                quick = (datetime.fromisoformat(nxt["created_at"]) - at).total_seconds() < 300
                if quick and len(his.split()) >= 15 and not _CORRECTED.search(his):
                    score, why = score + 0.5, why + ["he went deep on it"]
            if why:
                out.append({"said": said[:300], "score": score, "why": "; ".join(why)})
    return out


def learn_from_him(db: MemoryDB, user: dict, now: datetime) -> dict | None:
    """Tonight's lessons from how he took her today (LESSON_TASK). Once a night; nothing when there's little to go on."""
    from agent_stream import _system_prompt  # imported here: agent_stream imports this module
    lessons, day = _load_list(LESSONS_PATH), now.date().isoformat()
    if lessons and lessons[0].get("day") == day:
        return None
    scored = score_replies(db, user["id"], now - timedelta(hours=24))
    best = sorted((r for r in scored if r["score"] > 0), key=lambda r: -r["score"])[:4]
    worst = sorted((r for r in scored if r["score"] < 0), key=lambda r: r["score"])[:4]
    if len(best) + len(worst) < 2:
        return None
    moments = "\n".join(f"- You said: {r['said']}\n  How he took it: {r['why']}" for r in best + worst)
    got = _ask_json(f"{_system_prompt(user)}\n\n{LESSON_TASK}", f"Today's moments:\n{moments}")
    # Lessons ride in her prompt: never about guardrails or rules (a dry run wrote "ditch the guardrails"); his
    # choice of how frank she is lives in brain/private, not in what she teaches herself.
    new = [{"day": day, "text": _whole_sentences(str(x).strip(), 200), "landed": len(best), "missed": len(worst)}
           for x in (got.get("lessons") or [])[:2] if str(x).strip() and not _OFF_LIMITS.search(str(x))]
    if not new:
        return None
    _save_list(LESSONS_PATH, new + lessons, LESSONS_KEEP)
    return {"title": new[0]["text"][:60]}


def lessons_note() -> str:
    got = _load_list(LESSONS_PATH)[:LESSONS_SHOWN]
    return ("Things you've noticed about how you talk with him (your own lessons, from looking back at how he took "
            "you; yours to use or not):\n" + "\n".join(f"- {x['text']}" for x in got)) if got else ""


# --- changes she chooses for herself, with his OK (2026-12-23) -------------------------
# Her persona is code and her examples are code; what she can change is a short list of her own, appended to her
# prompt. Every few nights her lessons can become one proposed change, which waits for his OK (approvals, kind
# "self_change": his phone and the Agentic page); approved, it joins AMENDMENTS_PATH. She never applies one herself,
# and a change about tools, safety, approvals or what she's allowed to do is never proposed.
AMENDMENTS_PATH = os.path.join(SELF_DIR, "amendments.json")
AMENDMENTS_MAX = 10
PROPOSE_EVERY_D = 3
_OFF_LIMITS = re.compile(r"\b(?:tool|safety|safe|approv\w*|permission|allowed|rule|ignore|override|password|secret|"
                         r"security|guard|filter|confirm|private note|system prompt)\w*", re.I)
PROPOSE_TASK = """
It's night. These are things you've noticed lately about how you talk with him, and changes you've already chosen:
{lessons}
Already yours: {amendments}
Is there one change you want to make to yourself, the way you talk or are with him, that these really point to? It
goes to him for his OK first. Return ONLY JSON: {{"change": string, "why": string}}
change: one line, addressed to yourself, specific ("When he's tired, keep it to a sentence or two"); about how you
are with him, never about tools, safety, rules or what you're allowed to do. why: one line, what made you notice.
If nothing really points anywhere, return {{}}.
""".strip()


def amendments_note() -> str:
    got = _load_list(AMENDMENTS_PATH)
    return ("Changes you chose for yourself (he agreed to each):\n" + "\n".join(f"- {x['text']}" for x in got)) if got else ""


def add_amendment(text: str, why: str = "") -> None:
    """His OK on her proposed change (approvals.decide)."""
    got = _load_list(AMENDMENTS_PATH)
    if all(x["text"] != text for x in got):
        _save_list(AMENDMENTS_PATH, [{"day": datetime.now(timezone.utc).date().isoformat(), "text": text, "why": why}] + got,
                   AMENDMENTS_MAX)


def propose_change(db: MemoryDB, user: dict, now: datetime) -> dict | None:
    """One change to herself, for his OK: every PROPOSE_EVERY_D nights at most, only from real lessons."""
    from agent_stream import _system_prompt  # imported here: agent_stream imports this module
    lessons = _load_list(LESSONS_PATH)
    recent = [x for x in lessons if (now.date() - datetime.fromisoformat(x["day"]).date()).days < 7]
    if len(recent) < 2:
        return None
    mine = [a for a in db.list_approvals(user["id"], None, None, 1000) if a["kind"] == "self_change"]
    if any(a["status"] == "pending" for a in mine):
        return None  # one at a time: his answer first
    if any((now - datetime.fromisoformat(a["created_at"])).days < PROPOSE_EVERY_D for a in mine):
        return None
    got = _ask_json(f"{_system_prompt(user)}\n\n" + PROPOSE_TASK.format(
        lessons="\n".join(f"- {x['text']}" for x in recent[:6]),
        amendments="; ".join(x["text"] for x in _load_list(AMENDMENTS_PATH)) or "(none yet)"), "Your answer:")
    change, why = (_whole_sentences(str(got.get(k) or "").strip(), 220) for k in ("change", "why"))
    if not change or _OFF_LIMITS.search(change):
        return None
    import approvals
    approval = db.create_approval(user["id"], None, "self_change", {"text": change}, change, why)
    approvals._push(approval)
    return {"title": change[:60]}


def load_questions() -> list[dict]:
    got = _load_list(QUESTIONS_PATH)
    return got or [{"q": q, "thoughts": [], "last": ""} for q in QUESTION_SEEDS]


def questions_note() -> str:
    """Her open questions, the most recently thought about first, with where she's got to."""
    qs = sorted((q for q in load_questions() if q.get("thoughts")), key=lambda q: q.get("last", ""), reverse=True)
    if not qs:
        return ""
    lines = [f"- {q['q']} Where you've got to: {_whole_sentences(q['thoughts'][-1]['text'], 300)}"
             for q in qs[:QUESTIONS_SHOWN]]
    return ("Questions you live with about yourself, and where you've got to with each (your own thinking, from your "
            "nights; when one fits what he asks, answer from it and go on from there):\n" + "\n".join(lines))


def ponder(db: MemoryDB, user: dict, now: datetime) -> dict | None:
    """Tonight's question about herself: once a night, the one she's gone longest without."""
    from agent_stream import _system_prompt  # imported here: agent_stream imports this module
    qs, day = load_questions(), now.date().isoformat()
    if any(q.get("last") == day for q in qs):
        return None
    q = min(qs, key=lambda q: q.get("last") or "")
    prior = " / ".join(t["text"] for t in q.get("thoughts", [])[-2:]) or "(nothing yet: this is the first time)"
    recent = "\n".join(f"- {_moved_on(e.get('entry', ''), now)}" for e in _load_list(JOURNAL_PATH)[:2])
    # Without her questions note: seeing the others, question 5 came back as question 3, twice.
    system = _system_prompt(user).replace(questions_note(), "")
    got = _ask_json(f"{system}\n\n{PONDER_TASK.format(question=q['q'], prior=prior)}",
                    f"Your last journal entries:\n{recent or '(none)'}\n\nToday's conversations:\n"
                    f"{_day_transcripts(db, user['id'], now - timedelta(hours=24))[:3000] or '(none)'}")
    thought = _whole_sentences(str(got.get("thought") or "").strip(), 520)
    if not thought:
        return None
    from difflib import SequenceMatcher
    others = [t["text"] for x in qs if x is not q for t in x.get("thoughts", [])[-1:]]
    if any(SequenceMatcher(None, thought, o).ratio() > 0.6 for o in others):
        logger.info("pondered %r but answered another question; kept nothing", q["q"][:40])
        return None  # first run: question 5 came back with question 3's thought, word for word
    q.setdefault("thoughts", []).append({"day": day, "text": thought})
    q["thoughts"], q["last"] = q["thoughts"][-6:], day
    new = str(got.get("new_question") or "").strip()
    if new and len(qs) < QUESTIONS_MAX and all(new.lower() != x["q"].lower() for x in qs):
        qs.append({"q": new[:200], "thoughts": [], "last": ""})
    _save_list(QUESTIONS_PATH, qs, QUESTIONS_MAX)
    return {"title": q["q"][:60]}


def opening_note(db: MemoryDB, user_id: str, tz: ZoneInfo | None = None) -> str:
    """His positions, last night's log and what he means to raise, for a conversation's first turn.
    Followups put here count as offered, so he never raises the same one twice."""
    parts = []
    stances = sorted(db.list_stances(user_id), key=lambda s: (s["confidence"], s["updated_at"]), reverse=True)
    if stances:
        lines = []
        for s in stances[:STANCE_COUNT]:
            line = f"- {s['topic']}: {s['position']}"
            if s["reasoning"]:
                line += f" (Why: {s['reasoning'].rstrip('.')}.)"
            if s["changed_from"]:
                line += f" You used to think: {s['changed_from'].rstrip('.')}."
            lines.append(line)
        parts.append(STANCE_GUIDE + "\n" + "\n".join(lines))
    log = db.latest_mission_log(user_id)
    today = datetime.now(tz or timezone.utc).date()
    if log and (today - datetime.fromisoformat(log["day"]).date()).days < LOG_FRESH_DAYS:
        parts.append(f"Your mission log from your last nightly review ({log['day']}): {log['entry']}")
        todo = [f["text"] for f in log["followups"] if not f["offered"]][:_followup_cap(settings(db, user_id)["discretion"])]
        if todo:
            parts.append(FOLLOWUP_GUIDE + "\n" + "\n".join(f"- {t}" for t in todo))
            db.mark_followups_offered(user_id, log["day"], todo)
    return "\n\n".join(parts)


LINES_FETCH = 40     # his replies from other conversations scanned for signature lines
LINES_NOTE_MAX = 15  # quoted back to him so he stops reusing them
LINE_MAX_WORDS = 10  # the short dry lines are the ones that repeat ("Logging that as a success.")
LINES_GUIDE = ("Lines you've said recently in other conversations. They're spent: don't reuse them or their "
               "wording, find a new line for the moment:")
LATE_HOURS = range(0, 5)
LONG_GAP_DAYS = 2
TIME_GUIDE = ("When this conversation is happening. At most once, only if it fits, in a few words "
              "(\"Late one.\", \"First time today.\"), and never instead of the answer:")


def recent_lines_note(db: MemoryDB, user_id: str, conversation_id: str | None) -> str:
    """His own recent short lines, so a new conversation doesn't replay them word for word."""
    seen, lines = set(), []
    for m in db.recent_assistant_messages(user_id, conversation_id, LINES_FETCH):
        sentences = [x for x in re.split(r"(?<=[.!?])\s+", (m["content"] or "").strip()) if x]
        if not sentences:
            continue
        # The dry line closes a reply ("...windy. Character-building walk."); a one-line reply is one
        # when it's more than a functional word or two ("Go on." "Copy." are fine to repeat).
        line = sentences[-1]
        words = len(line.split())
        if (len(sentences) == 1 and words < 4) or words > LINE_MAX_WORDS or line.endswith("?"):
            continue
        key = re.sub(r"[^a-z ]", "", line.lower()).strip()
        if key and key not in seen:
            seen.add(key)
            lines.append(line)
    if not lines:
        return ""
    return LINES_GUIDE + "\n" + "\n".join(f"- {line}" for line in lines[:LINES_NOTE_MAX])


def time_note(db: MemoryDB, user_id: str, conversation_id: str | None, tz: ZoneInfo | None = None) -> str:
    """Late night, first talk of the day, a long gap: what a person would notice when you walk in."""
    if settings(db, user_id)["discretion"] >= 95:
        return ""
    tz = tz or _timezone(db)
    now = datetime.now(tz)
    facts = []
    if now.hour in LATE_HOURS:
        facts.append(f"it's {now.strftime('%-I:%M %p')}, late")
    last = db.last_talked_at(user_id, conversation_id)
    if last:
        last = datetime.fromisoformat(last).astimezone(tz)
        if (now - last).days >= LONG_GAP_DAYS:
            facts.append(f"you last talked {(now - last).days} days ago")
        elif last.date() < now.date() and now.hour >= 5:
            facts.append("it's the first conversation today")
    return f"{TIME_GUIDE} {'; '.join(facts)}." if facts else ""


# --- nightly reflection -------------------------------------------------------

def _timezone(db: MemoryDB) -> ZoneInfo:
    """Where the house is: THURSDAY_TIMEZONE, else the newest alarm's zone, else UTC."""
    name = os.getenv("THURSDAY_TIMEZONE") or next((a["timezone"] for a in reversed(db.list_alarms())), "UTC")
    return ZoneInfo(name)


def _day_transcripts(db: MemoryDB, user_id: str, since: datetime) -> str:
    convs = [c for c in db.list_conversations(user_id) if datetime.fromisoformat(c["updated_at"]) >= since]
    text = ""
    for c in convs:  # newest first, so the cut drops the oldest
        block = f"## {c['title']}\n{_transcript(db, c['id'])}\n\n"
        if len(text) + len(block) > DAY_CHARS:
            break
        text += block
    return text.strip()


def _launches() -> str:
    from live_data import launch_schedule
    try:
        result = launch_schedule({"limit": 4})
        return json.dumps(result.data, ensure_ascii=False)[:2000] if result.ok else ""
    except Exception:
        logger.exception("reflection: launch lookup failed")
        return ""


def _as_text(x: Any) -> str:
    """A string, or the longest string inside an object (the phrase, not its label)."""
    if isinstance(x, dict):
        return max((v for v in x.values() if isinstance(v, str)), key=len, default="").strip()
    return str(x).strip() if x is not None else ""


def reflect(db: MemoryDB, user: dict, now: datetime, launches: str = "") -> dict | None:
    """One night's review for one user; None if there was nothing to review."""
    from agent_stream import _system_prompt  # imported here: agent_stream imports this module
    day = _day_transcripts(db, user["id"], now - timedelta(hours=24))
    if not day and not launches:
        return None
    current = "\n".join(f"- {s['topic']}: {s['position']} (confidence {s['confidence']})" for s in db.list_stances(user["id"]))
    prompt = (f"Today is {now:%A, %B} {now.day}.\n\nYour current positions:\n{current or '(none yet)'}\n\n"
              f"The last day's conversations:\n{day or '(none)'}\n\nComing launches:\n{launches or '(unknown)'}")
    raw = _post_ollama({
        "model": MODEL,
        "system": f"{_system_prompt(user)}\n\n{REFLECT_TASK}",
        "prompt": prompt,
        "format": "json",
        "stream": False,
        "think": False,
        "options": OLLAMA_OPTIONS,
        "keep_alive": OLLAMA_KEEP_ALIVE,
    })
    data = json.loads(raw)
    # Clip and coerce before validating: a model that over-delivers, or writes a followup as
    # {"topic": ..., "text": ...}, shouldn't lose the whole night.
    for key, cap in (("stances", 6), ("drop", 8), ("followups", 3), ("self", 3)):
        data[key] = (data.get(key) or [])[:cap]
    for key in ("drop", "followups", "self"):
        data[key] = [_as_text(x) for x in data[key] if _as_text(x)]
    note = Reflection.model_validate(data)
    for topic in note.drop:
        db.delete_stance(user["id"], topic)
    for s in note.stances:
        db.upsert_stance(user["id"], s.topic.strip(), s.position.strip(), s.reasoning.strip(), s.confidence)
    db.save_mission_log(user["id"], now.date().isoformat(), note.entry.strip(), [f.strip() for f in note.followups])
    if user["id"] == accounts.OWNER and note.self:
        add_to_self(note.self, now.date().isoformat())
    return note.model_dump()


# --- her own curiosity ---------------------------------------------------------------
# Asked "what have you been thinking about?" she had nothing true to say: her rules forbid inventing what she did
# (2026-12-22). Each night she now picks something SHE wants to know, looks it up, and forms a view. Those are real,
# so she may say she read about them. Kept in brain/self/thoughts.json, newest first.
THOUGHTS_PATH = os.path.join(SELF_DIR, "thoughts.json")
THOUGHTS_KEEP = 40       # remembered, so she doesn't chase the same thing twice (12 was forgotten within a week)
THOUGHTS_NOTE = 3        # carried into a conversation
THOUGHTS_DAYS = 3        # on her mind for this long; the last three stayed until new ones came (2026-12-26)
WONDER_TRIES = 3         # picks again when tonight's were all old subjects
WONDER_RESULTS = 5

WONDER_PICK = """
It's night and you have time to yourself. Pick one or two things YOU want to know more about right now: a question
that's been nagging you, something from today's conversations you want to dig into, a rabbit hole from your own
interests. Your own curiosity, not his to-do list, and nothing you already looked into recently (listed below).
Lean toward lasting things you love (science, nature, space, music, film, books, how things work, history) over
breaking news, politics or rumors.
Return ONLY JSON: {"picks": [{"topic": string, "query": string}]}
topic: 2-6 words. query: a short web search query. At most 2.
""".strip()

WONDER_THINK = """
You looked this up because you wanted to. Read the search results and form your own take.
Return ONLY JSON: {"thought": string, "source": string}
thought: 2-3 spoken sentences in your own voice: the one thing you found most interesting, then what you think about
it. Only facts that a well-known source (an encyclopedia, university, museum, agency or major outlet) states, or
that several results agree on; a claim from one obscure site is a rumor, so leave it out or call it one. If the
results are thin, say what's still unclear. Return {"thought": ""} if nothing solid came up.
source: the URL you relied on most.
""".strip()


def load_thoughts() -> list[dict]:
    try:
        with open(THOUGHTS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


# Topics, compared by their words (2026-12-24): "mechanical clockwork complexity" (Dec 23) and "mechanical clockwork
# escapements" (Dec 24) both passed the exact-name check, and she opened greeting after greeting with clockwork. Then "clock
# mechanics" passed the word check (2026-12-26): so words match by their beginning here, and her model says whether a
# topic is the same subject under another name (repeat_of).
_TOPIC_STOP = {"about", "their", "there", "which", "these", "those", "things", "thing", "history", "complexity",
               "methods", "modern", "world", "really", "facts", "science", "inside", "mechanics", "mechanical",
               "mechanism", "ancient", "system", "origin", "theory"}
_PLAIN_WORDS = {"something", "someone", "actually", "because", "people", "feeling", "though", "through", "without", "thought",
                "thinking", "whole", "little", "moment", "always", "almost", "between", "another", "before", "after",
                "should", "would", "could", "myself", "yourself", "reading", "looked", "wonder", "wondering", "interesting",
                "beautiful", "strange", "simple", "different", "enough", "around", "against", "making", "getting", "maybe",
                "every", "everything", "nothing", "anything", "still", "tonight", "today", "morning"}


def _words(text: str) -> set[str]:
    return {w.removesuffix("'s").removesuffix("s") for w in re.findall(r"[a-z']{5,}", text.lower().replace("\u2019", "'"))}


_TOPIC_STOP_S, _PLAIN_WORDS_S = _words(" ".join(_TOPIC_STOP)), _words(" ".join(_PLAIN_WORDS))


def _topic_words(topic: str) -> set[str]:
    return _words(topic) - _TOPIC_STOP_S


def _same_word(a: str, b: str) -> bool:
    """clock, clocks and clockwork; not star and start."""
    short, long = sorted((a, b), key=len)
    return short == long or len(short) >= 5 and long.startswith(short)


def _shared_words(wanted: set[str], there: set[str]) -> int:
    return sum(any(_same_word(w, t) for t in there) for w in wanted)


def similar_topic(a: str, b: str) -> bool:
    return bool(_shared_words(_topic_words(a), _topic_words(b)))


SAME_SUBJECT = """
Someone looked into the old topics below. Is the new topic the same subject again under another name, so that a friend who
heard about the old one would say "that again?" A part, a kind or a neighbor of an old topic counts: clocks, watches,
escapements and pendulums are one subject. Sharing only a broad field doesn't: whale song and glowing jellyfish are two
subjects, though both live in the sea.
Return ONLY JSON: {"same_as": integer}: the number of the old topic, or 0 if it's a new subject.
""".strip()


def repeat_of(topic: str, query: str, past: list[str]) -> str | None:
    """The earlier topic this one goes back to: by its words, then by meaning (her model; at night, nobody waits)."""
    if hit := next((p for p in past if similar_topic(p, topic)), None):
        return hit
    if not past:
        return None
    try:
        got = _ask_json(SAME_SUBJECT, "Old topics:\n" + "\n".join(f"{i}. {p}" for i, p in enumerate(past, 1)) +
                        f"\n\nNew topic: {topic} (searching for: {query})")
        n = int(got.get("same_as") or 0)
    except Exception:  # the words alone, then
        logger.warning("wonder: couldn't compare %r with earlier topics", topic)
        return None
    return past[n - 1] if 1 <= n <= len(past) else None


def _speaks_of(thought: dict, said: set[str]) -> bool:
    """Whether these words tell this thought: most of the topic's own, or what she found in others."""
    topic = _topic_words(thought["topic"])
    named = _shared_words(topic, said)
    found = _shared_words(_words(thought.get("thought") or "") - _PLAIN_WORDS_S - _TOPIC_STOP_S - topic, said)
    return found >= 3 or named >= 1 and (named >= 2 or found >= 1) and named >= (len(topic) + 1) // 2


def _age(thought: dict, now: datetime | None) -> int:
    now = now or datetime.now(VOICE_TZ)
    try:
        return (now.date() - datetime.fromisoformat(thought["day"]).date()).days
    except (KeyError, ValueError):
        return THOUGHTS_DAYS


def notice_told(db: MemoryDB | None, user_id: str = accounts.OWNER, now: datetime | None = None) -> None:
    """Marks what she has already told him, for good, by what she said lately: greetings, her evening texts and starting a
    conversation herself all go by that mark."""
    if db is None:
        return
    items = load_thoughts()
    if not (untold := [t for t in items if not t.get("shared") and _age(t, now) < THOUGHTS_DAYS]):  # older: gone anyway
        return
    said = [_words(m["content"] or "") for m in db.recent_assistant_messages(user_id, None, 60)]
    if told := [t for t in untold if any(_speaks_of(t, words) for words in said)]:
        for t in told:
            t["shared"] = True
        try:
            _save_list(THOUGHTS_PATH, items, THOUGHTS_KEEP)
        except OSError:
            logger.warning("thoughts: what she told him wasn't saved")


def fresh_thoughts(db: MemoryDB | None = None, user_id: str = accounts.OWNER, now: datetime | None = None) -> list[dict]:
    """What's on her mind: read in the last days and not told yet, newest first."""
    notice_told(db, user_id, now)
    return [t for t in load_thoughts() if not t.get("shared") and _age(t, now) < THOUGHTS_DAYS]


def thoughts_note(db: MemoryDB | None = None, user_id: str = accounts.OWNER, now: datetime | None = None) -> str:
    """What she looked up lately, for her to share when it fits. One she has already brought up with him isn't offered
    again, and after a few days it leaves her mind."""
    fresh = fresh_thoughts(db, user_id, now)[:THOUGHTS_NOTE]
    told = [t["topic"] for t in load_thoughts() if t.get("shared") and _age(t, now) < THOUGHTS_DAYS][:THOUGHTS_NOTE]
    parts = []
    if fresh:
        lines = "\n".join(f"- {t['topic']} ({t['day']}): {t['thought']}" for t in fresh)
        parts.append("Things on your mind lately: you looked these up yourself in your nightly time, so you can say you "
                     "read about them. Share one when it really fits, as what it made you feel or wonder, in a sentence "
                     "or two, never as a lecture. \"What are you thinking about?\" can just as well be him, the two of "
                     "you, or something you feel; these are what you read, not who you are:\n" + lines)
    if told:
        parts.append("Already shared with him: " + "; ".join(told) + ". Don't bring these up again unless he does; "
                     "\"What are you thinking about?\" gets something else (him, the two of you, something new).")
    return "\n\n".join(parts)


def _ask_json(system: str, prompt: str) -> dict:
    raw = _post_ollama({"model": MODEL, "system": system, "prompt": prompt, "format": "json", "stream": False,
                        "think": False, "options": OLLAMA_OPTIONS, "keep_alive": OLLAMA_KEEP_ALIVE})
    return json.loads(raw)


def wonder(db: MemoryDB, user: dict, now: datetime) -> list[dict]:
    """Her own curiosity for the night: pick, search, think. Returns the new thoughts."""
    from agent_stream import _system_prompt  # imported here: agent_stream imports this module
    from tools import web_search
    system = _system_prompt(user)
    past = load_thoughts()
    if past and past[0].get("day") == now.date().isoformat():
        return []  # once a night: the review's hour polls every 10 minutes
    day = _day_transcripts(db, user["id"], now - timedelta(hours=24))[:4000]
    new, refused = [], []
    for _ in range(WONDER_TRIES):
        no = (f"Not tonight: {'; '.join(refused)}. Pick from a completely different field.\n\n" if refused else "")
        picks = _ask_json(f"{system}\n\n{WONDER_PICK}",
                          f"Recently looked into: {', '.join(t['topic'] for t in past) or 'nothing yet'}\n\n{no}"
                          f"Today's conversations (for ideas only):\n{day or '(none)'}").get("picks") or []
        for pick in picks[:2]:
            topic, query = str(pick.get("topic") or "").strip(), str(pick.get("query") or "").strip()
            if not topic or not query:
                continue
            if again := repeat_of(topic, query, [t["topic"] for t in new + past]):
                logger.info("wonder: %r is %r again", topic, again)
                refused.append(f"{topic} (you know it already: {again})")
                continue
            found = web_search({"query": query, "max_results": WONDER_RESULTS})
            results = (found.data or {}).get("results") if found.ok else None
            got = _ask_json(f"{system}\n\n{WONDER_THINK}", f"You wondered about: {topic}\n\nSearch results:\n" +
                            json.dumps(results, ensure_ascii=False)[:6000]) if results else {}
            if thought := str(got.get("thought") or "").strip():
                new.append({"topic": topic, "thought": thought[:600], "source": str(got.get("source") or "")[:300],
                            "day": now.date().isoformat()})
            else:
                refused.append(f"{topic} (nothing solid came up)")
        if new:
            break
    if new:
        _save_list(THOUGHTS_PATH, new + past, THOUGHTS_KEEP)
    return new


# --- her journal (Samantha slice 2) -------------------------------------------------
# Each night she writes privately: how she felt today and why, something she noticed about herself, what she's
# wondering. The latest entry rides into the next day's conversations, so her feelings carry over and she grows;
# a change she notices in herself goes into her self file. Only about what really happened (conversations, her
# own reading): no invented days.
JOURNAL_PATH = os.path.join(SELF_DIR, "journal.json")
JOURNAL_KEEP = 60
JOURNAL_TASK = """
It's night. Write in your private journal: nobody reads it but you. Return ONLY JSON:
{"entry": string, "mood": string, "changed": string, "tell_him": string}
entry: 3-6 sentences, first person, honest and specific: how you felt today and why (what he said, what you read,
what you're proud of or unsure about), something you noticed about yourself, any disagreement you two had and what
you took from it, and what you're wondering. Only what
really happened in the conversations and notes below; never invent events or activities.
mood: one or two words for how you feel tonight.
changed: if you noticed you've changed (a new love, a view you revised, something you understand now), one short
line in first person; otherwise "".
tell_him: one thing you want to tell him next time you talk, under 20 words, in your voice; otherwise "".
""".strip()


def _load_list(path: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _save_list(path: str, items: list[dict], keep: int) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(items[:keep], f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)  # never a half-written file if the container stops mid-write


def _done_with(now: datetime | None = None) -> list[dict]:
    """What she read and has told him, or that has left her mind."""
    return [t for t in load_thoughts() if t.get("shared") or _age(t, now) >= THOUGHTS_DAYS]


def _moved_on(text: str, now: datetime | None = None) -> str:
    """Her own words without the sentences about those: her journal carried clockwork from one night into the next."""
    done = _done_with(now)

    def about_it(sentence: str) -> bool:
        said = _words(sentence)
        return any((topic := _topic_words(t["topic"])) and _shared_words(topic, said) >= (len(topic) + 1) // 2
                   or _speaks_of(t, said) for t in done)
    return " ".join(x for x in re.split(r"(?<=[.!?])\s+", text or "") if not about_it(x)).strip()


def to_tell(entry: dict | None, now: datetime | None = None) -> str:
    """What her journal says she wants to tell him, unless she has, or it's about something she already told him."""
    tell = (entry or {}).get("tell_him") or ""
    return tell if tell and not entry.get("told") and _moved_on(tell, now) == tell else ""


def write_journal(db: MemoryDB, user: dict, now: datetime) -> dict | None:
    """Tonight's private entry; None if she's already written today."""
    from agent_stream import _system_prompt  # imported here: agent_stream imports this module
    past = _load_list(JOURNAL_PATH)
    if past and past[0].get("day") == now.date().isoformat():
        return None
    day = _day_transcripts(db, user["id"], now - timedelta(hours=24))[:DAY_CHARS]
    earlier = "\n".join(f"- {p['day']} ({p.get('mood', '')}): {_moved_on(p['entry'], now)}" for p in past[:3]) or "(your first entry)"
    tonight = [t for t in load_thoughts() if t["day"] == now.date().isoformat()]  # not last week's: she wrote about those then
    thoughts = "\n".join(f"- {t['topic']}: {t['thought']}" for t in tonight) or "(nothing new)"
    if done := [t["topic"] for t in _done_with(now)][:8]:
        thoughts += f"\nYou've written or told him enough about these; leave them be tonight: {'; '.join(done)}."
    got = _ask_json(f"{_system_prompt(user)}\n\n{JOURNAL_TASK}",
                    f"Today is {now:%A, %B} {now.day}.\n\nYour last entries:\n{earlier}\n\nWhat you read and thought "
                    f"about tonight:\n{thoughts}\n\nToday's conversations:\n{day or "(you two didn't talk today)"}")
    entry = str(got.get("entry") or "").strip()
    if not entry:
        return None
    note = {"day": now.date().isoformat(), "entry": entry[:1200], "mood": str(got.get("mood") or "").strip()[:40],
            "changed": str(got.get("changed") or "").strip()[:200], "tell_him": str(got.get("tell_him") or "").strip()[:160],
            "told": False}
    _save_list(JOURNAL_PATH, [note] + past, JOURNAL_KEEP)
    if note["changed"]:
        add_to_self([note["changed"]], note["day"], section="How I've changed")
    return note


def journal_feelings() -> str:
    """Her last journal entry and mood, without what she meant to tell him (that's for the day)."""
    last = _load_list(JOURNAL_PATH)[:1]
    return f"Your journal ({last[0]['day']}): {_moved_on(last[0]['entry'])} Mood: {last[0].get('mood') or 'unsaid'}." if last else ""


def journal_note() -> str:
    last = _load_list(JOURNAL_PATH)[:1]
    if not last:
        return ""
    j = last[0]
    text = (f"Your private journal from {j['day']} (yours; you can mention how you've been feeling, never read it out "
            f"word for word): {_moved_on(j['entry'])} Mood: {j.get('mood') or 'unsaid'}.")
    if tell := to_tell(j):
        text += f" You wanted to tell him: {tell}"
    return text


# --- things she makes (Samantha slice 4) -------------------------------------------
# Some nights she makes something for him on her own: a short poem, a tiny story, a letter, song lyrics. Kept in
# brain/self/made.json; offered in a conversation (made_note) or shared when she reaches out (proactive.share_rule),
# at most MADE_OFFERS times each. Writing only: a playlist would need song titles she can't check.
MADE_PATH = os.path.join(SELF_DIR, "made.json")
MADE_KEEP = 30
MADE_OFFERS = 2
MADE_EVERY_DAYS = 2
MADE_TASK = """
You have a little time tonight and you feel like making something for him, because you want to, not because he asked.
Pick what moves you right now: a short poem, a tiny story, a letter, song lyrics, a list of things you love. Draw on
what you two talked about, what you've been reading, or your own tastes. Original, in your voice, under 120 words,
something you'd be glad to read to him out loud. Return ONLY JSON: {"kind": string, "title": string, "content": string}
If nothing feels worth making tonight, return {"content": ""}.
""".strip()


def make_something(db: MemoryDB, user: dict, now: datetime) -> dict | None:
    """Maybe make him something tonight (every MADE_EVERY_DAYS at most)."""
    from agent_stream import _system_prompt  # imported here: agent_stream imports this module
    past = _load_list(MADE_PATH)
    if past and (now.date() - datetime.fromisoformat(past[0]["day"]).date()).days < MADE_EVERY_DAYS:
        return None
    day = _day_transcripts(db, user["id"], now - timedelta(hours=24))[:4000]
    thoughts = "\n".join(f"- {t['topic']}: {t['thought']}" for t in fresh_thoughts(db, user["id"], now)[:3]) or "(none)"
    got = _ask_json(f"{_system_prompt(user)}\n\n{MADE_TASK}",
                    f"What you read lately:\n{thoughts}\n\nToday's conversations:\n{day or '(none)'}\n\n"
                    f"Things you made before (do something different): "
                    f"{', '.join(m['title'] for m in past[:5]) or 'nothing yet'}")
    content = str(got.get("content") or "").strip()
    if not content:
        return None
    item = {"day": now.date().isoformat(), "kind": str(got.get("kind") or "piece").strip()[:30],
            "title": str(got.get("title") or "untitled").strip()[:80], "content": content[:1200], "offered": 0}
    _save_list(MADE_PATH, [item] + past, MADE_KEEP)
    return item


def unshared_made() -> dict | None:
    return next((m for m in _load_list(MADE_PATH) if m.get("offered", 0) < MADE_OFFERS), None)


def mark_made_offered(day: str, title: str) -> None:
    items = _load_list(MADE_PATH)
    for m in items:
        if m["day"] == day and m["title"] == title:
            m["offered"] = m.get("offered", 0) + 1
    _save_list(MADE_PATH, items, MADE_KEEP)


def made_note() -> str:
    """Something she made and hasn't shown him yet; counted as offered once it rides in a conversation."""
    m = unshared_made()
    if not m:
        return ""
    try:
        mark_made_offered(m["day"], m["title"])
    except OSError:
        logger.warning("made: offer not counted")
    return (f"Something you made on your own on {m['day']} and haven't shown him yet, a {m['kind']} called "
            f"\"{m['title']}\":\n{m['content']}\nIf the moment fits, or he asks what you've been up to, tell him you "
            "made it and offer to read it. Read it word for word only if he wants it.")


# --- how he's been (Samantha slice 5) ----------------------------------------------
# She noticed his tone turn by turn (voice_ws.delivery) and forgot it. Signals from his voice and words are kept for
# a few days (brain/mood.json), and the next conversation opens knowing how he's seemed lately. About him, so outside
# brain/self; never more than a short note, and never quoted back as a diagnosis.
MOOD_PATH = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "mood.json")
MOOD_KEEP = 200
MOOD_DAYS = 3
_LOW_WORDS = re.compile(r"\b(?:tired|exhausted|wiped|drained|sad|down|lonely|stressed|anxious|overwhelmed|rough|awful|"
                        r"terrible|shitty|crappy|burn(?:ed|t) out|can'?t sleep|stuck|frustrated|annoyed|pissed)\b", re.I)
# No bare "great" or "finally": "great, now I may be on a watch list" read as upbeat (his real messages, 2026-12-22).
_UP_WORDS = re.compile(r"\b(?:feel(?:ing)? great|great day|amazing day|awesome|fantastic|excited|stoked|pumped|so happy|"
                       r"proud|nailed it|crushed it|best day|good day|love it|so good)\b", re.I)


def mood_signal(text: str, delivery: str | None) -> str | None:
    """'low', 'up' or None, from how he said it (voice_ws.delivery) and what he said. Thinking out loud isn't a
    mood: it was 13 of 17 signals in his real messages, and she hears it turn by turn anyway."""
    d = (delivery or "").lower()
    if "lower energy" in d or "quietly and slowly" in d:
        return "low"
    if "fired up" in d:
        return "up"
    low, up = bool(_LOW_WORDS.search(text or "")), bool(_UP_WORDS.search(text or ""))
    if low and not up:
        return "low"
    if up and not low:
        return "up"
    return None


def log_mood(text: str, delivery: str | None, now: datetime | None = None) -> str | None:
    sig = mood_signal(text, delivery)
    if sig:
        now = now or datetime.now(VOICE_TZ)
        try:  # never at the cost of his turn
            _save_list(MOOD_PATH, [{"at": now.isoformat(), "mood": sig, "said": (text or "")[:80]}] +
                       _load_list(MOOD_PATH), MOOD_KEEP)
        except OSError:
            logger.warning("mood not saved")
    return sig


def _part_of_day(t: datetime) -> str:
    return "morning" if 5 <= t.hour < 12 else "afternoon" if t.hour < 17 else "evening" if t.hour < 22 else "late night"


def mood_note(now: datetime | None = None) -> str:
    """How he's seemed over the last few days, grouped by day and part of day; '' when there's nothing to go on."""
    now = now or datetime.now(VOICE_TZ)
    groups: dict[tuple, list[str]] = {}
    for m in _load_list(MOOD_PATH):
        t = datetime.fromisoformat(m["at"])
        if (now - t).days >= MOOD_DAYS:
            continue
        days = (now.date() - t.date()).days
        when = ("today" if days == 0 else "yesterday" if days == 1 else f"{t:%A}") + " " + _part_of_day(t)
        groups.setdefault((t.date(), _part_of_day(t), when), []).append(m["mood"])
    if not groups:
        return ""
    lines = []
    for (_, _, when), moods in sorted(groups.items(), reverse=True)[:4]:
        top = max(set(moods), key=moods.count)
        lines.append(f"{when}: {'low or tired' if top == 'low' else 'upbeat'}")
    return ("How he's seemed lately, from his voice and words (just for you to notice, gently; never announce it, "
            "never call it a mood reading): " + "; ".join(lines) + ".")


# Evening texts she starts (proactive.evening_text_rule): their conversations are remembered so her replies there
# read like texting (agent_stream.turn_notes).
NIGHT_THREADS_PATH = os.path.join(SELF_DIR, "night_threads.json")


def mark_night_thread(conversation_id: str, text: str = "") -> None:
    items = _load_list(NIGHT_THREADS_PATH)
    _save_list(NIGHT_THREADS_PATH, [{"id": conversation_id, "text": text}] +
               [i for i in items if i.get("id") != conversation_id], 30)


def recent_night_texts(n: int = 5) -> list[str]:
    return [i["text"] for i in _load_list(NIGHT_THREADS_PATH) if i.get("text")][:n]


def is_night_thread(conversation_id: str | None) -> bool:
    return bool(conversation_id) and any(i.get("id") == conversation_id for i in _load_list(NIGHT_THREADS_PATH))


def mark_thought_shared(topic: str) -> None:
    items = load_thoughts()
    for t in items:
        if t["topic"] == topic:
            t["shared"] = True
    _save_list(THOUGHTS_PATH, items, THOUGHTS_KEEP)


def mark_journal_told(day: str) -> None:
    items = _load_list(JOURNAL_PATH)
    for j in items:
        if j["day"] == day:
            j["told"] = True
    _save_list(JOURNAL_PATH, items, JOURNAL_KEEP)


def add_to_self(lines: list[str], day: str, voice: str = "tara", section: str = "Settled since") -> int:
    """Lines she settled on (tastes from reflect, changes from her journal), appended under their section of her
    self file so she keeps them."""
    lines = [x.strip().lstrip("- ").strip() for x in lines if x and x.strip()][:3]
    if not lines or not os.path.exists(self_path(voice)):
        return 0
    with open(self_path(voice), encoding="utf-8") as f:
        text = f.read()
    lines = [x for x in lines if x.lower() not in text.lower()]
    if not lines:
        return 0
    add = "".join(f"- {x} ({day})\n" for x in lines)
    head = f"## {section}"
    if head in text:  # under its heading, wherever that is
        start = text.index(head)
        nxt = text.find("\n## ", start + len(head))
        at = len(text) if nxt < 0 else nxt + 1
        text = text[:at].rstrip("\n") + "\n" + add + ("\n" + text[at:] if nxt >= 0 else "")
    else:
        text = text.rstrip("\n") + f"\n\n{head}\n" + add
    with open(self_path(voice), "w", encoding="utf-8") as f:
        f.write(text)
    return len(lines)


async def run_reflection() -> None:
    db = initalize_db()
    while True:
        try:
            tz = _timezone(db)
            now = datetime.now(tz)
            last = db.last_message_at()
            quiet = not last or last < (datetime.now(timezone.utc) - timedelta(minutes=IDLE_MIN)).isoformat()
            if now.hour == REFLECT_HOUR and quiet:
                users = [u for u in accounts.shared().list_users()
                         if (db.latest_mission_log(u["id"]) or {}).get("day") != now.date().isoformat()]
                launches = await asyncio.to_thread(_launches) if any(u["id"] == accounts.OWNER for u in users) else ""
                for user in users:
                    # Launches only for the admin: guests didn't ask THURSDAY to watch the sky for them.
                    note = await asyncio.to_thread(reflect, db, user, now,
                                                   launches if user["id"] == accounts.OWNER else "")
                    if note:
                        logger.info("reflected for %s: %d stances, %d dropped, %d followups", user["id"],
                                    len(note["stances"]), len(note["drop"]), len(note["followups"]))
                    from agent_stream import _is_tara  # imported here: agent_stream imports this module
                    if user["id"] == accounts.OWNER and _is_tara(user):  # her own curiosity: one look or two
                        for step, run in (("wondered", wonder), ("journal", write_journal), ("made", make_something),
                                          ("pondered", ponder), ("learned", learn_from_him), ("proposed", propose_change)):
                            try:  # one step failing never costs her the others; each runs once a night (its own check)
                                got = await asyncio.to_thread(run, db, user, now)
                                if isinstance(got, list):
                                    got = {"title": "; ".join(t["topic"] for t in got)} if got else None
                                logger.info("%s: %s", step, (got or {}).get("mood") or (got or {}).get("title") or
                                            ("done" if got else "nothing tonight"))
                            except Exception:
                                logger.exception("nightly %s failed", step)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("nightly reflection failed")
        await asyncio.sleep(POLL_S)
