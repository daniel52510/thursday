"""DJ mode's decks (slice 1): a song's audio from YouTube, by its YouTube Music id, as PCM to mix.

YTMDesktop plays one song at a time, so a real mix (two songs overlapping, beats matched) needs THURSDAY to hold
the audio herself. yt-dlp finds the song's audio stream (signed out: never his cookies, a login can cost him the
account), it's downloaded compressed into memory (~3 MB, never a file), and ffmpeg decodes it on demand, from
any point. Fetching audio outside YouTube's own players breaks its terms of service: DJ mode is for Daniel
only (OWNER), behind DJ_MODE (off by default), and nothing here is reachable by anyone else.

    docker exec thursday-core python dj.py probe "Blinding Lights"   # times: find, fetch, first audio, decode
"""
from __future__ import annotations

import asyncio
import logging
import os
import sys
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import AsyncIterator

import httpx
import numpy as np

from accounts import OWNER

logger = logging.getLogger("thursday.voice.dj")  # under voice_ws's logger: its handler reaches docker logs

DJ_MODE = os.getenv("DJ_MODE", "0") == "1"
RATE, CHANNELS = 48000, 2   # what the decks give the mixer: float32, interleaved
FRAME_S = 0.1               # PCM comes in blocks this long
MAX_BYTES = 40 * 1024 * 1024  # a song's compressed audio; a 10-minute one at 160 kbps is ~12 MB
KEEP = 4                    # songs held in memory: the two decks, the next one, one back
FETCH_TIMEOUT_S = 30.0
RANGE_BYTES = 10 * 1024 * 1024  # per request: a song is usually one
TRIES = 5  # three in a row were refused once (Mr. Brightside, 2026-12-26)


def allowed(user: dict | None) -> bool:
    """DJ mode is Daniel's alone (it breaks YouTube's terms), and only when it's switched on."""
    return DJ_MODE and bool(user) and user.get("id") == OWNER


