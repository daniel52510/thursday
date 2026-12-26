"""DJ mode's mixer (dj_mix.Engine) on made-up songs: song A's kicks in the left channel, song B's in the right, so
their beats can be compared through a whole transition."""
import numpy as np
import pytest

import dj_mix as mix

R = mix.RATE


def _song(bpm, seconds, side, level=12000, outro_beats=24, first=0.5):
    n = int(seconds * R)
    x = np.zeros((n, 2), np.int16)
    beats = np.arange(first, seconds - 0.1, 60 / bpm)
    burst = (np.random.default_rng(1).standard_normal(96) * level).astype(np.int16)  # 2 ms of noise: a hard kick
    for t in beats:
        i = int(round(t * R))
        x[i:i + 96, side] = burst[: len(x[i:i + 96])]
    profile = {"title": f"{bpm} BPM", "artist": "test", "bpm": bpm, "beats": list(beats), "camelot": "8A",
               "loudness_db": mix.TARGET_DB, "outro_start": float(beats[-outro_beats]), "intro_end": float(beats[min(16, len(beats) - 1)])}
    return mix.Deck(profile, x)


def _onsets(ch, start=0):
    hits = np.flatnonzero(np.abs(ch) > 0.05)
    keep = hits[np.concatenate([[True], np.diff(hits) > R * 0.1])] if len(hits) else hits
    return (keep + start) / R


def _run(eng, seconds):
    return np.concatenate([eng.render(int(R * mix.BLOCK_S)) for _ in range(int(seconds / mix.BLOCK_S))])


def test_the_incoming_song_is_locked_to_the_outgoing_beats():
    a, b = _song(120.0, 40, 0), _song(123.0, 40, 1)
    eng = mix.Engine()
    eng.cue(a)
    eng.cue(b)
    p = eng.plan
    assert p.mode == "mix" and p.per_beat == 1.0 and p.beats == mix.MIX_BEATS
    x = _run(eng, 38)
    left, right = _onsets(x[:, 0]), _onsets(x[:, 1])
    a_start = a.bt[int(p.start)] / R
    in_mix = right[(right > a_start) & (right < a_start + 7.5)]  # B's kicks while A still plays
    assert len(in_mix) >= 12
    gaps = [np.min(np.abs(left - t)) for t in in_mix]
    assert max(gaps) < 0.002  # every kick of B on one of A's, within 2 ms
    assert eng.a is b and eng.changed == 2  # handed over to B


def test_after_the_mix_the_new_song_goes_back_to_its_own_speed():
    a, b = _song(120.0, 40, 0), _song(123.0, 60, 1)
    eng = mix.Engine()
    eng.cue(a)
    eng.cue(b)
    _run(eng, 36.5)
    assert eng.a is b and b.ramp is not None and abs(b.rate - 120 / 123) < 0.01  # still at A's tempo, easing back
    _run(eng, 12)  # well past RAMP_BEATS
    assert b.rate == pytest.approx(1.0, abs=1e-6) and b.ramp is None


def test_double_time_mixes_two_beats_to_one():
    a, b = _song(85.0, 40, 0), _song(172.0, 40, 1)
    eng = mix.Engine()
    eng.cue(a)
    eng.cue(b)
    assert eng.plan.mode == "mix" and eng.plan.per_beat == 2.0


def test_too_far_apart_is_a_cut_on_the_phrase():
    a, b = _song(120.0, 30, 0), _song(140.0, 30, 1)
    eng = mix.Engine()
    eng.cue(a)
    eng.cue(b)
    p = eng.plan
    assert p.mode == "cut" and p.beats == mix.CUT_FADE_BEATS
    x = _run(eng, 29)
    right = _onsets(x[:, 1])
    cut_at = a.bt[int(p.start + p.beats)] / R
    assert eng.a is b and len(right) and abs(right[0] - cut_at) < 0.1  # B starts as A's fade ends, on the beat


