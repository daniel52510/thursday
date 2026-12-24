"""Generates the alarm sounds to choose from, in assets/sounds/alarms/.

Six gentle wake-ups built on the ping's A major (scripts/make_sounds.py), so they sound like THURSDAY:
each starts quiet and grows over its length, ends on a short fade, and stays under 30 s (an iPhone
alarm sound's limit, for the app's AlarmKit backup). Synthesized from scratch, pure stdlib, so they can
be rebuilt anywhere and carry no third-party licence. The original chime stays thursday-alarm.wav
(scripts/make_alarm_chime.py).

    python3 scripts/make_alarm_sounds.py [out_dir]     # default: assets/sounds/alarms
"""
import math
import struct
import sys
import wave
from pathlib import Path

RATE = 48000
TAU = 2 * math.pi
PEAK = 0.35            # ~-9 dBFS at the loudest, near the end
START_DB = -22.0       # how much quieter the first seconds are than the end
A3, CS4, E4, A4, B4, CS5, E5, FS5, A5, B5, CS6, E6 = (220.0, 277.18, 329.63, 440.0, 493.88, 554.37,
                                                      659.26, 739.99, 880.0, 987.77, 1108.73, 1318.51)


def note(sig: list[float], at: float, partials, decay: float, length: float, gain: float = 1.0,
         attack: float = 0.004, bend: float = 0.0) -> None:
    """Adds one struck note: partials are (ratio-times-f0 Hz, level, extra decay)."""
    start = int(at * RATE)
    for n in range(int(length * RATE)):
        i = start + n
        if i >= len(sig):
            break
        t = n / RATE
        env = min(1.0, t / attack) * math.exp(-decay * t)
        if env < 1e-4 and t > attack:
            break
        f_scale = 1.0 + bend * math.exp(-30 * t)   # a tiny pitch drop at the strike (kalimba, pluck)
        sig[i] += gain * env * sum(level * math.exp(-extra * t) * math.sin(TAU * hz * f_scale * t)
                                   for hz, level, extra in partials)


def bell(f):    return ((f, 1.0, 0.0), (2 * f, 0.22, 1.5), (3.01 * f, 0.07, 3.0))
def marimba(f): return ((f, 1.0, 0.0), (4 * f, 0.14, 9.0), (10 * f, 0.03, 20.0))
def kalimba(f): return ((f, 1.0, 0.0), (2.01 * f, 0.06, 3.0), (5.4 * f, 0.16, 12.0))
def pluck(f):   return ((f, 1.0, 0.0), (2 * f, 0.3, 4.0), (3 * f, 0.1, 8.0))
def sine(f):    return ((f, 1.0, 0.0), (2 * f, 0.08, 2.0))


def pad(sig: list[float], at: float, freqs, length: float, gain: float, rise: float) -> None:
    """A slow, breathing chord: three slightly detuned sines per note, a long rise and release."""
    start = int(at * RATE)
    for n in range(int(length * RATE)):
        i = start + n
        if i >= len(sig):
            break
        t = n / RATE
        env = min(1.0, t / rise) * min(1.0, (length - t) / 1.5) * (0.85 + 0.15 * math.sin(TAU * 0.25 * t))
        sig[i] += gain * env * sum(level * (math.sin(TAU * f * t) + 0.5 * math.sin(TAU * f * 1.003 * t)
                                            + 0.5 * math.sin(TAU * f * 0.997 * t)) for f, level in freqs)


def room(sig: list[float], mix: float = 0.22) -> list[float]:
    """A small, soft room: a few early reflections and a short feedback tail."""
    taps = ((0.037, 0.32), (0.053, 0.26), (0.071, 0.2), (0.097, 0.15), (0.131, 0.11))
    out = list(sig)
    for d, g in taps:
        k = int(d * RATE)
        for i in range(k, len(sig)):
            out[i] += mix * g * sig[i - k]
    k = int(0.089 * RATE)
    for i in range(k, len(out)):
        out[i] += 0.28 * out[i - k] * mix
    return out


