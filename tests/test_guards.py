"""Claims with no tool behind them are dropped before they're spoken (voice_ws._drop_invented), and
music tools fail softly (music.py) instead of raising into a turn."""
import pytest

import music
import voice_ws


@pytest.mark.parametrize("said", ["John Wick music, playing.", "Music, off.", "Heavy metal, playing. Loud and fast!"])
def test_invented_music_claims_dropped(said):
    assert "playing" not in voice_ws._drop_invented(said) and "Music, off" not in voice_ws._drop_invented(said)


@pytest.mark.parametrize("said", ["I like playing golf too.", "Bohemian Rhapsody is a classic.", "Jupiter is best planet."])
def test_ordinary_sentences_kept(said):
    assert voice_ws._drop_invented(said) == said


def test_music_play_not_paired_says_so(monkeypatch):
    monkeypatch.setattr(music, "_token", lambda: None)
    monkeypatch.setattr(music, "_find", lambda q, k: ({"videoId": "x", "playlistId": "RDAMVMx"}, "x by y"))
    r = music.music_play({"query": "Bohemian Rhapsody"})
    assert not r.ok and r.error.startswith("not_paired")


def test_music_play_sends_play_after_loading(monkeypatch):
    """changeVideo keeps a paused player paused: music_play must send play too."""
    sent = []
    monkeypatch.setattr(music, "_cmd", lambda command, data=None: sent.append(command))
    monkeypatch.setattr(music, "_find", lambda q, k: ({"videoId": "x", "playlistId": "RDAMVMx"}, "x by y"))
    assert music.music_play({"query": "anything"}).ok and sent == ["changeVideo", "play"]


def test_unknown_music_action_refused(monkeypatch):
    monkeypatch.setattr(music, "_cmd", lambda *a, **k: None)
    assert not music.music_control({"action": "explode"}).ok


def _speechlike(seconds, sr=24000, seed=0):
    """Noise whose colour changes every 60 ms, like syllables: never one steady sound."""
    import numpy as np
    rng, out = np.random.default_rng(seed), []
    for _ in range(int(seconds / 0.06)):
        n = rng.standard_normal(int(sr * 0.06)).astype(np.float32)
        k = int(rng.integers(2, 40))
        out.append(np.convolve(n, np.ones(k, np.float32) / k, mode="same") * 0.3)
    return np.concatenate(out)


def _through_unstick(y, sr=24000):
    import numpy as np
    pcm, u = (np.clip(y, -1, 1) * 32767).astype("<i2").tobytes(), voice_ws._Unstick(sr)
    out = b"".join(u.feed(pcm[i:i + 3840]) for i in range(0, len(pcm), 3840)) + u.finish()
    return len(out) / 2 / sr, u.dropped / 50


def test_a_stuck_sound_is_cut_and_the_sentence_goes_on():
    import numpy as np
    sr, t = 24000, np.arange(int(24000 * 3.0)) / 24000
    vowel = (0.3 * sum(np.sin(2 * np.pi * f * t) / i for i, f in enumerate((220, 440, 660, 880), 1))).astype(np.float32)
    y = np.concatenate([_speechlike(2.0), vowel, _speechlike(2.0, seed=1)])
    out_s, dropped = _through_unstick(y)
    assert 2.0 <= dropped <= 2.3  # all but ~0.8 s of the 3 s "ooooo"
    assert abs(out_s - (len(y) / sr - dropped)) < 0.05  # everything after it still plays


def test_speech_and_a_natural_long_vowel_pass_untouched():
    import numpy as np
    t = np.arange(int(24000 * 0.6)) / 24000
    held = (0.3 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)  # "Sooo..." for 0.6 s: a real drawl
    y = np.concatenate([_speechlike(1.5), held, _speechlike(1.5, seed=2)])
    out_s, dropped = _through_unstick(y)
    assert dropped == 0 and abs(out_s - len(y) / 24000) < 0.001
