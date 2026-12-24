"""Regression tests for context-aware conversation termination & farewell handling."""

import asyncio

import pytest

from app import config, decider, pipeline, sarvam, tracking


def say(text: str, sid: str = "fw_test") -> dict:
    return asyncio.run(pipeline.run_turn(sid, text, speak=False))


@pytest.fixture(autouse=True)
def local_only(monkeypatch):
    monkeypatch.setattr(config, "USE_LOCAL_ENGINE", True)
    monkeypatch.setattr(config, "ENABLE_EXTERNAL_LLM", False)
    monkeypatch.setattr(config, "ENABLE_GROQ_FALLBACK", False)

    async def forbid(*args, **kwargs):
        raise AssertionError("External LLM must not be called for farewell handling!")

    monkeypatch.setattr(decider, "decide", forbid)
    monkeypatch.setattr(sarvam, "reply", forbid)


@pytest.mark.parametrize("phrase", [
    "No, thank you then.",
    "No thanks.",
    "That's all.",
    "Nothing else.",
    "I'm good.",
    "Okay, bye.",
    "Leave it.",
    "Thanks, goodbye.",
    "Nahi chahiye.",
    "Bas itna hi.",
    "Theek hai, bye.",
    "Rehne do.",
])
def test_closing_expressions_end_conversation_politely(phrase):
    sid = f"fw_{abs(hash(phrase))}"
    r = say(phrase, sid)
    assert r["end_call"] is True, f"Expected end_call=True for {phrase!r}, got {r}"
    assert r["fires"] == []
    assert "how can i help" not in r["reply"].lower()
    assert "?" not in r["reply"]


def test_no_thanks_during_offer_declines_offer_only():
    sid = "fw_offer"
    say("Cab from Indiranagar to Koramangala, 2 people, 1 bag, now", sid)
    say("Skip", sid)
    up = say("mini", sid)
    assert up["view"]["stage"] == "offering"
    after = say("No thanks", sid)
    assert after["end_call"] is False
    assert after["view"]["ask"]["key"] == "payment"


def test_no_with_new_vehicle_continues_booking():
    sid = "fw_sedan"
    say("Cab from Indiranagar to Koramangala, 2 people, 1 bag, now", sid)
    say("Skip", sid)
    r = say("No, I want a sedan.", sid)
    assert r["end_call"] is False
    assert r["view"]["task"] == "cab_booking"
    assert pipeline.session_for(sid).slots.get("vehicle") == "sedan"


def test_no_thanks_switch_to_food():
    sid = "fw_switch_food"
    say("Cab from Indiranagar to Koramangala, 2 people, 1 bag, now", sid)
    r = say("No thanks, can you order food instead?", sid)
    assert r["end_call"] is False
    assert r["view"]["task"] == "food_ordering"


def test_cancel_booking_does_not_end_call():
    sid = "fw_cancel"
    say("Cab from Indiranagar to Koramangala, 2 people, 1 bag, now", sid)
    r = say("Cancel this booking.", sid)
    assert r["end_call"] is False


def test_farewell_never_cancels_confirmed_booking():
    sid = "fw_keep_booked"
    say("Cab from Indiranagar to Koramangala, 2 people, 1 bag, now", sid)
    say("Skip", sid)
    say("mini", sid)
    say("No thanks", sid)
    say("Cash", sid)
    booked = say("Yes", sid)
    assert [e["endpoint"] for e in booked["fires"]] == ["cab_booking"]
    ride_id = booked["fires"][0]["response"]["ride_id"]

    bye = say("That's all, thanks, bye!", sid)
    assert bye["end_call"] is True
    assert bye["fires"] == []
    status = tracking.status(ride_id)
    assert status is not None and status["stage"] != "cancelled"