def finish(sig: list[float]) -> list[float]:
    """Grows from START_DB to full over three quarters of the length, peaks at PEAK, fades the last 0.6 s."""
    loud = max(abs(s) for s in sig) or 1.0
    last = max(i for i, s in enumerate(sig) if abs(s) > 0.003 * loud)
    sig = sig[:min(len(sig), last + int(0.8 * RATE))]  # a tune that ends early doesn't leave seconds of silence
    n = len(sig)
    grow = 0.75 * n
    out = [s * 10 ** ((START_DB + -START_DB * min(1.0, i / grow)) / 20) for i, s in enumerate(sig)]
    top = max(abs(s) for s in out) or 1.0
    fade = int(0.6 * RATE)
    return [s * PEAK / top * min(1.0, (n - i) / fade, i / 480 if i < 480 else 1.0) for i, s in enumerate(out)]


def blank(seconds: float) -> list[float]:
    return [0.0] * int(seconds * RATE)


def orbit() -> list[float]:
    """Marimba arpeggios circling A major, reaching a little higher every time round."""
    sig, t = blank(18.0), 0.2
    for lap in range(6):
        top = (A5, B5, CS6, E6, E6, E6)[lap]
        for f in (A4, CS5, E5, top, E5, CS5):
            note(sig, t, marimba(f), 4.5, 1.4, 0.8)
            t += 0.19
        note(sig, t - 1.14, marimba(A3), 3.0, 2.0, 0.5)
        t += 1.3
    return finish(room(sig))


def sunrise() -> list[float]:
    """A warm chord that swells like the sunrise screen, with a few bells catching the light."""
    sig = blank(22.0)
    pad(sig, 0.0, ((A3, 0.5), (E4, 0.35), (A4, 0.3), (CS5, 0.22)), 22.0, 0.25, 9.0)
    pad(sig, 8.0, ((B4, 0.18), (E5, 0.14)), 14.0, 0.25, 5.0)   # the add9 opens as it gets lighter
    for k, (at, f) in enumerate(((3.0, E5), (5.6, A5), (8.0, CS6), (10.1, B5), (12.0, E6), (13.6, CS6),
                                 (15.0, E6), (16.3, A5), (17.5, CS6), (18.6, E6), (19.6, B5))):
        note(sig, at, bell(f), 2.2, 3.0, 0.35 + 0.03 * k)
    return finish(room(sig, 0.3))


def capsule() -> list[float]:
    """A clean two-tone call, like a quiet cockpit signal, that becomes three tones."""
    sig, t = blank(16.0), 0.3
    while t < 15.0:
        tones = (E5, A5) if t < 7.0 else (E5, A5, CS6)
        for k, f in enumerate(tones):
            note(sig, t + k * 0.16, sine(f), 6.0, 0.9, 0.9, attack=0.012)
        t += 1.6
    return finish(room(sig))


def bands() -> list[float]:
    """Five music-box notes, one per stripe colour, in one pentatonic pattern that stays in its warm register
    (he liked the opening and not the climb an octave up); a soft chord joins underneath instead."""
    sig, t = blank(19.0), 0.2
    scale = (A4, B4, CS5, E5, FS5)
    pad(sig, 7.0, ((A3, 0.4), (E4, 0.3), (CS5, 0.15)), 12.0, 0.18, 4.0)
    for rep in range(5):
        for idx in (0, 2, 4, 1, 3, 4, 2, 0):
            note(sig, t, bell(scale[idx]), 3.2, 2.0, 0.6)
            t += 0.24
        note(sig, t - 1.9, bell(A3), 2.0, 2.5, 0.35)
        t += 1.6
    return finish(room(sig, 0.3))


def _bands_run(sig: list[float], t: float, gain: float, step: float = 0.24) -> float:
    """The Bands pattern once, in its warm register; returns when it ends."""
    scale = (A4, B4, CS5, E5, FS5)
    for idx in (0, 2, 4, 1, 3, 4, 2, 0):
        note(sig, t, bell(scale[idx]), 3.2, 2.0, gain)
        t += step
    return t


