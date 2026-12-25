"""THURSDAY's episodic memory: what she remembers of past conversations.

Writer: once every conversation has been quiet for IDLE_MIN, a background pass
turns each unsummarised one into a short first-person memory (what mattered,
how they seemed, how it felt to her, what's still open). It only runs while
nobody is talking, so its Ollama call never evicts a live conversation's
prompt cache or delays a turn.

Recall: on a conversation's first turn, the most relevant memories are
phrased into a short note for her system prompt and frozen on the
conversation (see MemoryDB.set_memory_note), so later turns keep a stable prompt.
"""
import asyncio
import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone

from agent_loop import MODEL, OLLAMA_KEEP_ALIVE, OLLAMA_OPTIONS, _post_ollama, initalize_db
from agent_schemas import MemoryNote
from memory import MemoryDB

logger = logging.getLogger("thursday.memory")

IDLE_MIN = float(os.getenv("MEMORY_IDLE_MIN", "10"))   # quiet this long before she writes memories
POLL_S = 120
PER_TICK = 3             # conversations summarised per pass (the backfill trickles in)
TRANSCRIPT_MESSAGES = 40  # the end of a long conversation is what she'd remember
MESSAGE_CHARS = 600
RECALL_COUNT = 4

MEMORY_SYSTEM = """
You are THURSDAY, writing a private memory of a conversation you just had with the person you live with.
Write it the way you'd remember it yourself: what mattered, not a transcript.

Return ONLY JSON:
{"summary": string, "their_mood": string, "her_feeling": string, "open_threads": [string], "importance": integer}

- summary: 1-3 sentences, first person, past tense ("We talked about...", "They told me..."). Keep the specific
  details they'd expect you to remember (names, plans, dates, what they decided) over generalities.
- their_mood: a few words on how they seemed.
- her_feeling: a few words on your own read of the conversation (productive, he needed a push, a good argument...).
- open_threads: only things that will have news later and that they'd be glad you asked about: a decision
  they were weighing, something coming up for them, a problem or worry they were dealing with. Not curiosities
  about what they said, not things you could just look up. At most 2, each under 15 words. Usually empty.
- importance 1-5: 1 = small talk or a quick lookup (weather, a fact), 3 = something personal or a real plan,
  5 = something big in their life.
- A lookup (weather, time, a search) is not a memory by itself; mention it only if it mattered to them.
- Never record passwords, tokens, keys or financial account details.
""".strip()

RECALL_GUIDE = (
    "What you remember from earlier conversations (your own memories, newest first; not facts to recite). "
    "Let them shape how you talk, like someone who knows them. When there's a natural opening, especially early on, "
    "you can bring up one open thread in passing (\"The job offer. Decided yet?\"). At most one per conversation, "
    "and let it go if they're in the middle of something. Never list memories or mention having a record."
)


def _transcript(db: MemoryDB, conversation_id: str) -> str:
    rows = [m for m in db.recent_messages(TRANSCRIPT_MESSAGES * 3, conversation_id=conversation_id)
            if not m["tool_name"] and m["role"] in ("user", "assistant") and m["content"]][-TRANSCRIPT_MESSAGES:]
    lines = []
    for m in rows:
        text = " ".join(m["content"].split())
        if len(text) > MESSAGE_CHARS:
            text = text[:MESSAGE_CHARS] + "..."
        lines.append(f"{'Them' if m['role'] == 'user' else 'You'}: {text}")
    return "\n".join(lines)


def write_memory(db: MemoryDB, conv: dict) -> dict:
    """One Ollama pass: the conversation's transcript -> her memory of it."""
    raw = _post_ollama({
        "model": MODEL,
        "system": MEMORY_SYSTEM,
        "prompt": f"The conversation:\n{_transcript(db, conv['id'])}",
        "format": "json",
        "stream": False,
        "think": False,
        "options": OLLAMA_OPTIONS,
        "keep_alive": OLLAMA_KEEP_ALIVE,
    })
    note = MemoryNote.model_validate(json.loads(raw)).model_dump()
    db.upsert_memory(conv["id"], note, covered_until=conv["last_id"], happened_at=conv["last_at"],
                     user_id=conv["user_id"] or "owner")
    return note


