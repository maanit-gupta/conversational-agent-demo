"""Phase 2 tests: the Groq decider, slot filling and handoff rules, with Groq mocked."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, decider
from app.events import bus
from app.server import app

client = TestClient(app)


def action(intent, act, confidence=0.95, hint=None, move="none", **slots):
    return {"intent": intent, "confidence": confidence,
            "slots": {**dict.fromkeys(decider.Slots.model_fields), **slots},
            "missing_slots": [], "action": act, "followup_question_hint": hint, "reason": "test",
            "user_move": move, "choice": None}


@pytest.fixture
def groq(monkeypatch):
    """Queue Groq answers in `groq.answers`; the requests sent land in `groq.requests`."""
    class Fake:
        answers: list = []
        requests: list = []

        def handle(self, request):
            self.requests.append(json.loads(request.content))
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            if isinstance(answer, int):
                return httpx.Response(answer, json={"error": {}})
            content = answer if isinstance(answer, str) else json.dumps(answer)
            return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    fake = Fake()
    fake.answers, fake.requests = [], []
    real = httpx.AsyncClient
    monkeypatch.setattr(config, "GROQ_API_KEY", "test-key")
    monkeypatch.setattr(decider.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(fake.handle), **kw))
    return fake


@pytest.fixture
def published(monkeypatch):
    events = []
    monkeypatch.setattr(bus, "publish", events.append)
    return events


def say(text, session_id="s1"):
    r = client.post("/api/turn", json={"session_id": session_id, "text": text})
    assert r.status_code == 200
    return r.json()


def fired(out):
    return [e["endpoint"] for e in out["fires"]]


# Everything a ride can be asked, already said, and the biggest cab (which has no upgrade):
# the quote is read back straight away.
READY = {"time": "now", "passengers": 1, "budget_inr": 99999, "vehicle": "suv"}


def test_followup_then_quote_then_fire_after_yes(groq, published):
    groq.answers = [
        action("cab_booking", "ask_followup", hint="ask for the pickup location", drop="airport", **READY),
        action("cab_booking", "fire_endpoint", pickup="Koramangala"),  # drop comes from the state
        action("cab_booking", "fire_endpoint", move="accept"),
        action("smalltalk", "chat", hint="say you're welcome"),
    ]
    out = say("book a cab to the airport")
    assert fired(out) == [] and out["reply"] == "Where should the cab pick you up?"  # the server's one question
    out = say("Koramangala")
    assert fired(out) == [] and out["action"] == "confirm"  # every slot is known, but nothing fires yet
    assert "₹" in out["reply"] and "Shall I book it?" in out["reply"]
    out = say("yes please")
    assert fired(out) == ["cab_booking"]
    assert out["fires"][0]["request"] == {"pickup": "Koramangala", "drop": "airport", "payment": "cash", **READY}
    assert fired(say("thanks")) == []

    slots = [e for e in published if e.get("type") == "slots"]
    assert [e["missing_slots"] for e in slots] == [["pickup"], [], [], []]
    assert [e["stage"] for e in slots] == ["collecting", "confirming", "booked", "booked"]
    assert slots[0]["slots"] == {"drop": "airport", "time": "now", "vehicle": "suv"} and slots[0]["session_id"] == "s1"
    assert len([e for e in published if e.get("type") == "timings"]) == 4


def test_groq_sees_state_and_history(groq):
    groq.answers = [action("cab_booking", "ask_followup", drop="airport"),
                    action("cab_booking", "fire_endpoint", pickup="Indiranagar", drop="airport")]
    say("cab to the airport")
    say("Indiranagar")
    sent = json.loads(groq.requests[1]["messages"][1]["content"])
    assert sent["current_task"] == {"intent": "cab_booking", "slots": {"drop": "airport"}}
    assert [m["role"] for m in sent["conversation"]] == ["user", "assistant", "user"]


def test_server_decides_what_is_missing(groq):
    groq.answers = [action("cab_booking", "fire_endpoint", drop="airport")]
    out = say("book a cab to the airport")
    assert fired(out) == [] and out["reply"] == "Where should the cab pick you up?"


def test_intent_switch_resets_slots(groq, published):
    groq.answers = [
        action("cab_booking", "ask_followup", drop="airport"),
        action("food_ordering", "ask_followup", dish="biryani", drop="airport"),
        action("cab_booking", "ask_followup", pickup="home"),
    ]
    for text in ("cab to the airport", "no, order biryani", "actually a cab from home"):
        assert fired(say(text)) == []
    slots = [e for e in published if e.get("type") == "slots"]
    assert slots[1]["slots"] == {"dish": "biryani", "quantity": 1}  # one, unless a number is said
    assert slots[1]["missing_slots"] == ["restaurant"]


    assert slots[2]["slots"] == {"pickup": "home"} and slots[2]["missing_slots"] == ["drop"]


def test_smalltalk_keeps_the_task(groq):
    groq.answers = [action("cab_booking", "ask_followup", drop="airport", **READY),
                    action("smalltalk", "chat"),
                    action("cab_booking", "fire_endpoint", pickup="home"),
                    action("cab_booking", "fire_endpoint", move="accept")]
    say("cab to the airport")
    assert fired(say("how are you?")) == []
    assert fired(say("home")) == []
    assert fired(say("yes")) == ["cab_booking"]


def test_a_repeat_request_is_quoted_and_confirmed_again(groq):
    cab = action("cab_booking", "fire_endpoint", pickup="home", drop="airport", **READY)
    yes = action("cab_booking", "fire_endpoint", move="accept")
    groq.answers = [cab, yes, cab, yes]
    assert fired(say("cab from home to the airport")) == []
    assert fired(say("yes")) == ["cab_booking"]
    out = say("one more please")
    assert fired(out) == [] and out["action"] == "confirm"
    assert fired(say("yes")) == ["cab_booking"]


@pytest.mark.parametrize("answer", [
    action("human_handoff", "handoff"),
    action("human_handoff", "chat", confidence=0.3),
    action("conflict_resolution", "handoff", issue="threatened by the driver"),
])
def test_handoff_when_groq_says_so(groq, answer):
    # Explicit asks, distress and safety/medical/legal matters all arrive this way.
    groq.answers = [answer]
    out = say("I want to talk to a real person")
    assert fired(out) == ["human_handoff"] and out["action"] == "handoff" and out["paused"]
    assert "I want to talk to a real person" in out["fires"][0]["request"]["summary"]
    assert say("hello?")["reply"] is None  # paused: Groq isn't asked either
    assert len(groq.requests) == 1


def test_low_confidence_twice_in_a_row_hands_off(groq):
    unsure = action("food_ordering", "fire_endpoint", confidence=0.3,
                    dish="x", quantity=1, restaurant="y")
    sure = action("smalltalk", "chat")
    groq.answers = [unsure, sure, unsure, unsure]
    assert [fired(say(t)) for t in ("mmf", "hello", "mmf", "grbl")] == [[], [], [], ["human_handoff"]]


@pytest.mark.parametrize("bad", [
    "not json", "{}", 429, 500, httpx.ConnectError("down"),
    {**action("smalltalk", "chat"), "intent": "weather"},
    {**action("smalltalk", "chat"), "confidence": 7},
    action("food_ordering", "fire_endpoint", quantity=0),
])
def test_bad_answer_is_retried_once_then_handed_off(groq, bad):
    groq.answers = [bad, action("smalltalk", "chat")]
    assert fired(say("hi")) == []
    groq.answers = [bad, bad]
    assert fired(say("hi")) == ["human_handoff"]
    assert groq.answers == []
    assert [r["model"] for r in groq.requests] == [config.GROQ_MODEL, config.GROQ_FALLBACK_MODEL] * 2


def test_schema_is_strict_and_matches_the_model():
    for schema, model in ((decider.SCHEMA, decider.Decision),
                          (decider.SCHEMA["properties"]["slots"], decider.Slots)):
        assert schema["additionalProperties"] is False
        assert schema["required"] == list(schema["properties"]) == list(model.model_fields)