def horizon() -> list[float]:
    """Bridge, Sunrise and Bands together: the engine hum, a chord swelling like first light, and the
    stripe notes over it. Nothing above F#5."""
    sig = blank(22.0)
    hum = lambda t: min(1.0, t / 5.0)
    synth(sig, 0.0, 22.0, A1, "saw", cutoff=lambda t: 180 + 50 * math.sin(TAU * 0.1 * t), env=hum, gain=0.4)
    pad(sig, 2.0, ((A3, 0.45), (E4, 0.32), (A4, 0.25), (CS5, 0.18)), 20.0, 0.22, 8.0)
    t = 1.0
    while t < 19.5:
        t = _bands_run(sig, t, 0.5) + 1.9
    return finish(echo(room(sig, 0.3), 0.37, 0.3, 0.35))


def observatory() -> list[float]:
    """Quiet and wide: Sunrise's chord, with a few stripe notes falling slowly into a long echo, like a
    dome opening at dawn. The calmest one."""
    sig = blank(24.0)
    pad(sig, 0.0, ((A3, 0.5), (E4, 0.35), (A4, 0.28), (CS5, 0.2)), 24.0, 0.24, 9.0)
    pad(sig, 10.0, ((B4, 0.16),), 14.0, 0.24, 5.0)
    for k, (at, f) in enumerate(((2.5, E5), (4.4, CS5), (6.0, A4), (8.2, B4), (9.6, E5), (11.4, FS5), (12.6, E5),
                                 (14.2, CS5), (15.4, E5), (16.5, FS5), (17.4, E5), (18.6, CS5), (19.5, A4))):
        note(sig, at, bell(f), 2.4, 3.0, 0.45 + 0.025 * k)
    return finish(echo(room(sig, 0.32), 0.48, 0.38, 0.4))


def helm() -> list[float]:
    """At the helm: Bridge's hum and console call, answered by the Bands pattern, turn and turn about."""
    sig = blank(21.0)
    hum = lambda t: min(1.0, t / 5.0)
    synth(sig, 0.0, 21.0, A1, "saw", cutoff=lambda t: 190 + 60 * math.sin(TAU * 0.12 * t), env=hum, gain=0.45)
    synth(sig, 0.0, 21.0, E2 * 1.002, "saw", cutoff=170.0, env=hum, gain=0.25)
    t, turn = 0.8, 0
    while t < 19.5:
        if turn % 2 == 0:
            for k, f in enumerate((E5, A5)):
                note(sig, t + k * 0.17, sine(f), 5.0, 1.2, 0.55, attack=0.006)
            t += 1.6
        else:
            t = _bands_run(sig, t, 0.45, 0.21) + 1.0
        turn += 1
    return finish(echo(room(sig), 0.33, 0.33, 0.42))


def pulse() -> list[float]:
    """A soft double pulse with a warm low note underneath every other beat; modern and minimal."""
    sig, t, beat = blank(16.0), 0.3, 0
    while t < 15.2:
        note(sig, t, pluck(A5), 9.0, 0.6, 0.8, bend=0.004)
        note(sig, t + 0.13, pluck(A5), 9.0, 0.6, 0.6, bend=0.004)
        if beat % 2 == 0:
            note(sig, t, sine(A3), 2.5, 1.6, 0.55, attack=0.02)
        if t > 8.0:
            note(sig, t + 0.26, pluck(E6), 9.0, 0.5, 0.35, bend=0.004)
        t += 1.1
        beat += 1
    return finish(room(sig))


def kalimba_morning() -> list[float]:
    """A small kalimba tune in A major pentatonic that repeats, a little brighter each time."""
    sig, t = blank(20.0), 0.2
    tune = (A4, CS5, E5, FS5, E5, CS5, B4, CS5, A4, E5, A5, E5)
    for rep in range(4):
        for k, f in enumerate(tune):
            note(sig, t, kalimba(f * (2.0 if rep == 3 and k % 3 == 2 else 1.0)), 3.8, 1.6, 0.75, bend=0.006)
            t += 0.27
        note(sig, t - 3.2, kalimba(A3), 2.6, 2.4, 0.5, bend=0.004)
        t += 1.2
    return finish(room(sig, 0.26))


# ---- Spaceship and retro: analog-style oscillators, a sweeping filter, radio hiss and echo ----
A1, E2, A2, E3, B3, DS5 = 55.0, 82.41, 110.0, 164.81, 246.94, 622.25


