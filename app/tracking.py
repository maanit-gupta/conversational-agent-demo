"""Live status for orders, rides and tickets after their endpoint fires.

Time runs faster than real life (DEMO_SPEED) so a 30-minute delivery moves
through its stages in a few minutes on screen. State is in memory.
"""

import time

DEMO_SPEED = 10  # 1 real second = 10 simulated seconds

_STAGES = {
    "food_ordering": [("confirmed", 0.0), ("preparing", 0.08), ("picked_up", 0.55),
                      ("arriving", 0.85), ("delivered", 1.0)],
    "cab_booking": [("driver_assigned", 0.0), ("driver_arriving", 0.1), ("arrived", 0.4),
                    ("on_trip", 0.5), ("completed", 1.0)],
    "conflict_resolution": [("opened", 0.0), ("in_review", 0.2), ("resolved", 1.0)],
}
_LABELS = {
    "confirmed": "Order confirmed", "preparing": "Being prepared", "picked_up": "Picked up",
    "arriving": "Arriving soon", "delivered": "Delivered",
    "driver_assigned": "Driver assigned", "driver_arriving": "Driver on the way", "arrived": "Driver has arrived",
    "on_trip": "On trip", "completed": "Trip completed",
    "cancelled": "Cancelled",
    "opened": "Ticket opened", "in_review": "Being reviewed", "resolved": "Resolved",
}

_items: dict[str, dict] = {}  # id -> item
_by_session: dict[str, list[str]] = {}


def _id_of(endpoint: str, response: dict) -> str | None:
    return response.get({"food_ordering": "order_id", "cab_booking": "ride_id",
                         "conflict_resolution": "ticket_id"}.get(endpoint, ""))


def _total_minutes(endpoint: str, response: dict) -> float:
    if endpoint == "food_ordering":
        return float(response.get("eta_minutes") or 30)
    if endpoint == "cab_booking":
        # Wait for the driver, then the drive at about 25 km/h.
        eta = float(response.get("eta_minutes") or 5)
        trip = float(response.get("distance_km") or 10) / 25 * 60
        return (eta + trip) / 0.9  # driver arrives at 40%; the bars stay readable
    return float(response.get("respond_within_hours") or 24) * 60 / 20


def start(session_id: str | None, endpoint: str, response: dict, now: float | None = None,
          request: dict | None = None) -> dict | None:
    """Begin tracking what an endpoint just created. None for endpoints with nothing to track.
    `request` is kept so a booked ride can be changed: cancelled, then quoted again."""
    item_id = _id_of(endpoint, response)
    if endpoint not in _STAGES or not item_id:
        return None
    _items[item_id] = {"id": item_id, "kind": endpoint, "session_id": session_id,
                       "started": time.time() if now is None else now,
                       "total_minutes": _total_minutes(endpoint, response),
                       "title": _title(endpoint, response), "request": dict(request or {}),
                       "total_inr": response.get("total_inr", response.get("fare_inr"))}
    if session_id:
        _by_session.setdefault(session_id, []).append(item_id)
    return status(item_id, now)


def _title(endpoint: str, r: dict) -> str:
    if endpoint == "food_ordering":
        items = ", ".join(f"{i['quantity']} × {i['name']}" for i in r.get("items", []))
        return f"{items} from {r.get('restaurant', 'the restaurant')}"
    if endpoint == "cab_booking":
        return f"{r.get('pickup')} → {r.get('drop')} with {r.get('driver')}"
    return f"Ticket about {r.get('category', 'your issue').replace('_', ' ')}"


def status(item_id: str, now: float | None = None) -> dict | None:
    item = _items.get(item_id)
    if not item:
        return None
    now = time.time() if now is None else now
    elapsed_min = (now - item["started"]) * DEMO_SPEED / 60
    progress = min(1.0, elapsed_min / item["total_minutes"])
    stages = _STAGES[item["kind"]]
    current = [name for name, at in stages if progress >= at][-1]
    if item.get("cancelled"):
        current = "cancelled"
    return {"type": "tracking", "id": item_id, "kind": item["kind"], "session_id": item["session_id"],
            "title": item["title"], "total_inr": item.get("total_inr"),
            "stage": current, "label": _LABELS[current],
            "stages": [{"name": n, "label": _LABELS[n], "at": at} for n, at in stages],
            "progress": round(progress, 3),
            "minutes_left": max(0, round(item["total_minutes"] - elapsed_min)),
            "done": progress >= 1.0 or current == "cancelled"}


def booking(session_id: str, kind: str | None = None, wanted: str | None = None) -> dict | None:
    """The order or ride a cancel or change is about: `{id, kind, stage, request, started}`. The one
    with that ID, else the latest that has not been cancelled, of that kind if one is given."""
    kinds = (kind,) if kind else ("food_ordering", "cab_booking")
    for item_id in reversed(_by_session.get(session_id, [])):
        item = _items[item_id]
        if item["kind"] not in kinds or item.get("cancelled") or (wanted and item_id != wanted):
            continue
        return {"id": item_id, "kind": item["kind"], "stage": status(item_id)["stage"],
                "request": dict(item.get("request") or {}), "started": item["started"]}
    return None


def cancel(item_id: str) -> dict | None:
    if item_id in _items:
        _items[item_id]["cancelled"] = True
    return status(item_id)


def find(session_id: str, wanted: str | None = None) -> dict | None:
    """The item the user asks about: by ID if they gave one, else their latest order or ride."""
    if wanted:
        key = wanted.strip().upper()
        if key in _items:
            return status(key)
    ids = [i for i in _by_session.get(session_id, []) if _items[i]["kind"] != "conflict_resolution"]
    ids = [i for i in ids if not _items[i].get("cancelled")] or ids
    ids = ids or _by_session.get(session_id, [])
    return status(ids[-1]) if ids else None


def for_session(session_id: str) -> list[dict]:
    return [status(i) for i in _by_session.get(session_id, [])]


def export(session_id: str, limit: int = 10) -> list[dict]:
    """The session's items as plain data, newest last, for a saved snapshot."""
    return [dict(_items[i]) for i in _by_session.get(session_id, [])[-limit:] if i in _items]


def restore(session_id: str, items: list[dict]) -> None:
    """Put exported items back. An item this server already tracks is left as it is."""
    for item in items:
        if not isinstance(item, dict) or item.get("kind") not in _STAGES or not item.get("id"):
            continue
        if item["id"] not in _items:
            _items[item["id"]] = {**item, "session_id": session_id}
        elif item.get("cancelled"):
            _items[item["id"]]["cancelled"] = True
        ids = _by_session.setdefault(session_id, [])
        if item["id"] not in ids:
            ids.append(item["id"])


def reset() -> None:
    _items.clear()
    _by_session.clear()
