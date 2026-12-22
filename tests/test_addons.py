"""Add-on tests: tracking, multi-intent turns, frustration escalation, the human agent desk,
more languages, the decision explainer, replay and session logs. Groq and Sarvam are mocked."""

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, decider, lang, sessionlog, tracking
from app.server import app
from tests.helpers import to_confirm

client = TestClient(app)


def action(intent, act, confidence=0.95, hint=None, frustration=0.1, extra=(), move="none", **slots):
    blank = dict.fromkeys(decider.Slots.model_fields)
    return {"intent": intent, "confidence": confidence, "slots": {**blank, **slots},
            "missing_slots": [], "action": act, "followup_question_hint": hint, "reason": "test",
            "frustration": frustration, "user_move": move, "choice": None,
            "extra_tasks": [{"intent": i, "slots": {**blank, **s}} for i, s in extra]}


@pytest.fixture
def groq(monkeypatch):
    answers = []
    real = httpx.AsyncClient

    def handle(request):
        content = json.dumps(answers.pop(0))
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(config, "GROQ_API_KEY", "test-key")
    monkeypatch.setattr(decider.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))
    return answers


def say(text, sid="a1"):
    r = client.post("/api/turn", json={"session_id": sid, "text": text})
    assert r.status_code == 200, r.text
    return r.json()


def of(out, kind):
    return [e for e in out["events"] if e.get("type") == kind]


# --- multi-intent

# Everything a ride can be asked, already said, and the biggest cab (which has no upgrade):
# the quote is read back straight away.
READY = {"time": "now", "passengers": 1, "budget_inr": 99999, "vehicle": "suv"}


def yes(intent):
    return action(intent, "fire_endpoint", move="accept")


def test_one_message_quotes_two_tasks_one_after_another(groq):
    groq.append(action("food_ordering", "fire_endpoint", dish="masala dosa", quantity=2, restaurant="Udupi Sagar",
                       extra=[("cab_booking", {"pickup": "Koramangala", "drop": "airport", **READY})]))
    out = to_confirm(say("order two masala dosas from udupi sagar and book a cab from koramangala to the airport"))
    assert out["fires"] == [] and out["view"]["task"] == "food_ordering"  # the first is quoted; the second waits
    groq.append(yes("food_ordering"))
    out = say("yes")
    assert [e["endpoint"] for e in out["fires"]] == ["food_ordering"]
    assert out["action"] == "confirm" and out["view"]["task"] == "cab_booking"  # now the cab is quoted
    groq.append(yes("cab_booking"))
    out = say("yes")
    assert [e["endpoint"] for e in out["fires"]] == ["cab_booking"]
    assert {t["kind"] for t in of(out, "tracking")} == {"cab_booking"}


def test_second_task_missing_slots_is_asked_for_next(groq):
    groq.append(action("food_ordering", "fire_endpoint", dish="biryani", quantity=1, restaurant="Nawabi",
                       extra=[("cab_booking", {"drop": "home", **READY})]))
    assert to_confirm(say("order a biryani from nawabi and book a cab home after"))["action"] == "confirm"
    groq.append(yes("food_ordering"))
    out = say("yes")
    assert [e["endpoint"] for e in out["fires"]] == ["food_ordering"]
    assert out["action"] == "ask_followup" and out["intent"] == "cab_booking"
    assert of(out, "slots")[0]["missing_slots"] == ["pickup"]
    groq.append(action("cab_booking", "fire_endpoint", pickup="Indiranagar", drop="home", **READY))
    assert say("from indiranagar")["fires"] == []
    groq.append(yes("cab_booking"))
    assert [e["endpoint"] for e in say("yes")["fires"]] == ["cab_booking"]


def test_complete_extra_task_fires_while_main_waits_is_not_lost(groq):
    groq.append(action("cab_booking", "ask_followup", drop="airport", **READY,
                       extra=[("conflict_resolution", {"issue": "cold food"})]))
    out = say("book a cab to the airport, and my food was cold")
    assert out["fires"] == [] and out["action"] == "ask_followup"
    groq.append(action("cab_booking", "fire_endpoint", pickup="HSR", drop="airport"))
    assert say("from HSR")["fires"] == []
    groq.append(yes("cab_booking"))
    assert [e["endpoint"] for e in say("yes")["fires"]] == ["cab_booking", "conflict_resolution"]


def test_declining_the_first_quote_moves_on_to_the_next_task(groq):
    groq.append(action("food_ordering", "fire_endpoint", dish="dosa", quantity=1, restaurant="Udupi Sagar",
                       extra=[("conflict_resolution", {"issue": "cold food"})]))
    to_confirm(say("one dosa from udupi sagar, and my last order was cold"))
    groq.append(action("food_ordering", "chat", move="decline"))
    out = say("no, never mind")
    assert [e["endpoint"] for e in out["fires"]] == ["conflict_resolution"]