def _blep(t: float, dt: float) -> float:
    """PolyBLEP: rounds the oscillator's jump so a saw or square doesn't alias into a fizz."""
    if t < dt:
        t /= dt
        return t + t - t * t - 1.0
    if t > 1.0 - dt:
        t = (t - 1.0) / dt
        return t * t + t + t + 1.0
    return 0.0


def synth(sig: list[float], at: float, length: float, f: float, shape: str = "saw", cutoff=1200.0,
          env=None, gain: float = 1.0, pw: float = 0.5, vibrato: float = 0.0) -> None:
    """One analog-style voice through a 12 dB low-pass. cutoff and env may be numbers or functions of t."""
    start, dt, phase, y1, y2 = int(at * RATE), f / RATE, 0.0, 0.0, 0.0
    fixed_a = None if callable(cutoff) else 1.0 - math.exp(-TAU * cutoff / RATE)
    for n in range(int(length * RATE)):
        i = start + n
        if i >= len(sig):
            break
        t = n / RATE
        if shape == "saw":
            v = 2.0 * phase - 1.0 - _blep(phase, dt)
        elif shape == "square":
            v = (1.0 if phase < pw else -1.0) + _blep(phase, dt) - _blep((phase + 1.0 - pw) % 1.0, dt)
        else:  # triangle: soft enough to need no rounding
            v = 4.0 * abs(phase - 0.5) - 1.0
        a = fixed_a if fixed_a is not None else 1.0 - math.exp(-TAU * cutoff(t) / RATE)
        y1 += a * (v - y1)
        y2 += a * (y1 - y2)
        e = 1.0 if env is None else (env(t) if callable(env) else env)
        sig[i] += gain * e * y2
        phase += dt * (1.0 + vibrato * math.sin(TAU * 5.0 * t))
        phase -= math.floor(phase)


def adsr(a: float, d: float, s: float, r: float, length: float):
    def e(t: float) -> float:
        if t < a:
            return t / a
        if t < a + d:
            return 1.0 - (1.0 - s) * (t - a) / d
        if t < length - r:
            return s
        return max(0.0, s * (length - t) / r)
    return e


def sweep(sig: list[float], at: float, length: float, f0: float, f1: float, gain: float) -> None:
    """A sine gliding from f0 to f1: a radio chirp or a rising call."""
    start, phase = int(at * RATE), 0.0
    for n in range(int(length * RATE)):
        i = start + n
        if i >= len(sig):
            break
        t = n / RATE
        phase += TAU * (f0 + (f1 - f0) * t / length) / RATE
        sig[i] += gain * math.sin(math.pi * t / length) * math.sin(phase)


def hiss(sig: list[float], at: float, length: float, gain: float, seed: int = 7) -> None:
    """A short burst of band-limited radio hiss (about 1-4 kHz), swelling and closing like a channel opening."""
    import random
    rnd, start, lo, hi, hi2 = random.Random(seed), int(at * RATE), 0.0, 0.0, 0.0
    a_hi, a_lo = 1.0 - math.exp(-TAU * 2000 / RATE), 1.0 - math.exp(-TAU * 900 / RATE)
    for n in range(int(length * RATE)):
        i = start + n
        if i >= len(sig):
            break
        x = rnd.uniform(-1.0, 1.0)
        hi += a_hi * (x - hi)
        hi2 += a_hi * (hi - hi2)   # two poles, so the hiss stays a soft rush and never a fizz
        lo += a_lo * (hi2 - lo)
        sig[i] += gain * math.sin(math.pi * n / (length * RATE)) * (hi2 - lo)


def echo(sig: list[float], delay: float, feedback: float, mix: float) -> list[float]:
    """A tape-style echo: repeats that fade, mixed under the dry sound."""
    k, wet = int(delay * RATE), [0.0] * len(sig)
    for i in range(k, len(sig)):
        wet[i] = sig[i - k] + feedback * wet[i - k]
    return [d + mix * w for d, w in zip(sig, wet)]


