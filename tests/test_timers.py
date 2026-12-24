"""Her own timers (timers.py): set, list, extend, stop, finish, and only for him."""
import pytest

import timers
from calendar_tool import TURN


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(timers, "PATH", str(tmp_path / "timers.json"))
    monkeypatch.setattr(timers, "_timers", [])
    monkeypatch.setattr(timers, "_loaded", False)
    monkeypatch.setattr(timers, "_loop", None)  # nothing to tell in a test
    token = TURN.set({"user": "owner", "timezone": "America/New_York"})
    yield
    TURN.reset(token)


def test_a_timer_is_set_listed_and_kept_across_a_restart():
    got = timers.timer_set({"minutes": 9, "label": "  pasta "})
    assert got.ok and got.data["label"] == "pasta" and got.data["length"] == "9 min"
    listed = timers.timer_list({}).data["timers"]
    assert listed[0]["label"] == "pasta" and listed[0]["left"].startswith(("8 min", "9 min"))
    timers._timers.clear(); timers._loaded = False  # a restart: read back from disk
    assert timers.active()[0]["label"] == "pasta"


def test_one_more_minute_finds_the_timer_by_its_label_and_stop_clears_it():
    timers.timer_set({"minutes": 5, "label": "laundry"})
    timers.timer_set({"minutes": 2, "label": "pasta"})
    before = timers.find("pasta")["ends"]
    assert timers.timer_add({"id_or_label": "pasta", "minutes": 1}).ok
    assert timers.find("pasta")["ends"] == pytest.approx(before + 60)
    assert timers.timer_cancel({"id_or_label": "laundry"}).ok
    assert [t["label"] for t in timers.active()] == ["pasta"]
    assert not timers.timer_cancel({"id_or_label": "eggs"}).ok


def test_a_finished_timer_is_the_one_he_means_and_extending_it_restarts_it(monkeypatch):
    t = timers.add(60, "eggs")
    t["done"] = t["ends"]  # it rang
    assert timers.find("") is t
    timers.extend(t["id"], 60)
    assert not t["done"] and t["total"] == 60


def test_a_finished_timer_leaves_the_stand_after_a_while():
    t = timers.add(60, "tea")
    t["done"] = t["ends"]
    assert timers.active(now=t["ends"] + 10)
    assert timers.active(now=t["ends"] + timers.RING_FOR_S + 1) == []


def test_limits_and_who_can_use_them():
    assert not timers.timer_set({"minutes": 0}).ok
    assert not timers.timer_set({"minutes": 25 * 60}).ok
    token = TURN.set({"user": "guest-1", "timezone": "America/New_York"})
    try:
        assert not timers.timer_set({"minutes": 5}).ok  # his kitchen, his timers
    finally:
        TURN.reset(token)


def test_how_long_is_left_reads_like_speech():
    assert timers.say_left(42) == "42 s"
    assert timers.say_left(90) == "1 min 30 s"
    assert timers.say_left(3 * 3600 + 5 * 60) == "3 h 5 min"