def test_never_over_full_scale_and_ducked_under_her_voice():
    a = _song(120.0, 20, 0, level=32000)
    a.gain *= 4  # far too loud
    eng = mix.Engine()
    eng.cue(a)
    x = _run(eng, 4)
    assert np.abs(x).max() <= mix.LIMIT + 1e-3
    eng.ducked = True
    y = _run(eng, 4)
    assert np.abs(y[-R:]).max() < 0.5 * np.abs(x).max()


def test_a_set_ends_when_the_last_song_does():
    eng = mix.Engine()
    eng.cue(_song(120.0, 3, 0, outro_beats=2))
    _run(eng, 4)
    assert eng.a is None


def test_the_lows_and_the_rest_add_back_to_the_song():
    x = np.random.default_rng(2).standard_normal((4800, 2))
    lows = mix._Lows()
    parts = [lows(x[i:i + 960]) for i in range(0, 4800, 960)]
    y = np.concatenate([lo + hi for lo, hi in parts])
    assert np.allclose(y[mix.LOW_N - 1:], x[: len(x) - (mix.LOW_N - 1)])  # the same, 5 ms later


def test_skip_comes_in_on_the_next_bar():
    a, b = _song(120.0, 60, 0), _song(121.0, 60, 1)
    eng = mix.Engine()
    eng.cue(a)
    eng.cue(b)
    _run(eng, 10.1)  # beat ~19 of A
    assert eng.skip() and eng.plan.mode == "mix" and eng.plan.beats == 8 and eng.plan.start % 4 == 0
    assert eng.plan.start > float(a.index(np.array([a.pos]))[0]) > eng.plan.start - 4
    _run(eng, 7)
    assert eng.a is b  # in on the bar, over 8 beats (4 s)


def test_a_cued_song_can_be_dropped_until_it_comes_in():
    a, b = _song(120.0, 40, 0), _song(121.0, 40, 1)
    eng = mix.Engine()
    eng.cue(a)
    eng.cue(b)
    assert eng.drop_next() and eng.b is None
    eng.cue(b)
    _run(eng, 30)  # into the mix
    assert eng.mixing() is not None and not eng.drop_next()


def test_her_line_comes_in_with_the_song_and_the_music_dips_under_it():
    a, b = _song(120.0, 40, 0), _song(121.0, 40, 1)
    line = np.full((R, 2), 0.5)  # a second of "her"
    b.intro = line
    eng = mix.Engine()
    eng.cue(a)
    eng.cue(b)
    start = a.bt[int(eng.plan.start)] / R
    before = _run(eng, start - 0.5)
    assert eng.voice is None  # nothing said before the song comes in
    during = _run(eng, 1.0)
    assert eng.voice is not None and b.intro is None  # said once, as the mix begins
    assert eng.under < 1.0  # the music dips under her
    _run(eng, 1.5)
    assert eng.voice is None and eng.under == pytest.approx(1.0)  # and back up after


def test_she_doesnt_talk_over_herself():
    eng = mix.Engine()
    eng.ducked = True  # she's talking to him
    eng.say(np.full((100, 2), 0.5))
    assert eng.voice is None


@pytest.mark.parametrize("why, first, said", [
    ("Your request.", False, "You asked for it. Levitating."),
    ("Same key, same tempo.", False, "Levitating, Dua Lipa. Same key, same tempo."),
    ("", True, "Alright, let's get this going. Levitating, Dua Lipa."),
])
def test_her_lines(why, first, said):
    d = _song(120.0, 5, 0, outro_beats=2)
    d.p.update(title="Levitating (feat. DaBaby)", artist="Dua Lipa, DaBaby")
    d.why = why
    assert mix._line(d, first, "party") == said


def test_on_the_mac_the_mix_goes_to_the_mac_player_only_during_a_set(monkeypatch):
    import music
    buf = bytearray()
    monkeypatch.setattr(music, "_mac_listeners", [buf])
    monkeypatch.setitem(music.OUTPUT, "where", "mac")
    monkeypatch.setitem(music.DJ, "on", False)
    music.relay(b"\x01\x00" * 4, music._ToSatellite(R, 2), {"loud_at": 0.0})
    assert not buf  # the Mac plays its own music (the app)
    monkeypatch.setitem(music.DJ, "on", True)
    music.relay(b"\x01\x00" * 4, music._ToSatellite(R, 2), {"loud_at": 0.0})
    assert bytes(buf) == b"\x01\x00" * 4


