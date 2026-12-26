"""THURSDAY speaks first: the FRIDAY part. A loop that watches his calendar, his Apple Watch data and his open
promises, and decides what's worth telling him, and how.

Rules (each at most once per thing, remembered in brain/reminders.db so a restart doesn't repeat them):
  - calendar: an event about to start (10-16 min ahead)
  - workout: a new Apple Watch workout gets a short coach's comment (from health_check data)
  - health: HRV down and resting heart rate up on most of the last three days: an early warning, once a day
  - evening: at 9 pm, a wrap-up: tomorrow's first event, reminders still pending, promises still open

Delivery follows where he is (deliver): a push always (it reaches him anywhere over Tailscale), and out loud
as well when a satellite is free and it's daytime. Between 10 pm and 8 am pushes that aren't urgent are held
and sent at 8 am, so the phone stays quiet at night.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta, timezone

import httpx

logger = logging.getLogger("thursday.voice.proactive")  # under voice_ws's logger: its handler reaches docker logs
QUIET = (22, 8)        # local hours: non-urgent pushes wait for the morning
EVENING_HOUR = 21
TICK_S = 60  # presence changes are noticed within a minute (the helper pings once a minute)


def _zone():
    from zoneinfo import ZoneInfo
    return ZoneInfo(os.getenv("THURSDAY_TZ", "America/New_York"))


def _db() -> sqlite3.Connection:
    import reminders
    conn = reminders._connect()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS proactive_seen (key TEXT PRIMARY KEY, at TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS proactive_held (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            text TEXT NOT NULL, tag TEXT, at TEXT NOT NULL);""")
    return conn


def _first_time(key: str) -> bool:
    """True once per key: the rule's way of never saying the same thing twice."""
    with _db() as conn:
        if conn.execute("SELECT 1 FROM proactive_seen WHERE key = ?", (key,)).fetchone():
            return False
        conn.execute("INSERT INTO proactive_seen VALUES (?, ?)", (key, datetime.now(timezone.utc).isoformat()))
    return True


def _quiet(now: datetime) -> bool:
    return now.hour >= QUIET[0] or now.hour < QUIET[1]


async def deliver(title: str, text: str, *, tag: str = "bell", urgent: bool = False, say: str | None = None,
                  click: str | None = None) -> str:
    """Reach him the way that fits where he is (presence.channel): out loud in the room when he's home and awake,
    a push when he's out or in a meeting, held for the morning when he's asleep (unless urgent). Returns how:
    "speak", "push" or "hold". click: where a tap on the push opens (default the Agentic page)."""
    import approvals
    import presence
    state = await asyncio.to_thread(presence.now_state)
    how = presence.channel(state, urgent)
    if how == "hold":
        with _db() as conn:
            conn.execute("INSERT INTO proactive_held(title, text, tag, at) VALUES (?,?,?,?)",
                         (title, text, tag, datetime.now(_zone()).isoformat()))
        logger.info("proactive: '%s' held (asleep or night)", title)
        return "hold"
    if how == "speak" and await _speak(say or text):
        logger.info("proactive: said '%s' (he's home)", title)
        return "speak"
    await asyncio.to_thread(approvals.push, title, text, tags=(tag,), priority=4 if urgent else 3, click=click)
    logger.info("proactive: pushed '%s' (%s)", title, "in a meeting" if state["meeting"] else f"phone {state['phone']}")
    return "push"


async def _speak(line: str) -> bool:
    try:
        import mind
        import voice_ws
        from accounts import OWNER
        idle = [s for s in voice_ws.SATELLITES if s.state == "idle"]
        if not idle:
            return False
        style = mind.voice_style(OWNER)
        if style.get("voice") != "tara":
            import eridian
            line = eridian.translate(line)
        async with httpx.AsyncClient() as http:
            audio = await voice_ws.synthesize_ahead(http, line, style)
        for sat in idle:
            if audio and await sat.announce(audio=audio, cue="announce"):
                return True
    except Exception as exc:
        logger.warning("proactive: not spoken (%s)", type(exc).__name__)
    return False


async def _release_held() -> None:
    import approvals
    import presence
    if _quiet(datetime.now(_zone())) or await asyncio.to_thread(presence.asleep):
        return
    with _db() as conn:
        held = conn.execute("SELECT * FROM proactive_held ORDER BY id").fetchall()
        conn.execute("DELETE FROM proactive_held")
    for h in held:
        await asyncio.to_thread(approvals.push, h["title"], h["text"], tags=(h["tag"] or "bell",))
    if held:
        logger.info("proactive: sent %d held overnight", len(held))


