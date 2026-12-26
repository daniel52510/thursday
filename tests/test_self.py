"""Her self (brain/self/tara.md) and her own curiosity (mind.wonder), with the model and search stubbed."""
import json

import pytest

import mind
from tools import ToolResult


@pytest.fixture
def self_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(mind, "SELF_DIR", str(tmp_path))
    monkeypatch.setattr(mind, "THOUGHTS_PATH", str(tmp_path / "thoughts.json"))
    (tmp_path / "tara.md").write_text("## Tastes\n- Music: Radiohead.\n", encoding="utf-8")
    return tmp_path


def test_self_note_carries_the_file(self_dir):
    note = mind.self_note("tara")
    assert "Radiohead" in note and note.startswith(mind.SELF_GUIDE)
    assert mind.self_note("nobody") == ""


def test_settled_tastes_are_appended_once(self_dir):
    assert mind.add_to_self(["Favorite pizza: hot honey pepperoni.", "Music: Radiohead."], "2026-12-22") == 1
    assert mind.add_to_self(["Favorite pizza: hot honey pepperoni."], "2026-12-23") == 0  # already there
    text = (self_dir / "tara.md").read_text()
    assert text.count("## Settled since") == 1 and "hot honey pepperoni. (2026-12-22)" in text


def test_wonder_looks_up_what_she_picked_and_keeps_her_take(self_dir, monkeypatch):
    replies = iter([json.dumps({"picks": [{"topic": "octopus dreams", "query": "do octopuses dream"}]}),
                    json.dumps({"thought": "Octopuses flash colors in their sleep. I think that's dreaming.",
                                "source": "https://example.org/octo"})])
    monkeypatch.setattr(mind, "_post_ollama", lambda payload: next(replies))
    monkeypatch.setattr(mind, "_day_transcripts", lambda *a: "")
    searched = []
    import tools
    monkeypatch.setattr(tools, "web_search", lambda args: searched.append(args["query"]) or ToolResult(
        ok=True, tool_name="web_search", data={"results": [{"title": "Octopus sleep", "url": "https://example.org/octo"}]}))
    import agent_stream
    monkeypatch.setattr(agent_stream, "_system_prompt", lambda user: "You are THURSDAY.")
    from datetime import datetime
    new = mind.wonder(None, {"id": "owner"}, datetime(2026, 12, 22, 4))
    assert searched == ["do octopuses dream"]
    assert new[0]["topic"] == "octopus dreams" and new[0]["day"] == "2026-12-22"
    note = mind.thoughts_note(now=datetime(2026, 12, 22, 9))
    assert "Octopuses flash colors" in note and "you can say you read" in note


def test_wonder_skips_what_she_already_looked_into(self_dir, monkeypatch):
    (self_dir / "thoughts.json").write_text(json.dumps([{"topic": "Octopus dreams", "thought": "x", "source": "",
                                                          "day": "2026-12-20"}]))
    monkeypatch.setattr(mind, "_post_ollama", lambda payload: json.dumps(
        {"picks": [{"topic": "octopus dreams", "query": "q"}]}))
    monkeypatch.setattr(mind, "_day_transcripts", lambda *a: "")
    import agent_stream
    monkeypatch.setattr(agent_stream, "_system_prompt", lambda user: "")
    from datetime import datetime
    assert mind.wonder(None, {"id": "owner"}, datetime(2026, 12, 22, 4)) == []
