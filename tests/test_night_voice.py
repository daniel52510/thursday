"""Her night voice (rocky_voice._hush, picked by ear 2026-12-24): her own voice kept down, never the breath vocoder;
streamed exactly like the whole piece; at the old night level; and her words go soft at night."""
import numpy as np

import rocky_voice as rv
from tests.test_rocky_voice import SR, _speechish

NIGHT = {"voice": "tara", "whisper": True}


def _whole(pcm, style):
    y = rv.process(np.frombuffer(pcm, "<i2").astype(np.float32) / 32768.0, SR, "Goodnight.", final=True, style=style)
    return (np.clip(y, -1, 1) * 32767).astype("<i2").tobytes()


def test_her_night_voice_streams_like_the_whole_piece():
    """No seams: at most float rounding in the filters (measured: 1 sample of 64,080, by 1 step of 65,536)."""
    pcm = _speechish(2.5)
    s = rv.Stream(SR, "Goodnight.", NIGHT)
    out = np.frombuffer(b"".join(s.feed(pcm[i:i + 1920]) for i in range(0, len(pcm), 1920)) + s.finish(), "<i2")
    whole = np.frombuffer(_whole(pcm, NIGHT), "<i2")
    assert len(out) == len(whole) and np.abs(out.astype(int) - whole.astype(int)).max() <= 1


def test_hushed_is_her_voice_softer_and_slower_not_a_vocoder(monkeypatch):
    called = []
    monkeypatch.setattr(rv, "_whisper", lambda v, sr: called.append(1) or v)
    t = np.arange(int(SR * 2.0)) / SR  # her pitch (~220 Hz), not Rocky's 140 Hz: the chest cut is below it
    pcm = ((0.5 + 0.5 * np.sin(2 * np.pi * 3 * t)) * 0.3 * np.sin(2 * np.pi * 220 * t) * 32767).astype("<i2").tobytes()
    day = np.frombuffer(_whole(pcm, {"voice": "tara"}), "<i2").astype(np.float32)
    night = np.frombuffer(_whole(pcm, NIGHT), "<i2").astype(np.float32)
    assert not called                                                     # no breath vocoder for her
    assert len(night) > len(day) * 1.05                                   # a touch slower
    ratio = np.sqrt(np.mean(night ** 2)) / np.sqrt(np.mean(day ** 2))
    assert 0.45 < ratio < 0.7                                             # about the old night level (0.55)


def test_her_words_go_soft_at_night(monkeypatch):
    import agent_stream as A
    monkeypatch.setattr(A, "_is_tara", lambda user: user.get("voice") == "tara")
    assert "a slow pause (...) between thoughts" in A.night_note({"voice": "tara"})
    assert "slow pause" not in A.night_note({"voice": "leo"})  # Rocky keeps his own night manner
