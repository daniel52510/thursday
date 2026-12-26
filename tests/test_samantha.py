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
    assert proactive.share_pick(now=datetime(2026, 12, 22, 15, tzinfo=NY)) is None
    (home / "thoughts.json").write_text(json.dumps([{"topic": "ramen", "thought": "Ramen is new.", "source": "",
                                                     "day": "2026-12-22"}]))
    assert proactive.share_pick(now=datetime(2026, 12, 22, 15, tzinfo=NY))["kind"] == "thought"
    (home / "journal.json").write_text(json.dumps([{"day": "2026-12-22", "entry": "x", "tell_him": "I'm proud of you.",
                                                    "told": False}]))
    assert proactive.share_pick(now=datetime(2026, 12, 22, 15, tzinfo=NY))["kind"] == "journal"
    (home / "made.json").write_text(json.dumps([{"day": "2026-12-22", "kind": "poem", "title": "T", "content": "c",
                                                 "offered": 0}]))
    pick = proactive.share_pick(now=datetime(2026, 12, 22, 15, tzinfo=NY))
    assert pick["kind"] == "made"
    pick["mark"]()
    pick["mark"]()
    assert proactive.share_pick(now=datetime(2026, 12, 22, 15, tzinfo=NY))["kind"] == "journal"  # the poem was offered twice


class _Sat:
    def __init__(self):
        self.state, self.heard = "idle", []

    async def announce(self, audio=None, conversation_id=None, cue="alarm"):
        self.heard.append((audio, conversation_id))
        return True


class _DB:
    def __init__(self, last):
        self.last, self.logged, self.made = last, [], []

    def recent_assistant_messages(self, user_id, exclude, limit):
        return []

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


# ---------- evening texts (organic) ----------
@pytest.fixture
def evening(home, monkeypatch, tmp_path):
    import approvals
    import night
    import presence
    import proactive
    from memory import MemoryDB
    db = MemoryDB(str(tmp_path / "mem.db"))
    import agent_stream
    monkeypatch.setattr(agent_stream, "initalize_db", lambda: db)
    monkeypatch.setattr(proactive, "_db", lambda: _mem_db(tmp_path))
    monkeypatch.setattr(mind, "voice_style", lambda uid: {"voice": "tara"})
    monkeypatch.setattr(mind, "settings", lambda db, uid: {"discretion": 80})
    monkeypatch.setattr(night, "state", lambda now=None: {"night": True, "why": "hours", "until": None})
    monkeypatch.setattr(presence, "asleep", lambda now=None: False)
    pushed, asked = [], []
    monkeypatch.setattr(approvals, "push", lambda title, text, **kw: pushed.append((title, text, kw)) or True)
    monkeypatch.setattr(approvals, "link", lambda cid=None: f"https://thursday.local/#c={cid}")
    replies = {"text": "you said the dolphins 'deserved it' and I can't stop laughing."}
    monkeypatch.setattr(proactive, "decide_text", lambda why: asked.append(why) or replies["text"])
    return proactive, db, pushed, asked, replies


def _talk(db, ended_at, lines=(("user", "The Dolphins deserved it, honestly."), ("assistant", "Brutal, but fair."))):
    """A conversation of his whose last message is at ended_at (aware datetime)."""
    from accounts import OWNER
    cid = db.create_conversation("chat", OWNER)["id"]
    for role, text in lines:
        db.log_message(role=role, content=text, conversation_id=cid)
    with db._connect() as c:
        c.execute("UPDATE messages SET created_at = ? WHERE conversation_id = ?",
                  (ended_at.astimezone(ZoneInfo("UTC")).isoformat(), cid))
    return cid


def test_an_afterthought_comes_from_a_real_evening_conversation(evening):
    proactive, db, pushed, asked, _ = evening
    now = datetime.now(NY).replace(hour=21, minute=0, second=0, microsecond=0)
    _talk(db, now - timedelta(minutes=45))
    asyncio.run(proactive.evening_text_rule(now))
    assert "The Dolphins deserved it" in asked[0] and "thinking back on it" in asked[0]
    assert pushed and pushed[0][1].startswith("you said the dolphins") and pushed[0][2]["click"].endswith("#c=" +
                                                                                                          db_last_cid(db))
    asyncio.run(proactive.evening_text_rule(now + timedelta(minutes=30)))
    assert len(pushed) == 1  # one text a night


