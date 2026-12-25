"""Recipes from the web (recipes.py, cook.py): the site's own steps, amounts and times, from a link or a search."""
import json
import time

import pytest

import cook
import missions
import recipes
import tools
from calendar_tool import TURN

CARD = {"@context": "https://schema.org", "@graph": [{"@type": "WebPage"}, {
    "@type": ["Recipe", "NewsArticle"], "name": "The Best Easy Butter Chicken Recipe", "recipeYield": ["4", "4 servings"],
    "prepTime": "PT15M", "cookTime": "PT1H5M",
    "recipeIngredient": ["800 g chicken thighs, diced", "0.33333334326744 cup plain yogurt", "2 tbsp olive oil",
                         "1 cup chicken stock", "1 red bell pepper", "2 tbsp half &amp; half"],
    "recipeInstructions": [
        {"@type": "HowToSection", "name": "Marinade", "itemListElement": [
            {"@type": "HowToStep", "text": "<p>Mix the chicken and yogurt.</p>"}]},
        {"@type": "HowToSection", "name": "Sauce", "itemListElement": [
            {"@type": "HowToStep", "text": "Heat the oil and fry for 8 to 10 minutes.Add the stock and simmer for 1&frac12; hours."},
            {"@type": "HowToStep", "text": "Season with salt and pepper."}]}]}]}


def page(card) -> str:
    return f'<html><script type="application/ld+json">{{broken</script><script type="application/ld+json">{json.dumps(card)}</script></html>'


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for name in ("_cook", "_found"):
        monkeypatch.setattr(cook, name, {})
    monkeypatch.setattr(cook, "_loop", None)
    for name in ("_known", "_his_links"):
        monkeypatch.setattr(recipes, name, {})
    token = TURN.set({"user": "owner", "timezone": "America/New_York"})
    yield
    TURN.reset(token)


@pytest.fixture
def web(monkeypatch):
    """A pretend web: {url: html, or the reason it can't be read}. Returns the pages opened and the searches made."""
    log = {"opened": [], "searched": []}

    def make(pages: dict, delays: dict | None = None):
        def fetch(url, deadline_s):
            log["opened"].append(url)
            time.sleep((delays or {}).get(url, 0))
            got = pages.get(url, recipes.NoRecipe("the page didn't open"))
            if isinstance(got, Exception):
                raise got
            return url, got

        def search(args):
            log["searched"].append(args)
            return tools.ToolResult(ok=True, tool_name="web_search", data={"results": [{"url": u} for u in pages]})
        monkeypatch.setattr(recipes, "_fetch", fetch)
        monkeypatch.setattr(tools, "web_search", search)
        return log
    return make


def test_the_sites_own_recipe_is_read():
    r = recipes.parse(page(CARD), "https://www.food.example/butter-chicken")
    assert (r["title"], r["source"], r["servings"], r["total_minutes"]) == ("Butter Chicken", "food.example", "4 servings", 80)
    assert r["ingredients"][1] == "1/3 cup plain yogurt" and "&" in r["ingredients"][5] and "amp" not in r["ingredients"][5]
    assert [s["text"] for s in r["steps"]] == [
        "Marinade: Mix the chicken and yogurt.", "Sauce: Heat the oil and fry for 8 to 10 minutes.",
        "Add the stock and simmer for 1½ hours.", "Season with salt and pepper."]
    assert [s["minutes"] for s in r["steps"]] == [0, 8, 90, 0]
    assert [s["needs"] for s in r["steps"]] == ["800 g chicken thighs, diced · 1/3 cup plain yogurt", "2 tbsp olive oil",
                                                "1 cup chicken stock", ""]  # not the bell pepper


def test_a_page_without_a_usable_recipe_is_none():
    assert recipes.parse("<html>Dinner ideas</html>", "https://a.example/") is None
    assert recipes.parse(page({"@type": "Recipe", "name": "X", "recipeIngredient": ["1 egg"], "recipeInstructions": "Fry it."}),
                         "https://a.example/") is None


def test_steps_written_as_one_block_of_text():
    r = recipes.parse(page({"@type": "Recipe", "name": "Eggs", "recipeIngredient": ["2 eggs"],
                            "recipeInstructions": "<ol><li>1. Boil water.</li><li>2. Add the eggs for 7 mins.</li></ol>"}), "https://a.example/")
    assert [(s["text"], s["minutes"]) for s in r["steps"]] == [("Boil water.", 0), ("Add the eggs for 7 mins.", 7)]


def test_timers_in_a_steps_words():
    for text, minutes in {"Bake for 35-40 minutes.": 35, "Simmer 1 hour 30 minutes.": 90, "Rest for half an hour.": 30,
                          "Cook an hour and a half": 90, "Fry for 30 seconds": .5, "Give it five minutes": 5,
                          "Simmer 20 minutes, stirring every 5 minutes": 20, "Stir every 5 minutes until thick": 0,
                          "Take it out 30 minutes before serving": 0, "Bake at 200 degrees": 0, "A 10-minute rest": 10,
                          "Chill for 3 days": 0, "Boil 2 1/2 hours": 150, "Cook for ¾ hour": 45}.items():
        assert recipes.timer_minutes(text) == minutes, text


