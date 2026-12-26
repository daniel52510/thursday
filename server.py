import asyncio
import json
import re
from urllib.parse import parse_qsl
import logging
import os
import threading
import secrets
import time
from contextlib import asynccontextmanager
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from starlette.requests import ClientDisconnect
from fastapi.staticfiles import StaticFiles
import requests
from pydantic import BaseModel, Field, field_validator

import accounts
import approvals
import improvements
import calendar_tool
import missions
import diagnostics  # noqa: F401  (starts remembering warnings for the health page)
import asks
import food
import lifts
import mealplan
import night
import phone
import email_threads
import gmail_tool
import greetings
import proactive
import reminders
import timers
import cook
import cookbook
import health
import telephony
import vault
from memory import now_iso as memory_now
from accounts import FAMILY, FAMILY_ROLES, OWNER, LoginThrottle, public
from agent_loop import MODEL, URL as OLLAMA_URL, initalize_db, preload_model
from agent_stream import stream_prompt, strip_voice_tags, warm_cache
import alarms
from alarms import run_scheduler as run_alarm_scheduler
from episodic import run_memory_writer
from mind import run_reflection, voice_style
from voice_ws import SATELLITES, VOICE_TOKEN, keep_warm, same_origin, synthesize_ahead, router as voice_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # The old shared token keeps the satellite working as a device of the admin's.
    accounts.shared().adopt_legacy_token(VOICE_TOKEN)
    # iCloud credentials from .env move into the vault once; then .env no longer needs them.
    box = vault.shared()
    if not box.available:
        logger.warning("vault key not found at %s: saving credentials is off", vault.KEY_FILE)
    elif not box.get(OWNER, calendar_tool.CREDENTIAL) and (creds := calendar_tool.env_credentials()):
        box.set(OWNER, calendar_tool.CREDENTIAL, creds)
        logger.warning("moved ICLOUD_USERNAME / ICLOUD_APP_PASSWORD into the vault; you can remove them from .env")
    # Load the LLM in the background so the first voice turn doesn't pay for it.
    threading.Thread(target=preload_model, daemon=True).start()
    # And prefill his voice prompt: after a rebuild the cache is empty, and the session's own warm-up (15 s for 15k
    # tokens) ran while he asked his first question, which waited behind it (17.6 s to her voice, 2026-12-22).
    warming = asyncio.create_task(warm_cache(owner)) if (owner := accounts.shared().get_user(OWNER)) else None
    # Same for iCloud calendar discovery, so the first schedule question is one round trip.
    threading.Thread(target=calendar_tool.warm_up, daemon=True).start()
    scheduler = asyncio.create_task(run_alarm_scheduler())
    remembering = asyncio.create_task(run_memory_writer())
    reflecting = asyncio.create_task(run_reflection())
    on_missions = asyncio.create_task(missions.run_worker())
    on_improvements = asyncio.create_task(improvements.run_notifier())
    on_review = asyncio.create_task(improvements.start_self_review())
    on_greetings = asyncio.create_task(greetings.run())  # fresh wake greetings each hour
    on_heat = asyncio.create_task(diagnostics.watch_heat())  # a push to his phone if the Mac slows down for heat
    on_reminders = asyncio.create_task(reminders.run())  # due reminders: push, and out loud at home
    on_timers = asyncio.create_task(timers.run())  # her timers: the stand draws them, they ring when done
    cook.bind(asyncio.get_running_loop())
    __import__("dj").bind(asyncio.get_running_loop())  # DJ mode's sets run here; her dj tool starts them from a thread  # cook mode's steps reach his pages from her tools' threads
    on_proactive = asyncio.create_task(proactive.run())  # he speaks first: calendar, workouts, health, evening
    on_email = asyncio.create_task(email_threads.run())  # email conversations: replies toward his goal
    on_asks = asyncio.create_task(asks.run())  # he asks first: emails that want an answer, promises not kept
    on_night = asyncio.create_task(night.run())  # night starts and ends for the satellites; the bedtime nudge
    on_warm = asyncio.create_task(keep_warm())  # her prompts read ahead while nobody talks: fast first answers
    diagnostics.start_watchdog()  # logs any stall of the event loop, with what was running
    yield
    on_warm.cancel()
    on_greetings.cancel()
    on_heat.cancel()
    on_reminders.cancel()
    on_timers.cancel()
    on_proactive.cancel()
    on_email.cancel()
    on_asks.cancel()
    on_night.cancel()
    on_missions.cancel()
    on_improvements.cancel()
    on_review.cancel()
    scheduler.cancel()
    remembering.cancel()
    reflecting.cancel()


app = FastAPI(lifespan=lifespan)
app.include_router(voice_router)
app.include_router(telephony.router)  # /twilio/*: the only paths Funnel makes public
app.mount("/assets", StaticFiles(directory="assets"), name="assets")

class StreamChatIn(BaseModel):
    text: str
    conversation_id: str | None = None  # omitted: start a new conversation
    context: dict | None = None  # {"timezone", "location"} from the page
    attachments: list[str] = []  # upload ids from /api/upload, sent with this message


# ---------------- who is asking ----------------
# The page logs in and gets a session cookie; satellites and scripts send a device
# token as "Authorization: Bearer ...". Either way the request acts as one user.

def current_user(request: Request) -> dict:
    session = request.cookies.get(accounts.COOKIE)
    if session:
        if request.method not in ("GET", "HEAD") and not same_origin(request.headers.get("origin"),
                                                                      request.headers.get("host")):
            raise HTTPException(status_code=403, detail="cross-site request")
        user = accounts.shared().session_user(session)
    else:
        user = accounts.shared().device_user((request.headers.get("authorization") or "").removeprefix("Bearer ").strip())
    if not user:
        raise HTTPException(status_code=401, detail="not logged in")
    return user


def owner_only(user: dict = Depends(current_user)) -> dict:
    """His own things, by account id whatever the role: Apple Health, Gmail, missions (his GPU, his calendar)."""
    if user["id"] != OWNER:
        raise HTTPException(status_code=403, detail="that's the owner's only")
    return user


import voice_http  # noqa: E402  (needs current_user above)
app.include_router(voice_http.routes(current_user))  # /api/voice/turns: voice over plain HTTPS, for the Watch


def require(*roles: str):
    def check(user: dict = Depends(current_user)) -> dict:
        if user["role"] not in roles:
            raise HTTPException(status_code=403, detail="not allowed for your account")
        return user
    return check


admin_only = require("admin")
family_only = require(*FAMILY_ROLES)


@app.get("/")
def chat_page():
    return FileResponse("static/index.html")


@app.get("/sw.js")
def service_worker():
    """At the root, so its scope covers the whole app. Never cached itself: an update reaches phones at once."""
    return FileResponse("static/sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


# ---------------- login ----------------

class LoginIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


_throttle = LoginThrottle()


@app.post("/api/login")
def login(body: LoginIn, request: Request, response: Response):
    if not same_origin(request.headers.get("origin"), request.headers.get("host")):
        raise HTTPException(status_code=403, detail="cross-site request")
    keys = (f"user:{body.username.strip().lower()}", f"ip:{request.client.host if request.client else '?'}")
    if _throttle.blocked(*keys):
        raise HTTPException(status_code=429, detail="too many tries; wait a minute")
    result = accounts.shared().login(body.username, body.password)
    if not result:
        _throttle.fail(*keys)
        raise HTTPException(status_code=401, detail="wrong username or password")
    _throttle.clear(*keys)
    user, token = result
    # HttpOnly: page scripts can't read it. Secure once THURSDAY is served over https.
    response.set_cookie(accounts.COOKIE, token, max_age=accounts.SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=request.url.scheme == "https", path="/")
    return public(user)


@app.post("/api/logout")
def logout(request: Request, response: Response):
    accounts.shared().logout(request.cookies.get(accounts.COOKIE))
    response.delete_cookie(accounts.COOKIE, path="/")
    return {"ok": True}


# ---------------- me ----------------

def _me(user: dict) -> dict:
    acc, box = accounts.shared(), vault.shared()
    persona = acc.get_persona(user.get("persona_id"))
    creds = box.names(user["id"])
    return {
        **public(user),
        "persona": persona["name"] if persona else "THURSDAY",
        "tokens_today": acc.tokens_today(user["id"]),
        "family_memory": user["role"] in FAMILY_ROLES,
        "vault": box.available,
        "credentials": {"apple_calendar": calendar_tool.CREDENTIAL in creds, "gmail": gmail_tool.CREDENTIAL in creds},
    }


@app.get("/api/me")
def me(user: dict = Depends(current_user)):
    return _me(user)


class MePatch(BaseModel):
    display_name: str | None = Field(default=None, max_length=60)
    persona_id: str | None = None  # "" = THURSDAY as she is


@app.patch("/api/me")
def update_me(body: MePatch, user: dict = Depends(current_user)):
    fields: dict[str, Any] = {}
    if body.display_name is not None and body.display_name.strip():
        fields["display_name"] = body.display_name.strip()
    if body.persona_id is not None:
        if body.persona_id and not accounts.shared().get_persona(body.persona_id):
            raise HTTPException(status_code=404, detail="persona not found")
        fields["persona_id"] = body.persona_id or None
    return _me(accounts.shared().update_user(user["id"], **fields))


class VoiceIn(BaseModel):
    voice: Literal["tara", "rocky"] | None = None
    volume: int | None = Field(default=None, ge=1, le=100)   # his voice, percent (mind.voice_style squares it)
    speed: int | None = Field(default=None, ge=65, le=135)   # percent of normal pace
    alarm_volume: int | None = Field(default=None, ge=10, le=100)  # his voice when an alarm wakes him
    alarm_chime: int | None = Field(default=None, ge=0, le=100)    # the chime; 0 = none
    alarm_gentle: bool | None = None                               # chime starts soft and rises
    alarm_training: bool | None = None                             # today's workout in the briefing
    alarm_phone: bool | None = None                                # push to his phone if he doesn't answer
    alarm_music: bool | None = None                                # music fades in instead of the chime
    alarm_check: bool | None = None                                # "good night" checks tomorrow's alarm
    alarm_music_query: str | None = Field(default=None, max_length=120)
    alarm_sound: str | None = Field(default=None, max_length=32)  # a name from mind.ALARM_SOUNDS


# Whose voice speaks to this user (mind.voice_style): the UI's Tara/Rocky toggle. "switch to Tara" by voice
# sets the same setting (mind.voice_setting).
@app.get("/api/greetings")
def greetings_index(user: dict = Depends(current_user)):
    """The current batch of wake greetings: the page fetches /api/greetings/<version>/<i>.wav when version changes."""
    return {"version": greetings.version, "count": len(greetings.clips)}


@app.get("/api/greetings/{version}/{i}.wav")
def greeting_clip(version: int, i: int, user: dict = Depends(current_user)):
    if version != greetings.version or not 0 <= i < len(greetings.clips):
        raise HTTPException(status_code=404)
    return Response(greetings.clips[i], media_type="audio/wav", headers={"Cache-Control": "private, max-age=86400"})


@app.post("/api/voice/warm")
async def warm_voice(user: dict = Depends(current_user)):
    """The page opened or came back to the front: warm her voice if it's gone cold (voice_ws.warm_tts), so the first
    reply doesn't wait ~2.3 s for it."""
    import voice_ws
    model = voice_ws.warm_model(user, "page") if user["id"] == OWNER else False  # her prompt too, not just her voice
    return {"warming": voice_ws.warm_tts("page"), "model": model}


@app.get("/api/voice")
def get_voice(user: dict = Depends(current_user)):
    import mind
    s = mind.VOICE | {k: v for k, v in initalize_db().get_settings(user["id"]).items() if k in mind.VOICE}
    return {"voice": "tara" if voice_style(user["id"])["voice"] == "tara" else "rocky",
            "volume": s["voice_volume"], "speed": s["voice_speed"], "alarm_volume": s["alarm_volume"],
            "alarm_chime": s["alarm_chime"], "alarm_gentle": bool(s["alarm_gentle"]),
            **{k: bool(s[k]) for k in ("alarm_training", "alarm_phone", "alarm_music", "alarm_check")},
            "alarm_music_query": alarms.music_query(),
            "alarm_sound": mind.alarm_sound_name(s["alarm_sound"]), "alarm_sounds": list(mind.ALARM_SOUNDS)}


class AskIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)
    conversation_id: str | None = None


