"""The selling rules: what to ask, what to quote, and what the screen draws.

Pure functions with no I/O. Groq only extracts what the customer said; everything
here is decided by the server from `fixtures/`, so no price, item or time is ever
invented. Sarvam words the reply from the facts these functions produce.

Stages of a cab or food task:

    collecting  something required is still missing: ask exactly one question
    quoting     a choice among priced options is on screen (cab types, dishes)
    offering    one upsell offer is on the table
    confirming  a priced quote is read back and waits for an explicit yes
    booked      the endpoint fired

Nothing fires before an explicit yes. A cab: questions, all cab types quoted, one
upgrade offer, confirm. Food: dish, restaurant or address, a few questions, one
add-on, delivery note and payment, confirm. An allergy is used to filter and warn,
never to say a dish is safe.
"""

import re

from app.services import SERVICES

TASKS = ("cab_booking", "food_ordering")
STAGES = ("collecting", "quoting", "offering", "confirming", "booked")
PREF_KEYS = ("budget_inr", "diet", "spice", "allergies", "passengers", "luggage", "payment", "note")
PAYMENTS = ("cash", "upi")

# Booked items can be cancelled only while they are in one of these tracking stages.
CANCEL_STAGES: dict[str, tuple[str, ...]] = {"cab_booking": ("driver_assigned", "driver_arriving", "arrived"),
                                             "food_ordering": ("confirmed", "preparing")}

# What to ask for each missing slot, in plain English. Sarvam says it in the customer's language.
QUESTIONS = {
    "pickup": "Where should the cab pick you up?",
    "drop": "Where would you like to go?",
    "dish": "What would you like to eat?",
    "quantity": "How many would you like?",
    "restaurant": "Which restaurant should it come from, or what address should I deliver to?",
    "issue": "What went wrong?",
    # Cab questions that may be skipped, asked in this order once pickup and drop are known.
    "passengers": "How many people are travelling, and how many bags?",
    "time": "Is this for now, or later? If later, what time?",
    "budget_inr": "Do you have a budget in mind? It's fine to skip this.",
}
# Questions that may be skipped.
CAB_OPTIONAL = ("passengers", "time", "budget_inr")  # asked in this order
OPTIONAL = (*CAB_OPTIONAL, "luggage", "terminal", "diet", "spice", "payment")

SPICY = 2  # a dish this hot or hotter is worth asking about
SPICE_LABELS = ("not spicy", "mild", "medium-hot", "very hot")
ADDON_CATEGORIES = ("drink", "dessert", "side")
# The allergens the menus list, and the words for them a customer might use.
ALLERGEN_WORDS = {
    "dairy": ("dairy", "milk", "lactose", "curd", "dahi", "cheese", "butter", "ghee", "paneer",
              "doodh", "dudh", "malai", "makhan", "cream", "khoya", "mawa", "दूध", "डेयरी", "दही", "पनीर", "घी",
              "मक्खन", "मलाई"),
    "nuts": ("nut", "peanut", "cashew", "kaju", "almond", "badam", "pista", "walnut", "groundnut", "moongphali",
             "mungfali", "moongfali", "mungphali", "akhrot", "mewa", "meva", "dry fruit", "मूंगफली", "अखरोट", "पिस्ता", "काजू", "बादाम", "मेवा", "मेवे", "नट"),
    "gluten": ("gluten", "wheat", "maida", "atta", "gehu", "gehun", "sooji", "suji", "गेहूं", "गेहूँ",
               "मैदा", "आटा", "सूजी", "ग्लूटेन"),
    "mustard": ("mustard", "sarson", "rai", "सरसों", "राई"),
    "soy": ("soy", "soya", "सोया"),
    "egg": ("egg", "anda", "अंडा", "अंडे"),
    "sesame": ("sesame", "til", "तिल"),
}
_NO_ALLERGY = re.compile(r"^\W*(none|no|nil|nothing|no allerg\w*|not allergic|nahi|nahin|kuch nahi|kuch nahin|"
                         r"कोई नहीं|कुछ नहीं|नहीं)\W*$", re.I)
_LATER = ("later", "baad mein", "baad me", "बाद में")  # "later" is not yet a time
_TERMINAL_RE = re.compile(r"\b(?:terminal\s*\d+|t\s*-?\s*[1-4]|international\s+terminal|domestic\s+terminal)\b", re.I)


