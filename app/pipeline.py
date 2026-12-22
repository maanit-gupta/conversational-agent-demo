"""One conversation turn: decide, fire, reply, speak.

Groq decides (app/decider.py) and app/dialogue.py applies the slot, quote, handoff,
frustration and multi-task rules: a cab or food request is quoted and fires only after
a yes. Button taps (app/actions.py) take the same path without Groq. Sarvam writes the
reply and speaks it (app/sarvam.py); offline or past the ₹900 stop, template text stands
in and there is no audio. Without a GROQ_API_KEY, keyword rules stand in for Groq.

Every response carries `view` (what the screen draws) and `state` (a signed snapshot of
the session, app/state.py, which the browser sends back so the conversation survives a
server instance changing).

Every event of a turn goes out on the SSE bus and also comes back in the turn's
own response, so the page works where streaming doesn't (serverless).
"""

import json
import re
import time
import uuid

from app import (actions, budget, config, decider, desk, handoff, lang, phrases, sarvam, selling,
                 services, sessionlog, state as saved_state, tracking)
from app.decider import Decision, Slots
from app.dialogue import Session, Step, step
from app.events import bus
from app.services.food_ordering import _NUMBER_WORDS

# Order matters: handoff and conflict come first, so "my cab driver was rude"
# is a complaint and not a new booking.
_RULES = [
    ("human_handoff", r"\b(human|real person|agent|representative|manager|talk to (someone|a person)|emergency|unsafe|police|ambulance|insaan)\b"),
    ("tracking", r"\b(where is my|where's my|track|status of|kab aayega|kab aayegi|kahan hai)\b"),
    ("conflict_resolution", r"\b(refund|complain\w*|dispute|wrong|late|cold|missing|rude|overcharg\w*|charged|cancel\w* my|not deliver\w*|never (came|arrived)|bad|problem|issue|galat|shikayat|paise wapas)\b"),
    ("cab_booking", r"\b(cab|taxi|ride|uber|ola|auto|rickshaw|pick ?up|drop|airport|station)\b"),
    ("food_ordering", r"\b(order|food|hungry|pizza|biryani|burger|dosas?|menu|restaurant|dinner|lunch|breakfast|khana|deliver)\b"),
]

_REPLIES = {
    "conflict_resolution": "Sorry about that. I've opened ticket {ticket_id}. {resolution}.",
    "food_ordering": "Your order {order_id} is confirmed and should arrive in about {eta_minutes} minutes.",
    "cab_booking": "Booked! {driver} in {vehicle} will reach you in about {eta_minutes} minutes.",
    "cab_later": "Booked! {driver} in {vehicle} will pick you up at {time}.",
    "human_handoff": "Connecting you to a person now. You're number {queue_position} in the queue.",
}


def match(text: str) -> str | None:
    """The intent whose keywords the text has, or None."""
    text = text.lower()
    return next((intent for intent, pattern in _RULES if re.search(pattern, text)), None)


def classify(text: str) -> str:
    """Pick an intent by keyword. No match goes to a human."""
    return match(text) or "human_handoff"


_END = r"(?=[\s.,!?]|$)"
_TOO_EXPENSIVE = re.compile(r"too (expensive|costly|much)|cheaper|mehe?nga|sasta|महंगा|महँगा|सस्ता", re.I)
_CANCEL = re.compile(r"^\W*cancel\W*(it|that)?\W*$|\bcancel\b.*\b(cab|ride|taxi|order|food)\b|"
                     r"\b(cab|ride|taxi|order|food)\b.*\bcancel\b|कैंसल", re.I)
_CHANGE = re.compile(r"\bchange\b.*?\b(drop|pick ?up)\b.*?\bto\s+(?:the\s+)?(.+?)[.?!]*$", re.I)
_YES = re.compile(r"^\W*(yes|yeah|yep|yup|sure|ok|okay|go ahead|book it|confirm|confirmed|please do|do it|"
                  r"haan|han|haa|ha|theek hai|thik hai|kar do|ji|हाँ|हां|जी|ठीक है|कर दो)" + _END, re.I)
