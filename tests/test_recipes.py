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
    "@type": ["Recipe", "NewsArticle"], "name": "The Best Easy Butter Chicken Recipe", "image": [{"@type": "ImageObject", "url": "/bc.jpg"}], "recipeYield": ["4", "4 servings"],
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
def fresh(monkeypatch, tmp_path):
    for name in ("_cook", "_found", "_unread"):
        monkeypatch.setattr(cook, name, {})
    monkeypatch.setattr(cook, "_loop", None)
    monkeypatch.setattr(cook, "_loaded", False)
    monkeypatch.setattr(cook, "PATH", str(tmp_path / "cook.json"))
    monkeypatch.setattr(cook.cookbook, "PATH", str(tmp_path / "cookbook.json"))
    monkeypatch.setattr(cook.cookbook, "PHOTOS", str(tmp_path / "cookbook"))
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
    assert start.ok and start.data["step_count"] == 4 and len(log["opened"]) == opened  # nothing fetched twice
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


OWN_CHILI = {"own": True, "title": "Beef chili", "servings": 4, "ingredients": ["500 g ground beef", "1 onion, diced", "2 cans crushed tomatoes"],
             "steps": [{"text": "Brown the beef with the onion."}, {"text": "Add the tomatoes and simmer for 45 minutes."}]}


def turn(monkeypatch, name):
    """The next thing he says is another turn."""
    TURN.set({"user": "owner", "timezone": "America/New_York", "turn": name})


def test_when_nothing_can_be_read_she_offers_her_own_marked_version(web, monkeypatch):
    web({"https://www.food.example/bc": page(CARD)})
    assert cook.recipe_find({"recipe": "butter chicken"}).ok  # an older find
    web({f"https://{s}.example/": recipes.NoRecipe("the site refuses to be read by a program") for s in "ab"})
    turn(monkeypatch, "one")
    got = cook.recipe_find({"recipe": "beef chili"})
    assert not got.ok and got.data["can_offer_own_version"] and "none of the sites" in got.error and "never make up" in got.error
    assert not cook._found  # his yes can't open the butter chicken
    assert "ask him first" in cook.cook_start(OWN_CHILI).error and not cook.state()["active"]
    turn(monkeypatch, "two")
    assert "beef chili" in cook.note("yes") and "`own` true" in cook.note("yes")
    unmarked = cook.cook_start({"title": "Beef chili", "steps": OWN_CHILI["steps"]})
    assert not unmarked.ok and "`own` true" in unmarked.error and not cook.state()["active"]
    assert cook.cook_start(OWN_CHILI).ok
    s = cook.state()
    assert s["own"] and s["source"] == "THURSDAY's version, not from the web" and s["url"] == "" and s["prep"]
    assert (s["serves"], s["steps"][1]["minutes"], s["steps"][1]["needs"]) == (4, 45, "2 cans crushed tomatoes")
    assert "not from the web" in cook.note("okay") and cook.set_servings(n=8)["ingredients"][0].startswith("1")
    cook.stop()
    assert cook.note("yes") == ""


def test_her_own_version_has_to_be_a_whole_recipe():
    for missing, said in (("ingredients", "every ingredient"), ("steps", "at least 2 steps"), ("title", "the title")):
        got = cook.cook_start({k: v for k, v in OWN_CHILI.items() if k != missing})
        assert not got.ok and said in got.error and not cook.state()["active"], missing
    assert cook.cook_start({**OWN_CHILI, "ingredients": [None, 5, {"a": 1}, "1 egg"]}).ok and len(cook.state()["ingredients"]) == 1


def test_her_version_never_replaces_his_saved_recipe():
    his = cook.cookbook.save({"title": "Beef chili", "url": "", "source": "", "servings": "", "total_minutes": 0, "ingredients": [], "photo": "",
                              "steps": [{"text": "His way.", "needs": "", "minutes": 0}] * 2, "cut_short": False})
    cook.cook_start(OWN_CHILI)
    cook.cook_step({"move": "next"})
    saved = cook.cookbook.entries()
    assert len(saved) == 2 and cook.cookbook.get(his["id"])["steps"][0]["text"] == "His way."
    hers = next(e for e in saved if e["id"] != his["id"])
    cook.stop()
    cook.begin(hers)
    assert cook.state()["own"]  # still marked when he cooks it again


