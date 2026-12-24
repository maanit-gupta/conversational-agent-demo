import math
import zlib

import httpx

from datetime import timedelta

from app import db, schedule_service
from app.services.base import MockService, find, fixture, text_of

_ROAD_FACTOR = 1.3  # roads are longer than straight lines
_GEO_CACHE: dict[str, tuple[float, float] | None] = {}
_DIST_CACHE: dict[tuple[str, str], float] = {}
_UA = {"User-Agent": "conversational-agent-demo/1.0"}


def _geocode_sync(place: str) -> tuple[float, float] | None:
    key = place.strip().lower()
    if not key:
        return None
    if key in _GEO_CACHE:
        return _GEO_CACHE[key]
    try:
        r = httpx.get(
            "https://nominatim.openstreetmap.org/search",
            params={"format": "jsonv2", "limit": 1, "q": place.strip()},
            headers=_UA,
            timeout=4.0,
        )
        if r.status_code == 200:
            data = r.json()
            if data:
                pt = (float(data[0]["lat"]), float(data[0]["lon"]))
                _GEO_CACHE[key] = pt
                return pt
    except Exception:
        pass
    _GEO_CACHE[key] = None
    return None


def _haversine_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lat1, lon1 = math.radians(a[0]), math.radians(a[1])
    lat2, lon2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlon = lat2 - lat1, lon2 - lon1
    s = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * 6371.0 * math.atan2(math.sqrt(s), math.sqrt(1 - s))


def _live_road_distance_km(pickup: str, drop: str) -> float | None:
    key = (pickup.strip().lower(), drop.strip().lower())
    if key in _DIST_CACHE:
        return _DIST_CACHE[key]
    p1 = _geocode_sync(pickup)
    p2 = _geocode_sync(drop)
    if not p1 or not p2:
        return None
    try:
        r = httpx.get(
            f"https://router.project-osrm.org/route/v1/driving/{p1[1]},{p1[0]};{p2[1]},{p2[0]}",
            params={"overview": "false"},
            headers=_UA,
            timeout=4.0,
        )
        if r.status_code == 200:
            routes = r.json().get("routes") or []
            if routes:
                km = round(max(1.0, float(routes[0]["distance"]) / 1000.0), 1)
                _DIST_CACHE[key] = km
                return km
    except Exception:
        pass
    km = round(max(1.0, _haversine_km(p1, p2) * 1.25), 1)
    _DIST_CACHE[key] = km
    return km


