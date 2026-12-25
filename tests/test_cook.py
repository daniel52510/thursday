"""Cook mode (cook.py): a recipe as steps she walks him through, with "next", "back" and the step's timer."""
import json
import time

import pytest

import cook
import speech_text
from calendar_tool import TURN

STEPS = [{"text": "Boil salted water.", "needs": "", "minutes": 0},
         {"text": "Toast the pepper in a dry pan.", "needs": "2 tsp black pepper, coarse", "minutes": 1},
         {"text": "Cook the spaghetti.", "needs": "200 g spaghetti", "minutes": 9}]


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(cook, "_cook", {})
    monkeypatch.setattr(cook, "_loop", None)
    monkeypatch.setattr(cook, "_loaded", False)
    monkeypatch.setattr(cook, "PATH", str(tmp_path / "cook.json"))
    monkeypatch.setattr(cook.cookbook, "PATH", str(tmp_path / "cookbook.json"))
    monkeypatch.setattr(cook.cookbook, "PHOTOS", str(tmp_path / "cookbook"))
    token = TURN.set({"user": "owner", "timezone": "America/New_York"})
    yield
    TURN.reset(token)


def test_she_starts_it_and_moves_through_the_steps():
    got = cook.cook_start({"title": "Cacio e pepe", "steps": STEPS})
    assert got.ok and got.data["step"] == 1 and got.data["of"] == 3
    nxt = cook.cook_step({"move": "next"})
    assert nxt.data["text"].startswith("Toast") and nxt.data["timer_minutes"] == 1
    assert cook.cook_step({"move": "goto", "step": 3}).data["last_step"]
    assert cook.cook_step({"move": "next"}).data["step"] == 3  # stays on the last step
    assert cook.cook_step({"move": "back"}).data["step"] == 2
    assert "step 2 of 3" in cook.note() and "cook_step" in cook.note()
    assert cook.cook_stop({}).ok and cook.state() == {"type": "cook", "active": False} and cook.note() == ""


def test_steps_are_cleaned_and_a_one_step_recipe_isnt_cook_mode():
    assert not cook.cook_start({"title": "Toast", "steps": ["Toast the bread."]}).ok
    got = cook.cook_start({"title": "  Eggs  ", "steps": ["Boil water.", {"text": "  Eggs in  for 7 min ", "minutes": "7"}, {"text": ""}]})
    assert got.ok and cook.state()["title"] == "Eggs"
    assert cook.state()["steps"][1] == {"text": "Eggs in for 7 min", "needs": "", "minutes": 7.0}
    assert len(cook.state()["steps"]) == 2


def test_only_for_him():
    token = TURN.set({"user": "guest-1", "timezone": "America/New_York"})
    try:
        assert not cook.cook_start({"title": "Pasta", "steps": STEPS}).ok
    finally:
        TURN.reset(token)


# ---------- without the model: "next", "back", "repeat", "step 3" (cook.wants, cook.line) ----------
def cooking(index=0):
    cook.cook_start({"title": "Cacio e pepe", "steps": STEPS})
    cook._cook["index"] = index


def test_plain_moves_skip_the_model():
    cooking(1)
    for said, args in {"Next.": "next", "Okay, next step please": "next", "What\u2019s next?": "next", "I'm done, next": "next",
                       "Can you go to the next one, Thursday?": "next", "Go back.": "back", "Previous step": "back",
                       "back one step": "back", "Repeat that step": "repeat", "repeat": "repeat", "Read this step again": "repeat",
                       "What step are we on?": "repeat"}.items():
        assert cook.wants(said) == ("cook_step", {"move": args}), said
    assert cook.wants("go to step three") == ("cook_step", {"move": "goto", "step": 3})
    assert cook.wants("Step 1") == ("cook_step", {"move": "goto", "step": 1})


def test_anything_more_is_a_normal_turn():
    cooking(1)
    for said in ("Next song", "next track", "I'm back", "I'm ready, back", "Skip", "What's next on my calendar?", "step 9", "Next, but how hot?",
                 "How long?", "Yes", "Go on", "I'm done", "text me back", "Who's next in line?", "", "Okay."):
        assert cook.wants(said) is None, said
    cook.stop()
    assert cook.wants("next") is None  # not cooking


def test_say_that_again_is_the_step_only_when_she_just_said_it():
    cooking(0)
    cook.cook_step({"move": "next"})
    said = cook.line("next", 0)
    assert cook.wants("Say that again?", said)[1] == {"move": "repeat"}
    assert cook.wants("What was that?", said[:20] + " —")[1] == {"move": "repeat"}  # he talked over her
    assert cook.wants("Say that again?", "About two teaspoons.") is None


def test_what_she_says_after_a_move():
    def go(move, step=None):
        before = cook.current()["index"]
        cook.cook_step({"move": move, "step": step})
        return cook.line(move, before)
    cooking(0)
    assert go("next") == "Toast the pepper in a dry pan. Want me to start a toasting timer for 1 minute?"
    assert go("repeat") == "Toast the pepper in a dry pan."
    assert go("next") == "Last step. Cook the spaghetti. Want me to start a cacio e pepe timer for 9 minutes?"
    assert go("next").startswith("That was the last step") and cook.current()["index"] == 2
    assert cook.wants("Okay, I'm done.") == ("cook_stop", {})
    assert go("goto", 2).startswith("Step 2. Toast")
    assert go("back") == "Back to step 1. Boil salted water." and go("back") == "This is the first step. Boil salted water."
    assert (cook._length(75), cook._length(.5), cook._length(120)) == ("an hour and 15 minutes", "30 seconds", "2 hours")


def test_a_restart_keeps_his_place(monkeypatch):
    cooking(0)
    cook.cook_step({"move": "next"})
    kept = cook.state()

    def restart():
        monkeypatch.setattr(cook, "_cook", {})
        monkeypatch.setattr(cook, "_loaded", False)
    restart()
    assert cook.state() == kept and kept["index"] == 1
    cook.stop()
    restart()
    assert not cook.state()["active"]
    for broken in ("{", "[1]", json.dumps({"title": "x", "steps": [], "index": 0, "at": time.time()}),
                   json.dumps({"title": "x", "steps": STEPS, "index": 1, "at": time.time() - cook.COOK_IDLE_S - 1})):
        with open(cook.PATH, "w") as f:
            f.write(broken)
        restart()
        assert not cook.state()["active"], broken


def test_kitchen_amounts_are_said_as_words():
    for text, said in {"Add 1½ cups flour and ½ tsp salt.": "Add 1 and a half cups flour and half a teaspoon salt.",
                       "Use 1/4 teaspoon.": "Use a quarter of a teaspoon.", "1 tbsp. oil": "1 tablespoon oil",
                       "Bake at 350°F/180°C for 35-40 minutes.": "Bake at 350 degrees or 180 degrees Celsius for 35 to 40 minutes.",
                       "He got 3/4 right, 24/7.": "He got 3/4 right, 24/7."}.items():
        assert speech_text.say(text) == said
