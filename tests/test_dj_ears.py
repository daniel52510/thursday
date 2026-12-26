"""DJ mode's ears (dj_ears.py): tempo, beat grid, key and mix points from a song's own audio, on made-up songs."""
import numpy as np
import pytest

import dj_ears as ears


def _clicks(bpm, seconds, sr=ears.SR, start=0.0):
    x = np.zeros(int(sr * seconds), np.float32)
    for t in np.arange(start, seconds, 60 / bpm):
        i = int(t * sr)
        x[i:i + 200] += np.hanning(200).astype(np.float32) * np.random.default_rng(int(t * 1000)).standard_normal(200).astype(np.float32)
    return x


@pytest.mark.parametrize("bpm", [96.0, 123.0, 140.0])
def test_tempo_and_beats_of_a_steady_kick(bpm):
    x = _clicks(bpm, 40, start=0.5)
    env = ears.onsets(x)
    found = ears.tempo(env)
    assert min(abs(found - bpm), abs(found * 2 - bpm), abs(found / 2 - bpm)) < 1.5
    grid = ears.beats(env, found)
    assert abs(60 / np.median(np.diff(grid)) - found) < 1.5
    off = (grid - 0.5) % (60 / bpm)  # each beat against the kicks, which start at 0.5 s
    off = np.minimum(off, 60 / bpm - off)
    assert np.median(off) < 0.012  # on the kick, within ~half a frame (a beat-matched mix needs ~10 ms)


def _chord(notes, seconds=8, sr=ears.SR):
    t = np.arange(int(sr * seconds)) / sr
    return sum(np.sin(2 * np.pi * 440 * 2 ** ((n - 69) / 12) * t) for n in notes).astype(np.float32) * 0.2


def test_the_key_of_a_progression():
    # I-IV-V-I in C major (C E G, F A C, G B D, C E G), then i-iv-v-i in A minor
    c_major = np.concatenate([_chord(c, 3) for c in ([60, 64, 67], [65, 69, 72], [67, 71, 74], [60, 64, 67, 72])])
    a_minor = np.concatenate([_chord(c, 3) for c in ([57, 60, 64], [62, 65, 69], [64, 67, 71], [57, 60, 64, 69])])
    assert ears.key(c_major)[:2] == (0, False)
    assert ears.key(a_minor)[:2] == (9, True)


@pytest.mark.parametrize("tonic, minor, wheel", [(0, False, "8B"), (9, True, "8A"), (7, False, "9B"), (5, True, "4A"),
                                                  (11, True, "10A"), (1, False, "3B"), (6, True, "11A")])
def test_the_camelot_wheel(tonic, minor, wheel):
    assert ears.camelot(tonic, minor) == wheel


def test_mix_points_land_on_phrases_where_it_gets_loud_and_quiet():
    curve = np.array([-40.0] * 10 + [-8.0] * 60 + [-40.0] * 10)  # quiet 10 s, loud a minute, quiet 10 s
    grid = np.arange(0, 80, 0.5)  # 120 BPM from 0: phrases every 8 s
    intro, outro = ears.mix_points(curve, grid)
    assert intro == 8.0 and outro == 64.0
