"""Slot filling, quoting and handoff rules (SPEC section 4), with no I/O.

Groq proposes (what was said); `step` has the final say on what is missing, what
to quote and what fires. A cab or food request gets its questions, priced options
and one offer, is read back with its price and fires only after the customer says
yes (app/selling.py). Either can be cancelled after booking while it is still
early, and a ride can be changed. Complaints and handoffs fire as soon as they
are complete.
"""

import asyncio
import re
from dataclasses import dataclass, field

from app import lang, selling, sessionlog
from app.decider import Decision
from app.services import SERVICES
from app.services.food_ordering import _NUMBER_WORDS, parse_quantity

LOW_CONFIDENCE = 0.5
NOTE_CHARS = 100

TASK_SLOTS = {
    "food_ordering": ("dish", "quantity", "restaurant", "address"),
    "cab_booking": ("pickup", "drop", "time", "vehicle"),
    "conflict_resolution": ("issue", "order_id", "desired_outcome"),
}
CAB_PREFS = ("passengers", "luggage", "budget_inr", "payment", "note")
PREF_SLOTS = (*CAB_PREFS, "diet", "spice", "allergies")  # kept in session.prefs


FRUSTRATED = 0.8       # one message this angry goes to a person
ANNOYED = 0.6          # two in a row this angry do too
MAX_HISTORY = 20       # messages kept per session, in memory and in the saved state

# The fields that make up a saved session (everything but the lock).
SAVED = ("intent", "slots", "missing_slots", "pending", "low_confidence", "frustration", "angry_turns",
         "last_fired", "history", "stage", "quote", "prefs", "skipped", "offer", "offered", "language",
         "revision", "cart", "ask", "allergy_ok")


@dataclass
class Session:
    intent: str | None = None
    slots: dict = field(default_factory=dict)
    missing_slots: list[str] = field(default_factory=list)
    pending: list[dict] = field(default_factory=list)  # more tasks from the same message, in order
    low_confidence: int = 0  # unclear turns in a row
    frustration: float = 0.0  # the latest message's
    angry_turns: int = 0  # turns in a row at ANNOYED or above
    last_fired: dict | None = None
    history: list[dict] = field(default_factory=list)
    stage: str | None = None  # see app/selling.py
    quote: dict | None = None  # the priced quote waiting for a yes
    prefs: dict = field(default_factory=selling.new_prefs)
    skipped: list[str] = field(default_factory=list)  # questions the customer waved away
    offer: dict | None = None  # the offer on the table
    offered: bool = False  # this order or ride has had its one offer
    cart: dict | None = None  # the food lines: {restaurant, items, dishes, main, quantity}
    ask: dict | None = None  # the question being asked: {key, text}
    allergy_ok: list[str] = field(default_factory=list)  # "dish|allergen" the customer said to keep
    language: str = "en-IN"  # of the latest message, for replies to button taps
    revision: int = 0  # grows with every change; the newer of two copies of a session wins
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)  # one turn at a time

    def clear_task(self) -> None:
        self.intent, self.slots, self.missing_slots = None, {}, []
        allergies = self.prefs.get("allergies")  # an allergy outlasts the order it was said in
        self.stage, self.quote, self.prefs, self.skipped = None, None, selling.new_prefs(), []
        self.prefs["allergies"] = allergies
        self.offer, self.offered = None, False
        self.cart, self.ask, self.allergy_ok = None, None, []

    def trim_history(self) -> None:
        del self.history[:-MAX_HISTORY]

    def to_dict(self) -> dict:
        return {name: getattr(self, name) for name in SAVED}

    def load(self, data: dict) -> None:
        """Replace this session's fields with a saved copy, keeping the lock."""
        for name in SAVED:
            if name in data:
                setattr(self, name, data[name])

    def state(self) -> dict:
        """What Groq sees besides the conversation."""
        known = {k: v for k in PREF_SLOTS if (v := self.prefs.get(k)) is not None}
        task = {"intent": self.intent, "slots": {**self.slots, **known}}
        if self.cart:
            task["cart"] = {"restaurant": self.cart["restaurant"],
                            "items": [{"name": i["name"], "quantity": i["quantity"]} for i in self.cart["items"]]}
        out = {"current_task": task, "last_completed_task": self.last_fired}
        if self.stage == "confirming" and self.quote:
            out["awaiting_answer"] = {"stage": "confirming",
                                      "quote_read_back": selling.confirm_text(self.quote, self.prefs)}
        elif self.stage == "quoting" and self.intent == "cab_booking":
            out["awaiting_answer"] = {"stage": "quoting", "options": [
                {"vehicle": o["id"], "fare_inr": o["fare_inr"], "recommended": o["recommended"]}
                for o in selling.cab_options(self.slots, self.prefs) if o["fits"]]}
        elif self.stage == "quoting" and self.intent == "food_ordering":
            out["awaiting_answer"] = {"stage": "quoting", "options": [
                {"name": o["title"], "price_inr": o["price_inr"], "recommended": o["recommended"]}
                for o in selling.food_options(self)]}
        elif self.stage == "offering" and self.offer:
            out["awaiting_answer"] = {"stage": "offering", "offer_made": offer_text(self)}
        elif self.stage == "collecting" and self.ask:
            out["awaiting_answer"] = {"stage": "collecting", "asked_for": self.ask["key"],
                                      "question": self.ask["text"]}
        return out