_NO = re.compile(r"^\W*(no|nope|nah|not now|don't|dont|cancel|nahi|nahin|mat|नहीं|नही|रहने दो)" + _END, re.I)
_REMOVE = re.compile(r"^\W*(?:please )?(?:remove|take off|drop|hata do)\b(.*)", re.I)
_RECOMMEND = re.compile(r"what'?s good|what is good|recommend|suggest|kya accha|क्या अच्छा", re.I)
_QUESTION = re.compile(r"^\W*(is|does|are|how)\b.*\b(spicy|hot|veg|contain|have|nuts?|dairy|gluten)\b|कितना तीखा", re.I)
_NUMBER = re.compile(r"^\W*(\d{1,2}|" + "|".join(w for w in _NUMBER_WORDS if w.isascii()) + r")\W*$", re.I)


def _number(text: str) -> int | None:
    m = _NUMBER.match(text)
    return None if not m else int(m[1]) if m[1].isdigit() else _NUMBER_WORDS[m[1].lower()]


def _stub_slots(intent: str, text: str) -> dict:
    """Crude slots from the words, for running without a Groq key."""
    if intent == "cab_booking":
        trip = re.search(r"\bfrom\s+(.+?)\s+to\s+(?:the\s+)?(.+?)[.?!]*$", text, re.I)
        if trip:
            return {"pickup": trip[1], "drop": trip[2]}
        to = re.search(r"\bto\s+(?:the\s+)?(.+?)[.?!]*$", text, re.I)
        return {"pickup": "Current location", **({"drop": to[1]} if to else {})}
    if intent == "food_ordering":
        dish = text if services.SERVICES["food_ordering"].dish_names(text) else None
        return {"address": "Saved address", **({"dish": dish} if dish else {})}
    if intent == "conflict_resolution":
        return {"issue": text}
    return {}


def _stub_food_answer(key: str, text: str) -> tuple[dict, str]:
    """Slots and move from an answer to one of the food questions."""
    low = text.lower().strip()
    if key == "allergy":
        return {}, "accept" if _YES.match(low) or "keep" in low else "decline" if _NO.match(low) else "none"
    if key == "diet":
        out = {}
        if re.search(r"\bno allerg|\bnot allergic\b", low):
            out["allergies"] = "none"
        elif said := re.search(r"(?:allergic to|allergy to)\s+(.+?)[.!?]*$", low):
            out["allergies"] = said[1]
        if re.search(r"non[- ]?veg|नॉन", low):
            out["diet"] = "nonveg"
        elif re.search(r"\bveg|शाकाहारी|वेज", low):
            out["diet"] = "veg"
        return out, "decline" if not out and (_NO.match(low) or "skip" in low) else "none"
    if key == "spice":
        level = next((v for v, pattern in (("mild", r"mild|kam|कम"), ("medium", r"medium"),
                                           ("hot", r"hot|spicy|teekha|तीखा")) if re.search(pattern, low)), None)
        if level:
            return {"spice": level}, "none"
    if key == "payment":
        if (n := _number(low)) is not None:
            return {"quantity": n}, "none"
        if method := re.search(r"\b(upi|cash)\b", low):
            return {"payment": method[1]}, "none"
        if not (_NO.match(low) or _YES.match(low) or "skip" in low):
            return {"note": text}, "none"
    return {}, "decline" if _NO.match(low) or _YES.match(low) or "skip" in low else "none"


def _stub_food(session: Session, text: str) -> tuple[dict, str, str | None] | None:
    """(slots, move, choice) for what only a food order hears, or None."""
    menu = services.SERVICES["food_ordering"]
    ordering = session.intent == "food_ordering"
    if _RECOMMEND.search(text) and session.intent in (None, "food_ordering"):
        return {}, "recommend", None
    named = menu.dish_names(text)
    if _QUESTION.search(text) and (named or ordering):
        return {}, "question", named[0] if named else None
    if not ordering:
        return None
    if session.cart and (cut := _REMOVE.match(text)) and menu.dish_names(cut[1]):
        return {}, "cancel", menu.dish_names(cut[1])[0]
    if session.cart and _TOO_EXPENSIVE.search(text):
        return {}, "too_expensive", None
    if session.stage == "quoting":
        if restaurant := menu.choice(text):
            return restaurant, "none", None
        if named:
            return {"dish": named[0]}, "none", named[0]
    return None


