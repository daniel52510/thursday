"""Cook mode (cook.py): a recipe as steps she walks him through, with "next", "back" and the step's timer."""
import json
import time

import pytest

import cook
import speech_text
import timers
from calendar_tool import TURN

STEPS = [{"text": "Boil salted water.", "needs": "", "minutes": 0},
         {"text": "Toast the pepper in a dry pan.", "needs": "2 tsp black pepper, coarse", "minutes": 1},
         {"text": "Cook the spaghetti.", "needs": "200 g spaghetti", "minutes": 9}]


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(cook, "_cook", {})
    monkeypatch.setattr(cook, "_unread", {})
    monkeypatch.setattr(cook, "_loop", None)
    monkeypatch.setattr(cook, "_loaded", False)
    monkeypatch.setattr(cook, "PATH", str(tmp_path / "cook.json"))
    monkeypatch.setattr(cook.cookbook, "PATH", str(tmp_path / "cookbook.json"))
    monkeypatch.setattr(cook.cookbook, "PHOTOS", str(tmp_path / "cookbook"))
    monkeypatch.setattr(timers, "_timers", [])
    monkeypatch.setattr(timers, "_loaded", True)
    monkeypatch.setattr(timers, "PATH", str(tmp_path / "timers.json"))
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


STOPS = ("Stop cooking.", "stop cook mode", "Cancel cook mode", "cancel the recipe", "Exit cook mode", "Close cook mode.",
         "end cooking mode", "quit cook mode", "Close the recipe", "I'm done cooking", "I\u2019m done with the recipe",
         "Never mind, I'm not cooking.", "forget the recipe", "Okay Thursday, can you stop cook mode please?", "turn off cook mode",
         "turn cook mode off", "Actually, I don't want to cook anymore", "never mind, stop cooking", "I'm not making this tonight")


def web_recipe():
    cook.begin({"title": "Chili", "url": "https://food.example/chili", "source": "food.example", "servings": "4 servings",
                "total_minutes": 60, "ingredients": ["500 g beef", "1 onion"], "steps": STEPS})


def test_he_can_leave_from_any_step_and_from_the_ingredients():
    for start in (lambda: cooking(0), lambda: cooking(1), lambda: cooking(2), web_recipe):
        start()
        for said in STOPS:
            assert cook.wants(said) == ("cook_stop", {}), said
    cooking(1)
    before = cook.place()
    assert cook.cook_stop({}).ok and cook.line("", before) == "Okay, I closed the recipe." and not cook.state()["active"]
    cooking(2)
    before = cook.place()
    assert cook.cook_stop({}).ok and cook.line("", before) == "Enjoy it!"


def test_the_card_hears_what_he_finished_and_how_long_it_took(monkeypatch):
    clock = [1_800_000_000.0]
    monkeypatch.setattr(cook.time, "time", lambda: clock[0])
    web_recipe()
    clock[0] += 30 * 60  # getting the ingredients out isn't cooking
    cook.move("next")
    clock[0] += 60
    cook.move("ingredients")  # a look back at the list doesn't start the count again
    cook.move("next")
    while cook.current()["index"] < len(cook.current()["steps"]) - 1:
        cook.move("next")
    title = cook.current()["title"]
    clock[0] += 71 * 60
    cook.stop()
    assert cook.state() == {"type": "cook", "active": False, "finished": {"title": title, "minutes": 72}}
    clock[0] += cook.ENDING_S
    assert cook.state() == {"type": "cook", "active": False}  # a page opened later has no ending to show


def test_closing_a_recipe_halfway_has_no_ending():
    cooking(0)
    cook.stop()
    assert "finished" not in cook.state()
    cooking(1)
    cook.stop()
    cook.stop()  # nothing open any more
    assert "finished" not in cook.state()


def test_a_bare_stop_on_a_step_isnt_for_the_recipe():
    cooking(1)
    for said in ("Stop", "stop talking", "wait", "Hold on", "cancel", "never mind", "Stop cooking the onions", "When do I stop cooking it?",
                 "Don't stop cooking", "Should I stop cooking?", "stop the timer", "cancel the timer", "I'm done cooking the onions",
                 "I'm not cooking the onions, is that okay?", "close the lid", "end the call", "Is the recipe done cooking?"):
        assert cook.wants(said) is None, said


