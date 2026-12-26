"""DJ mode's mixer (slice 3): two decks into his music outputs, beats matched, the bass swapped, on the phrase.

The next song comes in on the outgoing one's outro phrase (dj_ears.mix_points) for MIX_BEATS beats. Its place is
tied to the outgoing song's beat grid, beat for beat (half or double time if that's closer), so the two can't drift;
its speed follows from that, like a turntable's pitch (pitch moves with it, at most MAX_SHIFT). The faders cross
with equal power and the lows swap in one beat at the middle, so two kick drums never pile up. Once the old song is
out the new one eases back to its own speed over RAMP_BEATS. Tempos further apart than MAX_SHIFT get a short fade
and a cut on the phrase instead. Every song is leveled to TARGET_DB and a limiter keeps the sum under full scale.

DJ mode is Daniel's alone (dj.allowed): it plays YouTube audio fetched outside YouTube's players.

    docker exec thursday-core python dj_mix.py render "Levitating" "One More Time" /tmp/mix.wav   # one transition
"""
from __future__ import annotations

import asyncio
import math
import re
import sys
import time
import wave
from dataclasses import dataclass

import numpy as np

import dj
import dj_ears

RATE = dj.RATE
MIX_BEATS = 16        # the overlap, in the outgoing song's beats
RAMP_BEATS = 8        # the new song back to its own speed
MAX_SHIFT = 0.06      # faster or slower than this and it's a cut, not a mix (a semitone)
CUT_FADE_BEATS = 2
TARGET_DB = -9.0      # every song's median loudness (dj_ears.loudness), within MAX_GAIN_DB
MAX_GAIN_DB = 9.0
LIMIT = 0.95
RELEASE_S = 0.3
LOW_N = 240           # 5 ms boxes, twice: the lows that swap are under ~150 Hz
DUCK_GAIN = 0.3       # under her voice, where the app's own volume can't duck (music.duck)
DUCK_S = 0.15         # down (and back up) this fast
BLOCK_S = 0.02
RETRY_CUE_S = 5.0     # nothing cued and nothing loading: look again this often
PICK_FROM = 3         # songs she has heard before she picks the next (each ~1-2.5 s to hear)
TALK_EVERY = 3        # she says something over every third transition (and over his requests, and the first song)
VOICE_DUCK = 0.35     # the music under her voice
VOICE_PEAK = 0.8