def _stub_answer(key: str, text: str) -> tuple[dict, str]:
    """Slots and move from an answer to one of the optional cab questions."""
    low = text.lower().strip()
    if key == "time":
        return ({"time": "now" if re.search(r"\b(now|abhi)\b|अभी", low) else text}, "none")
    if _NO.match(low) or re.search(r"\bskip\b", low):
        return {}, "decline"
    words = {w: n for w, n in _NUMBER_WORDS.items() if w.isascii()}
    number = r"(\d{1,5}|" + "|".join(words) + r")"
    value = lambda s: int(s) if s.isdigit() else words[s]
    if key == "budget_inr":
        m = re.search(r"\d{2,5}", low.replace(",", ""))
        return ({"budget_inr": int(m[0])} if m else {}), "none"
    out = {}
    if bags := re.search(number + r"\s*(?:bag|suitcase|luggage)", low):
        out["luggage"], low = value(bags[1]), low[:bags.start()] + low[bags.end():]
    elif re.search(r"\bno (bags?|luggage)\b", low):
        out["luggage"] = 0
    if re.search(r"\b(just me|only me|alone|myself)\b", low):
        out["passengers"] = 1
    elif (people := re.search(r"\b" + number + r"\b", low)) and value(people[1]) >= 1:
        out["passengers"] = value(people[1])
    return out, "none"


def _stub_decision(session: Session, text: str) -> Decision:
    """What Groq would have said, from keywords: yes, no and number replies to a quote, an
    answer to the question just asked, or a new request."""
    def decision(intent, action, slots=None, move="none", choice=None):
        return Decision(intent=intent, confidence=1.0, slots=Slots(**{**dict.fromkeys(Slots.model_fields), **(slots or {})}),
                        missing_slots=[], action=action, followup_question_hint=None, reason="Keyword match.",
                        user_move=move, choice=choice)

    if _CANCEL.search(text):
        if re.search(r"\b(cab|ride|taxi)\b", text, re.I):
            about = "cab_booking"
        elif re.search(r"\b(order|food)\b", text, re.I):
            about = "food_ordering"
        else:
            about = session.intent if session.intent in selling.TASKS else "smalltalk"
        return decision(about, "chat", move="cancel")
    if food := _stub_food(session, text):
        slots, move, chosen = food
        return decision("food_ordering", "ask_followup", slots, move, chosen)
    if session.intent is None and (change := _CHANGE.search(text)):
        return decision("cab_booking", "fire_endpoint",
                        {"drop" if change[1].lower() == "drop" else "pickup": change[2]}, move="change")
    if session.intent == "cab_booking" and session.stage in ("quoting", "offering", "confirming"):
        if _TOO_EXPENSIVE.search(text):
            return decision(session.intent, "chat", move="too_expensive")
        if chosen := services.SERVICES["cab_booking"].choice(re.sub(r"[^\w\s]", " ", text).strip()):
            return decision(session.intent, "fire_endpoint", chosen)
    if session.stage in ("quoting", "offering"):
        if _YES.match(text):
            return decision(session.intent, "fire_endpoint", move="accept")
        if _NO.match(text):
            return decision(session.intent, "chat", move="decline")
    if session.stage == "confirming" and session.quote:
        if _YES.match(text):
            return decision(session.intent, "fire_endpoint", move="accept")
        if _NO.match(text):
            return decision(session.intent, "chat", move="decline")
        if session.intent == "food_ordering" and (n := _number(text)):
            return decision(session.intent, "fire_endpoint", {"quantity": n})
    found = match(text) or ("food_ordering" if services.SERVICES["food_ordering"].dish_names(text) else None)
    if session.stage == "collecting" and session.ask and found in (None, session.intent):
        key = session.ask["key"]
        if session.intent == "food_ordering" and key in ("allergy", "diet", "spice", "budget_inr", "payment"):
            slots, move = (_stub_answer if key == "budget_inr" else _stub_food_answer)(key, text)
            return decision(session.intent, "ask_followup", slots, move)
        if key in selling.OPTIONAL:
            slots, move = _stub_answer(key, text)
            return decision(session.intent, "ask_followup", slots, move)
        if key == "address" and (restaurant := services.SERVICES["food_ordering"].choice(text)):
            return decision(session.intent, "ask_followup", restaurant)
        return decision(session.intent, "ask_followup", {key: text})
    intent = found or "human_handoff"
    if intent == "human_handoff":
        return decision(intent, "handoff")
    if intent == "tracking":
        return decision(intent, "track")
    slots = _stub_slots(intent, text)
    for key in ("pickup", "address"):  # a stand-in value never replaces what the customer already said
        if session.intent == intent and session.slots.get(key):
            slots.pop(key, None)
    return decision(intent, "fire_endpoint", slots)


