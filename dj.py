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
TRIES = 3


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
                raise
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
                  float(info.get("duration") or 0), info.get("acodec") or "", bytes(buf))
    logger.info("dj: %s (%s) found in %d ms, fetched %.1f MB in %d ms", video_id, track.title,
                (found - started) * 1000, len(buf) / 2**20, (time.monotonic() - found) * 1000)
    return track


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