def needs_airport_terminal(pickup: str | None) -> bool:
    """True when pickup is an airport and no terminal has been confirmed yet."""
    text = str(pickup or "").strip()
    return bool(text and "airport" in text.lower() and not _TERMINAL_RE.search(text))


def new_prefs() -> dict:
    return dict.fromkeys(PREF_KEYS)


def question(intent: str, missing: list[str], skipped: list[str] = ()) -> dict | None:
    """The one thing to ask next: `{key, text}`, or None when nothing is missing.
    A question the customer skipped is not asked again."""
    for key in missing:
        if key not in skipped:
            return {"key": key, "text": QUESTIONS.get(key, f"Could you tell me the {key.replace('_', ' ')}?")}
    return None


def cab_question(slots: dict, prefs: dict, skipped: list[str]) -> dict | None:
    """The next question about a ride, skipping what is already known or explicitly skipped."""
    if needs_airport_terminal(slots.get("pickup")) and "terminal" not in skipped:
        return {"key": "terminal", "text": "Which terminal should I pick you up from?"}
    time = str(slots.get("time") or "").strip().lower()
    if time in _LATER:
        return {"key": "time", "text": "What time should the cab come?"}
    has_pax = prefs.get("passengers") is not None
    has_bags = prefs.get("luggage") is not None
    if not has_pax and not has_bags and "passengers" not in skipped:
        return {"key": "passengers", "text": QUESTIONS["passengers"]}
    if has_pax and not has_bags and "luggage" not in skipped:
        return {"key": "luggage", "text": "And how many bags will you have?"}
    if not has_pax and has_bags and "passengers" not in skipped:
        return {"key": "passengers", "text": "How many people are travelling?"}
    if not time and "time" not in skipped:
        return {"key": "time", "text": QUESTIONS["time"]}
    if prefs.get("budget_inr") is None and "budget_inr" not in skipped:
        return {"key": "budget_inr", "text": QUESTIONS["budget_inr"]}
    return None


# ---- cab types ------------------------------------------------------------------

def cab_options(slots: dict, prefs: dict) -> list[dict]:
    """Every cab type priced for this trip, cheapest first. The recommended one is the cheapest
    that takes the people and bags and is inside the budget, else the cheapest that takes them."""
    service = SERVICES["cab_booking"]
    people, bags, budget = prefs.get("passengers") or 1, prefs.get("luggage") or 0, prefs.get("budget_inr")
    sched_dt = service._scheduled_dt(slots) if hasattr(service, "_scheduled_dt") else None
    out = []
    for kind, info in service.types(pickup=slots.get("pickup", ""), scheduled_dt=sched_dt).items():
        fare = service.quote({**slots, "vehicle": kind})["fare_inr"]
        out.append({"id": kind, "model": info["model"], "seats": info["seats"], "bags": info["bags"],
                    "line": info["line"], "fare_inr": fare,
                    "fits": people <= info["seats"] and bags <= info["bags"],
                    "over_budget": budget is not None and fare > budget, "recommended": False})
    out.sort(key=lambda o: o["fare_inr"])
    fitting = [o for o in out if o["fits"]]
    if fitting:
        next((o for o in fitting if not o["over_budget"]), fitting[0])["recommended"] = True
    return out


def option(options: list[dict], kind: str | None) -> dict | None:
    return next((o for o in options if o["id"] == kind), None)


def recommended(options: list[dict]) -> dict | None:
    return next((o for o in options if o["recommended"]), None)


def upgrade_from(options: list[dict], kind: str) -> dict | None:
    """The next type up by price that fits and is inside the budget."""
    fare = option(options, kind)["fare_inr"]
    up = next((o for o in options if o["fits"] and o["fare_inr"] > fare), None)
    return up if up and not up["over_budget"] else None


def cheaper_than(options: list[dict], kind: str) -> dict | None:
    """The next type down by price that still fits."""
    fare = option(options, kind)["fare_inr"]
    return next((o for o in reversed(options) if o["fits"] and o["fare_inr"] < fare), None)


