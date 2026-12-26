"""YouTube Music: THURSDAY plays, pauses, skips, finds and suggests music, through YTMDesktop on the Mac.

YTMDesktop (/Applications, v2.0.12, re-signed ad hoc) is YouTube Music's own web player with Daniel's
Premium account; its Companion Server (:9863, /api/v1) takes commands from a paired app. Pairing is
once, by hand: `docker exec -it thursday-core python music.py pair`, then he confirms the code in
the app; the token goes to the vault (never .env, never logged). The server listens on 0.0.0.0, so
"companion authorization" stays off in the app after pairing: nobody else can pair.

Finding things is ytmusicapi (pinned), signed out: a search gives the video or playlist id, and
"changeVideo" plays it. A song plays with its radio queued behind it ("RDAMVM" + id), so it keeps
going with music like it. /state allows one read per 5 s, so the last state is cached.

Where it plays (music_output): on the satellite by default. THURSDAY Music Tap (mac/music_tap, a
launchd agent) taps the app's sound with the Mac muted and streams 24 kHz mono to /ws/music-tap;
serve_tap relays it to every satellite ("MUS0" + PCM frames), which mixes it under his voice, ducks
it locally while anyone talks, and cancels it from the mic, so the wake word works over music. On
the Mac, the tap stops muting and ducking is the app's volume: DUCK_VOLUME while anyone talks, the
old level after the reply (voice_ws.Session.set_state).
"""
from __future__ import annotations

import asyncio
import contextvars
import hmac
import json
import logging
import os
import re
import sys
import threading
import time
from typing import Any, Dict

import httpx
import numpy as np

from accounts import OWNER
from tools import ToolResult

YTMD = os.getenv("YTMD_URL", "http://host.docker.internal:9863/api/v1").rstrip("/")
APP = {"appId": "thursday", "appName": "THURSDAY", "appVersion": "1.0.0"}
CREDENTIAL = "ytmd"
DUCK_VOLUME = int(os.getenv("MUSIC_DUCK_VOLUME", "20"))
STATE_EVERY_S = 5.2  # the app's limit: one /state per 5 s
PLAYING = 1          # player.trackState: -1 unknown, 0 paused, 1 playing, 2 buffering

TAP_TOKEN = os.getenv("MUSIC_TAP_TOKEN", "")
TAP_SILENCE_S = 1.5  # this long under SILENT_RMS and the satellite stops getting frames (its buffer drains)
SILENT_RMS = 30.0
OUTPUT = {"where": os.getenv("MUSIC_OUTPUT", "satellite")}  # "satellite", "mac" or "phone" (phone_stream)

logger = logging.getLogger("thursday.voice")
_taps: set = set()  # connected music taps (normally one)
# DJ mode (dj_mix, Daniel only) playing its own mix: the tap is ignored meanwhile. "duck" is set while she talks on an
# output that can't duck itself; "stop" ends the set (from a tool's thread: music_control pause).
DJ: dict = {"on": False, "duck": False, "stop": False, "skip": False, "requests": [], "steer": []}
# Is music playing, as far as our own commands know: no network, so a request can ask it on the spot
# (agent_stream: a plain "volume to 50%" is music only while music plays). The cached state agrees when fresh.
_playing = {"on": False}


def playing_hint() -> bool:
    st = _state["value"]
    if st is not None and time.monotonic() - _state["at"] < 20:
        return ((st.get("player") or {}).get("trackState")) == PLAYING
    return _playing["on"]
_loop: asyncio.AbstractEventLoop | None = None
_state: dict = {"at": 0.0, "value": None}
_duck: dict = {"restore": None}  # the volume to put back after a turn, if we lowered it
_lock = threading.Lock()
_yt = None


def _token() -> str | None:
    import vault  # on first use
    creds = vault.shared().get(OWNER, CREDENTIAL) if vault.shared().available else None
    return (creds or {}).get("token")


TIMED_COMMANDS = ("next", "previous", "seekTo")


def _cmd(command: str, data: Any = None) -> None:
    token = _token()
    if not token:
        raise RuntimeError("not_paired: run `python music.py pair` in thursday-core")
    body = {"command": command, **({"data": data} if data is not None else {})}
    t0 = time.monotonic()
    httpx.post(f"{YTMD}/command", json=body, headers={"Authorization": token}, timeout=3).raise_for_status()
    if command in TIMED_COMMANDS:  # a skip or seek felt slow on the phone: YTMDesktop's part, measured
        logger.info("music: YTMDesktop answered %s in %d ms", command, (time.monotonic() - t0) * 1000)


def state(fresh: bool = False) -> dict | None:
    """The player's state, at most STATE_EVERY_S old (or as fresh as the limit allows)."""
    with _lock:
        age = time.monotonic() - _state["at"]
        if _state["value"] is not None and (age < STATE_EVERY_S or not fresh) and age < 60:
            return _state["value"]
        if age < STATE_EVERY_S:
            time.sleep(STATE_EVERY_S - age)
        token = _token()
        if not token:
            return None
        res = httpx.get(f"{YTMD}/state", headers={"Authorization": token}, timeout=3)
        _state["at"] = time.monotonic()
        if res.status_code == 429:
            return _state["value"]
        res.raise_for_status()
        _state["value"] = res.json()
        _log_play(_state["value"])
        return _state["value"]


def _now(st: dict | None) -> dict:
    video, player = (st or {}).get("video") or {}, (st or {}).get("player") or {}
    return {"playing": player.get("trackState") == PLAYING, "title": video.get("title"), "artist": video.get("author"),
            "album": video.get("album"), "volume": player.get("volume"), "ad": player.get("adPlaying")}


# The web player wants fresh state, but the app allows one /state per STATE_EVERY_S. A refresher thread keeps the
# cache that fresh while someone is looking (a page polled in the last WATCH_S); commands patch the cache at once
# (patch), so a button never snaps back to stale state. Reading the cache with state() alone gave states up to
# 60 s old: the lag and the volume that "didn't match" (2026-11-08).
WATCH_S = 60
_watch = {"last": 0.0, "thread": None}


def _refresher() -> None:
    # It sleeps until the next read the app allows. It used to call state(fresh=True) back to back, trusting it to
    # wait; but state() hands back the cache while it's under STATE_EVERY_S old, so this spun flat out about 5 s of
    # every 5.2 and held the GIL: the whole server crawled (the Health page took 20 s to load, 2026-11-08).
    while time.monotonic() - _watch["last"] < WATCH_S:
        wait = STATE_EVERY_S - (time.monotonic() - _state["at"])
        if wait > 0:
            time.sleep(wait)
            continue
        try:
            if state(fresh=True) is None:  # not paired: nothing to read, so don't ask again right away
                time.sleep(STATE_EVERY_S)
        except Exception:
            time.sleep(STATE_EVERY_S)
    _watch["thread"] = None