def offer_text(session: Session) -> str:
    if session.intent == "food_ordering":
        return selling.food_offer_text(session.offer, session.cart)
    return selling.offer_text(session.offer)


@dataclass
class Step:
    """What to do this turn. `intent` and `slots` are what the display shows;
    `fires` are the endpoints to call, in order."""
    action: str  # ask_followup | confirm | fire_endpoint | handoff | chat | track
    intent: str
    slots: dict
    missing_slots: list[str]
    confidence: float
    reason: str
    hint: str | None = None
    fires: list[tuple[str, dict]] = field(default_factory=list)
    frustration: float = 0.0
    order_id: str | None = None  # for track
    question: str | None = None  # the one thing to ask or confirm, in plain English
    quote: dict | None = None  # the quote being read back, for confirm
    stage: str | None = None
    recommended: dict | None = None  # for quoting
    offer: dict | None = None  # for offering
    cancel: str | None = None  # the ID of a booked order or ride to cancel
    note: str | None = None  # a plain sentence to say before the question
    details: dict | None = None  # the dish a question was about
    fares: list[dict] | None = None  # every cab type for this trip, for a question about fares


def _handoff(session: Session, confidence: float, reason: str) -> Step:
    session.clear_task()
    session.pending = []
    session.low_confidence = session.angry_turns = 0
    return Step("handoff", "human_handoff", {}, [], confidence, reason, frustration=session.frustration)


def _slots_of(intent: str, slots) -> dict:
    return {s: v for s in TASK_SLOTS[intent] if (v := getattr(slots, s)) is not None}


def _prefs_of(slots) -> dict:
    """The preferences said, except allergies: those are added to, never replaced."""
    out = {k: v for k in PREF_SLOTS if k != "allergies" and (v := getattr(slots, k)) is not None}
    if "note" in out:
        # Never read a card number or UPI ID back; a short note keeps the read-back short.
        out["note"] = sessionlog.scrub(out["note"])[:NOTE_CHARS]
    return out


def _note_allergies(session: Session, slots) -> bool:
    """Add any allergy just mentioned. True when something new was learnt."""
    said = selling.parse_allergies(slots.allergies)
    if said is None:
        return False
    before = session.prefs.get("allergies")
    session.prefs["allergies"] = selling.merge_allergies(before, said)
    return session.prefs["allergies"] != before


def _join(*sentences: str | None) -> str | None:
    return " ".join(filter(None, sentences)) or None


def _ask(session: Session, result: Step, ask: dict) -> Step:
    session.stage, session.quote, session.offer, session.ask = "collecting", None, None, ask
    if ask["key"] in selling.OPTIONAL or ask["key"] == "allergy":
        session.missing_slots = [ask["key"]]
    result.missing_slots = list(session.missing_slots)
    result.action, result.question = "ask_followup", ask["text"]
    result.hint = f"ask only this one question: {ask['text']}"
    result.stage = session.stage
    return result


def _cab(session: Session, result: Step) -> Step:
    """Pickup and drop are known: collect trip details (incl. WHEN) BEFORE checking live
    driver availability, so future rides aren't rejected just because a driver is busy now."""
    if ask := selling.cab_question(session.slots, session.prefs, session.skipped):
        return _ask(session, result, ask)
    options = selling.cab_options(session.slots, session.prefs)
    if not options:
        where = session.slots.get("pickup") or "that location"
        session.stage, session.quote, session.offer = "quoting", None, None
        result.action, result.stage = "chat", "quoting"
        result.question = f"Sorry, there is no driver available in {where} right now. Please try another pickup location."
        result.hint = "tell the customer no driver is available there right now"
        return result
    chosen = selling.option(options, session.slots.get("vehicle") and
                            SERVICES["cab_booking"].choice(session.slots["vehicle"]).get("vehicle"))
    if chosen and not chosen["fits"]:
        result.note = f"The {chosen['id']} can't take that many people or bags."
        chosen = None
        del session.slots["vehicle"]
        result.slots = dict(session.slots)
    if not chosen:
        session.stage, session.quote, session.offer = "quoting", None, None
        result.action, result.stage = "ask_followup", "quoting"
        result.recommended = selling.recommended(options)
        result.question = selling.quoting_text(session.slots, session.prefs, options)
        result.hint = "name the recommended cab and its fare, and ask which one; the screen shows the rest"
        return result
    key = [session.slots, session.prefs.get("passengers"), session.prefs.get("luggage"),
           session.prefs.get("budget_inr")]
    if not session.offered:
        session.offered = True
        if up := selling.upgrade_from(options, chosen["id"]):
            session.offer = selling.make_offer("upgrade", options, up, chosen["id"])
            session.offer["for"] = [dict(session.slots), *key[1:]]
    if session.offer and session.offer["for"] == key:
        session.stage, session.quote = "offering", None
        result.action, result.stage, result.offer = "ask_followup", "offering", session.offer
        result.question = selling.offer_text(session.offer)
        result.hint = "make this one offer once, without pressure; nothing is booked yet"
        return result
    session.offer = None
    if not session.prefs.get("payment") and "payment" not in session.skipped:
        return _ask(session, result, {"key": "payment", "text": "Would you like to pay by cash or UPI?"})
    session.prefs["payment"] = session.prefs.get("payment") or "cash"
    quote = selling.make_quote("cab_booking", {**session.slots, "vehicle": chosen["id"]})
    quote["fire_slots"].update({k: v for k in CAB_PREFS if (v := session.prefs.get(k)) is not None})
    session.quote, session.stage = quote, "confirming"
    if chosen["over_budget"]:
        over = f"That's ₹{chosen['fare_inr'] - session.prefs['budget_inr']} over your budget."
        result.note = _join(result.note, over)
    result.action, result.stage, result.quote = "confirm", "confirming", quote
    result.question = selling.confirm_text(quote, session.prefs)
    result.hint = "read back the quote and ask whether to book it; nothing is booked yet"
    return result


