"""DJ mode's ears (slice 2): what a song is like, from its own audio. Tempo and beat grid, key (and its Camelot
number), loudness over time, and where the intro ends and the outro starts, snapped to the beat. Kept per song
(brain/dj.db), so each song is heard once.

numpy and ffmpeg only: librosa would have added ~500 MB to the image and moved numpy (2026-12-26). The methods are
the usual ones: spectral flux for onsets, its autocorrelation (with a prior around 120 BPM) for the tempo, Ellis's
dynamic-programming beat tracker for the grid, and the Krumhansl-Kessler key profiles over a chromagram.

    docker exec thursday-core python dj_ears.py "Blinding Lights"   # fetch, analyze, print (and keep) its profile
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time

import numpy as np

import dj

DB = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "dj.db")
VERSION = 1           # a profile from an older version is heard again
SR = 22050            # mono, enough for beats and keys
N_FFT, HOP = 2048, 512
FPS = SR / HOP        # onset frames a second (~43)
BPM_LOW, BPM_HIGH, BPM_PRIOR = 60.0, 200.0, 120.0
TIGHTNESS = 100.0     # how hard the beat tracker holds the tempo
ONSET_LAG_S = 0.081   # a hit shows in the flux as it enters the window, before the window centers on it (measured)
PHRASE = 16           # beats: mix points land on 4-bar phrases from the first beat
LOUD_SHARE = 0.7      # the intro ends (the outro starts) where the song's loudness crosses this share of its body's

NOTES = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88])
_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17])


def camelot(tonic: int, minor: bool) -> str:
    """The DJ wheel: C major 8B, A minor 8A, a fifth up is one more. Neighbours (same number, or one off with the
    same letter) mix in key."""
    n = ((7 * tonic + 5) if minor else (7 * tonic + 8)) % 12 or 12
    return f"{n}{'A' if minor else 'B'}"


def mono(data: bytes) -> np.ndarray:
    """The song as float32 mono at SR (blocking; ~0.3 s for 3 minutes)."""
    out = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-i", "pipe:0", "-f", "f32le", "-ac", "1",
                          "-ar", str(SR), "pipe:1"], input=data, capture_output=True, check=True).stdout
    return np.frombuffer(out, dtype=np.float32)


def _frames(x: np.ndarray, n: int, hop: int) -> np.ndarray:
    if len(x) < n:
        x = np.pad(x, (0, n - len(x)))
    count = 1 + (len(x) - n) // hop
    return np.lib.stride_tricks.as_strided(x, (count, n), (x.strides[0] * hop, x.strides[0]))


def _spectrum(x: np.ndarray, n: int, hop: int) -> np.ndarray:
    return np.abs(np.fft.rfft(_frames(x, n, hop) * np.hanning(n).astype(np.float32), axis=1)).astype(np.float32)


def onsets(x: np.ndarray) -> np.ndarray:
    """How much new sound starts in each frame: log-spectral flux, its local average taken off, normalized."""
    s = np.log1p(1000 * _spectrum(x, N_FFT, HOP))
    flux = np.maximum(0, np.diff(s, axis=0)).sum(axis=1)
    flux = np.concatenate([[0], flux])
    local = np.convolve(flux, np.ones(16) / 16, mode="same")
    env = np.maximum(0, flux - local)
    return env / (env.std() or 1)


def tempo(env: np.ndarray) -> float:
    """BPM from the onsets' autocorrelation, weighted toward BPM_PRIOR (an octave either way is half as likely)."""
    env = env - env.mean()
    ac = np.correlate(env, env, mode="full")[len(env) - 1:]
    lags = np.arange(int(60 * FPS / BPM_HIGH), int(60 * FPS / BPM_LOW) + 1)
    bpm = 60 * FPS / lags
    score = ac[lags] * np.exp(-0.5 * np.log2(bpm / BPM_PRIOR) ** 2)
    i = int(np.argmax(score))
    if 0 < i < len(lags) - 1:  # between two lags: where the peak really is
        a, b, c = score[i - 1], score[i], score[i + 1]
        shift = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) else 0.0
        return float(60 * FPS / (lags[i] + shift))
    return float(bpm[i])


def beats(env: np.ndarray, bpm: float) -> np.ndarray:
    """Beat times in seconds (Ellis 2007): the path through the onsets that best keeps a steady beat at `bpm`."""
    period = 60 * FPS / bpm
    lo, hi = int(round(period / 2)), int(round(period * 2))
    score, back = env.astype(np.float64).copy(), np.full(len(env), -1)
    steps = np.arange(lo, hi + 1)
    cost = -TIGHTNESS * np.log(steps / period) ** 2
    for t in range(hi, len(env)):
        prev = score[t - steps] + cost
        j = int(np.argmax(prev))
        score[t] += prev[j]
        back[t] = t - steps[j]
    tail = len(env) - hi
    t = tail + int(np.argmax(score[tail:])) if tail > 0 else int(np.argmax(score))
    path = []
    while t >= 0:
        path.append(t)
        t = back[t]
    path = np.array(path[::-1])
    strong = env[path] > 0.1 * np.median(env[path] + 1e-9)  # drop silent "beats" at the very ends
    path = path[np.argmax(strong):len(path) - int(np.argmax(strong[::-1]))]
    return path / FPS + ONSET_LAG_S


