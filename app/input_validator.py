"""Context-aware, zero-cost Voice Input Validation & Classification layer.

Runs deterministically (CPU-only, <1ms) between Speech-to-Text and
conversation state updates so that:
- Environmental noise, TV/chatter, and side conversations never corrupt state.
- Background numbers ("ek do teen saal ka...") never turn into passenger counts.
- Low-confidence background "yes" never confirms/cancels a booking.
- Temporary pauses ("wait a second", "ek minute", "ruko zara") keep memory intact.
- Legitimate short replies ("yes", "no", "skip", "two", "now", "cash", "haan",
  "nahi", "kal") are ALWAYS preserved.
"""

from __future__ import annotations

import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any

# Classifications required by specification
VALID_ANSWER = "VALID_ANSWER"
PARTIAL_ANSWER = "PARTIAL_ANSWER"
USER_CORRECTION = "USER_CORRECTION"
NEW_INTENT = "NEW_INTENT"
BACKGROUND_NOISE = "BACKGROUND_NOISE"
BACKGROUND_SPEECH = "BACKGROUND_SPEECH"
UNRELATED_SPEECH = "UNRELATED_SPEECH"
UNCERTAIN_INPUT = "UNCERTAIN_INPUT"
TEMPORARY_PAUSE = "TEMPORARY_PAUSE"
INTERRUPTION = "INTERRUPTION"
FAREWELL = "FAREWELL"
SILENCE = "SILENCE"

# Low STT confidence threshold for sensitive state-changing actions
LOW_STT_CONFIRM_CONFIDENCE = 0.50
LOW_STT_GENERAL_CONFIDENCE = 0.30

# Short noise / filler / hesitation sounds
_NOISE_ONLY_RE = re.compile(
    r"^[\s.,!?।\-_]*(?:um+|uh+|uhh+|hmm+|hm+|ah+|eh+|er+|oh+|m+|sh+|ss+|zz+|ha+|huh|a|i|o|\d{0})[\s.,!?।\-_]*$",
    re.I,
)
_PUNCT_ONLY_RE = re.compile(r"^[\W_]+$")

# Temporary pause requests ("wait a second", "ek minute", "ruko zara")
_TEMP_PAUSE_RE = re.compile(
    r"\b(?:wait\s+(?:a\s+)?(?:sec(?:ond)?|min(?:ute)?|moment|bit)|"
    r"hold\s+on|one\s+(?:sec(?:ond)?|min(?:ute)?)|give\s+me\s+a\s+(?:sec(?:ond)?|min(?:ute)?)|"
    r"let\s+me\s+(?:think|check)|just\s+a\s+(?:sec(?:ond)?|min(?:ute)?|moment)|"
    r"ek\s+(?:min(?:ute)?|sec(?:ond)?)|ruko\s*(?:zara|jara|na|bhai|ek\s+minute)?|"
    r"thod[ai]\s+der\s+(?:ruk(?:na|o)?|wait)|wait\s+\d+\s*(?:min(?:ute)?s?|sec(?:ond)?s?))\b",
    re.I,
)

# Side conversation addressed to another person nearby
_SIDE_CONVO_RE = re.compile(
    r"\b(?:arey?\s+ruk|main\s+(?:cab|taxi|ride)\s+book\s+kar\s+rah[ai]|"
    r"call\s+pe\s+hoon|phone\s+pe\s+hoon|baat\s+kar\s+rah[ai]\s+hoon|"
    r"mummy|papa|bhai\s+ruk|dost|ek\s+minute\s+ruk|chai\s+bana|"
    r"band\s+karo\s+(?:tv|fan|ac)|darwaza\s+khol|paani\s+la|khana\s+lagao|"
    r"sir\s+iske\s+pass|iske\s+pass\s+bank|saal\s+ka\s+nahi|"
    r"ganda\s+ke\s+liye|kya\s+bol\s+rah[ai]\s+hai|shut\s+up|turn\s+off\s+the\s+tv)\b",
    re.I,
)

# Words strongly indicating unrelated background chatter when asking for passengers/luggage
_PAX_STRONG_RE = re.compile(
    r"\b(?:people|person|pax|passenger|passengers|adult|adults|kid|kids|child|children|"
    r"log|logo|logon|bande|banda|aadmi|jan|jano|members?|family|alone|solo|akela|akele|"
    r"bag|bags|back|backs|luggage|suitcase|suitcases|trolley|samaan|saman|carry|"
    r"no\s+bags?|zero\s+bags?|nothing|none|skip)\b",
    re.I,
)
_BARE_NUMBER_RE = re.compile(
    r"^\W*(?:\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"ek|do|teen|char|chaar|paanch|panch|chhe|che|saat|aath|zero|none|no|skip)\W*$",
    re.I,
)

