"""The stand's morning card (briefing.py): only in the morning, facts at once, her line when written, read aloud."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import briefing

NY = ZoneInfo("America/New_York")
FACTS = {"weather": {"temps": "38° → 51°", "note": "Rain today"},
         "first": {"time": "2:30", "title": "Dentist", "leave": "2:10"},
         "sleep": {"slept": "7 h 10 m", "readiness": 82}}


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(briefing, "_facts", {"at": 0.0, "data": None})
    monkeypatch.setattr(briefing, "_lines", {})
    monkeypatch.setattr(briefing, "_writing", set())
    monkeypatch.setattr(briefing, "gather", lambda now: dict(FACTS))


def test_only_in_the_morning():
    assert briefing.card(datetime(2026, 12, 24, 14, 0, tzinfo=NY)) == {"show": False}


def test_facts_come_at_once_and_her_line_joins_when_written(monkeypatch):
    started = []
    monkeypatch.setattr(briefing.threading, "Thread", lambda target, args, daemon: type(
        "T", (), {"start": lambda self: started.append(args)})())
    first = briefing.card(datetime(2026, 12, 24, 7, 12, tzinfo=NY))
    assert first["show"] and first["first"]["title"] == "Dentist" and first["line"] == ""
    assert len(started) == 1  # one line a morning, written in the background
    briefing._lines["2026-12-24"] = "Run before the rain? I moved it to 6:45."
    briefing._writing.clear()
    assert briefing.card(datetime(2026, 12, 24, 7, 20, tzinfo=NY))["line"].startswith("Run before")
    assert len(started) == 1


def test_read_aloud_in_plain_sentences():
    said = briefing.spoken({**FACTS, "line": "Take it easy on the stairs."})
    assert said == ("It's 38° to 51° today, rain. Dentist at 2:30, so leave by 2:10. "
                    "You slept 7 hours 10 minutes, readiness 82. Take it easy on the stairs.")
