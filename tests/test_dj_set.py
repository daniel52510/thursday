"""DJ mode's brain (dj_set.Set): the pick that fits the song playing and the set's arc, with her reason."""
import random

import pytest

import dj_set


def _p(vid, bpm, camelot, loud=-8.0, sure=0.9, artist="A"):
    return {"video_id": vid, "bpm": bpm, "camelot": camelot, "key_confidence": sure, "loudness_db": loud,
            "artist": artist, "title": vid}


def _set(*heard, vibe="party"):
    s = dj_set.Set(vibe, rng=random.Random(0))
    for p in heard:
        s.pool[p["video_id"]] = {"title": p["video_id"], "artist": p["artist"], "art": "", "lean": False}
        s.heard[p["video_id"]] = p
    return s


@pytest.mark.parametrize("a, b, fits", [("8A", "8A", 1.0), ("8A", "9A", 1.0), ("8A", "7A", 1.0), ("8A", "8B", 1.0),
                                        ("12A", "1A", 1.0), ("8A", "10A", 0.4), ("8A", "3B", 0.0)])
def test_the_key_wheel(a, b, fits):
    assert dj_set.harmony(_p("x", 120, a), _p("y", 120, b)) == fits


def test_an_unsure_key_doesnt_count():
    assert dj_set.harmony(_p("x", 120, "8A", sure=0.2), _p("y", 120, "3B")) is None


def test_half_and_double_time():
    assert dj_set.speed(_p("x", 86, "8A"), _p("y", 172, "8A")) == pytest.approx(1.0, abs=0.01)
    assert dj_set.speed(_p("x", 124, "8A"), _p("y", 123, "8A")) == pytest.approx(124 / 123)


def test_she_picks_the_one_that_mixes():
    cur = _p("now", 124, "8A", artist="Dua")
    s = _set(_p("clash", 124, "3B", artist="B"), _p("slow", 95, "8A", artist="C"), _p("fits", 125, "9A", artist="D"))
    vid, why = s.pick(cur)
    assert vid == "fits" and why.startswith("Next door on the key wheel")


def test_no_artist_twice_in_a_row():
    cur = _p("now", 124, "8A", artist="Dua")
    s = _set(_p("same", 124, "8A", artist="Dua"), _p("other", 124, "9A", artist="Kylie"))
    s.playing("now", cur)
    assert s.pick(cur)[0] == "other"


def test_his_request_skips_the_line():
    s = _set(_p("fits", 124, "8A"))
    s.requests.append("asked")
    assert s.pick(_p("now", 124, "8A")) == ("asked", "Your request.")


def test_steering_moves_the_arc():
    s = _set()
    before = s.target()
    assert s.steer("more energy please") == "up" and s.target() == pytest.approx(min(1.0, before + dj_set.STEP))
    assert s.steer("bring it down") == "down" and s.target() == pytest.approx(before)
    assert s.steer("surprise me") == "surprise" and s.surprise
    assert s.steer("90s hip hop") == "" and s.lean == "90s hip hop"


def test_bringing_it_down_picks_the_calmer_song():
    cur = _p("now", 120, "8A", loud=-7)
    s = _set(_p("calm", 98, "8A", loud=-13, artist="B"), _p("loud", 128, "8A", loud=-5, artist="C"), vibe="chill")
    assert s.pick(cur)[0] == "calm"
    s = _set(_p("calm", 98, "8A", loud=-13, artist="B"), _p("loud", 128, "8A", loud=-5, artist="C"), vibe="party")
    s.steer("more energy")
    assert s.pick(cur)[0] == "loud"


def test_a_skipped_song_isnt_picked_again():
    s = _set(_p("a", 124, "8A"), _p("b", 124, "8A", artist="B"))
    s.skipped("a")
    assert s.pick(None)[0] == "b"


def test_vibes():
    assert dj_set.vibe_of("Late night please") == "late night" and dj_set.vibe_of("") == dj_set.DEFAULT_VIBE
    assert dj_set.vibe_of("90s house") == "90s house"  # her own words become the search


@pytest.mark.parametrize("item, song", [
    ({"title": "House EDM Party Mix 2026 | Club & Dance Music", "duration_seconds": 834}, False),
    ({"title": "Titanium", "length": "4:05"}, True),
    ({"title": "Intro", "duration": "0:42"}, False),
    ({"title": "Mix Tape (feat. X)", "duration": "3:30"}, True),     # "mix" in a song's name is fine
    ({"title": "Nonstop Party Megamix"}, False),                       # no length, and it says it's a mix
    ({"title": "Strobe", "duration": "10:37"}, False),                 # too long to mix in a set
    ({"title": "That's What I Like / Hawaii 5 O / Let's Twist Again", "duration": "4:10"}, False),  # a medley
])
def test_only_songs(item, song):
    assert dj_set.is_song(item) is song
    s = dj_set.Set()
    s.add([{**item, "videoId": "v"}])
    assert ("v" in s.pool) is song


@pytest.mark.parametrize("said", ["my likes", "My liked songs", "play my favorites", "likes"])
def test_his_likes_are_a_vibe(said):
    assert dj_set.vibe_of(said) == dj_set.LIKES


def test_his_likes_come_from_the_signed_in_app(monkeypatch):
    import music
    calls = []
    monkeypatch.setattr(dj_set, "_likes", {"at": 0.0, "tracks": []})
    monkeypatch.setattr(music, "_cmd", lambda *a: calls.append(a[0] if len(a) == 1 else (a[0], a[1].get("playlistId"))))
    monkeypatch.setattr(music, "STATE_EVERY_S", 0.0)
    monkeypatch.setattr(music, "state", lambda fresh=False: {"player": {"queue": {"items": [
        {"videoId": "aaaaaaaaaaa", "title": "One", "author": "X", "duration": "3:10"}, {"title": "no id"}]}}})
    got = dj_set.likes()
    assert [t["videoId"] for t in got] == ["aaaaaaaaaaa"] and got[0]["artist"] == "X"
    assert calls == ["mute", ("changeVideo", "LM"), "play", "pause", "unmute"]  # loaded muted, then paused: DJ mode plays
    calls.clear()
    assert dj_set.likes() == got and calls == []  # kept for an hour


def test_a_busy_app_is_asked_again(monkeypatch):
    import httpx
    import music
    tries = []

    def cmd(*a):
        tries.append(a[0])
        if len(tries) == 1:
            raise httpx.HTTPStatusError("429", request=httpx.Request("POST", "http://x"), response=httpx.Response(429))
    monkeypatch.setattr(dj_set, "_likes", {"at": 0.0, "tracks": []})
    monkeypatch.setattr(dj_set.time if hasattr(dj_set, "time") else __import__("time"), "sleep", lambda s: None)
    monkeypatch.setattr(music, "_cmd", cmd)
    monkeypatch.setattr(music, "STATE_EVERY_S", 0.0)
    monkeypatch.setattr(music, "state", lambda fresh=False: {"player": {"queue": {"items": [{"videoId": "aaaaaaaaaaa"}]}}})
    assert dj_set.likes() and tries[:2] == ["mute", "mute"]


def test_without_his_likes_she_uses_what_he_plays(monkeypatch):
    import asyncio
    import music
    monkeypatch.setattr(dj_set, "likes", lambda: (_ for _ in ()).throw(RuntimeError("app off")))
    monkeypatch.setattr(music, "history", lambda days=30: [{"id": "aaaaaaaaaaa", "title": "Butterflight", "artist": "Zacari"}])
    s = dj_set.Set("my likes")
    asyncio.run(s.seed())
    assert list(s.pool) == ["aaaaaaaaaaa"]
