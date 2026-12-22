"""In-process event bus behind the /events stream.

Event format, shared with the prototypes and the page:
    {"id", "ts" (unix seconds), "session_id" (null for direct HTTP calls), "endpoint", "status": "ok" | "error",
     "latency_ms", "request", "response", "source"}
"""

import asyncio


class Bus:
    """Fans events out to every open page. Use from the event loop only."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue] = set()

    def publish(self, event: dict) -> None:
        for q in self._subscribers:
            q.put_nowait(event)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subscribers.discard(q)


bus = Bus()
