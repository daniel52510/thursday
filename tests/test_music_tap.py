"""The Music Tap's 48 kHz stereo, made into the satellites' 24 kHz mono (music._ToSatellite)."""
import numpy as np

import music


def _stereo_tone(hz: float, seconds: float = 1.0, rate: int = 48000) -> np.ndarray:
    t = np.arange(int(rate * seconds)) / rate
    s = (np.sin(2 * np.pi * hz * t) * 12000).astype("<i2")
    return np.stack([s, s], axis=1).reshape(-1)  # interleaved L R


def _through(hz: float) -> np.ndarray:
    conv, out = music._ToSatellite(48000, 2), b""
    pcm = _stereo_tone(hz).tobytes()
    frame = 48000 * 2 * 2 * 40 // 1000  # the tap's 40 ms frames
    for i in range(0, len(pcm), frame):
        out += conv(pcm[i:i + frame])
    return np.frombuffer(out, dtype="<i2").astype(np.float32)


def test_a_second_of_48k_stereo_is_a_second_of_24k_mono():
    y = _through(1000)
    assert abs(len(y) - 24000) <= 2


def test_music_survives_and_what_would_alias_is_filtered():
    tone = _through(1000)[2000:]
    crossings = np.sum(np.diff(np.signbit(tone)))
    assert abs(crossings / 2 / (len(tone) / 24000) - 1000) < 15   # still 1 kHz
    assert np.sqrt(np.mean(tone ** 2)) > 7000                     # at about its level (12000 peak -> 8485 rms)
    high = _through(15000)[2000:]                                  # above the satellites' 12 kHz: must not fold back
    assert np.sqrt(np.mean(high ** 2)) < 700


def test_an_old_tap_passes_straight_through():
    frame = (np.arange(960) % 100).astype("<i2").tobytes()
    assert music._ToSatellite(24000, 1)(frame) == frame


def test_music_plays_where_he_asked_from(monkeypatch):
    monkeypatch.setitem(music.OUTPUT, "where", "satellite")
    monkeypatch.setattr(music, "_tell_taps", lambda: None)
    told = []
    t1, t2 = music.ORIGIN.set("phone"), music.HERE.set(lambda: told.append("here"))
    try:
        assert music._follow_origin() == "phone" and music.OUTPUT["where"] == "phone" and told == ["here"]
    finally:
        music.ORIGIN.reset(t1); music.HERE.reset(t2)
    t1 = music.ORIGIN.set("satellite")
    try:
        assert music._follow_origin() == "satellite"  # asked on the speaker: back to the speaker
    finally:
        music.ORIGIN.reset(t1)
    assert music._follow_origin() == "satellite"  # no voice turn (the music sheet): the output stays as it is
