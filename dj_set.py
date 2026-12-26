"""DJ mode's brain (slice 4): which song comes next, and why.

A set has a vibe, and the vibe has an energy arc (a party climbs, dips once, climbs again; chill stays low). Songs
come from YouTube Music's radio of what's playing and of what he plays most (music.history), plus a search for the
vibe. Each candidate is heard first (dj_ears, a few songs ahead, in the background), then scored against the song
playing: a tempo she can beat-match (within dj_mix.MAX_SHIFT, half or double time too), a key next to it on the
Camelot wheel (only when both keys are sure), the energy the arc wants now, and variety (no artist twice in a row of
four). His requests skip the line. Steering moves the arc ("more energy", "bring it down"), asks for a surprise, or
names something to lean toward ("more 90s hip hop"). Her reason for each pick is said in a few words ("Same key, a
touch faster.").
"""
from __future__ import annotations

import asyncio
import random
import re

import httpx
import numpy as np

import dj
import dj_ears

# Energy (0-1) at each song of the set: (song number, energy), held after the last.
VIBES = {
    "party": ([(0, 0.65), (3, 0.8), (7, 0.95), (10, 0.75), (12, 0.95)], "dance party hits"),
    "warm up": ([(0, 0.4), (4, 0.6), (8, 0.75)], "upbeat feel good pop"),
    "chill": ([(0, 0.35), (6, 0.4)], "chill vibes"),
    "focus": ([(0, 0.4), (6, 0.45)], "focus electronic instrumental"),
    "late night": ([(0, 0.55), (4, 0.4), (8, 0.3)], "late night r&b"),
    "my likes": ([(0, 0.55), (5, 0.7), (10, 0.6)], ""),  # his liked songs (likes()), not a search
}
LIKES = "my likes"
LIKES_KEEP_S = 3600
_likes: dict = {"at": 0.0, "tracks": []}
DEFAULT_VIBE = "party"
STEP = 0.15              # how far "more energy" / "bring it down" moves the arc
AHEAD = 6                # candidates heard ahead of time
RECENT_ARTISTS = 4
KEY_SURE = 0.5           # below this, a key isn't trusted (dj_ears' confidence)
_UP = re.compile(r"\b(more\s+energy|up|hype|harder|faster|louder|turn\s+it\s+up|lift|party)\b", re.I)
_DOWN = re.compile(r"\b(down|chill|calm|slow(?:er)?|softer|mellow|relax|easy|wind\s+down)\b", re.I)
SONG_S = (90, 480)       # a song, not a jingle or an hour-long mix
_A_MIX = re.compile(r"\b(mix|megamix|compilation|non[\s-]?stop|hour|playlist|full\s+album)\b", re.I)
_SURPRISE = re.compile(r"\b(surprise|random|anything|wild\s*card|something\s+different)\b", re.I)


def _seconds(t: dict) -> float | None:
    """A search or radio item's length: duration_seconds, or "3:45" in duration / length."""
    if t.get("duration_seconds"):
        return float(t["duration_seconds"])
    text = t.get("duration") or t.get("length") or ""
    if re.fullmatch(r"\d+(:\d{2}){1,2}", text):
        secs = 0
        for part in text.split(":"):
            secs = secs * 60 + int(part)
        return float(secs)
    return None


def is_song(t: dict) -> bool:
    """Not a DJ mix, a compilation or a jingle (2026-12-26: a party search's first hit was a 14-minute mix)."""
    secs = _seconds(t)
    if secs is not None and not SONG_S[0] <= secs <= SONG_S[1]:
        return False
    title = t.get("title") or ""
    if title.count(" / ") >= 2:  # "That's What I Like / Hawaii 5 O / Let's Twist Again": a medley
        return False
    return not (_A_MIX.search(title) and (secs is None or secs > 360))


def likes() -> list[dict]:
    """His liked songs (blocking, ~6 s, kept an hour). Signed out, YouTube Music can't list them, but the signed-in
    app can: it loads his likes ("LM") muted, its queue is read, and it's paused again (DJ mode then plays)."""
    import time
    import music
    if time.time() - _likes["at"] < LIKES_KEEP_S and _likes["tracks"]:
        return _likes["tracks"]

    def cmd(*a) -> None:  # the app answers 429 to commands sent back to back (2026-12-26)
        for attempt in range(4):
            try:
                return music._cmd(*a)
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 429 or attempt == 3:
                    raise
                time.sleep(1.0 + attempt)
    cmd("mute")
    try:
        cmd("changeVideo", {"playlistId": "LM"})
        cmd("play")
        time.sleep(music.STATE_EVERY_S + 0.3)  # the app allows one /state every STATE_EVERY_S
        items = (((music.state(fresh=True) or {}).get("player") or {}).get("queue") or {}).get("items") or []
    finally:
        cmd("pause")
        cmd("unmute")
    tracks = [{"videoId": it["videoId"], "title": it.get("title") or "", "artist": it.get("author") or "",
               "duration": it.get("duration") or ""} for it in items if it.get("videoId")]
    if tracks:
        _likes.update(at=time.time(), tracks=tracks)
    return tracks


