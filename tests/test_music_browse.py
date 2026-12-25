"""Picking music yourself (music.py): search, what each item plays, history, go-tos, pins, picks, 'play my likes'."""
import json
import time

import pytest

import music


class FakeYT:
    def search(self, q, filter=None, limit=20):
        if filter == "artists":
            return [{"resultType": "artist", "browseId": "UCfm", "artist": "Fleetwood Mac", "thumbnails": []}]
        return [{"resultType": "artist", "browseId": "UCfm", "artist": "Fleetwood Mac", "thumbnails": [{"url": "a", "width": 120}]},
                {"resultType": "song", "videoId": "v1", "title": "Dreams", "artists": [{"name": "Fleetwood Mac"}], "duration": "4:14",
                 "thumbnails": [{"url": "s60", "width": 60}, {"url": "s120", "width": 120}]},
                {"resultType": "video", "videoId": "v2", "title": "Rumours live", "artists": [{"name": "Fleetwood Mac"}]},
                {"resultType": "album", "browseId": "MPREb1", "playlistId": "OLAK1", "title": "Rumours", "year": "1977",
                 "artists": [{"name": "Fleetwood Mac"}]},
                {"resultType": "playlist", "browseId": "VLPL9", "title": "This Is Fleetwood Mac", "author": "YouTube Music"},
                {"resultType": "podcast", "browseId": "x", "title": "A podcast"}]

    def get_mood_categories(self):
        return {"Moods & moments": [{"title": "Chill", "params": "p1"}, {"title": "Focus", "params": "p2"},
                                    {"title": "Energize", "params": "p3"}, {"title": "Sleep", "params": "p4"}], "Genres": []}

    def get_mood_playlists(self, params):
        return [{"playlistId": f"{params}-a", "title": f"{params} first", "thumbnails": []},
                {"playlistId": f"{params}-b", "title": f"{params} second", "thumbnails": []}]

    def get_artist(self, browse_id):
        return {"songs": {"browseId": "VLartistsongs"}}

    def get_album(self, browse_id):
        return {"audioPlaylistId": "OLAKalbum"}


@pytest.fixture
def yt(monkeypatch):
    sent = []
    monkeypatch.setattr(music, "_yt", FakeYT())
    monkeypatch.setattr(music, "_cmd", lambda command, data=None: sent.append((command, data)))
    monkeypatch.setattr(music, "HISTORY_PATH", "brain/music_history.jsonl")
    monkeypatch.setattr(music, "PINS_PATH", "brain/music_pins.json")
    monkeypatch.setattr(music, "_mood_cache", {})
    return sent


def test_search_groups_what_he_can_play(yt):
    got = music.search("fleetwood mac")
    assert [s["id"] for s in got["songs"]] == ["v1", "v2"] and got["songs"][0]["art"] == "s120"
    assert got["artists"][0]["title"] == "Fleetwood Mac" and got["albums"][0]["id"] == "OLAK1"
    assert got["playlists"][0]["id"] == "PL9"  # "VL" taken off: a playable playlist id


@pytest.mark.parametrize("kind, id_, want", [("song", "v1", {"videoId": "v1", "playlistId": "RDAMVMv1"}),
                                             ("likes", "LM", {"playlistId": "LM"}),
                                             ("artist", "UCfm", {"playlistId": "artistsongs"}),
                                             ("album", "MPREb1", {"playlistId": "OLAKalbum"}),
                                             ("album", "OLAK1", {"playlistId": "OLAK1"}),
                                             ("playlist", "PL9", {"playlistId": "PL9"})])
def test_each_item_plays_the_right_thing(yt, kind, id_, want):
    music.play_item(kind, id_, "x")
    assert yt == [("changeVideo", want), ("play", None)]