def patch(**changes) -> None:
    """Apply a command's effect to the cached state now (the next real read confirms it)."""
    with _lock:
        st = _state["value"]
        if not st:
            return
        player = st.setdefault("player", {})
        if "playing" in changes:
            player["trackState"] = PLAYING if changes["playing"] else 0
        if "volume" in changes:
            player["volume"] = changes["volume"]
        if "progress" in changes:
            player["videoProgress"] = changes["progress"]
        if "repeat" in changes:
            player.setdefault("queue", {})["repeatMode"] = changes["repeat"]
        if "liked" in changes:
            st.setdefault("video", {})["likeStatus"] = 2 if changes["liked"] else 1


def _seconds(text: Any) -> int | None:
    """The queue's "4:12" (or a number) as seconds."""
    if isinstance(text, (int, float)):
        return int(text)
    try:
        parts = [int(p) for p in str(text).split(":")]
    except ValueError:
        return None
    total = 0
    for p in parts:
        total = total * 60 + p
    return total


def patch_skip(index: int | None = None) -> None:
    """Next (or a song picked from Up next): the cache shows that song at once, from the queue, instead of the old one
    for up to STATE_EVERY_S until the next real read (2026-12-24)."""
    with _lock:
        st = _state["value"]
        if not st:
            return
        player = st.setdefault("player", {})
        queue = player.get("queue") or {}
        items = queue.get("items") or []
        at = (queue.get("selectedItemIndex") or 0) + 1 if index is None else index
        if not 0 <= at < len(items):
            return
        item = items[at]
        st["video"] = {"id": item.get("videoId"), "title": item.get("title"), "author": item.get("author"),
                       "thumbnails": item.get("thumbnails") or [], "durationSeconds": _seconds(item.get("duration")),
                       "likeStatus": 1}
        queue["selectedItemIndex"] = at
        player.update(videoProgress=0, trackState=PLAYING)


def now_playing() -> dict:
    """For the web player: track, artwork, position, volume (his level, not the ducked one while THURSDAY talks),
    repeat, like, where it plays, and what's up next."""
    _watch["last"] = time.monotonic()
    if _watch["thread"] is None:
        _watch["thread"] = threading.Thread(target=_refresher, daemon=True, name="ytmd-refresh")
        _watch["thread"].start()
    st = state() or {}
    video, player = st.get("video") or {}, st.get("player") or {}
    thumbs = sorted(video.get("thumbnails") or [], key=lambda t: t.get("width") or 0)
    queue = player.get("queue") or {}
    at = queue.get("selectedItemIndex") or 0
    def art(item, size=120):
        ts = sorted(item.get("thumbnails") or [], key=lambda t: t.get("width") or 0)
        return next((t["url"] for t in ts if (t.get("width") or 0) >= size), ts[-1]["url"] if ts else None)
    up_next = [{"index": i, "title": it.get("title"), "artist": it.get("author"), "duration": it.get("duration"),
                "art": art(it)} for i, it in enumerate(queue.get("items") or []) if i > at][:25]
    now = _now(st)
    return {**now, "volume": _duck["restore"] if _duck["restore"] is not None else now["volume"],
            "ducked": _duck["restore"] is not None, "art": thumbs[-1]["url"] if thumbs else None,
            "progress": player.get("videoProgress"), "duration": video.get("durationSeconds"),
            "liked": video.get("likeStatus") == 2, "muted": player.get("muted"), "repeat": queue.get("repeatMode") or 0,
            "up_next": up_next, "output": OUTPUT["where"], "connected": bool(st), "fresh_s": round(time.monotonic() - _state["at"], 1)}


def _ytmusic():
    global _yt
    if _yt is None:
        from ytmusicapi import YTMusic  # signed out: search and radio only
        _yt = YTMusic(location="US", language="en")  # moods were Bollywood-first without a location
    return _yt


def _find(query: str, kind: str) -> tuple[dict, str] | None:
    """(changeVideo data, what it is in words) for the best match of kind."""
    yt = _ytmusic()
    if kind == "album":
        hit = next(iter(yt.search(query, filter="albums", limit=3)), None)
        if hit and (pid := yt.get_album(hit["browseId"]).get("audioPlaylistId")):
            return {"playlistId": pid}, f"album {hit['title']} by {', '.join(a['name'] for a in hit.get('artists') or [])}"
        return None
    if kind == "playlist":  # a vibe or mood ("lofi beats for focus") is a playlist too
        hit = next(iter(yt.search(query, filter="playlists", limit=3)), None)
        return ({"playlistId": hit["browseId"].removeprefix("VL")}, f"playlist {hit['title']}") if hit else None
    if kind == "artist":
        hit = next(iter(yt.search(query, filter="artists", limit=3)), None)
        if hit:
            songs = (yt.get_artist(hit["browseId"]).get("songs") or {})
            if pid := (songs.get("browseId") or "").removeprefix("VL"):
                return {"playlistId": pid}, f"songs by {hit['artist']}"
        kind = "song"  # no artist page: their top song, and its radio
    hit = next(iter(yt.search(query, filter="songs", limit=3)), None)
    if not hit:
        return None
    by = ", ".join(a["name"] for a in hit.get("artists") or [])
    return {"videoId": hit["videoId"], "playlistId": f"RDAMVM{hit['videoId']}"}, f"{hit['title']} by {by}"


# --- "This iPhone": the Mac's music as an MP3 stream (2026-12-23) ---------------------------------------------
# Played through voice mode's Web Audio, music on the phone died whenever iOS held that audio (the home-screen app:
# ctx suspended, mic ended). A plain <audio> stream doesn't need the mic or voice mode, keeps playing with the screen
# locked and gets the lock-screen controls. The tap's 24 kHz mono PCM goes to each listener's buffer; a clock writes
# it to ffmpeg in real time, silence when there is none (paused, between songs), so iOS never sees the stream stall.
# Ducking comes from duck(): the app's own volume goes down while THURSDAY talks, a few seconds late on the phone.
TAP_RATE = 24000  # the satellites' player rate: what they (and a phone on the stand) get
# What the tap sends, from its first message: 48 kHz stereo since 2026-12-23 (the phone got 24 kHz mono, dull above
# 12 kHz). A tap that says nothing is the old one, 24 kHz mono.
TAP_FORMAT = {"rate": TAP_RATE, "channels": 1}
PHONE_TICK_S = 0.02
# Its bitrate (2026-12-26): 256 kbps was 115 MB an hour on cellular, for songs YouTube serves at ~130 kbps (more bits
# than the source has add nothing). 160 sounds the same; the app asks for 96 on cellular ("data saver", ~43 MB/h).
PHONE_KBPS = 160
PHONE_KBPS_ALLOWED = (64, 96, 128, 160, 192)
_phone_listeners: list[bytearray] = []  # one buffer per phone (bytearrays aren't hashable: a list)
_mac_listeners: list[bytearray] = []    # DJ mode on the Mac Studio's speakers (mac/dj_player, /api/dj/mac-feed)