async def run_memory_writer() -> None:
    db = initalize_db()
    while True:
        try:
            for _ in range(PER_TICK):
                idle_before = (datetime.now(timezone.utc) - timedelta(minutes=IDLE_MIN)).isoformat()
                last = db.last_message_at()
                if last and last > idle_before:
                    break  # someone is talking: never compete with a live turn
                todo = db.conversations_to_remember(idle_before, limit=1)
                if not todo:
                    break
                note = await asyncio.to_thread(write_memory, db, todo[0])
                logger.info("remembered conversation %s (importance %s, %d open threads)",
                            todo[0]["id"][:8], note["importance"], len(note["open_threads"]))
        except Exception:
            logger.exception("memory writer pass failed")
        try:  # new and rewritten memories become searchable by meaning (recall_turn); only while nobody talks
            last = db.last_message_at()
            if not last or last <= (datetime.now(timezone.utc) - timedelta(minutes=IDLE_MIN)).isoformat():
                if n := await asyncio.to_thread(index_memories, db):
                    logger.info("indexed %d memories for recall", n)
        except Exception as exc:
            logger.warning("memory indexing skipped (%s)", type(exc).__name__)
        await asyncio.sleep(POLL_S)


# --- recall by meaning -------------------------------------------------------------
# A conversation opened with 4 memories picked by importance and recency, never by what he's talking about: "remember
# the robot vacuum thing?" got 0 of 8 real past conversations right, and she guessed instead ("The Raspberry Pi
# satellite, right?", 2026-12-22). Memories are embedded (Ollama's nomic-embed-text, ~30 ms a query) into
# brain/recall.db, and when he reaches back ("remember", "last time", "you said"...) the closest ones ride on that turn.
EMBED_MODEL = os.getenv("RECALL_EMBED_MODEL", "nomic-embed-text")
RECALL_DB = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "recall.db")
RECALL_TOP = 3
RECALL_MIN_SIM = float(os.getenv("RECALL_MIN_SIM", "0.62"))  # real matches 0.66-0.84, no match tops 0.59 (2026-12-22)
_RECALL_CUE = re.compile(
    r"\b(?:remember|recall|last time|the other (?:day|night|week)|that (?:time|night|day)|back when|a while (?:ago|back)|"
    r"you (?:said|told me|mentioned|recommended|suggested|added|reviewed|warned)|we (?:talked|discussed|decided|looked|"
    r"made|said)|did i (?:tell|mention|say)|what was (?:that|the)|when i (?:said|told you|mentioned|was thinking)|"
    r"(?:last|earlier this) (?:week|month))\b", re.I)


def _recall_db():
    import sqlite3
    conn = sqlite3.connect(RECALL_DB)
    conn.execute("CREATE TABLE IF NOT EXISTS vec (id TEXT PRIMARY KEY, user_id TEXT, conversation_id TEXT, "
                 "updated_at TEXT, v BLOB)")
    return conn


def _embed(texts: list[str]) -> list:
    import httpx
    import numpy as np
    from agent_loop import URL
    r = httpx.post(URL.rsplit("/api/", 1)[0] + "/api/embed", json={"model": EMBED_MODEL, "input": texts,
                                                                    "keep_alive": -1}, timeout=60)
    r.raise_for_status()
    out = []
    for e in r.json()["embeddings"]:
        v = np.asarray(e, dtype=np.float32)
        out.append(v / (np.linalg.norm(v) + 1e-9))
    return out


def _memory_text(m: dict) -> str:
    threads = "; ".join(m.get("open_threads") or [])
    return f"search_document: {m['summary']} {threads}".strip()


def index_memories(db: MemoryDB, batch: int = 32) -> int:
    """Embed the memories that are new or rewritten since they were indexed. Returns how many."""
    with db._connect() as conn:
        rows = conn.execute("SELECT id, user_id, conversation_id, summary, threads_json, updated_at FROM memories").fetchall()
    conn = _recall_db()
    have = dict(conn.execute("SELECT id, updated_at FROM vec").fetchall())
    todo = [dict(r) for r in rows if have.get(str(r["id"])) != r["updated_at"]]
    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        for m in chunk:
            m["open_threads"] = json.loads(m.pop("threads_json") or "[]")
        vecs = _embed([_memory_text(m) for m in chunk])
        conn.executemany("INSERT OR REPLACE INTO vec VALUES (?, ?, ?, ?, ?)",
                         [(str(m["id"]), m["user_id"], m["conversation_id"], m["updated_at"], v.tobytes())
                          for m, v in zip(chunk, vecs)])
        conn.commit()
    conn.close()
    return len(todo)


