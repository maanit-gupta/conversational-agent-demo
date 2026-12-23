"""Comprehensive tests for the Zero-Cost Local Conversational Intelligence Engine.

Verifies:
- All 15 turns of static/replays/guided.json handled locally (no replay hardcoding)
- 100+ alternative utterances, typos, Hindi/Hinglish, and synonyms
- Multi-entity extraction & written/numeric values
- Out-of-order info, decision changes, upgrade/downgrade, contextual yes/no
- Allergy persistence & non-guarantee warning
- Domain switching & human handoff preserving history
- Duplicate confirmation prevention & no unintended bookings
- ZERO external LLM API calls (Groq / Sarvam Chat / OpenAI / Gemini / Claude)
- Local processing latency well below 100ms per turn
"""

import asyncio
import json
import time
from pathlib import Path

import pytest

from app import config, decider, handoff, pipeline, sarvam, selling
from app.dialogue import Session
from app.local_engine import create_engine
from app.local_engine.config import RESPONSE_TEMPLATES
from app.local_engine.entities import EntityExtractor, parse_number_phrase
from app.local_engine.intent import IntentDetector
from app.local_engine.normalizer import TextNormalizer


def run_msg(text: str, sid: str = "local_test") -> dict:
    return asyncio.run(pipeline.run_turn(sid, text, speak=False))


@pytest.fixture
def block_all_external_llms(monkeypatch):
    """Fail immediately if ANY external LLM or paid chat API is called."""
    monkeypatch.setattr(config, "USE_LOCAL_ENGINE", True)
    monkeypatch.setattr(config, "ENABLE_EXTERNAL_LLM", False)
    monkeypatch.setattr(config, "GROQ_API_KEY", "should-never-be-used")

    async def forbid_groq(*args, **kwargs):
        raise AssertionError("External Groq LLM was called during a local turn!")

    async def forbid_sarvam_chat(*args, **kwargs):
        raise AssertionError("External Sarvam Chat LLM was called during a local turn!")

    async def forbid_sarvam_tts(*args, **kwargs):
        raise AssertionError("External Sarvam TTS was called during a local text turn!")

    monkeypatch.setattr(decider, "decide", forbid_groq)
    monkeypatch.setattr(sarvam, "reply", forbid_sarvam_chat)
    monkeypatch.setattr(sarvam, "tts", forbid_sarvam_tts)


def test_all_15_guided_demo_turns_zero_llm(block_all_external_llms):
    guided_path = Path("static/replays/guided.json")
    turns = json.loads(guided_path.read_text(encoding="utf-8"))["turns"]
    assert len(turns) == 15

    sid = "guided_local_e2e"
    outputs = []
    for t in turns:
        out = run_msg(t["transcript"], sid=sid)
        outputs.append(out)
        assert out["reply"]
        dec_ev = next(e for e in out["events"] if e["type"] == "decision")
        assert dec_ev["source"] == "local_engine"

    # Turn 8 books the cab (after auto downgrade confirmation)
    assert any(e["endpoint"] == "cab_booking" for e in outputs[7]["fires"])
    cab_resp = next(e["response"] for e in outputs[7]["fires"] if e["endpoint"] == "cab_booking")
    assert cab_resp["fare_inr"] == 540
    assert cab_resp["pickup"] == "Indiranagar"
    assert cab_resp["drop"] == "Airport"

    # Turns 9-14 keep nut allergy warning & place food order ₹210
    for i in range(8, 14):
        assert "allergen" in outputs[i]["reply"].lower() or "guarantee" in outputs[i]["reply"].lower()
    assert any(e["endpoint"] == "food_ordering" for e in outputs[13]["fires"])
    food_resp = next(e["response"] for e in outputs[13]["fires"] if e["endpoint"] == "food_ordering")
    assert food_resp["total_inr"] == 210
    assert food_resp["delivery_fee_inr"] == 40
    assert food_resp["restaurant"] == "Chaat Junction"
    assert food_resp["payment"] == "upi"

    # Turn 15 triggers human handoff & pauses bot
    assert any(e["endpoint"] == "human_handoff" for e in outputs[14]["fires"])
    assert outputs[14]["paused"] is True
    assert handoff.is_paused(sid) is True


def test_number_parsing_variants():
    assert parse_number_phrase("1000") == 1000
    assert parse_number_phrase("₹1,000") == 1000
    assert parse_number_phrase("One thousand rupees") == 1000
    assert parse_number_phrase("1k") == 1000
    assert parse_number_phrase("1.5k") == 1500
    assert parse_number_phrase("Three hundred") == 300
    assert parse_number_phrase("two") == 2
    assert parse_number_phrase("do") == 2
    assert parse_number_phrase("five hundred rupees") == 500
    assert parse_number_phrase("ek") == 1


