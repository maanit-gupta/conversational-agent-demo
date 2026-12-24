"""55+ regression tests for Context-Aware Voice Input Validation,
Background Noise/Speech Rejection, Accidental Confirmation Prevention,
Temporary Pause Handling, and Short Valid Response Preservation."""

import asyncio
import statistics
import time

import pytest

from app import dialogue, input_validator, pipeline


# ---- 1. Exact Failed Real-World Transcripts ----

def test_failed_background_chatter_during_passengers_ignored():
    res = input_validator.validate_transcript(
        "Ek do teen saal ka nahi Sir iske pass bank nahi hai ganda ke liye pass.",
        intent="cab_booking",
        stage="collecting",
        ask_key="passengers",
    )
    assert res.classification in (input_validator.BACKGROUND_SPEECH, input_validator.UNRELATED_SPEECH)
    assert res.isRelevant is False
    assert res.shouldUpdateState is False
    assert res.shouldGenerateResponse is False
    assert res.shouldContinueListening is True


def test_side_conversation_during_destination_ignored():
    res = input_validator.validate_transcript(
        "Arey ruk ja main cab book kar raha hoon.",
        intent="cab_booking",
        stage="collecting",
        ask_key="drop",
    )
    assert res.classification == input_validator.BACKGROUND_SPEECH
    assert res.shouldUpdateState is False
    assert res.shouldGenerateResponse is False
    assert res.shouldContinueListening is True


@pytest.mark.parametrize("chatter", [
    "mummy chai bana do please",
    "band karo tv bahut awaaz aa rahi hai",
    "darwaza khol do koi aaya hai",
    "turn off the tv right now",
    "paani la do bhaiya",
    "bhai ruk ja ek minute call pe hoon",
    "papa phone pe baat kar raha hoon",
    "shut up I am talking on the phone",
    "kya bol raha hai samajh nahi aa raha",
    "sir iske pass bank nahi hai",
])
def test_side_conversations_and_tv_rejected(chatter):
    res = input_validator.validate_transcript(
        chatter, intent="cab_booking", stage="collecting", ask_key="drop"
    )
    assert res.shouldUpdateState is False
    assert res.shouldGenerateResponse is False
    assert res.classification == input_validator.BACKGROUND_SPEECH


# ---- 2. Silence, Noise, Fillers ----

@pytest.mark.parametrize("noise", ["", "   ", "...", "???", "uh", "uhh", "hmm", "hm", "ah", "er", "oh", "a"])
def test_silence_and_filler_noise_ignored(noise):
    res = input_validator.validate_transcript(noise, intent="cab_booking", stage="collecting", ask_key="drop")
    assert res.shouldUpdateState is False
    assert res.shouldGenerateResponse is False
    assert res.classification in (input_validator.SILENCE, input_validator.BACKGROUND_NOISE)


# ---- 3. Temporary Pause Expressions ----

@pytest.mark.parametrize("pause_phrase", [
    "Wait a second",
    "hold on",
    "One minute",
    "Ek minute",
    "Ruko zara",
    "Thodi der rukna",
    "Wait 2 minutes, let me think",
    "just a moment",
    "give me a sec",
])
def test_temporary_pause_preserves_state(pause_phrase):
    res = input_validator.validate_transcript(
        pause_phrase, intent="cab_booking", stage="collecting", ask_key="drop"
    )
    assert res.classification == input_validator.TEMPORARY_PAUSE
    assert res.shouldUpdateState is False
    assert res.shouldGenerateResponse is True
    assert res.shouldContinueListening is True


# ---- 4. Legitimate Short Responses ALWAYS Preserved ----

@pytest.mark.parametrize("short_ok", [
    "Yes", "No", "Skip", "Two", "Now", "Cash", "UPI",
    "Haan", "Nahi", "Kal", "Aaj", "Parso", "Abhi",
    "Sure", "Okay", "Theek hai", "Mini", "Sedan", "SUV", "Auto",
    "2", "1", "3", "none", "alone", "solo", "Veg", "Mild", "Hot",
])
def test_legitimate_short_responses_never_rejected(short_ok):
    res = input_validator.validate_transcript(
        short_ok, intent="cab_booking", stage="collecting", ask_key="passengers"
    )
    assert res.shouldUpdateState is True, f"Valid short reply {short_ok!r} wrongly rejected: {res}"
    assert res.shouldGenerateResponse is True


# ---- 5. Valid Passenger & Luggage Answers ----

@pytest.mark.parametrize("pax_reply", [
    "Two people and one bag",
    "Two passengers",
    "Hum teen log hain",
    "Ek bag hai",
    "No luggage",
    "Two",
    "2 people, 1 bag",
    "4 log 2 bag",
])
def test_valid_passenger_luggage_answers_accepted(pax_reply):
    res = input_validator.validate_transcript(
        pax_reply, intent="cab_booking", stage="collecting", ask_key="passengers"
    )
    assert res.shouldUpdateState is True, f"{pax_reply!r} -> {res}"


