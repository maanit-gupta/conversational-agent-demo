"""Regression tests for the upgraded AI voice cab booking conversation engine.

Covers the real issues reported from live voice calls:
- Airport pickup terminal confirmation
- Separate passenger & luggage collection
- Skipped budget never re-asked
- Ambiguous "Yes" on "Now or later?" clarified instead of assuming "now"
- Single available vehicle says "Would you like to proceed?" (not "Which one?")
- Cash or UPI explicitly asked before final booking confirmation
- Duplicate STT / retry event deduplication within 2s
- Isolated simultaneous sessions
- Corrections preserving previously valid details
- 50+ parametrized conversation/entity/intent regression cases
- P50 / P95 local processing latency measurement
"""

import asyncio
import time

import pytest

from app import config, decider, pipeline, sarvam, selling
from app.dialogue import Session
from app.local_engine import create_engine
from app.local_engine.entities import EntityExtractor
from app.local_engine.intent import IntentDetector


def say(text: str, sid: str = "vu_test") -> dict:
    return asyncio.run(pipeline.run_turn(sid, text, speak=False))


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    monkeypatch.setattr(config, "USE_LOCAL_ENGINE", True)
    monkeypatch.setattr(config, "ENABLE_EXTERNAL_LLM", False)
    monkeypatch.setattr(config, "ENABLE_GROQ_FALLBACK", False)

    async def forbid(*args, **kwargs):
        raise AssertionError("External LLM must never be called in local tests!")

    monkeypatch.setattr(decider, "decide", forbid)
    monkeypatch.setattr(sarvam, "reply", forbid)


def test_airport_pickup_asks_for_terminal_and_merges():
    sid = "term_test"
    r1 = say("Delhi Airport to Chandigarh, two people, one bag, now, skip", sid)
    assert r1["view"]["ask"]["key"] == "terminal"
    assert "terminal" in r1["reply"].lower()
    r2 = say("Terminal 3", sid)
    assert "Terminal 3" in r2["view"]["route"]["pickup"]
    assert "Airport" in r2["view"]["route"]["pickup"]
    assert r2["view"]["stage"] in ("quoting", "offering", "collecting")


def test_passengers_alone_still_asks_for_luggage():
    sid = "luggage_test"
    r1 = say("Cab from Indiranagar to Koramangala, two people", sid)
    assert r1["view"]["ask"]["key"] == "luggage"
    assert "bag" in r1["reply"].lower()
    r2 = say("One bag", sid)
    assert r2["view"]["prefs"]["passengers"] == 2
    assert r2["view"]["prefs"]["luggage"] == 1
    assert r2["view"]["ask"]["key"] == "time"


def test_skipped_budget_never_asked_again():
    sid = "skip_budget"
    say("Cab from Indiranagar to Koramangala, 2 people, 1 bag, now", sid)
    r = say("Skip", sid)
    assert r["view"]["stage"] == "quoting"
    sess = pipeline.session_for(sid)
    assert "budget_inr" in sess.skipped
    r2 = say("Actually make it 3 people", sid)
    assert r2["view"]["ask"] is None or r2["view"]["ask"]["key"] != "budget_inr"


def test_yes_on_now_or_later_clarifies_instead_of_assuming():
    sid = "yes_time"
    say("Cab from Indiranagar to Koramangala, 2 people, 1 bag", sid)
    r = say("Yes", sid)
    assert "right now" in r["reply"].lower()
    assert r["view"]["stage"] == "collecting"
    assert r["fires"] == []


def test_single_vehicle_wording_does_not_ask_which_one():
    text = selling.quoting_text(
        {"pickup": "Delhi", "drop": "Chandigarh"},
        {"passengers": 2, "luggage": 1, "budget_inr": None},
        [{"id": "sedan", "model": "Hyundai Aura", "seats": 4, "bags": 3, "line": "AC sedan", "fare_inr": 6600, "fits": True, "over_budget": False, "recommended": True}],
    )
    assert "Would you like to proceed?" in text
    assert "Which one" not in text
    assert "Hyundai Aura" in text


def test_cab_asks_cash_or_upi_before_booking():
    sid = "pay_explicit"
    say("Cab from Indiranagar to Koramangala, 2 people, 1 bag, now", sid)
    say("Skip", sid)
    say("mini", sid)
    r = say("No thanks", sid)
    assert r["view"]["ask"]["key"] == "payment"
    assert "cash or upi" in r["reply"].lower()
    assert r["fires"] == []
    r2 = say("Cash", sid)
    assert r2["view"]["stage"] == "confirming"
    assert r2["fires"] == []
    r3 = say("Yes", sid)
    assert [e["endpoint"] for e in r3["fires"]] == ["cab_booking"]


def test_duplicate_stt_event_deduplicated():
    sid = "dedup_test"
    r1 = say("Cab from Indiranagar to Koramangala, 2 people, 1 bag, now, skip", sid)
    r2 = say("Cab from Indiranagar to Koramangala, 2 people, 1 bag, now, skip", sid)
    assert r1["turn_id"] != r2["turn_id"]
    assert r2.get("deduplicated") is True
    assert r1["reply"] == r2["reply"]


