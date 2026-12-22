"""Phase 10: the cab conversation. Groq and Sarvam are never called for real."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, decider, handoff, pipeline, selling, services, tracking
from app.server import app
from app.services.cab_booking import CabBooking
from tests.helpers import to_confirm

client = TestClient(app)

TRIP = {"pickup": "Koramangala", "drop": "airport"}
FULL = {**TRIP, "time": "now", "passengers": 2, "luggage": 1, "budget_inr": 2000}
FARES = {k: CabBooking().quote({**TRIP, "vehicle": k})["fare_inr"] for k in ("auto", "mini", "sedan", "suv")}


def post(path, **body):
    r = client.post(path, json={"session_id": "c", **body})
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
    """`hear(**slots, move=...)` is what Groq returns for the next thing said."""
    answers = []
    real = httpx.AsyncClient

    def handle(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answers.pop(0))}}]})

    monkeypatch.setattr(config, "GROQ_API_KEY", "test-key")
    monkeypatch.setattr(decider.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))

    def hear(move="none", intent="cab_booking", choice=None, **slots):
        answers.append({"intent": intent, "confidence": 0.95,
                        "slots": {**dict.fromkeys(decider.Slots.model_fields), **slots}, "missing_slots": [],
                        "action": "fire_endpoint" if intent in decider.TASKS else "chat",
                        "followup_question_hint": None, "reason": "test", "frustration": 0.0, "extra_tasks": [],
                        "user_move": move, "choice": choice})
        return say("...")

    return hear


def option_ids(view, where=lambda o: True):
    return [o["id"] for o in view["options"] if where(o)]


# --- questions

def test_questions_come_one_at_a_time_and_in_order():
    asked = []
    out = say("book a cab")
    for answer in ("airport", "2 people and 1 bag", "now", "1000"):
        assert out["view"]["stage"] == "collecting" and fired(out) == []
        asked.append(out["view"]["ask"]["key"])
        out = say(answer)
    assert asked == ["drop", "passengers", "time", "budget_inr"]
    assert out["view"]["stage"] == "quoting"
    assert out["view"]["prefs"]["passengers"] == 2 and out["view"]["prefs"]["luggage"] == 1
    assert out["view"]["prefs"]["budget_inr"] == 1000


def test_a_fully_specified_request_skips_to_the_quote(groq):
    out = groq(**FULL)
    view = out["view"]
    assert view["stage"] == "quoting" and view["ask"] is None and fired(out) == []
    assert option_ids(view) == ["auto", "mini", "sedan", "suv"]
    assert [o["price_inr"] for o in view["options"]] == [FARES[k] for k in ("auto", "mini", "sedan", "suv")]
    assert option_ids(view, lambda o: o["recommended"]) == ["auto"]  # cheapest that fits 2 and 1 bag
    assert f"₹{FARES['auto']}" in out["reply"] and len(out["reply"]) <= 300


def test_a_skipped_or_unanswered_question_is_not_asked_again(groq):
    assert groq(**TRIP)["view"]["ask"]["key"] == "passengers"
    assert groq(move="decline")["view"]["ask"]["key"] == "time"
    assert groq(**TRIP)["view"]["ask"]["key"] == "budget_inr"  # nothing about the time: not asked again
    assert groq(move="decline")["view"]["stage"] == "quoting"


def test_later_without_a_time_asks_for_the_time(groq):
    out = groq(**{**FULL, "time": "later"})
    assert out["view"]["ask"] == {"key": "time", "text": "What time should the cab come?"}
    assert groq(time="6 pm")["view"]["stage"] == "quoting"


# --- quoting

def test_five_passengers_only_allows_the_suv(groq):
    view = groq(**{**FULL, "passengers": 5})["view"]
    assert option_ids(view, lambda o: o["action"]) == ["suv"]
    assert option_ids(view, lambda o: o["recommended"]) == ["suv"]
    out = tap("choose", "mini")  # too small: refused, still choosing
    assert out["view"]["stage"] == "quoting" and "can't take" in out["reply"]
    assert tap("choose", "suv")["view"]["ride"]["vehicle"] == "suv"


def test_too_many_for_any_cab_says_so(groq):
    out = groq(**{**FULL, "passengers": 9})
    assert option_ids(out["view"], lambda o: o["action"]) == [] and "seats 6" in out["reply"]
    assert groq(move="accept")["view"]["stage"] == "quoting" and not pipeline.session_for("c").quote


def test_bags_rule_out_small_cabs(groq):
    view = groq(**{**FULL, "luggage": 3})["view"]
    assert option_ids(view, lambda o: o["action"]) == ["sedan", "suv"]


def test_options_over_budget_are_marked(groq):
    view = groq(**{**FULL, "budget_inr": FARES["mini"]})["view"]
    assert option_ids(view, lambda o: o["over_budget"]) == ["sedan", "suv"]
    assert option_ids(view, lambda o: o["recommended"]) == ["auto"]


def test_a_budget_below_every_fare_says_the_suggestion_is_over_it(groq):
    out = groq(**{**FULL, "budget_inr": 1})
    assert all(o["over_budget"] for o in out["view"]["options"]) and "over your budget" in out["reply"]


# --- one upgrade

def test_upgrade_is_offered_once_with_its_real_difference(groq):
    groq(**FULL)
    out = tap("choose", "mini")
    offer = out["view"]["offer"]
    assert out["view"]["stage"] == "offering" and offer["id"] == "sedan" and offer["price_inr"] == FARES["sedan"]
    assert f"₹{FARES['sedan'] - FARES['mini']} more" in out["reply"] and len(out["reply"]) <= 300
    out = groq(move="decline")
    assert out["view"]["stage"] == "confirming" and out["view"]["ride"]["vehicle"] == "mini"
    assert "paying by cash" in out["reply"]
    for later in (groq(drop="Whitefield"), groq(choice="auto")):  # a change re-quotes, with no new offer
        assert later["view"]["stage"] == "confirming" and later["view"]["offer"] is None


@pytest.mark.parametrize("named", [{"vehicle": "mini"}, {"choice": "the mini"}])
def test_a_yes_that_names_a_cab_takes_that_cab_not_the_suggested_one(groq, named):
    assert groq(**FULL)["view"]["stage"] == "quoting"  # suggests the auto
    out = groq(move="accept", **{**FULL, **named})
    assert out["view"]["stage"] == "offering" and out["view"]["offer"]["id"] == "sedan"


def test_a_plain_yes_takes_the_suggested_cab(groq):
    groq(**FULL)
    assert groq(move="accept", **FULL)["view"]["offer"]["id"] == "mini"  # one up from the auto


def test_accepting_the_upgrade_books_the_bigger_cab(groq):
    groq(**FULL)
    groq(choice="mini")
    out = groq(move="accept")
    assert out["view"]["ride"]["vehicle"] == "sedan" and out["view"]["stage"] == "confirming"
    booked = groq(move="accept")["fires"][0]["response"]
    assert "(sedan)" in booked["vehicle"] and booked["fare_inr"] == FARES["sedan"]


def test_a_question_during_the_offer_keeps_it_open(groq):
    groq(**FULL)
    groq(choice="mini")
    assert groq(**TRIP)["view"]["stage"] == "offering"


@pytest.mark.parametrize("slots", [{"budget_inr": FARES["mini"]}, {"passengers": 5}])
def test_no_upgrade_when_none_fits_the_budget_or_exists(groq, slots):
    groq(**{**FULL, **slots})
    out = tap("choose", "mini" if "budget_inr" in slots else "suv")
    assert out["view"]["stage"] == "confirming" and out["view"]["offer"] is None


# --- too expensive

def test_too_expensive_offers_the_next_cheaper_cab(groq):
    groq(**FULL)
    tap("choose", "sedan")
    groq(move="decline")  # the upgrade
    out = groq(move="too_expensive")
    assert out["view"]["offer"]["id"] == "mini" and out["view"]["offer"]["price_inr"] == FARES["mini"]
    assert f"₹{FARES['sedan'] - FARES['mini']} less" in out["reply"]
    out = groq(move="accept")
    assert out["view"]["ride"]["vehicle"] == "mini" and out["view"]["ride"]["fare_inr"] == FARES["mini"]


def test_too_expensive_on_the_cheapest_states_it_and_never_discounts(groq):
    groq(**FULL)
    out = groq(move="too_expensive")  # the recommendation is already the auto
    assert "lowest fare" in out["reply"] and out["view"]["offer"] is None
    assert out["view"]["stage"] == "confirming" and out["view"]["ride"]["fare_inr"] == FARES["auto"]
    assert fired(out) == []


# --- payment and note

def test_confirm_shows_payment_and_note_and_they_are_booked(groq):
    groq(**{**FULL, "payment": "upi", "note": "ring the bell"})
    out = groq(choice="suv")
    assert "paying by UPI" in out["reply"] and "ring the bell" in out["reply"]
    booked = groq(move="accept")["fires"][0]["response"]
    assert booked["payment"] == "upi" and booked["note"] == "ring the bell"


# --- cancel and change after booking

def book(groq):
    groq(**FULL)
    groq(choice="suv")
    out = groq(move="accept")
    assert fired(out) == ["cab_booking"]
    return out["fires"][0]["response"]["ride_id"], out


def move_to(ride_id, stage):
    """Age a tracked ride until it is in this stage."""
    item = tracking._items[ride_id]
    at = dict(tracking._STAGES["cab_booking"])[stage]
    item["started"] -= (at + 0.01) * item["total_minutes"] * 60 / tracking.DEMO_SPEED
    assert tracking.status(ride_id)["stage"] == stage


@pytest.mark.parametrize("stage", ["driver_assigned", "driver_arriving", "arrived"])
def test_cancel_is_allowed_before_the_trip(groq, stage):
    ride_id, out = book(groq)
    assert out["view"]["booked"][0]["can_cancel"] is True
    if stage != "driver_assigned":
        move_to(ride_id, stage)
    out = groq(move="cancel")
    assert f"cancelled your ride {ride_id}" in out["reply"] and fired(out) == []
    assert out["view"]["booked"] == [] and tracking.status(ride_id)["stage"] == "cancelled"
    assert "can't find" in groq(move="cancel")["reply"]


@pytest.mark.parametrize("stage", ["on_trip", "completed"])
def test_cancel_is_refused_once_the_trip_has_started(groq, stage):
    ride_id, _ = book(groq)
    move_to(ride_id, stage)
    for out in (groq(move="cancel"), tap("cancel", ride_id), groq(move="change", drop="Whitefield")):
        assert "can't be cancelled" in out["reply"] and fired(out) == []
        assert out["view"]["booked"][0]["can_cancel"] is False
    assert tracking.status(ride_id)["stage"] == stage
    out = groq(intent="conflict_resolution", issue="the driver was rude")
    assert fired(out) == ["conflict_resolution"]


def test_cancel_tap_works_on_a_restored_session(groq):
    ride_id, booked = book(groq)
    pipeline._sessions.clear()
    tracking.reset()
    out = tap("cancel", ride_id, booked["state"])
    assert out["view"]["booked"] == []
    tracking.reset()
    pipeline._sessions.clear()
    assert tap("cancel", ride_id, out["state"])["view"]["booked"] == []  # stays cancelled


def test_change_after_booking_cancels_then_requotes(groq):
    ride_id, _ = book(groq)
    out = groq(move="change", drop="Whitefield")
    assert tracking.status(ride_id)["stage"] == "cancelled" and fired(out) == []
    assert out["view"]["stage"] == "confirming" and out["view"]["ride"]["drop"] == "Whitefield"
    assert out["view"]["ride"]["vehicle"] == "suv" and f"cancelled ride {ride_id}" in out["reply"]
    assert fired(groq(move="accept")) == ["cab_booking"]


def test_change_with_nothing_new_keeps_the_ride(groq):
    ride_id, _ = book(groq)
    out = groq(move="change")
    assert "What would you like to change" in out["reply"]
    assert tracking.status(ride_id)["stage"] == "driver_assigned"


def test_cancelling_a_ride_leaves_an_open_food_order(groq):
    ride_id, _ = book(groq)
    to_confirm(groq(intent="food_ordering", dish="masala dosa", quantity=1, restaurant="Udupi Sagar"))
    out = groq(move="cancel")
    assert tracking.status(ride_id)["stage"] == "cancelled"
    assert out["view"]["task"] == "food_ordering" and out["view"]["stage"] == "confirming"


def test_an_offer_survives_a_server_change(groq, monkeypatch):
    groq(**FULL)
    offered = groq(choice="mini")
    pipeline._sessions.clear()
    handoff._history.clear()
    monkeypatch.setitem(services.SERVICES, "cab_booking", CabBooking())
    out = tap("accept_offer", state=offered["state"])
    assert out["view"]["ride"]["vehicle"] == "sedan" and out["view"]["stage"] == "confirming"


# --- the whole thing typed, with no Groq key

def test_offline_stub_can_hold_the_whole_conversation():
    say("book a cab from Koramangala to the airport")
    say("just me, no bags")
    say("now")
    assert say("skip")["view"]["stage"] == "quoting"
    assert say("mini")["view"]["stage"] == "offering"
    assert say("no")["view"]["stage"] == "confirming"
    assert say("that's too expensive")["view"]["offer"]["id"] == "auto"
    assert say("yes")["view"]["ride"]["vehicle"] == "auto"
    out = say("yes")
    assert fired(out) == ["cab_booking"]
    out = say("cancel my cab")
    assert fired(out) == [] and out["view"]["booked"] == []


def test_types_have_capacity_and_a_line():
    types = CabBooking().types()
    assert {k: (v["seats"], v["bags"]) for k, v in types.items()} == \
        {"auto": (3, 1), "mini": (4, 2), "sedan": (4, 3), "suv": (6, 5)}
    assert all(v["line"] for v in types.values())
    assert selling.can_cancel("cab_booking", "arrived") and not selling.can_cancel("cab_booking", "on_trip")
