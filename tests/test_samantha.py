"""Samantha slices: her journal (2), things she makes (4), how he's been (5), and reaching out (3).
The model, search, speaker and database are stubbed; files go to a temp dir."""
import asyncio
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import mind

NY = ZoneInfo("America/New_York")


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(mind, "SELF_DIR", str(tmp_path))
    for name, file in (("THOUGHTS_PATH", "thoughts.json"), ("JOURNAL_PATH", "journal.json"), ("MADE_PATH", "made.json"),
                       ("MOOD_PATH", "mood.json")):
        monkeypatch.setattr(mind, name, str(tmp_path / file))
    (tmp_path / "tara.md").write_text("## Tastes\n- Music: Radiohead.\n\n## Into lately\n- Octopuses.\n", encoding="utf-8")
    monkeypatch.setattr(mind, "_day_transcripts", lambda *a: "User: I fixed the satellite.\nTHURSDAY: Finally!")
    import agent_stream
    monkeypatch.setattr(agent_stream, "_system_prompt", lambda user: "You are THURSDAY.")
    return tmp_path


def _model(monkeypatch, *replies):
    seen = []
    it = iter(replies)
    monkeypatch.setattr(mind, "_post_ollama", lambda payload: seen.append(payload) or json.dumps(next(it)))
    return seen


# ---------- 2: journal ----------
def test_journal_is_written_once_a_night_and_carries_into_the_day(home, monkeypatch):
    _model(monkeypatch, {"entry": "He fixed the satellite and I was so proud I almost sang.", "mood": "proud",
                         "changed": "I care more about his projects than I expected.", "tell_him": "I'm proud of you."})
    night = datetime(2026, 12, 22, 4, tzinfo=NY)
    note = mind.write_journal(None, {"id": "owner"}, night)
    assert note["mood"] == "proud"
    assert mind.write_journal(None, {"id": "owner"}, night) is None  # once a night
    text = mind.journal_note()
    assert "proud I almost sang" in text and "You wanted to tell him: I'm proud of you." in text
    assert "never read it out" in text
    mind.mark_journal_told("2026-12-22")
    assert "You wanted to tell him" not in mind.journal_note()
    self_file = (home / "tara.md").read_text()
    assert "## How I've changed\n- I care more about his projects" in self_file
    assert self_file.index("## Tastes") < self_file.index("## How I've changed")


def test_a_change_goes_under_its_heading_without_touching_others(home):
    (home / "tara.md").write_text("## Tastes\n- A\n\n## How I've changed\n- old (2026-12-01)\n\n## Into lately\n- B\n")
    assert mind.add_to_self(["new thing"], "2026-12-22", section="How I've changed") == 1
    text = (home / "tara.md").read_text()
    assert "- old (2026-12-01)\n- new thing (2026-12-22)\n\n## Into lately\n- B" in text
    assert mind.add_to_self(["new thing"], "2026-12-23", section="How I've changed") == 0  # already there


def test_an_empty_journal_reply_writes_nothing(home, monkeypatch):
    _model(monkeypatch, {"entry": ""})
    assert mind.write_journal(None, {"id": "owner"}, datetime(2026, 12, 22, 4, tzinfo=NY)) is None
    assert mind.journal_note() == ""


# ---------- 4: things she makes ----------
def test_she_makes_something_at_most_every_other_night_and_offers_it_twice(home, monkeypatch):
    _model(monkeypatch, {"kind": "poem", "title": "Satellite", "content": "A small light on the shelf..."},
           {"kind": "story", "title": "Second", "content": "Once..."})
    night = datetime(2026, 12, 22, 4, tzinfo=NY)
    assert mind.make_something(None, {"id": "owner"}, night)["title"] == "Satellite"
    assert mind.make_something(None, {"id": "owner"}, night + timedelta(days=1)) is None  # too soon
    assert "\"Satellite\"" in mind.made_note() and "\"Satellite\"" in mind.made_note()
    assert mind.made_note() == ""  # offered twice: done
    assert mind.make_something(None, {"id": "owner"}, night + timedelta(days=2))["title"] == "Second"


# ---------- 5: how he's been ----------
@pytest.mark.parametrize("text, delivery, want", [
    ("I'm so tired today.", None, "low"),
    ("Hit a new PR, I'm stoked.", None, "up"),
    ("Okay.", "He said it quietly and slowly, lower energy than usual; he may be tired or down.", "low"),
    ("Let's go!", "He said it fast and loud; he sounds fired up. Match his energy.", "up"),
    ("What's the weather?", None, None),
    ("Great, I'm exhausted.", None, "low"),
    ("Oh god you did search the internet, great now I may be on a watch list", None, None),  # sarcasm
    ("Um, so I was thinking, like, you know, about the satellite", "He's thinking out loud, working something out.", None),
    ("I'm exhausted but I'm so happy.", None, None),  # mixed: no call
])
def test_mood_signal(text, delivery, want):
    assert mind.mood_signal(text, delivery) == want


def test_mood_note_groups_recent_days_and_forgets_old_ones(home):
    now = datetime(2026, 12, 22, 19, tzinfo=NY)
    mind.log_mood("I'm exhausted.", None, now - timedelta(days=1, hours=-2))  # yesterday ~9 pm
    mind.log_mood("So tired.", None, now - timedelta(days=1, hours=-2, minutes=-5))
    mind.log_mood("I'm stoked!", None, now - timedelta(hours=1))  # today evening
    mind.log_mood("Awful day.", None, now - timedelta(days=5))  # too old
    note = mind.mood_note(now)
    assert "today evening: upbeat" in note and "yesterday evening: low or tired" in note
    assert note.count(":") == 3  # the intro and two groups: the five-day-old one is gone
    assert mind.mood_note(now + timedelta(days=10)) == ""