# Short valid replies that MUST NEVER be rejected
_SHORT_VALID_RE = re.compile(
    r"^\W*(?:yes|yeah|yep|yup|sure|ok|okay|no|nope|nah|skip|now|later|cash|upi|"
    r"haan|han|haa|ha|haanji|ji|nahi|nahin|theek\s+hai|thik\s+hai|abhi|kal|aaj|parso|"
    r"book\s+it|confirm|cancel|proceed|go\s+ahead|auto|mini|sedan|suv|veg|non[\s-]?veg|"
    r"mild|medium|hot|spice|spicy|today|tomorrow|none|nothing|any|anything|kar\s+do|rehne\s+do|"
    r"one|two|three|four|five|six|ek|do|teen|char|paanch|single|solo|alone|\d{1,2})\W*$",
    re.I,
)

_FAREWELL_RE = re.compile(
    r"^\W*(?:no,?\s*thank(?:s|\s+you)(?:\s+then)?|bye|goodbye|that'?s\s+all|"
    r"nothing\s+else|i'?m\s+good|nahi\s+chahiye|bas\s+itna\s+hi|theek\s+hai,?\s*bye|"
    r"rehne\s+do|leave\s+it|ok(?:ay)?,?\s*thanks?)\W*$",
    re.I,
)

_CORRECTION_RE = re.compile(
    r"\b(?:actually|instead|change|make\s+it|update|switch|wrong|not\s+that|correction|sorry\s+i\s+mean)\b",
    re.I,
)

_NEW_INTENT_RE = re.compile(
    r"\b(?:book\s+(?:a\s+)?(?:cab|ride|taxi)|order\s+food|hungry|bhook|track\s+(?:my\s+)?order|"
    r"where\s+is\s+my|complaint|refund|human|agent|customer\s+support|real\s+person|"
    r"help\s+me|support)\b",
    re.I,
)

_EXPECTED_BY_ASK = {
    "pickup": "pickup_location",
    "drop": "destination",
    "terminal": "airport_terminal",
    "passengers": "passenger_and_luggage",
    "luggage": "luggage_count",
    "time": "pickup_time",
    "budget_inr": "budget",
    "payment": "payment_method",
    "dish": "food_dish",
    "quantity": "food_quantity",
    "restaurant": "restaurant_or_address",
    "diet": "diet_or_allergies",
    "spice": "spice_level",
}

_CONFIRM_SENSITIVE_RE = re.compile(
    r"\b(?:yes|yeah|yep|yup|sure|ok|okay|confirm|book\s+it|place\s+order|proceed|go\s+ahead|"
    r"haan|han|kar\s+do|no|nope|nah|cancel|don'?t|nahi|mat|rehne\s+do)\b",
    re.I,
)


@dataclass
class ValidationResult:
    transcript: str
    expectedAnswer: str
    classification: str
    isRelevant: bool
    shouldUpdateState: bool
    shouldGenerateResponse: bool
    shouldContinueListening: bool
    rejectionReason: str | None = None
    confidence: float | None = None
    extractedEntities: dict[str, Any] = field(default_factory=dict)
    latencyMs: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _expected_label(stage: str | None, ask_key: str | None, intent: str | None) -> str:
    if stage == "confirming":
        return "booking_confirmation"
    if stage == "offering":
        return "offer_response"
    if stage == "quoting" and intent == "cab_booking":
        return "vehicle_selection"
    if stage == "quoting" and intent == "food_ordering":
        return "dish_selection"
    if ask_key and ask_key in _EXPECTED_BY_ASK:
        return _EXPECTED_BY_ASK[ask_key]
    return intent or "general_intent"