def make_offer(kind: str, options: list[dict], to: dict, current: str) -> dict:
    return {"kind": kind, "vehicle": to["id"], "model": to["model"], "line": to["line"],
            "fare_inr": to["fare_inr"], "difference_inr": abs(to["fare_inr"] - option(options, current)["fare_inr"])}


def offer_text(offer: dict) -> str:
    more = "more" if offer["kind"] == "upgrade" else "less"
    return (f"For {_rupees(offer['difference_inr'])} {more} you can take the {offer['vehicle']} "
            f"({offer['model']}), {_rupees(offer['fare_inr'])}. {offer['line']} Shall I switch you to it?")


def split_suggestion(options: list[dict], prefs: dict) -> dict | None:
    """Cheapest multi-cab split when no single vehicle fits everyone or all bags."""
    import math

    people = max(1, int(prefs.get("passengers") or 1))
    bags = max(0, int(prefs.get("luggage") or 0))
    best = None
    for o in options:
        by_seats = math.ceil(people / max(1, o["seats"]))
        by_bags = math.ceil(bags / max(1, o["bags"])) if bags else 1
        count = max(2, by_seats, by_bags)
        cand = {
            "count": count,
            "vehicle": o["id"],
            "model": o["model"],
            "fare_each": o["fare_inr"],
            "total_fare": o["fare_inr"] * count,
            "total_seats": o["seats"] * count,
            "total_bags": o["bags"] * count,
        }
        if best is None or cand["total_fare"] < best["total_fare"]:
            best = cand
    return best


def quoting_text(slots: dict, prefs: dict, options: list[dict]) -> str:
    if not options:
        where = slots.get("pickup") or "that location"
        return f"Sorry, there is no driver available in {where} right now. Please try another pickup location."
    best = recommended(options)
    if not best:
        split = split_suggestion(options, prefs)
        if split:
            return (f"No single cab takes that many. I'd suggest {split['count']} {split['vehicle']}s "
                    f"({split['total_seats']} seats, {split['total_bags']} bags total) for about "
                    f"{_rupees(split['total_fare'])} in all. Shall I start with the first cab?")
        big = max(options, key=lambda o: o["seats"])
        return (f"No single cab takes that many. The biggest, the {big['id']}, seats {big['seats']} with "
                f"{big['bags']} bags. Would you like to book 2 cabs instead?")
    fitting = [o for o in options if o["fits"]]
    over = ", which is over your budget" if best["over_budget"] else ""
    if len(fitting) == 1:
        return (f"I have a {best['model']} ({best['id']}) available for {_rupees(best['fare_inr'])}{over}. "
                f"Would you like to proceed?")
    return (f"I'd suggest the {best['id']} at {_rupees(best['fare_inr'])}{over}. {best['line']} "
            f"Which one would you like?")


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "item"


def _rupees(n: int | float) -> str:
    return f"₹{round(n)}"


def make_quote(intent: str, slots: dict) -> dict:
    """Price a task from its slots. `fire_slots` is what the endpoint gets after the yes, so
    the booked price is the quoted price."""
    service = SERVICES[intent]
    q = service.quote(slots)
    if intent == "cab_booking":
        ride = {k: q[k] for k in ("pickup", "drop", "time", "vehicle", "model", "distance_km", "fare_inr")}
        return {"intent": intent, "fire_slots": {**slots, "vehicle": q["vehicle"]},
                "total_inr": q["fare_inr"], "ride": ride, "cart": None}
    cart = {"restaurant": q["restaurant"], "items": q["items"]}
    return {"intent": intent, "fire_slots": {**slots, "cart": cart},
            "total_inr": q["total_inr"], "ride": None, "cart": cart, "delivery_fee_inr": q["delivery_fee_inr"]}


def quote_text(quote: dict) -> str:
    """The quote in one plain English sentence. Every figure comes from the quote."""
    if quote["ride"]:
        r = quote["ride"]
        when = "" if r["time"].lower() == "now" else f" at {r['time']}"
        return (f"{r['model']} ({r['vehicle']}) from {r['pickup']} to {r['drop']}{when}, "
                f"about {r['distance_km']:g} km: {_rupees(quote['total_inr'])}.")
    lines = ", ".join(f"{i['quantity']} × {i['name']}" for i in quote["cart"]["items"])
    return (f"{lines} from {quote['cart']['restaurant']}, plus {_rupees(quote['delivery_fee_inr'])} delivery: "
            f"{_rupees(quote['total_inr'])} in all.")


