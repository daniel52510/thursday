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


def test_a_yes_to_her_timer_offer_starts_the_steps_timer(monkeypatch, tmp_path):
    import cook
    import timers
    from calendar_tool import TURN
    for name, value in {"_cook": {}, "_loop": None, "_loaded": False, "PATH": str(tmp_path / "cook.json")}.items():
        monkeypatch.setattr(cook, name, value)
    for name, value in {"_timers": [], "_loaded": True, "_loop": None, "PATH": str(tmp_path / "timers.json")}.items():
        monkeypatch.setattr(timers, name, value)
    TURN.set({"user": "owner", "timezone": "America/New_York"})
    cook.cook_start({"title": "Eggs", "steps": ["Boil water.", {"text": "Add the eggs for 7 minutes.", "minutes": 7}, "Peel."]})

    async def no_model(*a, **k):
        raise AssertionError("built a prompt")
    monkeypatch.setattr(agent_stream, "_turn_messages", no_model)
    monkeypatch.setattr(agent_stream, "_is_tara", lambda user: True)

    def say(text, cid=None):
        async def go():
            return [ev async for ev in agent_stream.stream_prompt(text, mode="voice", conversation_id=cid, user=OWNER_USER)]
        evs = asyncio.run(go())
        return next(e["id"] for e in evs if e["type"] == "conversation"), next(e for e in evs if e["type"] == "done")
    cid, _ = say("Next.")
    _, done = say("Yeah.", cid)
    assert done["timing"]["cook_timer"] and done["reply"] == "7 minutes, starting now."
    assert [(t["label"], t["total"]) for t in timers.active()] == [(cook.step_timer_name(), 420)]
    assert cook.step_timer() and not agent_stream._TIMER_OFFER.search(cook.line("repeat", 1))  # no offer while it runs


def test_on_the_ingredients_a_yes_isnt_a_timer(monkeypatch):
    import cook
    monkeypatch.setattr(cook, "current", lambda: {"prep": True, "index": 1, "steps": [{"minutes": 0}, {"minutes": 7}]})
    monkeypatch.setattr(cook, "start_step_timer", lambda: (_ for _ in ()).throw(AssertionError("timer on the list")))
    monkeypatch.setattr(cook, "wants", lambda *a: None)
    monkeypatch.setattr(agent_stream, "recent_replies", lambda cid, n: ["Want me to start an egg timer for 7 minutes?"])

    async def model(*a, **k):
        raise RuntimeError("went to the model")
    monkeypatch.setattr(agent_stream, "_turn_messages", model)

    async def go():
        return [ev async for ev in agent_stream.stream_prompt("Yes.", mode="voice", user=OWNER_USER)]
    with pytest.raises(RuntimeError, match="went to the model"):
        asyncio.run(go())


def test_she_cant_say_she_adjusted_his_recipe_unless_cook_adjust_worked():
    claim = "I adjusted step 3 to 27 minutes for your roast."
    assert agent_stream._false_claim(claim, acted=True, unproven=True) == agent_stream.ADJUST_NUDGE
    assert agent_stream._false_claim("Step 3 is now 27 minutes.", acted=False, unproven=True) == agent_stream.ADJUST_NUDGE
    assert not agent_stream._false_claim(claim, acted=True, unproven=False)  # it worked
    assert not agent_stream._false_claim("Sear it for 4 minutes a side.", acted=True, unproven=True)
    assert "cook_adjust" in agent_stream._REMEMBERED_TOOLS


# ---------- "Cook mode" (2026-12-25): no dish -> the found recipe or one question; his answer, or a yes, opens it ----------
OWNER_USER = {"id": "owner", "display_name": "Daniel", "role": "admin", "username": "daniel"}


@pytest.fixture
def kitchen(monkeypatch, tmp_path):
    import cook
    import time
    for name, value in {"_cook": {}, "_loop": None, "_loaded": False, "PATH": str(tmp_path / "cook.json"), "_found": {}}.items():
        monkeypatch.setattr(cook, name, value)
    monkeypatch.setattr(agent_stream, "_is_tara", lambda user: True)
    started = []
    recipe = {"title": "Prime Rib", "source": "Example", "url": "https://example.com/rib", "steps": [{"text": "Season."}, {"text": "Roast."}],
              "ingredients": [], "total_minutes": 0, "servings": ""}

    def web(what):
        started.append(what)
        return recipe
    monkeypatch.setattr(cook, "_web_recipe", web)
    return {"started": started, "found": lambda: cook._found.update(recipe=recipe, others=[], dish="prime rib", seen=set(),
                                                                       at=time.monotonic())}