def test_the_ingredients_answer_yes_stop_and_go_back():
    web_recipe()
    for said in ("Yes", "Yeah.", "yes I am", "Ready", "Okay, ready"):
        assert cook.wants(said, "It's on your screen. Tell me when you're ready.") == ("cook_step", {"move": "next"}), said
    assert cook.wants("Yes", "It serves four. Got everything?") == ("cook_step", {"move": "next"})
    assert cook.wants("Yes", "It serves four. Want me to make it for six?") is None  # a yes to something else
    for said in ("Stop", "go back", "Cancel."):
        assert cook.wants(said) == ("cook_stop", {}), said  # nothing before the list: out
    assert cook.wants("Stop", "This one's from \u2014") == ("cook_step", {"move": "ingredients"})  # she was talking
    cook.cook_step({"move": "next"})
    cook.cook_step({"move": "ingredients"})
    for said in ("Stop", "go back"):
        assert cook.wants(said) == ("cook_step", {"move": "back"}), said  # he's cooking: back to his step
    before = cook.place()
    cook.cook_step({"move": "back"})
    assert cook.line("back", before) == "Back to step 1. Boil salted water." and cook.place() == 0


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


# ---------- the step's timer shows on its button, however it started (cook._step_timers) ----------
def test_a_timer_started_by_voice_is_the_steps():
    for label in ("cooking", "spaghetti", "Cacio e pepe", "the spaghetti", ""):
        cooking(1)
        cook.cook_step({"move": "next"})
        assert cook.state()["timers"] == {}, label
        assert timers.timer_set({"minutes": 9, "label": label}).ok
        assert cook.state()["timers"] == {"2": timers.active()[0]["id"]}, label
        timers._timers.clear()


def test_a_timer_for_something_else_isnt_the_steps():
    cooking(1)
    timers.add(9 * 60, "spaghetti")  # begun before he got to the step
    timers._timers[0]["ends"] -= 60
    cook.cook_step({"move": "next"})
    timers.add(9 * 60, "laundry")  # the same length, not the food
    timers.add(20 * 60, "")  # another length, and no name
    timers.add(25 * 60, "garlic bread")
    assert cook.state()["timers"] == {} and cook.step_timer() is None
    named = cook.step_timer_name()
    timers.add(11 * 60, named)  # "make it eleven": his length, the step's name
    assert timers.find(cook.state()["timers"]["2"])["total"] == 660


def test_a_steps_timer_stays_with_its_step(monkeypatch):
    cooking(0)
    cook.cook_step({"move": "next"})
    assert cook.start_step_timer() and cook.start_step_timer() and len(timers.active()) == 1  # a second tap: still one
    tid = timers.active()[0]["id"]
    assert cook.step_timer()["id"] == tid and cook.cook_step({"move": "repeat"}).data["timer_running"]
    cook.cook_step({"move": "next"})
    assert cook.step_timer() is None and cook.state()["timers"] == {"1": tid}  # the next step's button is its own
    timers.timer_set({"minutes": 9, "label": cook.step_timer_name()})
    cook.cook_step({"move": "back"})  # no page asked in between: it's still the step's he left
    assert set(cook.state()["timers"]) == {"1", "2"} and "Want me to start" not in cook.line("back", 2)
    monkeypatch.setattr(cook, "_cook", {})
    monkeypatch.setattr(cook, "_loaded", False)
    assert cook.state()["timers"]["1"] == tid  # after a restart
    timers.stop(tid)
    assert "1" not in cook.state()["timers"] and "Want me to start" in cook.line("back", 2)
    cooking(0)
    assert cook.state()["timers"] == {} and not cook.start_step_timer()  # another cook; a step without a timer


# ---------- a step changed for him: its minutes and a note, never the site's words (cook_adjust) ----------
ROAST = [{"text": "Rub the roast with salt.", "needs": "", "minutes": 0},
         {"text": "Roast at 500 degrees for 5 minutes per pound.", "needs": "", "minutes": 20},
         {"text": "Leave the oven off for 2 hours.", "needs": "", "minutes": 120}]


