"""ResponseGenerator: natural, non-repetitive template responses in EN / HI / Hinglish."""

import random

from app import phrases
from app.local_engine.config import RESPONSE_TEMPLATES


class ResponseGenerator:
    """Selects varied local templates while avoiding back-to-back repeats."""

    def __init__(self, templates: dict[str, dict[str, list[str]]] | None = None) -> None:
        self.templates = templates if templates is not None else RESPONSE_TEMPLATES
        self._last_index: dict[tuple[str, str], int] = {}

    def render(self, key: str, language: str = "en-IN", **fmt) -> str | None:
        bucket = self.templates.get(key)
        if not bucket:
            return None
        lang_key = language if language in bucket else "en-IN"
        choices = bucket[lang_key]
        if not choices:
            return None
        prev = self._last_index.get((key, lang_key), -1)
        if len(choices) == 1:
            idx = 0
        else:
            options = [i for i in range(len(choices)) if i != prev]
            idx = random.choice(options)
        self._last_index[(key, lang_key)] = idx
        text = choices[idx]
        try:
            return text.format(**fmt) if fmt else text
        except KeyError:
            return text

    def translate(self, text: str, language: str) -> str:
        """Fallback translation using the existing app/phrases.py dictionary."""
        return phrases.translate(text, language)
