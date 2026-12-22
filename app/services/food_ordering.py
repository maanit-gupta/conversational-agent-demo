import difflib
import re
from typing import Any

from app.services.base import MockService, find, fixture, text_of

_NUMBER_WORDS = {word: n for n, words in enumerate(
    ["one ek एक", "two do दो", "three teen तीन", "four char चार", "five paanch पांच पाँच",
     "six chhe छह", "seven saat सात", "eight aath आठ", "nine nau नौ", "ten das दस"], 1)
    for word in words.split()}


def parse_quantity(value: Any) -> int:
    """2, "2", "2 plates", "two" and "do" are all 2. Anything unclear is 1."""
    text = text_of(value).lower()
    digits = re.search(r"\d+", text)
    if digits:
        return max(1, int(digits.group()))
    return next((_NUMBER_WORDS[w] for w in text.split() if w in _NUMBER_WORDS), 1)


def _names(entry: dict) -> list[str]:
    return [entry["name"], *entry["aliases"]]


class FoodOrdering(MockService):
    name = "food_ordering"
    required = (("dish",), ("quantity",), ("restaurant", "address"))
    id_prefix = "FD"

    def __init__(self) -> None:
        super().__init__()
        self.data = fixture("menus.json")

    def quote(self, slots: dict) -> dict:
        """The priced cart and nothing else: no ID, no random ETA. fire() prices through
        here, so the quoted total is always the booked total.

        A `cart` slot ({"restaurant", "items"}) is a cart the customer already confirmed;
        its lines are priced as given instead of being looked up again from the words."""
        kitchens = self.data["restaurants"]
        cart = slots.get("cart")
        if cart:
            items = [{"name": i["name"], "quantity": max(1, int(i["quantity"])), "price_inr": i["price_inr"]}
                     for i in cart["items"]]
            cook = next((r for r in kitchens if r["name"] == cart["restaurant"]), None)
            restaurant = cart["restaurant"]
        else:
            dish = text_of(slots.get("dish"))
            wanted = text_of(slots.get("restaurant"))
            named = self._kitchen(wanted)
            menu = named["menu"] if named else [item for r in kitchens for item in r["menu"]]
            found = self._dishes(dish, menu)
            # A restaurant we don't know keeps the name the user gave it.
            cook = named or next((r for r in kitchens if found and found[0] in r["menu"]), kitchens[0])
            restaurant = cook["name"] if named or not wanted else wanted
            quantity = parse_quantity(slots.get("quantity"))
            if found:
                # One quantity slot: it belongs to the first dish named.
                items = [{"name": item["name"], "quantity": quantity if i == 0 else 1,
                          "price_inr": item["price_inr"]} for i, item in enumerate(found)]
            else:
                items = [{"name": dish or "Chef's special", "quantity": quantity,
                          "price_inr": self.data["default_price_inr"]}]
        fee = self.data["delivery_fee_inr"]
        return {"restaurant": restaurant, "items": items, "delivery_fee_inr": fee,
                "total_inr": sum(i["quantity"] * i["price_inr"] for i in items) + fee,
                "eta_base_minutes": (cook or kitchens[0])["eta_minutes"]}

    def _kitchen(self, wanted: str) -> dict | None:
        """The restaurant named in the text, or one spelt almost the same: speech-to-text
        writes "Chat Junction" for Chaat Junction."""
        kitchens = self.data["restaurants"]
        if named := next((r for r in kitchens if find(_names(r), wanted)), None):
            return named
        spelt = {name.lower(): r for r in kitchens for name in _names(r)}
        close = difflib.get_close_matches(wanted.lower().strip(" .,!?।"), spelt, n=1, cutoff=0.88)
        return spelt[close[0]] if close else None

    def choice(self, wanted: str) -> dict:
        """A restaurant the customer named, as a slot. Nothing if it isn't one of ours."""
        named = self._kitchen(text_of(wanted))
        return {"restaurant": named["name"]} if named else {}

    @property
    def fee_inr(self) -> int:
        return self.data["delivery_fee_inr"]

    def entries(self) -> list[tuple[str, dict]]:
        """Every dish on every menu, as (restaurant name, dish)."""
        return [(r["name"], item) for r in self.data["restaurants"] for item in r["menu"]]

    def item(self, restaurant: str, name: str) -> dict | None:
        return next((item for kitchen, item in self.entries() if kitchen == restaurant and item["name"] == name), None)

    def restaurants_with(self, name: str) -> list[str]:
        return [kitchen for kitchen, item in self.entries() if item["name"] == name]

    def dish_names(self, text) -> list[str]:
        """The dishes named in text that are on any menu, in the order they were said."""
        found = self._dishes(text_of(text), [item for _, item in self.entries()])
        return list(dict.fromkeys(item["name"] for item in found))

    def fire(self, slots: dict) -> dict:
        q = self.quote(slots)
        return {
            "order_id": self.new_id(),
            "status": "confirmed",
            "restaurant": q["restaurant"],
            "items": q["items"],
            "delivery_fee_inr": q["delivery_fee_inr"],
            "total_inr": q["total_inr"],
            "deliver_to": text_of(slots.get("address")) or "Saved address",
            "eta_minutes": q["eta_base_minutes"] + self.rng.randint(-3, 7),
            # What the customer told us for the kitchen and the rider, when they did.
            **{key: slots[key] for key in ("payment", "note", "spice", "allergies") if slots.get(key)},
        }

    @staticmethod
    def _dishes(text: str, menu: list[dict]) -> list[dict]:
        """Every menu dish named in text, in the order it was said."""
        hits = []
        for alias, item in sorted(((a, item) for item in menu for a in _names(item)),
                                  key=lambda pair: len(pair[0]), reverse=True):
            span = find([alias], text)
            if span:
                hits.append((span[0], item))
                # Blank it out, so "biryani" can't match again inside "mutton biryani".
                text = text[:span[0]] + " " * (span[1] - span[0]) + text[span[1]:]
        return [item for _, item in sorted(hits, key=lambda hit: hit[0])]