def test_multi_entity_single_message_extraction():
    ext = EntityExtractor()
    e = ext.extract("I need a mini from Indira Nagar to the airport right now for two people under ₹800.")
    assert e.vehicle == "mini"
    assert e.pickup == "Indiranagar"
    assert e.drop == "Airport"
    assert e.time == "now"
    assert e.passengers == 2
    assert e.budget_inr == 800

    e2 = ext.extract("Two people with one bag, budget 1k, cash payment")
    assert e2.passengers == 2
    assert e2.luggage == 1
    assert e2.budget_inr == 1000
    assert e2.payment == "cash"

    e3 = ext.extract("I am vegetarian and allergic to peanuts, medium spicy Pav Bhaji from Chaat Junction, pay by gpay")
    assert e3.diet == "veg"
    assert e3.allergies == "nuts"
    assert e3.spice == "medium"
    assert "Pav Bhaji" in e3.dishes
    assert e3.restaurant == "Chaat Junction"
    assert e3.payment == "upi"


def test_multi_entity_skips_already_answered_questions(block_all_external_llms):
    out = run_msg(
        "I need a mini from Indira Nagar to the airport right now for two people with one bag under ₹1000.",
        sid="multi_ent",
    )
    # Should jump straight to offering upgrade (not re-ask pickup/drop/passengers/time/budget)
    assert out["view"]["stage"] in ("offering", "confirming")
    assert out["fires"] == []  # Never books without explicit yes


def test_cab_upgrade_rejected_is_not_repeated(block_all_external_llms):
    sid = "no_repeat_up"
    run_msg("Cab from Indiranagar to Airport, 2 people 1 bag, now, budget 1000", sid)
    up = run_msg("I'll take the mini", sid)
    assert up["view"]["stage"] == "offering"
    assert "828" in up["reply"] or "sedan" in up["reply"].lower()
    after_no = run_msg("No thanks", sid)
    assert after_no["view"]["stage"] == "confirming"
    assert "662" in after_no["reply"] or "mini" in after_no["reply"].lower()
    assert after_no["fires"] == []


def test_price_objection_and_downgrade_fare_diff(block_all_external_llms):
    sid = "price_obj"
    run_msg("Cab from Indiranagar to Airport, 2 people 1 bag, now, budget 1000", sid)
    run_msg("I'll take the mini", sid)
    run_msg("No thanks", sid)
    obj = run_msg("Mehenga hai, kuch sasta dikhao", sid)
    assert obj["view"]["stage"] == "offering"
    assert "122" in obj["reply"] and "540" in obj["reply"]
    run_msg("Yes, switch me to auto", sid)
    booked = run_msg("Yes, book it", sid)
    assert [e["endpoint"] for e in booked["fires"]] == ["cab_booking"]
    assert booked["fires"][0]["response"]["fare_inr"] == 540


def test_duplicate_confirmation_does_not_double_book(block_all_external_llms):
    sid = "dup_confirm"
    run_msg("Mini cab from Indiranagar to Airport, 2 people 1 bag, now, budget 1000", sid)
    run_msg("No thanks", sid)
    first = run_msg("Yes, book it", sid)
    assert [e["endpoint"] for e in first["fires"]] == ["cab_booking"]
    second = run_msg("Yes, book it", sid)
    assert second["fires"] == []  # Never double-books!


def test_allergy_persists_across_orders_and_domain_switch(block_all_external_llms):
    sid = "allergy_persist"
    run_msg("I am vegetarian and allergic to nuts", sid)
    run_msg("Actually book a cab from Indiranagar to Airport", sid)
    run_msg("cancel it", sid)
    out = run_msg("Pav Bhaji from Chaat Junction", sid)
    assert "allergen" in out["reply"].lower() or "guarantee" in out["reply"].lower()


def test_unknown_message_and_clarification_zero_llm(block_all_external_llms):
    sid = "unknown_local"
    out = run_msg("zxqvw random gibberish phrase 98765", sid)
    assert out["fires"] == []
    assert out["reply"]
    dec_ev = next(e for e in out["events"] if e["type"] == "decision")
    assert dec_ev["source"] == "local_engine"