def test_a_question_for_him_isnt_an_offer_and_another_keeps_the_first(web):
    asks = cook.cook_start({"recipe": "https://evil.example/x"})
    assert "can_offer_own_version" not in asks.data and cook.note("yes") == ""
    web({"https://www.food.example/bc": page(CARD)})
    cook.recipe_find({"recipe": "butter chicken"})
    got = cook.recipe_find({"recipe": "butter chicken", "another": True})
    assert not got.ok and "Butter Chicken from food.example" in got.error and '"found"' in cook.note("yes")
    recipes.heard("https://refuses.example/x")
    got = cook.recipe_find({"recipe": "https://refuses.example/x"})
    assert got.data["can_offer_own_version"] and "the page he sent" in cook.note("yes")


def test_sites_with_recipe_cards_come_first_and_refusing_ones_last():
    urls = ["https://www.allrecipes.com/a", "https://a.example/", "https://b.example/", "https://www.seriouseats.com/c", "https://notseriouseats.com/"]
    assert recipes._rank(urls) == ["https://www.seriouseats.com/c", "https://a.example/", "https://b.example/", "https://notseriouseats.com/",
                                   "https://www.allrecipes.com/a"]
    assert recipes._rank(["https://a.example/", *(f"https://{i}.example/" for i in range(8)), "https://bbcgoodfood.com/"])[0] == "https://a.example/"


def test_only_for_him(web):
    log = web({"https://a.example/": page(CARD)})
    token = TURN.set({"user": "guest-1", "timezone": "America/New_York"})
    try:
        assert not cook.recipe_find({"recipe": "butter chicken"}).ok and log["searched"] == []
    finally:
        TURN.reset(token)


# ---------- the ingredients first: ticking off, servings, the photo, named timers ----------
def test_amounts_for_more_or_fewer():
    for line, factor, want in (("800 g chicken thighs, diced", 2, "1600 g chicken thighs, diced"), ("1 1/2 cups flour", .5, "3/4 cup flour"),
                               ("1/3 cup yogurt", .5, "2 2/3 tablespoons yogurt"), ("1.5 lb / 750 g beef, cut into 2 cm pieces", 2, "3 lb / 1500 g beef, cut into 2 cm pieces"),
                               ("2 x 400g tins tomatoes", 1.5, "3 x 400g tins tomatoes"), ("1 (14-ounce) can beans", 2, "2 (14-ounce) cans beans"),
                               ("1 cup (240 ml) milk", 2, "2 cups (480 ml) milk"), ("2 chicken breasts (500 g)", 2, "4 chicken breasts"),
                               ("2-3 cloves garlic", 2, "4-6 cloves garlic"), ("2 eggs", .5, "1 egg"), ("salt to taste", 3, "salt to taste"),
                               ("½ tsp salt", 1, "½ tsp salt")):
        assert recipes.scale(line, factor) == want, line
    assert [recipes.servings_number(s) for s in ("3 - 4 servings", "8 turkey burgers", "")] == [(4, "servings"), (8, "turkey burgers"), (0, "")]


def test_ingredient_lines_are_tidied():
    for raw, want in (("2 tsp garam masala ((Note 1))", "2 tsp garam masala"), ("1/2 cup yoghurt (, full fat)", "1/2 cup yoghurt (full fat)"),
                      ("4 tomatoes* (see note)", "4 tomatoes"), ("0.5 cup nuts", "0.5 cup nuts")):
        assert recipes._ingredient(raw) == want


def test_a_timer_is_named_for_what_it_times():
    listed = ["800 g chicken thighs", "2 potatoes", "1 cup stock"]
    assert recipes.timer_name("Stir the potatoes. Fry the chicken for 8 minutes.", listed) == "chicken"
    assert recipes.timer_name("Bake for 40 minutes.", listed) == "oven"
    assert recipes.timer_name("Fry the chicken for 8 minutes.", listed, "", {"chicken"}) == "frying"
    assert recipes.timer_name("Leave it for 10 minutes.", listed, "Butter Chicken") == "butter chicken"