def key(x: np.ndarray) -> tuple[int, bool, float]:
    """(tonic 0-11 from C, minor, confidence 0-1) from a chromagram of 100-2000 Hz, matched to the key profiles."""
    n = 8192  # 2.7 Hz a bin: apart from a semitone down to ~50 Hz
    s = _spectrum(x, n, n // 2) ** 2
    freqs = np.fft.rfftfreq(n, 1 / SR)
    use = (freqs >= 100) & (freqs <= 2000)
    pc = np.round(12 * np.log2(freqs[use] / 440) + 69).astype(int) % 12
    per_frame = np.stack([s[:, use][:, pc == p].sum(axis=1) for p in range(12)], axis=1)
    per_frame /= per_frame.sum(axis=1, keepdims=True) + 1e-12
    chroma = per_frame.mean(axis=0)
    fits = [(np.corrcoef(chroma, np.roll(profile, tonic))[0, 1], tonic, minor)
            for minor, profile in ((False, _MAJOR), (True, _MINOR)) for tonic in range(12)]
    fits.sort(reverse=True)
    best, runner = fits[0], fits[1]
    return best[1], best[2], float(max(0.0, min(1.0, (best[0] - runner[0]) * 5)))


def loudness(x: np.ndarray) -> np.ndarray:
    """RMS in dB for each second."""
    sec = x[:len(x) // SR * SR].reshape(-1, SR)
    return 20 * np.log10(np.sqrt((sec ** 2).mean(axis=1)) + 1e-6)


def mix_points(curve: np.ndarray, grid: np.ndarray) -> tuple[float, float]:
    """(intro end, outro start) in seconds: where the song first gets to its body's loudness and last leaves it,
    snapped to a phrase (every PHRASE beats from the first)."""
    lin = 10 ** (curve / 20)
    body = np.percentile(lin, 75) if len(lin) else 0
    loud = np.flatnonzero(np.convolve(lin, np.ones(3) / 3, mode="same") >= LOUD_SHARE * body)
    if not len(loud) or len(grid) < PHRASE:
        return 0.0, float(len(curve))
    phrases = grid[::PHRASE]
    intro = phrases[np.argmin(np.abs(phrases - loud[0]))]
    later = phrases[phrases <= loud[-1] + 1]
    outro = later[-1] if len(later) else phrases[-1]
    return float(intro), float(max(outro, intro))


def analyze(data: bytes) -> dict:
    """Everything the DJ needs to know about one song (blocking: ~1-2 s for 3 minutes)."""
    x = mono(data)
    env = onsets(x)
    bpm = tempo(env)
    grid = beats(env, bpm)
    if len(grid) > 8:  # the grid's own spacing, fitted over every beat: a median of frame-sized gaps jumps in ~3 BPM steps
        bpm = 60 / float(np.polyfit(np.arange(len(grid)), grid, 1)[0])
    tonic, minor, sure = key(x)
    curve = loudness(x)
    intro, outro = mix_points(curve, grid)
    return {"bpm": round(bpm, 2), "key": NOTES[tonic] + ("m" if minor else ""), "camelot": camelot(tonic, minor),
            "key_confidence": round(sure, 2), "loudness_db": round(float(np.median(curve)), 1) if len(curve) else -99.0,
            "intro_end": round(intro, 2), "outro_start": round(outro, 2),
            "beats": [round(float(b), 3) for b in grid], "loudness": [round(float(v), 1) for v in curve]}


def _connect() -> sqlite3.Connection:
    os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS profiles (video_id TEXT PRIMARY KEY, title TEXT NOT NULL,
        artist TEXT NOT NULL, duration REAL NOT NULL, version INTEGER NOT NULL, profile TEXT NOT NULL, at REAL NOT NULL)""")
    return conn


def saved(video_id: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM profiles WHERE video_id = ? AND version = ?", (video_id, VERSION)).fetchone()
    return {"video_id": row["video_id"], "title": row["title"], "artist": row["artist"], "duration": row["duration"],
            **json.loads(row["profile"])} if row else None


_executor = None


def _pool():
    """Its own process: the beat tracker's Python loop would otherwise hold the GIL and stall the live mix."""
    global _executor
    if _executor is None:
        import multiprocessing
        from concurrent.futures import ProcessPoolExecutor
        _executor = ProcessPoolExecutor(max_workers=1, mp_context=multiprocessing.get_context("spawn"))
    return _executor


async def profile(video_id: str) -> dict:
    """The song's profile: kept, or heard now (its audio fetched by the decks) and kept."""
    if known := saved(video_id):
        return known
    track = await dj.fetch(video_id)
    started = time.monotonic()
    found = await asyncio.get_running_loop().run_in_executor(_pool(), analyze, track.data)
    found["year"] = track.year
    with _connect() as conn:
        conn.execute("INSERT OR REPLACE INTO profiles VALUES (?,?,?,?,?,?,?)", (video_id, track.title, track.artist,
                     track.duration_s, VERSION, json.dumps(found), time.time()))
    dj.logger.info("dj: heard %s (%s): %.1f BPM, %s (%s), in %d ms", video_id, track.title, found["bpm"],
                   found["key"], found["camelot"], (time.monotonic() - started) * 1000)
    return {"video_id": video_id, "title": track.title, "artist": track.artist, "duration": track.duration_s, **found}


async def _main(query: str) -> None:
    video_id = query
    if len(query) != 11 or " " in query:
        from ytmusicapi import YTMusic
        video_id = (await asyncio.to_thread(YTMusic().search, query, filter="songs"))[0]["videoId"]
    t = time.monotonic()
    p = await profile(video_id)
    print(f"{p['artist']} - {p['title']}: {p['bpm']} BPM, {p['key']} ({p['camelot']}, sure {p['key_confidence']}), "
          f"{p['loudness_db']} dB, intro ends {p['intro_end']:.1f} s, outro from {p['outro_start']:.1f} s of "
          f"{p['duration']:.0f}, {len(p['beats'])} beats ({time.monotonic() - t:.1f} s)")


if __name__ == "__main__":
    if len(sys.argv) >= 2:
        asyncio.run(_main(" ".join(sys.argv[1:])))
    else:
        print(__doc__)