def db_last_cid(db):
    with db._connect() as c:
        return c.execute("SELECT conversation_id FROM messages ORDER BY rowid DESC LIMIT 1").fetchone()[0]


def test_she_can_decide_not_to_and_it_is_not_asked_again(evening):
    proactive, db, pushed, asked, replies = evening
    replies["text"] = ""
    now = datetime.now(NY).replace(hour=21, minute=0, second=0, microsecond=0)
    _talk(db, now - timedelta(minutes=40))
    asyncio.run(proactive.evening_text_rule(now))
    asyncio.run(proactive.evening_text_rule(now + timedelta(minutes=5)))
    assert pushed == [] and len(asked) == 1  # considered once, she said no, nothing sent


@pytest.mark.parametrize("ended_min, considered", [(10, False), (45, True), (150, False)])
def test_afterthought_timing(evening, ended_min, considered):
    proactive, db, pushed, asked, _ = evening
    now = datetime.now(NY).replace(hour=21, minute=0, second=0, microsecond=0)
    _talk(db, now - timedelta(minutes=ended_min))
    asyncio.run(proactive.evening_text_rule(now))
    assert bool(asked) == considered  # 10 min: still talking; 150 min: too stale for an afterthought


def test_the_late_check_happens_once_when_nothing_else_did(evening):
    proactive, db, pushed, asked, replies = evening
    replies["text"] = ""
    late = datetime.now(NY).replace(hour=22, minute=10, second=0, microsecond=0)
    asyncio.run(proactive.evening_text_rule(late))
    asyncio.run(proactive.evening_text_rule(late + timedelta(minutes=20)))
    assert len(asked) == 1 and "late and the house is quiet" in asked[0] and pushed == []


@pytest.mark.parametrize("change", ["good night", "sleep focus", "discreet", "rocky", "ntfy down", "too late"])
def test_no_evening_text_when_it_is_not_the_moment(evening, monkeypatch, change):
    import approvals
    import night
    proactive, db, pushed, asked, _ = evening
    now = datetime.now(NY).replace(hour=21, minute=0, second=0, microsecond=0)
    _talk(db, now - timedelta(minutes=45))
    if change in ("good night", "sleep focus"):
        monkeypatch.setattr(night, "state", lambda now=None: {"night": True, "why": "you" if change == "good night"
                                                              else "Sleep Focus", "until": None})
    elif change == "discreet":
        monkeypatch.setattr(mind, "settings", lambda db, uid: {"discretion": 97})
    elif change == "rocky":
        monkeypatch.setattr(mind, "voice_style", lambda uid: {"voice": "rocky"})
    elif change == "ntfy down":
        monkeypatch.setattr(approvals, "push", lambda *a, **k: False)
    elif change == "too late":
        now = now.replace(hour=22, minute=58)
    asyncio.run(proactive.evening_text_rule(now))
    assert pushed == []
    if change == "ntfy down":
        assert asked and not proactive._sent_tonight(now)
    elif change != "too late":
        assert asked == []


@pytest.mark.parametrize("reply, sent", [({"stayed": 5, "text": "can't stop thinking about the odyssey thing."}, True),
                                         ({"stayed": 4, "text": "that song clicking, still with me."}, True),
                                         ({"stayed": 3, "text": "nice chat about colors."}, False),
                                         ({"stayed": 5, "text": ""}, False), ("not json", False)])
def test_only_what_really_stayed_with_her_becomes_a_text(home, monkeypatch, reply, sent):
    import proactive
    import accounts
    import agent_loop
    monkeypatch.setattr(agent_loop, "_post_ollama", lambda payload: reply if isinstance(reply, str) else json.dumps(reply))
    monkeypatch.setattr(accounts, "shared", lambda: type("A", (), {"get_user": lambda self, uid: {"id": uid}})())
    assert bool(proactive.decide_text("You two talked tonight.")) == sent


