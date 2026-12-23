"""Recall by meaning (episodic.recall_turn): memories embedded into brain/recall.db, searched when he reaches back.
The embedding model is stubbed with word-count vectors; the memory DB is a temp copy of the real schema."""
import json

import numpy as np
import pytest

import episodic

VOCAB = ["vacuum", "dog", "rice", "stir", "fry", "jupiter", "chopin", "satellite", "dentist", "weather"]


def _fake_embed(texts):
    out = []
    for t in texts:
        v = np.array([t.lower().count(w) for w in VOCAB], dtype=np.float32) + 0.01
        out.append(v / np.linalg.norm(v))
    return out


@pytest.fixture
def mem(tmp_path, monkeypatch):
    from memory import MemoryDB
    db = MemoryDB(str(tmp_path / "m.db"))
    monkeypatch.setattr(episodic, "RECALL_DB", str(tmp_path / "recall.db"))
    monkeypatch.setattr(episodic, "_embed", _fake_embed)
    with db._connect() as c:
        for i, (summary, when) in enumerate([("We looked into robot vacuums for the dog.", "2026-11-01T12:00:00+00:00"),
                                             ("We decided on a chicken stir fry since they found rice.", "2026-11-05T12:00:00+00:00"),
                                             ("I told them a fun fact about Jupiter.", "2026-11-12T12:00:00+00:00")]):
            c.execute("INSERT INTO memories (id, user_id, conversation_id, summary, their_mood, her_feeling, threads_json, "
                      "importance, covered_until, happened_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (f"m{i}", "owner", f"c{i}", summary, "", "", "[]", 2, when, when, when, when))
    return db


def test_memories_are_indexed_once_and_found_by_meaning(mem):
    assert episodic.index_memories(mem) == 3
    assert episodic.index_memories(mem) == 0  # nothing new
    hits = episodic.search_memories(mem, "owner", "remember the robot vacuum thing for the dog?", k=1)
    assert "vacuum" in hits[0][1]["summary"]


def test_recall_rides_only_when_he_reaches_back(mem):
    episodic.index_memories(mem)
    note = episodic.recall_turn(mem, "owner", "What did we make that night with the rice? The stir fry?", None)
    assert "stir fry" in note and "never answer or mention it" in note and "instead of guessing" in note
    assert episodic.recall_turn(mem, "owner", "Make me a stir fry recipe.", None) == ""  # no reach back: no lookup


def test_a_rewritten_memory_is_reindexed_and_its_own_conversation_skipped(mem):
    episodic.index_memories(mem)
    with mem._connect() as c:
        c.execute("UPDATE memories SET summary = 'Jupiter and the dentist.', updated_at = '2026-12-01' WHERE conversation_id = 'c2'")
    assert episodic.index_memories(mem) == 1
    hits = episodic.search_memories(mem, "owner", "the vacuum for the dog", exclude_conversation="c0")
    assert all("vacuum" not in h[1]["summary"] for h in hits)


def test_recall_fails_quietly_when_the_embedder_is_down(mem, monkeypatch):
    episodic.index_memories(mem)
    def boom(texts):
        raise ConnectionError("ollama down")
    monkeypatch.setattr(episodic, "_embed", boom)
    assert episodic.recall_turn(mem, "owner", "remember the vacuum?", None) == ""
