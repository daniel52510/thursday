"""His day (episodic.today_note): the last hours of conversations open her notes, short, with what's still open;
the general memory list (recall_note) leaves those hours to it."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import episodic

NOW = datetime.now(timezone.utc)


@pytest.fixture
def db(tmp_path):
    from memory import MemoryDB
    db = MemoryDB(str(tmp_path / "m.db"))
    rows = [("He's flying out at 6 a.m.; we worked out when to leave.", ["how the trip goes"], 3, 2),
            ("He talked about a hard week at work and was frustrated.", ["how he's feeling about it"], 3, 1),
            ("We picked a new color for the kitchen.", [], 2, 30),   # last week: not today
            ("He told me about a hike.", [], 3, 50)]
    with db._connect() as c:
        for i, (summary, threads, importance, hours_ago) in enumerate(rows):
            when = (NOW - timedelta(hours=hours_ago)).isoformat()
            c.execute("INSERT INTO memories (id, user_id, conversation_id, summary, their_mood, her_feeling, threads_json, "
                      "importance, covered_until, happened_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"m{i}", "owner", f"c{i}", summary, "", "", json.dumps(threads), importance, when, when, when, when))
    return db


def test_his_day_opens_with_todays_threads(db):
    note = episodic.today_note(db, "new", "owner")
    assert note.startswith("His day so far")
    assert "flying out at 6 a.m." in note and "Still open: how the trip goes." in note and "hard week" in note
    assert "kitchen" not in note and "hike" not in note  # older than today


def test_older_memories_follow_without_repeating_today(db):
    note = episodic.recall_note(db, "new", "owner", skip_recent_h=episodic.TODAY_H)
    assert "kitchen" in note and "hike" in note and "flying out" not in note
    assert "flying out" in episodic.recall_note(db, "new", "owner")  # without the split, as before


def test_a_quiet_day_adds_nothing(tmp_path):
    from memory import MemoryDB
    assert episodic.today_note(MemoryDB(str(tmp_path / "e.db")), None, "owner") == ""
