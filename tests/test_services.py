"""Phase 4: mock endpoints, handoff pause and resume. All offline."""

import json
import uuid

import pytest
from fastapi.testclient import TestClient

from app import config, selling, services
from app.server import app
from app.services.base import fixture
from app.services.cab_booking import CabBooking
from app.services.conflict_resolution import ConflictResolution
from app.services.food_ordering import FoodOrdering, parse_quantity
from app.services.human_handoff import HumanHandoff
from tests.helpers import finish

client = TestClient(app)


@pytest.fixture(autouse=True)
def log_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    return tmp_path / "logs"


@pytest.fixture
def say():
    session_id = str(uuid.uuid4())

    def _say(text):
        r = client.post("/api/turn", json={"session_id": session_id, "text": text})
        assert r.status_code == 200
        return r.json()

    _say.session_id = session_id
    return _say


# --- food ordering

def test_food_order_shape_and_total():
    out = FoodOrdering().fire({"dish": "paneer butter masala", "quantity": 2, "restaurant": "punjabi tadka",
                               "address": "12 MG Road"})
    assert out["order_id"].startswith("FD-")
    assert out["restaurant"] == "Punjabi Tadka"
    assert out["items"] == [{"name": "Paneer Butter Masala", "quantity": 2, "price_inr": 260}]
    assert out["total_inr"] == 2 * 260 + out["delivery_fee_inr"]
    assert out["deliver_to"] == "12 MG Road"
    assert 15 <= out["eta_minutes"] <= 50


@pytest.mark.parametrize("dish,items", [
    ("पनीर बटर मसाला", [("Paneer Butter Masala", 2)]),
    ("masala dosas and a filter coffee", [("Masala Dosa", 2), ("Filter Coffee", 1)]),
    ("mutton biryani", [("Mutton Biryani", 2)]),
    ("sushi", [("sushi", 2)]),
])
def test_dish_matching(dish, items):
    out = FoodOrdering().fire({"dish": dish, "quantity": 2, "restaurant": None})
    assert [(i["name"], i["quantity"]) for i in out["items"]] == items


def test_the_restaurant_sets_the_price_and_an_unknown_one_keeps_its_name():
    order = {"dish": "Paneer Butter Masala", "quantity": 1}
    assert FoodOrdering().fire({**order, "restaurant": "Tandoor Express"})["items"][0]["price_inr"] == 280
    assert FoodOrdering().fire({**order, "restaurant": "Sharma Dhaba"})["restaurant"] == "Sharma Dhaba"


@pytest.mark.parametrize("value,n", [(2, 2), (2.0, 2), ("3", 3), ("2 plates", 2), ("do", 2), ("दो", 2),
                                     ("two", 2), (None, 1), ("some", 1), (0, 1)])
def test_parse_quantity(value, n):
    assert parse_quantity(value) == n


# --- cab booking

def test_cab_shape_and_fare():
    out = CabBooking().fire({"pickup": "Koramangala", "drop": "the airport", "time": "now"})
    assert out["ride_id"].startswith("CAB-")
    assert out["status"] == "driver_assigned"
    assert out["driver"] in fixture("names.json")["drivers"]
    assert 30 < out["distance_km"] < 50
    assert out["fare_inr"] == round(50 + out["distance_km"] * 18)
    assert 3 <= out["eta_minutes"] <= 9


def test_cab_fare_depends_on_the_trip_and_vehicle_only():
    trip = {"pickup": "Koramangala", "drop": "airport"}
    cab = CabBooking()
    fare = cab.fire(trip)["fare_inr"]
    assert cab.fire(trip)["fare_inr"] == fare
    assert cab.fire({"pickup": "कोरमंगला", "drop": "एयरपोर्ट"})["fare_inr"] == fare
    assert cab.fire({**trip, "vehicle": "suv"})["fare_inr"] > fare > cab.fire({**trip, "vehicle": "auto"})["fare_inr"]


def test_later_cab_is_scheduled():
    assert CabBooking().fire({"pickup": "HSR", "drop": "MG Road", "time": "6 pm"})["status"] == "scheduled"


# --- conflict resolution

@pytest.mark.parametrize("issue,category", [
    ("My last order came cold and the driver was rude", "food_quality"),
    ("The driver was rude", "driver_behaviour"),
    ("खाना ठंडा था", "food_quality"),
    ("order bahut der se aaya", "late_delivery"),
    ("you overcharged me", "overcharged"),
    ("one item is missing", "wrong_or_missing_item"),
    ("I am not happy", "other"),
])
def test_conflict_shape_and_category(issue, category):
    out = ConflictResolution().fire({"issue": issue, "order_id": None})
    assert out["ticket_id"].startswith("CR-") and len(out["ticket_id"]) == 11
    assert out["category"] == category
    assert out["resolution"]
    assert out["order_id"] is None


def test_conflict_offers_what_the_user_asked_for():
    out = ConflictResolution().fire({"issue": "it was late", "desired_outcome": "refund", "order_id": "FD-1"})
    assert out["resolution"].startswith("Refund to your")
    assert out["order_id"] == "FD-1"