def roasting(index=1):
    cook.cook_start({"title": "Prime rib", "steps": ROAST})
    cook._cook["index"] = index


def test_she_changes_a_steps_time_for_him():
    roasting()
    got = cook.cook_adjust({"minutes": 27, "note": "27 min for your 5.49 lb roast"})
    step = cook.state()["steps"][1]
    assert got.ok and got.data["step"] == 2 and got.data["site_minutes"] == 20
    assert step["text"] == ROAST[1]["text"] and step["minutes"] == 27 and step["note"] == "27 min for your 5.49 lb roast"
    assert cook.start_step_timer() and timers.active()[0]["total"] == 27 * 60  # the button's timer is the new one
    timers._timers.clear()
    cook.cook_step({"move": "back"})
    cook.cook_step({"move": "next"})
    said = cook.line("next", 0)
    assert "per pound. 27 min for your 5.49 lb roast. Want me to start" in said and "27 minutes?" in said
    assert "changed for him: 27 min" in cook.note("okay") and cook.cook_step({"move": "repeat"}).data["changed_for_him"]
    assert cook.cook_adjust({"step": 3, "minutes": 100}).data["step"] == 3 and cook.state()["index"] == 1  # another step: he stays here
    assert cook.cook_adjust({"undo": True}).ok and cook.state()["steps"][1] == ROAST[1]
    assert cook.state()["steps"][2]["minutes"] == 100


def test_an_adjustment_that_cant_be_made_says_so():
    assert not cook.cook_adjust({"minutes": 27}).ok  # not cooking
    roasting()
    for args in ({}, {"note": "  "}, {"minutes": -3}, {"minutes": "soon"}, {"minutes": 9999}, {"step": 9, "minutes": 5}):
        got = cook.cook_adjust(args)
        assert not got.ok and "nothing was changed" in got.error, args
    assert cook.state()["steps"] == ROAST
    long = cook.cook_adjust({"note": "word " * 60}).data["note_on_screen"]
    assert len(long) <= cook.MAX_NOTE + 1 and long.endswith("word\u2026")
    cook.begin({"title": "Prime rib", "url": "https://food.example/rib", "source": "food.example", "servings": "4 servings",
                "total_minutes": 60, "ingredients": ["1 rib roast"], "steps": ROAST})
    got = cook.cook_adjust({"minutes": 27})  # on the ingredients: which step?
    assert not got.ok and "step 2 (20 min)" in got.error and "step 3 (120 min)" in got.error
    assert "cook_adjust" in cook.note("adjust it for a 5.49 pound roast") and "step 2 (20 min)" in cook.note("adjust it for a 5.49 pound roast")
    assert "timed steps" not in cook.note("okay")


def test_the_saved_copy_keeps_the_sites_time_and_a_running_timer_is_mentioned():
    roasting()
    cook.start_step_timer()
    got = cook.cook_adjust({"minutes": 27, "note": "27 min for yours"})
    assert got.data["timer_running_minutes"] == 20 and "still running" in got.data["note"]
    assert cook._as_recipe(cook.current())["steps"] == ROAST and cook.state()["steps"][1]["minutes"] == 27


def test_every_cook_tool_is_registered():
    import tools
    for schema in cook.TOOL_SCHEMAS:
        name = schema["function"]["name"]
        assert name in tools.TOOLS and callable(getattr(cook, name)), name


def test_kitchen_amounts_are_said_as_words():
    for text, said in {"Add 1½ cups flour and ½ tsp salt.": "Add 1 and a half cups flour and half a teaspoon salt.",
                       "Use 1/4 teaspoon.": "Use a quarter of a teaspoon.", "1 tbsp. oil": "1 tablespoon oil",
                       "Bake at 350°F/180°C for 35-40 minutes.": "Bake at 350 degrees or 180 degrees Celsius for 35 to 40 minutes.",
                       "He got 3/4 right, 24/7.": "He got 3/4 right, 24/7."}.items():
        assert speech_text.say(text) == said