def recommend(session: Session, result: Step) -> Step:
    """Show up to three dishes that suit the customer and name the first."""
    recs = selling.recommend(session.prefs, session.slots.get("restaurant"))
    if not recs and session.slots.pop("restaurant", None):
        recs = selling.recommend(session.prefs)
    session.stage, session.quote, session.offer = "quoting", None, None
    session.ask = {"key": "dish", "text": selling.recommend_text(recs)}
    session.missing_slots = SERVICES["food_ordering"].missing(session.slots)
    result.intent, result.slots, result.missing_slots = "food_ordering", dict(session.slots), list(session.missing_slots)
    result.action, result.stage, result.question = "ask_followup", "quoting", session.ask["text"]
    result.recommended = recs[0] if recs else None
    result.hint = "name the recommended dish and its price, and ask which one; the screen shows the rest"
    return result


def _cart_for(session: Session, restaurant: str, names: list[str], notes: list[str]) -> dict:
    """The session's cart, rebuilt when the dishes or the restaurant change. Quantities already
    set and an accepted add-on are kept."""
    menu, cart = SERVICES["food_ordering"], session.cart
    quantity = parse_quantity(session.slots.get("quantity"))
    if not cart or cart["restaurant"] != restaurant or set(cart["dishes"]) != set(names):
        old = {i["name"]: i["quantity"] for i in cart["items"]} if cart else {}
        here = [n for n in names if menu.item(restaurant, n)]
        if left_out := [n for n in names if n not in here]:
            notes += [f"{n} isn't on {restaurant}'s menu, so I've left it out." for n in left_out]
            session.slots["dish"] = ", ".join(here)  # so it is said once, not on every turn
        lines = [selling.line(menu.item(restaurant, n), old.get(n, 1)) for n in here]
        if here[0] not in old or quantity != cart["quantity"]:
            lines[0]["quantity"] = quantity  # the one quantity belongs to the first dish named
        extras = [i for i in cart["items"] if i.get("extra") and i["name"] not in here] \
            if cart and cart["restaurant"] == restaurant else []
        session.cart = {"restaurant": restaurant, "items": lines + extras, "dishes": here, "main": here[0],
                        "quantity": quantity}
    elif quantity != cart["quantity"]:
        set_qty(session, cart["main"], quantity)
    return session.cart