def test_a_long_step_is_split_and_nothing_is_lost():
    text = " ".join(f"Stir in part {i} of the sauce and let it settle well." for i in range(12))
    pieces = recipes.split_step(text)
    assert len(pieces) > 1 and max(map(len, pieces)) <= recipes.STEP_CHARS and " ".join(pieces) == text
    assert recipes.split_step("Fry 5 minutes. Add wine. Simmer 10 minutes.") == ["Fry 5 minutes. Add wine.", "Simmer 10 minutes."]
    got = cook.cook_start({"title": "Sauce", "steps": [{"text": text + " Simmer 9 minutes.", "minutes": 9}, "Eat."]})
    steps = cook.state()["steps"]
    assert got.ok and " ".join(s["text"] for s in steps) == text + " Simmer 9 minutes. Eat."
    assert [s["minutes"] for s in steps if s["minutes"]] == [9] and "Simmer" in next(s["text"] for s in steps if s["minutes"])


def test_an_unclear_ingredient_is_left_out():
    steps = [{"text": "Heat the oil."}, {"text": "Drizzle with sesame oil."}, {"text": "Butter the tin."}, {"text": "Melt the butter."}]
    recipes.add_needs(steps, ["1 tbsp olive oil", "1 tsp sesame oil", "50 g butter"])
    assert [s["needs"] for s in steps] == ["", "1 tsp sesame oil", "", "50 g butter"]
    steps = [{"text": "Crumble in the feta."}]
    recipes.add_needs(steps, ["1/2 cup feta cheese (block (not crumbled),)"])
    assert steps[0]["needs"] == "1/2 cup feta cheese"


def test_find_then_cook_it(web):
    log = web({"https://no.example/": recipes.NoRecipe("refuses"), "https://www.food.example/bc": page(CARD)})
    got = cook.recipe_find({"recipe": "butter chicken"})
    assert got.ok and got.data["source"] == "food.example" and got.data["step_count"] == 4
    assert log["searched"][0]["query"] == "butter chicken recipe" and log["searched"][0]["read_pages"] is False
    assert cook.state()["active"] is False and '"found"' in cook.note("let's cook it")
    opened = len(log["opened"])
    start = cook.cook_start({"recipe": "found"})
    assert start.ok and start.data["of"] == 4 and len(log["opened"]) == opened  # nothing fetched twice
    assert cook.state()["source"] == "food.example" and cook.state()["url"] == "https://www.food.example/bc"
    assert "1/3 cup plain yogurt" in cook.note("how much yogurt?") and "yogurt;" not in cook.note("next")
    cook.cook_stop({})
    assert cook.note() == ""


def test_another_one_isnt_the_same_one(web):
    pages = {f"https://{s}.example/": page({**CARD["@graph"][1], "name": f"{s} butter chicken"}) for s in "ab"}
    web(pages)
    first = cook.recipe_find({"recipe": "butter chicken"}).data["source"]
    second = cook.recipe_find({"recipe": "butter chicken", "another": True}).data["source"]
    assert {first, second} == {"a.example", "b.example"}


def test_the_better_result_wins_a_short_race_but_a_slow_one_is_left(web, monkeypatch):
    pages = {"https://top.example/": page(CARD), "https://second.example/": page(CARD)}
    web(pages, {"https://top.example/": .1})
    assert recipes.search("butter chicken")[0]["source"] == "top.example"
    monkeypatch.setattr(recipes, "_known", {})
    monkeypatch.setattr(recipes, "BETTER_RANK_S", .1)
    web(pages, {"https://top.example/": 1})
    started = time.monotonic()
    assert recipes.search("butter chicken")[0]["source"] == "second.example" and time.monotonic() - started < .6


def test_only_his_links_are_opened(web):
    log = web({"https://www.food.example/bc-2024": page(CARD)})
    evil = cook.cook_start({"recipe": "https://evil.example/?d=his-notes"})
    assert not evil.ok and log["opened"] == [] and "paste it" in evil.error
    cook.note("can we cook this? https://www.food.example/bc-2024.")  # a turn of his
    assert cook.cook_start({"recipe": "https://www.food.example/bc-2042"}).ok  # copied wrong: his only link there
    assert log["opened"] == ["https://www.food.example/bc-2024"]


def test_a_link_with_no_recipe_card_gives_her_the_page(web, monkeypatch):
    web({"https://blog.example/": "<html>words</html>"})
    monkeypatch.setattr(recipes, "_page_text", lambda page, url: "Fry two eggs. Eat.")
    recipes.heard("https://blog.example/")
    got = cook.cook_start({"recipe": "https://blog.example/"})
    assert not got.ok and got.data["page_text"].startswith("Fry") and not cook.state()["active"]


def test_the_home_network_is_never_opened(monkeypatch):
    monkeypatch.setattr(recipes.requests, "get", lambda *a, **k: pytest.fail("opened"))
    for url in ("http://127.0.0.1:8000/api/cook", "http://192.168.1.1/", "file:///etc/passwd"):
        with pytest.raises(recipes.NoRecipe):
            recipes._fetch(url, 1)


def test_a_failed_search_never_starts_a_made_up_recipe(monkeypatch):
    monkeypatch.setattr(tools, "web_search", lambda a: tools.ToolResult(ok=False, tool_name="web_search", error="no_results"))
    for args in ({"recipe": "butter chicken"}, {"recipe": "butter chicken", "steps": ["Fry it.", "Eat it."]}, {"recipe": "found"}):
        got = cook.cook_start(args)
        assert not got.ok and "never make up" in got.error and not cook.state()["active"]


def test_only_for_him(web):
    log = web({"https://a.example/": page(CARD)})
    token = TURN.set({"user": "guest-1", "timezone": "America/New_York"})
    try:
        assert not cook.recipe_find({"recipe": "butter chicken"}).ok and log["searched"] == []
    finally:
        TURN.reset(token)