def bridge() -> list[float]:
    """The ship's bridge waking up: a low engine hum, and the console calling every two seconds."""
    sig = blank(20.0)
    hum = lambda t: min(1.0, t / 5.0)
    synth(sig, 0.0, 20.0, A1, "saw", cutoff=lambda t: 190 + 60 * math.sin(TAU * 0.12 * t), env=hum, gain=0.5)
    synth(sig, 0.0, 20.0, E2 * 1.002, "saw", cutoff=170.0, env=hum, gain=0.28)
    t = 0.8
    while t < 19.0:
        for k, f in enumerate((E5, A5) if t < 9.0 else (E5, A5, CS6)):
            note(sig, t + k * 0.17, sine(f), 5.0, 1.2, 0.55, attack=0.006)
        t += 2.0
    return finish(echo(room(sig), 0.33, 0.35, 0.45))


def docking() -> list[float]:
    """A retro docking computer confirming each step in soft square-wave blips, then the clamps lock."""
    sig, t = blank(17.0), 0.4
    blip = adsr(0.004, 0.05, 0.5, 0.03, 0.1)
    for group in range(5):
        run = (A5, E5, A5, CS6) if group < 3 else (A5, CS6, E6, A6 := 1760.0)
        for f in run:
            synth(sig, t, 0.1, f, "square", cutoff=2600.0, env=blip, gain=0.5)
            t += 0.12
        t += 0.12
        for f in run[:2]:
            synth(sig, t, 0.1, f, "square", cutoff=2600.0, env=blip, gain=0.4)
            t += 0.12
        t += 1.3
    lock = adsr(0.01, 0.4, 0.6, 0.8, 2.2)
    for f in (A4, CS5, E5):  # docked: a held chord
        synth(sig, t, 2.2, f, "square", cutoff=1800.0, env=lock, gain=0.35, pw=0.35)
    synth(sig, t, 2.2, A2, "triangle", cutoff=900.0, env=lock, gain=0.6)
    return finish(echo(room(sig), 0.24, 0.3, 0.35))


def comms() -> list[float]:
    """An incoming transmission: the channel opens with a little hiss, two chirps, then her call sign."""
    sig, t = blank(19.0), 0.3
    while t < 17.0:
        hiss(sig, t, 0.45, 0.22, seed=int(t * 10))
        sweep(sig, t + 0.5, 0.11, 760, 1140, 0.5)
        sweep(sig, t + 0.68, 0.11, 760, 1140, 0.5)
        for k, f in enumerate((E5, A5, B5)):
            note(sig, t + 1.0 + k * 0.2, bell(f), 3.0, 1.6, 0.6)
        t += 4.4
    return finish(echo(room(sig), 0.29, 0.32, 0.4))


def warp() -> list[float]:
    """Dropping out of warp: a filter sweep rises through the chord, then a bright arrival, twice."""
    sig = blank(20.0)
    for start in (0.0, 9.5):
        length = 9.5
        rise = lambda t: 220 * (16.0 ** min(1.0, t / 5.0))          # 220 Hz -> 3.5 kHz over 5 s
        pad_env = adsr(1.5, 0.5, 0.8, 2.5, length)
        for f in (A2, E3, A3, CS4, E4):
            synth(sig, start, length, f * 1.001, "saw", cutoff=rise, env=pad_env, gain=0.22, vibrato=0.002)
        for k, f in enumerate((A5, CS6, E6)):          # arrival
            note(sig, start + 5.0 + k * 0.09, bell(f), 1.6, 3.5, 0.5)
        note(sig, start + 5.0, sine(A2), 2.0, 2.5, 0.6, attack=0.01)
    return finish(echo(room(sig, 0.3), 0.36, 0.3, 0.3))


