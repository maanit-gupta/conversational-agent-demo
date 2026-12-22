"""Phase 11: the food conversation. Groq and Sarvam are never called for real."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.services import SERVICES
from app import config, decider, lang, pipeline, selling, services, sessionlog, tracking
from app.server import app
from app.services.food_ordering import FoodOrdering

client = TestClient(app)

PBM = "Paneer Butter Masala"
MENU = FoodOrdering()
# Everything an order can be asked, already said.
ASKED = {"diet": "nonveg", "budget_inr": 2000, "payment": "cash"}


def post(path, **body):
    r = client.post(path, json={"session_id": "f", **body})
    assert r.status_code == 200, r.text
    return r.json()


def say(text):
    return post("/api/turn", text=text)


def tap(type_, value=None, state=None):
    return post("/api/action", type=type_, value=value, state=state)


def fired(out):
    return [e["endpoint"] for e in out["fires"]]


@pytest.fixture
def groq(monkeypatch):
    """`hear(move=..., **slots)` is what Groq returns for the next thing said."""
    answers, sent = [], []
    real = httpx.AsyncClient

    def handle(request):
        sent.append(json.loads(json.loads(request.content)["messages"][1]["content"]))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answers.pop(0))}}]})

    monkeypatch.setattr(config, "GROQ_API_KEY", "test-key")
    monkeypatch.setattr(decider.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))

    def hear(move="none", intent="food_ordering", choice=None, **slots):
        answers.append({"intent": intent, "confidence": 0.95,
                        "slots": {**dict.fromkeys(decider.Slots.model_fields), **slots}, "missing_slots": [],
                        "action": "fire_endpoint" if intent in decider.TASKS else "chat",
                        "followup_question_hint": None, "reason": "test", "frustration": 0.0, "extra_tasks": [],
                        "user_move": move, "choice": choice})
        return say("...")

    hear.sent = sent
    return hear


def cart_of(out):
    return {line["name"]: line["qty"] for line in out["view"]["cart"]["lines"]} if out["view"]["cart"] else {}


def order(groq, dish="masala dosa", restaurant="Udupi Sagar", **slots):
    return groq(dish=dish, restaurant=restaurant, **{**ASKED, **slots})


def to_the_quote(groq, **kw):
    """An order with everything said and the add-on turned down, read back for a yes."""
    out = order(groq, **kw)
    if out["view"]["stage"] == "offering":
        out = groq(move="decline")
    assert out["view"]["stage"] == "confirming", out["reply"]
    return out


# --- the fixtures

def test_every_dish_has_what_the_rules_need():
    for kitchen in MENU.data["restaurants"]:
        courses = [d["category"] for d in kitchen["menu"]]
        assert "drink" in courses and {"side", "dessert"} & set(courses), kitchen["name"]
        for dish in kitchen["menu"]:
            assert isinstance(dish["veg"], bool) and isinstance(dish["popular"], bool)
            assert dish["spice"] in range(4) and dish["category"] in ("main", "side", "drink", "dessert")
            assert set(dish["allergens"]) <= set(selling.ALLERGEN_WORDS), dish["name"]
            assert any("\u0900" <= ch <= "\u097f" for a in dish["aliases"] for ch in a), dish["name"]


# --- questions, one at a time

def test_the_questions_come_one_at_a_time_and_in_order(groq):
    out = groq()
    assert out["view"]["ask"]["key"] == "dish" and len(out["view"]["options"]) == 3
    out = groq(dish="chicken biryani")
    assert out["view"]["ask"]["key"] == "address" and "Nawabi" in out["reply"]
    asked = []
    for answer in ({"address": "HSR"}, {"diet": "nonveg"}, {"spice": "medium"}, {"budget_inr": 900}):
        out = groq(**answer)
        asked.append(out["view"]["ask"]["key"] if out["view"]["ask"] else out["view"]["stage"])
    assert asked == ["diet", "spice", "budget_inr", "offering"]
    out = groq(move="accept")
    assert out["view"]["ask"]["key"] == "payment" and "cash or UPI" in out["reply"]
    out = groq(payment="upi", note="ring the bell")
    assert out["view"]["stage"] == "confirming" and fired(out) == []
    assert "paying by UPI" in out["reply"] and "ring the bell" in out["reply"] and len(out["reply"]) <= 300
    booked = groq(move="accept")["fires"][0]["response"]
    assert (booked["payment"], booked["note"], booked["spice"], booked["deliver_to"]) == \
        ("upi", "ring the bell", "medium", "HSR")


def test_quantity_is_one_and_spice_is_only_asked_for_spicy_dishes(groq):
    out = groq(dish="masala dosa", restaurant="Udupi Sagar", diet="veg")
    assert out["view"]["ask"]["key"] == "budget_inr"  # a mild dish: no spice question
    assert cart_of(out) == {"Masala Dosa": 1}


def test_optional_questions_can_be_tapped_or_skipped(groq):
    out = groq(dish="pav bhaji", address="HSR")
    assert [c["action"]["type"] for c in out["view"]["chips"]] == ["set_pref"] * 3 + ["skip"]
    out = tap("set_pref", {"key": "diet", "value": "veg"})
    assert out["view"]["ask"]["key"] == "spice"
    out = tap("set_pref", {"key": "spice", "value": "hot"})
    out = tap("skip", "budget_inr")
    out = tap("decline_offer")
    out = tap("set_pref", {"key": "payment", "value": "upi"})
    assert out["view"]["stage"] == "confirming" and out["view"]["prefs"]["spice"] == "hot"
    assert fired(tap("confirm")) == ["food_ordering"]


# --- two restaurants

def test_a_dish_at_two_restaurants_shows_both_prices(groq):
    out = groq(dish="paneer butter masala", quantity=2)
    view = out["view"]
    assert view["stage"] == "quoting" and view["cart"] is None
    assert [(o["title"], o["price_inr"]) for o in view["options"]] == [("Punjabi Tadka", 260), ("Tandoor Express", 280)]
    assert "₹260 at Punjabi Tadka" in out["reply"] and "₹280 at Tandoor Express" in out["reply"]
    assert [o["recommended"] for o in view["options"]] == [True, False]
    out = tap("choose", "Tandoor Express")
    assert out["view"]["cart"]["total_inr"] == 2 * 280 + 40


def test_naming_the_restaurant_skips_the_question(groq):
    out = order(groq, dish="paneer butter masala", restaurant="Tandoor Express")
    assert out["view"]["cart"]["lines"][0]["price_inr"] == 280


def test_a_restaurant_or_dish_we_do_not_have_is_said_and_never_priced(groq):
    out = groq(dish="sushi")
    assert "We don't have sushi" in out["reply"] and out["view"]["cart"] is None
    out = groq(dish="masala dosa", restaurant="Sharma Dhaba")
    assert "We don't deliver from Sharma Dhaba" in out["reply"]
    assert out["view"]["cart"]["total_inr"] == 110 + 40  # our restaurant's price, under our restaurant's name


def test_a_dish_from_another_kitchen_is_left_out_once(groq):
    first = groq(dish="masala dosa and butter chicken", address="HSR")
    assert "Butter Chicken isn't on Udupi Sagar's menu" in first["reply"]
    assert cart_of(first) == {"Masala Dosa": 1}
    assert "isn't on" not in groq(diet="veg")["reply"]


# --- recommendations

@pytest.mark.parametrize("prefs", [{}, {"diet": "veg"}, {"allergies": ["dairy"]}, {"allergies": ["gluten", "nuts"]},
                                   {"budget_inr": 160}, {"diet": "veg", "allergies": ["dairy"], "budget_inr": 200}])
def test_recommendations_respect_diet_allergies_and_budget(prefs):
    recs = selling.recommend({**dict.fromkeys(selling.PREF_KEYS), **prefs})
    assert 1 <= len(recs) <= 3 and len({r["dish"] for r in recs}) == len(recs)
    for rec in recs:
        dish = MENU.item(rec["restaurant"], rec["dish"])
        assert dish["category"] == "main"
        assert dish["veg"] or prefs.get("diet") != "veg"
        assert not set(dish["allergens"]) & set(prefs.get("allergies") or [])
        if "budget_inr" in prefs:
            assert dish["price_inr"] + 40 <= prefs["budget_inr"] and not rec["over_budget"]


def test_popular_dishes_come_first():
    recs = selling.recommend(selling.new_prefs())
    assert all(r["popular"] for r in recs) and [r["price_inr"] for r in recs] == sorted(r["price_inr"] for r in recs)


def test_nothing_in_budget_is_marked_over_it():
    recs = selling.recommend({**selling.new_prefs(), "budget_inr": 50})
    assert recs and all(r["over_budget"] for r in recs)
    assert "over your budget" in selling.recommend_text(recs)


@pytest.mark.parametrize("named", [{"dish": "Pav Bhaji", "restaurant": "Chaat Junction"}, {"choice": "Pav Bhaji"}])
def test_a_yes_that_names_a_dish_orders_that_dish_not_the_suggested_one(groq, named):
    first = groq(move="recommend", diet="veg", allergies="nuts")["view"]["options"][0]["title"]
    assert first != "Pav Bhaji"
    out = groq(move="accept", quantity=2, **named)
    assert cart_of(out) == {"Pav Bhaji": 2}


def test_a_yes_that_names_a_restaurant_takes_that_one_not_the_cheaper(groq):
    groq(dish=PBM, **ASKED)
    out = groq(move="accept", dish=PBM, restaurant="Tandoor Express", **ASKED)  # Punjabi Tadka is cheaper
    line = next(x for x in out["view"]["cart"]["lines"] if x["name"] == PBM)
    assert line["price_inr"] == MENU.item("Tandoor Express", PBM)["price_inr"]


def test_whats_good_recommends_and_a_yes_takes_the_first(groq):
    out = groq(move="recommend", diet="veg")
    view = out["view"]
    assert view["stage"] == "quoting" and len(view["options"]) == 3 and view["options"][0]["title"] in out["reply"]
    top = view["options"][0]
    out = groq(move="accept")
    assert cart_of(out) == {top["title"]: 1} and fired(out) == []


def test_an_order_can_be_placed_by_taps_alone(groq):
    out = groq(move="recommend")  # the one typed line that opens the order
    out = tap("choose", out["view"]["options"][1]["action"]["value"])
    for _ in range(8):
        if out["view"]["stage"] == "confirming":
            break
        out = tap("decline_offer") if out["view"]["stage"] == "offering" else tap("skip", out["view"]["ask"]["key"])
    assert fired(tap("confirm")) == ["food_ordering"] and len(groq.sent) == 1


# --- one add-on

def addon(restaurant, lines, **prefs):
    cart = {"restaurant": restaurant, "items": [selling.line(MENU.item(restaurant, n)) for n in lines]}
    offer = selling.addon_for(cart, {**selling.new_prefs(), **prefs})
    return offer and offer["name"]


def test_the_add_on_respects_diet_allergies_and_budget():
    biryani = ("Nawabi Biryani House", ["Chicken Biryani"])
    assert addon(*biryani) == "Raita"  # popular first
    assert addon(*biryani, allergies=["dairy"]) == "Rose Sharbat"  # lists no dairy, cheapest
    assert addon(*biryani, budget_inr=330 + 49) is None  # nothing fits under the budget
    assert addon(*biryani, budget_inr=330 + 50) == "Raita"
    assert addon("Nawabi Biryani House", ["Chicken Biryani", "Raita", "Rose Sharbat", "Phirni"]) == "Chicken 65"
    assert addon("Nawabi Biryani House", ["Veg Biryani", "Raita", "Rose Sharbat", "Phirni"], diet="veg") is None
    assert addon("Punjabi Tadka", ["Dal Makhani"], allergies=["dairy"]) is None  # everything there lists dairy


def test_no_add_on_when_the_menus_cannot_answer_for_the_allergy(groq):
    out = order(groq, allergies="shellfish")
    assert out["view"]["stage"] == "confirming" and out["view"]["offer"] is None
    assert "don't list shellfish" in out["reply"] and "can't guarantee" in out["reply"]


def test_the_add_on_is_offered_once(groq):
    out = order(groq)
    assert out["view"]["stage"] == "offering" and out["view"]["offer"]["title"] == "Add Filter Coffee for ₹45"
    assert "Your total is ₹150" in out["reply"]
    out = groq(move="decline")
    assert out["view"]["stage"] == "confirming" and out["view"]["offer"] is None
    out = groq(quantity=3)  # a change re-quotes, with no new offer
    assert out["view"]["stage"] == "confirming" and out["view"]["cart"]["total_inr"] == 3 * 110 + 40


def test_an_accepted_add_on_is_in_the_cart_and_the_fired_total(groq):
    order(groq)
    out = groq(move="accept")
    assert cart_of(out) == {"Masala Dosa": 1, "Filter Coffee": 1}
    assert out["view"]["cart"]["total_inr"] == 110 + 45 + 40
    out = groq(move="accept")
    assert fired(out) == ["food_ordering"]
    booked = out["fires"][0]["response"]
    assert booked["total_inr"] == 110 + 45 + 40
    assert [(i["name"], i["quantity"]) for i in booked["items"]] == [("Masala Dosa", 1), ("Filter Coffee", 1)]


# --- allergies

def test_a_listed_allergen_is_warned_about_and_the_dish_can_be_kept(groq):
    out = order(groq, dish="butter chicken", restaurant="Punjabi Tadka", allergies="nuts")
    assert out["view"]["ask"]["key"] == "allergy" and "lists nuts" in out["reply"]
    assert "can't guarantee any dish is free of nuts" in out["reply"]
    assert [c["label"] for c in out["view"]["chips"]] == ["Keep it", "Remove it"]
    out = groq(move="accept")
    assert out["view"]["stage"] == "offering" and out["view"]["offer"]["id"] == "sweet-lassi"  # no nuts in it
    out = groq(move="decline")
    assert out["view"]["stage"] == "confirming" and "can't guarantee" in out["reply"]
    out = groq(move="accept")
    assert out["fires"][0]["response"]["allergies"] == ["nuts"] and "can't guarantee" in out["reply"]
    assert "safe" not in out["reply"].lower()


def test_declining_a_listed_allergen_removes_the_dish_and_suggests_others(groq):
    order(groq, dish="butter chicken", restaurant="Punjabi Tadka", allergies="dairy")
    out = groq(move="decline")
    assert out["view"]["cart"] is None and out["view"]["stage"] == "quoting"
    for option in out["view"]["options"]:
        restaurant, name = selling.dish_of(option["action"]["value"])
        assert "dairy" not in MENU.item(restaurant, name)["allergens"]


def test_an_allergy_said_late_is_still_caught_and_outlasts_the_order(groq):
    to_the_quote(groq, dish="butter chicken", restaurant="Punjabi Tadka")
    out = groq(intent="smalltalk", allergies="peanut allergy")
    assert out["view"]["ask"]["key"] == "allergy" and fired(out) == []
    out = tap("skip", "allergy")
    assert out["view"]["stage"] == "confirming"
    groq(move="accept")
    out = groq(dish="gulab jamun", restaurant="Punjabi Tadka", allergies="none")
    assert out["view"]["prefs"]["allergies"] == ["nuts"]  # "none" never wipes a noted allergy


@pytest.mark.parametrize("said,noted", [
    (None, None), ("", None), ("none", []), ("No allergies", []), ("कोई नहीं", []), ("no nuts", ["nuts"]),
    ("I'm allergic to milk and peanuts", ["dairy", "nuts"]), ("gluten, shellfish", ["gluten", "shellfish"]),
    ("मूंगफली", ["nuts"]), ("doodh", ["dairy"]), ("mujhe doodh se allergy hai", ["dairy"]), ("मुझे दूध से एलर्जी है", ["dairy"]),
    ("moongphali aur maida", ["gluten", "nuts"]), ("lactose intolerant", ["dairy"]),
])
def test_allergy_words(said, noted):
    assert selling.parse_allergies(said) == noted


# --- too expensive

def test_too_expensive_drops_the_add_on_then_suggests_a_cheaper_dish(groq):
    order(groq, dish="paneer butter masala", restaurant="Punjabi Tadka")
    out = groq(move="accept")  # the lassi
    assert out["view"]["cart"]["total_inr"] == 260 + 70 + 40
    out = groq(move="too_expensive")
    assert out["view"]["offer"]["title"] == "Remove Sweet Lassi, save ₹70"
    out = groq(move="accept")
    assert cart_of(out) == {PBM: 1}
    out = groq(move="too_expensive")
    assert "Dal Makhani" in out["reply"] and "₹40 less" in out["reply"] and len(out["reply"]) <= 300
    out = groq(move="accept")
    assert cart_of(out) == {"Dal Makhani": 1} and out["view"]["cart"]["total_inr"] == 220 + 40
    assert groq(move="accept")["fires"][0]["response"]["total_inr"] == 220 + 40


def test_too_expensive_on_the_cheapest_says_so_and_never_discounts(groq):
    to_the_quote(groq, dish="pani puri", restaurant="Chaat Junction", spice="mild")  # the cheapest veg main
    out = groq(move="too_expensive")
    assert "lowest price" in out["reply"] and out["view"]["offer"] is None
    assert out["view"]["stage"] == "confirming" and out["view"]["cart"]["total_inr"] == 60 + 40 and fired(out) == []


def test_too_expensive_during_a_question_offers_cheaper_then_carries_on(groq):
    out = groq(dish="paneer butter masala", restaurant="Punjabi Tadka")
    assert out["view"]["ask"]["key"] == "diet"
    out = groq(move="too_expensive")
    assert out["view"]["stage"] == "offering" and out["view"]["offer"]["id"] == "dal-makhani"
    out = groq(move="decline")
    assert out["view"]["ask"]["key"] == "diet"  # still unanswered, so still asked


def test_no_to_other_suggestions_keeps_the_order(groq):
    to_the_quote(groq)
    assert groq(move="recommend")["view"]["stage"] == "quoting"
    out = groq(move="decline")
    assert out["view"]["stage"] == "confirming" and cart_of(out) == {"Masala Dosa": 1}


# --- changing before confirming

def test_removing_something_not_in_the_cart_keeps_the_order(groq):
    to_the_quote(groq)
    out = groq(move="cancel", choice="coke")
    assert "I don't see coke in your order" in out["reply"] and cart_of(out) == {"Masala Dosa": 1}
    assert out["view"]["stage"] == "confirming"
    assert groq(move="cancel", choice="the whole order")["view"]["task"] is None

def test_quantity_add_and_remove_by_voice(groq):
    to_the_quote(groq)
    out = groq(move="change", quantity=4)
    assert cart_of(out) == {"Masala Dosa": 4} and fired(out) == []
    out = groq(dish="masala dosa, filter coffee")
    assert cart_of(out) == {"Masala Dosa": 4, "Filter Coffee": 1}
    out = groq(move="change", choice="filter coffee", quantity=2, dish="masala dosa, filter coffee")
    assert cart_of(out)["Filter Coffee"] == 2
    out = groq(move="cancel", choice="coffee")
    assert cart_of(out) == {"Masala Dosa": 4} and out["view"]["stage"] == "confirming"
    out = groq(move="cancel")
    assert out["view"]["task"] is None and "nothing is booked" in out["reply"] and fired(out) == []


def test_cart_taps_change_what_is_fired(groq):
    order(groq)
    tap("accept_offer")
    out = tap("set_qty", {"id": "filter-coffee", "qty": 3})
    assert out["view"]["cart"]["total_inr"] == 110 + 3 * 45 + 40
    out = tap("remove_item", "masala-dosa")
    assert cart_of(out) == {"Filter Coffee": 3} and out["view"]["stage"] == "confirming"
    assert tap("confirm")["fires"][0]["response"]["total_inr"] == out["view"]["cart"]["total_inr"]


def test_over_budget_is_said_before_confirming(groq):
    out = to_the_quote(groq, budget_inr=100)
    assert "₹50 over your budget" in out["reply"]


def test_the_cart_survives_a_server_change(groq, monkeypatch):
    order(groq)
    offered = groq(move="accept")
    pipeline._sessions.clear()
    monkeypatch.setitem(services.SERVICES, "food_ordering", FoodOrdering())
    out = tap("set_qty", {"id": "filter-coffee", "qty": 2}, offered["state"])
    assert cart_of(out) == {"Masala Dosa": 1, "Filter Coffee": 2} and out["view"]["stage"] == "confirming"


# --- questions about a dish

def test_a_question_is_answered_from_the_menu_and_changes_nothing(groq):
    to_the_quote(groq)
    before = say_state = groq(move="question", choice="chicken biryani", dish="chicken biryani")
    assert "Chicken Biryani is non-veg, medium-hot, and lists dairy" in say_state["reply"]
    assert "Shall I place the order?" in before["reply"] and before["view"]["stage"] == "confirming"
    assert cart_of(before) == {"Masala Dosa": 1}


def test_sarvam_gets_the_dish_details_and_the_allergy_note(groq, monkeypatch):
    seen = []

    async def fake_reply(session_id, language, facts, history):
        seen.append(facts)
        return "ok"

    monkeypatch.setattr(pipeline.sarvam, "reply", fake_reply)
    groq(move="question", choice="pav bhaji", allergies="dairy")
    assert seen[-1]["dish_details"]["allergens"] == ["gluten", "dairy"]
    assert "Never say or suggest that a dish is safe" in pipeline.sarvam.REPLY_PROMPT


@pytest.mark.parametrize("language", list(lang.LANGUAGES))
def test_the_server_adds_the_allergy_line_even_if_sarvam_does_not(monkeypatch, language):
    async def forgetful(session_id, code, facts, history):
        return "Sure. " * 60  # long, and no warning in it

    monkeypatch.setattr(pipeline.sarvam, "reply", forgetful)
    monkeypatch.setattr(pipeline.lang, "normalise", lambda code, text: language)
    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    out = say("chicken biryani, what's good? I'm allergic to dairy")
    assert lang.allergy_warning(language) not in (out["reply"] or "")  # nothing noted yet
    tap("set_pref", {"key": "allergies", "value": "dairy"})
    out = tap("set_pref", {"key": "diet", "value": "nonveg"})
    assert out["reply"].endswith(lang.allergy_warning(language)) and len(out["reply"]) <= 300


@pytest.mark.parametrize("change", [{"payment": "upi"}, {"note": "ring the bell"}, {"quantity": 3}])
@pytest.mark.parametrize("intent", ["food_ordering", "smalltalk"])
def test_a_yes_that_changes_the_order_is_read_back_again(groq, change, intent):
    to_the_quote(groq)
    out = groq(move="accept", intent=intent, **change)
    assert fired(out) == [] and out["view"]["stage"] == "confirming" and "Shall I place the order?" in out["reply"]
    booked = groq(move="accept", **change)["fires"][0]["response"]
    assert booked["total_inr"] == out["view"]["cart"]["total_inr"]
    assert all(booked[k] == v for k, v in change.items() if k != "quantity")


@pytest.mark.parametrize("words,quantity,books", [("do kar do", 2, False), ("दो कर दो", 2, False),
                                                  ("3 kar do", 3, False), ("kar do", 1, True), ("haan kar do", 1, True)])
def test_make_it_two_is_not_a_yes(groq, monkeypatch, words, quantity, books):
    to_the_quote(groq)
    monkeypatch.setitem(globals(), "say", lambda text: post("/api/turn", text=words))
    out = groq(move="accept", quantity=1)  # what the fallback model answers
    assert bool(fired(out)) is books
    if not books:
        assert cart_of(out) == {"Masala Dosa": quantity} and out["view"]["stage"] == "confirming"


def test_a_question_is_about_the_dish_in_the_customers_words(monkeypatch, groq):
    to_the_quote(groq)  # a masala dosa
    groq(move="question", intent="smalltalk")  # a turn with no dish named: the one in the cart
    session = pipeline.session_for("f")
    assert "Masala Dosa is veg" in session.history[-1]["content"]
    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    assert "Sweet Lassi is veg, not spicy" in say("is the lassi spicy?")["reply"]


def test_groq_is_shown_the_cart_and_the_question(groq):
    order(groq)
    groq(move="accept")
    groq(move="none", intent="smalltalk")
    state = groq.sent[-1]
    assert [i["name"] for i in state["current_task"]["cart"]["items"]] == ["Masala Dosa", "Filter Coffee"]
    assert state["awaiting_answer"]["stage"] == "confirming"


def test_the_schema_has_the_food_slots_and_moves():
    slots = decider.SCHEMA["properties"]["slots"]["properties"]
    assert slots["diet"]["enum"] == ["veg", "nonveg", None] and slots["spice"]["enum"] == ["mild", "medium", "hot", None]
    assert slots["allergies"] == {"type": ["string", "null"]}
    assert {"recommend", "question", "change", "cancel"} <= set(decider.SCHEMA["properties"]["user_move"]["enum"])


def test_an_answer_that_leaves_out_null_slots_is_still_read(monkeypatch):
    """Groq answers 400 with the model's own JSON when it skips keys, as it does in practice."""
    answer = {"intent": "food_ordering", "confidence": 0.97, "slots": {"dish": "masala dosa", "quantity": 2},
              "missing_slots": [], "action": "ask_followup", "followup_question_hint": None, "reason": "test",
              "frustration": 0.0, "extra_tasks": [], "user_move": "none", "choice": None}
    real = httpx.AsyncClient
    bodies = [{"error": {"code": "json_validate_failed", "failed_generation": json.dumps(answer)}}]
    handle = lambda request: httpx.Response(400, json=bodies[0])
    monkeypatch.setattr(config, "GROQ_API_KEY", "test-key")
    monkeypatch.setattr(decider.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))
    out = say("two masala dosas")
    assert cart_of(out) == {"Masala Dosa": 2} and fired(out) == []
    bodies[0] = {"error": {"message": "bad request"}}  # any other 400 still fails over to a person
    assert fired(say("and again")) == ["human_handoff"]