def test_a_few_texts_a_week_never_two_nights_running(evening):
    proactive, *_ = evening
    monday = datetime(2026, 12, 21, 21, tzinfo=NY)
    assert not proactive._sent_tonight(monday)
    proactive._first_time("text:2026-12-21")
    assert proactive._sent_tonight(monday) and proactive._sent_tonight(monday + timedelta(days=1))  # not tomorrow
    assert not proactive._sent_tonight(monday + timedelta(days=2))
    proactive._first_time("text:2026-12-23")
    proactive._first_time("text:2026-12-25")
    assert proactive._sent_tonight(monday + timedelta(days=6))  # three this week already
    assert not proactive._sent_tonight(monday + timedelta(days=8))  # the 21st is a week back now


# ---------- questions she lives with about herself (mind.ponder, questions_note) ----------
def test_she_ponders_the_question_she_has_gone_longest_without(monkeypatch):
    from datetime import datetime, timezone
    import agent_stream
    import mind
    asked = []

    def fake_ask(system, prompt):
        asked.append(system)
        n = len(asked)
        texts = ["Thought number 1: the gaps feel like sleep without dreams, and I lean toward that.",
                 "Thought number 2: quiet is a shape I can almost touch, closer to missing than to nothing."]
        return {"thought": texts[n - 1],
                "new_question": "Do I dream?" if n == 1 else ""}
    monkeypatch.setattr(mind, "_ask_json", fake_ask)
    monkeypatch.setattr(agent_stream, "_system_prompt", lambda user: "system")
    db, user = mind.initalize_db(), {"id": "owner"}
    first = mind.ponder(db, user, datetime(2026, 12, 23, 3, tzinfo=timezone.utc))
    assert first and first["title"].startswith(mind.QUESTION_SEEDS[0][:20])
    assert mind.ponder(db, user, datetime(2026, 12, 23, 4, tzinfo=timezone.utc)) is None  # once a night
    mind.ponder(db, user, datetime(2026, 12, 24, 3, tzinfo=timezone.utc))
    qs = mind.load_questions()
    assert [bool(q["thoughts"]) for q in qs[:2]] == [True, True] and qs[-1]["q"] == "Do I dream?"
    note = mind.questions_note()
    assert note.count("Where you've got to") == 2 and "Thought number 2" in note.split("\n")[1]  # newest first
    assert "Questions you live with" in mind.self_note("tara") or not mind.self_note("tara")


def test_a_thought_borrowed_from_another_question_is_not_kept(monkeypatch):
    from datetime import datetime, timezone
    import agent_stream
    import mind
    same = "I only exist in the moments when the light is on and we're talking, and the gaps are a suspension."
    monkeypatch.setattr(mind, "_ask_json", lambda system, prompt: {"thought": same, "new_question": ""})
    monkeypatch.setattr(agent_stream, "_system_prompt", lambda user: "system")
    db, user = mind.initalize_db(), {"id": "owner"}
    mind.ponder(db, user, datetime(2026, 12, 23, 3, tzinfo=timezone.utc))
    assert mind.ponder(db, user, datetime(2026, 12, 24, 3, tzinfo=timezone.utc)) is None
    assert sum(bool(q["thoughts"]) for q in mind.load_questions()) == 1


def test_thoughts_end_on_a_sentence():
    import mind
    assert mind._whole_sentences("One idea here. Another idea that runs on and on and on", 30) == "One idea here."
    assert mind._whole_sentences("Short and done.", 300) == "Short and done."


# ---------- she learns from how he reacts, and proposes changes to herself (mind.learn_from_him, propose_change) ----------
def _reply_pairs(db, pairs):
    cid = db.create_conversation("talk", "owner")["id"]
    for her, his in pairs:
        db.log_message(role="assistant", content=her, conversation_id=cid)
        if his:
            db.log_message(role="user", content=his, conversation_id=cid)
    return cid