def _live_with(queue, requests=()):
    import dj_set
    live = mix.Live()
    live.queue = list(queue)
    live.set = dj_set.Set("party")
    live.set.requests = list(requests)
    return live


def test_up_next_has_titles_and_a_song_can_come_out(monkeypatch):
    monkeypatch.setattr(mix, "_meta", {"aaaaaaaaaaa": {"title": "Levitating", "artist": "Dua Lipa", "art": "x"}})
    monkeypatch.setattr(mix.dj_ears, "saved", lambda vid: None)
    live = _live_with(["aaaaaaaaaaa", "bbbbbbbbbbb"], requests=["ccccccccccc"])
    q = live.state()["queue"]
    assert [(x["video_id"], x["title"], x["requested"]) for x in q] == [
        ("ccccccccccc", "", True), ("aaaaaaaaaaa", "Levitating", False), ("bbbbbbbbbbb", "", False)]
    assert live.remove("aaaaaaaaaaa") and live.remove("ccccccccccc") and not live.remove("zzzzzzzzzzz")
    assert live.queue == ["bbbbbbbbbbb"] and live.set.requests == [] and "aaaaaaaaaaa" in live.set.passed


def test_the_cued_song_can_come_out_before_it_mixes_in(monkeypatch):
    live = mix.Live()
    a, b = _song(120.0, 40, 0), _song(121.0, 40, 1)
    b.vid = "bbbbbbbbbbb"
    live.engine.cue(a)
    live.engine.cue(b)
    monkeypatch.setattr(live, "_load_next", lambda: None)
    assert live.remove("bbbbbbbbbbb") and live.engine.b is None


def test_during_a_set_the_lock_screen_gets_the_djs_song(monkeypatch):
    live = mix.Live()
    a = _song(120.0, 40, 0)
    a.p.update(title="Levitating", artist="Dua Lipa")
    a.art = "cover"
    live.engine.cue(a)
    monkeypatch.setattr(mix.Live, "on", property(lambda self: True))
    now = live.now_playing()
    assert now["dj"] and now["playing"] and (now["title"], now["artist"], now["art"]) == ("Levitating", "Dua Lipa", "cover")
    assert now["duration"] == pytest.approx(40, abs=0.1) and now["progress"] == 0.0


def test_the_energy_line():
    curve = mix.energy_curve([-40.0] * 10 + [-8.0] * 60 + [-20.0] * 10)
    assert len(curve) == 40 and curve[0] == 0.0 and max(curve) == 1.0 and 0 < curve[-1] < 1
    assert mix.energy_curve([]) == []


def test_a_set_that_finds_nothing_says_so(monkeypatch):
    import asyncio
    import dj_set

    async def seed(self):
        pass

    async def hear(self, limit=6):
        pass
    monkeypatch.setattr(dj_set.Set, "seed", seed)
    monkeypatch.setattr(dj_set.Set, "hear_ahead", hear)
    monkeypatch.setattr(dj_set, "make_plan", lambda said: dj_set.fallback_plan(said))
    live = mix.Live()
    with pytest.raises(RuntimeError, match="Nothing I found fits"):
        asyncio.run(live.start("rainy Sunday jazz"))
    assert live.starting is None and "Nothing I found" in live.error


def test_background_failures_are_logged(caplog):
    import asyncio

    async def boom():
        raise ValueError("no song")

    async def go():
        t = asyncio.create_task(boom())
        t.add_done_callback(mix._log_failure("cueing the next song"))
        await asyncio.sleep(0.01)
    with caplog.at_level("ERROR", logger="thursday.voice.dj"):
        asyncio.run(go())
    assert "cueing the next song failed: ValueError: no song" in caplog.text