_sessions: dict[str, Session] = {}


def session_for(session_id: str) -> Session:
    return _sessions.setdefault(session_id, Session())


def touch(session_id: str) -> None:
    """Something changed this session outside a turn (the agent desk wrote or handed back).
    A newer revision makes the server's copy win over a snapshot the browser still holds."""
    if session_id in _sessions:
        _sessions[session_id].revision += 1


async def resume(session_id: str, state: str | None = None) -> dict:
    """The customer goes back to the bot. `state` lets a server that never saw the handoff do it:
    the snapshot returned says the bot is no longer paused."""
    session = session_for(session_id)
    async with session.lock:
        saved_state.restore(session_id, session, state)
        handoff.resume(session_id)
        desk.close(session_id)
        session.revision += 1
        return {"session_id": session_id, "paused": False, **_envelope(session_id, session)}


class Turn:
    """Collects one turn's events while publishing them."""

    def __init__(self, session_id: str):
        self.session_id, self.events = session_id, []

    def emit(self, type_: str | None, **fields) -> dict:
        event = {"id": f"evt_{uuid.uuid4().hex[:10]}", "ts": time.time(), "session_id": self.session_id,
                 **({"type": type_} if type_ else {}), **fields}
        bus.publish(event)
        self.events.append(event)
        return event

    def add(self, event: dict) -> None:
        """An event something else already published, such as an endpoint fire."""
        self.events.append(event)


def _template_reply(result: Step, fired: list[dict], tracked: dict | None) -> str:
    if result.action == "track":
        if not tracked:
            return "I can't find a recent order or ride to track yet."
        return f"{tracked['label']}: {tracked['title']}. About {tracked['minutes_left']} minutes left."
    lines = []
    for event in fired:
        if event["status"] == "ok":
            scheduled = event["response"].get("status") == "scheduled"
            lines.append(_REPLIES["cab_later" if scheduled else event["endpoint"]].format(**event["response"]))
        else:
            lines.append("Sorry, something went wrong. Please try again.")
    if result.action in ("ask_followup", "confirm", "chat"):
        text = result.question  # the hint is for Sarvam, not for the customer
        if result.note:
            lines.append(result.note)
        if text:
            lines.append(text)
        elif result.action == "ask_followup":
            lines.append("Could you tell me a bit more?")
    if not lines:
        return "How can I help? I can order food, book a cab or sort out a complaint."
    return " ".join(lines)


def _tracking_fields(status: dict) -> dict:
    """A tracking status as event fields: the item's own id goes in item_id, not over the event id."""
    return {**{k: v for k, v in status.items() if k not in ("type", "session_id", "id")}, "item_id": status["id"]}


def _credits(turn: Turn) -> None:
    turn.emit("credits", session_inr=round(budget.ledger.session(turn.session_id), 4),
              total_inr=round(budget.ledger.total, 4), limit_inr=config.BUDGET_LIMIT_INR)


async def _sarvam(turn: Turn, fallback, call, *args):
    """Run a Sarvam call; on offline, budget stop or failure, use the fallback."""
    try:
        return await call(turn.session_id, *args), True
    except budget.BudgetStop:
        turn.emit("budget_stop", total_inr=round(budget.ledger.total, 4), limit_inr=config.BUDGET_LIMIT_INR)
    except sarvam.Unavailable:
        pass
    return fallback, False


def _envelope(session_id: str, session: Session) -> dict:
    """What every response adds: the screen's view and the signed state to send back."""
    return {"view": selling.build_view(session, tracking.for_session(session_id)),
            "state": saved_state.snapshot(session_id, session)}


def _offer(session: Session, result: Step) -> dict | None:
    """The offer, with the new order total, so Sarvam never has to add it up."""
    if result.offer and session.intent == "cab_booking":
        chosen = selling.option(selling.cab_options(session.slots, session.prefs), session.slots["vehicle"])
        return {**result.offer, "instead_of": {"vehicle": chosen["id"], "fare_inr": chosen["fare_inr"]}}
    if not result.offer or not session.cart:
        return result.offer
    change = result.offer["price_inr"] if result.offer["kind"] == "addon" else -result.offer["difference_inr"]
    return {**result.offer, "total_if_accepted_inr": selling.food_total(session.cart["items"]) + change}