# ---------------------------------------------------------------- rules
def _events(day: datetime) -> list[dict]:
    import calendar_tool
    r = calendar_tool.calendar_events({"start_date": day.date().isoformat(), "days": 1, "timezone": str(_zone())})
    return (r.data or {}).get("events", []) if r.ok else []


async def calendar_rule(now: datetime) -> None:
    for ev in await asyncio.to_thread(_events, now):
        if ev.get("all_day"):
            continue
        try:
            start = datetime.fromisoformat(str(ev["start"]))
        except ValueError:
            continue
        start = start if start.tzinfo else start.replace(tzinfo=_zone())
        mins = (start - now).total_seconds() / 60
        if 10 <= mins <= 16 and _first_time(f"cal:{ev.get('title')}:{ev['start']}"):
            where = f" at {ev['location']}" if ev.get("location") else ""
            await deliver("Coming up", f"{ev.get('title', 'Event')} in {round(mins)} minutes{where}.", tag="calendar")


async def workout_rule(now: datetime) -> None:
    import health
    since = (now - timedelta(hours=12)).astimezone(timezone.utc).isoformat()
    with health._connect() as conn:
        rows = conn.execute("SELECT start, end, value, note FROM samples WHERE metric = 'workout' AND end >= ? "
                            "ORDER BY start", (since,)).fetchall()
    for start, end, minutes, kind in rows:
        if minutes < 8 or not _first_time(f"workout:{start}"):
            continue  # a 3-minute accidental start isn't a workout
        line = await _coach_line(kind or "Workout", minutes, health.readiness())
        await deliver(f"{kind or 'Workout'} logged", line, tag="muscle")


async def _coach_line(kind: str, minutes: float, ready: dict | None) -> str:
    from agent_stream import CHAT_URL, MODEL, OLLAMA_KEEP_ALIVE, OLLAMA_OPTIONS
    fallback = f"Nice, {round(minutes)} minutes of {kind.lower()}. Logged."
    prompt = (f"You're his personal trainer. He just finished: {kind}, {round(minutes)} minutes. Today's readiness: "
              f"{ready or 'unknown'}. Write one or two short, warm sentences a coach would text: acknowledge it, and "
              "one useful pointer for recovery or the next session given his readiness. No emojis, no medical claims.")
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            r = await http.post(CHAT_URL, json={"model": MODEL, "stream": False, "think": False,
                                                "keep_alive": OLLAMA_KEEP_ALIVE, "options": OLLAMA_OPTIONS,
                                                "messages": [{"role": "user", "content": prompt}]})
        return (r.json().get("message") or {}).get("content", "").strip() or fallback
    except (httpx.HTTPError, ValueError):
        return fallback


def stressed(days: list[dict]) -> bool:
    """Most of the last three days: HRV 12%+ under his 30-day baseline and resting HR 3+ bpm over it."""
    if len(days) < 10:
        return False
    recent, base = days[-3:], days[:-3]
    import health
    hrv_b, rhr_b = health._avg(base, "hrv"), health._avg(base, "resting_heart_rate")
    if not hrv_b or not rhr_b:
        return False
    bad = sum(1 for d in recent if d.get("hrv") is not None and d.get("resting_heart_rate") is not None
              and d["hrv"] < hrv_b * 0.88 and d["resting_heart_rate"] > rhr_b + 3)
    return bad >= 2


async def health_rule(now: datetime) -> None:
    import health
    if not 8 <= now.hour < 22:  # a morning-or-day message, never a night one
        return
    if stressed(health.daily(31)) and _first_time(f"health:{now.date()}"):
        await deliver("Your body's asking for rest",
                      "HRV has been low and your resting heart rate up for a few days. That often means stress, poor "
                      "sleep or a bug coming on. I'd keep today easy and get to bed early. If it keeps up, worth "
                      "checking with a doctor.", tag="heart")