_siri_threads: dict[str, tuple[str, float]] = {}  # user -> (conversation, last used): follow-ups keep context


@app.post("/api/ask")
async def ask(body: AskIn, user: dict = Depends(current_user)):
    """One question, one spoken-style answer: the Siri Shortcut ("Hey Siri, THURSDAY") on iPhone, Apple Watch and
    CarPlay sends what he said here with a device token and speaks the reply. Follow-ups within 10 minutes stay in
    the same conversation."""
    cid = body.conversation_id
    if not cid and (last := _siri_threads.get(user["id"])) and time.time() - last[1] < 600:
        cid = last[0]
    parts, reply = [], ""
    context = {"timezone": os.getenv("THURSDAY_TZ", "America/New_York")}  # Siri sends no page context
    async for ev in stream_prompt(body.text, "voice", conversation_id=cid, context=context, user=user):
        if ev["type"] == "conversation":
            cid = ev["id"]
        elif ev["type"] == "delta":
            parts.append(ev["text"])
        elif ev["type"] == "done":
            reply = ev.get("reply") or ""
    _siri_threads[user["id"]] = (cid, time.time())
    text = strip_voice_tags(reply or "".join(parts)).strip()
    return {"reply": text or "Sorry, I didn't get anything back.", "conversation_id": cid}


async def _shortcut_body(request: Request) -> AskIn:
    """What a Shortcut sends, however it was set up: JSON or Form, and "text" in any case ("Text" is what the field
    box suggests). A 422 for these was silent on the phone (2026-11-09); now it says what was missing."""
    raw = await request.body()
    try:
        data = json.loads(raw) if raw[:1] in (b"{", b"[") else dict(parse_qsl(raw.decode("utf-8", "replace")))
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    # Field names as typed into the Shortcut's boxes: "Text", " text", "text =" (seen 2026-11-09) all mean text.
    lower = {re.sub(r"[^a-z_]", "", str(k).lower()): v for k, v in data.items()}
    text = " ".join(str(lower.get("text") or "").split())[:2000]
    if not text:
        logging.getLogger("thursday.voice").warning("phone: no text in the request (fields: %s, type %s)",
                                                    sorted(lower)[:8], request.headers.get("content-type", "?"))
        raise HTTPException(status_code=422, detail="Send what he said in a field named text")
    return AskIn(text=text, conversation_id=lower.get("conversation_id") or None)


@app.post("/api/phone")
async def phone_turn(request: Request, user: dict = Depends(current_user)):
    """The iPhone Shortcut ("Hey Siri, THURSDAY", phone.py): his words in; what to say, and the one thing his phone
    should do (call, message, open, timer), out. Follow-ups within 10 minutes keep the conversation."""
    body = await _shortcut_body(request)
    if answered := phone.confirm_message(user["id"], body.text):  # "yes" to "Send it?": no model needed
        return {**answered, "conversation_id": body.conversation_id}
    cid = body.conversation_id
    if not cid and (last := _siri_threads.get(user["id"])) and time.time() - last[1] < 600:
        cid = last[0]
    box: dict = {}
    token = phone.ACTION.set(box)  # the phone_ tools write here; copied into their threads with the context
    try:
        parts, reply = [], ""
        context = {"timezone": os.getenv("THURSDAY_TZ", "America/New_York"), "channel": "phone"}
        async for ev in stream_prompt(body.text, "voice", conversation_id=cid, context=context, user=user):
            if ev["type"] == "conversation":
                cid = ev["id"]
            elif ev["type"] == "delta":
                parts.append(ev["text"])
            elif ev["type"] == "done":
                reply = ev.get("reply") or ""
        _siri_threads[user["id"]] = (cid, time.time())
        return {**phone.respond(strip_voice_tags(reply or "".join(parts))), "conversation_id": cid}
    finally:
        phone.ACTION.reset(token)


class PhonePrefsIn(BaseModel):
    music_app: Literal["youtube", "apple", "spotify"]


@app.get("/api/phone/prefs")
def get_phone_prefs(user: dict = Depends(owner_only)):
    # The address his phone uses (the tailnet URL), not the page's own: opened on the Mac, that was localhost.
    return {**phone.prefs(), "base_url": approvals.PUBLIC_URL}


@app.put("/api/phone/prefs")
def set_phone_prefs(body: PhonePrefsIn, user: dict = Depends(owner_only)):
    return phone.set_prefs(body.music_app)


@app.post("/api/voice/diag")
async def voice_diag(request: Request, user: dict = Depends(current_user)):
    """Voice mode's steps from the device itself, before any socket exists: where opening it stops."""
    try:
        d = json.loads((await request.body())[:2000])
    except ValueError:
        return Response(status_code=204)
    logging.getLogger("thursday.voice").info("voice client step: %s",
                                            " ".join(f"{k}={str(v)[:40]}" for k, v in list(d.items())[:12]))
    return Response(status_code=204)


@app.put("/api/voice")
def set_voice(body: VoiceIn, user: dict = Depends(current_user)):
    """Whose voice, how loud, how fast: any of them; the next thing he says uses it (satellite cues too)."""
    db = initalize_db()
    if body.voice is not None:
        db.set_setting(user["id"], "voice_tara", int(body.voice == "tara"))
    if body.volume is not None:
        db.set_setting(user["id"], "voice_volume", body.volume)
    if body.speed is not None:
        db.set_setting(user["id"], "voice_speed", body.speed)
    for key in ("alarm_volume", "alarm_chime"):
        if getattr(body, key) is not None:
            db.set_setting(user["id"], key, getattr(body, key))
    for key in ("alarm_gentle", "alarm_training", "alarm_phone", "alarm_music", "alarm_check"):
        if getattr(body, key) is not None:
            db.set_setting(user["id"], key, int(getattr(body, key)))
    if body.alarm_music_query is not None:
        alarms.set_music_query(body.alarm_music_query)
    if body.alarm_sound is not None:
        import mind
        if body.alarm_sound not in mind.ALARM_SOUNDS:
            raise HTTPException(status_code=422, detail="Unknown alarm sound")
        db.set_setting(user["id"], "alarm_sound", mind.ALARM_SOUNDS.index(body.alarm_sound))
    return get_voice(user)


@app.post("/api/alarms/test")
async def test_alarm(user: dict = Depends(admin_only)):
    """The alarm as it will sound, on the satellite now: the chime at his level (as on a third try, full), then a
    line in his alarm voice. For tuning the levels without waiting for the morning."""
    import mind
    targets = alarms._ring_targets(user["id"])  # his phone on its stand first, as a real alarm
    if not targets:
        raise HTTPException(503, "No satellite is connected")
    for sat in targets:
        audio = await synthesize_ahead(sat.http, "Good morning. This is how loud I'll be when I wake you.",
                                       mind.alarm_style(user["id"]))
        if audio and await sat.announce(audio=audio, cue="alarm", alarm_try=3):
            return {"ok": True}
    raise HTTPException(409, "The satellite is busy right now")


@app.get("/api/alarms/next")
def next_alarm(user: dict = Depends(admin_only)):
    """His next alarm within a day, for the stand: the chip under the clock and the sunrise before it."""
    import mind
    from datetime import datetime, timezone
    found = alarms.next_alarm(initalize_db().list_alarms(user["id"]), datetime.now(timezone.utc))
    return {"at": found[1].isoformat() if found else None, "id": found[0]["id"] if found else None,
            "repeats": bool(found and found[0]["days"]), "sound": mind.alarm_sound(user["id"]),
            "ringing": alarms.ringing(user["id"])}  # {"id", "label", "since"} while one goes off, else null


