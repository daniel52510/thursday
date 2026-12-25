"""Her laughs (voice_ws.laugh_parts / laugh_pcm): a tag becomes a real laugh clip between her words."""
import numpy as np

import voice_ws


def test_a_piece_is_cut_at_its_laughs(monkeypatch):
    monkeypatch.setitem(voice_ws._tts_caps, "engine", "orpheus")
    assert voice_ws.laugh_parts("Okay, no. <laugh> Don't.") == ["Okay, no.", "laugh", "Don't."]
    assert voice_ws.laugh_parts("<chuckle> Fair.") == ["chuckle", "Fair."]
    assert voice_ws.laugh_parts("Nothing funny here.") == ["Nothing funny here."]
    assert voice_ws.laugh_parts("Ha. <LAUGH> .") == ["Ha.", "laugh"]   # a lone "." isn't a request of its own


def test_another_voice_reads_tags_as_before(monkeypatch):
    monkeypatch.setitem(voice_ws._tts_caps, "engine", "csm")
    assert voice_ws.laugh_parts("Okay, no. <laugh> Don't.") == ["Okay, no. <laugh> Don't."]


def test_each_laugh_is_real_audio_and_never_quite_the_same():
    takes = [np.frombuffer(voice_ws.laugh_pcm("laugh"), dtype="<i2") for _ in range(6)]
    assert all(len(t) > 24000 * 0.5 for t in takes)                           # half a second or more of laugh
    assert all(np.sqrt(np.mean((t / 32768) ** 2)) > 0.03 for t in takes)     # sound, not a breath
    assert len({(len(t), int(np.abs(t).max())) for t in takes}) > 1           # varied
    assert len(voice_ws.laugh_pcm("chuckle", 24000)) > 0


def test_no_recorded_laugh_opens_a_reply_and_each_one_fades():
    """ "The laugh felt pre-recorded and scripted in the beginning" (2026-12-24)."""
    assert voice_ws._no_opening_laugh(["laugh", "Okay, no."]) == ["Okay, no."]
    assert voice_ws._no_opening_laugh(["Okay, no.", "laugh", "Don't."]) == ["Okay, no.", "laugh", "Don't."]
    assert voice_ws._no_opening_laugh(["chuckle"]) == ["chuckle"]  # a laugh on its own (he asked for one) stays
    y = np.frombuffer(voice_ws.laugh_pcm("laugh"), dtype="<i2").astype(np.float32)
    assert abs(y[0]) < 50 and abs(y[-1]) < 50                       # faded in and out: no edge to hear
    assert np.sqrt(np.mean((y / 32768) ** 2)) < 0.12                 # under her speech, not over it