def confirm_text(quote: dict, prefs: dict | None = None) -> str:
    prefs = prefs or {}
    pay = "UPI" if prefs.get("payment") == "upi" else "cash"
    who = "driver" if quote["ride"] else "delivery"
    note = f" Note for the {who}: {prefs['note']}." if prefs.get("note") else ""
    spice = f" Spice: {prefs['spice']}." if prefs.get("spice") and not quote["ride"] else ""
    ask = "Shall I book it?" if quote["ride"] else "Shall I place the order?"
    return f"{quote_text(quote)[:-1]}, paying by {pay}.{spice}{note} {ask}"


# ---- allergies and diet -----------------------------------------------------------

def parse_allergies(value) -> list[str] | None:
    """What the customer said as a list of allergens: [] for "none", None when nothing was said.
    One we don't know ("shellfish") is kept as said, so it is still noted."""
    text = ", ".join(value) if isinstance(value, list) else str(value or "")
    text = text.strip().lower()
    if not text:
        return [] if isinstance(value, list) else None
    if _NO_ALLERGY.match(text):
        return []
    out = []
    for part in re.split(r"[,;/&+]|\band\b|\baur\b|और", text):
        part = re.sub(r"\b(i am|i'm|im|allergic|allergy|allergies|intolerant|to|from|se|hai|no|please)\b|एलर्जी",
                      " ", part).strip(" .!?")
        if not part:
            continue
        known = [name for name, words in ALLERGEN_WORDS.items()
                 if any(re.search(r"(?<!\S)" + re.escape(w) + (r"(?!\w)" if w in ("rai", "til") else ""), part)
                        for w in words)]
        out += known or [" ".join(part.split())]
    return sorted(set(out)) or None


def merge_allergies(old: list[str] | None, new: list[str]) -> list[str]:
    """Add to what is known. "None" never wipes an allergy already noted."""
    return sorted({*(old or []), *new})


def allergy_note(prefs: dict) -> str | None:
    if not prefs.get("allergies"):
        return None
    unknown = unlisted_allergies(prefs)
    said = f"Our menus don't list {' or '.join(unknown)}. " if unknown else ""
    return f"{said}The kitchen can't guarantee any dish is free of {' or '.join(prefs['allergies'])}."


def unlisted_allergies(prefs: dict) -> list[str]:
    """Allergies the menus say nothing about, so no dish can be checked against them."""
    return [a for a in prefs.get("allergies") or [] if a not in ALLERGEN_WORDS]


def dish_ok(item: dict, prefs: dict) -> bool:
    """Fits the diet and lists none of the allergens. Not a promise that it is safe."""
    if prefs.get("diet") == "veg" and not item["veg"]:
        return False
    return not set(item["allergens"]) & set(prefs.get("allergies") or [])


# ---- food -------------------------------------------------------------------------

def _menu():
    return SERVICES["food_ordering"]


def line(item: dict, qty: int = 1, extra: bool = False) -> dict:
    return {"name": item["name"], "quantity": qty, "price_inr": item["price_inr"], **({"extra": True} if extra else {})}


def food_total(lines: list[dict]) -> int:
    return sum(i["quantity"] * i["price_inr"] for i in lines) + _menu().fee_inr


def dish_id(restaurant: str, name: str) -> str:
    return f"{slug(name)}@{slug(restaurant)}"


def dish_of(option_id: str) -> tuple[str, str] | None:
    """(restaurant, dish) for a recommendation card's id."""
    return next(((r, i["name"]) for r, i in _menu().entries() if dish_id(r, i["name"]) == option_id), None)