# --- cancel after booking

def place(groq):
    to_the_quote(groq)
    out = groq(move="accept")
    assert fired(out) == ["food_ordering"]
    return out["fires"][0]["response"]["order_id"], out


def move_to(order_id, stage):
    """Age a tracked order until it is in this stage."""
    item = tracking._items[order_id]
    at = dict(tracking._STAGES["food_ordering"])[stage]
    item["started"] -= (at + 0.01) * item["total_minutes"] * 60 / tracking.DEMO_SPEED
    assert tracking.status(order_id)["stage"] == stage


@pytest.mark.parametrize("stage", ["confirmed", "preparing"])
def test_cancel_is_allowed_while_in_the_kitchen(groq, stage):
    order_id, out = place(groq)
    assert out["view"]["booked"][0]["can_cancel"] is True
    if stage != "confirmed":
        move_to(order_id, stage)
    out = groq(move="cancel")
    assert f"cancelled your order {order_id}" in out["reply"] and fired(out) == []
    assert out["view"]["booked"] == [] and tracking.status(order_id)["stage"] == "cancelled"
    assert "can't find an order" in groq(move="cancel")["reply"]


@pytest.mark.parametrize("stage", ["picked_up", "arriving", "delivered"])
def test_cancel_is_refused_once_it_has_left(groq, stage):
    order_id, _ = place(groq)
    move_to(order_id, stage)
    for out in (groq(move="cancel"), tap("cancel", order_id), groq(move="cancel", intent="smalltalk")):
        assert "can't be cancelled" in out["reply"] and fired(out) == []
        assert out["view"]["booked"][0]["can_cancel"] is False
    assert tracking.status(order_id)["stage"] == stage