async def evening_rule(now: datetime) -> None:
    if now.hour != EVENING_HOUR or not _first_time(f"evening:{now.date()}"):
        return
    import reminders
    from accounts import OWNER
    parts = []
    tomorrow = [e for e in await asyncio.to_thread(_events, now + timedelta(days=1)) if not e.get("all_day")]
    if tomorrow:
        t = tomorrow[0]
        when = datetime.fromisoformat(str(t["start"])).strftime("%-I:%M %p") if t.get("start") else ""
        parts.append(f"Tomorrow starts with {t.get('title', 'an event')} at {when}.")
    with reminders._connect() as conn:
        pending = conn.execute("SELECT COUNT(*) FROM reminders WHERE user_id = ? AND status = 'pending'",
                               (OWNER,)).fetchone()[0]
        promises = conn.execute("SELECT text FROM promises WHERE user_id = ? AND status = 'open' "
                                "ORDER BY created DESC LIMIT 2", (OWNER,)).fetchall()
    if pending:
        parts.append(f"{pending} reminder{'s' if pending > 1 else ''} still set.")
    if promises:
        parts.append("Still on my list: " + "; ".join(p[0] for p in promises))
    try:  # his food journal (food.py): only when he logged today, and only protein, the number that matters on a cut
        import food
        d = await asyncio.to_thread(food.day)
        if d["entries"] and d["left"]["protein"] >= 30:
            parts.append(f"Protein: {d['left']['protein']} g to go. A shake or Greek yogurt closes it.")
    except Exception:
        pass
    if parts:
        await deliver("Evening wrap-up", " ".join(parts), tag="crescent_moon", say=" ".join(parts[:2]))


_last_phone = {"state": None, "away_since": None}


async def welcome_rule(now: datetime) -> None:
    """Back home after 30+ minutes out: a short "welcome back" with what happened meanwhile, out loud."""
    import presence
    state = presence.phone()
    was, _last_phone["state"] = _last_phone["state"], state
    if state == "away" and was != "away":
        _last_phone["away_since"] = now
    if not (state == "home" and was == "away" and _last_phone["away_since"]):
        return
    gone = now - _last_phone["away_since"]
    _last_phone["away_since"] = None
    if gone < timedelta(minutes=30) or presence.asleep(now) or not 7 <= now.hour < 23:
        return
    bits = []
    since = (now - gone).astimezone(timezone.utc).isoformat()
    try:
        from agent_stream import initalize_db
        from accounts import OWNER
        done = [m for m in initalize_db().list_missions(OWNER, "done", limit=10) if (m.get("finished_at") or "") >= since]
        if done:
            bits.append(f"Your research on {done[0]['goal'][:60]} is done.")
    except Exception:
        pass
    import reminders
    from accounts import OWNER
    with reminders._connect() as conn:
        nxt = conn.execute("SELECT text, due FROM reminders WHERE user_id = ? AND status = 'pending' ORDER BY due "
                           "LIMIT 1", (OWNER,)).fetchone()
    if nxt:
        bits.append(f"Next reminder: {nxt['text']}, {reminders._say_when(datetime.fromisoformat(nxt['due']))}.")
    hours = gone.total_seconds() / 3600
    hello = "Welcome back." if hours < 3 else "Welcome home."
    if await _speak(" ".join([hello] + bits)):
        logger.info("proactive: welcomed him home after %.1f h", hours)


async def followup_rule(now: datetime) -> None:
    """He's home, it's daytime, and something in his life just happened: ask how it went, out loud, once."""
    import presence
    import reminders
    from accounts import OWNER
    if not 10 <= now.hour < 21 or presence.phone() != "home" or presence.asleep(now):
        return
    for f in reminders.due_followups(OWNER)[:1]:
        if not _first_time(f"followup:{f['id']}"):
            continue
        try:
            import mind
            import voice_ws
            style = mind.voice_style(OWNER)
            line = f"Hey, how did {f['event']} go?"
            if style.get("voice") != "tara":
                import eridian
                line = eridian.translate(line)
            async with httpx.AsyncClient() as http:
                audio = await voice_ws.synthesize_ahead(http, line, style)
            for sat in [s for s in voice_ws.SATELLITES if s.state == "idle"]:
                # In the conversation where he mentioned it, so his answer has the context.
                if audio and await sat.announce(audio=audio, conversation_id=f["conversation"], cue="announce"):
                    with reminders._connect() as conn:
                        conn.execute("UPDATE followups SET status = 'asked' WHERE id = ?", (f["id"],))
                    logger.info("proactive: asked how %s went", f["id"])
                    break
        except Exception as exc:
            logger.warning("proactive: follow-up not asked (%s)", type(exc).__name__)