def recommend(prefs: dict, restaurant: str | None = None) -> list[dict]:
    """Up to 3 dishes that fit the diet, the allergens and the budget (delivery included),
    popular first. If nothing fits the budget, the nearest are returned marked over it."""
    budget = prefs.get("budget_inr")
    pool = [(r, i) for r, i in _menu().entries() if dish_ok(i, prefs) and restaurant in (None, r)]
    pool = [p for p in pool if p[1]["category"] == "main"] or pool
    within = [p for p in pool if budget is None or p[1]["price_inr"] + _menu().fee_inr <= budget]
    if within:
        within.sort(key=lambda p: (not p[1]["popular"], prefs.get("diet") == "nonveg" and p[1]["veg"],
                                   p[1]["price_inr"]))
    else:
        within = sorted(pool, key=lambda p: p[1]["price_inr"])
    out, seen = [], set()
    for r, i in within:
        if i["name"] in seen:
            continue
        seen.add(i["name"])
        out.append({"id": dish_id(r, i["name"]), "dish": i["name"], "restaurant": r, "price_inr": i["price_inr"],
                    "veg": i["veg"], "spice": i["spice"], "popular": i["popular"], "recommended": not out,
                    "over_budget": budget is not None and i["price_inr"] + _menu().fee_inr > budget})
    return out[:3]


def recommend_text(recs: list[dict]) -> str:
    if not recs:
        return "I can't find a dish on our menus that fits that. Is there something you'd like to try?"
    best = recs[0]
    why = ", a favourite" if best["popular"] else ""
    over = ", which is over your budget with delivery" if best["over_budget"] else " plus delivery"
    return (f"I'd suggest the {best['dish']} from {best['restaurant']} at {_rupees(best['price_inr'])}{over}{why}. "
            f"Which would you like?")


def restaurant_options(name: str, qty: int, prefs: dict) -> list[dict]:
    """One dish at each restaurant that has it, cheapest first."""
    budget = prefs.get("budget_inr")
    out = [{"restaurant": r, "dish": name, "price_inr": _menu().item(r, name)["price_inr"], "recommended": False}
           for r in _menu().restaurants_with(name)]
    for o in out:
        o["over_budget"] = budget is not None and o["price_inr"] * qty + _menu().fee_inr > budget
    out.sort(key=lambda o: o["price_inr"])
    next((o for o in out if not o["over_budget"]), out[0])["recommended"] = True
    return out


def restaurant_text(options: list[dict]) -> str:
    prices = " and ".join(f"{_rupees(o['price_inr'])} at {o['restaurant']}" for o in options)
    return f"{options[0]['dish']} is {prices}. Which one, or shall I pick the cheaper?"


def conflict(cart: dict, prefs: dict, acknowledged: list[str]) -> dict | None:
    """The first dish in the cart that lists a named allergen, or isn't veg for a veg customer,
    and that the customer hasn't said to keep."""
    for i in cart["items"]:
        item = _menu().item(cart["restaurant"], i["name"])
        if not item:
            continue
        reasons = sorted(set(item["allergens"]) & set(prefs.get("allergies") or []))
        if prefs.get("diet") == "veg" and not item["veg"]:
            reasons.append("non-veg")
        reasons = [r for r in reasons if f"{i['name']}|{r}" not in acknowledged]
        if not reasons:
            continue
        listed = [r for r in reasons if r != "non-veg"]
        said = " and ".join(filter(None, [f"lists {' and '.join(listed)}" if listed else "",
                                          "is non-veg" if "non-veg" in reasons else ""]))
        return {"name": i["name"], "reasons": reasons,
                "text": f"{i['name']} {said}. Do you still want it?"}
    return None


def food_question(cart: dict, prefs: dict, skipped: list[str]) -> dict | None:
    """The next optional question before the cart is quoted."""
    spicy = any((item := _menu().item(cart["restaurant"], i["name"])) and item["spice"] >= SPICY
                and item["category"] == "main" for i in cart["items"])
    if "diet" not in skipped and prefs.get("diet") is None and prefs.get("allergies") is None:
        return {"key": "diet", "text": "Are you veg or non-veg, and do you have any allergies?"}
    if spicy and "spice" not in skipped and prefs.get("spice") is None:
        return {"key": "spice", "text": "How spicy would you like it: mild, medium or hot?"}
    if "budget_inr" not in skipped and prefs.get("budget_inr") is None:
        return {"key": "budget_inr", "text": "Do you have a budget in mind, delivery included? It's fine to skip this."}
    return None


def payment_question(prefs: dict, skipped: list[str]) -> dict | None:
    if "payment" in skipped or prefs.get("payment") or prefs.get("note"):
        return None
    return {"key": "payment", "text": "Any note for the delivery, and will you pay by cash or UPI?"}