def _facts(session_id: str, session: Session, result: Step, fired: list[dict], tracked: dict | None,
           cancelled: dict | None, language: str, text: str) -> dict:
    """All Sarvam may talk about this turn. Every price it says must be in here (app/sarvam.py)."""
    done = []
    for event in fired:
        response = dict(event["response"] or {})
        if response.get("status") == "scheduled":
            response.pop("eta_minutes", None)  # minutes to the driver mean nothing for a later ride
        done.append({"endpoint": event["endpoint"], "status": event["status"], "response": response})
    facts = {"action": result.action, "intent": result.intent, "stage": result.stage,
             "language": lang.name(language), "customer_said": text, "say_first": result.note,
             "question_to_ask": result.question, "hint": result.hint, "slots": result.slots,
             "preferences": {k: v for k, v in session.prefs.items() if v is not None},
             "recommended": result.recommended, "offer": _offer(session, result),
             "quote": {"text": selling.quote_text(result.quote), "total_inr": result.quote["total_inr"]}
             if result.quote else None,
             "total_inr": result.quote["total_inr"] if result.quote else None,
             "order_so_far": {"items": [f"{i['quantity']} × {i['name']}, ₹{i['price_inr']} each" for i in session.cart["items"]],
                              "total_including_delivery_inr": selling.food_total(session.cart["items"])}
             if session.cart and not result.quote else None,
             "dish_details": result.details, "cab_fares": result.fares,
             "cancelled": cancelled and {"id": cancelled["id"], "title": cancelled["title"]},
             "endpoints_fired": done, "tracking": tracked}
    if result.action == "chat":
        facts["bookings"] = [{k: t[k] for k in ("id", "title", "total_inr", "label", "minutes_left")}
                             for t in tracking.for_session(session_id)]
    # Nothing empty: a null offer only invites the model to talk about offers.
    return {k: v for k, v in facts.items() if v not in (None, [], {})}


def _paused_reply(session_id: str, session: Session, turn: Turn, text: str, language: str) -> dict:
    handoff.log_paused_input(session_id, text)
    desk.add(session_id, "user", text)
    return {"session_id": session_id, "intent": None, "action": None, "reply": None,
            "events": turn.events, "fires": [], "paused": True, "language": language, "transcript": text,
            **_envelope(session_id, session)}


async def run_turn(session_id: str, text: str, language: str | None = None, speak: bool = False,
                   stt_ms: int | None = None, started: float | None = None, state: str | None = None) -> dict:
    session = session_for(session_id)
    turn = Turn(session_id)
    async with session.lock:
        saved_state.restore(session_id, session, state)
        language = lang.follow(language, text, session.language if session.history else None)
        if handoff.is_paused(session_id):
            return _paused_reply(session_id, session, turn, text, language)
        start = started or time.perf_counter()
        groq_start = time.perf_counter()
        groq_ms = None
        session.revision += 1
        session.language = language
        session.history.append({"role": "user", "content": text})
        decision = None
        if config.GROQ_API_KEY:
            decision = await decider.decide(session.state(), session.history)
            groq_ms = int((time.perf_counter() - groq_start) * 1000)
            said, source = decision, "groq"
        else:
            said, source = _stub_decision(session, text), "stub"
        result = step(session, said, ride=tracking.booking(session_id, "cab_booking"),
                      order=tracking.booking(session_id, "food_ordering"))
        return await _carry_out(session_id, session, turn, result, source, decision, text, language,
                                speak, stt_ms, groq_ms, start)


async def run_action(session_id: str, type_: str, value=None, state: str | None = None,
                     speak: bool = False) -> dict:
    """A button tap. Server rules only: this never calls Groq."""
    session = session_for(session_id)
    turn = Turn(session_id)
    async with session.lock:
        saved_state.restore(session_id, session, state)
        if handoff.is_paused(session_id):
            return _paused_reply(session_id, session, turn, f"[tapped {type_}]", session.language)
        start = time.perf_counter()
        session.revision += 1
        booking = tracking.booking(session_id, wanted=str(value)) if type_ == "cancel" and value else None
        result = actions.apply(session, type_, value, booking)
        text = f"[tapped {type_}{'' if value is None else ' ' + json.dumps(value, ensure_ascii=False)}]"
        session.history.append({"role": "user", "content": text})
        return await _carry_out(session_id, session, turn, result, "tap", None, text, session.language,
                                speak, None, None, start)