def test_unrelated_numbers_during_passengers_rejected():
    res = input_validator.validate_transcript(
        "The score is 45 to 32 in the second half today",
        intent="cab_booking",
        stage="collecting",
        ask_key="passengers",
    )
    assert res.shouldUpdateState is False
    assert res.classification == input_validator.UNRELATED_SPEECH


# ---- 6. Accidental Booking Confirmation Prevention ----

def test_low_confidence_yes_during_confirming_does_not_book():
    res = input_validator.validate_transcript(
        "Yes",
        intent="cab_booking",
        stage="confirming",
        stt_confidence=0.38,
    )
    assert res.classification == input_validator.UNCERTAIN_INPUT
    assert res.shouldUpdateState is False
    assert res.shouldGenerateResponse is True


def test_secondary_speaker_saying_yes_ignored():
    res = input_validator.validate_transcript(
        "Yes",
        intent="cab_booking",
        stage="confirming",
        speaker_match=False,
    )
    assert res.classification == input_validator.BACKGROUND_SPEECH
    assert res.shouldUpdateState is False
    assert res.shouldGenerateResponse is False


def test_high_confidence_primary_speaker_yes_allowed():
    res = input_validator.validate_transcript(
        "Yes",
        intent="cab_booking",
        stage="confirming",
        stt_confidence=0.92,
        speaker_match=True,
    )
    assert res.shouldUpdateState is True
    assert res.classification == input_validator.VALID_ANSWER


# ---- 7. End-to-End Pipeline Memory Preservation ----

def test_pipeline_ignores_background_chatter_and_preserves_state():
    sid = "qa_voice_filter_test_1"
    sess = pipeline.session_for(sid)
    sess.clear_task()
    sess.intent = "cab_booking"
    sess.slots = {"pickup": "Chandigarh", "drop": "Delhi"}
    sess.stage = "collecting"
    sess.ask = {"key": "passengers", "text": "How many people are travelling, and how many bags?"}

    out = asyncio.run(pipeline.run_turn(
        sid,
        "Ek do teen saal ka nahi Sir iske pass bank nahi hai ganda ke liye pass.",
    ))
    assert out.get("ignored") is True
    assert out.get("continue_listening") is True
    assert out.get("reply") is None
    assert sess.prefs.get("passengers") is None
    assert sess.prefs.get("luggage") is None
    assert sess.slots == {"pickup": "Chandigarh", "drop": "Delhi"}
    assert sess.stage == "collecting"


def test_pipeline_pause_preserves_pending_question():
    sid = "qa_voice_filter_test_2"
    sess = pipeline.session_for(sid)
    sess.clear_task()
    sess.intent = "cab_booking"
    sess.slots = {"pickup": "Delhi"}
    sess.stage = "collecting"
    sess.ask = {"key": "drop", "text": "Where would you like to go?"}

    out = asyncio.run(pipeline.run_turn(sid, "Ek minute ruko zara"))
    assert out.get("pause_silence") is True
    assert out.get("action") == "pause"
    assert sess.slots == {"pickup": "Delhi"}
    assert sess.ask["key"] == "drop"


def test_pipeline_blocks_uncertain_confirmation_without_booking():
    sid = "qa_voice_filter_test_3"
    sess = pipeline.session_for(sid)
    sess.clear_task()
    sess.intent = "cab_booking"
    sess.slots = {"pickup": "Delhi", "drop": "Agra", "time": "now", "vehicle": "mini"}
    sess.stage = "confirming"
    sess.quote = {"intent": "cab_booking", "fire_slots": dict(sess.slots), "total_inr": 500, "ride": None, "cart": None}

    out = asyncio.run(pipeline.run_turn(sid, "Yes", stt_confidence=0.35))
    assert out.get("fires") == []
    assert sess.stage == "confirming"
    assert out.get("action") == "ask_followup"


# ---- 8. Latency Benchmark ----

def test_validator_latency_under_1ms_p95():
    samples = [
        "Ek do teen saal ka nahi Sir iske pass bank nahi hai ganda ke liye pass.",
        "Arey ruk ja main cab book kar raha hoon.",
        "Two people and one bag",
        "Yes",
        "Skip",
        "Ek minute",
        "Delhi to Chandigarh tomorrow at 4 PM",
    ] * 20
    times_ms = []
    for s in samples:
        t0 = time.perf_counter()
        input_validator.validate_transcript(s, intent="cab_booking", stage="collecting", ask_key="passengers")
        times_ms.append((time.perf_counter() - t0) * 1000.0)
    p50 = statistics.median(times_ms)
    p95 = sorted(times_ms)[int(0.95 * len(times_ms))]
    print(f"\n[VALIDATOR LATENCY] n={len(times_ms)} p50={p50:.3f}ms p95={p95:.3f}ms")
    assert p95 < 1.0
