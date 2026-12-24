"""EntityExtractor: extract all cab & food entities locally without an LLM.

Supports numeric and written numbers, currency strings, multiple entities in a
single message, Hinglish phrases ("X se Y tak"), allergies, spice, diet, payment,
vehicle, dishes, restaurants, delivery notes, and order IDs.
"""

import re
from dataclasses import dataclass, field

from app.local_engine.config import (
    ALLERGEN_SYNONYMS,
    CAB_PLACE_ALIASES,
    CAB_STRICT_PLACE_ALIASES,
    NUMBER_WORDS,
    SCALE_WORDS,
    SPICE_SYNONYMS,
    VEHICLE_SYNONYMS,
)
from app.local_engine.normalizer import TextNormalizer
from app.services import SERVICES

_NUM_WORD_PATTERN = "|".join(sorted(NUMBER_WORDS.keys(), key=len, reverse=True))
_SCALE_PATTERN = "|".join(sorted(SCALE_WORDS.keys(), key=len, reverse=True))
_WORD_NUM_RE = re.compile(
    rf"\b(\d+(?:\.\d+)?|{_NUM_WORD_PATTERN})(?:\s+({_SCALE_PATTERN}))?(?:\s+(\d+|{_NUM_WORD_PATTERN}))?\b",
    re.I,
)
_BUDGET_RE = re.compile(
    r"(?:budget(?:\s+is|\s+of|\s+around|\s+about)?|under|below|within|max(?:imum)?|up\s*to|upto|less\s+than)\s*₹?\s*"
    r"([a-z0-9.\s]{1,28}?)(?=\s*(?:₹|rupees?|rs\.?|inr|bucks|,|\.|\band\b|\bfor\b|\bwith\b|\bfrom\b|\bto\b|$))"
    r"|₹\s*(\d{2,6})"
    r"|(\d{2,6})\s*(?:₹|rupees?|rs\.?|inr|bucks)\b",
    re.I,
)
_PASSENGERS_RE = re.compile(
    rf"\b(\d+|{_NUM_WORD_PATTERN})\s*(?:people|persons?|pax|passengers?|riders?|adults?|log|bande|members?|travellers?|travelers?)\b",
    re.I,
)
_LUGGAGE_RE = re.compile(
    rf"\b(\d+|{_NUM_WORD_PATTERN})\s*(?:bags?|backs?|luggage|suitcases?|backpacks?|trolleys?)\b",
    re.I,
)
_TERMINAL_EXTRACT_RE = re.compile(
    r"\b(terminal\s*\d+|t\s*-?\s*[1-4]|international\s+terminal|domestic\s+terminal)\b",
    re.I,
)
_QTY_RE = re.compile(
    rf"\b(\d+|{_NUM_WORD_PATTERN})\s*(?:plates?|bowls?|cups?|glasses?|pieces?|pcs?|orders?|servings?|x|×)\b",
    re.I,
)
_TIME_NOW_RE = re.compile(r"\b(right\s+now|now|immediately|asap|abhi|turant|urgent|instant)\b", re.I)
_TIME_LATER_RE = re.compile(
    r"\b(?:at|around|by|for)\s+(\d{1,2}(?::\d{2})?\s*(?:am|pm|o'?clock)?)\b"
    r"|\b(\d{1,2}:\d{2}\s*(?:am|pm)?)\b"
    r"|\b(\d{1,2}\s*(?:am|pm))\b"
    r"|\b(tomorrow|tonight|this\s+evening|later|baad\s+mein|baad\s+me|kal|shaam)\b",
    re.I,
)
_ROUTE_FROM_TO_RE = re.compile(
    r"\bfrom\s+(.+?)\s+too?\s+(?:the\s+)?(.+?)(?=\s+(?:right\s+now|now|today|tomorrow|at|around|under|below|within|"
    r"budget|for|with|we\s+are|we're|i\s+am|please|by\s+cash|by\s+upi)|[.,!?]|$)",
    re.I,
)
_ROUTE_HINGLISH_RE = re.compile(
    r"(.+?)\s+se\s+(.+?)\s+(?:tak|ke\s+liye|jaana|jana|chahiye)(?=\s|[.,!?]|$)",
    re.I,
)
_TO_ONLY_RE = re.compile(
    r"\b(?:to|towards|drop\s+(?:at|to|me\s+at))\s+(?:the\s+)?(.+?)(?=\s+(?:right\s+now|now|today|tomorrow|"
    r"at|around|under|below|within|budget|for|with|we\s+are|we're|please)|[.,!?]|$)",
    re.I,
)
_FROM_ONLY_RE = re.compile(
    r"\b(?:from|pick\s*(?:me\s+)?up\s+(?:at|from))\s+(?:the\s+)?(.+?)(?=\s+(?:right\s+now|now|today|tomorrow|"
    r"at|around|under|below|within|budget|for|with|we\s+are|we're|please)|[.,!?]|$)",
    re.I,
)
_ORDER_ID_RE = re.compile(r"\b((?:CAB|FD|TK|HO)-\d+)\b", re.I)
_NOTE_RE = re.compile(
    r"(?:note\s*(?:is|:)?\s*|tell\s+(?:the\s+)?(?:rider|driver|kitchen)\s*(?:to\s*)?|"
    r"instruction\s*(?:is|:)?\s*)([^.,!?]{2,80})",
    re.I,
)
_NO_NOTE_RE = re.compile(r"\b(no\s+note|no\s+instructions?|none|nothing|koi\s+note\s+nahi)\b", re.I)
_ALLERGY_CLAUSE_RE = re.compile(
    r"\b(?:allergic\s+to|allergy\s+to|allergy\s+from|allergy\s+of|no)\s+([a-z\u0900-\u097f,\s]+?)(?=[.,!?]|\band\s+(?:i|my|budget|spice|medium|mild|hot)|$)",
    re.I,
)
_NO_ALLERGY_RE = re.compile(r"\b(no\s+allerg\w*|not\s+allergic|koi\s+allergy\s+nahi)\b", re.I)
_DIET_NONVEG_RE = re.compile(r"\b(nonveg|non-veg|non\s+veg|non\s*vegetarian|meat|chicken|mutton|egg)\b", re.I)
_DIET_VEG_RE = re.compile(r"\b(vegetarian|pure\s+veg|veg|veggie|shakahari|शाकाहारी|वेज)\b", re.I)
_PAYMENT_UPI_RE = re.compile(r"\b(upi|gpay|google\s*pay|phonepe|paytm|online|qr|bhim)\b", re.I)
_PAYMENT_CASH_RE = re.compile(r"\b(cash|cod|cash\s+on\s+delivery|offline)\b", re.I)
_ALONE_RE = re.compile(r"\b(just\s+me|only\s+me|alone|solo|akel[ae])\b", re.I)
_NO_BAG_RE = re.compile(r"\b(no\s+bags?|zero\s+bags?|0\s+bags?|no\s+luggage|without\s+bags?|koi\s+bag\s+nahi)\b", re.I)


