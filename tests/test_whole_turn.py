"""One whole turn through agent_stream._stream_prompt against a fake Ollama: message building, the reply, logging and
the background steps after it. Unit tests stub the pieces; a name moved out of this function (2026-12-23: `mine`,
into _turn_messages) broke every reply's end and none of them saw it."""
import asyncio
import json

import httpx
import pytest

import agent_stream


def _fake_ollama(reply: str):
    def handle(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        if request.url.path.endswith("/api/embed") or request.url.path.endswith("/api/embeddings"):
            return httpx.Response(200, json={"embeddings": [[0.0] * 8], "embedding": [0.0] * 8})
        if body.get("stream"):
            lines = [json.dumps({"message": {"role": "assistant", "content": w}, "done": False}) for w in reply.split(" ")]
            lines = [lines[0]] + [ln.replace('"content": "', '"content": " ') for ln in lines[1:]]
            lines.append(json.dumps({"message": {"role": "assistant", "content": ""}, "done": True,
                                     "prompt_eval_count": 10, "eval_count": 5}))
            return httpx.Response(200, content="\n".join(lines).encode())
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "{}"}, "done": True})
    return httpx.MockTransport(handle)


@pytest.fixture
def ollama(monkeypatch):
    import accounts
    monkeypatch.setattr(accounts, "_shared", None)  # its tables live in this test's own folder
    transport = {"t": _fake_ollama("Honestly? I think that's a great plan.")}
    real = httpx.AsyncClient

    class Client(real):
        def __init__(self, *a, **k):
            k["transport"] = transport["t"]
            super().__init__(*a, **k)
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    return transport


@pytest.mark.parametrize("mode", ["voice", "chat"])
def test_a_whole_turn_replies_and_is_logged(ollama, mode):
    async def go():
        return [ev async for ev in agent_stream.stream_prompt("I'm thinking of going for a run.", mode=mode,
                                                              user={"id": "owner", "display_name": "Daniel",
                                                                    "role": "admin", "username": "daniel"})]
    evs = asyncio.run(go())
    done = next(e for e in evs if e["type"] == "done")
    assert "great plan" in done["reply"], evs
    cid = next(e["id"] for e in evs if e["type"] == "conversation")
    said = [m["content"] for m in agent_stream.initalize_db().recent_messages(10, conversation_id=cid)]
    assert any("going for a run" in m for m in said) and any("great plan" in m for m in said)


# ---------- he changed her mind: saved as a stance with the view it replaced (agent_stream._capture_change) ----------
@pytest.mark.parametrize("reply, moved", [("That's a heavy point, and honestly it moves me.", True),
                                          ("Okay, you got me there. Parks and Rec on top.", True),
                                          ("Fair point on the group chats, but feeds are still worse.", True),  # asks; model decides
                                          ("No, I still think it's the greatest thing we did.", False)])
def test_a_concession_asks_whether_her_view_changed(reply, moved):
    assert agent_stream.moved_by_him("Smallpox saved hundreds of millions of lives.", ["Moon landing, easily."], reply) is moved
    assert not agent_stream.moved_by_him("Smallpox saved millions.", [], reply)  # nothing of hers to change


def test_a_change_of_mind_keeps_the_old_view(ollama, monkeypatch):
    answer = {"topic": "Greatest achievement", "before": "The moon landing is the greatest.",
              "now": "Smallpox eradication is the greatest.", "moved_by": "It saved hundreds of millions of lives."}

    def handle(request):
        return httpx.Response(200, json={"message": {"role": "assistant", "content": json.dumps(answer)}, "done": True})
    ollama["t"] = httpx.MockTransport(handle)
    monkeypatch.setattr(agent_stream, "RECAP_QUIET_S", 0)
    db = agent_stream.initalize_db()
    cid = db.create_conversation("c", "owner")["id"]
    user = {"id": "owner", "display_name": "Daniel", "role": "admin", "username": "daniel"}
    asyncio.run(agent_stream._capture_change(cid, user, "chat", agent_stream.client_context({}),
                                             "Moon landing, easily.", "Smallpox saved millions.", "That moves me."))
    stance = next(s for s in db.list_stances("owner") if s["topic"] == "Greatest achievement")
    assert stance["position"] == answer["now"] and stance["changed_from"] == answer["before"]
    assert "hundreds of millions" in stance["reasoning"]


@pytest.mark.parametrize("mode", ["voice", "chat"])
def test_next_while_cooking_never_asks_the_model(ollama, monkeypatch, tmp_path, mode):
    import cook
    from calendar_tool import TURN
    for name, value in {"_cook": {}, "_loop": None, "_loaded": False, "PATH": str(tmp_path / "cook.json")}.items():
        monkeypatch.setattr(cook, name, value)
    TURN.set({"user": "owner", "timezone": "America/New_York"})
    cook.cook_start({"title": "Eggs", "steps": ["Boil water.", {"text": "Add the eggs for 7 minutes.", "minutes": 7}, "Peel."]})

    async def no_model(*a, **k):
        raise AssertionError("built a prompt")
    monkeypatch.setattr(agent_stream, "_turn_messages", no_model)
    monkeypatch.setattr(agent_stream, "_is_tara", lambda user: True)  # Tara: her line is saved as said (Rocky's in his speech)

    async def go():
        return [ev async for ev in agent_stream.stream_prompt("Next.", mode=mode, user={
            "id": "owner", "display_name": "Daniel", "role": "admin", "username": "daniel"})]
    evs = asyncio.run(go())
    done = next(e for e in evs if e["type"] == "done")
    assert done["timing"]["cook_quick"] and done["reply"] == "Add the eggs for 7 minutes. Want me to start an egg timer for 7 minutes?"
    assert any(e.get("exact") for e in evs if e["type"] == "delta") and cook.state()["index"] == 1
    cid = next(e["id"] for e in evs if e["type"] == "conversation")
    assert agent_stream.recent_replies(cid, 1)[0].startswith("Add the eggs")
