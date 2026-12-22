"""Spacing for the live checks, so Groq's per-minute limits don't look like wrong answers."""

import asyncio
import time

from app import decider

WAITS = (20, 40)  # seconds to wait when both tries fail; a per-minute limit clears by then


class GroqStopped(Exception):
    """Groq still fails after the waits: most likely the daily limit."""


class Pace:
    """decider.decide, at least `gap` seconds apart, with a wait and another try after a failure."""

    def __init__(self, gap: float):
        self.gap, self.last, self.calls, self.real = gap, float("-inf"), 0, decider.decide

    async def decide(self, state: dict, history: list[dict]):
        for wait in (*WAITS, None):
            await asyncio.sleep(max(0.0, self.last + self.gap - time.monotonic()))
            self.last, self.calls = time.monotonic(), self.calls + 1
            if decision := await self.real(state, history):
                return decision
            if wait:
                await asyncio.sleep(wait)
        raise GroqStopped