def search_memories(db: MemoryDB, user_id: str, text: str, exclude_conversation: str | None = None,
                    k: int = RECALL_TOP) -> list[tuple[float, dict]]:
    """The memories closest in meaning to what he said, best first, above RECALL_MIN_SIM."""
    import numpy as np
    conn = _recall_db()
    rows = conn.execute("SELECT id, conversation_id, v FROM vec WHERE user_id = ?", (user_id,)).fetchall()
    conn.close()
    rows = [r for r in rows if r[1] != exclude_conversation]
    if not rows:
        return []
    q = _embed([f"search_query: {text}"])[0]
    sims = np.stack([np.frombuffer(r[2], dtype=np.float32) for r in rows]) @ q
    best = [(float(sims[i]), rows[i][0]) for i in np.argsort(-sims)[:k] if sims[i] >= RECALL_MIN_SIM]
    if not best:
        return []
    with db._connect() as c:
        found = {str(r["id"]): dict(r) for r in c.execute(
            f"SELECT id, summary, happened_at FROM memories WHERE id IN ({','.join('?' * len(best))})",
            [b[1] for b in best]).fetchall()}
    return [(s, found[i]) for s, i in best if i in found]


def recall_turn(db: MemoryDB, user_id: str, text: str, conversation_id: str | None,
                tz: timezone | None = None) -> str:
    """When he reaches back into the past, the memories it most likely means, as a private note for this turn."""
    if not _RECALL_CUE.search(text or ""):
        return ""
    try:
        hits = search_memories(db, user_id, text, conversation_id)
    except Exception as exc:  # the embedding model is out: she answers without, as before
        logger.warning("recall search failed (%s)", type(exc).__name__)
        return ""
    if not hits:
        return ""
    now = datetime.now(tz or timezone.utc)
    lines = "\n".join(f"- {_ago(m['happened_at'], now)}: {m['summary']}" for _, m in hits)
    return ("Private note to yourself, not from him; never answer or mention it: these are your own memories of "
            "earlier conversations that may be what he means. Use them if one fits, in your own words; if none "
            "fits, say you don't remember instead of guessing:\n" + lines)


# --- recap of a long conversation ------------------------------------------------------
# agent_stream keeps the last 10-24 messages of a conversation; what the window lets go of is recapped here, keyed by
# how many messages it covers, so a long talk still knows how it started. Written ahead of time by
# agent_stream._recap_ahead, read on every turn by recap_note (the latest recap that fits).
RECAP_DB = os.path.join(os.getenv("THURSDAY_BRAIN_DIR", "./brain"), "recap.db")


def _recap_conn():
    import sqlite3
    conn = sqlite3.connect(RECAP_DB)
    conn.execute("CREATE TABLE IF NOT EXISTS recap (conversation_id TEXT, covers INTEGER, text TEXT, "
                 "PRIMARY KEY (conversation_id, covers))")
    return conn


def save_recap(conversation_id: str, covers: int, text: str) -> None:
    conn = _recap_conn()
    conn.execute("INSERT OR REPLACE INTO recap VALUES (?, ?, ?)", (conversation_id, covers, text.strip()))
    conn.commit()
    conn.close()


def has_recap(conversation_id: str, covers: int) -> bool:
    conn = _recap_conn()
    row = conn.execute("SELECT 1 FROM recap WHERE conversation_id = ? AND covers = ?", (conversation_id, covers)).fetchone()
    conn.close()
    return bool(row)


def latest_recap(conversation_id: str, covers: int) -> tuple[int, str]:
    """(how many messages it covers, its text) for the newest recap covering fewer than `covers`; (0, '') if none."""
    conn = _recap_conn()
    row = conn.execute("SELECT covers, text FROM recap WHERE conversation_id = ? AND covers < ? ORDER BY covers DESC "
                       "LIMIT 1", (conversation_id, covers)).fetchone()
    conn.close()
    return (row[0], row[1]) if row else (0, "")


