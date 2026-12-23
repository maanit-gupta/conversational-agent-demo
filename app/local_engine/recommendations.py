"""RecommendationEngine: wraps app/selling.py for cab/food recommendations & fare diffs."""

from app import selling
from app.dialogue import Session


class RecommendationEngine:
    """All pricing and recommendations come dynamically from existing fixture-backed logic."""

    def cab_options(self, slots: dict, prefs: dict) -> list[dict]:
        return selling.cab_options(slots, prefs)

    def cheapest_cab(self, slots: dict, prefs: dict) -> dict | None:
        options = [o for o in self.cab_options(slots, prefs) if o["fits"]]
        return options[0] if options else None

    def upgrade_for(self, slots: dict, prefs: dict, vehicle: str) -> dict | None:
        options = self.cab_options(slots, prefs)
        return selling.upgrade_from(options, vehicle)

    def downgrade_for(self, slots: dict, prefs: dict, vehicle: str) -> dict | None:
        options = self.cab_options(slots, prefs)
        return selling.cheaper_than(options, vehicle)

    def fare_difference(self, slots: dict, prefs: dict, from_vehicle: str, to_vehicle: str) -> int | None:
        options = self.cab_options(slots, prefs)
        a = selling.option(options, from_vehicle)
        b = selling.option(options, to_vehicle)
        if not a or not b:
            return None
        return b["fare_inr"] - a["fare_inr"]

    def food_recommendations(self, prefs: dict, restaurant: str | None = None) -> list[dict]:
        return selling.recommend(prefs, restaurant)

    def food_addon(self, session: Session) -> dict | None:
        if not session.cart:
            return None
        return selling.addon(session.cart, session.prefs)