def _played(rows):
    with open("brain/music_history.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def test_recent_and_go_tos_come_from_what_he_played(yt):
    now = time.time()
    _played([{"at": now - 300, "id": "a", "title": "A", "artist": "X"}, {"at": now - 200, "id": "b", "title": "B", "artist": "Y"},
             {"at": now - 100, "id": "a", "title": "A", "artist": "X"}, {"at": now - 40 * 86400, "id": "old", "title": "Old"}])
    assert [r["id"] for r in music.recent()] == ["a", "b"]
    assert [(g["id"], g["subtitle"]) for g in music.go_tos()] == [("a", "X · played 2×")]


def test_a_play_is_logged_once_and_ads_are_not(yt):
    st = {"video": {"id": "v9", "title": "Song", "author": "Artist"}, "player": {"trackState": music.PLAYING}}
    music._last_logged["id"] = None
    music._log_play(st)
    music._log_play(st)  # the same song, read again
    music._log_play({"video": {"id": "ad1"}, "player": {"trackState": music.PLAYING, "adPlaying": True}})
    music._log_play({"video": {"id": "v10"}, "player": {"trackState": 0}})  # paused: not a play
    assert [r["id"] for r in music.history()] == ["v9"]


def test_pins(yt):
    item = {"kind": "playlist", "id": "PL9", "title": "This Is Fleetwood Mac"}
    assert music.pin(item, True)[0]["id"] == "PL9" and len(music.pin(item, True)) == 1
    assert music.pin(item, False) == []


def test_picks_are_the_hours_mood_his_go_to_artist_and_his_likes(yt):
    from datetime import datetime
    from mind import VOICE_TZ
    now = time.time()
    _played([{"at": now - i * 60, "id": f"s{i}", "title": "T", "artist": "Fleetwood Mac"} for i in range(4)])
    evening = datetime(2026, 12, 23, 19, 0, tzinfo=VOICE_TZ).timestamp()
    got = music.picks(evening)
    assert [p["kind"] for p in got] == ["playlist", "artist", "likes"]
    assert got[0]["title"] == "p1 first" and "Evening" in got[0]["why"] and "4 times" in got[1]["why"]


def test_play_my_likes_and_the_usual_by_voice(yt):
    assert music.music_play({"query": "my likes"}).data["playing"] == "your liked songs"
    assert yt[-2] == ("changeVideo", {"playlistId": "LM"})
    assert not music.music_play({"query": "the usual", "kind": "usual"}).ok  # nothing played yet: she asks
    _played([{"at": time.time() - 60, "id": "a", "title": "A"}, {"at": time.time() - 30, "id": "a", "title": "A"}])
    assert music.music_play({"query": "the usual", "kind": "usual"}).ok and yt[-2][1]["videoId"] == "a"


def test_a_mood_asked_for_once_with_one_still_lists_them_all(yt):
    assert len(music.mood_playlists("Chill", 1)) == 1
    assert len(music.mood_playlists("Chill")) == 2  # was cut to the 1 picks asked for (cached)


# ---------- "This iPhone": the Mac's music streamed to his phone (music.phone_stream) ----------
def test_phone_output_mutes_the_mac_and_warns_when_no_phone_listens(yt, monkeypatch):
    monkeypatch.setattr(music, "_taps", {object()})
    monkeypatch.setattr(music, "_phone_listeners", [])
    r = music.music_output({"where": "phone"})
    assert r.ok and music.OUTPUT["where"] == "phone" and "isn't listening" in r.data["warning"]
    monkeypatch.setattr(music, "_phone_listeners", [bytearray()])
    assert "warning" not in music.music_output({"where": "phone"}).data
    assert not music.music_output({"where": "bedroom"}).ok
    music.OUTPUT["where"] = "satellite"


def test_a_stall_then_late_frames_leave_no_lasting_delay():
    # 20 ms ticks of 48 kHz stereo; the tap stalls 1 s (the clock writes silence), then sends the missed second at
    # once. Before 2026-12-25 that second stayed queued for good: every hiccup made the phone a little more late.
    rate, step, tick = 48000, 4, 960
    buf, pacer = bytearray(), music._Pacer("test", rate, 2)
    behind = []
    for t in range(300):
        if t < 100 or t >= 150:
            buf.extend(b"\x01\x00" * 2 * tick * (51 if t == 150 else 1))  # on time, or the stalled 50 ticks late
        chunk = pacer.take(buf, tick)
        assert len(chunk) == tick * step  # the clock's pace never changes: silence fills a stall
        behind.append(len(buf) / (rate * step))
    assert len(buf) % step == 0
    assert max(behind[100:150]) == 0  # the stall itself was silence
    assert max(behind[151:]) <= music.PHONE_LAG_KEEP_S  # caught up at once, and stays caught up
    small = bytearray(b"\x00" * int(0.2 * rate) * step)
    pacer.take(small, tick)
    assert len(small) == (int(0.2 * rate) - tick) * step  # ordinary jitter under PHONE_LAG_MAX_S is kept


def test_tap_frames_go_to_listening_phones_not_the_satellite(monkeypatch):
    import asyncio
    import voice_ws

    class Tap:
        headers = {"x-music-tap-token": "test-token"}

        def __init__(self):
            self.msgs = [{"type": "websocket.receive", "bytes": (b"\x00\x20" * 2400)} for _ in range(3)] + \
                        [{"type": "websocket.disconnect"}]

        async def accept(self):
            pass

        async def send_json(self, m):
            self.mute = m["mute"]

        async def receive(self):
            return self.msgs.pop(0)

    class Sat:
        got = 0

        def send_music(self, frame):
            Sat.got += 1
    phone = bytearray()
    monkeypatch.setattr(music, "TAP_TOKEN", "test-token")
    monkeypatch.setattr(music, "_phone_listeners", [phone])
    monkeypatch.setattr(voice_ws, "SATELLITES", {Sat()})
    music.OUTPUT["where"] = "phone"
    tap = Tap()
    asyncio.run(music.serve_tap(tap))
    music.OUTPUT["where"] = "satellite"
    assert tap.mute is True and len(phone) == 3 * 4800 and Sat.got == 0