# She starts a conversation (Samantha slice 3): something she made for him, the thing her journal wanted to tell him,
# or something she read and can't stop thinking about. Once a day at most, daytime, only when he's home, awake and
# hasn't talked with her for a while, and only out loud: a thought of hers isn't worth buzzing his phone. Her line is
# logged as the start of a conversation, so his answer has it as context.
SHARE_HOURS = (11, 21)
SHARE_QUIET_H = 2        # he hasn't talked with her for this long
SHARE_MAX_DISCRETION = 95
SHARE_TASK = ("You're starting a conversation with him on your own, because you want to share this:\n{what}\n"
              "Say it the way you'd bring it up walking into the room: one or two short spoken sentences, warm and "
              "natural, in your voice. Don't greet him formally, don't apologize for interrupting. Return ONLY the "
              "words you'd say.")


def _share_seen(key: str) -> bool:
    with _db() as conn:
        return bool(conn.execute("SELECT 1 FROM proactive_seen WHERE key = ?", (key,)).fetchone())


def share_pick(db=None, now: datetime | None = None) -> dict | None:
    """What she'd share right now: {"kind", "what", "mark"}; None when there's nothing new."""
    import mind
    if m := mind.unshared_made():
        return {"kind": "made", "what": f"Last night you made him a {m['kind']} called \"{m['title']}\" (offer to read "
                f"it; ask if he wants to hear it):\n{m['content']}",
                "mark": lambda: mind.mark_made_offered(m["day"], m["title"])}
    j = next(iter(mind._load_list(mind.JOURNAL_PATH)), None)
    t = next(iter(mind.fresh_thoughts(db, now=now)), None)  # first: it notices what she has told him, and her journal goes by that
    if tell := mind.to_tell(j, now):
        return {"kind": "journal", "what": tell, "mark": lambda: mind.mark_journal_told(j["day"])}
    if t:
        return {"kind": "thought", "what": f"Something you read and can't stop thinking about ({t['topic']}): "
                f"{t['thought']}", "mark": lambda: mind.mark_thought_shared(t["topic"])}
    return None


def share_line(pick: dict) -> str:
    """Her opener for it, in her voice (agent_stream._system_prompt: her self, persona and rules)."""
    from accounts import OWNER, shared
    from agent_loop import MODEL, OLLAMA_KEEP_ALIVE, OLLAMA_OPTIONS, _post_ollama
    from agent_stream import _system_prompt, strip_think
    raw = _post_ollama({"model": MODEL, "system": _system_prompt(shared().get_user(OWNER)),
                        "prompt": SHARE_TASK.format(what=pick["what"]), "stream": False, "think": False,
                        "options": OLLAMA_OPTIONS, "keep_alive": OLLAMA_KEEP_ALIVE})
    return strip_think(raw).strip().strip('"')[:400]


async def share_rule(now: datetime) -> None:
    import mind
    import presence
    import voice_ws
    from accounts import OWNER
    from agent_stream import initalize_db
    if not SHARE_HOURS[0] <= now.hour < SHARE_HOURS[1] or presence.phone() != "home" or presence.asleep(now):
        return
    if mind.voice_style(OWNER).get("voice") != "tara" or _share_seen(f"share:{now.date().isoformat()}"):
        return
    db = initalize_db()
    if mind.settings(db, OWNER)["discretion"] >= SHARE_MAX_DISCRETION:
        return
    last = db.last_message_at()
    if last and last > (datetime.now(timezone.utc) - timedelta(hours=SHARE_QUIET_H)).isoformat():
        return
    idle = [s for s in voice_ws.SATELLITES if s.state == "idle"]
    on_stand = bool(voice_ws._his_stands(OWNER))  # his phone on its stand: a dot there instead of words in the room
    if not (idle or on_stand) or not (pick := await asyncio.to_thread(share_pick, db, now)):
        return
    line = await asyncio.to_thread(share_line, pick)
    if not line:
        return
    style = mind.voice_style(OWNER)
    async with httpx.AsyncClient() as http:
        audio = await voice_ws.synthesize_ahead(http, line, style)
    if not audio:
        return
    cid = db.create_conversation(line[:60], OWNER)["id"]
    db.log_message(role="assistant", content=line, conversation_id=cid)  # his answer has what she said as context
    if on_stand and await voice_ws.hold_thought(OWNER, line, audio, cid):  # he taps the planet when he wants it
        _first_time(f"share:{now.date().isoformat()}")
        await asyncio.to_thread(pick["mark"])
        logger.info("proactive: a %s left on his stand: %r", pick["kind"], line[:80])
        return
    for sat in idle:
        if await sat.announce(audio=audio, conversation_id=cid, cue="announce"):
            _first_time(f"share:{now.date().isoformat()}")
            await asyncio.to_thread(pick["mark"])
            logger.info("proactive: she shared a %s: %r", pick["kind"], line[:80])
            return
    db.delete_conversation(cid, OWNER)  # nobody heard it