def parse_number_phrase(raw: str) -> int | None:
    """Parse digits, '1k', '₹1,000', 'one thousand', 'three hundred', 'two', 'do'."""
    s = raw.strip().lower().replace(",", "").replace("₹", "").strip()
    if not s:
        return None
    if re.fullmatch(r"\d+", s):
        return int(s)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*k", s)
    if m:
        return int(round(float(m.group(1)) * 1000))
    if s in NUMBER_WORDS:
        return NUMBER_WORDS[s]

    total = 0
    current = 0
    seen = False
    for tok in re.findall(r"[\w\u0900-\u097f]+", s):
        if tok.isdigit():
            current += int(tok)
            seen = True
        elif tok in NUMBER_WORDS:
            current += NUMBER_WORDS[tok]
            seen = True
        elif tok in SCALE_WORDS:
            scale = SCALE_WORDS[tok]
            current = (current or 1) * scale
            if scale >= 1000:
                total += current
                current = 0
            seen = True
        elif tok in ("and", "rs", "inr", "rupee", "rupees"):
            continue
        else:
            break
    return (total + current) if seen else None


@dataclass
class ExtractedEntities:
    pickup: str | None = None
    drop: str | None = None
    passengers: int | None = None
    luggage: int | None = None
    time: str | None = None
    budget_inr: int | None = None
    vehicle: str | None = None
    dish: str | None = None
    dishes: list[str] = field(default_factory=list)
    restaurant: str | None = None
    quantity: int | None = None
    diet: str | None = None
    allergies: str | None = None
    spice: str | None = None
    payment: str | None = None
    note: str | None = None
    address: str | None = None
    order_id: str | None = None

    def to_slots_dict(self) -> dict:
        out = {}
        for key in (
            "pickup", "drop", "passengers", "luggage", "time", "budget_inr",
            "vehicle", "dish", "restaurant", "quantity", "diet", "allergies",
            "spice", "payment", "note", "address", "order_id",
        ):
            val = getattr(self, key)
            if val is not None:
                out[key] = val
        return out


