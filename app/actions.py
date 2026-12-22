"""Button taps: the same rules as a spoken turn, with no Groq call.

The screen shows chips, option cards and a cart (the `view` in app/selling.py); a tap
sends `{type, value}` here. Each handler changes the session the way a decision would
and returns the Step the pipeline then carries out.
"""

from app import dialogue, selling, sessionlog
from app.dialogue import Session, Step
from app.services import SERVICES

TYPES = ("choose", "set_pref", "skip", "accept_offer", "decline_offer", "set_qty", "remove_item",
         "confirm", "cancel")
MAX_QTY = 20


def _note(session: Session, why: str) -> Step:
    """Nothing changes; say why, then go back to what was being asked."""
    return Step("chat", session.intent or "smalltalk", dict(session.slots), list(session.missing_slots),
                1.0, "Button tap.", stage=session.stage, note=why,
                question=dialogue.open_question(session) or "Anything else?")


def _result(session: Session) -> Step:
    return Step("ask_followup", session.intent, {}, [], 1.0, "Button tap.")


def _again(session: Session) -> Step:
    """The task changed: ask the next question or read back the new quote."""
    return dialogue.advance(session, _result(session))


def _confirm(session: Session, value) -> Step:
    if session.stage == "confirming" and session.quote:
        return dialogue.book(session, reason="Button tap.")
    return _note(session, "There's nothing waiting to be confirmed.")


def _cancel(session: Session, value, booking=None) -> Step:
    """With a value, cancel that booked item; without one, drop the open quote."""
    if value:
        if booking and booking["id"] == value:
            return dialogue.cancel_booking(session, booking["kind"], booking, reason="Button tap.")
        return _note(session, "That booking can't be cancelled from here.")
    if session.intent in selling.TASKS and session.stage in ("collecting", "quoting", "offering", "confirming"):
        return dialogue.drop(session, reason="Button tap.")
    return _note(session, "There's nothing to cancel.")


def _start(session: Session, intent: str) -> Step:
    """"Book a cab" or "Order food" tapped: opens the task as saying it would."""
    if session.intent != intent:
        session.clear_task()
        session.intent = intent
    if intent == "food_ordering" and not session.cart and not session.slots.get("dish"):
        return dialogue.recommend(session, _result(session))
    return _again(session)


def _choose(session: Session, value) -> Step:
    if value in selling.TASKS:
        return _start(session, value)
    asked = session.ask["key"] if session.stage == "collecting" and session.ask else None
    if asked in ("pickup", "drop") and value in selling.place_choices(asked, session.slots):
        session.slots[asked] = value
        return _again(session)
    if session.intent == "food_ordering" and (dish := selling.dish_of(str(value))):
        dialogue.choose_dish(session, *dish)
        return _again(session)
    slots = SERVICES[session.intent].choice(str(value)) if session.intent in selling.TASKS else {}
    if not slots:
        return _note(session, "That option isn't available.")
    session.slots = {**session.slots, **slots}
    return _again(session)


def _set_pref(session: Session, value) -> Step:
    key = value.get("key") if isinstance(value, dict) else None
    wanted = value.get("value") if isinstance(value, dict) else None
    allowed = {"payment": selling.PAYMENTS, "diet": ("veg", "nonveg"), "spice": ("mild", "medium", "hot")}
    if key not in selling.PREF_KEYS or (key in allowed and wanted not in allowed[key]):
        return _note(session, "I can't set that preference.")
    if key in ("budget_inr", "passengers", "luggage"):
        wanted = int(wanted) if isinstance(wanted, (int, float, str)) and str(wanted).isdigit() else None
    elif key == "allergies":
        said = selling.parse_allergies(wanted if isinstance(wanted, (str, list)) else None)
        wanted = None if said is None else selling.merge_allergies(session.prefs.get("allergies"), said)
    elif key == "note" and wanted is not None:
        wanted = sessionlog.scrub(str(wanted))[:dialogue.NOTE_CHARS]
    session.prefs[key] = wanted
    if session.intent in selling.TASKS:
        return _again(session)
    return _note(session, "Okay, noted.")


def _skip(session: Session, value) -> Step:
    if value == "allergy" and session.ask and session.ask["key"] == "allergy":  # "keep it"
        return dialogue.answer_allergy(session, _result(session), True)
    if value in session.missing_slots and value not in selling.OPTIONAL:
        return _note(session, "I do need that one to go on.")
    if value in (*selling.PREF_KEYS, *selling.OPTIONAL) and value not in session.skipped:
        session.skipped.append(value)
    if str(session.slots.get("time", "")).lower() not in ("", "now") and value == "time":
        session.slots.pop("time")  # "later" with no time given: skipping means now
    if session.intent in selling.TASKS:
        return _again(session)
    return _note(session, "Okay, noted.")


def _editable_cart(session: Session) -> dict | None:
    """The food cart, while it can still be changed (before it is ordered)."""
    return session.cart if session.intent == "food_ordering" else None


def _line_name(session: Session, line) -> str | None:
    cart = _editable_cart(session)
    return next((i["name"] for i in cart["items"] if selling.slug(i["name"]) == line), None) if cart else None


def _set_qty(session: Session, value) -> Step:
    name = _line_name(session, value.get("id")) if isinstance(value, dict) else None
    qty = value.get("qty") if isinstance(value, dict) else None
    if not name or not isinstance(qty, int) or isinstance(qty, bool) or not 1 <= qty <= MAX_QTY:
        return _note(session, "That quantity can't be changed.")
    dialogue.set_qty(session, name, qty)
    return _again(session)


def _remove_item(session: Session, value) -> Step:
    name = _line_name(session, value.get("id") if isinstance(value, dict) else value)
    if not name:
        return _note(session, "That item isn't in the cart.")
    return dialogue.remove_item(session, _result(session), name)


def _answer_offer(session: Session, accept: bool) -> Step:
    if session.stage != "offering" or not session.offer:
        return _note(session, "There's no offer right now.")
    return dialogue.answer_offer(session, _result(session), accept)


_HANDLERS = {"choose": _choose, "set_pref": _set_pref, "skip": _skip,
             "accept_offer": lambda session, value: _answer_offer(session, True),
             "decline_offer": lambda session, value: _answer_offer(session, False),
             "set_qty": _set_qty, "remove_item": _remove_item, "confirm": _confirm, "cancel": _cancel}


def apply(session: Session, type_: str, value, booking: dict | None = None) -> Step:
    """`booking` is the booked order or ride a cancel tap names."""
    if type_ == "cancel":
        return _cancel(session, value, booking)
    return _HANDLERS[type_](session, value)
