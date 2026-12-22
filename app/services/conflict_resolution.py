import re

from app.services.base import MockService, text_of

# category: (words that point to it, what we offer)
_CATEGORIES = {
    "food_quality": (r"cold|stale|bad food|undercooked|spoil|thanda|kharab|ठंडा|खराब",
                     "Refund for the affected items"),
    "late_delivery": (r"\blate\b|delay|\bder\b|देर|लेट",
                      "₹100 credit for the delay"),
    "wrong_or_missing_item": (r"missing|wrong|not deliver|never (came|arrived)|galat|nahi (aaya|mila)|गलत|नहीं (आया|मिला)",
                              "Free replacement or a refund for the item"),
    "overcharged": (r"overcharg|charged|extra money|zyada paise|ज्यादा पैसे",
                    "Fare review and a refund of the extra amount"),
    "driver_behaviour": (r"rude|misbehav|abus|badtameez|unsafe driv|बदतमीज",
                         "Complaint filed against the driver and a ₹100 credit"),
}
_OUTCOMES = [
    (r"refund|money back|paise wapas|रिफंड|पैसे वापस", "Refund to your original payment method in 3 to 5 working days"),
    (r"replace|redeliver|resend|dobara|रिप्लेस|दोबारा", "Free replacement sent today"),
]


def categorise(issue: str) -> str:
    """The complaint the user mentions first."""
    hits = [(m.start(), category) for category, (words, _) in _CATEGORIES.items()
            if (m := re.search(words, issue.lower()))]
    return min(hits)[1] if hits else "other"


class ConflictResolution(MockService):
    name = "conflict_resolution"
    required = (("issue",),)
    id_prefix = "CR"

    def fire(self, slots: dict) -> dict:
        issue = text_of(slots.get("issue"))
        wanted = text_of(slots.get("desired_outcome")).lower()
        category = categorise(issue)
        offer = _CATEGORIES[category][1] if category in _CATEGORIES else "Case review by our support team"
        return {
            "ticket_id": self.new_id(),
            "status": "opened",
            "category": category,
            "issue": issue or "Not given",
            "order_id": text_of(slots.get("order_id")) or None,
            "resolution": next((text for words, text in _OUTCOMES if re.search(words, wanted)), offer),
            "respond_within_hours": 24,
        }