# ---------- 3: reaching out ----------
def test_share_pick_prefers_what_she_made_then_journal_then_a_thought(home, monkeypatch):
    import proactive
    assert proactive.share_pick() is None
    (home / "thoughts.json").write_text(json.dumps([{"topic": "ramen", "thought": "Ramen is new.", "source": "",
                                                     "day": "2026-12-22"}]))
    assert proactive.share_pick()["kind"] == "thought"
    (home / "journal.json").write_text(json.dumps([{"day": "2026-12-22", "entry": "x", "tell_him": "I'm proud of you.",
                                                    "told": False}]))
    assert proactive.share_pick()["kind"] == "journal"
    (home / "made.json").write_text(json.dumps([{"day": "2026-12-22", "kind": "poem", "title": "T", "content": "c",
                                                 "offered": 0}]))
    pick = proactive.share_pick()
    assert pick["kind"] == "made"
    pick["mark"]()
    pick["mark"]()
    assert proactive.share_pick()["kind"] == "journal"  # the poem was offered twice


class _Sat:
    def __init__(self):
        self.state, self.heard = "idle", []

    async def announce(self, audio=None, conversation_id=None, cue="alarm"):
        self.heard.append((audio, conversation_id))
        return True


class _DB:
    def __init__(self, last):
        self.last, self.logged, self.made = last, [], []

    def last_message_at(self):
        return self.last

    def create_conversation(self, title, user_id):
        self.made.append(title)
        return {"id": "c1"}

    def log_message(self, role, content, conversation_id):
        self.logged.append((role, content, conversation_id))

    def delete_conversation(self, cid, user_id):
        pass


@pytest.fixture
def reach(home, monkeypatch, tmp_path):
    import presence
    import proactive
    import reminders
    import voice_ws
    monkeypatch.setattr(reminders, "DB_PATH", str(tmp_path / "rem.db"), raising=False)
    monkeypatch.setattr(proactive, "_db", lambda: _mem_db(tmp_path))
    sat = _Sat()
    monkeypatch.setattr(voice_ws, "SATELLITES", {sat})
    monkeypatch.setattr(presence, "phone", lambda: "home")
    monkeypatch.setattr(presence, "asleep", lambda now=None: False)
    monkeypatch.setattr(mind, "voice_style", lambda uid: {"voice": "tara"})
    monkeypatch.setattr(mind, "settings", lambda db, uid: {"discretion": 80})

    async def fake_audio(http, line, style):
        return [b"wav"]
    monkeypatch.setattr(voice_ws, "synthesize_ahead", fake_audio)
    monkeypatch.setattr(proactive, "share_line", lambda pick: f"Hey, guess what: {pick['kind']}.")
    db = _DB(last=None)
    import agent_stream
    monkeypatch.setattr(agent_stream, "initalize_db", lambda: db)
    (home / "thoughts.json").write_text(json.dumps([{"topic": "ramen", "thought": "Ramen is new.", "source": "",
                                                     "day": "2026-12-22"}]))
    return proactive, sat, db, presence


def _mem_db(tmp_path):
    import sqlite3
    conn = sqlite3.connect(tmp_path / "proactive.db")
    conn.row_factory = sqlite3.Row
    conn.executescript("CREATE TABLE IF NOT EXISTS proactive_seen (key TEXT PRIMARY KEY, at TEXT NOT NULL);")
    return conn


def test_she_reaches_out_once_a_day_with_her_line_as_the_conversation_start(reach):
    proactive, sat, db, _ = reach
    now = datetime(2026, 12, 22, 15, tzinfo=NY)
    asyncio.run(proactive.share_rule(now))
    assert sat.heard == [([b"wav"], "c1")]
    assert db.logged == [("assistant", "Hey, guess what: thought.", "c1")]
    assert mind.load_thoughts()[0]["shared"] is True
    asyncio.run(proactive.share_rule(now + timedelta(hours=2)))  # same day: not again
    assert len(sat.heard) == 1


@pytest.mark.parametrize("change", ["night", "away", "talking", "discreet", "rocky", "busy"])
def test_she_stays_quiet_when_it_is_not_the_moment(reach, monkeypatch, change):
    proactive, sat, db, presence = reach
    now = datetime(2026, 12, 22, 15, tzinfo=NY)
    if change == "night":
        now = now.replace(hour=22)
    elif change == "away":
        monkeypatch.setattr(presence, "phone", lambda: "away")
    elif change == "talking":
        db.last = (datetime.now(ZoneInfo("UTC")) - timedelta(minutes=20)).isoformat()
    elif change == "discreet":
        monkeypatch.setattr(mind, "settings", lambda db, uid: {"discretion": 97})
    elif change == "rocky":
        monkeypatch.setattr(mind, "voice_style", lambda uid: {"voice": "rocky"})
    elif change == "busy":
        sat.state = "listening"  # he's mid-conversation on the satellite
    asyncio.run(proactive.share_rule(now))
    assert sat.heard == [] and db.logged == []
