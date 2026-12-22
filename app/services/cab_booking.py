import math
import zlib

from app.services.base import MockService, find, fixture, text_of

_ROAD_FACTOR = 1.3  # roads are longer than straight lines


class CabBooking(MockService):
    name = "cab_booking"
    required = (("pickup",), ("drop",))
    id_prefix = "CAB"

    def __init__(self) -> None:
        super().__init__()
        self.data = fixture("fares.json")
        self.names = fixture("names.json")

    def quote(self, slots: dict) -> dict:
        """The price of this ride and nothing else: no ID, no driver, no random numbers.
        fire() prices through here, so the quoted fare is always the booked fare."""
        pickup = text_of(slots.get("pickup")) or "Current location"
        drop = text_of(slots.get("drop")) or "Not given"
        kind = self._vehicle(text_of(slots.get("vehicle")))
        rate = self.data["vehicles"][kind]
        km = self._distance_km(pickup, drop)
        return {"pickup": pickup, "drop": drop, "time": text_of(slots.get("time")) or "now",
                "vehicle": kind, "model": rate["model"], "distance_km": km,
                "fare_inr": round(rate["base_inr"] + km * rate["per_km_inr"])}

    def choice(self, wanted: str) -> dict:
        """A vehicle the customer named, as a slot. Nothing if it isn't one of ours."""
        wanted = text_of(wanted)
        kind = next((k for k, v in self.data["vehicles"].items() if find([k, *v["aliases"]], wanted)), None)
        return {"vehicle": kind} if kind else {}

    def types(self) -> dict[str, dict]:
        """Every cab type, cheapest first: model, seats, bags and its selling line."""
        return self.data["vehicles"]

    def places(self, other_end: str | None = None) -> list[str]:
        """The places we know, for tapping instead of typing, without the trip's other end."""
        other = text_of(other_end)
        return [p["name"] for p in self.data["places"] if not (other and find(p["aliases"], other))]

    def fire(self, slots: dict) -> dict:
        """Book the ride. A `vehicle` slot is the type the customer confirmed."""
        q = self.quote(slots)
        plate = f"{self.rng.choice(self.names['plate_prefixes'])} " \
                f"{''.join(self.rng.choices('ABCDEFGHJKLMNPRSTUVWXYZ', k=2))} {self.rng.randint(1000, 9999)}"
        return {
            "ride_id": self.new_id(),
            "status": "driver_assigned" if q["time"].lower() == "now" else "scheduled",
            "pickup": q["pickup"],
            "drop": q["drop"],
            "time": q["time"],
            "vehicle": f"{q['model']} ({q['vehicle']}), {plate}",
            "driver": self.rng.choice(self.names["drivers"]),
            "distance_km": q["distance_km"],
            "fare_inr": q["fare_inr"],
            "eta_minutes": self.rng.randint(3, 9),
            "payment": text_of(slots.get("payment")) or "cash",
            **({"note": note} if (note := text_of(slots.get("note"))) else {}),
        }

    def _vehicle(self, wanted: str) -> str:
        return next((kind for kind, v in self.data["vehicles"].items()
                     if find([kind, *v["aliases"]], wanted)), self.data["default_vehicle"])

    def _distance_km(self, pickup: str, drop: str) -> float:
        (x1, y1), (x2, y2) = self._where(pickup), self._where(drop)
        return round(max(1.0, math.hypot(x1 - x2, y1 - y2) * _ROAD_FACTOR), 1)

    def _where(self, place: str) -> tuple[float, float]:
        for known in self.data["places"]:
            if find(known["aliases"], place):
                return known["x_km"], known["y_km"]
        # Unknown places get a fixed spot from their name, so the same trip
        # always costs the same. Not hash(): that changes on every run.
        h = zlib.crc32(place.lower().encode())
        return h % 17 - 8, h // 17 % 17 - 8