@app.get("/api/alarms/upcoming")
def upcoming_alarms(user: dict = Depends(admin_only)):
    """His rings in the next day, for the iPhone's backup alarms (AlarmKit): each a moment after THURSDAY's own, and
    cancelled by the phone when THURSDAY rings it, so they only go off when she couldn't."""
    import mind
    from datetime import datetime, timezone
    found = alarms.upcoming(initalize_db().list_alarms(user["id"]), datetime.now(timezone.utc))
    return {"rings": [{"id": a["id"], "at": at.isoformat(), "label": a.get("label") or ""} for a, at in found],
            "sound": mind.alarm_sound(user["id"])}


@app.get("/api/widget")
async def widget_api(user: dict = Depends(admin_only)):
    """The iPhone's home screen and StandBy widgets (2026-12-24), in one request: the next alarm, the timers, the
    music, today's weather and next event, and whether she has a thought for him."""
    import briefing
    import music
    import voice_ws
    from datetime import datetime, timezone
    found = alarms.next_alarm(initalize_db().list_alarms(user["id"]), datetime.now(timezone.utc))
    try:
        now = await asyncio.to_thread(music.now_playing)
    except Exception:
        now = {}
    day = await asyncio.to_thread(briefing.today)
    return {"alarm": found[1].isoformat() if found else None,
            "timers": timers.snapshot()["timers"],
            "music": {"connected": bool(now.get("connected")), "title": now.get("title") or "",
                      "artist": now.get("artist") or "", "playing": bool(now.get("playing"))},
            "weather": day["weather"], "next": day["next"],
            "thought": voice_ws._pending_thought(user["id"]) is not None}


@app.post("/api/alarms/{alarm_id}/skip")
def skip_alarm(alarm_id: str, user: dict = Depends(admin_only)):
    """The stand's "Skip this one": a repeating alarm passes its next ring; a one-off turns off."""
    from datetime import datetime, timezone
    alarm = next((a for a in initalize_db().list_alarms(user["id"]) if a["id"] == alarm_id), None)
    if not alarm:
        raise HTTPException(status_code=404, detail="alarm not found")
    return alarms.skip_next(alarm, datetime.now(timezone.utc))


class SnoozeIn(BaseModel):
    minutes: int | None = Field(default=None, ge=1, le=60)


def _alarm_tool(user: dict, run):
    """An alarm tool (alarm_tools) from a button: the same as saying it, in his timezone."""
    import mind
    from calendar_tool import TURN
    token = TURN.set({"user": user["id"], "timezone": mind.VOICE_TZ.key})
    try:
        result = run()
    finally:
        TURN.reset(token)
    if not result.ok:
        raise HTTPException(409, result.error or "Couldn't do that")
    return result.data or {"ok": True}


@app.post("/api/alarms/snooze")
def snooze_alarm(body: SnoozeIn, user: dict = Depends(admin_only)):
    """The ringing screen's Snooze: like saying "five more minutes"."""
    import alarm_tools
    return _alarm_tool(user, lambda: alarm_tools.alarm_snooze({"minutes": body.minutes}))


@app.get("/api/briefing")
async def morning_card(user: dict = Depends(owner_only)):
    """The stand's morning card (briefing.py): facts now, her line once it's written."""
    import briefing
    return await asyncio.to_thread(briefing.card)


@app.post("/api/briefing/speak")
async def speak_morning_card(user: dict = Depends(owner_only)):
    """The card's ▶: she reads it, on his stand (else the satellite)."""
    import briefing
    import mind
    c = await asyncio.to_thread(briefing.card)
    text = briefing.spoken(c) if c.get("show") else ""
    if not text:
        raise HTTPException(404, "No morning card right now")
    style = mind.voice_style(user["id"])
    if style.get("voice") != "tara":
        import eridian
        text = eridian.translate(text)
    for target in [t for t in alarms._ring_targets(user["id"]) if t.state == "idle"]:
        audio = await synthesize_ahead(target.http, text, style)
        if audio and await target.announce(audio=audio, cue="announce"):
            return {"ok": True}
    raise HTTPException(409, "Nothing free to read it on")


class CookStepIn(BaseModel):
    move: Literal["next", "back", "repeat", "goto", "ingredients"] = "next"
    step: int | None = Field(default=None, ge=1, le=60)


@app.get("/api/cook")
def cook_state(user: dict = Depends(owner_only)):
    return cook.state()


@app.post("/api/cook/step")
def cook_move(body: CookStepIn, user: dict = Depends(owner_only)):
    """The cook view's back / next (her voice does the same through cook_step)."""
    if not cook.move(body.move, body.step):
        raise HTTPException(404, "Not cooking")
    return cook.state()


class DjPlayIn(BaseModel):
    songs: list[str] = Field(min_length=1, max_length=50)  # YouTube Music ids, or names to search for


def _dj_owner(user: dict = Depends(owner_only)) -> dict:
    """DJ mode: his alone, and only while DJ_MODE is on (it breaks YouTube's terms)."""
    import dj
    if not dj.allowed(user):
        raise HTTPException(404, "Not found")
    return user


@app.post("/api/dj/play")
async def dj_play(body: DjPlayIn, user: dict = Depends(_dj_owner)):
    """A set of songs, mixed (dj_mix): slice 3's way to try the mixer before she picks the songs."""
    import dj_mix
    try:
        ids = [await dj_mix.find(" ".join(q.split())[:200]) for q in body.songs]
        await dj_mix.LIVE.play(ids)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)[:200])
    return dj_mix.LIVE.state()


class DjStartIn(BaseModel):
    vibe: str = Field(default="party", max_length=120)  # a preset, "my likes", or his own description


class DjSayIn(BaseModel):
    song: str = Field(default="", max_length=200)
    say: str = Field(default="", max_length=200)


@app.post("/api/dj/start")
async def dj_start(body: DjStartIn, user: dict = Depends(_dj_owner)):
    """Her set for a vibe: she picks every song (dj_set)."""
    import dj_mix
    try:
        await dj_mix.LIVE.start(body.vibe)
    except RuntimeError as exc:  # ours, said plainly ("Nothing I found fits ...")
        raise HTTPException(409, str(exc)[:200])
    except Exception as exc:  # the app, YouTube or a song: say what, never a bare 500
        raise HTTPException(409, f"Couldn't start the set ({type(exc).__name__}). Try again in a moment.")
    return dj_mix.LIVE.state()


@app.post("/api/dj/request")
async def dj_request(body: DjSayIn, user: dict = Depends(_dj_owner)):
    import dj_mix
    if not dj_mix.LIVE.on or not body.song.strip():
        raise HTTPException(409, "No set playing" if not dj_mix.LIVE.on else "Which song?")
    try:
        await dj_mix.LIVE.request(" ".join(body.song.split()))
    except ValueError as exc:
        raise HTTPException(404, str(exc)[:200])
    return dj_mix.LIVE.state()


class DjRemoveIn(BaseModel):
    video_id: str = Field(min_length=11, max_length=11, pattern=r"^[A-Za-z0-9_-]{11}$")


@app.post("/api/dj/remove")
async def dj_remove(body: DjRemoveIn, user: dict = Depends(_dj_owner)):
    import dj_mix
    if not dj_mix.LIVE.on:
        raise HTTPException(409, "No set playing")
    if not dj_mix.LIVE.remove(body.video_id):
        raise HTTPException(404, "Not in Up next")
    return dj_mix.LIVE.state()


@app.post("/api/dj/skip")
async def dj_skip(user: dict = Depends(_dj_owner)):
    import dj_mix
    if not dj_mix.LIVE.on:
        raise HTTPException(409, "No set playing")
    dj_mix.LIVE.skip()
    return dj_mix.LIVE.state()


@app.post("/api/dj/steer")
async def dj_steer(body: DjSayIn, user: dict = Depends(_dj_owner)):
    import dj_mix
    if not dj_mix.LIVE.on or not body.say.strip():
        raise HTTPException(409, "No set playing" if not dj_mix.LIVE.on else "Say how")
    return {**dj_mix.LIVE.state(), "understood": dj_mix.LIVE.steer(body.say)}


@app.get("/api/dj/mac-feed")
async def dj_mac_feed(request: Request):
    """DJ mode's mix as raw s16le (music.TAP_FORMAT) for the Mac's own player (mac/dj_player), which holds the music
    tap's token. Silent (nothing sent) unless a set plays with the output on the Mac."""
    import hmac
    import dj
    import music
    if not dj.DJ_MODE or not music.TAP_TOKEN or not hmac.compare_digest(
            request.headers.get("x-music-tap-token", ""), music.TAP_TOKEN):
        raise HTTPException(404, "Not found")

    async def feed():
        buf = bytearray()
        music._mac_listeners.append(buf)
        try:
            while not await request.is_disconnected():
                if buf:
                    chunk = bytes(buf)
                    del buf[:]
                    yield chunk
                await asyncio.sleep(0.02)
        finally:
            music._mac_listeners[:] = [b for b in music._mac_listeners if b is not buf]
    return StreamingResponse(feed(), media_type="audio/L16")


@app.post("/api/dj/stop")
async def dj_stop(user: dict = Depends(_dj_owner)):
    import dj_mix
    await dj_mix.LIVE.stop()
    return dj_mix.LIVE.state()


@app.get("/api/dj")
def dj_state(user: dict = Depends(_dj_owner)):
    import dj_mix
    return dj_mix.LIVE.state()


@app.post("/api/cook/timer")
def cook_timer(user: dict = Depends(owner_only)):
    """The step's timer chip: a timer for this step, labeled with the dish."""
    if not cook.start_step_timer():
        raise HTTPException(404, "This step has no timer")
    return {**timers.snapshot(), "cook": cook.state()}


class CookTickIn(BaseModel):
    index: int = Field(ge=0, le=60)
    have: bool = True


@app.post("/api/cook/tick")
def cook_tick(body: CookTickIn, user: dict = Depends(owner_only)):
    """An ingredient ticked off (or back on) the list."""
    if not cook.tick(body.index, body.have):
        raise HTTPException(404, "Not on the list")
    return cook.state()


class CookServingsIn(BaseModel):
    servings: int = Field(ge=1, le=100)


@app.post("/api/cook/servings")
def cook_servings(body: CookServingsIn, user: dict = Depends(owner_only)):
    if not cook.set_servings(n=body.servings):
        raise HTTPException(404, "Can't change the servings")
    return cook.state()