def _clean_place(raw: str) -> str | None:
    s = raw.strip(" .,!?।").strip()
    s = re.sub(r"^(?:the|my|from|to|too|at)\s+", "", s, flags=re.I).strip()
    s = re.sub(r"\s+(?:too|also|please|pls|bro|yaar)$", "", s, flags=re.I).strip()
    # Avoid capturing generic filler words as places.
    if not s or len(s) < 2 or s.lower() in ("now", "right now", "today", "later", "yes", "no", "ok", "okay", "skip"):
        return None
    # Match canonical Bengaluru fixture name if it's an exact/strict match.
    low = s.lower()
    for name, aliases in CAB_STRICT_PLACE_ALIASES.items():
        if low in aliases:
            return name
    for name, aliases in CAB_PLACE_ALIASES.items():
        if any(a in low for a in aliases):
            return name
    return s.title() if s.isascii() else s


class EntityExtractor:
    """Extract structured entities from a single user message locally."""

    def __init__(self, normalizer: TextNormalizer | None = None) -> None:
        self.normalizer = normalizer or TextNormalizer()

    def extract(self, text: str, *, ask_key: str | None = None) -> ExtractedEntities:
        norm = self.normalizer.normalize(text)
        ent = ExtractedEntities()
        if not norm:
            return ent

        # 1. Order / Ride / Ticket ID
        if m := _ORDER_ID_RE.search(text):
            ent.order_id = m.group(1).upper()

        # 2. Budget
        if m := _BUDGET_RE.search(norm):
            raw_budget = m.group(1) or m.group(2) or m.group(3)
            val = parse_number_phrase(raw_budget)
            if val is not None and val >= 10:
                ent.budget_inr = val
        elif ask_key == "budget_inr":
            val = parse_number_phrase(norm)
            if val is not None and val >= 10:
                ent.budget_inr = val

        # 3. Passengers & luggage
        if _ALONE_RE.search(norm):
            ent.passengers = 1
        elif m := _PASSENGERS_RE.search(norm):
            val = parse_number_phrase(m.group(1))
            if val is not None and val >= 1:
                ent.passengers = val
        if _NO_BAG_RE.search(norm):
            ent.luggage = 0
        elif m := _LUGGAGE_RE.search(norm):
            val = parse_number_phrase(m.group(1))
            if val is not None and val >= 0:
                ent.luggage = val
        elif ask_key == "luggage":
            val = parse_number_phrase(norm)
            if val is not None and val >= 0:
                ent.luggage = val

        # 3b. Airport terminal answer (e.g. "Terminal 3" or "T3")
        if ask_key == "terminal":
            if m := _TERMINAL_EXTRACT_RE.search(norm):
                term = re.sub(r"^t\s*-?\s*(\d+)$", r"Terminal \1", m.group(1).strip(), flags=re.I).title()
                ent.pickup = term
            elif re.fullmatch(r"[1-4]", norm.strip()):
                ent.pickup = f"Terminal {norm.strip()}"

        # 4. Booking time (rich EN / HI / Hinglish via schedule_service)
        if _TIME_NOW_RE.search(norm):
            ent.time = "now"
        else:
            from app.schedule_service import parse_schedule
            parsed_sched = parse_schedule(norm)
            if parsed_sched.kind == "scheduled" and parsed_sched.label:
                ent.time = parsed_sched.label
            elif parsed_sched.kind == "date_only" and parsed_sched.label:
                ent.time = parsed_sched.label
            elif m := _TIME_LATER_RE.search(norm):
                ent.time = (m.group(1) or m.group(2) or m.group(3) or m.group(4)).strip()

        # 5. Vehicle category (with STT brand fuzzy support like "Bharati Suzuki" -> Maruti/mini)
        for vehicle, aliases in VEHICLE_SYNONYMS.items():
            if any(re.search(rf"\b{re.escape(a)}\b", norm) for a in aliases):
                ent.vehicle = vehicle
                break
        if not ent.vehicle and any(w in norm for w in ("suzuki", "maruthi", "bharati suzuki", "bharti suzuki", "maruti suzuki")):
            ent.vehicle = "mini"

        # 6. Pickup & drop (avoid treating "from Chaat Junction" as cab pickup if dish/restaurant matched).
        menu = SERVICES["food_ordering"]
        ent.dishes = menu.dish_names(norm)
        if ent.dishes:
            ent.dish = ", ".join(ent.dishes)

        for r in menu.data["restaurants"]:
            names = [r["name"], *r.get("aliases", [])]
            if any(n.lower() in norm for n in names):
                ent.restaurant = r["name"]
                break
        if not ent.restaurant:
            if m := re.search(r"\bfrom\s+([a-z\s]{3,30})$", norm):
                found = menu.choice(m.group(1))
                if found:
                    ent.restaurant = found["restaurant"]

        is_food_from = bool(ent.restaurant or ent.dishes) and not ent.vehicle
        if m := _ROUTE_FROM_TO_RE.search(norm):
            ent.pickup = _clean_place(m.group(1))
            ent.drop = _clean_place(m.group(2))
        elif m := _ROUTE_HINGLISH_RE.search(norm):
            ent.pickup = _clean_place(m.group(1))
            ent.drop = _clean_place(m.group(2))
        elif not is_food_from:
            # Handle "Can you book a cab for me Chandigarh to Delhi?" (strip leading command words).
            cleaned_for_route = re.sub(
                r"^(?:can\s+you\s+|could\s+you\s+|please\s+|pls\s+|i\s+(?:want|need)\s+(?:to\s+)?)*"
                r"(?:book\s+(?:a\s+)?(?:cab|ride|taxi)\s+(?:for\s+me\s+)?|(?:a\s+)?(?:cab|ride|taxi)\s+(?:for\s+me\s+)?)*"
                r"(?:from\s+)?",
                "",
                norm,
                flags=re.I,
            ).strip()
            if m := re.match(
                r"^(.+?)\s+too?\s+(?:the\s+)?(.+?)(?=\s+(?:right\s+now|now|today|tomorrow|at|around|under|below|"
                r"within|budget|for|with|please)|[.,!?]|$)",
                cleaned_for_route,
                re.I,
            ):
                p = _clean_place(m.group(1))
                d = _clean_place(m.group(2))
                if p and d and not re.search(
                    r"\b(book|need|want|cab|taxi|ride|i|me|please|go|take|get|"
                    r"change|destination|drop|pickup|make|update|switch|set|time|date|"
                    r"passenger|passengers|bag|bags|luggage|people|person)\b",
                    p, re.I,
                ):
                    ent.pickup = p
                    ent.drop = d
            if not ent.drop:
                if m := _TO_ONLY_RE.search(norm):
                    ent.drop = _clean_place(m.group(1))
            if not ent.pickup:
                if m := _FROM_ONLY_RE.search(norm):
                    ent.pickup = _clean_place(m.group(1))

        # Short single-place answer when explicitly asked for pickup/drop.
        if ask_key == "pickup" and not ent.pickup and not ent.drop:
            ent.pickup = _clean_place(norm)
        elif ask_key == "drop" and not ent.drop:
            ent.drop = _clean_place(norm)
        elif ask_key == "address" and not ent.address and not ent.restaurant:
            ent.address = _clean_place(norm)

        # 7. Food quantity
        if m := _QTY_RE.search(norm):
            val = parse_number_phrase(m.group(1))
            if val is not None and val >= 1:
                ent.quantity = val
        elif ask_key == "quantity":
            val = parse_number_phrase(norm)
            if val is not None and val >= 1:
                ent.quantity = val
        elif ent.dishes:
            # Look for a leading number before the first dish (e.g. "two pav bhaji").
            first_dish = ent.dishes[0].lower()
            idx = norm.find(first_dish)
            if idx > 0:
                prefix = norm[:idx].strip().split()
                if prefix:
                    val = parse_number_phrase(prefix[-1])
                    if val is not None and 1 <= val <= 20:
                        ent.quantity = val

        # 8. Diet
        if _DIET_NONVEG_RE.search(norm):
            ent.diet = "nonveg"
        elif _DIET_VEG_RE.search(norm):
            ent.diet = "veg"

        # 9. Allergies
        if _NO_ALLERGY_RE.search(norm):
            ent.allergies = "none"
        else:
            found_allergens: list[str] = []
            if m := _ALLERGY_CLAUSE_RE.search(norm):
                clause = m.group(1)
                for canonical, words in ALLERGEN_SYNONYMS.items():
                    if any(re.search(rf"\b{re.escape(w)}\b", clause) for w in words):
                        found_allergens.append(canonical)
                if not found_allergens and "allergic" in norm:
                    cleaned = clause.strip()
                    if cleaned and cleaned not in ("none", "no"):
                        found_allergens.append(cleaned)
            elif "allerg" in norm:
                for canonical, words in ALLERGEN_SYNONYMS.items():
                    if any(re.search(rf"\b{re.escape(w)}\b", norm) for w in words):
                        found_allergens.append(canonical)
            if found_allergens:
                ent.allergies = ", ".join(dict.fromkeys(found_allergens))

        # 10. Spice level
        for level, aliases in SPICE_SYNONYMS.items():
            if any(re.search(rf"\b{re.escape(a)}\b", norm) for a in aliases):
                ent.spice = level
                break

        # 11. Payment method
        if _PAYMENT_UPI_RE.search(norm):
            ent.payment = "upi"
        elif _PAYMENT_CASH_RE.search(norm):
            ent.payment = "cash"

        # 12. Delivery / driver note
        if not _NO_NOTE_RE.search(norm):
            if m := _NOTE_RE.search(norm):
                ent.note = m.group(1).strip()

        return ent
