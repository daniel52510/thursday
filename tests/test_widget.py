"""The iPhone's home screen and StandBy widgets: one request (/api/widget), and today's next event (briefing.today)."""
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

import briefing
import server

NY = ZoneInfo("America/New_York")
OWNER = {"id": "owner", "role": "admin", "username": "daniel", "display_name": "Daniel"}
EVENTS = [{"title": "Dentist", "start": "2026-12-24T09:00:00-05:00", "time": "9:00"},
          {"title": "Call mom", "start": "2026-12-24T15:30:00-05:00", "time": "3:30"}]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(briefing, "_today", {"at": 0.0, "data": None})
    monkeypatch.setattr(briefing, "_weather", lambda: {"temps": "38° → 51°", "note": "Rain today"})
    monkeypatch.setattr(briefing, "_events", lambda now: list(EVENTS))


def test_the_next_event_is_the_one_still_ahead():
    assert briefing.today(datetime(2026, 12, 24, 8, 0, tzinfo=NY))["next"]["title"] == "Dentist"
    assert briefing.today(datetime(2026, 12, 24, 10, 0, tzinfo=NY))["next"]["title"] == "Call mom"  # from the cache
    assert briefing.today(datetime(2026, 12, 24, 16, 0, tzinfo=NY))["next"] is None


def test_weather_and_calendar_are_asked_at_most_every_few_minutes(monkeypatch):
    calls = []
    monkeypatch.setattr(briefing, "_events", lambda now: calls.append(now) or [])
    for _ in range(5):
        briefing.today(datetime(2026, 12, 24, 8, 0, tzinfo=NY))
    assert len(calls) == 1
    briefing._today["at"] = time.monotonic() - briefing.FACTS_TTL_S - 1
    briefing.today(datetime(2026, 12, 24, 8, 0, tzinfo=NY))
    assert len(calls) == 2


def test_one_request_has_everything_the_widgets_show(monkeypatch):
    import music
    import timers
    import voice_ws

    class DB:
        def list_alarms(self, uid): return []
    monkeypatch.setattr(server, "initalize_db", lambda: DB())
    monkeypatch.setattr(music, "now_playing", lambda: {"connected": True, "title": "Says", "artist": "Nils Frahm",
                                                       "playing": True, "volume": 40})
    monkeypatch.setattr(timers, "snapshot", lambda: {"type": "timers", "now": 0, "timers": [
        {"id": "a1", "label": "pasta", "ends": 2e9, "total": 600, "done": 0}]})
    monkeypatch.setitem(voice_ws.THOUGHTS, "owner", {"line": "hm", "audio": [], "cid": None, "at": time.monotonic()})
    server.app.dependency_overrides[server.admin_only] = lambda: OWNER
    try:
        out = TestClient(server.app).get("/api/widget").json()
    finally:
        server.app.dependency_overrides.clear()
    assert out["alarm"] is None and out["timers"][0]["label"] == "pasta" and out["thought"] is True
    assert out["music"] == {"connected": True, "title": "Says", "artist": "Nils Frahm", "playing": True}
    assert out["weather"]["note"] == "Rain today" and set(out) == {"alarm", "timers", "music", "weather", "next", "thought"}