def addon_for(cart: dict, prefs: dict) -> dict | None:
    """One drink, dessert or side from the same restaurant that fits the diet, lists none of
    the allergens and keeps the total within budget. Popular first, then cheapest. Nothing is
    pushed on someone whose allergy the menus don't list."""
    if unlisted_allergies(prefs):
        return None
    budget, total = prefs.get("budget_inr"), food_total(cart["items"])
    have = {i["name"] for i in cart["items"]}
    fits = [i for r, i in _menu().entries()
            if r == cart["restaurant"] and i["category"] in ADDON_CATEGORIES and i["name"] not in have
            and dish_ok(i, prefs) and (budget is None or total + i["price_inr"] <= budget)]
    if not fits:
        return None
    best = min(fits, key=lambda i: (not i["popular"], i["price_inr"]))
    return {"kind": "addon", "name": best["name"], "restaurant": cart["restaurant"], "price_inr": best["price_inr"]}


def cheaper_offer(cart: dict, prefs: dict) -> dict | None:
    """Drop an add-on, else swap the dish for the nearest cheaper one of the same kind (same
    course, veg for veg). None when this is already the lowest price. Never a discount."""
    extras = [i for i in cart["items"] if i.get("extra")]
    if extras:
        drop = max(extras, key=lambda i: i["price_inr"])
        return {"kind": "drop", "name": drop["name"], "price_inr": drop["price_inr"],
                "difference_inr": drop["price_inr"] * drop["quantity"]}
    dearest = max(cart["items"], key=lambda i: i["price_inr"] * i["quantity"])
    old = _menu().item(cart["restaurant"], dearest["name"])
    if not old:
        return None
    have = {i["name"] for i in cart["items"]} - {old["name"]}
    cheaper = [(r, i) for r, i in _menu().entries()
               if i["category"] == old["category"] and i["veg"] == old["veg"] and i["price_inr"] < old["price_inr"]
               and dish_ok(i, prefs) and i["name"] not in have
               and (r == cart["restaurant"] or len(cart["items"]) == 1)]  # one order, one kitchen
    if not cheaper:
        return None
    r, new = max(cheaper, key=lambda p: (p[0] == cart["restaurant"], p[1]["price_inr"]))
    return {"kind": "cheaper", "name": new["name"], "restaurant": r, "price_inr": new["price_inr"],
            "replaces": old["name"], "difference_inr": (old["price_inr"] - new["price_inr"]) * dearest["quantity"]}


def offer_stands(offer: dict, cart: dict, prefs: dict) -> bool:
    """Whether an offer made earlier still makes sense for this cart and these preferences."""
    names = {i["name"] for i in cart["items"]}
    if offer["kind"] == "drop":
        return offer["name"] in names
    item = _menu().item(offer["restaurant"], offer["name"])
    if not item or not dish_ok(item, prefs):
        return False
    if offer["kind"] == "cheaper":
        return offer["replaces"] in names
    budget = prefs.get("budget_inr")
    return (offer["restaurant"] == cart["restaurant"] and offer["name"] not in names
            and (budget is None or food_total(cart["items"]) + offer["price_inr"] <= budget))


def apply_offer(cart: dict, offer: dict) -> None:
    """The customer said yes to it."""
    if offer["kind"] == "addon":
        cart["items"].append(line(_menu().item(cart["restaurant"], offer["name"]), extra=True))
    elif offer["kind"] == "drop":
        remove_line(cart, offer["name"])
    else:
        old, new = offer["replaces"], offer["name"]
        cart["restaurant"] = offer["restaurant"]
        cart["items"] = [{**i, "name": new, "price_inr": offer["price_inr"]} if i["name"] == old else i
                         for i in cart["items"]]
        cart["dishes"] = [new if n == old else n for n in cart["dishes"]]
        if cart["main"] == old:
            cart["main"] = new


def remove_line(cart: dict, name: str) -> None:
    """Take a line out. If only add-ons are left, they become the order itself."""
    cart["items"] = [i for i in cart["items"] if i["name"] != name]
    if cart["items"] and all(i.get("extra") for i in cart["items"]):
        for i in cart["items"]:
            del i["extra"]
    cart["dishes"] = [i["name"] for i in cart["items"] if not i.get("extra")]
    if cart["items"] and cart["main"] not in cart["dishes"]:
        cart["main"] = cart["dishes"][0]
        cart["quantity"] = next(i["quantity"] for i in cart["items"] if i["name"] == cart["main"])