@app.get("/api/cook/photo")
def cook_photo(user: dict = Depends(owner_only)):
    """The dish's photo, read from the recipe's site by this server."""
    if not (got := cook.photo()):
        raise HTTPException(404, "No photo")
    return Response(got[0], media_type=got[1], headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})


@app.delete("/api/cook")
def cook_end(user: dict = Depends(owner_only)):
    cook.stop()
    return cook.state()


# His saved recipes (cookbook.py), in the Health page's Food tab.
@app.get("/api/cookbook")
def cookbook_list(user: dict = Depends(owner_only)):
    return {"recipes": cookbook.listing()}


@app.post("/api/cookbook/{recipe_id}/cook")
def cookbook_cook(recipe_id: str, user: dict = Depends(owner_only)):
    if not (r := cookbook.get(recipe_id)):
        raise HTTPException(404, "That recipe isn't saved any more")
    cook.begin(r)
    return cook.state()


@app.get("/api/cookbook/{recipe_id}/photo")
def cookbook_photo(recipe_id: str, user: dict = Depends(owner_only)):
    if not (got := cookbook.photo(recipe_id)):
        raise HTTPException(404, "No photo")
    return Response(got[0], media_type=got[1], headers={"Cache-Control": "private, max-age=86400", "X-Content-Type-Options": "nosniff"})


@app.delete("/api/cookbook/{recipe_id}", status_code=204)
def cookbook_remove(recipe_id: str, user: dict = Depends(owner_only)):
    if not cookbook.remove(recipe_id):
        raise HTTPException(404, "That recipe isn't saved any more")


class TimerAddIn(BaseModel):
    minutes: float = Field(default=1, gt=0, le=60)


@app.get("/api/timers")
def list_timers(user: dict = Depends(admin_only)):
    return timers.snapshot()


@app.post("/api/timers/{timer_id}/add")
def add_to_timer(timer_id: str, body: TimerAddIn, user: dict = Depends(admin_only)):
    """The stand's +1 min (a finished timer starts again with that much)."""
    if not timers.extend(timer_id, body.minutes * 60):
        raise HTTPException(404, "No such timer")
    return timers.snapshot()


@app.delete("/api/timers/{timer_id}")
def stop_timer(timer_id: str, user: dict = Depends(admin_only)):
    """The stand's Stop."""
    timers.stop(timer_id)
    return timers.snapshot()


@app.post("/api/alarms/dismiss")
def dismiss_alarm(user: dict = Depends(admin_only)):
    """The ringing screen's Stop: like saying "I'm up"."""
    import alarm_tools
    return _alarm_tool(user, lambda: alarm_tools.alarm_dismiss({}))


class MusicControlIn(BaseModel):
    action: Literal["pause", "resume", "next", "previous", "set_volume", "like", "seek", "shuffle", "repeat",
                    "play_index", "output"]
    level: int | None = Field(default=None, ge=0, le=100)
    seconds: float | None = Field(default=None, ge=0)
    index: int | None = Field(default=None, ge=0, le=500)
    repeat: int | None = Field(default=None, ge=0, le=2)     # 0 off, 1 all, 2 one
    where: Literal["satellite", "mac", "phone"] | None = None


@app.get("/api/music/now")
async def music_now_api(user: dict = Depends(admin_only)):
    import music
    if music.DJ["on"]:  # DJ mode is the music now (YouTube Music Desktop is paused)
        import dj_mix
        return dj_mix.LIVE.now_playing()
    try:
        return await asyncio.to_thread(music.now_playing)
    except Exception as exc:
        return {"connected": False, "error": type(exc).__name__}


@app.post("/api/music/control")
async def music_control_api(body: MusicControlIn, user: dict = Depends(admin_only)):
    """The web player's buttons: the same commands as the music_control tool, plus seeking."""
    import music
    direct = {"seek": ("seekTo", body.seconds or 0), "shuffle": ("shuffle", None),
              "repeat": ("repeatMode", body.repeat or 0), "play_index": ("playQueueIndex", body.index or 0)}
    try:
        if body.action == "output":
            r = await asyncio.to_thread(music.music_output, {"where": body.where})
            if not r.ok:
                raise HTTPException(status_code=400, detail=r.error)
            return {"done": "output", **(r.data or {})}
        if body.action in direct:
            await asyncio.to_thread(music._cmd, *direct[body.action])
        else:
            r = await asyncio.to_thread(music.music_control, {"action": body.action, "level": body.level})
            if not r.ok:
                raise HTTPException(status_code=503, detail=r.error)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"YouTube Music didn't take it: {type(exc).__name__}")
    # The cache shows the result at once; the refresher confirms it within ~5 s.
    if body.action in ("next", "play_index"):
        music.patch_skip(body.index if body.action == "play_index" else None)
    music.patch(**{"pause": {"playing": False}, "resume": {"playing": True}, "set_volume": {"volume": body.level},
                   "seek": {"progress": body.seconds}, "repeat": {"repeat": body.repeat or 0}}.get(body.action, {}))
    return {"done": body.action}


class MusicItemIn(BaseModel):
    kind: Literal["song", "artist", "album", "playlist", "likes"]
    id: str = Field(min_length=1, max_length=200)
    title: str = Field(default="", max_length=300)
    subtitle: str = Field(default="", max_length=300)
    art: str = Field(default="", max_length=1000)


class MusicPinIn(BaseModel):
    item: MusicItemIn
    on: bool = True


@app.get("/api/music/browse")
async def music_browse_api(user: dict = Depends(admin_only)):
    """The music sheet's start: THURSDAY's picks for now, the moods, what he played lately and most, his pins."""
    import music
    try:
        got_picks = await asyncio.wait_for(asyncio.to_thread(music.picks), 6)
    except Exception:
        got_picks = []  # YouTube Music slow or down: the rest still shows
    return {"picks": got_picks, "moods": music.MOODS, "recent": music.recent(), "go_tos": music.go_tos(),
            "pins": music.pins()}


@app.get("/api/music/stream")
async def music_stream_api(app: bool = False, kbps: int | None = Query(default=None, ge=32, le=320),
                           user: dict = Depends(admin_only)):
    """The Mac's music as a live MP3 stream, for "This iPhone" (music.phone_stream). No length, no ranges: radio.
    app=1 is the iPhone app, which lowers its own copy under her (music.duck). kbps: 96 on cellular (data saver),
    160 when not given (music.PHONE_KBPS)."""
    import music
    return StreamingResponse(music.phone_stream(app, kbps), media_type="audio/mpeg",
                             headers={"Cache-Control": "no-store", "Accept-Ranges": "none", "X-Content-Type-Options": "nosniff"})


@app.get("/api/music/hls/index.m3u8")
async def music_hls_playlist(app: bool = False, kbps: int | None = Query(default=None, ge=32, le=320),
                             user: dict = Depends(admin_only)):
    """ "This iPhone" as HLS, how iOS plays live audio (music.hls_touch); the segments are next to it. kbps as for
    /api/music/stream (96 on cellular); one segmenter for all, so a new bitrate restarts it."""
    import music
    music.heard_by(app=app)  # the app ducks its own copy; Safari needs the Mac's volume lowered (music.duck)
    if not await music.hls_touch(kbps):
        raise HTTPException(503, "The music stream didn't start")
    with open(os.path.join(music.HLS_DIR, "index.m3u8"), "rb") as f:
        body = f.read()
    return Response(body, media_type="application/vnd.apple.mpegurl", headers={"Cache-Control": "no-store"})


@app.get("/api/music/hls/{name}")
async def music_hls_segment(name: str, user: dict = Depends(admin_only)):
    import music
    await music.hls_touch()
    path = music.hls_file(name)
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="video/mp2t", headers={"Cache-Control": "no-store"})


@app.get("/api/music/search")
async def music_search_api(q: str = Query(min_length=1, max_length=200), user: dict = Depends(admin_only)):
    import music
    try:
        return await asyncio.wait_for(asyncio.to_thread(music.search, q), 10)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"YouTube Music search failed: {type(exc).__name__}")


@app.get("/api/music/mood")
async def music_mood_api(name: str = Query(min_length=1, max_length=60), user: dict = Depends(admin_only)):
    import music
    try:
        return {"playlists": await asyncio.wait_for(asyncio.to_thread(music.mood_playlists, name), 10)}
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"YouTube Music moods failed: {type(exc).__name__}")


@app.post("/api/music/play")
async def music_play_api(body: MusicItemIn, user: dict = Depends(admin_only)):
    import music
    try:
        return await asyncio.to_thread(music.play_item, body.kind, body.id, body.title)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"YouTube Music didn't take it: {type(exc).__name__}")


@app.post("/api/music/pin")
async def music_pin_api(body: MusicPinIn, user: dict = Depends(admin_only)):
    import music
    return {"pins": await asyncio.to_thread(music.pin, body.item.model_dump(), body.on)}


class PasswordIn(BaseModel):
    current: str = Field(max_length=256)
    new: str = Field(max_length=256)


@app.post("/api/me/password")
def change_password(body: PasswordIn, user: dict = Depends(current_user)):
    if not accounts.check_password(body.current, user.get("password_hash")):
        raise HTTPException(status_code=403, detail="current password is wrong")
    try:
        accounts.shared().update_user(user["id"], password=body.new)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return {"ok": True}  # every session is logged out, this one included


@app.get("/api/me/facts")
def my_facts(user: dict = Depends(current_user)):
    return {k: v for k, v in initalize_db().list_facts(user["id"]).items() if not k.startswith("_")}


class FactIn(BaseModel):
    value: str = Field(min_length=1, max_length=500)


@app.put("/api/me/facts/{key:path}")
def set_my_fact(key: str, body: FactIn, user: dict = Depends(current_user)):
    """Add or correct something THURSDAY knows about you (the memory page)."""
    key = "_".join(key.lower().split())[:60]
    if not key or key.startswith("_"):
        raise HTTPException(status_code=422, detail="name it in a few words")
    initalize_db().upsert_fact(user["id"], key, body.value.strip(), source="settings")
    return {"key": key, "value": body.value.strip()}