class _Lows:
    """The lows of a stereo stream (two moving averages in a row) and the rest, delayed to match: low + high = x."""

    def __init__(self, n: int = LOW_N):
        self.n = n
        self.h1 = np.zeros((n - 1, 2))
        self.h2 = np.zeros((n - 1, 2))
        self.hx = np.zeros((n - 1, 2))

    def _box(self, x: np.ndarray, hist: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        joined = np.concatenate([hist, x])
        c = np.concatenate([np.zeros((1, 2)), np.cumsum(joined, axis=0)])
        return (c[self.n:] - c[:-self.n]) / self.n, joined[-(self.n - 1):]

    def __call__(self, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        low, self.h1 = self._box(x, self.h1)
        low, self.h2 = self._box(low, self.h2)
        joined = np.concatenate([self.hx, x])  # each box delays (n-1)/2: the dry signal waits n-1
        dry, self.hx = joined[:len(x)], joined[-(self.n - 1):]
        return low, dry - low


class Deck:
    """One song: its audio (int16 stereo at RATE), where it is (in frames, fractional), its beat grid."""

    def __init__(self, profile: dict, pcm: np.ndarray):
        self.p, self.x = profile, pcm
        self.vid, self.art, self.why = profile.get("video_id", ""), profile.get("art", ""), ""
        self.intro: np.ndarray | None = None  # her line over its way in (float stereo at RATE), said once
        self.title = f"{profile.get('artist') or ''} - {profile.get('title') or ''}".strip(" -")
        self.bpm = float(profile.get("bpm") or 120.0)
        beats = np.asarray(profile.get("beats") or [], dtype=np.float64) * RATE
        self.period = (float(np.polyfit(np.arange(len(beats)), beats, 1)[0]) if len(beats) > 8 else 60 * RATE / self.bpm)
        self.bt = beats if len(beats) >= 2 else np.array([0.0, self.period])
        self.idx = np.arange(len(self.bt), dtype=np.float64)
        db = float(profile.get("loudness_db", TARGET_DB))
        self.gain = 10 ** (max(-MAX_GAIN_DB, min(MAX_GAIN_DB, TARGET_DB - db)) / 20) / 32768
        self.pos, self.rate = 0.0, 1.0
        self.ramp: tuple[float, float] | None = None  # (speed it started from, beat it started at)
        self.lows = _Lows()

    @property
    def end(self) -> float:
        return float(len(self.x))

    def index(self, pos: np.ndarray) -> np.ndarray:
        """Fractional beat number at each place (before the first beat and after the last: at the grid's pace)."""
        i = np.interp(pos, self.bt, self.idx)
        i = np.where(pos < self.bt[0], (pos - self.bt[0]) / self.period, i)
        return np.where(pos > self.bt[-1], self.idx[-1] + (pos - self.bt[-1]) / self.period, i)

    def place(self, beat: np.ndarray) -> np.ndarray:
        """Where beat number `beat` (fractional) falls, in frames: index's inverse."""
        p = np.interp(beat, self.idx, self.bt)
        p = np.where(beat < 0, self.bt[0] + beat * self.period, p)
        return np.where(beat > self.idx[-1], self.bt[-1] + (beat - self.idx[-1]) * self.period, p)

    def read(self, pos: np.ndarray) -> np.ndarray:
        """The audio at fractional frames (linear in between), leveled, float; silence outside the song."""
        i = np.floor(pos).astype(np.int64)
        f = (pos - i)[:, None]
        inside = ((i >= 0) & (i + 1 < len(self.x)))[:, None]
        i0, i1 = np.clip(i, 0, len(self.x) - 1), np.clip(i + 1, 0, len(self.x) - 1)
        y = self.x[i0] * (1 - f) + self.x[i1] * f
        return np.where(inside, y * self.gain, 0.0)


@dataclass
class Plan:
    mode: str      # "mix" or "cut"
    start: float   # the outgoing song's beat where it begins
    beats: float   # how long, in the outgoing song's beats
    per_beat: float  # the incoming song's beats per outgoing beat (0.5, 1 or 2)


def plan(a: Deck, b: Deck) -> Plan:
    """How `b` comes in after `a`."""
    per_beat = min((0.5, 1.0, 2.0), key=lambda k: abs(k * b.period / a.period - 1))  # periods: their real tempos
    speed = per_beat * b.period / a.period
    last = len(a.bt) - 1
    start = int(round(float(a.index(np.array([a.p.get("outro_start", 0.0) * RATE]))[0])))
    beats = min(MIX_BEATS, last - start)
    if beats < 4:  # no room after the outro point: the last MIX_BEATS of the grid
        start = max(0, last - MIX_BEATS)
        beats = min(MIX_BEATS, last - start)
    if abs(speed - 1) > MAX_SHIFT or beats < 4:
        return Plan("cut", float(start + beats - CUT_FADE_BEATS), float(CUT_FADE_BEATS), 1.0)
    return Plan("mix", float(start), float(beats), per_beat)


class Engine:
    """The decks and the faders, block by block (no clock: Live paces it, render() doesn't)."""

    def __init__(self):
        self.a: Deck | None = None
        self.b: Deck | None = None
        self.plan: Plan | None = None
        self.level = 1.0
        self.duck, self.ducked = 1.0, False
        self.changed = 0  # songs handed over: Live loads the next one when it moves
        self.voice: np.ndarray | None = None  # her line, playing over the music
        self.voice_at, self.under = 0, 1.0

    def cue(self, deck: Deck) -> None:
        """The next song (or the first)."""
        if self.a is None:
            self.a, self.changed = deck, self.changed + 1
        else:
            self.b, self.plan = deck, plan(self.a, deck)

    @property
    def playing(self) -> Deck | None:
        return self.a

    def say(self, pcm: np.ndarray | None) -> None:
        """Her line over the music, from now (the music dips under it)."""
        if pcm is not None and len(pcm) and not self.ducked:  # not over her talking to him
            self.voice, self.voice_at = pcm, 0

    def mixing(self) -> float | None:
        """How far into the transition (0-1), or None when there's none under way."""
        a, p = self.a, self.plan
        if a is None or p is None or self.b is None:
            return None
        u = (float(a.index(np.array([a.pos]))[0]) - p.start) / p.beats
        return float(min(1.0, u)) if u >= 0 else None

    def drop_next(self) -> bool:
        """Forget the cued song (a request or steering changed what's next), unless it's already coming in."""
        if self.b is None or self.mixing() is not None:
            return False
        self.b, self.plan = None, None
        return True

    def skip(self) -> bool:
        """Into the cued song now: on the next bar, 8 beats if it mixes, a 2-beat fade if not."""
        a, b = self.a, self.b
        if a is None or b is None or self.mixing() is not None:
            return False
        now = float(a.index(np.array([a.pos]))[0])
        bar = math.floor(now / 4 + 1) * 4
        p = plan(a, b)
        self.plan = Plan("mix", bar, 8.0, p.per_beat) if p.mode == "mix" else Plan("cut", bar, float(CUT_FADE_BEATS), 1.0)
        return True

    def _hand_over(self, at_beat: float | None) -> None:
        b = self.b
        if at_beat is not None:
            b.ramp = (b.rate, at_beat)
        else:  # nothing was mixing: it starts at its first beat's bar, at its own speed
            b.pos, b.rate, b.ramp = max(0.0, float(b.place(np.array([0.0]))[0]) - 0.05 * RATE), 1.0, None
        if b.intro is not None:
            self.say(b.intro)
            b.intro = None
        self.a, self.b, self.plan, self.changed = b, None, None, self.changed + 1

    def render(self, n: int) -> np.ndarray:
        out = np.zeros((n, 2))
        a, b, p = self.a, self.b, self.plan
        if a is None:
            return out.astype(np.float32)
        if a.ramp:  # back to its own speed, over RAMP_BEATS after the mix
            done = float(np.clip((a.index(np.array([a.pos]))[0] - a.ramp[1]) / RAMP_BEATS, 0, 1))
            a.rate = a.ramp[0] + (1 - a.ramp[0]) * done
            a.ramp = None if done >= 1 else a.ramp
        pa = a.pos + a.rate * np.arange(n)
        a.pos = float(pa[-1] + a.rate)
        low_a, high_a = a.lows(a.read(pa))
        fa = a.index(pa)
        if b is not None and p is not None and p.mode == "mix" and fa[-1] >= p.start:
            u = np.clip((fa - p.start) / p.beats, 0, 1)
            fb = (fa - p.start) * p.per_beat
            pb = b.place(fb)
            low_b, high_b = b.lows(b.read(pb) * (fa >= p.start)[:, None])
            if b.intro is not None:
                self.say(b.intro)
                b.intro = None
            swap = np.clip((u - 0.5) * p.beats + 0.5, 0, 1)[:, None]  # one outgoing beat around the middle
            out = (high_a * np.cos(u * math.pi / 2)[:, None] + low_a * (1 - swap)
                   + high_b * np.sin(u * math.pi / 2)[:, None] + low_b * swap)
            b.rate = float(pb[-1] - pb[-2]) if n > 1 else b.rate
            b.pos = float(pb[-1] + b.rate)
            if u[-1] >= 1:
                self._hand_over(float(fb[-1]))
        elif b is not None and p is not None and p.mode == "cut" and fa[-1] >= p.start:
            fade = np.clip(1 - (fa - p.start) / p.beats, 0, 1)[:, None]
            out = (low_a + high_a) * fade
            if fade[-1, 0] <= 0:
                self._hand_over(None)
        else:
            out = low_a + high_a
            if a.pos >= a.end:  # it ran out (nothing cued in time, or no room to mix)
                if b is not None:
                    self._hand_over(None)
                else:
                    self.a = None
        return self._master(out)

    def _master(self, x: np.ndarray) -> np.ndarray:
        """The limiter (down at once to keep the peak under LIMIT, back up over RELEASE_S), then ducking."""
        n = len(x)
        peak = float(np.abs(x).max()) if n else 0.0
        want = min(1.0, LIMIT / peak) if peak > 0 else 1.0
        start = self.level
        self.level = want if want < self.level else min(1.0, self.level + n / RATE / RELEASE_S)
        x = x * np.minimum(np.linspace(start, self.level, n), want)[:, None]
        target = DUCK_GAIN if self.ducked else 1.0
        step = n / RATE / DUCK_S
        to = target if abs(target - self.duck) <= step else self.duck + step * np.sign(target - self.duck)
        x = x * np.linspace(self.duck, to, n)[:, None]
        self.duck = float(to)
        talking = self.voice is not None
        want_under = VOICE_DUCK if talking else 1.0
        to = want_under if abs(want_under - self.under) <= step else self.under + step * np.sign(want_under - self.under)
        x = x * np.linspace(self.under, to, n)[:, None]
        self.under = float(to)
        if talking:
            part = self.voice[self.voice_at:self.voice_at + n]
            x[:len(part)] += part
            self.voice_at += n
            if self.voice_at >= len(self.voice):
                self.voice = None
        return np.clip(x, -1, 1).astype(np.float32)


async def deck(video_id: str) -> Deck:
    """A song ready to play: its profile (heard once) and its audio."""
    profile = await dj_ears.profile(video_id)
    track = await dj.fetch(video_id)
    return Deck({**profile, "art": track.art}, await track.pcm16())


_meta: dict[str, dict] = {}  # id -> {"title", "artist", "art"} of songs he named, for "Up next"


async def find(query: str) -> str:
    """A YouTube Music id for a song he names (an id passes straight through); its title and artist are kept."""
    if len(query) == 11 and " " not in query:
        if query not in _meta and (known := dj_ears.saved(query)):
            _meta[query] = {"title": known["title"], "artist": known["artist"], "art": known.get("art", "")}
        return query
    from ytmusicapi import YTMusic
    hits = await asyncio.to_thread(YTMusic().search, query, filter="songs", limit=1)
    if not hits:
        raise ValueError(f"no song found for {query!r}")
    h = hits[0]
    _meta[h["videoId"]] = {"title": h.get("title") or "", "art": (h.get("thumbnails") or [{}])[-1].get("url", ""),
                           "artist": ", ".join(a["name"] for a in h.get("artists") or [])}
    return h["videoId"]


def _about(vid: str, picker) -> dict:
    """A queued song's title, artist and cover: from his search, her pool, or its profile."""
    m = _meta.get(vid) or (picker.pool.get(vid) if picker else None) or {}
    if not m.get("title") and (known := dj_ears.saved(vid)):
        m = {"title": known["title"], "artist": known["artist"], "art": known.get("art", "")}
    return {"video_id": vid, "title": m.get("title", ""), "artist": m.get("artist", ""), "art": m.get("art", "")}


class Live:
    """The engine on a clock, into music.relay (the satellites or "This iPhone"), the next song loaded in time.
    A set is either the songs he named (play) or hers to pick for a vibe (start, dj_set.Set). Requests, skips and
    steering come from the API or, from a tool's thread, through music.DJ (they're picked up each block)."""

    def __init__(self):
        self.engine = Engine()
        self.queue: list[str] = []
        self.set = None  # dj_set.Set when she picks
        self.task: asyncio.Task | None = None
        self.loading: asyncio.Task | None = None
        self.hearing: asyncio.Task | None = None
        self.skip_pending = False  # skip asked for before the next song was loaded
        self.talks = 0  # songs cued in this set: she talks over every TALK_EVERY-th
        self.starting: dict | None = None  # {"vibe", "title"} while a set is being prepared
        self.preparing: asyncio.Task | None = None
        self.error = ""

    @property
    def on(self) -> bool:
        return self.task is not None and not self.task.done()

    def state(self) -> dict:
        import music
        e = self.engine if self.on else Engine()  # a set that's over shows nothing playing
        u = e.mixing()
        return {"on": self.on, "starting": self.starting is not None,
                "title": (self.set.title if self.set and self.on else "") or (self.starting or {}).get("title", ""),
                "playing": _deck_state(e.a), "next": _deck_state(e.b),
                "mixing": {"mode": e.plan.mode, "progress": round(u, 3), "beats": e.plan.beats} if u is not None else None,
                "why": (e.a.why if e.a else "") or "", "vibe": self.set.vibe if self.set else "",
                "queue": [{**_about(v, self.set), "requested": True} for v in (self.set.requests if self.set else [])]
                         + [{**_about(v, self.set), "requested": False} for v in self.queue],
                "output": music.OUTPUT["where"], "outputs": {"satellite": True, "phone": True, "mac": bool(music._mac_listeners)},
                "error": self.error}

    async def play(self, video_ids: list[str]) -> None:
        """The songs he named, in his order."""
        await self._begin(None, list(video_ids))

    async def start(self, vibe: str, wait: bool = True) -> None:
        """Her set for a vibe or his description: she picks every song. The music playing (if any) goes on until the
        new set is ready. wait=False (her voice tool) returns at once: the plan waits for her reply to finish."""
        import dj_set
        if self.preparing and not self.preparing.done():
            self.preparing.cancel()
        self.starting = {"vibe": dj_set.vibe_of(vibe), "title": ""}
        self.preparing = asyncio.create_task(self._prepare(vibe, quiet_first=not wait))
        if wait:
            await self.preparing
        else:
            self.preparing.add_done_callback(_log_failure("preparing a set"))

    async def _prepare(self, vibe: str, quiet_first: bool) -> None:
        import dj_set
        started = time.monotonic()
        try:
            said = dj_set.vibe_of(vibe)
            plan = None
            if said not in dj_set.VIBES:
                if quiet_first:
                    await _quiet_turn()  # her reply first: the model is hers until she's done
                plan = await asyncio.to_thread(dj_set.make_plan, said)
                self.starting["title"] = plan["title"]
            s = dj_set.Set(said, plan=plan)
            await s.seed()
            await s.hear_ahead(1)
            if not s.heard:
                raise RuntimeError(f"Nothing I found fits \u201c{said}\u201d. Try describing it another way.")
            await self._begin(s, [])
            dj.logger.info("dj: set %r (%d songs to pick from) playing %.1f s after he asked", s.title, len(s.pool),
                           time.monotonic() - started)
        except Exception as exc:
            self.error = str(exc)[:200]
            raise
        finally:
            self.starting = None

    async def _begin(self, picker, ids: list[str]) -> None:
        import music
        await self.stop()
        self.engine, self.queue, self.set, self.error, self.talks = Engine(), ids, picker, "", 0
        first = self._choose(None)
        if first is None:
            raise RuntimeError("nothing to play yet")
        try:
            await asyncio.to_thread(music._cmd, "pause")  # YouTube Music Desktop steps aside
        except Exception:
            pass
        d = await deck(first[0])
        d.why = first[1]
        self.engine.cue(d)
        self.engine.say(await self._talk_for(d, first=True))
        music.DJ.update(on=True, stop=False, duck=False, skip=False, requests=[], steer=[])
        self.task = asyncio.create_task(self._run())
        self._load_next()

    async def stop(self) -> None:
        import music
        music.DJ.update(on=False, stop=False)
        for t in (self.task, self.loading, self.hearing):
            if t and not t.done():
                t.cancel()
        self.task = self.loading = self.hearing = None

    async def request(self, song: str) -> str:
        """His song, next: it replaces whatever was cued (unless that's already coming in)."""
        vid = await find(song)
        if self.set is None:
            self.queue.insert(0, vid)
        else:
            self.set.requests.append(vid)
            self.set.pool.setdefault(vid, {"title": "", "artist": "", "art": "", "lean": False})
        if self.engine.drop_next():
            self._load_next()
        return vid

    def remove(self, video_id: str) -> bool:
        """Out of "Up next": his queue, his requests, or the song cued to come in (unless it's already coming in)."""
        gone = False
        if video_id in self.queue:
            self.queue.remove(video_id)
            gone = True
        if self.set is not None:
            if video_id in self.set.requests:
                self.set.requests.remove(video_id)
                gone = True
            self.set.passed.add(video_id)
        b = self.engine.b
        if b is not None and b.vid == video_id and self.engine.drop_next():
            self._load_next()
            gone = True
        return gone

    def now_playing(self) -> dict:
        """/api/music/now's shape (music.now_playing) during a set: the lock screen and the mini player."""
        s = self.state()
        p, upcoming = s["playing"] or {}, ([s["next"]] if s["next"] else []) + s["queue"]
        return {"playing": self.on and p != {}, "title": p.get("title"), "artist": p.get("artist"), "album": None,
                "volume": None, "ad": False, "ducked": self.engine.ducked, "art": p.get("art"),
                "progress": p.get("position_s"), "duration": p.get("duration_s"), "liked": False, "muted": False,
                "repeat": 0, "output": s["output"], "connected": True, "fresh_s": 0.0, "dj": True,
                "up_next": [{"index": i, "title": u.get("title"), "artist": u.get("artist"), "duration": None,
                             "art": u.get("art")} for i, u in enumerate(upcoming)]}

    def skip(self) -> bool:
        a = self.engine.a
        if self.set and a:
            self.set.skipped(a.vid)
        if self.engine.skip():
            return True
        self.skip_pending = True  # the next song isn't loaded yet: skip as soon as it is
        return False

    def steer(self, said: str) -> str:
        if self.set is None:
            return "not her set"
        how = self.set.steer(said)
        if not how and self.set.lean:
            self.hearing = asyncio.create_task(self._lean(self.set.lean))
        elif self.engine.drop_next():
            self._load_next()
        return how or "lean"

    async def _lean(self, query: str) -> None:
        from ytmusicapi import YTMusic
        hits = await asyncio.to_thread(YTMusic().search, query, filter="songs", limit=15)
        self.set.add(hits, lean=True)
        import dj_set
        await self.set.hear_ahead(dj_set.AHEAD + 2)
        if self.engine.drop_next():
            self._load_next()

    def _choose(self, cur: dict | None) -> tuple[str, str] | None:
        if self.set is not None:
            return self.set.pick(cur)
        return (self.queue.pop(0), "") if self.queue else None

    def _load_next(self) -> None:
        if (self.loading and not self.loading.done()) or self.engine.b is not None:
            return

        async def load() -> None:
            a = self.engine.a
            if self.set is not None and a is not None:  # a pick from songs she has heard, not the pool's first
                await self.set.hear_ahead(PICK_FROM)
            for _ in range(3):
                pick = self._choose(a.p if a else None)
                if pick is None and self.set is not None:  # nothing heard yet: hear one, then pick
                    await self.set.hear_ahead(1)
                    pick = self._choose(a.p if a else None)
                if pick is None:
                    return
                try:
                    d = await deck(pick[0])
                    d.why = pick[1]
                    d.intro = await self._talk_for(d)
                    self.engine.cue(d)
                    if self.skip_pending:
                        self.skip_pending = False
                        self.engine.skip()
                    return
                except Exception as exc:  # a song that won't come: the next one gets its turn
                    self.error = f"{pick[0]}: {exc}"[:200]
                    dj.logger.warning("dj: couldn't load %s: %s", pick[0], exc)
                    if self.set:
                        self.set.skipped(pick[0])
        self.loading = asyncio.create_task(load())
        self.loading.add_done_callback(_log_failure("cueing the next song"))

    async def _talk_for(self, d: Deck, first: bool = False) -> np.ndarray | None:
        """Her line over this song's way in: the first song, his requests, and every TALK_EVERY-th song."""
        self.talks += 1
        if not (first or d.why == "Your request." or self.talks % TALK_EVERY == 0):
            return None
        line = _line(d, first, self.set.vibe if self.set else "")
        try:
            return await _voice(line)
        except Exception as exc:  # the music goes on without her line
            dj.logger.info("dj: no voice for %r (%s)", line, exc)
            return None

    def _started(self, a: Deck) -> None:
        """A song took over: the set remembers it, finds more like it, and hears ahead."""
        dj.logger.info("dj: now %s (%.1f BPM, %s)%s", a.title, a.bpm, a.p.get("camelot"), f": {a.why}" if a.why else "")
        if self.set is not None:
            self.set.playing(a.vid, a.p)

            async def more() -> None:
                left = len([v for v in self.set.pool if v not in self.set.played])
                if left < 15 and self.set.described:  # the plan's searches again before radio (radio drifts)
                    left += await self.set.more_of_the_plan()
                if left < 15:
                    await self.set.radio(a.vid)
                await self.set.hear_ahead()
            if not (self.hearing and not self.hearing.done()):
                self.hearing = asyncio.create_task(more())
                self.hearing.add_done_callback(_log_failure("hearing ahead"))
        self._load_next()

    def _commands(self) -> None:
        """What a tool's thread asked for (music.DJ): skip, requests, steering."""
        import music
        if music.DJ.get("skip"):
            music.DJ["skip"] = False
            self.skip()
        while music.DJ.get("requests"):
            asyncio.create_task(self.request(music.DJ["requests"].pop(0)))
        while music.DJ.get("steer"):
            self.steer(music.DJ["steer"].pop(0))

    async def _run(self) -> None:
        import music
        out = _Output()
        start, written, seen = time.monotonic(), 0, 0
        why, retry_at = "stopped", time.monotonic() + RETRY_CUE_S
        try:
            while not music.DJ.get("stop"):
                self.engine.ducked = bool(music.DJ.get("duck"))
                self._commands()
                due = min(int((time.monotonic() - start) * RATE) - written, int(RATE * 0.25))
                if due > 0:
                    out.send(self.engine.render(due))
                    written = int((time.monotonic() - start) * RATE) if due == int(RATE * 0.25) else written + due
                if self.engine.changed != seen:
                    seen = self.engine.changed
                    if self.engine.a is not None:
                        self._started(self.engine.a)
                if self.engine.a is None and not (self.loading and not self.loading.done()):
                    why = "the last song ended with nothing cued"
                    break  # the set is over
                if (self.engine.b is None and not (self.loading and not self.loading.done())
                        and time.monotonic() >= retry_at):
                    retry_at = time.monotonic() + RETRY_CUE_S
                    self._load_next()  # a load that gave up: try again (the 02:54 set ended with nothing cued)
                await asyncio.sleep(BLOCK_S)
        except asyncio.CancelledError:
            why = "replaced or stopped"
            raise
        except Exception as exc:
            why = f"an error: {type(exc).__name__}: {exc}"
            self.error = why[:200]
            dj.logger.exception("dj: the set broke")
        finally:
            music.DJ.update(on=False, stop=False)
            dj.logger.info("dj: set over (%s)", why)


def _log_failure(what: str):
    """A done-callback that logs a background task's error (they used to vanish: the 02:54 set, 2026-12-26)."""
    def done(task: asyncio.Task) -> None:
        if not task.cancelled() and (exc := task.exception()) is not None:
            dj.logger.error("dj: %s failed: %s: %s", what, type(exc).__name__, exc, exc_info=exc)
    return done


async def _quiet_turn(longest_s: float = 20.0) -> None:
    """Until no voice session is mid-turn (music._talking): her reply has the model to itself."""
    import music
    end = time.monotonic() + longest_s
    await asyncio.sleep(0.5)
    while music._talking and time.monotonic() < end:
        await asyncio.sleep(0.25)


_OPENERS = {"party": "Alright, let's get this going.", "warm up": "Let's warm up.", "chill": "Okay. Something easy.",
            "focus": "Heads down. I've got the music.", "late night": "Late night it is."}


def _line(d: Deck, first: bool, vibe: str) -> str:
    """What she says over a song's way in, short: its name, and why it's next."""
    title = re.sub(r"\s*[\(\[][^)\]]*[\)\]]", "", d.p.get("title") or "").strip() or "this one"
    artist = (d.p.get("artist") or "").split(",")[0].strip()
    named = f"{title}, {artist}." if artist else f"{title}."
    if first:
        return f"{_OPENERS.get(vibe, 'Alright, here we go.')} {named}"
    if d.why == "Your request.":
        return f"You asked for it. {title}."
    return f"{named} {d.why}".strip()


async def _voice(line: str) -> np.ndarray:
    """Her voice saying `line`, as float stereo at RATE (her night voice at night, Rocky's speech if he's on)."""
    import io
    import httpx
    import mind
    import voice_ws
    from accounts import OWNER
    style = mind.voice_style(OWNER)
    if style.get("voice") != "tara":
        import eridian
        line = eridian.translate(line)
    async with httpx.AsyncClient() as http:
        wavs = await voice_ws.synthesize_ahead(http, line, style)
    parts = []
    for w in wavs:
        with wave.open(io.BytesIO(w)) as f:
            rate, ch = f.getframerate(), f.getnchannels()
            x = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").astype(np.float64).reshape(-1, ch).mean(axis=1)
        x = np.interp(np.arange(0, len(x), rate / RATE), np.arange(len(x)), x)
        parts += [x, np.zeros(int(0.12 * RATE))]
    y = np.concatenate(parts) if parts else np.zeros(0)
    peak = float(np.abs(y).max()) if len(y) else 0.0
    y = y * (VOICE_PEAK / peak) if peak else y
    return np.column_stack([y, y])


def energy_curve(loudness: list[float], points: int = 40) -> list[float]:
    """The song's loudness over time as `points` numbers 0-1 (its quietest 5% at 0, its loudest at 1)."""
    x = np.asarray(loudness, dtype=np.float64)
    if len(x) < 2:
        return []
    x = np.interp(np.linspace(0, len(x) - 1, points), np.arange(len(x)), x)
    lo, hi = float(np.percentile(np.asarray(loudness), 5)), float(np.max(loudness))
    return [round(float(v), 2) for v in np.clip((x - lo) / ((hi - lo) or 1), 0, 1)]


def _deck_state(d: Deck | None) -> dict | None:
    """A deck as the app shows it (dj_mix.Live.state)."""
    if d is None:
        return None
    import dj_set
    now = float(d.index(np.array([d.pos]))[0])
    nxt = float(d.place(np.array([math.floor(now) + 1.0]))[0])
    return {"video_id": d.vid, "title": d.p.get("title", ""), "artist": d.p.get("artist", ""), "art": d.art,
            "bpm": round(d.bpm * d.rate, 1), "key": d.p.get("key", ""), "camelot": d.p.get("camelot", ""),
            "energy": round(dj_set.energy(d.p), 2), "position_s": round(d.pos / RATE, 2),
            "duration_s": round(d.end / RATE, 2), "beat_period_s": round(d.period / RATE / (d.rate or 1), 4),
            "energy_curve": energy_curve(d.p.get("loudness") or []),
            "next_beat_in_s": round(max(0.0, nxt - d.pos) / RATE / (d.rate or 1), 3)}


class _Output:
    """The mix as the outputs take it: s16le in the tap's format (music.TAP_FORMAT), through music.relay."""

    def __init__(self):
        import music
        self.music = music
        self.to_satellite = music._ToSatellite(RATE, 2)
        self.heard: dict = {"loud_at": 0.0}

    def send(self, x: np.ndarray) -> None:
        pcm = np.round(x * 32767).astype("<i2").tobytes()
        fmt = self.music.TAP_FORMAT
        if (fmt["rate"], fmt["channels"]) == (RATE, 2):
            self.music.relay(pcm, self.to_satellite, self.heard)
        else:  # the old tap's 24 kHz mono: the satellites' format all the way
            self.music.relay(self.to_satellite(pcm), self.music._ToSatellite(fmt["rate"], fmt["channels"]), self.heard)


LIVE = Live()


async def _render(a_q: str, b_q: str, path: str) -> None:
    """One transition to a WAV: the 20 s before the mix, the mix, 20 s after."""
    a, b = await deck(await find(a_q)), await deck(await find(b_q))
    eng = Engine()
    eng.cue(a)
    eng.cue(b)
    p = eng.plan
    a.pos = max(0.0, float(a.place(np.array([p.start]))[0]) - 20 * RATE)
    print(f"{a.title} ({a.bpm:.1f} BPM, {a.p['camelot']}) -> {b.title} ({b.bpm:.1f} BPM, {b.p['camelot']}): "
          f"{p.mode} at beat {p.start:.0f} for {p.beats:.0f} beats, {p.per_beat}x, speed {p.per_beat * b.period / a.period:.3f}")
    blocks, after = [], None
    while True:
        blocks.append(eng.render(int(RATE * BLOCK_S)))
        if eng.changed >= 2 and after is None:
            after = len(blocks)
        if after is not None and len(blocks) - after >= 20 / BLOCK_S:
            break
    x = np.concatenate(blocks)
    with wave.open(path, "wb") as w:
        w.setnchannels(2), w.setsampwidth(2), w.setframerate(RATE)
        w.writeframes(np.round(x * 32767).astype("<i2").tobytes())
    print(f"{path}: {len(x) / RATE:.1f} s, mix from {20:.0f} s, peak {np.abs(x).max():.2f}")


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "render":
        asyncio.run(_render(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else "/tmp/mix.wav"))
    else:
        print(__doc__)
