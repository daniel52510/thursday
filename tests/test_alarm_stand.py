"""Alarms on his phone's stand: the next ring for the chip and sunrise, and the phone ringing before the satellite."""
from datetime import datetime, timezone

import alarms
import voice_ws


def _alarm(time_, days=(), enabled=True, tz="America/New_York"):
    return {"id": time_, "time": time_, "days": list(days), "enabled": enabled, "timezone": tz}


def test_the_next_ring_is_the_soonest_enabled_one_within_a_day():
    now = datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc)  # 22:00 on the 23rd in New York
    got = alarms.next_ring([_alarm("06:30"), _alarm("05:00", enabled=False), _alarm("23:30")], now)
    assert got == datetime(2026, 12, 24, 4, 30, tzinfo=timezone.utc)  # 23:30 tonight comes before 6:30
    later = datetime(2026, 12, 24, 5, 0, tzinfo=timezone.utc)  # past 23:30: tomorrow's 6:30
    assert alarms.next_ring([_alarm("06:30"), _alarm("23:30")], later) == datetime(2026, 12, 24, 11, 30, tzinfo=timezone.utc)


def test_a_weekday_alarm_skips_the_weekend_and_none_means_no_chip():
    saturday_night = datetime(2026, 12, 27, 3, 0, tzinfo=timezone.utc)  # Sat 22:00 local; Sunday isn't a workday
    assert alarms.next_ring([_alarm("06:30", days=range(5))], saturday_night) is None
    assert alarms.next_ring([], saturday_night) is None


class _Session:
    def __init__(self, user, stand):
        self.user, self._stand = {"id": user}, stand


def test_his_phone_on_its_stand_rings_before_the_satellite(monkeypatch):
    sat, phone, other = object(), _Session("owner", True), _Session("guest", True)
    monkeypatch.setattr(alarms, "SATELLITES", {sat})
    monkeypatch.setattr(voice_ws, "SESSIONS", {phone, other, _Session("owner", False)})
    assert alarms._ring_targets("owner") == [phone]
    monkeypatch.setattr(voice_ws, "SESSIONS", {other})
    assert alarms._ring_targets("owner") == [sat]  # no stand of his: the satellite, as before


class _DB:
    def __init__(self):
        self.updates = []

    def update_alarm(self, alarm_id, **changes):
        self.updates.append(changes)
        return {"id": alarm_id, **changes}


def test_skipping_a_daily_alarm_passes_its_next_ring_only(monkeypatch):
    db = _DB()
    monkeypatch.setattr(alarms, "initalize_db", lambda: db)
    now = datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc)  # 22:00 local
    daily = _alarm("06:30", days=range(7))
    alarms.skip_next(daily, now)
    assert db.updates == [{"last_fired_at": "2026-12-24T11:30:00+00:00"}]  # tomorrow 6:30 counts as done
    daily["last_fired_at"] = db.updates[0]["last_fired_at"]
    assert not alarms.is_due(daily, datetime(2026, 12, 24, 11, 31, tzinfo=timezone.utc))
    assert alarms.next_ring([daily], now) is None  # nothing left within a day: no chip
    assert alarms.is_due(daily, datetime(2026, 12, 25, 11, 31, tzinfo=timezone.utc))  # the day after, as usual


def test_skipping_a_one_off_alarm_turns_it_off(monkeypatch):
    db = _DB()
    monkeypatch.setattr(alarms, "initalize_db", lambda: db)
    alarms.skip_next(_alarm("06:30"), datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc))
    assert db.updates == [{"enabled": False}]


def test_the_phone_backs_up_every_ring_in_the_next_day():
    """The iPhone's backup alarms (AlarmKit): both rings tonight, none disabled, skipped or past a day."""
    now = datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc)  # 22:00 on the 23rd in New York
    skipped = {**_alarm("05:00"), "last_fired_at": "2026-12-24T10:00:00+00:00"}  # he skipped tomorrow's 5:00
    got = alarms.upcoming([_alarm("06:30"), _alarm("23:30"), _alarm("07:00", enabled=False), skipped], now)
    assert [at for _, at in got] == [datetime(2026, 12, 24, 4, 30, tzinfo=timezone.utc),
                                     datetime(2026, 12, 24, 11, 30, tzinfo=timezone.utc)]
    assert alarms.upcoming([_alarm("06:30", days=range(5))], datetime(2026, 12, 27, 3, 0, tzinfo=timezone.utc)) == []