def _turn(said, mode="voice", cid=None):
    async def go():
        return [ev async for ev in agent_stream.stream_prompt(said, mode=mode, user=OWNER_USER, conversation_id=cid)]
    evs = asyncio.run(go())
    return evs, next(e["id"] for e in evs if e["type"] == "conversation")


@pytest.mark.parametrize("mode", ["voice", "chat"])
def test_cook_mode_then_a_dish_opens_cook_mode(ollama, kitchen, mode):
    import cook
    evs, cid = _turn("Cook mode.", mode)
    done = next(e for e in evs if e["type"] == "done")
    assert done["reply"] == agent_stream.COOK_WHAT and done["timing"]["cook_ask"] and not cook.current()
    evs, _ = _turn("Prime rib.", mode, cid)
    assert any(e["type"] == "tool" and e["name"] == "cook_start" and e["args"] == {"recipe": "Prime rib"} for e in evs)
    assert kitchen["started"] == ["Prime rib"] and cook.current()


def test_cook_mode_right_after_a_found_recipe_opens_that_one(ollama, kitchen):
    import cook
    kitchen["found"]()
    evs, _ = _turn("Cook mode")
    assert any(e["type"] == "tool" and e["args"] == {"recipe": "found"} for e in evs) and cook.current()
    assert not any(e["type"] == "done" and e["reply"] == agent_stream.COOK_WHAT for e in evs)


def test_a_yes_to_the_found_recipe_opens_it_without_saved(ollama, kitchen, monkeypatch):
    import cook
    monkeypatch.setattr(agent_stream, "_offered_recipe", lambda db, cid: True)
    kitchen["found"]()
    evs, _ = _turn("Yes, let's do it.")
    assert any(e["type"] == "tool" and e["name"] == "cook_start" and e["args"] == {"recipe": "found"} for e in evs)
    assert cook.current()


@pytest.mark.parametrize("said", ["Stop cook mode.", "What is cook mode?"])
def test_stopping_or_asking_about_cook_mode_starts_nothing(ollama, kitchen, said):
    import cook
    evs, _ = _turn(said)
    assert not any(e["type"] == "tool" and e["name"].startswith("cook") for e in evs) and not cook.current()
    assert not agent_stream._COOK_ASK.search(said)


# ---------- Her own version (2026-12-26): no page could be read, she offered to write it, he said yes ----------
def _offered_own_version(cid, monkeypatch, found_too=False):
    import cook
    import time
    db = agent_stream.initalize_db()
    db.log_message(role="assistant", content="TOOL_RESULT:recipe_find", tool_name="recipe_find", tool_args={"recipe": "prime rib"},
                   tool_result={"ok": False, "tool_name": "recipe_find", "data": {"can_offer_own_version": True}, "error": "none read"},
                   conversation_id=cid)
    db.log_message(role="assistant", content="None of the pages would load. Want me to write my own version?", conversation_id=cid)
    monkeypatch.setattr(cook, "_unread", {"dish": "prime rib", "at": time.monotonic(), "turn": "earlier"})
    if found_too:  # an older find still in memory must not be cooked instead
        cook._found.update(recipe={"title": "Old Chili", "source": "Example"}, others=[], dish="chili", seen=set(), at=time.monotonic())


@pytest.mark.parametrize("said", ["Yes.", "Yeah, write your own.", "Sure, make one up"])
def test_a_yes_to_her_own_version_holds_her_until_she_writes_it(ollama, kitchen, monkeypatch, said):
    _, cid = _turn("Hey.")
    _offered_own_version(cid, monkeypatch, found_too=True)
    assert agent_stream._cook_intent(agent_stream.initalize_db(), cid, said) == ("own", {})


def test_her_own_version_offer_isnt_taken_for_a_found_recipe(ollama, kitchen, monkeypatch):
    sent = []
    real = ollama["t"]

    def spy(request):
        sent.append(request.content.decode())
        return real.handle_request(request)
    ollama["t"] = httpx.MockTransport(spy)
    _, cid = _turn("Hey.")
    _offered_own_version(cid, monkeypatch, found_too=True)
    evs, _ = _turn("Yes.", cid=cid)
    assert not any(e["type"] == "tool" and e["name"] == "cook_start" for e in evs)  # nothing found is cooked for her
    assert kitchen["started"] == []
    assert any("He said yes to your own version" in body and "`own` true" in body for body in sent)  # her round is held