def vibe_of(text: str) -> str:
    t = " ".join((text or "").lower().split())
    if re.search(r"\b(my\s+)?(likes|liked\s+songs|favou?rites)\b", t):
        return LIKES
    return next((v for v in VIBES if v in t), t[:60] or DEFAULT_VIBE)


def energy(p: dict) -> float:
    """0-1 from the tempo (as danced: 80-140) and how loud it's mastered (-14 to -5 dB median)."""
    bpm = float(p.get("bpm") or 110)
    bpm = bpm * 2 if bpm < 75 else bpm / 2 if bpm > 165 else bpm
    loud = float(p.get("loudness_db") or -10)
    return float(np.clip((bpm - 80) / 60, 0, 1) * 0.5 + np.clip((loud + 14) / 9, 0, 1) * 0.5)


def _wheel(code: str) -> tuple[int, str] | None:
    m = re.fullmatch(r"(\d{1,2})([AB])", code or "")
    return (int(m[1]), m[2]) if m else None


def harmony(a: dict, b: dict) -> float | None:
    """1 for the same key or a neighbour on the wheel, 0.4 two steps round (an energy lift), 0 for a clash; None when
    either key isn't sure."""
    if min(float(a.get("key_confidence") or 0), float(b.get("key_confidence") or 0)) < KEY_SURE:
        return None
    x, y = _wheel(a.get("camelot", "")), _wheel(b.get("camelot", ""))
    if not x or not y:
        return None
    steps = min((x[0] - y[0]) % 12, (y[0] - x[0]) % 12)
    if x == y or (steps == 0) or (steps == 1 and x[1] == y[1]):
        return 1.0
    return 0.4 if steps == 2 and x[1] == y[1] else 0.0


def speed(a: dict, b: dict) -> float:
    """How fast b would play to match a (half or double time if closer): 1 is its own tempo."""
    ra = float(a.get("bpm") or 120) / float(b.get("bpm") or 120)
    return min((k * ra for k in (0.5, 1.0, 2.0)), key=lambda s: abs(s - 1))