@pytest.fixture
def started(web):
    web({"https://www.food.example/bc": page(CARD)})
    assert cook.cook_start({"recipe": "butter chicken"}).ok


def test_a_web_recipe_opens_on_its_ingredients(started):
    s = cook.state()
    assert s["prep"] and cook.place() == -1 and (s["serves"], s["making"], s["of"], s["total_minutes"]) == (4, 4, "servings", 80)
    assert s["ingredients"][0] == {"text": "800 g chicken thighs, diced", "have": False}
    cook.tick(0, True)
    assert cook.state()["ingredients"][0]["have"] and "Not ticked off yet: 1/3 cup plain yogurt" in cook.note("what am I missing?")
    assert cook.tick(99, True) is None
    for said in ("I'm ready.", "Okay, let's start", "Next", "Got everything", "Yes, ready"):
        assert cook.wants(said) == ("cook_step", {"move": "next"}), said
    assert cook.wants("Go back") == ("cook_stop", {})  # nothing before the list
    for said in ("I'm not ready", "Is it ready in the oven?", "step 2", "I'm done"):
        assert cook.wants(said) is None, said
    cook.cook_step({"move": "next"})
    assert cook.line("next", -1) == "Marinade: Mix the chicken and yogurt." and not cook.state()["prep"]
    cook.cook_step({"move": "next"})
    assert cook.wants("Show me the ingredients") == ("cook_step", {"move": "ingredients"})
    cook.cook_step({"move": "ingredients"})
    assert cook.state()["prep"] and cook.line("ingredients", 1) == "Here's the list."
    cook.cook_step({"move": "next"})
    assert cook.state()["index"] == 1  # back where he was


def test_servings_change_every_amount(started):
    got = cook.cook_servings({"servings": 8})
    assert got.ok and got.data["amounts"] == "for 8 servings" and cook.state()["ingredients"][0]["text"].startswith("1600 g")
    assert cook.state()["steps"][1]["needs"] == "4 tbsp olive oil"
    cook.cook_step({"move": "goto", "step": 2})
    assert cook.state()["scaled"] == "For 8 servings:"
    said = cook.line("next", 0)
    assert "For 8 servings, use 4 tbsp olive oil." in said and "frying timer for 8 minutes" in said
    cook.cook_servings({"times": .5})
    assert cook.state()["making"] == 2 and cook.state()["ingredients"][0]["text"].startswith("400 g")  # of the recipe as written
    cook.cook_servings({"servings": 4})
    assert cook.state()["ingredients"][1]["text"] == "1/3 cup plain yogurt" and "For " not in cook.line("next", 0)
    assert not cook.cook_servings({"servings": 1000}).ok and cook.state()["making"] == 4


def test_starting_it_for_six(web):
    web({"https://www.food.example/bc": page(CARD)})
    cook.cook_start({"recipe": "butter chicken", "servings": 6})
    assert cook.state()["making"] == 6 and cook.state()["ingredients"][0]["text"].startswith("1200 g")


def test_the_photo_comes_through_the_server_once(started, monkeypatch):
    asked = []

    def opened(url, deadline_s, want, limit):
        asked.append(url)
        return url, b"\xff\xd8\xff picture", "utf-8"
    monkeypatch.setattr(cook, "_photo", {})
    monkeypatch.setattr(recipes, "_open", opened)
    assert cook.state()["photo"].startswith("/api/cook/photo?v=") and "food.example" not in cook.state()["photo"]
    assert cook.photo()[1] == "image/jpeg" and cook.photo() and asked == ["https://www.food.example/bc.jpg"]
    monkeypatch.setattr(cook, "_photo", {})
    monkeypatch.setattr(recipes, "_open", lambda *a: ("", b"<html>not a picture", "utf-8"))
    assert cook.photo() is None


def test_a_recipe_of_her_own_has_no_list(started):
    cook.cook_start({"title": "Toast", "steps": ["Toast the bread.", "Butter it."]})
    s = cook.state()
    assert not s["prep"] and s["ingredients"] == [] and s["photo"] == "" and not cook.cook_servings({"times": 2}).ok