def test_cancel_tap_and_a_bare_cancel_reach_the_order(groq):
    order_id, _ = place(groq)
    assert tap("cancel", order_id)["view"]["booked"] == []
    order_id, _ = place(groq)
    assert order_id in groq(move="cancel", intent="smalltalk")["reply"]


def test_a_placed_order_is_not_changed_behind_the_customers_back(groq):
    order_id, _ = place(groq)
    out = groq(move="change", quantity=3)
    assert "can't change it" in out["reply"] and fired(out) == []
    assert tracking.status(order_id)["stage"] == "confirmed"


# --- the whole thing typed, with no Groq key

def test_offline_stub_can_hold_the_whole_conversation():
    assert say("I'm hungry, what's good?")["view"]["stage"] == "quoting"
    assert say("paneer butter masala")["view"]["options"][0]["title"] == "Punjabi Tadka"
    assert say("punjabi tadka")["view"]["ask"]["key"] == "diet"
    assert say("veg, no allergies")["view"]["ask"]["key"] == "budget_inr"
    assert say("500")["view"]["stage"] == "offering"
    assert say("yes")["view"]["ask"]["key"] == "payment"
    out = say("2")  # a number is a quantity, not a delivery note
    assert out["view"]["prefs"]["note"] is None and cart_of(out)[PBM] == 2
    assert say("upi")["view"]["stage"] == "confirming"
    assert cart_of(say("remove the lassi")) == {PBM: 2}
    out = say("yes")
    assert fired(out) == ["food_ordering"] and out["fires"][0]["response"]["total_inr"] == 2 * 260 + 40
    assert say("cancel my order")["view"]["booked"] == []