def food_offer_text(offer: dict, cart: dict) -> str:
    if offer["kind"] == "addon":
        return (f"Your total is {_rupees(food_total(cart['items']))} with delivery. "
                f"Shall I add a {offer['name']} for {_rupees(offer['price_inr'])}?")
    if offer["kind"] == "drop":
        return f"I can take off the {offer['name']} and save {_rupees(offer['difference_inr'])}. Shall I?"
    return (f"For {_rupees(offer['difference_inr'])} less you can have {offer['name']} from {offer['restaurant']}, "
            f"{_rupees(offer['price_inr'])}, instead of {offer['replaces']}. Shall I switch it?")


def dish_details(name: str, restaurant: str | None = None) -> dict | None:
    """The real details of a dish, for a question about it."""
    served = [(r, i) for r, i in _menu().entries() if i["name"] == name and restaurant in (None, r)]
    served = served or [(r, i) for r, i in _menu().entries() if i["name"] == name]
    if not served:
        return None
    item = served[0][1]
    return {"name": name, "veg": item["veg"], "spice": SPICE_LABELS[item["spice"]], "allergens": item["allergens"],
            "category": item["category"], "prices": [{"restaurant": r, "price_inr": i["price_inr"]} for r, i in served]}


def details_text(d: dict) -> str:
    price = " and ".join(f"{_rupees(p['price_inr'])} at {p['restaurant']}" for p in d["prices"])
    lists = f"and lists {' and '.join(d['allergens'])}" if d["allergens"] else "with no allergens listed"
    return f"{d['name']} is {'veg' if d['veg'] else 'non-veg'}, {d['spice']}, {lists}: {price}."


# ---- the view -----------------------------------------------------------------

def _chip(label: str, type_: str, value=None) -> dict:
    return {"label": label, "action": {"type": type_, "value": value}}


def can_cancel(kind: str, stage: str) -> bool:
    return stage in CANCEL_STAGES.get(kind, ())


def place_choices(key: str, slots: dict) -> list[str]:
    """Places to tap for a pickup or drop. The other end of the trip is left out."""
    return SERVICES["cab_booking"].places(slots.get("drop" if key == "pickup" else "pickup"))


def _ask_chips(ask: dict, slots: dict) -> list[dict]:
    """Taps that answer the question being asked."""
    key, skip = ask["key"], _chip("Skip", "skip", ask["key"])
    pref = lambda label, name, value: _chip(label, "set_pref", {"key": name, "value": value})
    if key in ("pickup", "drop"):
        return [_chip(name, "choose", name) for name in place_choices(key, slots)]
    if key == "time":
        return [_chip("Right now", "skip", key)]
    if key == "diet":
        return [pref("Veg", "diet", "veg"), pref("Non-veg", "diet", "nonveg"),
                pref("No allergies", "allergies", "none"), skip]
    if key == "spice":
        return [pref(v.title(), "spice", v) for v in ("mild", "medium", "hot")] + [skip]
    if key == "payment":
        return [pref("Cash", "payment", "cash"), pref("UPI", "payment", "upi"), skip]
    if key == "allergy":
        return [_chip("Keep it", "skip", key), _chip("Remove it", "remove_item", slug(ask["line"]))]
    return [skip] if key in OPTIONAL else []


def _option(id_: str, title: str, subtitle: str, price: int, over: bool, best: bool, value: str | None) -> dict:
    return {"id": id_, "title": title, "subtitle": subtitle, "price_inr": price, "over_budget": over,
            "recommended": best, "action": {"type": "choose", "value": value} if value else None}


def food_options(session) -> list[dict]:
    """The cards behind a food question: one dish at each restaurant, or recommended dishes."""
    key = (session.ask or {}).get("key")
    if key == "restaurant":
        name = SERVICES["food_ordering"].dish_names(session.slots.get("dish"))[0]
        qty = session.slots.get("quantity") or 1
        return [_option(o["restaurant"], o["restaurant"], o["dish"], o["price_inr"], o["over_budget"],
                        o["recommended"], o["restaurant"]) for o in restaurant_options(name, qty, session.prefs)]
    if key == "dish":
        return [_option(o["id"], o["dish"],
                        f"{o['restaurant']} · {'veg' if o['veg'] else 'non-veg'} · {SPICE_LABELS[o['spice']]}",
                        o["price_inr"], o["over_budget"], o["recommended"], o["id"])
                for o in recommend(session.prefs, session.slots.get("restaurant"))]
    return []