class CabBooking(MockService):
    name = "cab_booking"
    required = (("pickup",), ("drop",))
    id_prefix = "CAB"

    def __init__(self) -> None:
        super().__init__()
        self.data = fixture("fares.json")
        self.names = fixture("names.json")

    def _scheduled_dt(self, slots: dict):
        raw_time = text_of(slots.get("time"))
        if not raw_time or raw_time.lower() == "now":
            return None
        parsed = schedule_service.parse_schedule(raw_time)
        if parsed.kind == "scheduled" and parsed.pickup_dt_local is not None:
            return parsed.pickup_dt_local
        return None

    def quote(self, slots: dict) -> dict:
        """The price of this ride using live DB category/pricing when MySQL is enabled."""
        pickup = text_of(slots.get("pickup")) or "Current location"
        drop = text_of(slots.get("drop")) or "Not given"
        sched_dt = self._scheduled_dt(slots)
        all_types = self.types(pickup=pickup, scheduled_dt=sched_dt)
        if not all_types:
            return {"pickup": pickup, "drop": drop, "time": text_of(slots.get("time")) or "now",
                    "vehicle": text_of(slots.get("vehicle")) or "unavailable", "model": "Unavailable",
                    "distance_km": 0.0, "fare_inr": 0, "no_driver": True}
        wanted = text_of(slots.get("vehicle"))
        kind = self._vehicle(wanted, all_types)
        rate = all_types[kind]
        km = self._distance_km(pickup, drop)
        fare = round(rate["base_inr"] + km * rate["per_km_inr"])
        if db.is_enabled() and rate.get("category_id"):
            try:
                from app import admin_repo
                calc = admin_repo.preview_fare(
                    category_id=rate["category_id"],
                    model_id=rate.get("model_id"),
                    distance_km=km,
                    is_airport="airport" in pickup.lower() or "airport" in drop.lower(),
                )
                fare = round(calc["total_fare_inr"])
            except Exception:
                pass
        return {"pickup": pickup, "drop": drop, "time": text_of(slots.get("time")) or "now",
                "vehicle": kind, "model": rate["model"], "distance_km": km,
                "fare_inr": fare}

    def choice(self, wanted: str) -> dict:
        """A vehicle the customer named, as a slot. Nothing if it isn't one of ours."""
        wanted = text_of(wanted)
        all_types = self.types()
        kind = next((k for k, v in all_types.items() if find([k, *v.get("aliases", [])], wanted)), None)
        return {"vehicle": kind} if kind else {}

    def types(self, pickup: str = "", scheduled_dt=None) -> dict[str, dict]:
        """Every cab type: live MySQL catalog (strictly city-filtered when DB is enabled)."""
        if db.is_enabled():
            try:
                from app import admin_repo
                live = admin_repo.live_cab_types(pickup=pickup, scheduled_dt=scheduled_dt)
                if live is not None:
                    return live
            except Exception:
                pass
        return self.data["vehicles"]

    def places(self, other_end: str | None = None) -> list[str]:
        """The places we know, for tapping instead of typing, without the trip's other end."""
        other = text_of(other_end)
        return [p["name"] for p in self.data["places"] if not (other and find(p["aliases"], other))]

    def fire(self, slots: dict) -> dict:
        """Book the ride using a REAL online driver & assigned vehicle from MySQL when enabled.
        For future scheduled rides, evaluates schedules/exceptions/reservations instead of
        current live online status, and writes a driver_reservations row."""
        q = self.quote(slots)
        sched_dt = self._scheduled_dt(slots)
        is_scheduled = sched_dt is not None
        ride_id = self.new_id()
        driver_name = self.rng.choice(self.names["drivers"])
        plate = f"{self.rng.choice(self.names['plate_prefixes'])} " \
                f"{''.join(self.rng.choices('ABCDEFGHJKLMNPRSTUVWXYZ', k=2))} {self.rng.randint(1000, 9999)}"
        vehicle_label = f"{q['model']} ({q['vehicle']}), {plate}"
        status = "scheduled" if is_scheduled else ("driver_assigned" if q["time"].lower() == "now" else "scheduled")
        driver_code = None
        driver_rating = None
        est_duration_min = max(30, round((float(q["distance_km"] or 0) / 40.0) * 60)) if q["distance_km"] else 60
        sched_pickup_iso = sched_dt.replace(tzinfo=None).isoformat(sep=" ", timespec="seconds") if is_scheduled else None
        est_drop_iso = (sched_dt.replace(tzinfo=None) + timedelta(minutes=est_duration_min)).isoformat(sep=" ", timespec="seconds") if is_scheduled else None

        if db.is_enabled():
            from app import admin_repo
            if is_scheduled:
                matched = admin_repo.match_scheduled_driver_and_vehicle(
                    q["vehicle"], q["pickup"], sched_dt, duration_min=est_duration_min
                )
                reserved = bool(
                    matched and admin_repo.create_reservation(
                        matched["driver_id"], matched["vehicle_id"], ride_id,
                        matched["reserved_from"], matched["reserved_until"],
                    )
                )
            else:
                matched = admin_repo.match_driver_and_vehicle(q["vehicle"], q["pickup"])
                reserved = bool(matched and admin_repo.reserve_driver_and_vehicle(matched["driver_id"], matched["vehicle_id"]))
            if matched and reserved:
                driver_name = matched["full_name"]
                driver_code = matched.get("driver_code")
                driver_rating = matched.get("avg_rating")
                plate = matched["registration_number"]
                bname = (matched.get("brand_name") or "").strip()
                mname = (matched.get("model_name") or "").strip()
                full_model = mname if bname and mname.lower().startswith(bname.lower()) else f"{bname} {mname}".strip()
                vehicle_label = f"{full_model} ({matched['category_code']}), {plate}"
            else:
                return {
                    "ride_id": ride_id,
                    "status": "no_driver_available",
                    "booking_type": "scheduled" if is_scheduled else "immediate",
                    "scheduled_pickup_at": sched_pickup_iso,
                    "estimated_drop_at": est_drop_iso,
                    "pickup_timezone": schedule_service.DEFAULT_TZ,
                    "assignment_status": "unassigned",
                    "pickup": q["pickup"],
                    "drop": q["drop"],
                    "time": q["time"],
                    "vehicle": f"{q['model']} ({q['vehicle']})",
                    "driver": "No driver available" if is_scheduled else "No online driver available",
                    "distance_km": q["distance_km"],
                    "fare_inr": q["fare_inr"],
                    "eta_minutes": None,
                    "payment": text_of(slots.get("payment")) or "cash",
                    **({"note": note} if (note := text_of(slots.get("note"))) else {}),
                }

        return {
            "ride_id": ride_id,
            "status": status,
            "booking_type": "scheduled" if is_scheduled else "immediate",
            "scheduled_pickup_at": sched_pickup_iso,
            "estimated_drop_at": est_drop_iso,
            "pickup_timezone": schedule_service.DEFAULT_TZ,
            "assignment_status": "assigned",
            "pickup": q["pickup"],
            "drop": q["drop"],
            "time": q["time"],
            "vehicle": vehicle_label,
            "driver": driver_name,
            **({"driver_code": driver_code, "driver_rating": driver_rating} if driver_code else {}),
            "distance_km": q["distance_km"],
            "fare_inr": q["fare_inr"],
            "eta_minutes": self.rng.randint(3, 9),
            "payment": text_of(slots.get("payment")) or "cash",
            **({"note": note} if (note := text_of(slots.get("note"))) else {}),
        }

    def _vehicle(self, wanted: str, all_types: dict[str, dict] | None = None) -> str:
        pool = all_types or self.data["vehicles"]
        default_kind = self.data["default_vehicle"] if self.data["default_vehicle"] in pool else next(iter(pool))
        return next((kind for kind, v in pool.items()
                     if find([kind, *v.get("aliases", [])], wanted)), default_kind)

    def _distance_km(self, pickup: str, drop: str) -> float:
        if db.is_enabled():
            real_km = _live_road_distance_km(pickup, drop)
            if real_km is not None:
                return real_km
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