@dataclass
class Track:
    video_id: str
    title: str
    artist: str
    duration_s: float
    codec: str
    data: bytes  # the compressed audio as YouTube serves it (opus in webm, usually)
    art: str = ""  # its cover
    year: int | None = None  # its release year, when YouTube says (a described set's era)

    async def pcm(self, start_s: float = 0.0) -> AsyncIterator[np.ndarray]:
        """The song from `start_s` as float32 blocks of FRAME_S, shape (n, CHANNELS). Closing the generator stops ffmpeg."""
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{max(0.0, start_s):.3f}", "-i", "pipe:0",
            "-f", "f32le", "-ac", str(CHANNELS), "-ar", str(RATE), "pipe:1",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)

        async def feed() -> None:
            try:
                proc.stdin.write(self.data)
                await proc.stdin.drain()
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                pass  # ffmpeg stopped first (closed early)
        feeder = asyncio.create_task(feed())
        block = int(RATE * FRAME_S) * CHANNELS * 4
        try:
            while chunk := await proc.stdout.read(block):
                while len(chunk) < block and (more := await proc.stdout.read(block - len(chunk))):
                    chunk += more
                usable = len(chunk) - len(chunk) % (CHANNELS * 4)
                if usable:
                    yield np.frombuffer(chunk[:usable], dtype=np.float32).reshape(-1, CHANNELS)
        finally:
            feeder.cancel()
            if proc.returncode is None:
                proc.kill()
            await proc.wait()

    async def pcm16(self) -> np.ndarray:
        """The whole song as int16, shape (n, CHANNELS): what a deck plays from (~40 MB for 3.5 minutes)."""
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0", "-f", "s16le", "-ac", str(CHANNELS),
            "-ar", str(RATE), "pipe:1", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        out, err = await proc.communicate(self.data)
        if proc.returncode:
            raise RuntimeError(f"{self.video_id}: ffmpeg couldn't decode it ({err.decode(errors='replace')[:120]})")
        return np.frombuffer(out[:len(out) // (2 * CHANNELS) * 2 * CHANNELS], dtype="<i2").reshape(-1, CHANNELS)

    async def decode(self, start_s: float = 0.0) -> np.ndarray:
        """The whole song (from `start_s`) at once: ~0.5 s for 3 minutes."""
        blocks = [b async for b in self.pcm(start_s)]
        return np.concatenate(blocks) if blocks else np.zeros((0, CHANNELS), np.float32)


_held: "OrderedDict[str, Track]" = OrderedDict()
_fetching: dict[str, asyncio.Task] = {}


def _resolve(video_id: str) -> dict:
    """yt-dlp's look at the song (blocking): its best audio-only stream. Signed out, no cookies, ever."""
    import yt_dlp
    opts = {"format": "bestaudio", "quiet": True, "no_warnings": True, "noplaylist": True, "cachedir": False}
    with yt_dlp.YoutubeDL(opts) as y:
        return y.extract_info(f"https://music.youtube.com/watch?v={video_id}", download=False)


async def fetch(video_id: str) -> Track:
    """The song's audio, held in memory (the last KEEP songs). Two asks for one song share one download."""
    if video_id in _held:
        _held.move_to_end(video_id)
        return _held[video_id]
    if video_id not in _fetching:
        _fetching[video_id] = asyncio.create_task(_download(video_id))
    try:
        track = await _fetching[video_id]
    finally:
        _fetching.pop(video_id, None)
    _held[video_id] = track
    while len(_held) > KEEP:
        _held.popitem(last=False)
    return track


async def _download(video_id: str) -> Track:
    """Up to TRIES times: about 1 in 3 of the stream addresses yt-dlp gets signed out (no JS runtime, the "VISIONOS"
    client) answer 403, and a fresh one usually works (2026-12-26)."""
    for attempt in range(1, TRIES + 1):
        try:
            return await _download_once(video_id)
        except httpx.HTTPStatusError as e:
            if e.response.status_code != 403 or attempt == TRIES:
                # Its address names his home IP: logs and errors get the status only.
                raise RuntimeError(f"YouTube refused {video_id} ({e.response.status_code}) {attempt} times") from None
            logger.info("dj: %s refused (403), new address (try %d)", video_id, attempt + 1)
    raise AssertionError("unreachable")


async def _download_once(video_id: str) -> Track:
    started = time.monotonic()
    info = await asyncio.to_thread(_resolve, video_id)
    found = time.monotonic()
    # In ranges, the way YouTube's player asks: one plain GET is held to about playback speed (34 KB/s: 100 s for a song).
    # Never past the end when the size is known: YouTube answers that with 403.
    buf, size = bytearray(), int(info.get("filesize") or 0)
    async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_S, follow_redirects=True) as http:
        while not size or len(buf) < size:
            end = len(buf) + RANGE_BYTES - 1
            want = f"bytes={len(buf)}-{min(end, size - 1) if size else end}"
            r = await http.get(info["url"], headers={**(info.get("http_headers") or {}), "Range": want})
            if r.status_code == 416:
                break  # asked past the end: it was exactly a whole number of ranges
            r.raise_for_status()
            buf += r.content
            if len(buf) > MAX_BYTES:
                raise ValueError(f"{video_id}: over {MAX_BYTES // 2**20} MB, not a song")
            if r.status_code == 200 or (not size and len(r.content) < RANGE_BYTES):
                break  # the whole file (no ranges), or its last part
    artists = info.get("artists") or [info.get("artist") or info.get("uploader") or ""]
    track = Track(video_id, info.get("track") or info.get("title") or video_id, ", ".join(a for a in artists if a),
                  float(info.get("duration") or 0), info.get("acodec") or "", bytes(buf), info.get("thumbnail") or "",
                  _year_of(info))
    logger.info("dj: %s (%s) found in %d ms, fetched %.1f MB in %d ms", video_id, track.title,
                (found - started) * 1000, len(buf) / 2**20, (time.monotonic() - found) * 1000)
    return track


def _year_of(info: dict) -> int | None:
    for v in (info.get("release_year"), (info.get("release_date") or "")[:4]):
        try:
            if 1900 <= int(v) <= 2100:
                return int(v)
        except (TypeError, ValueError):
            pass
    return None


async def _probe(query: str) -> None:
    video_id = query
    if len(query) != 11 or " " in query:
        from ytmusicapi import YTMusic
        video_id = (await asyncio.to_thread(YTMusic().search, query, filter="songs"))[0]["videoId"]
    t = time.monotonic()
    track = await fetch(video_id)
    fetched = time.monotonic() - t
    t = time.monotonic()
    gen = track.pcm(60.0)
    first = await gen.__anext__()
    first_ms = (time.monotonic() - t) * 1000
    await gen.aclose()
    t = time.monotonic()
    audio = await track.decode()
    print(f"{track.artist} - {track.title} [{video_id}], {track.duration_s:.0f} s, {track.codec}, "
          f"{len(track.data) / 2**20:.1f} MB\n  fetch {fetched:.2f} s | first audio from 1:00 in {first_ms:.0f} ms ({len(first)} frames) "
          f"| whole song decoded in {time.monotonic() - t:.2f} s ({len(audio) / RATE:.1f} s, peak {np.abs(audio).max():.2f})")


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "probe":
        asyncio.run(_probe(" ".join(sys.argv[2:])))
    else:
        print(__doc__)


# --- her tool (slice 4): "be my DJ", "play X next", "skip", "more energy" -----------------------------------------
_loop: asyncio.AbstractEventLoop | None = None


def bind(loop: asyncio.AbstractEventLoop) -> None:
    """The server's loop: a set runs there, and her tool (in a thread) starts it there."""
    global _loop
    _loop = loop


TOOL_SCHEMAS = [{"type": "function", "function": {
    "name": "dj",
    "description": "DJ mode: you mix his music like a club DJ, beat-matched, picking each next song yourself. "
                   "start: a set for a vibe ('be my DJ', 'DJ a party', 'DJ something chill'). request: a song he wants "
                   "next during a set. skip: on to the next song now. steer: 'more energy', 'bring it down', "
                   "'surprise me', or a style to lean toward. stop: end the set. status: what's playing and why.",
    "parameters": {"type": "object", "properties": {
        "action": {"type": "string", "enum": ["start", "request", "skip", "steer", "stop", "status"]},
        "vibe": {"type": "string", "description": "start: his whole description in his own words ('70s late night', "
                                                  "'early 2000s rock', 'rainy Sunday jazz', 'my likes'), never "
                                                  "shortened to the nearest preset; 'party' if he named nothing"},
        "song": {"type": "string", "description": "request: the song (and artist)"},
        "say": {"type": "string", "description": "steer: what he said"}},
        "required": ["action"]}}}] if DJ_MODE else []


def dj_tool(args: dict):
    """The dj tool, from her tool's thread: the set itself runs on the server's loop (dj_mix.LIVE)."""
    import dj_mix
    import music
    from reminders import _owner_turn
    from tools import ToolResult
    _, refused = _owner_turn("dj")
    if refused or not DJ_MODE:
        return ToolResult(ok=False, tool_name="dj", error="dj_mode_is_daniels_only")
    action = str(args.get("action") or "status")
    live = dj_mix.LIVE

    def on_loop(coro, wait: float = 60.0):
        if _loop is None:
            raise RuntimeError("the server isn't ready")
        return asyncio.run_coroutine_threadsafe(coro, _loop).result(wait)

    def now() -> dict:
        s = live.state()
        p, n = s["playing"] or {}, s["next"] or {}
        return {"playing": f"{p.get('artist', '')} - {p.get('title', '')}".strip(" -"), "why": s["why"],
                "next": f"{n.get('artist', '')} - {n.get('title', '')}".strip(" -"), "vibe": s["vibe"],
                "plays_on": {"satellite": "the speaker", "phone": "his iPhone", "mac": "the Mac"}[s["output"]]}
    try:
        if action == "start":
            music._follow_origin()  # the device he asked from, like music_play: from his phone away from home, his phone
            vibe = " ".join(str(args.get("vibe") or "party").split())[:120]
            on_loop(live.start(vibe, wait=False), 5.0)  # prepared in the background, after her reply
            return ToolResult(ok=True, tool_name="dj", data={"starting": vibe, "ready_in": "about 15 seconds",
                                                             "plays_on": now()["plays_on"]})
        if not live.on:
            return ToolResult(ok=False, tool_name="dj", error="no_set: no DJ set is playing (start one)")
        if action == "request":
            song = " ".join(str(args.get("song") or "").split())
            if not song:
                return ToolResult(ok=False, tool_name="dj", error="which song?")
            on_loop(live.request(song), 20.0)
            return ToolResult(ok=True, tool_name="dj", data={"requested": song, "comes": "next, mixed in", **now()})
        if action == "skip":
            music.DJ["skip"] = True
            return ToolResult(ok=True, tool_name="dj", data={"skipping": True, "comes_in": "on the next bar"})
        if action == "steer":
            said = " ".join(str(args.get("say") or "").split())
            music.DJ["steer"].append(said)
            return ToolResult(ok=True, tool_name="dj", data={"steering": said, "from": "the next song"})
        if action == "stop":
            music.DJ["stop"] = True
            return ToolResult(ok=True, tool_name="dj", data={"stopped": True})
        return ToolResult(ok=True, tool_name="dj", data=now())
    except (RuntimeError, ValueError, TimeoutError) as exc:
        return ToolResult(ok=False, tool_name="dj", error=str(exc)[:200])