# --- all services

@pytest.mark.parametrize("cls", [FoodOrdering, CabBooking, ConflictResolution, HumanHandoff])
def test_services_are_deterministic_but_ids_are_unique(cls):
    a, b = cls(), cls()
    first, second = [a.fire({}) for _ in range(5)], [b.fire({}) for _ in range(5)]
    id_key = next(iter(first[0]))
    assert len({r[id_key] for r in first + second}) == 10
    assert [{**r, id_key: None} for r in first] == [{**r, id_key: None} for r in second]


@pytest.mark.parametrize("name,slots,missing", [
    ("food_ordering", {}, ["dish", "quantity", "restaurant"]),
    ("food_ordering", {"dish": "idli", "quantity": 1, "address": "HSR"}, []),
    ("cab_booking", {"drop": "airport", "pickup": None}, ["pickup"]),
    ("conflict_resolution", {"issue": " "}, ["issue"]),
    ("human_handoff", {}, []),
])
def test_missing_slots(name, slots, missing):
    assert services.SERVICES[name].missing(slots) == missing


# --- handoff

def test_demo_script_fires_the_right_endpoints(say):
    steps = [("Mujhe do paneer butter masala order karna hai", "food_ordering"),
             ("Book a cab to the airport", "cab_booking"),
             ("My last order came cold and the driver was rude", "conflict_resolution"),
             ("I want to talk to a real person", "human_handoff")]
    outs = []
    for text, name in steps:
        out = say(text)
        outs.append(finish(say, out) if name in selling.TASKS else out)  # cab and food wait for a yes
    assert [[e["endpoint"] for e in o["fires"]] for o in outs] == [[name] for _, name in steps]
    assert all(o["fires"][0]["status"] == "ok" and o["reply"] for o in outs)
    assert [o["paused"] for o in outs] == [False, False, False, True]


def test_handoff_response_has_a_three_line_summary(say):
    say("Book a cab to the airport")
    out = say("I want to talk to a real person")["fires"][0]["response"]
    assert out["handoff_id"].startswith("HUM-")
    assert 1 <= out["queue_position"] <= 4
    assert out["agent"] in fixture("names.json")["agents"]
    lines = out["summary"].split("\n")
    assert len(lines) == 3
    assert "real person" in lines[0] and "airport" in lines[1]


def test_paused_bot_logs_input_and_stays_silent_until_resumed(say, log_dir):
    say("I want to talk to a real person")
    out = say("book a cab नमस्ते")
    assert (out["reply"], out["fires"], out["paused"]) == (None, [], True)
    *_, line = (log_dir / f"{say.session_id}.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(line)["transcript"] == "book a cab नमस्ते" and json.loads(line)["paused"]

    other = client.post("/api/turn", json={"session_id": "someone-else", "text": "book a cab"}).json()
    assert other["reply"] and not other["paused"]

    r = client.post("/api/resume", json={"session_id": say.session_id})
    assert r.json()["session_id"] == say.session_id and r.json()["paused"] is False
    assert finish(say, say("book a cab to the airport"))["fires"][0]["endpoint"] == "cab_booking"


def test_bot_is_not_paused_when_the_handoff_fails(say, monkeypatch):
    def broken(slots):
        raise RuntimeError("boom")

    monkeypatch.setattr(services.SERVICES["human_handoff"], "fire", broken)
    out = say("I want to talk to a real person")
    assert out["reply"] and not out["paused"]


def test_session_id_cannot_escape_the_log_folder(log_dir):
    body = {"session_id": "../../evil", "text": "I want to talk to a real person"}
    client.post("/api/turn", json=body)
    client.post("/api/turn", json=body)
    client.post("/api/resume", json={"session_id": "../../evil"})
    assert [p.name for p in log_dir.iterdir()] == ["______evil.jsonl"]


def test_resume_needs_a_session():
    assert client.post("/api/resume", json={}).status_code == 422


@pytest.mark.parametrize("make, slots, key", [
    (CabBooking, {"pickup": "Indiranagar", "drop": "airport"}, "ride_id"),
    (FoodOrdering, {"dish": "masala dosa", "quantity": 1, "restaurant": "Udupi Sagar"}, "order_id"),
    (ConflictResolution, {"issue": "it was late"}, "ticket_id"),
    (HumanHandoff, {}, "handoff_id"),
])
def test_separate_servers_never_give_two_bookings_the_same_id(make, slots, key):
    servers = [make() for _ in range(20)]  # each is a server instance that has just started
    ids = [server.fire(slots)[key] for server in servers for _ in range(5)]
    assert len(set(ids)) == 100


def test_an_id_already_in_use_is_not_issued_again(monkeypatch):
    numbers = iter([5, 5, 6])
    monkeypatch.setattr("app.services.base.secrets.randbelow", lambda n: next(numbers))
    cab = CabBooking()
    cab.reserve("CAB-10000005")
    assert cab.new_id() == "CAB-10000006"