# --- payment details are never kept

@pytest.mark.parametrize("secret", ["4111111111111111", "4111 1111 1111 1111", "4111-1111-1111-1111",
                                    "123456789012", "someone@okhdfcbank", "98765.43210@ybl", "name@upi"])
def test_scrub_removes_card_numbers_and_upi_ids(secret):
    out = sessionlog.scrub(f"pay with {secret} please")
    assert secret not in out and out == "pay with [redacted] please"


@pytest.mark.parametrize("kept", ["9876543210", "order FD-3079 total ₹370", "flat 1204, 12th cross", "2 x dosa @ 110"])
def test_scrub_keeps_ordinary_numbers(kept):
    assert sessionlog.scrub(kept) == kept


def test_the_log_is_scrubbed_but_keeps_its_own_ids():
    sid = "a1b2c3d4-e5f6-7890-abcd-123456789012"  # a random ID can end in 12 digits
    sessionlog.write(sid, {"transcript": "my upi is someone@okaxis", "action_json": {"budget_inr": 411111111111}})
    [row] = sessionlog.read(sid)
    assert row["session_id"] == sid and row["ts"] > 0
    assert row["transcript"] == "my upi is [redacted]" and row["action_json"]["budget_inr"] == "[redacted]"


def test_a_note_with_payment_details_is_not_read_back(groq):
    out = order(groq, note="my card is 4111 1111 1111 1111", payment="cash")
    out = groq(move="decline")
    assert "4111" not in out["reply"] and "[redacted]" in out["view"]["prefs"]["note"]


@pytest.mark.parametrize("heard, name", [
    ("Chat Junction", "Chaat Junction"), ("चाद Junction", "Chaat Junction"), ("Udipi Sagar", "Udupi Sagar"),
    ("Pizza Junction", None), ("Punjabi Dhaba", None), ("Biryani Palace", None), ("Junction", None), ("", None),
])
def test_a_misheard_restaurant_is_matched_and_another_one_is_not(heard, name):
    assert SERVICES["food_ordering"].choice(heard) == ({"restaurant": name} if name else {})