def cryo() -> list[float]:
    """Waking from cryosleep: a deep drone, a slow heartbeat that quickens, then the ship's chimes come online."""
    sig = blank(24.0)
    drone = adsr(6.0, 1.0, 1.0, 2.0, 24.0)
    synth(sig, 0.0, 24.0, A1, "triangle", cutoff=300.0, env=drone, gain=0.55)
    synth(sig, 0.0, 24.0, E2 * 0.999, "triangle", cutoff=300.0, env=drone, gain=0.35)
    t, gap = 1.0, 1.05
    while t < 22.0:
        for k, g in ((0.0, 0.9), (0.27, 0.6)):  # lub-dub
            note(sig, t + k, ((62.0, 1.0, 0.0), (124.0, 0.2, 10.0)), 14.0, 0.4, g, attack=0.004, bend=0.25)
        t += gap
        gap = max(0.82, gap - 0.012)
    for k, (at, f) in enumerate(((10.0, A5), (12.0, CS6), (14.0, E6), (16.0, A5), (17.0, CS6), (18.0, E6),
                                 (19.4, A5), (19.55, CS6), (19.7, E6))):
        note(sig, at, bell(f), 2.0, 3.0, 0.4 + 0.03 * k)
    return finish(echo(room(sig, 0.3), 0.41, 0.33, 0.35))


def starfield() -> list[float]:
    """An analog arpeggiator in A Lydian over a held pad; the filter opens as you wake."""
    sig = blank(21.0)
    eighth = 60 / 112 / 2
    scale = (A3, E4, B4, CS5, DS5, E5, DS5, CS5, B4, E4)
    pad_env = adsr(3.0, 1.0, 0.8, 2.0, 21.0)
    for f in (A2, E3, B3):
        synth(sig, 0.0, 21.0, f, "saw", cutoff=480.0, env=pad_env, gain=0.2)
    t, k = 0.2, 0
    while t < 19.5:
        open_to = 500 + 2600 * min(1.0, t / 15.0)
        pluck_env = adsr(0.003, 0.28, 0.0, 0.05, 0.36)
        synth(sig, t, 0.36, scale[k % len(scale)], "saw",
              cutoff=lambda u, o=open_to: 300 + o * math.exp(-u * 9.0), env=pluck_env, gain=0.5)
        t += eighth
        k += 1
    return finish(echo(room(sig), 3 * eighth / 2, 0.4, 0.4))


def beacon() -> list[float]:
    """An 8-bit beacon: a soft pulse-wave tune over a triangle bass, like an old space game's title screen."""
    sig = blank(17.0)
    step = 0.17
    tune = (A5, E5, CS6, B5, A5, E5, FS5, E5, A5, CS6, E6, CS6, B5, A5, B5, CS6)
    lead = adsr(0.003, 0.08, 0.55, 0.04, step * 0.9)
    t = 0.3
    for phrase in range(3):
        for k, f in enumerate(tune):
            synth(sig, t, step * 0.9, f, "square", cutoff=3800.0, env=lead, gain=0.38, pw=0.25)
            if k % 4 == 0:
                synth(sig, t, step * 3.6, (A2, E2, FS5 / 8, E2)[k // 4 % 4], "triangle", cutoff=1500.0,
                      env=adsr(0.005, 0.2, 0.7, 0.1, step * 3.6), gain=0.7)
            t += step
        t += step * 2
    for k, f in enumerate((A4, CS5, E5, A5, CS6, E6)):  # sign-off run
        synth(sig, t + k * 0.09, 0.5, f, "square", cutoff=3800.0, env=adsr(0.003, 0.2, 0.4, 0.2, 0.5), gain=0.32, pw=0.25)
    return finish(echo(room(sig), 0.255, 0.25, 0.25))


SOUNDS = {"orbit": orbit, "sunrise": sunrise, "capsule": capsule, "bands": bands, "pulse": pulse,
          "kalimba": kalimba_morning,
          # the spaceship and retro set
          "bridge": bridge, "docking": docking, "comms": comms, "warp": warp, "cryo": cryo,
          "starfield": starfield, "beacon": beacon,
          # his favourites' direction (Bridge, Sunrise, Bands): warm, a hum or swelling chord, nothing high
          "horizon": horizon, "observatory": observatory, "helm": helm}


def write(path: Path, sig: list[float]) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(b"".join(struct.pack("<h", max(-32767, min(32767, int(s * 32767)))) for s in sig))


def main() -> None:
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "assets" / "sounds" / "alarms"
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, make in SOUNDS.items():
        sig = make()
        write(out_dir / f"thursday-alarm-{name}.wav", sig)
        print(f"wrote thursday-alarm-{name}.wav ({len(sig) / RATE:.1f} s)")


if __name__ == "__main__":
    main()