# --- frustration

def test_one_furious_message_hands_off(groq):
    groq.append(action("conflict_resolution", "fire_endpoint", frustration=0.92, issue="third late order"))
    out = say("This is the third time! Useless service!")
    assert [e["endpoint"] for e in out["fires"]] == ["human_handoff"] and out["paused"]
    fr = of(out, "frustration")[0]
    assert fr["value"] == 0.92 and fr["escalated"]


def test_two_angry_messages_in_a_row_hand_off(groq):
    groq.append(action("conflict_resolution", "ask_followup", frustration=0.65))
    assert not say("my order is wrong again")["paused"]
    groq.append(action("conflict_resolution", "fire_endpoint", frustration=0.7, issue="wrong order"))
    out = say("why does this keep happening")
    assert out["paused"] and [e["endpoint"] for e in out["fires"]] == ["human_handoff"]


def test_calm_after_angry_resets(groq):
    groq.append(action("smalltalk", "chat", frustration=0.65))
    say("ugh")
    groq.append(action("smalltalk", "chat", frustration=0.1))
    say("ok thanks")
    groq.append(action("smalltalk", "chat", frustration=0.65))
    assert not say("hmm")["paused"]


# --- tracking

def test_tracking_moves_through_stages():
    t = tracking.start("s", "food_ordering", {"order_id": "FD-1", "eta_minutes": 30,
                                              "items": [{"name": "Dosa", "quantity": 2}], "restaurant": "Udupi"}, now=0)
    assert t["stage"] == "confirmed" and t["minutes_left"] == 30 and "2 × Dosa" in t["title"]
    mid = tracking.status("FD-1", now=30 * 60 / tracking.DEMO_SPEED * 0.6)
    assert mid["stage"] == "picked_up" and not mid["done"]
    end = tracking.status("FD-1", now=30 * 60 / tracking.DEMO_SPEED)
    assert end["stage"] == "delivered" and end["done"] and end["minutes_left"] == 0


def test_where_is_my_food_tracks_the_latest_order(groq):
    groq.append(action("food_ordering", "fire_endpoint", dish="dosa", quantity=1, restaurant="Udupi Sagar"))
    to_confirm(say("one dosa from udupi sagar"))
    groq.append(yes("food_ordering"))
    order = say("yes")["fires"][0]["response"]["order_id"]
    groq.append(action("tracking", "track"))
    out = say("where is my food?")
    assert out["action"] == "track" and of(out, "tracking")[0]["item_id"] == order
    assert order in client.get(f"/api/track/{order}").json()["id"]
    assert client.get("/api/track/NOPE").status_code == 404
    assert client.get("/api/track", params={"session_id": "a1"}).json()["items"][0]["id"] == order


def test_tracking_with_nothing_placed_says_so(groq):
    groq.append(action("tracking", "track"))
    out = say("where is my cab", sid="empty")
    assert out["action"] == "track" and "can't find" in out["reply"]


# --- human desk

def test_agent_takes_over_and_hands_back():
    say("I want to talk to a real person", sid="d1")
    cases = client.get("/api/desk").json()["cases"]
    assert cases[0]["session_id"] == "d1" and cases[0]["status"] == "waiting"
    say("hello? anyone there", sid="d1")
    case = client.get("/api/desk/d1").json()
    assert case["messages"][-1] == {**case["messages"][-1], "from": "user", "text": "hello? anyone there"}
    msg = client.post("/api/desk/d1/reply", json={"text": "Hi, Priya here. Looking into it."}).json()
    got = client.get("/api/messages", params={"session_id": "d1"}).json()
    assert got["paused"] and got["messages"][0]["text"] == "Hi, Priya here. Looking into it."
    assert client.get("/api/messages", params={"session_id": "d1", "after": msg["ts"]}).json()["messages"] == []
    client.post("/api/desk/d1/release")
    assert not client.get("/api/messages", params={"session_id": "d1"}).json()["paused"]
    assert client.post("/api/desk/d1/reply", json={"text": "late"}).status_code == 409
    assert say("book a cab", sid="d1")["reply"]


def test_agent_page_and_unknown_case():
    assert "Agent desk" in client.get("/agent").text
    assert client.get("/api/desk/nobody").status_code == 404


# --- languages