class Set:
    """One DJ set: the vibe, what's played, what's heard and waiting, his requests and steering."""

    def __init__(self, vibe: str = DEFAULT_VIBE, rng: random.Random | None = None):
        self.vibe = vibe_of(vibe)
        self.arc, self.query = VIBES.get(self.vibe, (VIBES[DEFAULT_VIBE][0], self.vibe))
        self.played: list[str] = []
        self.artists: list[str] = []
        self.pool: dict[str, dict] = {}       # id -> {"title", "artist", "art", "lean"}: songs she could play
        self.heard: dict[str, dict] = {}      # id -> profile, for the pool's songs she has heard
        self.requests: list[str] = []
        self.push, self.surprise, self.lean = 0.0, False, ""
        self.passed: set[str] = set()         # skipped: not again, and its artist counts against
        self.hearing: set[str] = set()        # being heard right now (two hear_ahead calls share the work)
        self.rng = rng or random.Random()

    # --- what she could play ---------------------------------------------------------------------------------------

    def add(self, tracks: list[dict], lean: bool = False) -> None:
        for t in tracks:
            vid = t.get("videoId") or t.get("id")
            if vid and vid not in self.pool and vid not in self.played and is_song(t):
                artists = t.get("artists")
                artist = ", ".join(a["name"] for a in artists) if isinstance(artists, list) else (t.get("artist") or "")
                self.pool[vid] = {"title": t.get("title") or "", "artist": artist, "lean": lean,
                                  "art": (t.get("thumbnail") or [{}])[-1].get("url", "") if isinstance(t.get("thumbnail"), list) else ""}

    async def seed(self) -> None:
        """The vibe's search, and the radio of his most-played songs."""
        import music
        from ytmusicapi import YTMusic
        if self.vibe == LIKES:  # his likes, and nothing else until they run low
            try:
                mine = await asyncio.to_thread(likes)
            except Exception as exc:  # the app busy or off: what he plays most and lately instead
                dj.logger.info("dj: couldn't read his likes (%s), using his plays", exc)
                mine = [{"videoId": r["id"], "title": r.get("title") or "", "artist": r.get("artist") or ""}
                        for r in reversed(music.history(30))]
            self.rng.shuffle(mine)
            self.add(mine)
            if mine:
                return
        yt = YTMusic()
        hits = await asyncio.to_thread(yt.search, self.query or self.vibe, filter="songs", limit=20)
        self.add(hits)
        mine = [r["id"] for r in reversed(music.history(30))][:40]
        favourites = sorted(set(mine), key=mine.count, reverse=True)[:2]
        for vid in favourites:
            await self.radio(vid)

    async def radio(self, video_id: str, lean: bool = False) -> None:
        from ytmusicapi import YTMusic
        try:
            got = await asyncio.to_thread(YTMusic().get_watch_playlist, videoId=video_id, limit=25)
            self.add((got.get("tracks") or [])[1:], lean)
        except Exception as exc:
            dj.logger.info("dj: no radio for %s (%s)", video_id, exc)

    async def hear_ahead(self, limit: int = AHEAD) -> None:
        """Hear (fetch and analyze) songs from the pool until `limit` unplayed ones are ready."""
        for vid in list(self.pool):
            if sum(1 for v in self.heard if v not in self.played and v not in self.passed) >= limit:
                return
            if vid in self.heard or vid in self.played or vid in self.passed or vid in self.hearing:
                continue
            self.hearing.add(vid)
            try:
                p = await dj_ears.profile(vid)
                if not is_song({"duration_seconds": p.get("duration"), "title": p.get("title")}):
                    self.passed.add(vid)  # its length only showed once fetched
                    continue
                self.heard[vid] = p
            except Exception as exc:
                dj.logger.info("dj: couldn't hear %s (%s)", vid, exc)
                self.pool.pop(vid, None)
            finally:
                self.hearing.discard(vid)

    # --- steering ----------------------------------------------------------------------------------------------------

    def steer(self, said: str) -> str:
        """What he asked for, as she understood it ("" when it's a lean she'll search for: lean_query)."""
        if _SURPRISE.search(said):
            self.surprise = True
            return "surprise"
        if _UP.search(said) and not _DOWN.search(said):
            self.push = min(0.45, self.push + STEP)
            return "up"
        if _DOWN.search(said):
            self.push = max(-0.45, self.push - STEP)
            return "down"
        self.lean = " ".join(said.split())[:80]
        return ""

    def target(self) -> float:
        n = len(self.played)
        xs, ys = zip(*self.arc)
        return float(np.clip(np.interp(n, xs, ys) + self.push, 0.15, 1.0))

    # --- the pick ----------------------------------------------------------------------------------------------------

    def score(self, cur: dict | None, vid: str) -> tuple[float, str]:
        p = self.heard[vid]
        meta = self.pool.get(vid, {})
        want, e = self.target(), energy(p)
        total = 1.0 - 2 * abs(e - want)
        why = []
        if cur:
            s = speed(cur, p)
            shift = abs(s - 1)
            total += 1.0 - shift / 0.06 if shift <= 0.06 else -0.3
            h = harmony(cur, p)
            total += 0.8 * (0.5 if h is None else h)
            if h == 1.0:
                why.append("same key" if cur.get("camelot") == p.get("camelot") else "next door on the key wheel")
            if shift < 0.01:
                why.append("same tempo")
            elif shift <= 0.06:
                why.append("a touch faster" if s < 1 else "a touch slower")
            ce = energy(cur)
            if e > ce + 0.1:
                why.append("lifts the energy")
            elif e < ce - 0.1:
                why.append("brings it down a little")
        artist = (p.get("artist") or meta.get("artist") or "").lower()
        if artist and artist in self.artists[-RECENT_ARTISTS:]:
            total -= 1.0
        if meta.get("lean"):
            total += 0.6
            why.insert(0, "what you asked for")
        total += self.rng.uniform(0, 0.8 if self.surprise else 0.05)
        return total, (", ".join(why[:2]).capitalize() + ".") if why else ""

    def pick(self, cur: dict | None) -> tuple[str, str] | None:
        """(id, her reason) for the next song: a request first, then the best heard song, then any unplayed one."""
        if self.requests:
            return self.requests.pop(0), "Your request."
        ready = [v for v in self.heard if v not in self.played and v not in self.passed]
        if ready:
            ranked = sorted(((self.score(cur, v), v) for v in ready), key=lambda x: x[0][0], reverse=True)
            (_, why), vid = ranked[0]
            if self.surprise:
                why, self.surprise = "Something different.", False
            return vid, why
        rest = [v for v in self.pool if v not in self.played and v not in self.passed]
        return (rest[0], "") if rest else None

    def playing(self, vid: str, profile: dict) -> None:
        """A song started: it's played, and its artist is fresh."""
        if vid not in self.played:
            self.played.append(vid)
        self.heard.setdefault(vid, profile)
        self.artists.append((profile.get("artist") or "").lower())
        self.pool.pop(vid, None)

    def skipped(self, vid: str) -> None:
        self.passed.add(vid)