class InstructionsIn(BaseModel):
    text: str = Field(max_length=1500)


@app.get("/api/me/instructions")
def get_instructions(user: dict = Depends(current_user)):
    return {"text": initalize_db().instructions(user["id"])}


@app.put("/api/me/instructions")
def put_instructions(body: InstructionsIn, user: dict = Depends(current_user)):
    initalize_db().set_instructions(user["id"], body.text.strip())
    return {"text": body.text.strip()}


@app.get("/api/me/memories")
def my_memories(user: dict = Depends(current_user)):
    """What he remembers from past conversations (one summary each), newest first."""
    return initalize_db().recent_memories(None, user_id=user["id"], limit=100)


@app.delete("/api/me/memories/{conversation_id}")
def forget_memory(conversation_id: str, user: dict = Depends(current_user)):
    if not initalize_db().delete_memory(conversation_id, user["id"]):
        raise HTTPException(status_code=404, detail="memory not found")
    return {"deleted": conversation_id}


@app.delete("/api/me/facts/{key:path}")
def forget_my_fact(key: str, user: dict = Depends(current_user)):
    if not initalize_db().delete_fact(user["id"], key):
        raise HTTPException(status_code=404, detail="fact not found")
    return {"deleted": key}


class AppleCalendarIn(BaseModel):
    username: str = Field(min_length=3, max_length=200)      # Apple ID email
    app_password: str = Field(min_length=8, max_length=64)   # appleid.apple.com > App-Specific Passwords


@app.put("/api/me/credentials/apple_calendar")
async def save_apple_calendar(body: AppleCalendarIn, user: dict = Depends(current_user)):
    box = vault.shared()
    if not box.available:
        raise HTTPException(status_code=503, detail="the vault isn't set up on the server")
    try:  # check them against iCloud before keeping them
        calendars = await asyncio.wait_for(asyncio.to_thread(
            calendar_tool.discover, body.username.strip(), body.app_password.strip()), timeout=20)
    except Exception as exc:
        logger.info("apple calendar check failed for %s: %s", user["username"], type(exc).__name__)
        raise HTTPException(status_code=400, detail="iCloud didn't accept those; check the Apple ID and app-specific password")
    box.set(user["id"], calendar_tool.CREDENTIAL, {"username": body.username.strip(), "app_password": body.app_password.strip()})
    calendar_tool.forget(user["id"])
    return {"ok": True, "calendars": len(calendars)}


class GmailIn(BaseModel):
    username: str = Field(min_length=3, max_length=200)      # his Gmail address
    app_password: str = Field(min_length=16, max_length=40)  # myaccount.google.com/apppasswords (16 letters)


