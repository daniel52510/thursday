"""Music under her voice (music.talking/settle/duck) and the music player's quick answers (2026-12-24 review)."""
import threading
import time

import pytest

import music


@pytest.fixture
def player(monkeypatch):
    """A fake YouTube Music: its volume, and every command it got."""
    app = {"volume": 70, "playing": True, "sent": []}

    def cmd(command, data=None):
        app["sent"].append((command, data))
        if command == "setVolume":
            app["volume"] = data
    monkeypatch.setattr(music, "_cmd", cmd)
    monkeypatch.setattr(music, "state", lambda fresh=False: {"player": {
        "trackState": music.PLAYING if app["playing"] else 0, "volume": app["volume"]}, "video": {}})
    monkeypatch.setattr(music, "_duck", {"restore": None})
    monkeypatch.setattr(music, "_talking", set())
    monkeypatch.setitem(music.OUTPUT, "where", "mac")
    return app


def turn(who, on):
    if music.talking(who, on):
        music.settle()


def test_down_while_anyone_talks_back_once_nobody_does(player):
    stand, web = object(), object()
    turn(stand, True)
    assert player["volume"] == music.DUCK_VOLUME
    turn(web, True)
    turn(stand, False)
    assert player["volume"] == music.DUCK_VOLUME  # the web page is still mid-turn: it stays down
    turn(web, False)
    assert player["volume"] == 70
    assert [c for c, _ in player["sent"]] == ["setVolume", "setVolume"]  # one down, one up: no flapping


def test_a_false_start_never_leaves_it_down(player, monkeypatch):
    """The turn ended while its duck was still reading the player: the music used to stay at 20 until the next turn."""
    slow = threading.Event()
    real_state = music.state
    def slow_state(fresh=False):
        slow.wait(1)
        return real_state(fresh)
    monkeypatch.setattr(music, "state", slow_state)
    who = object()
    music.talking(who, True)
    down = threading.Thread(target=music.settle)
    down.start()
    time.sleep(0.05)
    music.talking(who, False)
    up = threading.Thread(target=music.settle)
    up.start()
    slow.set()
    down.join(); up.join()
    assert player["volume"] == 70 and music._duck["restore"] is None


def test_pausing_mid_turn_keeps_his_level(player):
    turn("stand", True)
    music.music_control({"action": "pause"})
    player["playing"] = False
    turn("stand", False)
    assert player["volume"] == 70  # "pause the music" used to leave it at 20 for good


def test_turn_it_up_mid_turn_is_the_level_it_comes_back_to(player):
    turn("stand", True)
    r = music.music_control({"action": "volume_up"})
    assert r.ok and player["volume"] == music.DUCK_VOLUME  # she's still talking: stays down
    turn("stand", False)
    assert player["volume"] == 80
    turn("stand", True)
    music.music_control({"action": "set_volume", "level": 40})
    turn("stand", False)
    assert player["volume"] == 40


def test_satellite_and_app_duck_their_own(player, monkeypatch):
    monkeypatch.setitem(music.OUTPUT, "where", "satellite")
    turn("pi", True)
    assert player["sent"] == []
    turn("pi", False)
    monkeypatch.setitem(music.OUTPUT, "where", "phone")
    monkeypatch.setattr(music, "_listeners", {"app": time.monotonic(), "web": 0.0})
    turn("app", True)
    assert player["sent"] == []  # the app lowers its own copy at once; the Mac's volume would reach it seconds late
    turn("app", False)
    music.heard_by(app=False)   # Safari listening too: it can only be ducked at the Mac
    turn("app", True)
    assert player["volume"] == music.DUCK_VOLUME


def test_next_shows_the_next_song_at_once(monkeypatch):
    items = [{"title": f"T{i}", "author": "A", "duration": "4:12", "thumbnails": [], "videoId": f"v{i}"} for i in range(3)]
    st = {"video": {"title": "T0"}, "player": {"trackState": 0, "videoProgress": 99,
                                               "queue": {"selectedItemIndex": 0, "items": items}}}
    monkeypatch.setattr(music, "_state", {"value": st, "at": time.monotonic()})
    music.patch_skip()
    assert st["video"]["title"] == "T1" and st["video"]["durationSeconds"] == 252 and st["player"]["videoProgress"] == 0
    music.patch_skip(index=2)
    assert st["video"]["title"] == "T2" and st["player"]["queue"]["selectedItemIndex"] == 2
    music.patch_skip()  # past the end: the real read will say
    assert st["video"]["title"] == "T2"