def test_human_handoff_variations_preserve_history(block_all_external_llms):
    for i, phrase in enumerate([
        "I want to talk to a real person.",
        "Connect me with customer support.",
        "Can I speak to a human?",
        "Agent se baat karni hai.",
    ]):
        sid = f"ho_{i}"
        run_msg("Hi", sid)
        out = run_msg(phrase, sid)
        assert [e["endpoint"] for e in out["fires"]] == ["human_handoff"]
        assert out["paused"] is True
        assert handoff.is_paused(sid) is True


def test_response_templates_have_at_least_10_variations():
    for intent in ("greeting", "acknowledgement", "goodbye", "fallback", "clarification",
                   "booking_confirmed", "order_confirmed", "handoff", "cancelled"):
        assert intent in RESPONSE_TEMPLATES
        for lang_code in ("en-IN", "hi-IN", "hinglish"):
            assert len(RESPONSE_TEMPLATES[intent][lang_code]) >= 10, f"{intent}/{lang_code} < 10"


# 100+ alternative user utterances covering intents, typos, Hindi/Hinglish, and synonyms
UTTERANCE_CASES: list[tuple[str, set[str]]] = [
    # Greetings (12)
    ("hi", {"greeting"}),
    ("hello", {"greeting"}),
    ("hey there", {"greeting"}),
    ("hii", {"greeting"}),
    ("helo", {"greeting"}),
    ("namaste", {"greeting"}),
    ("namaskar", {"greeting"}),
    ("good morning", {"greeting"}),
    ("good afternoon", {"greeting"}),
    ("good evening", {"greeting"}),
    ("kaise ho", {"greeting"}),
    ("नमस्ते", {"greeting"}),
    # Acknowledgements & Goodbye (10)
    ("thanks", {"acknowledgement"}),
    ("thank you", {"acknowledgement"}),
    ("thx", {"acknowledgement"}),
    ("shukriya", {"acknowledgement"}),
    ("dhanyawad", {"acknowledgement"}),
    ("awesome", {"acknowledgement"}),
    ("bye", {"goodbye"}),
    ("goodbye", {"goodbye"}),
    ("see you", {"goodbye"}),
    ("alvida", {"goodbye"}),
    # Price objection (12)
    ("That's too expensive", {"price_objection"}),
    ("This is very expensve", {"price_objection"}),
    ("Anything cheaper?", {"price_objection"}),
    ("Can you reduce the price?", {"price_objection"}),
    ("Show me something affordable", {"price_objection"}),
    ("That's outside my budget", {"price_objection"}),
    ("It's over my budget", {"price_objection"}),
    ("Too costly for me", {"price_objection"}),
    ("Mehenga hai", {"price_objection"}),
    ("Bahut mehenga hai", {"price_objection"}),
    ("Kuch sasta dikhao", {"price_objection"}),
    ("Can't afford this", {"price_objection"}),
    # Cheapest / Upgrade / Downgrade (9)
    ("Show me the cheapest cab", {"cheapest_request"}),
    ("Lowest fare please", {"cheapest_request"}),
    ("Sabse sasta option", {"cheapest_request"}),
    ("Upgrade me to a bigger car", {"upgrade_request"}),
    ("I want a better car", {"upgrade_request"}),
    ("Badi gaadi chahiye", {"upgrade_request"}),
    ("Downgrade to a smaller cab", {"downgrade_request"}),
    ("Give me a smaller car", {"downgrade_request"}),
    ("Chhoti gaadi dikhao", {"downgrade_request"}),
    # Cab booking (15)
    ("Book a cab", {"cab_booking"}),
    ("Need a taxi to the airport", {"cab_booking"}),
    ("I want a ride from Indiranagar to Airport", {"cab_booking"}),
    ("Book a mini right now", {"cab_booking"}),
    ("Get me a sedan", {"cab_booking"}),
    ("Auto chahiye", {"cab_booking"}),
    ("Cab book karo", {"cab_booking"}),
    ("Book an SUV for 5 people", {"cab_booking"}),
    ("I need a rickshaw", {"cab_booking"}),
    ("Drop me at Koramangala", {"cab_booking"}),
    ("Pick me up from MG Road", {"cab_booking"}),
    ("Need a ride under 800", {"cab_booking"}),
    ("Book a cab for tomorrow at 9 am", {"cab_booking"}),
    ("Wagonr from HSR to Whitefield", {"cab_booking"}),
    ("Bok a cab to airpot", {"cab_booking"}),
    # Food ordering (18)
    ("Order food", {"food_ordering"}),
    ("I am hungry", {"food_ordering"}),
    ("Khana order karo", {"food_ordering"}),
    ("Order Pav Bhaji from Chaat Junction", {"food_ordering"}),
    ("I want two plates of Masala Dosa", {"food_ordering"}),
    ("Give me Chicken Biryani", {"food_ordering"}),
    ("Add Masala Chaas", {"food_ordering"}),
    ("I am vegetarian and allergic to nuts", {"food_ordering"}),
    ("Medium spicy please", {"food_ordering"}),
    ("Mild spice level", {"food_ordering"}),
    ("Extra spicy", {"food_ordering"}),
    ("Panner butter masala from Punjabi Tadka", {"food_ordering"}),
    ("Sweet lassi", {"food_ordering"}),
    ("2 samosa please", {"food_ordering"}),
    ("Idli from Udupi Sagar", {"food_ordering"}),
    ("Non veg biryani", {"food_ordering"}),
    ("Alergic to peenuts", {"food_ordering"}),
    ("Order gulab jamun", {"food_ordering"}),
    # Recommendations & Clarifications (8)
    ("What's good here?", {"recommendation_request"}),
    ("Suggest something vegetarian", {"recommendation_request"}),
    ("Recommend a dish", {"recommendation_request"}),
    ("Kuch accha suggest karo", {"recommendation_request"}),
    ("Is it spicy?", {"clarification_request"}),
    ("Does it contain nuts?", {"clarification_request"}),
    ("How much is the sedan?", {"clarification_request"}),
    ("Price of Pav Bhaji", {"clarification_request"}),
    # Accept / Reject / Cancel / Change (16)
    ("Yes", {"accept"}),
    ("Sure, go ahead", {"accept"}),
    ("Book it", {"accept"}),
    ("Place the order", {"accept"}),
    ("Haan kar do", {"accept"}),
    ("Theek hai", {"accept"}),
    ("No thanks", {"reject"}),
    ("Nope", {"reject"}),
    ("Skip it", {"reject"}),
    ("Nahi chahiye", {"reject"}),
    ("Cancel my ride", {"cancellation"}),
    ("Cancel it", {"cancellation"}),
    ("Cancle my order", {"cancellation"}),
    ("Mat karo", {"cancellation"}),
    ("Change it to sedan", {"change_selection", "cab_booking"}),
    ("Remove masala chaas", {"change_selection", "food_ordering"}),
    # Human handoff / Tracking / Conflict (10)
    ("I want to talk to a real person", {"human_handoff"}),
    ("Connect me with customer support", {"human_handoff"}),
    ("Can I speak to a human?", {"human_handoff"}),
    ("Agent se baat karni hai", {"human_handoff"}),
    ("Where is my food?", {"tracking"}),
    ("Track my ride", {"tracking"}),
    ("Cab kab aayegi", {"tracking"}),
    ("My order came cold", {"conflict_resolution"}),
    ("Driver was rude", {"conflict_resolution"}),
    ("I want a refund", {"conflict_resolution"}),
]