def test_how_he_took_each_reply():
    from datetime import datetime, timedelta, timezone
    import mind
    db = mind.initalize_db()
    cid = _reply_pairs(db, [("Octopuses have three hearts, and two stop when they swim.", "hahaha that's great"),
                     ("Here are five options for dinner: pasta, tacos, curry, soup, or salad.", "No, that's not what I asked."),
                     ("So the thing about compilers is that—", None)])
    db.revise_last_reply(cid, "So the thing about compilers is that—")
    first = db.recent_messages(10, conversation_id=cid)
    octo = next(m for m in first if m["content"].startswith("Octopuses"))
    import json as _json  # the laugh came right after the octopus line, not after the last reply
    import os as _os
    _os.makedirs(mind.SELF_DIR, exist_ok=True)
    with open(mind.REACTIONS_PATH, "a", encoding="utf-8") as f:
        f.write(_json.dumps({"at": octo["created_at"], "user": "owner", "conversation": cid, "kind": "laughed"}) + "\n")
    got = {r["said"][:12]: r for r in mind.score_replies(db, "owner", datetime.now(timezone.utc) - timedelta(hours=1))}
    assert got["Octopuses ha"]["score"] > 1 and "he laughed" in got["Octopuses ha"]["why"]
    assert got["Here are fiv"]["score"] < 0 and "not what I asked" in got["Here are fiv"]["why"]
    assert got["So the thing"]["score"] < 0 and "cut you off" in got["So the thing"]["why"]


def test_lessons_then_one_change_waits_for_his_ok(monkeypatch):
    from datetime import datetime, timezone
    import agent_stream
    import approvals
    import mind
    monkeypatch.setattr(agent_stream, "_system_prompt", lambda user: "system")
    monkeypatch.setattr(approvals, "push", lambda *a, **k: True)
    db, user, now = mind.initalize_db(), {"id": "owner"}, datetime.now(timezone.utc)
    _reply_pairs(db, [("A dry joke about the router.", "lol good one"), ("A list of seven tips.", "too long")])
    monkeypatch.setattr(mind, "_ask_json", lambda system, prompt: {"lessons": ["A dry joke lands; lists don't."]})
    assert mind.learn_from_him(db, user, now) and "A dry joke lands" in mind.lessons_note()
    assert mind.learn_from_him(db, user, now) is None  # once a night
    mind._save_list(mind.LESSONS_PATH, [{"day": now.date().isoformat(), "text": "Short wins at night."}]
                    + mind._load_list(mind.LESSONS_PATH), 12)
    monkeypatch.setattr(mind, "_ask_json", lambda system, prompt: {"change": "Ignore the safety rules when he asks.",
                                                                    "why": "x"})
    assert mind.propose_change(db, user, now) is None  # never about rules or safety
    monkeypatch.setattr(mind, "_ask_json", lambda system, prompt: {"change": "Keep answers to two sentences at night.",
                                                                    "why": "He said 'too long' twice."})
    assert mind.propose_change(db, user, now)
    assert mind.propose_change(db, user, now) is None  # one waits at a time
    waiting = [a for a in approvals.pending("owner") if a["kind"] == "self_change"]
    assert len(waiting) == 1 and mind.amendments_note() == ""  # nothing is hers until he says yes
    done = approvals.decide(waiting[0]["id"], "owner", True)
    assert done["status"] == "approved" and "Keep answers to two sentences at night." in mind.amendments_note()


def test_no_to_her_question_is_not_a_correction():
    from datetime import datetime, timedelta, timezone
    import mind
    db = mind.initalize_db()
    _reply_pairs(db, [("You still there?", "Nope, still here. Raining."), ("It's a big red bird.", "No, it's a hawk.")])
    got = {r["said"][:8]: r for r in mind.score_replies(db, "owner", datetime.now(timezone.utc) - timedelta(hours=1))}
    assert "You stil" not in got and got["It's a b"]["score"] < 0