async def _carry_out(session_id: str, session: Session, turn: Turn, result: Step, source: str,
                     decision: Decision | None, text: str, language: str, speak: bool,
                     stt_ms: int | None, groq_ms: int | None, start: float) -> dict:
    """Everything after the decision: events, endpoint fires, the reply, its audio, the log."""
    turn.emit("language", code=language, name=lang.name(language))
    turn.emit("decision", source=source, ms=groq_ms,
              json=decision.model_dump() if source == "groq" and decision else None,
              final_action=result.action, final_reason=result.reason)
    turn.emit("slots", intent=result.intent, confidence=result.confidence,
              slots=result.slots, missing_slots=result.missing_slots,
              action=result.action, reason=result.reason, stage=result.stage)
    turn.emit("frustration", value=round(result.frustration, 2),
              escalated=result.action == "handoff" and "upset" in result.reason)

    fired, tracked = [], None
    chat_ms, chat_live = 0, False
    if result.action == "handoff":
        template = handoff.summary(session_id, text)
        t0 = time.perf_counter()
        summary, chat_live = await _sarvam(turn, template, sarvam.handoff_summary, session.history)
        chat_ms += int((time.perf_counter() - t0) * 1000)
        event = services.fire("human_handoff", {"reason": result.reason, "summary": summary},
                              source=source, session_id=session_id)
        turn.add(event)
        fired.append(event)
        if event["status"] == "ok":
            handoff.pause(session_id)
            desk.open_case(session_id, event["response"], session.history)
    cancelled = None
    if result.cancel and (cancelled := tracking.cancel(result.cancel)):
        turn.emit("tracking", **_tracking_fields(cancelled))
    for intent, slots in result.fires:
        event = services.fire(intent, slots, source=source, session_id=session_id)
        turn.add(event)
        fired.append(event)
        if event["status"] == "ok" and (t := tracking.start(session_id, intent, event["response"], request=slots)):
            turn.emit("tracking", **_tracking_fields(t))
    if result.action == "track":
        tracked = tracking.find(session_id, result.order_id)
        if tracked:
            turn.emit("tracking", **_tracking_fields(tracked))

    # With an allergy noted, every food reply says it can't be guaranteed.
    food = result.intent == "food_ordering" or any(e["endpoint"] == "food_ordering" for e in fired)
    warning = selling.allergy_note(session.prefs) if food and not result.cancel else None
    facts = _facts(session_id, session, result, fired, tracked, cancelled, language, text)
    template = " ".join(filter(None, [_template_reply(result, fired, tracked), warning]))
    template = phrases.translate(template, language)
    t0 = time.perf_counter()
    reply, live = await _sarvam(turn, template, sarvam.reply, language, facts, session.history[:-1])
    if live and warning:  # the template already has it
        reply = sarvam.with_warning(reply, lang.allergy_warning(language))
    chat_ms += int((time.perf_counter() - t0) * 1000)
    chat_ms = chat_ms if live or chat_live else None

    audio, tts_ms = None, None
    if speak and reply:
        t0 = time.perf_counter()
        audio, _ = await _sarvam(turn, None, sarvam.tts, reply, language)
        tts_ms = int((time.perf_counter() - t0) * 1000) if audio else None

    session.history.append({"role": "assistant", "content": reply})
    session.trim_history()
    handoff.record(session_id, text, reply)
    timings = {"stt_ms": stt_ms, "groq_ms": groq_ms, "chat_ms": chat_ms, "tts_ms": tts_ms,
               "total_ms": int((time.perf_counter() - start) * 1000)}
    turn.emit("timings", **timings)
    _credits(turn)
    sessionlog.write(session_id, {
        "transcript": text, "language": language, "voice": stt_ms is not None,
        "action_json": decision.model_dump() if source == "groq" and decision else None, "source": source,
        "action": result.action, "intent": result.intent, "slots": result.slots, "stage": result.stage,
        "endpoints": [{"endpoint": e["endpoint"], "status": e["status"], "request": e["request"],
                       "response": e["response"]} for e in fired],
        "tracking": tracked, "reply": reply, "reply_source": "sarvam" if live else "template",
        "timings": timings, "cost_inr": round(budget.ledger.session(session_id), 4)})
    return {"session_id": session_id, "intent": result.intent, "action": result.action,
            "reply": reply, "events": turn.events, "fires": fired, "paused": handoff.is_paused(session_id),
            "language": language, "audio": audio, "transcript": text, **_envelope(session_id, session)}
