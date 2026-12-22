"""The recording behind the Play demo button (scripts/record_guided.py)."""

import json

from fastapi.testclient import TestClient

from app.server import app


def _turns():
    r = TestClient(app).get("/replays/guided.json")
    assert r.status_code == 200
    return r.json()["turns"]


def test_every_turn_has_both_voices_and_no_session_snapshot():
    for turn in _turns():
        assert turn["transcript"] and turn["reply"]
        assert turn["audio"] and turn["customer_audio"]
        assert "state" not in turn  # signed with a server's secret


def test_it_tells_the_whole_story():
    turns = _turns()
    fired = [f for t in turns for f in t["fires"]]
    assert [f["endpoint"] for f in fired] == ["cab_booking", "food_ordering", "human_handoff"]
    assert all(f["status"] == "ok" for f in fired)
    ride, order = fired[0]["request"], fired[1]["request"]
    assert ride["passengers"] == 2 and ride["luggage"] == 1 and ride["budget_inr"]
    assert "nuts" in order["allergies"] and order["payment"] == "upi"
    assert len(order["cart"]["items"]) == 2  # the dish and the add-on
    assert any("expensive" in t["transcript"].lower() for t in turns)
    offers = [t["view"]["offer"] for t in turns if t["view"]["offer"]]
    assert offers[0]["price_inr"] > fired[0]["response"]["fare_inr"]  # the upgrade that was declined
    assert turns[-1]["paused"]


def test_nothing_is_booked_before_a_yes():
    for before, turn in zip(_turns(), _turns()[1:]):
        if any(f["endpoint"] != "human_handoff" for f in turn["fires"]):
            assert before["view"]["stage"] == "confirming" and "yes" in turn["transcript"].lower()