def _food(session: Session, result: Step) -> Step:
    """A dish is known: the restaurant or address, a few questions, one add-on, the delivery
    note and payment, then the confirm."""
    menu, slots, prefs = SERVICES["food_ordering"], session.slots, session.prefs
    notes = [result.note] if result.note else []

    def done(out: Step) -> Step:
        out.note, out.slots = _join(*notes), dict(slots)
        return out

    if wanted := slots.get("restaurant"):
        if known := menu.choice(wanted):
            slots["restaurant"] = known["restaurant"]
        else:
            notes.append(f"We don't deliver from {wanted}.")
            del slots["restaurant"]

    names = menu.dish_names(slots.get("dish"))
    if not names:
        if slots.get("dish"):
            notes.append(f"We don't have {str(slots['dish'])[:40]} on our menus.")
        if not session.cart:
            slots.pop("dish", None)
            session.missing_slots = result.missing_slots = menu.missing(slots)
            return done(_ask(session, result, selling.question("food_ordering", session.missing_slots)))
        names = list(session.cart["dishes"])
        slots["dish"] = ", ".join(names)
    # Nobody says "one" for one biryani; asking "how many?" just slows the order. Only when no
    # number was ever said, so a quantity Groq forgets to repeat isn't reset.
    slots.setdefault("quantity", 1)

    same = bool(session.cart) and set(session.cart["dishes"]) == set(names)
    restaurant = slots.get("restaurant")
    if restaurant and not menu.item(restaurant, names[0]):
        notes.append(f"{restaurant} doesn't have {names[0]}.")
        del slots["restaurant"]
        restaurant = None
    restaurant = restaurant or (session.cart["restaurant"] if same else None)
    if not restaurant:
        kitchens = menu.restaurants_with(names[0])
        if len(kitchens) > 1:  # the price differs, so the customer picks
            session.cart, session.stage, session.quote, session.offer = None, "quoting", None, None
            options = selling.restaurant_options(names[0], parse_quantity(slots["quantity"]), prefs)
            session.ask = {"key": "restaurant", "text": selling.restaurant_text(options)}
            session.missing_slots = result.missing_slots = ["restaurant"]
            result.action, result.stage, result.question = "ask_followup", "quoting", session.ask["text"]
            result.recommended = next(o for o in options if o["recommended"])
            result.hint = "give both prices and ask which restaurant"
            return done(result)
        restaurant = kitchens[0]

    cart = _cart_for(session, restaurant, names, notes)
    session.missing_slots = result.missing_slots = menu.missing(slots)
    if session.missing_slots:  # neither a restaurant nor an address was said
        return done(_ask(session, result, {"key": "address",
                                           "text": f"That's from {restaurant}. What address should I deliver to?"}))
    if clash := selling.conflict(cart, prefs, session.allergy_ok):
        return done(_ask(session, result, {"key": "allergy", "text": clash["text"], "line": clash["name"],
                                           "reasons": clash["reasons"]}))
    quote = selling.make_quote("food_ordering", {**slots, "cart": cart})

    def offer() -> Step:
        session.stage, session.quote, session.ask = "offering", quote, None
        result.action, result.stage, result.offer = "ask_followup", "offering", session.offer
        result.question = selling.food_offer_text(session.offer, cart)
        result.hint = "make this one offer once, without pressure; nothing is ordered yet"
        return done(result)

    # A cheaper choice the customer asked for comes before anything else still to be asked.
    if session.offer and session.offer["kind"] != "addon" and selling.offer_stands(session.offer, cart, prefs):
        return offer()
    if ask := selling.food_question(cart, prefs, session.skipped):
        return done(_ask(session, result, ask))

    budget = prefs.get("budget_inr")
    if budget is not None and quote["total_inr"] > budget:
        notes.append(f"That's ₹{quote['total_inr'] - budget} over your budget.")
    if not session.offered:
        session.offered = True
        session.offer = selling.addon_for(cart, prefs)
    if session.offer and selling.offer_stands(session.offer, cart, prefs):
        return offer()
    session.offer = None
    if ask := selling.payment_question(prefs, session.skipped):
        return done(_ask(session, result, ask))

    prefs["payment"] = prefs.get("payment") or "cash"
    quote["fire_slots"].update({k: prefs[k] for k in ("payment", "note", "spice", "allergies") if prefs.get(k)})
    session.quote, session.stage, session.ask = quote, "confirming", None
    result.action, result.stage, result.quote = "confirm", "confirming", quote
    result.question = selling.confirm_text(quote, prefs)
    result.hint = "read back the quote and ask whether to place the order; nothing is ordered yet"
    return done(result)


def set_qty(session: Session, name: str, quantity: int) -> None:
    for item in session.cart["items"]:
        if item["name"] == name:
            item["quantity"] = quantity
    if name == session.cart["main"]:
        session.cart["quantity"] = session.slots["quantity"] = quantity


def remove_item(session: Session, result: Step, name: str) -> Step:
    """Take a line out of the cart. Removing the last one drops the order."""
    selling.remove_line(session.cart, name)
    if not session.cart["items"]:
        return drop(session, result.confidence, result.reason, result.frustration)
    session.slots["dish"] = ", ".join(session.cart["dishes"])
    session.slots["quantity"] = session.cart["quantity"]
    return advance(session, result)


def answer_allergy(session: Session, result: Step, keep: bool) -> Step:
    """The answer to "it lists dairy, do you still want it?"."""
    name, reasons = session.ask["line"], session.ask["reasons"]
    if keep:
        session.allergy_ok += [f"{name}|{reason}" for reason in reasons]
        return advance(session, result)
    selling.remove_line(session.cart, name)
    if session.cart["items"]:
        session.slots["dish"] = ", ".join(session.cart["dishes"])
        session.slots["quantity"] = session.cart["quantity"]
        return advance(session, result)
    session.cart = None  # it was the only dish: suggest others, don't end the order
    session.slots.pop("dish", None)
    return recommend(session, result)


def choose_dish(session: Session, restaurant: str, name: str) -> None:
    session.slots.update(dish=name, restaurant=restaurant)


def answer_offer(session: Session, result: Step, accept: bool) -> Step:
    offer, session.offer = session.offer, None
    if accept and session.intent == "cab_booking":
        session.slots["vehicle"] = offer["vehicle"]
    elif accept:
        selling.apply_offer(session.cart, offer)
        if offer["kind"] == "drop" and not session.cart["items"]:
            return drop(session, result.confidence, result.reason, result.frustration)
        session.slots["dish"] = ", ".join(session.cart["dishes"])
        if offer["kind"] == "cheaper" and session.slots.get("restaurant"):
            session.slots["restaurant"] = session.cart["restaurant"]
    return advance(session, result)


def too_expensive(session: Session, result: Step) -> Step:
    """Offer the next cheaper choice, or say plainly this is the lowest price. No discounts."""
    if session.intent == "food_ordering":
        session.offered, session.offer = True, selling.cheaper_offer(session.cart, session.prefs)
        if not session.offer:
            result.note = "That is already the lowest price for that kind of dish."
        return advance(session, result)
    options = selling.cab_options(session.slots, session.prefs)
    current = session.quote["ride"]["vehicle"] if session.quote else (selling.recommended(options) or {}).get("id")
    if not current:
        return advance(session, result)
    session.slots["vehicle"], session.offered, session.offer = current, True, None
    if down := selling.cheaper_than(options, current):
        session.offer = selling.make_offer("cheaper", options, down, current)
        session.offer["for"] = [dict(session.slots), session.prefs.get("passengers"),
                                session.prefs.get("luggage"), session.prefs.get("budget_inr")]
    else:
        result.note = "That is already the lowest fare that fits this trip."
    return advance(session, result)