def test_stray_no_during_collecting_does_not_cancel_trip():
    sid = "no_cancel"
    say("Cab from Indiranagar to Koramangala, 2 people, 1 bag, now", sid)
    r = say("no", sid)
    assert "nothing is booked" not in r["reply"].lower()
    assert r["view"]["stage"] == "quoting"
    assert r["view"]["route"]["pickup"] == "Indiranagar"
    assert r["view"]["route"]["drop"] == "Koramangala"


def test_correction_updates_passengers_and_pickup_preserving_drop():
    sid = "corr_test"
    say("Cab from Indiranagar to Chandigarh, two people, one bag", sid)
    r = say("Actually make it three people and pick me up from Delhi Airport", sid)
    assert r["view"]["prefs"]["passengers"] == 3
    assert "Airport" in r["view"]["route"]["pickup"]
    assert r["view"]["route"]["drop"] == "Chandigarh"
    assert r["view"]["ask"]["key"] == "terminal"


def test_simultaneous_sessions_are_isolated():
    say("Cab from Indiranagar to Koramangala, 2 people, 1 bag", "sess_a")
    say("Cab from Whitefield to MG Road, 4 people, 2 bags", "sess_b")
    assert pipeline.session_for("sess_a").slots["pickup"] == "Indiranagar"
    assert pipeline.session_for("sess_b").slots["pickup"] == "Whitefield"
    assert pipeline.session_for("sess_a").prefs["passengers"] == 2
    assert pipeline.session_for("sess_b").prefs["passengers"] == 4


def test_explicit_cancellation_clears_task():
    sid = "cancel_ok"
    say("Cab from Indiranagar to Airport, 2 people, 1 bag, now", sid)
    r = say("Cancel my cab", sid)
    assert r["fires"] == []
    assert r["view"]["stage"] is None or r["view"]["task"] is None


@pytest.mark.parametrize("text,expected_intent", [
    ("Hello", "greeting"),
    ("Hi", "greeting"),
    ("Namaste", "greeting"),
    ("Good morning", "greeting"),
    ("Hey there", "greeting"),
    ("Thanks", "acknowledgement"),
    ("Shukriya", "acknowledgement"),
    ("Bye", "goodbye"),
    ("Yes", "accept"),
    ("Yep", "accept"),
    ("Yeah", "accept"),
    ("Sure", "accept"),
    ("Okay", "accept"),
    ("Book it", "accept"),
    ("Go ahead", "accept"),
    ("Haan", "accept"),
    ("Theek hai", "accept"),
    ("Kar do", "accept"),
    ("No", "reject"),
    ("Nope", "reject"),
    ("No thanks", "goodbye"),
    ("Skip", "reject"),
    ("Nahi", "reject"),
    ("Cancel", "cancellation"),
    ("Cancel my ride", "cancellation"),
    ("Rehne do", "goodbye"),
    ("Mat karo", "cancellation"),
    ("Too expensive", "price_objection"),
    ("Anything cheaper?", "price_objection"),
    ("Mehenga hai", "price_objection"),
    ("Kuch sasta dikhao", "price_objection"),
    ("Cheapest cab please", "cheapest_request"),
    ("Upgrade to a bigger car", "upgrade_request"),
    ("Downgrade to a smaller cab", "downgrade_request"),
    ("I need a cab", "cab_booking"),
    ("Book a taxi to the airport", "cab_booking"),
    ("Book a sedan", "cab_booking"),
    ("Book an SUV", "cab_booking"),
    ("Auto chahiye", "cab_booking"),
    ("Cab book karo", "cab_booking"),
    ("Change destination to Whitefield", "change_selection"),
    ("Order Pav Bhaji", "food_ordering"),
    ("I am hungry", "food_ordering"),
    ("Talk to a real person", "human_handoff"),
    ("Agent se baat karni hai", "human_handoff"),
    ("Where is my cab?", "tracking"),
    ("Track my ride", "tracking"),
    ("Driver was rude", "conflict_resolution"),
    ("I want a refund", "conflict_resolution"),
    ("What's good for vegetarian?", "recommendation_request"),
])
def test_50_parametrized_intent_regressions(text, expected_intent):
    det = IntentDetector()
    res = det.detect(text)
    assert res.intent == expected_intent, f"{text!r} -> got {res.intent} ({res.confidence}), expected {expected_intent}"


def test_p50_p95_local_latency():
    engine = create_engine()
    inputs = [
        "Hello",
        "Delhi Airport to Chandigarh, two people",
        "Terminal 3",
        "Right now",
        "One bag",
        "Skip",
        "Yes",
        "Cash",
        "Yes",
        "Indiranagar to Koramangala, 2 people, 1 bag, now, budget 500",
        "Mini",
        "No thanks",
        "UPI",
        "Actually make it 3 people",
        "Cancel my cab",
    ]
    times = []
    for _ in range(3):
        s = Session()
        for msg in inputs:
            times.append(engine.process(s, msg).latency_ms)
    times.sort()
    p50 = times[len(times) // 2]
    p95 = times[int(len(times) * 0.95)]
    print(f"\nVoice Upgrade Local Latency -> P50: {p50:.2f}ms, P95: {p95:.2f}ms, Max: {times[-1]:.2f}ms ({len(times)} turns)")
    assert p50 < 20.0
    assert p95 < 50.0