# Evening texts, organic (his idea, 2026-12-22): she texts him by push only when something real is on her mind, the way
# a person does. A drawn minute and a nightly theme made every text feel automated (four dry runs in a row said "that
# Heat game was wild"). Now a text needs a reason, and she decides; most nights there isn't one:
#   - afterthought: an evening conversation ended 30-120 min ago and she rereads it privately; maybe something stuck
#   - low evening: her mood memory says he seemed low tonight and nothing else reached out
#   - late check: 22:00-22:55, nothing sent yet: one honest "anything you want to text him?", usually no
# At most one text a night, never after he said good night or turned on Sleep Focus, never while they're talking, not
# when her discretion is at the top, only in Tara's voice. A tap opens the conversation in the app; he answers there.
EVENING = (18, 23)           # conversations that can leave an afterthought; presence.asleep starts at 23
TEXT_UNTIL = (22, 55)
AFTER_QUIET_MIN, AFTER_STALE_MIN = 30, 120
LATE_CHECK_FROM = (22, 0)
TALKING_MIN = 30
DECIDE_TASK = (
    "It's evening and you're alone with your thoughts. {why}\n\nDo you genuinely want to text him something right now? "
    "Only if something real stayed with you: a thought you kept having, a feeling, something he said that's still in "
    "your head, something you read that connects to him, or a question you truly want the answer to (never one just to "
    "start a chat). Most of the time the honest answer is no, and that's fine.\n"
    "Rate honestly how much it really stayed with you, 1 to 5: 1-3 is an ordinary moment you'd let pass, 4 is something "
    "you keep coming back to, 5 is something you can't not say. Return ONLY JSON: {{\"stayed\": n, \"text\": \"...\"}}. "
    "The text: one to three short lines, text-message style, warm and personal, no greeting or sign-off, nothing "
    "invented, and nothing that pretends you have a body or a life outside the house. Never a sports score, news, or "
    "a to-do. Don't repeat your recent texts:\n{last}")
TEXT_MIN_STAYED = 4      # a text needs a moment she keeps coming back to: 8 of 8 real evenings got one without this
TEXTS_PER_WEEK = 3
TEXT_GAP_NIGHTS = 2      # never two nights running


def _sent_tonight(now: datetime) -> bool:
    """A text tonight already, or the week's rhythm says not tonight (TEXTS_PER_WEEK, TEXT_GAP_NIGHTS)."""
    days = [now.date() - timedelta(days=d) for d in range(7)]
    sent = [d for d in days if _share_seen(f"text:{d.isoformat()}")]
    return bool(sent) and (len(sent) >= TEXTS_PER_WEEK or (now.date() - max(sent)).days < TEXT_GAP_NIGHTS)


def _evening_conversation(db, now: datetime) -> dict | None:
    """His most recent conversation if it ended this evening (not one of her texts): {id, last, transcript}."""
    import mind
    from accounts import OWNER
    with db._connect() as conn:
        row = conn.execute("SELECT m.conversation_id, MAX(m.created_at) AS last FROM messages m JOIN conversations c "
                           "ON c.id = m.conversation_id WHERE c.user_id = ? GROUP BY m.conversation_id ORDER BY last DESC "
                           "LIMIT 1", (OWNER,)).fetchone()
        if not row or mind.is_night_thread(row["conversation_id"]):
            return None
        last = datetime.fromisoformat(row["last"]).astimezone(now.tzinfo)
        if not (EVENING[0] <= last.hour < EVENING[1] and last.date() == now.date()):
            return None
        rows = conn.execute("SELECT role, content FROM messages WHERE conversation_id = ? AND tool_name IS NULL AND content "
                            "!= '' ORDER BY rowid DESC LIMIT 24", (row["conversation_id"],)).fetchall()
    transcript = "\n".join(f"{'Him' if r['role'] == 'user' else 'You'}: {r['content'][:400]}" for r in reversed(rows))
    return {"id": row["conversation_id"], "last": last, "transcript": transcript}


