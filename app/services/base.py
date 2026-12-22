"""What every endpoint looks like, mock or real."""

import json
import random
import re
import secrets
from abc import ABC, abstractmethod
from typing import Any, Iterable

from app import config


def fixture(name: str) -> dict:
    return json.loads((config.ROOT / "fixtures" / name).read_text(encoding="utf-8"))


def text_of(value: Any) -> str:
    """A slot as clean text. Groq sends null for a slot it has not heard yet."""
    return "" if value is None else str(value).strip()


def find(aliases: Iterable[str], text: str) -> tuple[int, int] | None:
    """Span of the longest alias that starts a word in text. "dosa" finds "dosas"."""
    for alias in sorted(aliases, key=len, reverse=True):
        # Not \b: Devanagari vowel signs are not word characters, so \b splits Hindi words.
        m = re.search(r"(?<!\S)[^\w\s]*" + re.escape(alias.lower()), text.lower())
        if m:
            return m.span()
    return None


class Service(ABC):
    """One endpoint. A real integration subclasses this and takes the mock's
    place in the registry; the agent only ever calls fire()."""

    name: str
    # Each entry is a group of slots, and any one of the group will do.
    required: tuple[tuple[str, ...], ...] = ()

    def missing(self, slots: dict) -> list[str]:
        """The first slot of every required group that is still empty."""
        return [group[0] for group in self.required
                if not any(text_of(slots.get(slot)) for slot in group)]

    @abstractmethod
    def fire(self, slots: dict) -> dict:
        """Do the work and return the response. Raise on failure."""

    def choice(self, wanted: str) -> dict:
        """Slots for an option the customer named, such as a vehicle or a restaurant.
        Empty when this endpoint has no options or the name is unknown."""
        return {}


class MockService(Service):
    """Seeded, so a new instance always gives the same sequence of responses, except for the IDs."""

    id_prefix: str

    def __init__(self) -> None:
        self.rng = random.Random(self.name)
        self._used: set[str] = set()

    def new_id(self) -> str:
        """An ID no other booking has. It is random, not counted up: server instances share no
        memory, so counters that start at the same number would hand out the same IDs."""
        while True:
            item_id = f"{self.id_prefix}-{10_000_000 + secrets.randbelow(90_000_000)}"
            if item_id not in self._used:
                self._used.add(item_id)
                return item_id

    def reserve(self, item_id: str) -> None:
        """Never issue this ID. Used when a session comes back from a saved snapshot into a
        server that has not seen its order."""
        self._used.add(item_id)
