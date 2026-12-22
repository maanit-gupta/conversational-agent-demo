"""Phase 9: quote then confirm, button taps, and state that survives a server change.
Groq and Sarvam are never called for real."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, decider, handoff, pipeline, sarvam, selling, services, tracking
from app import state as saved_state
from app.server import app
from app.services.cab_booking import CabBooking
from app.services.food_ordering import FoodOrdering
from tests.helpers import to_confirm

client = TestClient(app)

VIEW_KEYS = {"task", "stage", "ask", "chips", "options", "offer", "cart", "ride", "prefs", "booked"}
CAB = "book a cab from Koramangala to the airport"
FOOD = "Mujhe do paneer butter masala order karna hai"


def say(text, sid="t", state=None):
    r = client.post("/api/turn", json={"session_id": sid, "text": text, "state": state})
    assert r.status_code == 200, r.text
    return r.json()


def tap(type_, value=None, sid="t", state=None):
    r = client.post("/api/action", json={"session_id": sid, "type": type_, "value": value, "state": state})
    assert r.status_code == 200, r.text
    return r.json()


def quoted_cab(sid="t", state=None):
    """A ride taken through its questions, pick and offer to the confirm step."""
    return to_confirm(say(CAB, sid, state))


def fired(out):
    return [e["endpoint"] for e in out["fires"]]


def new_server(monkeypatch):
    """What a fresh Vercel instance looks like: no sessions, no pauses, no orders, IDs from the start."""
    pipeline._sessions.clear()
    handoff._paused.clear()
    handoff._history.clear()
    tracking.reset()
    monkeypatch.setitem(services.SERVICES, "cab_booking", CabBooking())
    monkeypatch.setitem(services.SERVICES, "food_ordering", FoodOrdering())


# --- nothing fires before a yes

def test_nothing_fires_before_a_yes():
    out = quoted_cab()
    assert fired(out) == [] and out["action"] == "confirm"
    assert out["view"]["stage"] == "confirming" and out["view"]["ride"]["fare_inr"] > 0
    assert "Shall I book it?" in out["reply"]
    assert fired(say("book it")) == ["cab_booking"]


@pytest.mark.parametrize("word", ["yes", "Yes please", "okay", "haan", "theek hai", "हाँ"])
def test_offline_stub_understands_yes(word):
    quoted_cab()
    assert fired(say(word)) == ["cab_booking"]


@pytest.mark.parametrize("word", ["no", "nahi", "not now", "नहीं"])
def test_offline_stub_understands_no(word):
    quoted_cab()
    out = say(word)
    assert fired(out) == [] and out["view"]["task"] is None and out["view"]["stage"] is None
    assert "nothing was booked" in (out["reply"] or "") or out["action"] == "chat"


def test_offline_stub_understands_a_number_reply():
    quoted = to_confirm(say(FOOD))["view"]["cart"]
    assert quoted["lines"][0]["qty"] == 1
    out = say("3")
    assert fired(out) == [] and out["view"]["cart"]["lines"][0]["qty"] == 3
    assert out["view"]["cart"]["total_inr"] == 3 * 260 + 40
    assert fired(say("yes")) == ["food_ordering"]


def test_a_complaint_still_fires_without_a_quote():
    assert fired(say("my order came cold and I want a refund")) == ["conflict_resolution"]


# --- the quoted price is the booked price

def test_cab_quoted_fare_equals_booked_fare():
    quoted = quoted_cab()["view"]["ride"]
    booked = say("yes")["fires"][0]["response"]
    assert booked["fare_inr"] == quoted["fare_inr"] and booked["drop"] == quoted["drop"]
    assert quoted["vehicle"] in booked["vehicle"]


def test_food_quoted_total_equals_booked_total():
    quoted = to_confirm(say(FOOD))["view"]["cart"]
    booked = say("yes")["fires"][0]["response"]
    assert booked["total_inr"] == quoted["total_inr"]
    assert [(i["name"], i["quantity"], i["price_inr"]) for i in booked["items"]] == \
           [(l["name"], l["qty"], l["price_inr"]) for l in quoted["lines"]]
    assert booked["delivery_fee_inr"] == quoted["fee_inr"]


def test_quote_methods_price_only_and_fire_uses_them():
    cab, food = CabBooking(), FoodOrdering()
    slots = {"pickup": "Koramangala", "drop": "airport", "vehicle": "suv"}
    q = cab.quote(slots)
    assert q["vehicle"] == "suv" and cab.quote(slots) == q  # pure: asking twice changes nothing
    first_id = cab.fire(slots)
    assert first_id["fare_inr"] == q["fare_inr"] and first_id["ride_id"] == CabBooking().fire(slots)["ride_id"]

    order = {"dish": "masala dosa", "quantity": 2, "restaurant": "Udupi Sagar"}
    fq = food.quote(order)
    assert food.quote(order) == fq and fq["total_inr"] == 2 * 110 + 40
    assert food.fire(order)["total_inr"] == fq["total_inr"]


def test_fire_takes_a_confirmed_cart_as_it_is():
    cart = {"restaurant": "Udupi Sagar", "items": [{"name": "Masala Dosa", "quantity": 3, "price_inr": 110}]}
    out = FoodOrdering().fire({"dish": "something else entirely", "cart": cart, "address": "HSR"})
    assert out["items"] == cart["items"] and out["total_inr"] == 3 * 110 + 40 and out["restaurant"] == "Udupi Sagar"


# --- /api/action runs server rules only

@pytest.fixture
def no_groq(monkeypatch):
    """A Groq key is set, and any attempt to ask Groq fails the test."""
    monkeypatch.setattr(config, "GROQ_API_KEY", "test-key")

    async def boom(*a, **kw):
        raise AssertionError("a button tap must not call Groq")

    def no_http(**kw):
        raise AssertionError("a button tap must not make an HTTP call")

    monkeypatch.setattr(pipeline.decider, "decide", boom)
    monkeypatch.setattr(decider.httpx, "AsyncClient", no_http)


def test_action_makes_no_groq_call(no_groq, monkeypatch):
    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    state = quoted_cab()["state"]
    monkeypatch.setattr(config, "GROQ_API_KEY", "test-key")
    out = tap("confirm", state=state)
    assert fired(out) == ["cab_booking"] and out["view"]["stage"] == "booked"
    assert out["state"] and out["view"].keys() == VIEW_KEYS and out["reply"]
    for type_ in ("choose", "set_pref", "skip", "accept_offer", "decline_offer", "set_qty", "remove_item",
                  "confirm", "cancel"):
        assert client.post("/api/action", json={"session_id": "t2", "type": type_}).status_code == 200


def test_action_rejects_an_unknown_type_and_a_huge_state():
    assert client.post("/api/action", json={"session_id": "t", "type": "explode"}).status_code == 422
    assert client.post("/api/action", json={"session_id": "t", "type": "confirm",
                                            "state": "x" * (saved_state.MAX_STATE_CHARS + 1)}).status_code == 422


def test_confirm_and_cancel_taps():
    quoted_cab()
    out = tap("cancel")
    assert fired(out) == [] and out["view"]["task"] is None
    assert fired(tap("confirm")) == []  # nothing is waiting any more
    quoted_cab()
    assert fired(tap("confirm")) == ["cab_booking"]


def test_choose_a_vehicle_reprices_the_ride():
    auto = quoted_cab()["view"]["ride"]["fare_inr"]
    out = tap("choose", "sedan")
    assert out["view"]["ride"]["vehicle"] == "sedan" and out["view"]["ride"]["fare_inr"] > auto
    booked = tap("confirm")["fires"][0]["response"]
    assert "(sedan)" in booked["vehicle"] and booked["fare_inr"] == out["view"]["ride"]["fare_inr"]
    assert tap("choose", "spaceship")["fires"] == []


def test_cart_edits_are_what_gets_booked():
    to_confirm(say(FOOD))
    out = tap("set_qty", {"id": "paneer-butter-masala", "qty": 4})
    assert out["view"]["cart"]["total_inr"] == 4 * 260 + 40 and out["view"]["stage"] == "confirming"
    booked = tap("confirm")["fires"][0]["response"]
    assert booked["total_inr"] == 4 * 260 + 40 and booked["items"][0]["quantity"] == 4


def test_removing_the_last_item_drops_the_order():
    to_confirm(say(FOOD))
    assert tap("remove_item", "not-on-the-menu")["view"]["stage"] == "confirming"
    out = tap("remove_item", {"id": "paneer-butter-masala"})
    assert fired(out) == [] and out["view"]["task"] is None


@pytest.mark.parametrize("value", [{"id": "paneer-butter-masala", "qty": 0}, {"id": "paneer-butter-masala", "qty": 99},
                                   {"id": "paneer-butter-masala", "qty": "2"}, {"id": "paneer-butter-masala", "qty": True},
                                   "oops", None])
def test_bad_quantities_change_nothing(value):
    before = to_confirm(say(FOOD))["view"]["cart"]
    assert tap("set_qty", value)["view"]["cart"] == before


def test_preferences_and_skips():
    say(CAB)
    assert tap("set_pref", {"key": "payment", "value": "upi"})["view"]["prefs"]["payment"] == "upi"
    assert tap("set_pref", {"key": "payment", "value": "card"})["view"]["prefs"]["payment"] == "upi"
    assert tap("set_pref", {"key": "budget_inr", "value": "500"})["view"]["prefs"]["budget_inr"] == 500
    assert tap("set_pref", {"key": "card_number", "value": "4111"})["view"]["prefs"].keys() == set(selling.PREF_KEYS)


def test_a_required_question_cannot_be_skipped():
    assert say("book a cab", sid="sk")["view"]["ask"]["key"] == "drop"
    assert tap("skip", "drop", sid="sk")["view"]["ask"]["key"] == "drop"


def test_no_offer_to_accept_yet():
    quoted_cab()
    out = tap("accept_offer")
    assert out["fires"] == [] and out["view"]["stage"] == "confirming" and out["view"]["offer"] is None


# --- the view contract

def test_view_has_the_agreed_shape_through_a_food_order():
    idle = say("my order came cold and I want a refund", sid="v")["view"]
    assert idle.keys() == VIEW_KEYS and idle["task"] is None and idle["cart"] is None and idle["booked"] == []
    assert set(idle["prefs"]) == set(selling.PREF_KEYS)

    view = to_confirm(say(FOOD, sid="v2"))["view"]
    assert view["task"] == "food_ordering" and view["stage"] == "confirming"
    assert view["cart"] == {"lines": [{"id": "paneer-butter-masala", "name": "Paneer Butter Masala", "qty": 1,
                                       "price_inr": 260}], "fee_inr": 40, "total_inr": 300}
    assert [c["action"]["type"] for c in view["chips"]] == ["confirm", "cancel"]
    assert view["ride"] is None and view["offer"] is None and view["options"] == []

    done = say("yes", sid="v2")["view"]
    assert done["stage"] == "booked" and done["task"] == "food_ordering" and done["cart"] is None
    assert done["booked"][0]["kind"] == "food_ordering" and done["booked"][0]["total_inr"] == 300
    assert done["booked"][0]["can_cancel"] is True  # still confirmed, not yet out of the kitchen


def test_view_asks_one_question_while_collecting():
    view = say("book a cab", sid="c")["view"]
    assert view["stage"] == "collecting" and view["ask"] == {"key": "drop", "text": "Where would you like to go?"}
    # Offline, "book a cab" picks up from the current location, so every known place is a drop.
    assert [c["label"] for c in view["chips"]] == services.SERVICES["cab_booking"].places() and view["ride"] is None


# --- by taps alone, from nothing

def taps_to_booking(out):
    for _ in range(10):
        view = out["view"]
        if view["stage"] == "confirming":
            return tap("confirm")
        action = (next(o for o in view["options"] if o["recommended"]) if view["options"] else view["chips"][-1])["action"]
        out = tap(action["type"], action["value"])
    raise AssertionError(view)


@pytest.mark.parametrize("task", selling.TASKS)
def test_a_task_can_be_done_by_taps_from_the_first_screen(no_groq, task):
    out = tap("choose", task)
    assert out["view"]["task"] == task and out["fires"] == []
    out = taps_to_booking(out)
    assert fired(out) == [task] and out["view"]["booked"][0]["can_cancel"]


def test_place_taps_fill_pickup_then_drop_and_never_the_same_place():
    view = tap("choose", "cab_booking")["view"]
    assert view["ask"]["key"] == "pickup" and "Airport" in [c["label"] for c in view["chips"]]
    view = tap("choose", "Airport")["view"]
    assert view["ask"]["key"] == "drop" and "Airport" not in [c["label"] for c in view["chips"]]
    assert tap("choose", "Airport")["view"]["ask"]["key"] == "drop"  # a stale second tap changes nothing
    assert tap("choose", "MG Road")["view"]["ask"]["key"] == "passengers"


def test_tracking_says_whether_a_booking_can_still_be_cancelled():
    taps_to_booking(tap("choose", "cab_booking"))
    items = client.get("/api/track", params={"session_id": "t"}).json()["items"]
    assert [i["can_cancel"] for i in items] == [True]


def test_resume_works_on_a_server_that_never_saw_the_handoff(monkeypatch):
    out = say("I want to talk to a real person")
    assert out["paused"]
    new_server(monkeypatch)
    back = client.post("/api/resume", json={"session_id": "t", "state": out["state"]}).json()
    assert back["paused"] is False
    new_server(monkeypatch)
    assert say("book a cab", state=back["state"])["paused"] is False


# --- Groq only extracts

@pytest.fixture
def groq(monkeypatch):
    answers, requests = [], []
    real = httpx.AsyncClient

    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answers.pop(0))}}]})

    monkeypatch.setattr(config, "GROQ_API_KEY", "test-key")
    monkeypatch.setattr(decider.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))
    return answers, requests


def decision(intent, act, move="none", choice=None, **slots):
    return {"intent": intent, "confidence": 0.95, "slots": {**dict.fromkeys(decider.Slots.model_fields), **slots},
            "missing_slots": [], "action": act, "followup_question_hint": None, "reason": "test",
            "frustration": 0.0, "extra_tasks": [], "user_move": move, "choice": choice}


READY = {"time": "now", "passengers": 1, "budget_inr": 99999, "vehicle": "suv"}


def test_groq_cannot_book_by_itself(groq):
    answers, requests = groq
    answers += [decision("cab_booking", "fire_endpoint", pickup="home", drop="airport", **READY),
                decision("cab_booking", "fire_endpoint", pickup="home", drop="airport"),  # still no yes
                decision("cab_booking", "fire_endpoint", move="accept")]
    assert fired(say("cab from home to the airport")) == []
    assert fired(say("is that the best price?")) == []
    assert fired(say("ok go")) == ["cab_booking"]
    waiting = json.loads(requests[1]["messages"][1]["content"])["awaiting_answer"]
    assert waiting["stage"] == "confirming" and "₹" in waiting["quote_read_back"]


def test_a_yes_that_arrives_as_small_talk_still_books(groq):
    answers, _ = groq
    answers += [decision("cab_booking", "fire_endpoint", pickup="home", drop="airport", **READY),
                decision("smalltalk", "chat", move="accept")]
    say("cab from home to the airport")
    assert fired(say("yes")) == ["cab_booking"]


def test_an_accept_with_nothing_on_the_table_does_nothing(groq):
    answers, _ = groq
    answers += [decision("cab_booking", "ask_followup", move="accept", drop="airport")]
    out = say("yes cab to the airport")
    assert fired(out) == [] and out["view"]["stage"] == "collecting"


def test_a_named_option_fills_the_slot(groq):
    answers, _ = groq
    answers += [decision("cab_booking", "fire_endpoint", pickup="home", drop="airport", choice="suv",
                         time="now", passengers=1, budget_inr=99999)]
    assert say("an suv from home to the airport")["view"]["ride"]["vehicle"] == "suv"


def test_changed_details_requote_instead_of_booking(groq):
    answers, _ = groq
    answers += [decision("food_ordering", "fire_endpoint", dish="masala dosa", quantity=1, restaurant="Udupi Sagar"),
                decision("food_ordering", "fire_endpoint", dish="masala dosa", quantity=3, restaurant="Udupi Sagar")]
    assert say("a masala dosa from udupi sagar")["view"]["cart"]["total_inr"] == 110 + 40
    out = say("make it three")
    assert fired(out) == [] and out["view"]["cart"]["total_inr"] == 3 * 110 + 40


def test_the_schema_has_user_move_and_choice():
    props = decider.SCHEMA["properties"]
    assert props["user_move"]["enum"] == list(decider.MOVES) and "choice" in props
    old = {k: v for k, v in decision("smalltalk", "chat").items() if k not in ("user_move", "choice")}
    assert decider.Decision.model_validate(old).user_move == "none"
    assert "ask for optional slots or for confirmation" not in decider.PROMPT


def test_sarvam_is_given_the_quote_and_the_one_question(monkeypatch):
    seen = []

    async def fake_reply(session_id, language, facts, history):
        seen.append(facts)
        return "ok"

    monkeypatch.setattr(sarvam, "reply", fake_reply)
    say("book a cab", sid="f")
    quoted_cab("f2")
    assert seen[0]["question_to_ask"] == "Where would you like to go?" and "quote" not in seen[0]
    assert seen[-1]["action"] == "confirm" and seen[-1]["stage"] == "confirming"
    assert seen[-1]["quote"]["total_inr"] > 0 and "airport" in seen[-1]["quote"]["text"].lower()


# --- state survives a server change

def test_a_restored_session_continues_the_same_order(monkeypatch):
    quoted = quoted_cab("r1")
    new_server(monkeypatch)
    assert "r1" not in pipeline._sessions
    out = say("yes", sid="r1", state=quoted["state"])  # an empty server, only the state to go on
    assert fired(out) == ["cab_booking"]
    assert out["fires"][0]["response"]["fare_inr"] == quoted["view"]["ride"]["fare_inr"]
    assert out["fires"][0]["request"]["drop"].lower() == "airport"


def test_a_tap_works_on_a_restored_session_too(monkeypatch):
    quoted = to_confirm(say(FOOD, sid="r2"))
    new_server(monkeypatch)
    out = tap("set_qty", {"id": "paneer-butter-masala", "qty": 2}, sid="r2", state=quoted["state"])
    assert out["view"]["cart"]["total_inr"] == 2 * 260 + 40
    new_server(monkeypatch)
    out = tap("confirm", sid="r2", state=out["state"])
    assert fired(out) == ["food_ordering"] and out["fires"][0]["response"]["total_inr"] == 2 * 260 + 40


def test_a_restored_order_can_be_tracked_and_its_id_is_not_issued_again(monkeypatch):
    new_server(monkeypatch)  # IDs start from the beginning of the sequence
    quoted_cab("r3")
    booked = say("yes", sid="r3")
    first_id = booked["fires"][0]["response"]["ride_id"]
    new_server(monkeypatch)
    assert CabBooking().fire({})["ride_id"] == first_id  # the premise: a fresh server would repeat it

    quoted_cab("r3", booked["state"])
    second = say("yes", sid="r3")
    assert second["fires"][0]["response"]["ride_id"] != first_id
    assert int(second["fires"][0]["response"]["ride_id"][4:]) > int(first_id[4:])
    assert [b["id"] for b in second["view"]["booked"]][0] == first_id
    assert len(second["view"]["booked"]) == 2


def test_a_paused_session_is_still_paused_after_a_restore(monkeypatch):
    out = say("I want to talk to a real person", sid="p1")
    assert out["paused"]
    new_server(monkeypatch)
    again = say("hello?", sid="p1", state=out["state"])
    assert again["paused"] and again["reply"] is None


def test_a_tampered_state_is_ignored(monkeypatch):
    state = quoted_cab("x1")["state"]
    body, signature = state.split(".")
    for bad in (body[:-3] + ("AAA" if not body.endswith("AAA") else "BBB") + "." + signature,
                body + "." + signature[:-3] + "AAA", "not-a-state", body, "." + signature, ""):
        new_server(monkeypatch)
        out = say("yes", sid="x1", state=bad)
        assert "cab_booking" not in fired(out), bad  # the order was not restored, so a yes has nothing to book


def test_state_signed_with_another_secret_or_for_another_session_is_ignored(monkeypatch):
    state = quoted_cab("y1")["state"]
    new_server(monkeypatch)
    assert "cab_booking" not in fired(say("yes", sid="y2", state=state))  # someone else's state
    new_server(monkeypatch)
    monkeypatch.setattr(config, "SESSION_SECRET", "a different secret")
    assert "cab_booking" not in fired(say("yes", sid="y1", state=state))


def test_state_cannot_inflate_into_memory():
    import zlib
    bomb = saved_state._b64(zlib.compress(b"0" * 50_000_000))
    assert saved_state.unpack(f"{bomb}.{saved_state._b64(saved_state._sign(zlib.compress(b'0' * 50_000_000)))}") is None


def test_the_servers_own_newer_copy_wins(monkeypatch):
    old = quoted_cab("n1")
    say("no", sid="n1")  # the server moved on: the quote is gone
    out = say("book it", sid="n1", state=old["state"])  # a stale snapshot from the browser
    assert "cab_booking" not in fired(out)


def test_desk_release_beats_a_paused_snapshot(monkeypatch):
    out = say("I want to talk to a real person", sid="h1")
    assert out["paused"]
    assert client.post("/api/desk/h1/release").status_code == 200
    again = say(CAB, sid="h1", state=out["state"])  # the browser still holds the paused copy
    assert not again["paused"] and again["view"]["ask"]["key"] == "passengers"


def test_history_is_capped_at_20_messages():
    for _ in range(14):
        out = say("where is my order", sid="cap")
    assert len(pipeline.session_for("cap").history) == 20
    assert len(saved_state.unpack(out["state"])["session"]["history"]) == 20


def test_state_carries_the_pieces_a_restore_needs():
    out = quoted_cab("k1")
    payload = saved_state.unpack(out["state"])
    assert payload["sid"] == "k1" and payload["paused"] is False and payload["tracked"] == []
    saved = payload["session"]
    assert "lock" not in saved and saved["revision"] == pipeline.session_for("k1").revision and saved["stage"] == "confirming"
    assert saved["quote"]["total_inr"] == out["view"]["ride"]["fare_inr"]
    say("yes", sid="k1")
    assert [t["id"] for t in saved_state.unpack(say("where is my cab", sid="k1")["state"])["tracked"]][0].startswith("CAB-")