@pytest.mark.parametrize("text,code", [
    ("Book a cab to the airport", "en-IN"), ("Mujhe cab chahiye", "hinglish"), ("मुझे टैक्सी चाहिए", "hi-IN"),
    ("எனக்கு ஒரு கேப் வேண்டும்", "ta-IN"), ("আমার একটা ক্যাব চাই", "bn-IN"), ("నాకు క్యాబ్ కావాలి", "te-IN"),
    ("ನನಗೆ ಕ್ಯಾಬ್ ಬೇಕು", "kn-IN"), ("മലയാളം", "ml-IN"), ("મને કેબ જોઈએ", "gu-IN"), ("ਮੈਨੂੰ ਕੈਬ ਚਾਹੀਦੀ ਹੈ", "pa-IN"),
    ("ମୋତେ କ୍ୟାବ ଦରକାର", "od-IN"), ("मला कॅब पाहिजे आहे", "mr-IN"),
])
def test_language_detection(text, code):
    assert lang.detect(text) == code
    assert lang.speaker(code) and lang.tts_code(code) != "hinglish"


def test_stt_code_is_trusted_but_romanised_hindi_is_hinglish():
    assert lang.normalise("ta-IN", "anything") == "ta-IN"
    assert lang.normalise("hi-IN", "mujhe cab chahiye") == "hinglish"
    assert lang.normalise(None, "मुझे") == "hi-IN"


def test_turn_reports_language_and_decision():
    out = say("எனக்கு ஒரு cab வேண்டும்", sid="ta")
    assert out["language"] == "ta-IN" and of(out, "language")[0]["name"] == "Tamil"
    d = of(out, "decision")[0]
    assert d["source"] == "stub" and d["final_action"] == "ask_followup"  # no destination yet


def test_decision_event_carries_groq_json(groq):
    groq.append(action("cab_booking", "ask_followup", drop="airport", hint="ask for pickup"))
    d = of(say("cab to airport", sid="dj"), "decision")[0]
    assert d["source"] == "groq" and d["json"]["slots"]["drop"] == "airport" and d["json"]["frustration"] == 0.1


def test_schema_has_the_addon_fields():
    props = decider.SCHEMA["properties"]
    assert set(props["required"] if "required" in props else decider.SCHEMA["required"]) >= {"frustration", "extra_tasks"}
    assert "tracking" in props["intent"]["enum"] and "track" in props["action"]["enum"]
    assert props["extra_tasks"]["items"]["additionalProperties"] is False


# --- replay and logs

def test_replay_file_is_served_and_safe():
    r = client.get("/replays/demo.json")
    assert r.status_code == 200 and r.json()["turns"]
    assert client.get("/replays/..%2F..%2Fapp%2Fconfig.py").status_code == 404


def test_session_log_has_every_turn_and_no_keys(monkeypatch):
    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    monkeypatch.setattr(config, "SARVAM_API_KEY", "sk_secret_value_123456")
    say("book a cab", sid="log1")
    say("my food was cold sk_secret_value_123456", sid="log1")
    turns = client.get("/api/session/log1/log").json()["turns"]
    assert [t["action"] for t in turns] == ["ask_followup", "fire_endpoint"]
    assert {"transcript", "action_json", "endpoints", "reply", "timings", "cost_inr", "language"} <= set(turns[0])
    raw = sessionlog.path_for("log1").read_text()
    assert "sk_secret_value_123456" not in raw and "[redacted]" in raw


def test_codemix_transcript_is_hinglish():
    assert lang.normalise("hi-IN", "मुझे खाना order करना है") == "hinglish"
    assert lang.normalise("hi-IN", "मुझे खाना चाहिए") == "hi-IN"


def test_tracking_events_keep_their_own_event_ids(groq):
    groq.append(action("food_ordering", "fire_endpoint", dish="dosa", quantity=1, restaurant="Udupi Sagar"))
    to_confirm(say("one dosa", sid="ids"))
    groq.append(yes("food_ordering"))
    first = of(say("yes", sid="ids"), "tracking")[0]
    groq.append(action("tracking", "track"))
    second = of(say("where is it", sid="ids"), "tracking")[0]
    assert first["item_id"] == second["item_id"] and first["id"] != second["id"]


def test_paragraph_summary_becomes_three_lines(monkeypatch):
    import asyncio
    from app import sarvam

    async def fake_chat(*a, **kw):
        return "Wants a person. Ordered food FD-1 and a cab. Angry about delays! Wants a refund."
    monkeypatch.setattr(sarvam, "_chat", fake_chat)
    lines = asyncio.run(sarvam.handoff_summary("s", [])).splitlines()
    assert len(lines) == 3 and lines[2] == "Angry about delays! Wants a refund."
