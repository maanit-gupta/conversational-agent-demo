"""Phase 1 tests. Everything here runs offline."""

import asyncio
import json
import re

import pytest
from fastapi.testclient import TestClient

from app import config, handoff, selling, services
from app.events import bus
from app.pipeline import classify
from app.server import _event_stream, app
from tests.helpers import finish

client = TestClient(app)

# From legacy/sarvam-agent/test_routing.py, plus the PLAN and SPEC demo phrases.
SAMPLES = [
    ("I want to order a chicken biryani from Paradise", "food_ordering"),
    ("Mujhe khana order karna hai", "food_ordering"),
    ("Book a cab from Koramangala to the airport", "cab_booking"),
    ("Need an auto to the railway station", "cab_booking"),
    ("My order came cold and the dessert is missing, I want a refund", "conflict_resolution"),
    ("The cab driver was rude and overcharged me", "conflict_resolution"),
    ("Let me talk to a real person please", "human_handoff"),
    ("What is the meaning of life?", "human_handoff"),
    ("book a cab", "cab_booking"),
    ("Mujhe do paneer butter masala order karna hai", "food_ordering"),
    ("Book a cab to the airport", "cab_booking"),
    ("My last order came cold and the driver was rude", "conflict_resolution"),
    ("I want to talk to a real person", "human_handoff"),
]
EVENT_KEYS = {"id", "ts", "session_id", "endpoint", "status", "latency_ms", "request", "response", "source"}


@pytest.fixture(autouse=True)
def running_bot():
    handoff.resume("s1")  # a handoff in one test must not silence the next


@pytest.mark.parametrize("text,intent", SAMPLES)
def test_classify(text, intent):
    assert classify(text) == intent


@pytest.mark.parametrize("text,intent", SAMPLES)
def test_turn_fires_the_right_endpoint_once(text, intent):
    def say(t):
        return client.post("/api/turn", json={"session_id": "s1", "text": t}).json()

    r = client.post("/api/turn", json={"session_id": "s1", "text": text})
    assert r.status_code == 200
    out = r.json()
    assert out["session_id"] == "s1"
    assert out["reply"]
    if intent in selling.TASKS:  # cab and food are quoted first and fire after a yes
        assert out["fires"] == []
        out = finish(say, out)
    assert [e["endpoint"] for e in out["fires"]] == [intent]
    assert out["fires"][0]["status"] == "ok"
    assert set(out["fires"][0]) == EVENT_KEYS
    assert out["fires"][0]["session_id"] == "s1"


@pytest.mark.parametrize("body", [{"session_id": "s1", "text": "  "}, {"text": "hi"}, {}])
def test_turn_rejects_bad_input(body):
    assert client.post("/api/turn", json=body).status_code == 422


@pytest.mark.parametrize("path,id_key", [
    ("conflict-resolution", "ticket_id"),
    ("food-ordering", "order_id"),
    ("cab-booking", "ride_id"),
    ("human-handoff", "handoff_id"),
])
def test_mock_endpoints_over_http(path, id_key):
    r = client.post(f"/endpoints/{path}", json={})
    assert r.status_code == 200
    assert r.json()[id_key]


def test_failing_endpoint_becomes_an_error_event(monkeypatch):
    def broken(slots):
        raise RuntimeError("boom")

    monkeypatch.setattr(services.SERVICES["cab_booking"], "fire", broken)
    def say(t):
        return client.post("/api/turn", json={"session_id": "s1", "text": t}).json()

    out = finish(say, say("book a cab to the airport"))
    assert out["fires"][0]["status"] == "error"
    assert out["reply"]


def test_event_stream_delivers_fired_events_and_cleans_up():
    async def scenario():
        before = len(bus._subscribers)
        stream = _event_stream()
        assert (await anext(stream)).startswith(":")
        event = services.fire("cab_booking", {"drop": "airport"}, source="test")
        line = await asyncio.wait_for(anext(stream), 1)
        assert line.startswith("data: ") and line.endswith("\n\n")
        assert json.loads(line[len("data: "):]) == event
        await stream.aclose()
        assert len(bus._subscribers) == before

    asyncio.run(scenario())


def test_pages_are_served():
    assert client.get("/").text == client.get("/app/").text
    assert client.get("/agent").status_code == 200
    r = client.get("/classic")
    assert r.status_code == 200
    assert "/api/turn" in r.text and 'EventSource("/events")' in r.text


@pytest.mark.parametrize("flag,key,offline", [
    ("1", "key", True), ("", "", True), ("0", "", True), ("", "key", False), ("0", "key", False),
])
def test_offline_rule(flag, key, offline):
    assert config.is_offline(flag, key) is offline


def test_budget_limit():
    assert config.BUDGET_LIMIT_INR == 900


def test_react_build_is_served_at_app():
    page = client.get("/app/")
    assert page.status_code == 200 and '<div id="root">' in page.text
    assets = re.findall(r'(?:src|href)="(/app/[^"]+)"', page.text)
    assert any(a.endswith(".js") for a in assets) and any(a.endswith(".css") for a in assets)
    for asset in assets:
        assert client.get(asset).status_code == 200, asset