def recap_note(conversation_id: str, dropped: int) -> str:
    """The recap of the messages the window no longer shows: the newest one covering at most `dropped` of them."""
    try:
        conn = _recap_conn()
        row = conn.execute("SELECT covers, text FROM recap WHERE conversation_id = ? AND covers <= ? ORDER BY covers DESC "
                           "LIMIT 1", (conversation_id, dropped)).fetchone()
        conn.close()
    except Exception:
        return ""
    if not row:
        return ""
    return ("Earlier in this conversation (before the messages below), as you remember it. Keep these details; "
            f"don't repeat them back unless they come up:\n{row[1]}")


def _ago(when: str, now: datetime) -> str:
    then = datetime.fromisoformat(when)
    days = (now.date() - then.astimezone(now.tzinfo).date()).days
    if days <= 0:
        hours = (now - then).total_seconds() / 3600
        return "earlier today" if hours >= 2 else "a little while ago"
    if days == 1:
        return "yesterday"
    if days < 14:
        return f"{days} days ago"
    if days < 60:
        return f"{days // 7} weeks ago"
    return f"{days // 30} months ago"


def _lower_first(text: str) -> str:
    text = text.strip().rstrip(".")
    return text[:1].lower() + text[1:]


def _score(m: dict, now: datetime) -> float:
    age_days = (now - datetime.fromisoformat(m["happened_at"])).total_seconds() / 86400
    recency = 3 if age_days < 1 else 2 if age_days < 3 else 1 if age_days < 10 else 0
    return m["importance"] + recency + (1.5 if m["open_threads"] else 0)


# His day (2026-12-24): "Good night, buddy." three hours before a 6 a.m. flight got "Night! Catch you tomorrow.":
# the flight was in her memories, one line among ~10k characters of notes. The last TODAY_H hours of conversations
# now open her notes on their own, short, with what's still open; the older ones follow as before.
TODAY_H = 18
TODAY_GUIDE = (
    "His day so far (your own memories of the last few hours; for him it's still the same day). This is what's "
    "going on in his life right now. Plans in it are plans: whether they've happened yet (the flight left, the "
    "meeting went well), you don't know until he tells you, so ask instead of assuming (\"How was the flight?\" "
    "before he'd flown, 2026-12-24). Let it show the way it would with someone who cares: when he greets you, heads "
    "out, says good night, or says something that touches it (the trip, the talk, the person), connect it, in your "
    "own words. One thing at a time; never list it back to him.")


def today_note(db: MemoryDB, conversation_id: str | None, user_id: str, tz: timezone | None = None) -> str:
    now = datetime.now(tz or timezone.utc)
    recent = [m for m in db.recent_memories(conversation_id, user_id=user_id, limit=20)
              if (now - datetime.fromisoformat(m["happened_at"])).total_seconds() < TODAY_H * 3600]
    if not recent:
        return ""
    lines = []
    for m in recent[:6]:  # newest first
        line = f"- {_ago(m['happened_at'], now)}: {m['summary']}"
        if m["open_threads"]:
            line += " Still open: " + "; ".join(t.rstrip(".") for t in m["open_threads"]) + "."
        lines.append(line)
    return TODAY_GUIDE + "\n" + "\n".join(lines)


def recall_note(db: MemoryDB, conversation_id: str | None, user_id: str, tz: timezone | None = None,
                skip_recent_h: float = 0) -> str:
    """The memories (of this user's other conversations) worth carrying into this one, phrased for her prompt.
    skip_recent_h: the last hours are in today_note already."""
    now = datetime.now(tz or timezone.utc)
    memories = [m for m in db.recent_memories(conversation_id, user_id=user_id) if m["importance"] >= 2
                and (now - datetime.fromisoformat(m["happened_at"])).total_seconds() >= skip_recent_h * 3600]
    if not memories:
        return ""
    picked = sorted(memories, key=lambda m: _score(m, now), reverse=True)[:RECALL_COUNT]
    picked.sort(key=lambda m: m["happened_at"], reverse=True)
    lines = []
    for m in picked:
        line = f"- {_ago(m['happened_at'], now)}: {m['summary']}"
        if m["their_mood"]:
            line += f" They seemed {_lower_first(m['their_mood'])}."
        if m["her_feeling"]:
            line += f" Your read: {_lower_first(m['her_feeling'])}."
        if m["open_threads"]:
            line += " Still open: " + "; ".join(t.rstrip(".") for t in m["open_threads"]) + "."
        lines.append(line)
    return RECALL_GUIDE + "\n" + "\n".join(lines)