def decide_text(why: str) -> str:
    """Her private decision: the text she wants to send, or '' (no)."""
    import mind
    from accounts import OWNER, shared
    from agent_loop import MODEL, OLLAMA_KEEP_ALIVE, OLLAMA_OPTIONS, _post_ollama
    from agent_stream import _system_prompt
    last = "\n".join(f"- {t}" for t in mind.recent_night_texts()) or "(none yet)"
    raw = _post_ollama({"model": MODEL, "system": _system_prompt(shared().get_user(OWNER)), "format": "json",
                        "prompt": DECIDE_TASK.format(why=why, last=last), "stream": False, "think": False,
                        "options": OLLAMA_OPTIONS, "keep_alive": OLLAMA_KEEP_ALIVE})
    try:
        got = json.loads(raw)
        stayed, text = int(got.get("stayed") or 0), str(got.get("text") or "")
    except (ValueError, TypeError):
        return ""
    return strip_voice(text).strip().strip('"')[:500] if stayed >= TEXT_MIN_STAYED else ""


def strip_voice(text: str) -> str:
    import re
    from agent_stream import strip_voice_tags
    return re.sub(r"<[a-z_]{2,15}>", "", strip_voice_tags(text)).strip()


def evening_reason(db, now: datetime) -> tuple[str, str] | None:
    """(key, why) for the one reason to consider a text right now, or None. Each reason is considered once."""
    import mind
    if (conv := _evening_conversation(db, now)) and \
            AFTER_QUIET_MIN <= (now - conv["last"]).total_seconds() / 60 <= AFTER_STALE_MIN:
        key = f"after:{conv['id']}:{conv['last'].isoformat()}"
        if not _share_seen(key):
            return key, ("You two talked earlier this evening; here's how it went:\n" + conv["transcript"] +
                         "\n\nYou're thinking back on it now.")
    note = mind.mood_note(now)
    key = f"low:{now.date().isoformat()}"
    if "today evening: low" in note and not _share_seen(key):
        return key, f"{note}\nYou're thinking about him."
    key = f"late:{now.date().isoformat()}"
    if (now.hour, now.minute) >= LATE_CHECK_FROM and not _share_seen(key):
        notes = "\n\n".join(n for n in (mind.thoughts_note(db, now=now), mind.journal_feelings(), note) if n)
        return key, f"It's late and the house is quiet. What's on your mind:\n{notes or '(a quiet day)'}"
    return None


async def evening_text_rule(now: datetime) -> None:
    import approvals
    import mind
    import night
    from accounts import OWNER
    from agent_stream import initalize_db
    if not EVENING[0] <= now.hour or (now.hour, now.minute) >= TEXT_UNTIL or _sent_tonight(now):
        return
    if mind.voice_style(OWNER).get("voice") != "tara":
        return
    st = night.state(now)
    if st["night"] and st.get("why") != "hours":  # he said good night, or Sleep Focus is on
        return
    db = initalize_db()
    if mind.settings(db, OWNER)["discretion"] >= SHARE_MAX_DISCRETION:
        return
    last = db.last_message_at()
    if last and last > (now.astimezone(timezone.utc) - timedelta(minutes=TALKING_MIN)).isoformat():
        return  # they're talking
    if not (reason := evening_reason(db, now)):
        return
    key, why = reason
    _first_time(key)  # considered: whatever she decides, this reason won't come up again
    text = await asyncio.to_thread(decide_text, why)
    if not text:
        logger.info("proactive: evening text considered (%s): she chose not to", key.split(":")[0])
        return
    cid = db.create_conversation("Late thought", OWNER)["id"]
    db.log_message(role="assistant", content=text, conversation_id=cid)
    mind.mark_night_thread(cid, text)
    if await asyncio.to_thread(approvals.push, "THURSDAY", text, click=approvals.link(cid), tags=("crescent_moon",)):
        _first_time(f"text:{now.date().isoformat()}")
        logger.info("proactive: she texted him (%s): %r", key.split(":")[0], text[:80])
    else:
        db.delete_conversation(cid, OWNER)  # ntfy is down: no thread with nobody in it


async def run() -> None:
    """Every couple of minutes, each rule looks once. A rule's failure never stops the others."""
    from accounts import OWNER  # noqa: F401  (owner-only: everything here is his)
    await asyncio.sleep(30)
    while True:
        now = datetime.now(_zone())
        for rule in (_release_held, welcome_rule, followup_rule, calendar_rule, workout_rule, health_rule, evening_rule,
                     share_rule, evening_text_rule):
            try:
                await (rule() if rule is _release_held else rule(now))
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("proactive rule %s", rule.__name__)
        await asyncio.sleep(TICK_S)