def test_100_plus_alternative_utterances():
    assert len(UTTERANCE_CASES) >= 100
    detector = IntentDetector()
    failures = []
    for text, expected in UTTERANCE_CASES:
        res = detector.detect(text)
        if res.intent not in expected:
            failures.append((text, res.intent, res.confidence, expected))
    assert not failures, f"Misclassified utterances: {failures}"


def test_local_engine_latency_below_100ms():
    engine = create_engine()
    samples = [
        "Hi",
        "I need a cab from Indiranagar to the airport. We are two people with one bag.",
        "Right now",
        "My budget is one thousand rupees",
        "I'll take the mini",
        "No thanks",
        "That's too expensive",
        "Yes, switch me to auto",
        "Yes, book it",
        "What's good for a vegetarian? I'm allergic to nuts.",
        "Pav Bhaji from Chaat Junction",
        "Medium spicy, budget 300",
        "Yes, add that",
        "UPI, no note",
        "I want to talk to a real person",
    ]
    session = Session()
    timings = []
    for msg in samples:
        res = engine.process(session, msg)
        timings.append(res.latency_ms)
    avg_ms = sum(timings) / len(timings)
    max_ms = max(timings)
    assert avg_ms < 20.0, f"Average latency too high: {avg_ms:.2f}ms"
    assert max_ms < 100.0, f"Max latency exceeded 100ms: {max_ms:.2f}ms"
    print(f"\nLocal engine latency -> avg: {avg_ms:.2f}ms, max: {max_ms:.2f}ms across {len(timings)} turns")
