"""His saved recipes (cookbook.py): they save themselves when he cooks, and "cook that chili again" opens his copy."""
import json
import os

import pytest

import cook
import cookbook
import recipes
import tools
from calendar_tool import TURN

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 200


def recipe(title="Beef Chili", url="https://www.food.example/chili", ingredients=("500 g ground beef", "1 can chickpeas", "2 onions"), photo=""):
    steps = [{"text": "Fry the onions for 5 minutes.", "needs": "", "minutes": 5}, {"text": "Add the beef.", "needs": "", "minutes": 0},
             {"text": "Simmer it all.", "needs": "", "minutes": 0}]
    recipes.add_needs(steps, list(ingredients))
    return {"title": title, "url": url, "source": url.split("/")[2].removeprefix("www."), "servings": "4 servings", "total_minutes": 45,
            "ingredients": list(ingredients), "photo": photo, "steps": steps, "cut_short": False}


@pytest.fixture(autouse=True)
def fresh(monkeypatch, tmp_path):
    for name in ("_cook", "_found", "_photo", "_unread"):
        monkeypatch.setattr(cook, name, {})
    monkeypatch.setattr(cook, "_loop", None)
    monkeypatch.setattr(cook, "_loaded", False)
    monkeypatch.setattr(cook, "PATH", str(tmp_path / "cook.json"))
    monkeypatch.setattr(cookbook, "PATH", str(tmp_path / "cookbook.json"))
    monkeypatch.setattr(cookbook, "PHOTOS", str(tmp_path / "cookbook"))
    for name in ("_known", "_his_links"):
        monkeypatch.setattr(recipes, name, {})
    monkeypatch.setattr(tools, "web_search", lambda a: pytest.fail("searched the web"))
    monkeypatch.setattr(recipes, "_fetch", lambda *a: pytest.fail("opened a page"))
    monkeypatch.setattr(recipes, "fetch_photo", lambda url: None)
    token = TURN.set({"user": "owner", "timezone": "America/New_York"})
    yield
    TURN.reset(token)


def test_a_recipe_saves_itself_when_he_starts_and_counts_at_the_end():
    cook.begin(recipe())
    assert cookbook.entries() == []  # only looking at the ingredients
    cook.move("next")
    e, = cookbook.entries()
    assert e["title"] == "Beef Chili" and e["cooked"] == 0
    cook.move("next"), cook.move("next"), cook.move("back"), cook.move("next")
    assert cookbook.entries()[0]["cooked"] == 1  # once a cook
    cook.stop()
    cook.begin(cookbook.entries()[0])
    cook.move("goto", 3)
    assert [x["cooked"] for x in cookbook.entries()] == [2]


def test_cooking_it_again_uses_his_copy_and_last_times_servings():
    cook.begin(recipe())
    cook.move("next")
    cook.set_servings(n=8)
    cook.stop()
    assert cookbook.entries()[0]["ingredients"][0] == "500 g ground beef"  # kept as the site wrote it
    assert cookbook.entries()[0]["steps"][1]["needs"] == "500 g ground beef"
    got = cook.cook_start({"recipe": "that chili", "saved": True})
    assert got.ok and got.data["saved"] and got.data["ingredients"][0] == "1000 g ground beef"
    assert "for 8 servings" in got.data["note"] and cook.state()["prep"] and cook.state()["making"] == 8
    assert cook.cook_start({"recipe": "chili", "saved": True, "servings": 4}).ok and cook.state()["making"] == 4
    cook.cook_start({"saved": True})
    assert cook.state()["making"] == 4  # the newest number is the one remembered


def test_which_one_he_means():
    for i, (title, url) in enumerate((("Beef Chili", "https://www.food.example/1"), ("White Chicken Chili", "https://www.food.example/2"),
                                      ("Spaghetti Bolognese", "https://www.bbcgoodfood.com/3"))):
        cookbook.save(recipe(title, url))
        cookbook.update(cookbook.by_url(url)["id"], cooked=True)
    names = lambda said, **k: [e["title"] for e in cookbook.find(said, **k)]
    assert names("that chili") == ["White Chicken Chili", "Beef Chili"]  # the last one first
    assert names("the beef chilli again") == ["Beef Chili"] and names("bolognaise") == ["Spaghetti Bolognese"]
    assert names("the bbc good food spaghetti") == ["Spaghetti Bolognese"]
    assert names("vegetarian chili") == [] and names("lasagna") == [] and names("the one with chickpeas") == []
    assert len(names("the one with chickpeas", loose=True)) == 3 and names("that one again") == []
    assert names("that again", loose=True)[0] == "Spaghetti Bolognese"
    assert names("that good one", loose=True)[0] == "Spaghetti Bolognese" and names("the BBC one", loose=True) == ["Spaghetti Bolognese"]