_BOOKED = {  # how a cancel is worded: (noun, too late)
    "cab_booking": ("ride", "The trip on {id} has already started or finished"),
    "food_ordering": ("order", "Order {id} has already left the kitchen"),
}


def cancel_booking(session: Session, kind: str, booking: dict | None, confidence: float = 1.0,
                   reason: str = "", frustration: float = 0.0) -> Step:
    """Cancel a booked ride while the trip hasn't started, or an order while it is in the kitchen."""
    result = Step("chat", kind, {}, [], confidence, reason, frustration=frustration, stage=session.stage)
    noun, too_late = _BOOKED[kind]
    if not booking:
        result.question = f"I can't find {'an' if noun == 'order' else 'a booked'} {noun} to cancel."
    elif not selling.can_cancel(kind, booking["stage"]):
        result.question = (f"{too_late.format(id=booking['id'])}, so it can't be cancelled. "
                           f"If something went wrong, tell me and I'll raise a complaint.")
    else:
        result.cancel = booking["id"]
        result.question = f"I've cancelled your {noun} {booking['id']}. Anything else?"
        if session.intent is None:
            session.stage = result.stage = None
    result.hint = result.question
    return result


def change_ride(session: Session, ride: dict, slots: dict, prefs: dict, result: Step) -> Step:
    """A change to a booked ride: cancel it, then quote the new one."""
    old = ride["request"]
    new_slots = {**{k: old[k] for k in TASK_SLOTS["cab_booking"] if old.get(k) is not None}, **slots}
    new_prefs = {**{k: old[k] for k in CAB_PREFS if old.get(k) is not None}, **prefs}
    if all(old.get(k) == v for k, v in {**new_slots, **new_prefs}.items()):
        result.action, result.question = "chat", "What would you like to change about your ride?"
        result.hint = result.question
        return result
    if not selling.can_cancel("cab_booking", ride["stage"]):
        return cancel_booking(session, "cab_booking", ride, result.confidence, result.reason, result.frustration)
    session.clear_task()
    session.intent, session.slots, session.offered = "cab_booking", new_slots, True
    session.prefs.update(new_prefs)
    session.skipped = list(selling.CAB_OPTIONAL)  # all asked the first time
    result.cancel = ride["id"]
    result.note = f"I've cancelled ride {ride['id']} so we can change it."
    return advance(session, result)


def advance(session: Session, result: Step) -> Step:
    """Move the current task along: ask for the next missing thing, read back the quote,
    or, for a complaint, fire it. Leaves `session.intent` empty when it fired."""
    intent = session.intent
    session.missing_slots = SERVICES[intent].missing(session.slots)
    result.intent, result.slots, result.missing_slots = intent, dict(session.slots), list(session.missing_slots)
    session.ask = None
    if intent == "food_ordering" and (session.slots.get("dish") or session.cart):
        return _food(session, result)
    if session.missing_slots:
        return _ask(session, result, selling.question(intent, session.missing_slots, session.skipped))
    elif intent == "cab_booking":
        return _cab(session, result)
    else:
        task = {"intent": intent, "slots": dict(session.slots)}
        session.last_fired = task
        session.clear_task()
        result.action, result.hint, result.question = "fire_endpoint", None, None
        result.fires.append((intent, dict(task["slots"])))
    result.stage = session.stage
    return result


def next_pending(session: Session, result: Step) -> Step:
    """After a task is done or dropped, start the next one from the same message: ask for it,
    quote it, or fire it if it is a complete complaint."""
    while session.pending:
        task = session.pending.pop(0)
        session.clear_task()
        session.intent, session.slots = task["intent"], dict(task["slots"])
        session.prefs.update(task.get("prefs") or {})
        advance(session, result)
        if session.intent:  # waiting on the customer
            break
    return result


def book(session: Session, confidence: float = 1.0, reason: str = "", frustration: float = 0.0) -> Step:
    """The customer said yes: fire the quote exactly as it was read back."""
    intent, quote = session.intent, session.quote
    task = {"intent": intent, "slots": dict(session.slots)}
    session.last_fired = task
    session.clear_task()
    session.stage = "booked"
    result = Step("fire_endpoint", intent, task["slots"], [], confidence, reason,
                  fires=[(intent, quote["fire_slots"])], frustration=frustration, stage="booked")
    return next_pending(session, result)


def drop(session: Session, confidence: float = 1.0, reason: str = "", frustration: float = 0.0) -> Step:
    """The customer said no to the quote: nothing is booked."""
    intent = session.intent
    session.clear_task()
    said = "Okay, nothing is booked. Anything else?"
    result = Step("chat", intent, {}, [], confidence, reason, frustration=frustration,
                  hint="the customer said no, so nothing was booked; say that and ask if they need anything else",
                  question=said)
    return next_pending(session, result)