def validate_transcript(
    transcript: str,
    *,
    intent: str | None = None,
    stage: str | None = None,
    ask_key: str | None = None,
    stt_confidence: float | None = None,
    speaker_match: bool | None = None,
    has_entities: bool = False,
) -> ValidationResult:
    """Validate an incoming STT transcript against conversation context BEFORE updating state."""
    t0 = time.perf_counter()
    raw = (transcript or "").strip()
    expected = _expected_label(stage, ask_key, intent)

    def _done(
        cls: str,
        *,
        relevant: bool,
        update: bool,
        respond: bool,
        listen: bool = True,
        reason: str | None = None,
    ) -> ValidationResult:
        return ValidationResult(
            transcript=raw,
            expectedAnswer=expected,
            classification=cls,
            isRelevant=relevant,
            shouldUpdateState=update,
            shouldGenerateResponse=respond,
            shouldContinueListening=listen,
            rejectionReason=reason,
            confidence=stt_confidence,
            latencyMs=round((time.perf_counter() - t0) * 1000.0, 3),
        )

    # 1. Silence / empty
    if not raw:
        return _done(SILENCE, relevant=False, update=False, respond=False, reason="empty_transcript")

    # 2. Punctuation or filler/hesitation noise ("uh", "hmm", "...")
    if _PUNCT_ONLY_RE.match(raw) or _NOISE_ONLY_RE.match(raw):
        return _done(BACKGROUND_NOISE, relevant=False, update=False, respond=False, reason="filler_or_noise")

    # 3. Confidently identified secondary speaker (when optional speaker verification is enabled)
    if speaker_match is False:
        return _done(BACKGROUND_SPEECH, relevant=False, update=False, respond=False, reason="secondary_speaker")

    # 4. Very low STT confidence → never update state
    if stt_confidence is not None and stt_confidence < LOW_STT_GENERAL_CONFIDENCE:
        return _done(UNCERTAIN_INPUT, relevant=False, update=False, respond=False, reason=f"low_stt_confidence:{stt_confidence:.2f}")

    # 5. Side conversation directed at someone else nearby (checked BEFORE temp pause
    # so "bhai ruk ja ek minute call pe hoon" is silently ignored, not answered).
    if _SIDE_CONVO_RE.search(raw):
        return _done(BACKGROUND_SPEECH, relevant=False, update=False, respond=False, reason="side_conversation_detected")

    # 6. Temporary pause requests ("wait a second", "ek minute", "ruko zara")
    if _TEMP_PAUSE_RE.search(raw) and not _NEW_INTENT_RE.search(raw):
        return _done(TEMPORARY_PAUSE, relevant=True, update=False, respond=True, reason="customer_asked_to_wait")

    # 7. Polite farewell (allow normal farewell handler to end call safely)
    if _FAREWELL_RE.match(raw):
        return _done(FAREWELL, relevant=True, update=True, respond=True, listen=False)

    # 8. Accidental booking confirmation / cancellation protection when STT confidence is weak
    if stage in ("confirming", "offering") and _CONFIRM_SENSITIVE_RE.search(raw):
        if stt_confidence is not None and stt_confidence < LOW_STT_CONFIRM_CONFIDENCE:
            return _done(
                UNCERTAIN_INPUT,
                relevant=False,
                update=False,
                respond=True,
                reason=f"uncertain_confirmation_confidence:{stt_confidence:.2f}",
            )

    # 9. Legitimate short answers ("yes", "no", "skip", "two", "now", "cash", "haan", "nahi", "kal")
    if _SHORT_VALID_RE.match(raw):
        return _done(VALID_ANSWER, relevant=True, update=True, respond=True)

    # 10. Context-specific validation for passenger & luggage (fixes the real failed transcript!)
    words = re.findall(r"[\w\u0900-\u097f]+", raw.lower())
    if ask_key in ("passengers", "luggage") and not _NEW_INTENT_RE.search(raw) and not _CORRECTION_RE.search(raw):
        has_pax_signal = bool(_PAX_STRONG_RE.search(raw)) or bool(_BARE_NUMBER_RE.match(raw))
        # A long sentence (>= 6 words) with NO passenger/luggage words is almost certainly background chatter!
        if len(words) >= 6 and not has_pax_signal:
            return _done(UNRELATED_SPEECH, relevant=False, update=False, respond=False, reason="unrelated_to_passengers_luggage")
        # Even if it contains numbers ("ek do teen"), reject when clearly unrelated background chatter.
        if len(words) >= 7 and not re.search(
            r"\b(?:people|person|pax|passenger|passengers|log|logo|logon|bande|aadmi|family|bag|bags|back|luggage|suitcase|samaan|adult|kid|child)\b",
            raw, re.I,
        ):
            return _done(UNRELATED_SPEECH, relevant=False, update=False, respond=False, reason="numbers_without_passenger_context")

    # 11. Explicit correction / new intent
    if _CORRECTION_RE.search(raw) and has_entities:
        return _done(USER_CORRECTION, relevant=True, update=True, respond=True)
    if _NEW_INTENT_RE.search(raw):
        return _done(NEW_INTENT, relevant=True, update=True, respond=True)

    # 12. Default: allow through as valid answer
    return _done(VALID_ANSWER, relevant=True, update=True, respond=True)