def test_a_dish_he_saved_needs_no_search_but_another_kind_does(monkeypatch):
    cookbook.save(recipe())
    assert cook.cook_start({"recipe": "chili"}).data["saved"]
    searched = []
    monkeypatch.setattr(tools, "web_search", lambda a: searched.append(a) or tools.ToolResult(ok=False, tool_name="web_search", error="no_results"))
    assert not cook.cook_start({"recipe": "vegetarian chili"}).ok and searched
    monkeypatch.setattr(recipes, "search", lambda dish, skip=(): [recipe("Quick Chili", "https://other.example/q")])
    found = cook.recipe_find({"recipe": "chili"})  # asked to find one: the web, and a word about his own
    assert found.data["title"] == "Quick Chili" and found.data["he_saved_before"] == ["Beef Chili"] and "he_saved_before" in found.data["note"]


def test_nothing_saved_says_so_and_makes_nothing_up():
    got = cook.cook_start({"recipe": "chili", "saved": True, "steps": ["Boil.", "Eat."]})
    assert not got.ok and "no saved recipes yet" in got.error and cook.current() is None
    cookbook.save(recipe("Pancakes", "https://www.food.example/p"))
    assert "Pancakes" in cook.cook_start({"recipe": "chili", "saved": True}).error


def test_one_she_wrote_with_him_is_saved_too():
    cook.cook_start({"title": "Dad's Eggs", "steps": ["Boil water.", "Add the eggs.", "Peel."]})
    assert cookbook.entries() == []
    cook.move("next")
    cook.stop()
    got = cook.cook_start({"recipe": "dad's eggs", "saved": True})
    assert got.ok and not cook.state()["prep"] and cook.state()["steps"][0]["text"] == "Boil water." and got.data["step"] == 1
    cook.stop()
    cook.cook_start({"steps": ["Boil.", "Eat."]})  # no name, nothing to find it by
    cook.move("next")
    assert len(cookbook.entries()) == 1 and not cook.recipes_saved({"action": "save"}).ok


def test_her_tool_saves_lists_and_removes():
    cook._found.update(recipe=recipe(), others=[], dish="chili", seen=set(), at=0)
    assert cook.recipes_saved({"action": "save"}).data["saved"] == "Beef Chili"
    cookbook.save(recipe("White Chili", "https://www.food.example/2"))
    listed = cook.recipes_saved({"action": "list"})
    assert listed.data["count"] == 2 and "last" in listed.data["recipes"][0]
    vague = cook.recipes_saved({"action": "remove", "recipe": "the chili"})
    assert not vague.ok and "ask which" in vague.error and len(cookbook.entries()) == 2
    assert not cook.recipes_saved({"action": "remove", "recipe": ""}).ok
    assert cook.recipes_saved({"action": "remove", "recipe": "white chili"}).data == {"removed": "White Chili"}
    assert [e["title"] for e in cookbook.entries()] == ["Beef Chili"]


def test_the_photo_is_kept_and_goes_with_the_recipe(monkeypatch):
    monkeypatch.setattr(recipes, "fetch_photo", lambda url: (JPEG, "image/jpeg"))
    cook.begin(recipe(photo="https://www.food.example/c.jpg"))
    assert cook.photo()[0] == JPEG
    cook.move("next")
    rid = cook._cook["saved"]
    monkeypatch.setattr(recipes, "fetch_photo", lambda url: None)  # the site is gone
    monkeypatch.setattr(cook, "_photo", {})
    assert cookbook.photo(rid) == (JPEG, "image/jpeg") and cook.photo()[0] == JPEG
    assert cookbook.listing()[0]["photo"] == f"/api/cookbook/{rid}/photo" and cookbook.photo("../../etc/passwd") is None
    assert cookbook.remove(rid) and not cookbook.remove(rid) and os.listdir(cookbook.PHOTOS) == []
    cook.move("next"), cook.move("next")  # still cooking it: nothing breaks, and it stays removed
    assert cookbook.entries() == []


def test_a_damaged_file_is_put_aside_never_written_over():
    with open(cookbook.PATH, "w") as f:
        f.write('[{"id": "x", "title')
    assert cookbook.entries() == []
    cookbook.save(recipe())
    assert len(cookbook.entries()) == 1
    with open(cookbook.PATH + ".bad") as f:
        assert f.read().startswith('[{"id": "x"')


def test_the_oldest_goes_when_the_book_is_full(monkeypatch):
    monkeypatch.setattr(cookbook, "MAX_SAVED", 3)
    for i in range(5):
        cookbook.save(recipe(f"Dish {'abcde'[i]}", f"https://www.food.example/{i}"))
    with open(cookbook.PATH) as f:
        assert len(json.load(f)) == 3
    assert cookbook.entries()[0]["title"] == "Dish e"