def _phone_buffer_bytes() -> int:
    """2 s of the tap's audio: a phone that falls behind skips ahead, never drifts minutes late."""
    return TAP_FORMAT["rate"] * TAP_FORMAT["channels"] * 2 * 2


# Late audio used to stay late (2026-12-25): when the tap's frames were late the clock wrote silence, and the late
# frames then queued behind it, so every hiccup added delay that never drained (up to the 2 s cap). A listener
# holding more than PHONE_LAG_MAX_S drops its oldest audio down to PHONE_LAG_KEEP_S: a tiny skip, back to live.
PHONE_LAG_MAX_S = 0.25
PHONE_LAG_KEEP_S = 0.08
PHONE_LAG_LOG_S = 60.0


class _Pacer:
    """What a phone listener's clock writes each tick: his music first, silence for the rest, never far behind."""

    def __init__(self, who: str, rate: int, channels: int):
        self.who, self.rate, self.step = who, rate, 2 * channels
        self.logged, self.peak = time.monotonic(), 0.0

    def take(self, buf: bytearray, due: int) -> bytes:
        """`due` sample frames for ffmpeg, from `buf` (consumed)."""
        per_s = self.rate * self.step
        behind = len(buf) / per_s
        self.peak = max(self.peak, behind)
        if behind > PHONE_LAG_MAX_S:
            drop = (len(buf) - int(PHONE_LAG_KEEP_S * self.rate) * self.step) // self.step * self.step
            del buf[:drop]
            logger.info("music: %s was %.2f s behind, skipped %.2f s to catch up", self.who, behind, drop / per_s)
        now = time.monotonic()
        if now - self.logged >= PHONE_LAG_LOG_S:
            logger.info("music: %s at most %.2f s behind in the last minute", self.who, self.peak)
            self.logged, self.peak = now, 0.0
        take = min(len(buf) // self.step, due)
        chunk = bytes(buf[:take * self.step]) + bytes((due - take) * self.step)
        del buf[:take * self.step]
        return chunk


def phone_kbps(asked: int | None) -> int:
    """The bitrate a phone asked for, to the nearest allowed (PHONE_KBPS when it didn't ask)."""
    if not asked:
        return PHONE_KBPS
    return min(PHONE_KBPS_ALLOWED, key=lambda k: abs(k - asked))


async def phone_stream(app: bool = False, kbps: int | None = None):
    """MP3 bytes for GET /api/music/stream, live, for as long as the phone listens."""
    buf = bytearray()
    _phone_listeners.append(buf)
    rate, channels = TAP_FORMAT["rate"], TAP_FORMAT["channels"]
    proc = await asyncio.create_subprocess_exec(
        # No probing: the format is given, and ffmpeg's default look at the input held the first bytes back 4.3 s.
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-probesize", "32", "-analyzeduration", "0", "-fflags", "nobuffer",
        "-f", "s16le", "-ar", str(rate), "-ac", str(channels), "-i", "pipe:0",
        "-codec:a", "libmp3lame", "-b:a", f"{phone_kbps(kbps)}k", "-ar", "48000", "-ac", "2", "-f", "mp3", "-flush_packets", "1", "pipe:1",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
    pacer = _Pacer("the MP3 stream", rate, channels)

    async def feed() -> None:
        start, written = time.monotonic(), 0
        while True:
            due = int((time.monotonic() - start) * rate) - written  # sample frames the clock says are due
            if due > 0:
                proc.stdin.write(pacer.take(buf, due))
                await proc.stdin.drain()
                written += due
            await asyncio.sleep(PHONE_TICK_S)

    feeder = asyncio.create_task(feed())
    logger.info("music: a phone is listening (%d, %d kbps)", len(_phone_listeners), phone_kbps(kbps))
    try:
        while True:
            data = await proc.stdout.read(4096)
            if not data:
                break
            heard_by(app=app)
            yield data
    finally:
        _phone_listeners[:] = [b for b in _phone_listeners if b is not buf]
        feeder.cancel()
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        logger.info("music: a phone stopped listening (%d left)", len(_phone_listeners))


# --- "This iPhone" as HLS (2026-12-24) ----------------------------------------------------------------------------
# Safari on his iPhone never kept the endless MP3 above: it opened the stream, dropped it within seconds and retried,
# over and over (8 tries in a minute). HLS is how iOS plays live audio: short AAC segments and a playlist the phone
# re-reads, played natively (background, lock screen). One ffmpeg makes the segments while anyone fetches them, fed
# like phone_stream (the tap's audio, silence between songs) and stopped HLS_IDLE_S after the last fetch.
# About HLS_SEGMENT_S x 3 behind the Mac: fine for music, a little late for ducking.
HLS_DIR = os.path.join(os.getenv("TMPDIR", "/tmp"), "thursday-hls")
HLS_SEGMENT_S = 1
HLS_IDLE_S = 20.0
_hls: dict[str, Any] = {"proc": None, "tasks": [], "buf": None, "last": 0.0, "lock": None, "kbps": 0}


async def hls_touch(kbps: int | None = None) -> bool:
    """Make sure the segmenter runs (a fetch keeps it alive) at the bitrate asked for (phone_kbps); True once its
    playlist exists. One segmenter for every listener: a new bitrate restarts it (a second's gap)."""
    _hls["last"] = time.monotonic()
    want = phone_kbps(kbps)
    if _hls["lock"] is None:
        _hls["lock"] = asyncio.Lock()
    async with _hls["lock"]:
        proc = _hls["proc"]
        if proc is not None and proc.returncode is None and _hls["kbps"] != want:
            _hls_stop()
            proc = None
        if proc is None or proc.returncode is not None:
            await _hls_start(want)
    playlist = os.path.join(HLS_DIR, "index.m3u8")
    for _ in range(80):  # the first segment takes HLS_SEGMENT_S plus ffmpeg's start
        if os.path.exists(playlist):
            return True
        await asyncio.sleep(0.1)
    return False


async def _hls_start(kbps: int = PHONE_KBPS) -> None:
    import shutil
    shutil.rmtree(HLS_DIR, ignore_errors=True)
    os.makedirs(HLS_DIR, exist_ok=True)
    rate, channels = TAP_FORMAT["rate"], TAP_FORMAT["channels"]
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-probesize", "32", "-analyzeduration", "0", "-fflags", "nobuffer",
        "-f", "s16le", "-ar", str(rate), "-ac", str(channels), "-i", "pipe:0",
        "-c:a", "aac", "-b:a", f"{kbps}k", "-ar", "48000", "-ac", "2",
        "-f", "hls", "-hls_time", str(HLS_SEGMENT_S), "-hls_list_size", "6",
        "-hls_flags", "delete_segments+independent_segments+omit_endlist",
        "-hls_segment_filename", os.path.join(HLS_DIR, "s%06d.ts"), os.path.join(HLS_DIR, "index.m3u8"),
        stdin=asyncio.subprocess.PIPE)
    buf = bytearray()
    _phone_listeners.append(buf)
    pacer = _Pacer("HLS", rate, channels)

    async def feed() -> None:
        start, written = time.monotonic(), 0
        while proc.returncode is None:
            due = int((time.monotonic() - start) * rate) - written
            if due > 0:
                proc.stdin.write(pacer.take(buf, due))
                await proc.stdin.drain()
                written += due
            await asyncio.sleep(PHONE_TICK_S)

    async def idle() -> None:
        while time.monotonic() - _hls["last"] < HLS_IDLE_S:
            await asyncio.sleep(2)
        _hls_stop()

    _hls.update(proc=proc, buf=buf, kbps=kbps, tasks=[asyncio.create_task(feed()), asyncio.create_task(idle())])
    logger.info("music: HLS for the phone started (%d kbps)", kbps)


def _hls_stop() -> None:
    for t in _hls["tasks"]:
        t.cancel()
    _phone_listeners[:] = [b for b in _phone_listeners if b is not _hls["buf"]]
    if _hls["proc"] is not None:
        try:
            _hls["proc"].kill()
        except ProcessLookupError:
            pass
    _hls.update(proc=None, buf=None, tasks=[])
    logger.info("music: HLS for the phone stopped (nobody listening)")


def hls_file(name: str) -> str | None:
    """A segment's path, if it's one of ours and still there."""
    if not re.fullmatch(r"s\d{6}\.ts", name):
        return None
    path = os.path.join(HLS_DIR, name)
    return path if os.path.exists(path) else None


# --- picking music yourself: the music sheet (2026-12-23) ------------------------------------------------------
# He shouldn't have to ask every time. The sheet searches YouTube Music (songs, artists, albums, playlists: one call),
# plays YouTube Music's mood playlists, his likes (the signed-in app's "LM" playlist), what he's played lately and
# most, and what he pinned; and THURSDAY's three picks for right now (time of day, his go-tos, his likes). Every play
# is one changeVideo, like music_play. History is logged here as the app's state is read (ads skipped).
BRAIN = os.getenv("THURSDAY_BRAIN_DIR", "./brain")
HISTORY_PATH = os.path.join(BRAIN, "music_history.jsonl")
PINS_PATH = os.path.join(BRAIN, "music_pins.json")
MOODS = ["Chill", "Focus", "Workout", "Energize", "Feel good", "Commute", "Party", "Romance", "Sad", "Sleep"]
_last_logged = {"id": None}
_mood_cache: dict[str, tuple[float, list]] = {}


def _thumb(item: dict, size: int = 120) -> str:
    """The smallest thumbnail at least `size` wide (the list's last is the largest)."""
    th = item.get("thumbnails") or []
    fit = [t for t in th if (t.get("width") or 0) >= size]
    return (fit[0] if fit else th[-1])["url"] if th else ""


def _log_play(st: dict | None) -> None:
    video, player = (st or {}).get("video") or {}, (st or {}).get("player") or {}
    vid = video.get("id")
    if not vid or vid == _last_logged["id"] or player.get("adPlaying") or player.get("trackState") != PLAYING:
        return
    _last_logged["id"] = vid
    row = {"at": time.time(), "id": vid, "title": video.get("title"), "artist": video.get("author"),
           "art": (video.get("thumbnails") or [{}])[-1].get("url", "")}
    try:
        with open(HISTORY_PATH, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except OSError:
        logger.warning("music history not saved", exc_info=True)


def history(days: float = 30) -> list[dict]:
    try:
        with open(HISTORY_PATH, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
    except (OSError, ValueError):
        return []
    since = time.time() - days * 86400
    return [r for r in rows if r.get("at", 0) >= since]


def _item(kind: str, id_: str, title: str, subtitle: str = "", art: str = "") -> dict:
    return {"kind": kind, "id": id_, "title": title or "", "subtitle": subtitle or "", "art": art or ""}


def recent(limit: int = 20) -> list[dict]:
    seen, out = set(), []
    for r in reversed(history(30)):
        if r["id"] not in seen:
            seen.add(r["id"])
            out.append(_item("song", r["id"], r["title"], r.get("artist") or "", r.get("art") or ""))
        if len(out) >= limit:
            break
    return out


def go_tos(limit: int = 20) -> list[dict]:
    """His most played songs of the last 30 days (twice or more)."""
    rows, counts = history(30), {}
    for r in rows:
        counts[r["id"]] = counts.get(r["id"], 0) + 1
    last = {r["id"]: r for r in rows}
    top = sorted((i for i, n in counts.items() if n >= 2), key=lambda i: -counts[i])[:limit]
    return [_item("song", i, last[i]["title"], f"{last[i].get('artist') or ''} · played {counts[i]}×".strip(" ·"),
                  last[i].get("art") or "") for i in top]


def pins() -> list[dict]:
    try:
        with open(PINS_PATH, encoding="utf-8") as f:
            got = json.load(f)
        return got if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def pin(item: dict, on: bool) -> list[dict]:
    keep = [p for p in pins() if not (p["kind"] == item["kind"] and p["id"] == item["id"])]
    if on:
        keep.insert(0, _item(item["kind"], item["id"], item.get("title", ""), item.get("subtitle", ""), item.get("art", "")))
    tmp = PINS_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(keep[:60], f, ensure_ascii=False, indent=1)
    os.replace(tmp, PINS_PATH)
    return keep


def search(query: str) -> dict:
    """Songs, artists, albums and playlists for the sheet's search box: one YouTube Music call (~2 s)."""
    out = {"songs": [], "artists": [], "albums": [], "playlists": []}
    for r in _ytmusic().search(query, limit=20):
        t = r.get("resultType")
        by = ", ".join(a["name"] for a in r.get("artists") or [] if a.get("name"))
        if t in ("song", "video") and r.get("videoId"):
            out["songs"].append(_item("song", r["videoId"], r.get("title"), " · ".join(x for x in (by, r.get("duration")) if x),
                                      _thumb(r)))
        elif t == "artist" and r.get("browseId"):
            out["artists"].append(_item("artist", r["browseId"], r.get("artist") or r.get("title"), "Artist", _thumb(r)))
        elif t == "album" and (r.get("playlistId") or r.get("browseId")):
            out["albums"].append(_item("album", r.get("playlistId") or r["browseId"], r.get("title"),
                                       " · ".join(x for x in (by, str(r.get("year") or "")) if x), _thumb(r)))
        elif t == "playlist" and r.get("browseId"):
            out["playlists"].append(_item("playlist", r["browseId"].removeprefix("VL"), r.get("title"),
                                          r.get("author") or "Playlist", _thumb(r)))
    return out


def mood_playlists(mood: str, limit: int = 12) -> list[dict]:
    """YouTube Music's playlists for a mood (Chill, Focus, Workout...), cached for 6 h."""
    hit = _mood_cache.get(mood)
    if hit and time.monotonic() - hit[0] < 6 * 3600:
        return hit[1][:limit]
    cats = _ytmusic().get_mood_categories()
    cat = next((c for c in cats.get("Moods & moments", []) + cats.get("Genres", []) if c["title"].lower() == mood.lower()), None)
    if not cat:
        return []
    got = [_item("playlist", p["playlistId"], p["title"], (p.get("description") or "")[:80], _thumb(p))
           for p in _ytmusic().get_mood_playlists(cat["params"])[:24] if p.get("playlistId")]
    _mood_cache[mood] = (time.monotonic(), got)  # the whole list: picks asks for 1, the sheet for 12
    return got[:limit]


def _target(kind: str, id_: str) -> dict:
    """What changeVideo plays for an item of the sheet."""
    if kind == "song":
        return {"videoId": id_, "playlistId": f"RDAMVM{id_}"}  # the song, then its radio
    if kind == "likes":
        return {"playlistId": "LM"}  # his liked songs, in the app he's signed in to
    if kind == "artist":
        songs = (_ytmusic().get_artist(id_).get("songs") or {})
        if pid := (songs.get("browseId") or "").removeprefix("VL"):
            return {"playlistId": pid}
        raise RuntimeError("no songs for this artist")
    if kind == "album" and id_.startswith("MPREb"):  # an album's page, not its playlist
        if pid := _ytmusic().get_album(id_).get("audioPlaylistId"):
            return {"playlistId": pid}
        raise RuntimeError("no playlist for this album")
    return {"playlistId": id_}  # album playlist or playlist


def play_item(kind: str, id_: str, title: str = "") -> dict:
    _cmd("changeVideo", _target(kind, id_))
    _cmd("play")
    _playing["on"] = True
    _duck["restore"] = None
    logger.info("music: playing %s %s from the sheet", kind, title or id_)
    return {"playing": title or kind}


def picks(now: float | None = None) -> list[dict]:
    """THURSDAY's three for right now: the hour's mood, his go-to artist this week, his likes. Each with why."""
    from datetime import datetime
    from mind import VOICE_TZ
    hour = datetime.fromtimestamp(now or time.time(), VOICE_TZ).hour
    mood, why = (("Energize", "Morning: something to get going") if 5 <= hour < 10 else
                 ("Focus", "Middle of the day: something to work to") if 10 <= hour < 17 else
                 ("Chill", "Evening: something easy") if 17 <= hour < 22 else
                 ("Sleep", "Late: something quiet"))
    out = []
    if mp := mood_playlists(mood, 1):
        out.append({**mp[0], "why": why})
    week, artists = history(7), {}
    for r in week:
        if r.get("artist"):
            artists[r["artist"]] = artists.get(r["artist"], 0) + 1
    if artists and (top := max(artists, key=artists.get)) and artists[top] >= 3:
        hit = next(iter(_ytmusic().search(top, filter="artists", limit=1)), None)
        if hit and hit.get("browseId"):
            out.append({**_item("artist", hit["browseId"], top, "Artist", _thumb(hit)),
                        "why": f"You've played {top} {artists[top]} times this week"})
    out.append({**_item("likes", "LM", "Your likes", "Songs you've liked"), "why": "The ones you already love"})
    return out[:3]


# --- the voice model's tools ------------------------------------------------------------------

# Where he asked from (voice_ws sets these per turn): music plays there (2026-12-24: asked on his phone, it went to
# the speaker in the other room). "satellite", "phone" or "desktop"; HERE tells his phone's page to start listening.
ORIGIN: contextvars.ContextVar[str] = contextvars.ContextVar("music_origin", default="")
HERE: contextvars.ContextVar[Any] = contextvars.ContextVar("music_here", default=None)
_FOLLOW = {"satellite": "satellite", "phone": "phone", "desktop": "mac"}


def _follow_origin() -> str:
    """Point the output at the device he asked from; on his phone, tell it to start playing. Returns where it plays."""
    where = _FOLLOW.get(ORIGIN.get(), "")
    if not where:
        return OUTPUT["where"]
    if where != OUTPUT["where"]:
        OUTPUT["where"] = where
        _tell_taps()
        logger.info("music: playing where he asked from (%s)", where)
    if where == "phone" and (here := HERE.get()):
        here()
    return where


def music_play(args: Dict[str, Any]) -> ToolResult:
    """Plays what he asked for, on the device he asked from."""
    if DJ["on"] and str(args.get("kind") or "song") == "song" and str(args.get("query") or "").strip():
        DJ["requests"].append(" ".join(str(args["query"]).split()))  # during a DJ set: his request, mixed in next
        return ToolResult(ok=True, tool_name="music_play", data={"dj_request": args["query"], "comes": "next, mixed in"})
    result = _music_play(args)
    if result.ok:
        result.data["plays_on"] = {"satellite": "the speaker", "phone": "his iPhone", "mac": "the Mac"}[_follow_origin()]
    return result


def _music_play(args: Dict[str, Any]) -> ToolResult:
    query, kind = " ".join(str(args.get("query") or "").split()), str(args.get("kind") or "song")
    try:
        if kind == "likes" or query.lower() in ("my likes", "my liked songs", "liked songs", "my favorites"):
            play_item("likes", "LM", "your liked songs")
            return ToolResult(ok=True, tool_name="music_play", data={"playing": "your liked songs"})
        if kind == "usual" or query.lower() in ("the usual", "my usual", "my go-tos"):
            top = (go_tos(1) or recent(1))
            if not top:
                return ToolResult(ok=False, tool_name="music_play", error="no_history_yet: ask what he wants to hear")
            play_item("song", top[0]["id"], top[0]["title"])
            return ToolResult(ok=True, tool_name="music_play", data={"playing": f"{top[0]['title']}, one of your go-tos"})
        if not query or query.lower() in ("more like this", "similar", "something like this"):
            now = (state() or {}).get("video") or {}
            if not now.get("id"):
                return ToolResult(ok=False, tool_name="music_play", error="nothing_playing: ask what he wants to hear")
            target, what = {"videoId": now["id"], "playlistId": f"RDAMVM{now['id']}"}, f"more like {now.get('title')}"
        else:
            found = _find(query, kind if kind in ("song", "artist", "album", "playlist") else "song")
            if not found:
                return ToolResult(ok=False, tool_name="music_play", error="not_found: say you couldn't find it")
            target, what = found
        _cmd("changeVideo", target)
        _cmd("play")  # changeVideo keeps a paused player paused (it played ~1 s and stopped)
        _playing["on"] = True
        _duck["restore"] = None
        logger.info("music: playing %s", what)
        return ToolResult(ok=True, tool_name="music_play", data={"playing": what})
    except (httpx.HTTPError, RuntimeError) as exc:
        return ToolResult(ok=False, tool_name="music_play", error=_why(exc))


def music_control(args: Dict[str, Any]) -> ToolResult:
    action = str(args.get("action") or "")
    commands = {"pause": "pause", "resume": "play", "next": "next", "previous": "previous", "volume_up": "volumeUp",
                "volume_down": "volumeDown", "like": "toggleLike", "mute": "mute", "unmute": "unmute"}
    if DJ["on"] and action in ("pause", "mute"):  # DJ mode's set (dj_mix) is the music now: it ends
        DJ["stop"] = True
        return ToolResult(ok=True, tool_name="music_control", data={"done": action, "dj_set": "ended"})
    if DJ["on"] and action == "next":
        DJ["skip"] = True
        return ToolResult(ok=True, tool_name="music_control", data={"done": "next", "dj_set": "mixing into the next song"})
    try:
        restore = _duck["restore"]
        if action in ("set_volume", "volume_up", "volume_down") and restore is not None:
            # Mid-turn the music is down for her: his new level is the one it comes back to (2026-12-24: "turn it
            # up" while she talked went from 20 to 30, quieter than before, and stayed there).
            step = {"volume_up": 10, "volume_down": -10}.get(action, 0)
            level = int(args.get("level") or 50) if action == "set_volume" else restore + step
            _duck["restore"] = max(0, min(100, level))
            return ToolResult(ok=True, tool_name="music_control", data={"done": action, "after_she_talks": _duck["restore"]})
        if action == "set_volume":
            level = max(0, min(100, int(args.get("level") or 50)))
            _cmd("setVolume", level)
        elif action in commands:
            _cmd(commands[action])
            if action in ("pause", "resume"):
                _playing["on"] = action == "resume"
        else:
            return ToolResult(ok=False, tool_name="music_control", error=f"unknown action {action}")
        if action.startswith("volume") or action == "set_volume":
            _duck["restore"] = None  # he set it himself: don't put the old level back after this turn
        # A pause or mute keeps the level to come back to: "pause the music" mid-turn left it at DUCK_VOLUME for good.
        return ToolResult(ok=True, tool_name="music_control", data={"done": action})
    except (httpx.HTTPError, RuntimeError, ValueError) as exc:
        return ToolResult(ok=False, tool_name="music_control", error=_why(exc))


def music_now(args: Dict[str, Any]) -> ToolResult:
    try:
        st = state(fresh=True)
    except httpx.HTTPError as exc:
        return ToolResult(ok=False, tool_name="music_now", error=_why(exc))
    if st is None:
        return ToolResult(ok=False, tool_name="music_now", error=_why(RuntimeError("not_paired")))
    return ToolResult(ok=True, tool_name="music_now", data=_now(st))


def music_output(args: Dict[str, Any]) -> ToolResult:
    """Where music plays: the satellite (the Mac muted), his iPhone (an MP3 stream, the Mac muted) or the Mac."""
    where = str(args.get("where") or "")
    if where not in ("satellite", "mac", "phone"):
        return ToolResult(ok=False, tool_name="music_output", error="where must be satellite, phone or mac")
    if OUTPUT["where"] != where:
        logger.info("music: output %s -> %s", OUTPUT["where"], where)
    OUTPUT["where"] = where
    _tell_taps()
    if where in ("satellite", "phone") and not _taps:
        return ToolResult(ok=True, tool_name="music_output", data={
            "where": where, "warning": f"the Mac's music tap isn't connected, so the {where} hears nothing yet"})
    if where == "phone" and not _phone_listeners:
        return ToolResult(ok=True, tool_name="music_output", data={
            "where": where, "warning": "his phone isn't listening yet: he taps This iPhone in the music player once"})
    return ToolResult(ok=True, tool_name="music_output", data={"where": where})


def _tell_taps() -> None:
    """Mute the app on the Mac while the satellite plays it; let the Mac play it otherwise."""
    if _loop is None:
        return
    for ws in list(_taps):
        asyncio.run_coroutine_threadsafe(ws.send_json({"mute": OUTPUT["where"] != "mac"}), _loop)


class _ToSatellite:
    """The tap's stream as the satellites play it: 24 kHz mono int16. Mixed to mono, low-passed under 12 kHz (a short
    windowed sinc, carried across frames) and resampled; a 24 kHz mono tap passes straight through."""

    def __init__(self, rate: int, channels: int):
        self.rate, self.channels, self.step = rate, channels, rate / TAP_RATE
        taps = 31
        t = np.arange(taps) - (taps - 1) / 2
        h = np.sinc(2 * (10500 / rate) * t) * np.hamming(taps)
        self.h = (h / h.sum()).astype(np.float32)
        self.hist = np.zeros(taps - 1, np.float32)
        self.pos = 0.0

    def __call__(self, frame: bytes) -> bytes:
        if self.rate == TAP_RATE and self.channels == 1:
            return frame
        whole = len(frame) // (2 * self.channels) * 2 * self.channels
        x = np.frombuffer(frame[:whole], dtype="<i2").astype(np.float32).reshape(-1, self.channels).mean(axis=1)
        if not len(x):
            return b""
        joined = np.concatenate([self.hist, x])
        y = np.convolve(joined, self.h, mode="valid")  # one output per new input sample
        self.hist = joined[-(len(self.h) - 1):]
        idx = np.arange(self.pos, len(y), self.step)
        self.pos = (idx[-1] + self.step - len(y)) if len(idx) else self.pos - len(y)
        out = np.interp(idx, np.arange(len(y)), y)
        return np.clip(np.round(out), -32768, 32767).astype("<i2").tobytes()


# The app in voice mode gets the music on its socket (voice_ws.Session.send_music): raw 24 kHz mono PCM, 48 KB/s,
# 173 MB an hour (2026-12-26). An app that asks for it ({"type": "phone_music", "on": true, "codec": "aac",
# "kbps": 48}) gets AAC-LC in ADTS frames instead, "MUA0" + bytes in any chunking (ADTS frames find themselves):
# 64 kbps is ~29 MB an hour, 48 is ~22. ffmpeg's AAC adds ~0.1 s, fine for music she ducks.
AAC_KBPS = 64
AAC_KBPS_ALLOWED = (32, 48, 64, 96, 128)


class AacStream:
    """24 kHz mono s16le in, AAC (ADTS) out to `out`, through one ffmpeg for one phone."""

    def __init__(self, kbps: int | None, out):
        self.kbps = min(AAC_KBPS_ALLOWED, key=lambda k: abs(k - (kbps or AAC_KBPS)))
        self.out, self.proc, self.task, self.starting = out, None, None, None

    async def _start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-probesize", "32", "-analyzeduration", "0",
            "-fflags", "nobuffer", "-f", "s16le", "-ar", str(TAP_RATE), "-ac", "1", "-i", "pipe:0",
            "-c:a", "aac", "-b:a", f"{self.kbps}k", "-f", "adts", "-flush_packets", "1", "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        self.task = asyncio.create_task(self._read())

    async def _read(self) -> None:
        while self.proc and (data := await self.proc.stdout.read(4096)):
            self.out(data)

    def feed(self, pcm: bytes) -> None:
        """A frame of the satellites' format; dropped while ffmpeg starts or falls behind (~4 s queued)."""
        if self.proc is None:
            if self.starting is None:
                self.starting = asyncio.create_task(self._start())
            return
        if self.proc.returncode is None and self.proc.stdin.transport.get_write_buffer_size() < TAP_RATE * 2 * 4:
            self.proc.stdin.write(pcm)

    def close(self) -> None:
        for t in (self.task, self.starting):
            if t and not t.done():
                t.cancel()
        if self.proc and self.proc.returncode is None:
            try:
                self.proc.kill()
            except ProcessLookupError:
                pass
        self.proc = None


def relay(frame: bytes, to_satellite: "_ToSatellite", heard: dict) -> None:
    """Music (s16le in TAP_FORMAT: the tap's, or DJ mode's mix) to where it plays: the phone, or the satellites
    while it isn't silent. `heard["loud_at"]` is when it last wasn't."""
    from voice_ws import SATELLITES, SESSIONS  # on first use: voice_ws imports this module
    if OUTPUT["where"] == "mac":
        if DJ["on"]:  # the app plays the Mac's own music; DJ mode's mix goes to the Mac's player
            for q in list(_mac_listeners):
                q.extend(frame)
                del q[:max(0, len(q) - _phone_buffer_bytes())]
        return
    if OUTPUT["where"] == "phone":
        for q in list(_phone_listeners):
            q.extend(frame)  # phone_stream paces it and fills silence between songs itself
            del q[:max(0, len(q) - _phone_buffer_bytes())]
        if apps := [s for s in SESSIONS if s.phone_music]:  # the app in voice mode: live, with her voice
            if small := to_satellite(frame):
                for s in apps:
                    s.send_music(small)
        return
    frame = to_satellite(frame)
    if not frame:
        return
    x = np.frombuffer(frame[: len(frame) // 2 * 2], dtype="<i2").astype(np.float32)
    if len(x) and float(np.sqrt(np.mean(x * x))) > SILENT_RMS:
        heard["loud_at"] = time.monotonic()
    if time.monotonic() - heard["loud_at"] > TAP_SILENCE_S:
        return  # paused or between songs: send nothing, the satellite's music fades out
    for sat in list(SATELLITES) + [s for s in SESSIONS if s._stand and s not in SATELLITES]:
        sat.send_music(frame)  # a phone in stand mode plays it too, ducked under her voice


async def serve_tap(ws) -> None:
    """/ws/music-tap: the Mac's tap streams the app's sound; satellites get it while it isn't silent."""
    global _loop
    if not TAP_TOKEN or not hmac.compare_digest(ws.headers.get("x-music-tap-token", ""), TAP_TOKEN):
        await ws.close(code=4401)
        return
    await ws.accept()
    _loop = asyncio.get_running_loop()
    _taps.add(ws)
    logger.info("music tap connected")
    await ws.send_json({"mute": OUTPUT["where"] != "mac"})
    heard = {"loud_at": 0.0}
    TAP_FORMAT.update(rate=TAP_RATE, channels=1)  # until it says otherwise: the old tap
    to_satellite = _ToSatellite(TAP_RATE, 1)
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("text"):  # its format, first thing
                try:
                    fmt = json.loads(msg["text"])
                    rate, channels = int(fmt.get("rate", TAP_RATE)), int(fmt.get("channels", 1))
                    if fmt.get("format", "s16le") == "s16le" and 8000 <= rate <= 96000 and channels in (1, 2):
                        TAP_FORMAT.update(rate=rate, channels=channels)
                        to_satellite = _ToSatellite(rate, channels)
                        logger.info("music tap sends %d Hz x%d", rate, channels)
                except (ValueError, TypeError, AttributeError):
                    logger.warning("music tap: unreadable format message")
                continue
            frame = msg.get("bytes")
            if frame and not DJ["on"]:  # DJ mode sends its own mix (dj_mix)
                relay(frame, to_satellite, heard)
    finally:
        _taps.discard(ws)
        logger.info("music tap disconnected")


def music_recommend(args: Dict[str, Any]) -> ToolResult:
    """Songs like the one playing (or like a song he names), from YouTube Music's own radio."""
    try:
        seed = " ".join(str(args.get("like") or "").split())
        if seed:
            hit = next(iter(_ytmusic().search(seed, filter="songs", limit=1)), None)
            vid = hit and hit["videoId"]
        else:
            vid = ((state() or {}).get("video") or {}).get("id")
        if not vid:
            return ToolResult(ok=False, tool_name="music_recommend", error="no_seed: ask what he likes")
        tracks = _ytmusic().get_watch_playlist(videoId=vid, limit=12).get("tracks") or []
        picks = [{"title": t.get("title"), "artist": ", ".join(a["name"] for a in t.get("artists") or [])} for t in tracks[1:9]]
        return ToolResult(ok=True, tool_name="music_recommend", data={"like_it": picks})
    except (httpx.HTTPError, RuntimeError, KeyError) as exc:
        return ToolResult(ok=False, tool_name="music_recommend", error=_why(exc))


def _why(exc: Exception) -> str:
    if isinstance(exc, httpx.ConnectError):
        return "music_app_off: YouTube Music Desktop isn't running on the Mac"
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (401, 403):
        return "not_paired: the music app needs pairing again"
    if isinstance(exc, RuntimeError):  # ours, already worded for him ("not_paired: ...")
        return str(exc)[:200]
    return f"{type(exc).__name__}: {exc}"[:200]


# --- ducking (voice_ws) ---------------------------------------------------------------------

# Music stays down while ANY voice session is mid-turn (2026-12-24). Each session used to duck and unduck on its own:
# one ending put the music back up while another still talked, and a false start that ended before its duck() had read
# the player left the music down until the next turn. Sessions report in (talking), and settle() applies the result
# under one lock, so a duck and an unduck never cross.
_talking: set = set()
_duck_lock = threading.Lock()
# Who listens to "This iPhone": the app ducks its own copy at once (voice mode plays it with her voice), Safari can't
# (an <audio>'s volume is fixed on iOS) and needs the app's volume lowered, a few seconds late.
_listeners = {"app": 0.0, "web": 0.0}
LISTENER_S = 15.0  # a playlist fetch (each second or so while playing) or an MP3 stream within this long


def heard_by(app: bool) -> None:
    _listeners["app" if app else "web"] = time.monotonic()


def talking(who: object, on: bool) -> bool:
    """A voice session is mid-turn (on) or idle (voice_ws, on the event loop). True when the music should change:
    then run settle() off the loop."""
    was = bool(_talking)
    (_talking.add if on else _talking.discard)(who)
    return bool(_talking) != was


def settle() -> None:
    """Down while anyone talks to him, his level back once nobody does (a thread: it's HTTP)."""
    with _duck_lock:
        if _talking and _duck["restore"] is None:
            duck()
        elif not _talking and _duck["restore"] is not None:
            unduck()


def duck() -> None:
    """Someone started talking to him: music down to DUCK_VOLUME, if it's playing louder. On the
    satellite the satellite ducks it itself, at once; so does the app for "This iPhone"."""
    if OUTPUT["where"] == "satellite":
        return
    if OUTPUT["where"] == "phone" and time.monotonic() - _listeners["web"] > LISTENER_S:
        return  # only the app listens (or nobody): lowering the Mac's volume would only reach it seconds late
    if DJ["on"]:
        DJ["duck"] = True  # the mix ducks itself (the app's volume isn't in it)
        return
    try:
        now = _now(state())
        if now["playing"] and (now["volume"] or 0) > DUCK_VOLUME and _duck["restore"] is None:
            _cmd("setVolume", DUCK_VOLUME)
            _duck["restore"] = now["volume"]
    except Exception:  # music is a nicety: never let it break a turn
        pass


def unduck() -> None:
    """The turn is over: the volume he had, unless he changed it meanwhile."""
    DJ["duck"] = False
    level, _duck["restore"] = _duck["restore"], None
    if level is not None:
        try:
            _cmd("setVolume", level)
        except Exception:
            pass


TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "music_play",
        "description": "Play music on YouTube Music (on his satellite speaker, or the Mac: music_output): a song, an artist, an album, or a playlist for a "
        "mood or activity. A song keeps going with its radio. query 'more like this' plays the current song's radio.",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "What to play, e.g. 'Bohemian Rhapsody', 'Daft Punk', 'lofi beats for focus'"},
            "kind": {"type": "string", "enum": ["song", "artist", "album", "playlist", "likes", "usual"],
                     "description": "playlist for a mood, genre or activity; likes for his liked songs ('play my "
                                    "likes'); usual for his most played ('the usual')"}},
            "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "music_control",
        "description": "Pause, resume, skip, go back, change the volume, or like the current song.",
        "parameters": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["pause", "resume", "next", "previous", "volume_up", "volume_down",
                                                  "set_volume", "mute", "unmute", "like"]},
            "level": {"type": "integer", "description": "0-100, for set_volume"}},
            "required": ["action"]}}},
    {"type": "function", "function": {
        "name": "music_output",
        "description": "Where music plays: 'satellite' (his speaker here, the default), 'phone' (his iPhone, once he's "
        "tapped This iPhone in the music player) or 'mac' (the Mac's own speakers or whatever the Mac outputs to).",
        "parameters": {"type": "object", "properties": {"where": {"type": "string", "enum": ["satellite", "phone", "mac"]}},
                       "required": ["where"]}}},
    {"type": "function", "function": {
        "name": "music_now", "description": "What's playing on YouTube Music right now, and whether it's paused.",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "music_recommend",
        "description": "Songs like the one playing, or like a song he names, from YouTube Music's radio. Suggest two or "
        "three; play one with music_play if he picks it.",
        "parameters": {"type": "object", "properties": {"like": {"type": "string", "description": "A song, if not the current one"}}}}},
]


def pair() -> None:
    """One time, by hand: he turns on companion authorization in the app, runs this, and confirms the code."""
    import vault
    if not vault.shared().available:
        sys.exit("the vault is off (no master key): pairing needs it to store the token")
    code = httpx.post(f"{YTMD}/auth/requestcode", json=APP, timeout=10).json()
    if not str(code.get("code", "")).isdigit():  # {"code": "AUTHORIZATION_DISABLED"} is a refusal, not a pairing code
        sys.exit(f"the app refused: {code}. In YTMDesktop: Settings > Integrations > Companion server: enable it, "
                 "and enable companion authorization")
    print(f"In YouTube Music Desktop, a window asks to allow THURSDAY. Check it shows code {code['code']}, then Allow.")
    res = httpx.post(f"{YTMD}/auth/request", json={"appId": APP["appId"], "code": code["code"]}, timeout=120).json()
    if "token" not in res:
        sys.exit(f"not paired: {res}")
    vault.shared().set(OWNER, CREDENTIAL, {"token": res["token"]})
    print("Paired; the token is in the vault. Now turn companion authorization back OFF in the app.")


if __name__ == "__main__" and sys.argv[1:] == ["pair"]:
    pair()