def build_view(session, tracked: list[dict] = ()) -> dict:
    """What the screen draws for this session. `tracked` is the session's tracking statuses."""
    task = session.intent if session.intent in TASKS else None
    stage = session.stage if task else None
    if task is None and session.stage == "booked" and session.last_fired \
            and session.last_fired["intent"] in TASKS:
        task, stage = session.last_fired["intent"], "booked"
    quote = session.quote if stage in ("quoting", "offering", "confirming") else None

    ask = session.ask if stage == "collecting" else None
    chips, options, offer = [], [], None
    if ask:
        chips = _ask_chips(ask, session.slots)
    if stage == "quoting" and task == "cab_booking":
        options = [_option(o["id"], f"{o['id'].upper() if o['id'] == 'suv' else o['id'].title()} · {o['model']}",
                           f"Seats {o['seats']}, {o['bags']} bag{'' if o['bags'] == 1 else 's'}" + ("" if o["fits"] else " · too small"),
                           o["fare_inr"], o["over_budget"], o["recommended"], o["id"] if o["fits"] else None)
                   for o in cab_options(session.slots, session.prefs)]
    elif task == "food_ordering" and stage in ("collecting", "quoting"):
        options = food_options(session)
    if stage == "offering" and session.offer:
        o = session.offer
        if task == "cab_booking":
            more = "more" if o["kind"] == "upgrade" else "less"
            id_, title, price = o["vehicle"], f"{o['model']} for {_rupees(o['difference_inr'])} {more}", o["fare_inr"]
            yes = "Yes, switch"
        else:
            id_, price = slug(o["name"]), o["price_inr"]
            title, yes = {"addon": (f"Add {o['name']} for {_rupees(price)}", "Yes, add it"),
                          "drop": (f"Remove {o['name']}, save {_rupees(o.get('difference_inr', 0))}", "Yes, remove it"),
                          "cheaper": (f"{o['name']} for {_rupees(o.get('difference_inr', 0))} less",
                                      "Yes, switch")}[o["kind"]]
        offer = {"id": id_, "title": title, "price_inr": price, "accept": {"type": "accept_offer", "value": None},
                 "decline": {"type": "decline_offer", "value": None}}
        chips = [_chip(yes, "accept_offer"), _chip("No thanks", "decline_offer")]
    if stage == "confirming":
        chips = [_chip("Book it" if quote and quote["ride"] else "Place order", "confirm"),
                 _chip("Not now", "cancel")]

    cart = None
    if task == "food_ordering" and stage != "booked" and session.cart:
        items = session.cart["items"]
        cart = {"lines": [{"id": slug(i["name"]), "name": i["name"], "qty": i["quantity"],
                           "price_inr": i["price_inr"]} for i in items],
                "fee_inr": SERVICES["food_ordering"].fee_inr, "total_inr": food_total(items)}
    ride = None
    if quote and quote["ride"]:
        r = quote["ride"]
        ride = {"pickup": r["pickup"], "drop": r["drop"], "time": r["time"], "vehicle": r["vehicle"],
                "fare_inr": r["fare_inr"], "passengers": session.prefs.get("passengers"),
                "luggage": session.prefs.get("luggage")}

    route = None
    if task == "cab_booking" and stage != "booked":
        route = {"pickup": str(session.slots["pickup"]) if session.slots.get("pickup") else None,
                 "drop": str(session.slots["drop"]) if session.slots.get("drop") else None}

    booked = [{"id": t["id"], "kind": t["kind"], "title": t["title"], "total_inr": t.get("total_inr"),
               "can_cancel": can_cancel(t["kind"], t["stage"])}
              for t in tracked if t["kind"] in TASKS and t["stage"] != "cancelled"]
    return {"task": task, "stage": stage, "ask": ask and {"key": ask["key"], "text": ask["text"]},
            "chips": chips, "options": options, "offer": offer, "cart": cart, "ride": ride,
            "route": route, "prefs": dict(session.prefs), "booked": booked}
