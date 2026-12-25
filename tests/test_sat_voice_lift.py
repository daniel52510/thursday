"""Her voice on the Pi (voice_ws._Lift): louder, never past the ceiling, steady across a reply's pieces."""
import io
import wave

import numpy as np

import voice_ws


def _wav(peak: float, seconds: float = 1.0, hz: float = 220.0) -> bytes:
    t = np.arange(int(24000 * seconds)) / 24000
    return voice_ws._pcm_to_wav((np.sin(2 * np.pi * hz * t) * peak * 32767).astype("<i2").tobytes(), 24000)


def _peak(wav: bytes) -> float:
    with wave.open(io.BytesIO(wav)) as w:
        return float(np.abs(np.frombuffer(w.readframes(w.getnframes()), "<i2")).max()) / 32767


def test_a_quiet_line_comes_up_by_the_gain():
    quiet = 10 ** (-19 / 20)  # "Okay, playing some jazz." peaked at -19 dBFS
    out = _peak(voice_ws._Lift(9)(_wav(quiet)))
    assert abs(20 * np.log10(out / quiet) - 9) < 0.2


def test_a_loud_line_is_held_under_the_ceiling():
    out = _peak(voice_ws._Lift(9)(_wav(10 ** (-5.5 / 20))))  # would be +3.5 dBFS: clipped without the limiter
    assert out <= voice_ws.SAT_VOICE_CEILING + 0.01


def test_pieces_of_one_reply_keep_one_level():
    lift = voice_ws._Lift(9)
    loud = _wav(10 ** (-5.5 / 20), 0.5)
    lift(loud)
    after = lift(_wav(10 ** (-5.5 / 20), 0.05))  # the next streamed piece starts already limited: no jump
    assert _peak(after) <= voice_ws.SAT_VOICE_CEILING + 0.01


def test_off_and_odd_audio_pass_through():
    wav = _wav(0.1)
    assert voice_ws._Lift(0)(wav) == wav
    assert voice_ws._Lift(9)(b"not a wav") == b"not a wav"
