"""The four endpoints behind one registry.

To use a real integration, subclass base.Service and swap it into SERVICES.
"""

import time
import uuid

from app.events import bus
from app.services.base import MockService, Service
from app.services.cab_booking import CabBooking
from app.services.conflict_resolution import ConflictResolution
from app.services.food_ordering import FoodOrdering
from app.services.human_handoff import HumanHandoff

SERVICES: dict[str, Service] = {
    s.name: s for s in (ConflictResolution(), FoodOrdering(), CabBooking(), HumanHandoff())
}


def fire(name: str, slots: dict, source: str, session_id: str | None = None) -> dict:
    """Run one endpoint, publish the event to every open page, and return it."""
    ts, start = time.time(), time.perf_counter()
    try:
        response, status = SERVICES[name].fire(slots), "ok"
    except Exception as e:  # a broken endpoint shows as an error card, not a dead turn
        response, status = {"error": str(e)}, "error"
    event = {"id": f"evt_{uuid.uuid4().hex[:10]}", "ts": ts, "session_id": session_id, "endpoint": name,
             "status": status, "latency_ms": int((time.perf_counter() - start) * 1000),
             "request": slots, "response": response, "source": source}
    bus.publish(event)
    return event


def reserve_ids(item_ids) -> None:
    """Keep every endpoint from issuing an ID that a restored session already holds."""
    for item_id in item_ids:
        for service in SERVICES.values():
            if isinstance(service, MockService):
                service.reserve(item_id)
