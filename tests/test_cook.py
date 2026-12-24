"""Cook mode (cook.py): a recipe as steps she walks him through, with "next", "back" and the step's timer."""
import pytest

import cook
from calendar_tool import TURN

STEPS = [{"text": "Boil salted water.", "needs": "", "minutes": 0},
         {"text": "Toast the pepper in a dry pan.", "needs": "2 tsp black pepper, coarse", "minutes": 1},
         {"text": "Cook the spaghetti.", "needs": "200 g spaghetti", "minutes": 9}]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.setattr(cook, "_cook", {})
    monkeypatch.setattr(cook, "_loop", None)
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