def open_question(session: Session) -> str | None:
    """What the customer still has to answer, in short: for after a question or small talk.
    An offer is not pitched a second time."""
    if session.intent not in TASK_SLOTS:
        return None
    if session.stage == "collecting":
        return session.ask and session.ask["text"]
    if session.intent == "cab_booking" and session.stage == "confirming" and session.quote:
        return f"Would you still like me to book the {session.quote['ride']['vehicle']}?"  # not one just asked about
    if session.intent == "cab_booking" and session.stage == "offering" and session.offer:
        return f"Would you like to switch to the {session.offer['vehicle']}?"
    return {"quoting": "Which one would you like?" if session.intent == "cab_booking" else "Which would you like?",
            "offering": "Shall I make that change?",
            "confirming": "Shall I place the order?"}.get(session.stage)


def _fares(session: Session) -> list[dict] | None:
    """Every cab type for this trip, once pickup and drop are known."""
    if session.intent != "cab_booking" or SERVICES["cab_booking"].missing(session.slots):
        return None
    return [{"vehicle": o["id"], "model": o["model"], "fare_inr": o["fare_inr"], "seats": o["seats"],
             "bags": o["bags"], "fits_this_trip": o["fits"]} for o in selling.cab_options(session.slots, session.prefs)]


def _answer_fares(session: Session, d: Decision, result: Step) -> Step | None:
    """A question about fares or cab types. Nothing about the ride changes. None when the message
    also gives new details of the trip, which are worth more than the question."""
    said = {**{k: v for k, v in _slots_of("cab_booking", d.slots).items() if k != "vehicle"}, **_prefs_of(d.slots)}
    if any(v != session.slots.get(k, session.prefs.get(k)) for k, v in said.items()):
        return None
    result.action, result.fares = "chat", _fares(session)
    result.note = "The fares for this trip: " + ", ".join(f"{f['vehicle']} ₹{f['fare_inr']}" for f in result.fares) + "." \
        if result.fares else "I can tell you the fare once I know the pickup and drop."
    result.question = open_question(session)
    result.hint = "answer what was asked from cab_fares only, then ask question_to_ask"
    return result


def _answer_question(session: Session, d: Decision, result: Step) -> Step | None:
    """A question about a dish, answered from the menu. Nothing about the order changes.
    None when it isn't clear which dish is meant."""
    menu, cart = SERVICES["food_ordering"], session.cart
    offered = session.offer.get("name") if session.stage == "offering" and session.offer else None
    words = session.history[-1]["content"] if session.history else None
    name = next((names[0] for said in (d.choice, words, offered, d.slots.dish, cart and cart["main"],
                                       session.slots.get("dish")) if (names := menu.dish_names(said))), None)
    if not name:
        return None
    result.details = selling.dish_details(name, cart["restaurant"] if cart else session.slots.get("restaurant"))
    result.action, result.intent = "chat", "food_ordering"
    result.note = selling.details_text(result.details)
    result.question = (open_question(session) if session.intent == "food_ordering" else None) \
        or "Would you like to order it?"
    result.hint = "answer from dish_details only, then ask question_to_ask; never say a dish is safe"
    return result


_WHOLE_ORDER = re.compile(r"\b(order|everything|all|whole|it|cart|food|sab|pura|poora)\b|ऑर्डर|सब|पूरा", re.I)


def _cart_line(session: Session, said: str | None) -> str | None:
    """The line in the cart the customer named: a dish by name, or one word of it ("the naan")."""
    if not said:
        return None
    named = SERVICES["food_ordering"].dish_names(said)
    lines = [i["name"] for i in session.cart["items"]]
    if named:
        return next((name for name in lines if name in named), None)
    words = set(said.lower().split())
    return next((name for name in lines if words & set(name.lower().split())), None)


def _food_answer(session: Session, d: Decision, result: Step) -> Step | None:
    """Moves only a food order has. None leaves the turn to the rules shared with cabs."""
    move = d.user_move
    if session.cart and move in ("cancel", "change"):
        name = _cart_line(session, d.choice)
        if name and move == "cancel":
            return remove_item(session, result, name)
        if name and d.slots.quantity:
            set_qty(session, name, d.slots.quantity)
            return advance(session, result)
        # Something named that isn't in the cart must not cancel the whole order.
        if move == "cancel" and d.choice and not _WHOLE_ORDER.search(d.choice):
            result.action, result.intent = "chat", "food_ordering"
            result.question = result.hint = (f"I don't see {d.choice[:40]} in your order. Which item should I "
                                             f"take off, or shall I cancel all of it?")
            return result
    asked = session.ask["key"] if session.stage == "collecting" and session.ask else None
    if asked == "allergy" and move in ("accept", "decline"):
        return answer_allergy(session, result, move == "accept")
    if move == "too_expensive" and session.cart and session.stage != "offering":
        return too_expensive(session, result)
    if session.cart and session.stage == "quoting" and move == "decline":
        return advance(session, result)  # no to other suggestions: back to the order as it was
    if session.stage == "quoting" and move == "accept":
        # "The pav bhaji, please" can come back as a yes; what they named wins over the suggestion.
        said, key = d.model_copy(update={"intent": "food_ordering"}), session.ask["key"]
        named = {**_slots_of("food_ordering", d.slots), **_named(said, session)}
        if key == "dish" and SERVICES["food_ordering"].dish_names(named.get("dish")) \
                or key == "restaurant" and SERVICES["food_ordering"].choice(named.get("restaurant") or ""):
            session.slots.update(named)
            session.prefs.update(_prefs_of(d.slots))
            return advance(session, result)
        best = next((o for o in selling.food_options(session) if o["recommended"]), None)
        if best and session.ask["key"] == "restaurant":
            session.slots["restaurant"] = best["action"]["value"]
        elif best:
            choose_dish(session, *selling.dish_of(best["id"]))
        return advance(session, result)
    return None