@app.put("/api/me/credentials/gmail")
async def save_gmail(body: GmailIn, user: dict = Depends(owner_only)):
    box = vault.shared()
    if not box.available:
        raise HTTPException(status_code=503, detail="the vault isn't set up on the server")
    try:  # check them against Gmail before keeping them
        await asyncio.wait_for(asyncio.to_thread(gmail_tool.check, body.username.strip(), body.app_password.strip()), 20)
    except Exception as exc:
        logger.info("gmail check failed: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="Gmail didn't accept those: check the address and the app password")
    box.set(user["id"], gmail_tool.CREDENTIAL, {"username": body.username.strip(), "app_password": body.app_password.strip()})
    return {"ok": True}


@app.delete("/api/me/credentials/gmail")
def remove_gmail(user: dict = Depends(owner_only)):
    vault.shared().delete(user["id"], gmail_tool.CREDENTIAL)
    return {"ok": True}


@app.delete("/api/me/credentials/apple_calendar")
def remove_apple_calendar(user: dict = Depends(current_user)):
    vault.shared().delete(user["id"], calendar_tool.CREDENTIAL)
    calendar_tool.forget(user["id"])
    return {"ok": True}


# ---------------- family memory (admin + family) ----------------

class FactIn(BaseModel):
    key: str = Field(min_length=1, max_length=80)
    value: str = Field(min_length=1, max_length=500)


@app.get("/api/family/facts")
def family_facts(user: dict = Depends(family_only)):
    return initalize_db().list_facts(FAMILY)


@app.put("/api/family/facts")
def save_family_fact(body: FactIn, user: dict = Depends(family_only)):
    key = " ".join(body.key.split()).lower().replace(" ", "_")
    initalize_db().upsert_fact(FAMILY, key, body.value.strip(), source=f"user:{user['username']}")
    return {"key": key, "value": body.value.strip()}


@app.delete("/api/family/facts/{key:path}")
def forget_family_fact(key: str, user: dict = Depends(family_only)):
    if not initalize_db().delete_fact(FAMILY, key):
        raise HTTPException(status_code=404, detail="fact not found")
    return {"deleted": key}


# ---------------- personas ----------------

class PersonaIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    prompt: str = Field(min_length=1, max_length=8000)


@app.get("/api/personas")
def list_personas(user: dict = Depends(current_user)):
    rows = accounts.shared().list_personas()
    # Everyone can pick one; only the admin sees (and edits) the prompts.
    return [r if user["role"] == "admin" else {"id": r["id"], "name": r["name"]} for r in rows]


@app.post("/api/personas", status_code=201)
def create_persona(body: PersonaIn, user: dict = Depends(admin_only)):
    try:
        return accounts.shared().save_persona(body.name, body.prompt)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.put("/api/personas/{persona_id}")
def update_persona(persona_id: str, body: PersonaIn, user: dict = Depends(admin_only)):
    if not accounts.shared().get_persona(persona_id):
        raise HTTPException(status_code=404, detail="persona not found")
    return accounts.shared().save_persona(body.name, body.prompt, persona_id)


@app.delete("/api/personas/{persona_id}")
def delete_persona(persona_id: str, user: dict = Depends(admin_only)):
    if not accounts.shared().delete_persona(persona_id):
        raise HTTPException(status_code=404, detail="persona not found")
    return {"deleted": persona_id}


# ---------------- people and devices (admin) ----------------

class UserIn(BaseModel):
    username: str = Field(max_length=32)
    display_name: str = Field(default="", max_length=60)
    role: str
    password: str = Field(max_length=256)
    daily_token_limit: int | None = Field(default=None, ge=0)


class UserPatch(BaseModel):
    display_name: str | None = Field(default=None, max_length=60)
    role: str | None = None
    password: str | None = Field(default=None, max_length=256)
    daily_token_limit: int | None = Field(default=None, ge=0)
    clear_limit: bool = False   # daily_token_limit can't say "no limit" by itself (None = unchanged)
    disabled: bool | None = None


def _person(user: dict) -> dict:
    return {**public(user), "tokens_today": accounts.shared().tokens_today(user["id"]),
            "can_log_in": bool(user.get("password_hash"))}


@app.get("/api/users")
def list_users(user: dict = Depends(admin_only)):
    return [_person(u) for u in accounts.shared().list_users()]


@app.post("/api/users", status_code=201)
def create_user(body: UserIn, user: dict = Depends(admin_only)):
    try:
        return _person(accounts.shared().create_user(body.username, body.display_name, body.role,
                                                     body.password, body.daily_token_limit))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.patch("/api/users/{user_id}")
def update_user(user_id: str, body: UserPatch, user: dict = Depends(admin_only)):
    if not accounts.shared().get_user(user_id):
        raise HTTPException(status_code=404, detail="user not found")
    fields = body.model_dump(exclude_none=True, exclude={"clear_limit"})
    if body.clear_limit:
        fields["daily_token_limit"] = None
    try:
        return _person(accounts.shared().update_user(user_id, **fields))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


class DeviceIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    user_id: str = OWNER


@app.get("/api/devices")
def list_devices(user: dict = Depends(admin_only)):
    return accounts.shared().list_devices()


@app.post("/api/devices", status_code=201)
def create_device(body: DeviceIn, user: dict = Depends(admin_only)):
    if not accounts.shared().get_user(body.user_id):
        raise HTTPException(status_code=404, detail="user not found")
    device, token = accounts.shared().create_device(body.name, body.user_id)
    return {**device, "token": token}  # shown once; only its hash is kept


@app.delete("/api/devices/{device_id}")
def revoke_device(device_id: str, user: dict = Depends(admin_only)):
    if not accounts.shared().revoke_device(device_id):
        raise HTTPException(status_code=404, detail="device not found")
    return {"revoked": device_id}


# ---------------- the iPhone app pairs itself (2026-12-23) ----------------
# He taps "Pair the iPhone app" in Settings on the phone, where he's signed in: the page gets a one-time code and opens
# thursday://pair?server=...&code=..., the app trades the code for its own device token (shown once, kept in the
# phone's Keychain; only its hash is stored here) and from then on sends it as a Bearer token. The code is 192 random
# bits, single use, gone after PAIR_TTL_S; the token never travels in a URL.
PAIR_TTL_S = 300
_pair_codes: dict[str, tuple[str, float]] = {}  # code -> (user id, expires at, monotonic)


@app.post("/api/pair/start")
def pair_start(user: dict = Depends(admin_only)):
    now = time.monotonic()
    for code in [c for c, (_, until) in _pair_codes.items() if until < now]:
        _pair_codes.pop(code, None)
    code = secrets.token_urlsafe(24)
    _pair_codes[code] = (user["id"], now + PAIR_TTL_S)
    return {"code": code, "expires_in": PAIR_TTL_S}


class PairClaimIn(BaseModel):
    code: str = Field(min_length=16, max_length=100)
    name: str = Field(default="iPhone app", min_length=1, max_length=60)


@app.post("/api/pair/claim")
def pair_claim(body: PairClaimIn):
    """The app's first request: no login yet, only the code. Wrong, used or expired: 404, the same for all three."""
    hit = _pair_codes.pop(body.code, None)
    if not hit or hit[1] < time.monotonic() or not (user := accounts.shared().get_user(hit[0])):
        logger.warning("pairing: a code that wasn't valid")
        raise HTTPException(status_code=404, detail="That pairing code expired or was already used. Pair again.")
    device, token = accounts.shared().create_device(body.name, user["id"])
    logger.info("pairing: %s paired as device %s", body.name, device["id"][:8])
    return {"token": token, "device_id": device["id"], "user": {"id": user["id"], "name": user.get("display_name")}}


# ---------------- the rest of THURSDAY ----------------

_models_seen: dict = {"at": 0.0, "value": None}


def _model_states() -> dict:
    """Each model's state from Ollama itself: voice ready (loaded) / asleep (loads on the
    first turn); missions working / loaded / standby (pulled, unloaded between missions); either
    missing (not pulled) or offline (Ollama down). Cached 3 s: two quick local calls, at most every 3 s."""
    if time.monotonic() - _models_seen["at"] < 3 and _models_seen["value"]:
        return _models_seen["value"]
    base = OLLAMA_URL.rsplit("/api/", 1)[0]
    try:
        loaded = {m["name"] for m in requests.get(f"{base}/api/ps", timeout=1.5).json().get("models", [])}
        pulled = {m["name"] for m in requests.get(f"{base}/api/tags", timeout=1.5).json().get("models", [])}
    except (requests.RequestException, ValueError):
        value = {"voice": {"name": MODEL, "state": "offline"}, "missions": {"name": missions.MODEL, "state": "offline"}}
    else:
        def state(name: str, up: str, down: str) -> str:
            return up if name in loaded else down if name in pulled else "missing"
        working = bool(initalize_db().list_missions(status="running", limit=1))
        value = {"voice": {"name": MODEL, "state": state(MODEL, "ready", "asleep")},
                 "missions": {"name": missions.MODEL,
                              "state": "working" if working else state(missions.MODEL, "loaded", "standby")}}
    _models_seen.update(at=time.monotonic(), value=value)
    return value


@app.get("/api/info")
def api_info(user: dict = Depends(current_user)):
    # Connected satellites and their latest status report (room, mute, Wi-Fi, wake stats).
    models = dict(_model_states())  # a copy: the cache is shared
    if user["id"] != OWNER:
        models.pop("missions")  # missions are his alone
    return {"model": MODEL, "models": models, "satellites": [s.sat_status or {"room": "Satellite"} for s in SATELLITES]}


class AnnounceIn(BaseModel):
    text: str = Field(min_length=1, max_length=300)


@app.post("/api/announce")
async def api_announce(body: AnnounceIn, user: dict = Depends(family_only)):
    """Say `text` on the satellite in THURSDAY's voice ("Dinner's ready"), after a soft ping."""
    if not SATELLITES:
        raise HTTPException(503, "No satellite is connected")
    for sat in list(SATELLITES):
        audio = await synthesize_ahead(sat.http, body.text.strip())
        if not audio:
            raise HTTPException(502, "The voice server didn't return any audio")
        if await sat.announce(audio=audio, cue="announce"):
            return {"ok": True}
    raise HTTPException(409, "The satellite is busy right now")


# Automatic location: the page sends its position, rounded to ~1 km (2 decimals),
# and gets back a place name like "Austin, TX". Only those rounded coordinates leave
# the house (to OpenStreetMap's Nominatim); results are cached per rounded point.
_NOMINATIM = "https://nominatim.openstreetmap.org/reverse"
_place_cache: dict[tuple[float, float], str] = {}


@app.get("/api/whereami")
def where_am_i(lat: float, lon: float, user: dict = Depends(current_user)):
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise HTTPException(status_code=400, detail="bad coordinates")
    key = (round(lat, 2), round(lon, 2))
    if key not in _place_cache:
        try:
            resp = requests.get(_NOMINATIM, params={"format": "jsonv2", "lat": key[0], "lon": key[1], "zoom": 10},
                                headers={"User-Agent": "THURSDAY-self-hosted-assistant"}, timeout=8)
            resp.raise_for_status()
            addr = resp.json().get("address") or {}
        except requests.exceptions.RequestException as exc:
            raise HTTPException(status_code=502, detail=f"reverse geocoding failed: {exc}") from exc
        city = next((addr[k] for k in ("city", "town", "village", "hamlet", "suburb", "county") if addr.get(k)), "")
        region = (addr.get("ISO3166-2-lvl4") or "").split("-")[-1] if addr.get("country_code") == "us" else addr.get("country", "")
        if not city:
            raise HTTPException(status_code=404, detail="no place found")
        _place_cache[key] = f"{city}, {region}" if region else city
    return {"location": _place_cache[key]}


@app.get("/api/conversations")
def list_conversations(user: dict = Depends(current_user)):
    return initalize_db().list_conversations(user["id"])


@app.get("/api/conversations/{conversation_id}/messages")
def conversation_messages(conversation_id: str, limit: int = 500, user: dict = Depends(current_user)):
    db = initalize_db()
    if not db.get_conversation(conversation_id, user["id"]):
        raise HTTPException(status_code=404, detail="conversation not found")
    rows = db.recent_messages(min(limit, 2000), conversation_id=conversation_id)
    return [
        {"role": m["role"], "content": m["content"], "created_at": m["created_at"],
         **({"attachments": m["attachments"]} if m.get("attachments") else {})}
        for m in rows
        if not m["tool_name"] and m["role"] in ("user", "assistant") and (m["content"] or m.get("attachments"))
    ]


class UploadIn(BaseModel):
    name: str
    data: str  # base64 (a data: URL is fine too)


@app.post("/api/upload")
def upload(body: UploadIn, user: dict = Depends(current_user)):
    """A photo or document for the next chat message; returns its id and what the page shows."""
    import attachments
    try:
        return attachments.save(user["id"], body.name, body.data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.get("/api/upload/{upload_id}")
def upload_file(upload_id: str, user: dict = Depends(current_user)):
    """One of his own uploads, for the chat's thumbnails and document links."""
    import attachments
    row = attachments.get(user["id"], upload_id)
    if not row:
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(row["path"], media_type=row["mime"], filename=row["name"],
                        content_disposition_type="inline", headers={"Cache-Control": "private, max-age=86400"})


class RenameIn(BaseModel):
    title: str | None = None
    pinned: bool | None = None


@app.patch("/api/conversations/{conversation_id}")
def rename_conversation(conversation_id: str, body: RenameIn, user: dict = Depends(current_user)):
    """Rename and/or pin."""
    db = initalize_db()
    out: dict = {"id": conversation_id}
    if body.pinned is not None:
        if not db.pin_conversation(conversation_id, body.pinned, user["id"]):
            raise HTTPException(status_code=404, detail="conversation not found")
        out["pinned"] = body.pinned
    if body.title is not None:
        title = " ".join(body.title.split())[:100]
        if not title or not db.rename_conversation(conversation_id, title, user["id"]):
            raise HTTPException(status_code=404 if title else 422, detail="conversation not found" if title else "empty title")
        out["title"] = title
    return out


@app.get("/api/conversations/search")
def search_conversations(q: str, user: dict = Depends(current_user)):
    q = " ".join(q.split())[:100]
    return initalize_db().search_conversations(user["id"], q) if len(q) >= 2 else []


@app.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, user: dict = Depends(current_user)):
    if not initalize_db().delete_conversation(conversation_id, user["id"]):
        raise HTTPException(status_code=404, detail="conversation not found")
    return {"deleted": conversation_id}


class TruncateIn(BaseModel):
    from_user_turn: int


@app.post("/api/conversations/{conversation_id}/truncate")
def truncate_conversation(conversation_id: str, body: TruncateIn, user: dict = Depends(current_user)):
    """Regenerate and edit-and-resend: drop his Nth message and all after it; the page then sends again."""
    deleted = initalize_db().truncate_conversation(conversation_id, user["id"], body.from_user_turn)
    if deleted is None:
        raise HTTPException(status_code=404, detail="no such message")
    return {"deleted": deleted}


class SpeakIn(BaseModel):
    text: str


@app.post("/api/speak")
async def speak(body: SpeakIn, user: dict = Depends(current_user)):
    """Read aloud: a reply in his current voice, as one WAV (sentence-sized TTS pieces joined)."""
    import io, wave
    import mind
    text = " ".join(body.text.split())[:4000]
    if not text:
        raise HTTPException(status_code=422, detail="nothing to say")
    async with httpx.AsyncClient() as http:
        parts = await synthesize_ahead(http, text, mind.voice_style(user["id"]))
    if not parts:
        raise HTTPException(status_code=503, detail="the voice server isn't answering")
    out, rate = io.BytesIO(), None
    with wave.open(out, "wb") as w:
        for part in parts:
            with wave.open(io.BytesIO(part)) as r:
                if rate is None:
                    rate = r.getframerate()
                    w.setnchannels(r.getnchannels()); w.setsampwidth(r.getsampwidth()); w.setframerate(rate)
                w.writeframes(r.readframes(r.getnframes()))
    return Response(out.getvalue(), media_type="audio/wav")


class AlarmIn(BaseModel):
    time: str = Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")  # "HH:MM" in the alarm's timezone
    days: list[int] = Field(default_factory=list)            # Mon=0..Sun=6; empty = rings once
    timezone: str
    brief: str = Field(default="", max_length=500)           # what the morning briefing should cover
    enabled: bool = True

    @field_validator("days")
    @classmethod
    def _days(cls, v: list[int]) -> list[int]:
        if any(d not in range(7) for d in v):
            raise ValueError("days must be 0 (Mon) to 6 (Sun)")
        return sorted(set(v))

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("unknown IANA timezone")
        return v

    @field_validator("brief")
    @classmethod
    def _brief(cls, v: str) -> str:
        return " ".join(v.split())


class AlarmPatch(BaseModel):
    enabled: bool


# His Apple Health data (health.py): the Health Auto Export app on his iPhone POSTs here over the tailnet, with a
# device token from Settings → Devices.


@app.post("/api/health/ingest")
async def health_ingest(request: Request, user: dict = Depends(owner_only)):
    try:
        body = await request.body()
    except ClientDisconnect:  # the phone gave up mid-upload (a huge first sync): nothing to store, no traceback
        logging.getLogger("thursday.voice.health").warning(
            "health upload dropped by the phone mid-transfer: too big? Turn on batching / hourly grouping in the app")
        return Response(status_code=400)
    if len(body) > 50_000_000:
        raise HTTPException(status_code=413, detail="send less at once (50 MB max)")
    try:
        rows = health.parse_payload(json.loads(body))
    except (ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(status_code=400, detail=f"not a Health Auto Export / THURSDAY payload: {type(exc).__name__}")
    new = await asyncio.to_thread(health.store, rows)
    # What arrived, by metric and date range (never values), so a sync that adds nothing explains itself.
    from collections import Counter
    kinds = ", ".join(f"{m} {n}" for m, n in Counter(r[0] for r in rows).most_common(8))
    span = f"{min(r[1] for r in rows)[:16]} -> {max(r[1] for r in rows)[:16]} UTC" if rows else "no dates"
    logging.getLogger("thursday.voice.health").info("health: %d samples received, %d new (%s; %s; payload keys %s)",
                                                    len(rows), new, kinds or "none recognized", span,
                                                    sorted((json.loads(body).get("data") or {}).keys()))
    if not new:  # nothing stored: say what the app sent (metric names and reading counts, never values)
        sent = (json.loads(body).get("data") or {}).get("metrics") or []
        logging.getLogger("thursday.voice.health").info("health: the app sent %d metric(s): %s", len(sent),
            ", ".join(f"{m.get('name')} ({len(m.get('data') or [])})" for m in sent[:40]) or "none")
    return {"received": len(rows), "new": new}


@app.get("/api/health/data")
def health_data(user: dict = Depends(owner_only)):
    return health.summary()


@app.get("/api/health/daily")
def health_daily(days: int = 30, user: dict = Depends(owner_only)):
    rows = health.daily(max(1, min(days, 365)))
    # Weigh-ins he typed or said (food.py) join the Watch's, in pounds, on the Body tab's weight tile and chart.
    by_day = {r["date"]: r for r in rows}
    for day, lb in food.weigh_ins(max(1, min(days, 365))):
        if day in by_day:
            by_day[day]["weight"] = round(lb, 1)
    return rows


@app.get("/api/health/readiness")
def health_readiness(user: dict = Depends(owner_only)):
    return health.readiness() or {}


@app.delete("/api/health/data")
def health_delete(user: dict = Depends(owner_only)):
    return {"deleted": health.delete_all()}


@app.get("/api/latency")
def latency(hours: float = 24, user: dict = Depends(admin_only)):
    """Each voice turn's time to first audio (and its parts), for the health page's chart."""
    import voice_ws
    keys = ("speech_end_to_playback_ms", "stt_ms", "llm_ttft_ms", "tts_first_ms")
    return [{"at": r["at"], "role": r.get("role", ""), **{k: r[k] for k in keys if k in r}}
            for r in voice_ws.turn_history(min(max(hours, 1), 24 * 14)) if "speech_end_to_playback_ms" in r]


@app.get("/api/health")
def health_page(user: dict = Depends(admin_only)):
    """The health page: each service's light and detail, current problems, the last warnings, reply speed."""
    return diagnostics.snapshot()


class ContactIn(BaseModel):
    name: str
    number: str


class EmailContactIn(BaseModel):
    name: str = Field(max_length=40)
    email: str = Field(max_length=254)


# The call allowlist (brain/contacts.txt): only he edits it, here or by hand. No tool can, so nothing said to
# THURSDAY (on a call, in a web page) can add a number.
@app.get("/api/contacts")
def list_contacts(user: dict = Depends(admin_only)):
    return telephony.contact_list()


@app.post("/api/contacts", status_code=201)
def save_contact(body: ContactIn, user: dict = Depends(admin_only)):
    saved = telephony.add_contact(body.name, body.number)
    if "error" in saved:
        raise HTTPException(status_code=400, detail=saved["error"])
    return saved


@app.delete("/api/contacts/{name}", status_code=204)
def delete_contact(name: str, user: dict = Depends(admin_only)):
    if not telephony.remove_contact(name):
        raise HTTPException(status_code=404)


# Who THURSDAY may email (brain/email_contacts.txt): the same rule, only he edits it.
@app.get("/api/email-contacts")
def list_email_contacts(user: dict = Depends(admin_only)):
    return gmail_tool.email_contact_list()


@app.post("/api/email-contacts", status_code=201)
def save_email_contact(body: EmailContactIn, user: dict = Depends(admin_only)):
    saved = gmail_tool.add_email_contact(body.name, body.email)
    if "error" in saved:
        raise HTTPException(status_code=400, detail=saved["error"])
    return saved


@app.delete("/api/email-contacts/{name}", status_code=204)
def delete_email_contact(name: str, user: dict = Depends(admin_only)):
    if not gmail_tool.remove_email_contact(name):
        raise HTTPException(status_code=404)


# Alarms ring on the satellite, which is the admin's: they're the admin's too.
@app.get("/api/alarms")
def list_alarms(user: dict = Depends(admin_only)):
    return initalize_db().list_alarms(user["id"])


@app.post("/api/alarms", status_code=201)
def create_alarm(body: AlarmIn, user: dict = Depends(admin_only)):
    return initalize_db().create_alarm(body.time, body.days, body.timezone, body.brief, body.enabled, user_id=user["id"])


@app.put("/api/alarms/{alarm_id}")
def replace_alarm(alarm_id: str, body: AlarmIn, user: dict = Depends(admin_only)):
    alarm = initalize_db().update_alarm(alarm_id, user_id=user["id"], **body.model_dump())
    if not alarm:
        raise HTTPException(status_code=404, detail="alarm not found")
    return alarm


@app.patch("/api/alarms/{alarm_id}")
def toggle_alarm(alarm_id: str, body: AlarmPatch, user: dict = Depends(admin_only)):
    alarm = initalize_db().update_alarm(alarm_id, user_id=user["id"], enabled=body.enabled)
    if not alarm:
        raise HTTPException(status_code=404, detail="alarm not found")
    return alarm


@app.delete("/api/alarms/{alarm_id}")
def delete_alarm(alarm_id: str, user: dict = Depends(admin_only)):
    if not initalize_db().delete_alarm(alarm_id, user["id"]):
        raise HTTPException(status_code=404, detail="alarm not found")
    return {"deleted": alarm_id}


class MissionIn(BaseModel):
    goal: str = Field(min_length=8, max_length=1000)
    timezone: str | None = None


@app.get("/api/missions")
def list_missions(user: dict = Depends(owner_only)):
    # Watch checks that found nothing new stay off the page; their watch shows what they found.
    return [m for m in initalize_db().list_missions(user["id"], limit=60) if m["announced_at"] != "quiet"][:30]


# Questions THURSDAY asked him first (asks.py), and his email conversations (email_threads.py): the Email page.
class AskAnswerIn(BaseModel):
    choice: str = Field(max_length=20)


class SteerIn(BaseModel):
    guidance: str = Field(min_length=1, max_length=400)


@app.get("/api/asks")
def list_asks(user: dict = Depends(owner_only)):
    return {"pending": asks.pending(), "recent": asks.recent()}


@app.post("/api/asks/{ask_id}")
async def answer_ask(ask_id: str, body: AskAnswerIn, user: dict = Depends(owner_only)):
    # His tap on the page is the answer (owner session, same-origin checked in current_user), like approvals.
    out = await asyncio.to_thread(asks.answer, ask_id, body.choice)
    if "error" in out:
        raise HTTPException(status_code=409 if out["error"] in ("already_answered", "expired") else 404,
                            detail=out["error"])
    return out


@app.get("/api/email/threads")
def list_email_threads(user: dict = Depends(owner_only)):
    return email_threads.listing(days=14)


@app.post("/api/email/threads/{thread_id}/stop")
def stop_email_thread(thread_id: str, user: dict = Depends(owner_only)):
    if not email_threads.stop(thread_id):
        raise HTTPException(status_code=404, detail="no live conversation with that id")
    return {"status": "stopped"}


@app.post("/api/email/threads/{thread_id}/steer")
def steer_email_thread(thread_id: str, body: SteerIn, user: dict = Depends(owner_only)):
    out = email_threads.steer(thread_id, body.guidance)
    if "error" in out:
        raise HTTPException(status_code=404, detail=out["error"])
    return out


@app.get("/api/email/sent")
def list_sent_email(user: dict = Depends(owner_only)):
    try:
        with open(gmail_tool.SENT_LOG) as f:
            rows = [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        rows = []
    return {"sent": rows[-15:][::-1], "today": gmail_tool._sent_recently(time.time()), "cap": gmail_tool.DAILY_CAP}


# Night mode (night.py). GET for every page (its night look); POST is his: the web toggle, or his iPhone's Sleep
# Focus through a Shortcuts automation with his device token ("night" when it turns on, "day" when it turns off).
class NightIn(BaseModel):
    mode: str = Field(pattern="^(night|day|auto)$")
    by: str = Field(default="web", max_length=40)


# His lifting journal (lifts.py), on the Health page: today's plan with the trainer's weights, the last weeks,
# and adding, confirming or removing sets.
class LiftIn(BaseModel):
    exercise: str = Field(min_length=1, max_length=60)
    sets: int = Field(default=1, ge=1, le=20)
    reps: int = Field(ge=1, le=100)
    weight_lb: float = Field(default=0, ge=0, le=1500)
    day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


class WorkoutSetIn(BaseModel):
    reps: int = Field(ge=1, le=100)
    weight_lb: float = Field(default=0, ge=0, le=1500)


class WorkoutExerciseIn(BaseModel):
    exercise: str = Field(min_length=1, max_length=60)
    sets: list[WorkoutSetIn] = Field(min_length=1, max_length=20)
    custom: bool = False
    category: str = Field(default="", max_length=30)


class WorkoutIn(BaseModel):
    day: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    exercises: list[WorkoutExerciseIn] = Field(min_length=1, max_length=30)


@app.get("/api/lifts")
def get_lifts(days: int = 30, user: dict = Depends(owner_only)):
    return {"plan": lifts.plan(), "journal": lifts.journal(max(1, min(days, 365))),
            "exercises": lifts.known_exercises(), "library": lifts.library()}


@app.get("/api/lifts/last")
def last_lift(exercise: str, user: dict = Depends(owner_only)):
    return lifts.last_sets(exercise[:60])


@app.post("/api/lifts/workout", status_code=201)
def save_workout(body: WorkoutIn, user: dict = Depends(owner_only)):
    saved = lifts.save_workout(body.day, [e.model_dump() for e in body.exercises])
    if not saved:
        raise HTTPException(status_code=400, detail="nothing to save")
    return {"saved": saved}


@app.post("/api/lifts", status_code=201)
def add_lift(body: LiftIn, user: dict = Depends(owner_only)):
    out = lifts.add(body.exercise, [{"reps": body.reps, "weight_lb": body.weight_lb}] * body.sets, body.day, "web")
    if "error" in out:
        raise HTTPException(status_code=400, detail=out["error"])
    return out


@app.post("/api/lifts/log-plan")
def log_lift_plan(user: dict = Depends(owner_only)):
    return {"saved": lifts.log_plan()}


@app.delete("/api/lifts/{set_id}", status_code=204)
def delete_lift(set_id: str, user: dict = Depends(owner_only)):
    if not lifts.remove(set_id):
        raise HTTPException(status_code=404)


# His food journal (food.py), the Health page's Food tab.
class FoodTextIn(BaseModel):
    text: str = Field(min_length=1, max_length=400)
    meal: Literal["breakfast", "lunch", "dinner", "snack"] | None = None


class FoodManualIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    kcal: float = Field(ge=0, le=5000)
    protein: float = Field(default=0, ge=0, le=500)
    carbs: float = Field(default=0, ge=0, le=1000)
    fat: float = Field(default=0, ge=0, le=500)
    meal: Literal["breakfast", "lunch", "dinner", "snack"] | None = None


class FoodTargetIn(BaseModel):
    kcal: int | None = Field(default=None, ge=1000, le=8000)  # None: back to the trainer's number


@app.get("/api/food")
def get_food(day: str | None = None, user: dict = Depends(owner_only)):
    if day and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise HTTPException(status_code=400, detail="day is YYYY-MM-DD")
    return {**food.day(day), "recent": food.recent(), "history": food.history()}


@app.post("/api/food/log", status_code=201)
async def log_food(body: FoodTextIn, user: dict = Depends(owner_only)):
    try:
        items = await asyncio.to_thread(food.estimate, body.text)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Couldn't estimate it ({type(exc).__name__})")
    if not items:
        raise HTTPException(status_code=400, detail="Couldn't tell what food that was")
    return {"saved": food.add(items, body.meal, source="web"), **food.day()}


@app.post("/api/food", status_code=201)
def add_food(body: FoodManualIn, user: dict = Depends(owner_only)):
    return {"saved": food.add([{**body.model_dump(), "qty": ""}], body.meal, source="manual"), **food.day()}


@app.post("/api/food/{entry_id}/again", status_code=201)
def readd_food(entry_id: str, user: dict = Depends(owner_only)):
    if not (saved := food.readd(entry_id)):
        raise HTTPException(status_code=404)
    return {"saved": saved, **food.day()}


@app.delete("/api/food/{entry_id}", status_code=204)
def delete_food(entry_id: str, user: dict = Depends(owner_only)):
    if not food.remove(entry_id):
        raise HTTPException(status_code=404)


class WeightIn(BaseModel):
    lb: float = Field(ge=80, le=700)


@app.post("/api/food/weight", status_code=201)
def log_weight(body: WeightIn, user: dict = Depends(owner_only)):
    food.log_weight(body.lb)
    return food.day()


class FoodPrefsIn(BaseModel):
    notes: str | None = Field(default=None, max_length=600)
    waterson: dict[str, bool] | None = None


@app.get("/api/food/prefs")
def get_food_prefs(user: dict = Depends(owner_only)):
    return {**food.prefs(), "fuel": food.fuel(), "theme": food.protein_theme()}


@app.put("/api/food/prefs")
def set_food_prefs(body: FoodPrefsIn, user: dict = Depends(owner_only)):
    changes = {k: v for k, v in (("notes", body.notes), ("waterson", body.waterson)) if v is not None}
    return food.save_prefs(**changes)


# The weekly meal plan (mealplan.py): made in the background; "Ate it" logs a meal with its exact numbers.
class MealPlanIn(BaseModel):
    week: Literal["this", "next"] = "this"


class MealEatIn(BaseModel):
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    index: int = Field(ge=0, le=10)


@app.get("/api/mealplan")
def get_mealplan(week: Literal["this", "next"] = "this", user: dict = Depends(owner_only)):
    k = mealplan.key(mealplan.week_start(week))
    running = (th := mealplan._running.get(k)) is not None and th.is_alive()
    return {"week": k, "plan": mealplan.get(week), "planning": running}


@app.post("/api/mealplan", status_code=202)
def make_mealplan(body: MealPlanIn, user: dict = Depends(owner_only)):
    return {"status": mealplan.start(body.week)}


@app.post("/api/mealplan/eat", status_code=201)
def eat_planned(body: MealEatIn, user: dict = Depends(owner_only)):
    if not (saved := mealplan.eat(body.date, body.index)):
        raise HTTPException(status_code=404)
    return {"saved": saved, **food.day()}


@app.put("/api/food/target")
def set_food_target(body: FoodTargetIn, user: dict = Depends(owner_only)):
    return food.set_target(body.kcal)


@app.get("/api/night")
def get_night(user: dict = Depends(current_user)):
    return night.state()


@app.post("/api/night")
async def set_night(body: NightIn, user: dict = Depends(owner_only)):
    out = await asyncio.to_thread(night.set_mode, body.mode, body.by)
    await night.broadcast()
    return out


@app.get("/api/approvals")
def list_approvals(user: dict = Depends(owner_only)):
    return approvals.pending(user["id"])


@app.post("/api/approvals/{approval_id}/{answer}")
async def decide_approval(approval_id: str, answer: str, user: dict = Depends(owner_only)):
    # His click on the Agentic page is the OK (owner session, same-origin checked in current_user).
    if answer not in ("approve", "decline"):
        raise HTTPException(status_code=404, detail="unknown answer")
    done = await asyncio.to_thread(approvals.decide, approval_id, user["id"], answer == "approve")
    if not done:
        raise HTTPException(status_code=404, detail="nothing waiting with that id")
    return done


@app.get("/api/watches")
def list_watches(user: dict = Depends(owner_only)):
    return initalize_db().list_watches(user["id"], limit=20)


@app.post("/api/watches/{watch_id}/stop")
def stop_watch(watch_id: str, user: dict = Depends(owner_only)):
    db = initalize_db()
    if not db.get_watch(watch_id, user["id"]):
        raise HTTPException(status_code=404, detail="watch not found")
    db.update_watch(watch_id, status="stopped")
    return db.get_watch(watch_id, user["id"])


@app.get("/api/improvements")
def list_improvements(user: dict = Depends(owner_only)):
    return improvements.jobs()


@app.get("/api/improvements/{job}")
def review_improvement(job: str, user: dict = Depends(owner_only)):
    try:
        return improvements.review(job)
    except improvements.GateError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@app.get("/api/deploy")
def get_deploy(user: dict = Depends(owner_only)):
    return improvements.deploy_status()


@app.post("/api/improvements/{job}/deploy")
def deploy_improvement(job: str, user: dict = Depends(owner_only)):
    try:
        return improvements.deploy_request(job)
    except improvements.GateError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.post("/api/improvements/{job}/{answer}")
async def decide_improvement(job: str, answer: str, user: dict = Depends(owner_only)):
    """His Approve merges the job's branch into his checkout (improvements.py says when it won't)."""
    if answer not in ("approve", "decline"):
        raise HTTPException(status_code=404, detail="approve or decline")
    try:
        return await asyncio.to_thread(improvements.approve if answer == "approve" else improvements.decline, job)
    except improvements.GateError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.get("/api/routines")
def list_routines(user: dict = Depends(owner_only)):
    return [{**r, "when": missions._when(r["time"], r["days"])} for r in initalize_db().list_routines(user["id"], limit=20)]


@app.post("/api/routines/{routine_id}/stop")
def stop_routine(routine_id: str, user: dict = Depends(owner_only)):
    db = initalize_db()
    if not db.get_routine(routine_id, user["id"]):
        raise HTTPException(status_code=404, detail="routine not found")
    db.update_routine(routine_id, status="stopped")
    return db.get_routine(routine_id, user["id"])


@app.post("/api/missions", status_code=201)
def start_mission(body: MissionIn, user: dict = Depends(owner_only)):
    db = initalize_db()
    if len(db.list_missions(user["id"], "queued")) >= missions.MAX_QUEUED:
        raise HTTPException(status_code=429, detail="too many missions queued")
    return db.create_mission(user["id"], body.goal.strip(), body.timezone)


@app.post("/api/missions/{mission_id}/abort")
def abort_mission(mission_id: str, user: dict = Depends(owner_only)):
    db = initalize_db()
    mission = db.get_mission(mission_id, user["id"])
    if not mission:
        raise HTTPException(status_code=404, detail="mission not found")
    if mission["status"] in ("queued", "running"):
        db.update_mission(mission_id, status="aborted", finished_at=memory_now())
    return db.get_mission(mission_id, user["id"])


@app.post("/api/chat")
async def api_chat(body: StreamChatIn, user: dict = Depends(current_user)):
    # Server-sent events: one `data: {...}` line per stream_prompt event.
    # If the client disconnects (stop button), the generator is closed and Ollama stops.
    import attachments
    rows = [r for i in body.attachments[:attachments.MAX_PER_MESSAGE] if (r := attachments.get(user["id"], i))]
    text = body.text.strip() or ("" if not rows else "What do you make of this?" if any(r["kind"] == "image" for r in rows)
                                 else "Have a look at this.")

    async def events():
        started = time.monotonic()
        try:
            async for ev in stream_prompt(text, mode="chat", conversation_id=body.conversation_id,
                                          context=body.context, user=user, attachments=rows or None):
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as exc:
            logger.exception("api_chat failed: stage=LLM chars=%d elapsed_ms=%d",
                             len(body.text), round((time.monotonic() - started) * 1000))
            yield f"data: {json.dumps({'type': 'error', 'message': f'{type(exc).__name__}: {exc}'})}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