def _named(d: Decision, session: Session) -> dict:
    """Slots for the option the customer named from a list on screen."""
    if not d.choice:
        return {}
    if d.intent == "food_ordering" and session.ask and session.ask["key"] == "dish":
        if names := SERVICES["food_ordering"].dish_names(d.choice):
            return {"dish": names[0]}
    return SERVICES[d.intent].choice(d.choice)


# "do kar do" is "make it two", though "kar do" alone is a yes.
_MAKE_IT = re.compile(r"^\W*(\d{1,2}|" + "|".join(_NUMBER_WORDS) + r")\s+(?:plate\s+)?(?:kar|कर)\s*(?:do|de|dijiye|दो|दीजिए)", re.I)


def _quantity_said(session: Session) -> int | None:
    said = _MAKE_IT.match(session.history[-1]["content"]) if session.history else None
    return parse_quantity(said[1]) if said else None


def _changes_quote(session: Session, d: Decision) -> bool:
    """Whether a yes came with a different payment, note or quantity from what was read back."""
    said = _prefs_of(d.slots)
    if any(key in said and said[key] != session.prefs.get(key) for key in ("payment", "note")):
        return True
    return session.intent == "food_ordering" and d.slots.quantity not in (None, session.slots.get("quantity"))


def step(session: Session, decision: Decision | None, ride: dict | None = None, order: dict | None = None) -> Step:
    """Apply one decision to the session and say what happens now. `ride` and `order` are the
    session's latest bookings (app/tracking.py), for a cancel or change."""
    if decision is None:
        return _handoff(session, 0.0, "The decider failed twice.")
    d = decision
    session.frustration = d.frustration
    session.angry_turns = session.angry_turns + 1 if d.frustration >= ANNOYED else 0
    if d.intent == "human_handoff" or d.action == "handoff":
        return _handoff(session, d.confidence, d.reason)
    if d.frustration >= FRUSTRATED or session.angry_turns >= 2:
        return _handoff(session, d.confidence, f"Customer is upset (frustration {d.frustration:.2f}).")

    if d.confidence < LOW_CONFIDENCE:
        session.low_confidence += 1
        if session.low_confidence >= 2:
            return _handoff(session, d.confidence, "Not understood twice in a row.")
        # Don't touch the slots on a guess; the words stay in the history.
        return Step("ask_followup", session.intent or d.intent, dict(session.slots),
                    list(session.missing_slots), d.confidence, d.reason,
                    d.followup_question_hint or "ask the user to say that again", frustration=d.frustration,
                    stage=session.stage, question="Sorry, I didn't catch that. Could you say it again?")
    session.low_confidence = 0

    if d.intent == "tracking" or d.action == "track":
        return Step("track", "tracking", dict(session.slots) if session.intent else {}, [], d.confidence,
                    d.reason, frustration=d.frustration, order_id=d.slots.order_id, stage=session.stage)

    # An allergy is noted whatever else the message was about.
    learnt = _note_allergies(session, d.slots)
    for task in d.extra_tasks:
        learnt = _note_allergies(session, task.slots) or learnt

    if d.intent == "food_ordering" and d.slots.dish and session.history:
        # Groq may mix scripts ("masala डोसा"), which is on no menu; the customer's own words may be.
        menu, said = SERVICES["food_ordering"], session.history[-1]["content"]
        if not menu.dish_names(d.slots.dish) and (heard := menu.dish_names(said)):
            d = d.model_copy(update={"slots": d.slots.model_copy(update={"dish": ", ".join(heard)})})

    move, mine = d.user_move, d.intent in (session.intent, "smalltalk")
    if move == "none" and mine and session.stage in ("offering", "confirming") and session.history:
        move = lang.bare_answer(session.history[-1]["content"]) or move
    if move == "accept" and session.intent == "food_ordering" and (n := _quantity_said(session)):
        d = d.model_copy(update={"slots": d.slots.model_copy(update={"quantity": n})})
    if move == "accept" and session.stage == "confirming" and mine and _changes_quote(session, d):
        move = "none"  # they said yes to something else: apply it and ask again
        if d.intent == "smalltalk":
            d = d.model_copy(update={"intent": session.intent, "action": "fire_endpoint"})
    now = Step("ask_followup", session.intent or d.intent, dict(session.slots), [], d.confidence, d.reason,
               frustration=d.frustration, stage=session.stage)

    if move == "question" and (d.intent == "food_ordering"
                               or (d.intent == "smalltalk" and session.intent in (None, "food_ordering"))):
        if answered := _answer_question(session, d, now):
            return answered
    if move == "question" and session.intent == "cab_booking" and mine:
        if answered := _answer_fares(session, d, now):
            return answered
    if move == "recommend" and (d.intent == "food_ordering"
                                or (d.intent == "smalltalk" and session.intent in (None, "food_ordering"))):
        if session.intent != "food_ordering":
            session.clear_task()
            session.intent = "food_ordering"
        slots = _slots_of("food_ordering", d.slots)
        session.slots.update({k: v for k, v in slots.items() if k in ("restaurant", "address")})
        session.prefs.update(_prefs_of(d.slots))
        return recommend(session, now)

    # "Cancel" or "change" about something already booked, with no quote of that kind open.
    if move in ("cancel", "change"):
        kind = d.intent if d.intent in selling.TASKS and d.intent != session.intent else None
        if d.intent == "smalltalk" and session.intent is None:
            latest = max(filter(None, (ride, order)), key=lambda b: b["started"], default=None)
            kind = latest and latest["kind"]
            if not kind and move == "cancel":
                kind = "cab_booking"
        booking = ride if kind == "cab_booking" else order
        if kind and move == "cancel" and (booking or session.intent is None):
            if booking and kind == "food_ordering" and d.choice and len(SERVICES[kind].dish_names(
                    booking["request"].get("dish"))) > 1 and SERVICES[kind].dish_names(d.choice):
                now.action, now.intent = "chat", kind
                now.question = now.hint = (f"Order {booking['id']} is already placed, so I can't take one item "
                                           f"off. Shall I cancel the whole order?")
                return now
            return cancel_booking(session, kind, booking, d.confidence, d.reason, d.frustration)
        if kind and booking and session.intent is None:
            if kind == "cab_booking":
                slots = _slots_of(kind, d.slots)
                if d.choice:
                    slots.update(SERVICES[kind].choice(d.choice))
                now.intent = kind
                return change_ride(session, booking, slots, _prefs_of(d.slots), now)
            now.action, now.intent = "chat", kind
            now.question = now.hint = (f"Order {booking['id']} is already placed, so I can't change it. I can "
                                       f"cancel it while it is being prepared, and take a new one.")
            return now

    # An answer to the question, offer or quote on the table. A yes may arrive as small talk.
    if mine:
        if session.intent == "food_ordering" and (answered := _food_answer(session, d, now)):
            return answered
        if session.stage == "offering" and session.offer and move in ("accept", "decline", "too_expensive"):
            return answer_offer(session, now, move == "accept")
        if session.intent == "cab_booking" and session.stage in ("quoting", "confirming") \
                and move == "too_expensive":
            return too_expensive(session, now)
        if session.stage == "confirming" and session.quote and move == "accept":
            return book(session, confidence=d.confidence, reason=d.reason, frustration=d.frustration)
        if session.intent == "cab_booking" and session.stage == "quoting" and move == "accept":
            options = selling.cab_options(session.slots, session.prefs)
            # "I'll take the mini" can come back as a yes; the cab they named wins over the suggested one.
            named = {**_slots_of("cab_booking", d.slots), **_named(d.model_copy(update={"intent": "cab_booking"}), session)}
            wanted = SERVICES["cab_booking"].choice(named.get("vehicle") or "").get("vehicle")
            if best := wanted and selling.option(options, wanted) or selling.recommended(options):
                session.slots["vehicle"] = best["id"]
            return advance(session, now)
        if session.intent in selling.TASKS and (
                move == "cancel" or (move == "decline" and session.stage in ("quoting", "confirming"))):
            return drop(session, d.confidence, d.reason, d.frustration)
        # "No" to a question that may be skipped.
        if session.stage == "collecting" and move == "decline" and session.missing_slots[:1] \
                and session.missing_slots[0] in selling.OPTIONAL:
            session.skipped.append(session.missing_slots[0])
            session.prefs.update(_prefs_of(d.slots))  # "no budget, but no onions please"
            return advance(session, now)

    if d.intent == "smalltalk" or d.action == "chat":
        if learnt and session.intent == "food_ordering" and session.cart:
            return advance(session, now)  # the new allergy may rule something out
        # Small talk in the middle of a task doesn't drop the task.
        return Step("chat", session.intent or "smalltalk", dict(session.slots),
                    list(session.missing_slots), d.confidence, d.reason, d.followup_question_hint,
                    frustration=d.frustration, stage=session.stage, question=open_question(session),
                    fares=_fares(session))

    # An optional question that got no answer and changed nothing is not asked again.
    asked = session.missing_slots[0] if session.stage == "collecting" and session.missing_slots \
        and session.missing_slots[0] in selling.OPTIONAL and d.intent == session.intent else None
    before = (dict(session.slots), dict(session.prefs))

    # Merge, so a slot Groq forgets to repeat isn't lost; a new intent starts empty.
    if d.intent != session.intent and session.intent is not None:
        session.clear_task()
    chosen = _named(d, session)
    session.intent, session.slots = d.intent, {**session.slots, **_slots_of(d.intent, d.slots), **chosen}
    if d.intent in selling.TASKS:
        session.prefs.update(_prefs_of(d.slots))
    if asked and not learnt and before == (session.slots, session.prefs):
        session.skipped.append(asked)
    extras = [{"intent": t.intent, "slots": _slots_of(t.intent, t.slots), "prefs": _prefs_of(t.slots)}
              for t in d.extra_tasks
              if t.intent != d.intent]
    if extras:
        session.pending = extras
    result = Step("ask_followup", d.intent, {}, [], d.confidence, d.reason, d.followup_question_hint,
                  frustration=d.frustration)
    advance(session, result)
    if not session.intent:  # a complaint fired; carry on with the next task from the message
        next_pending(session, result)
    return result
