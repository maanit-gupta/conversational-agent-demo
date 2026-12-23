"""TextNormalizer: clean, standardize, and fix common typos/STT errors locally."""

import difflib
import re

from app.local_engine.config import SPELLING_FIXES

_MULTI_SPACE = re.compile(r"\s+")
_EDGE_PUNCT = re.compile(r"^[\s.,!?;:\"'`~()\[\]{}।]+|[\s.,!?;:\"'`~()\[\]{}।]+$")
_CURRENCY = re.compile(r"(?:₹|\b(?:rs\.?|inr|rupees?)\b)\s*", re.I)
_THOUSANDS_COMMA = re.compile(r"(?<=\d),(?=\d{3}\b)")
_SHORT_K = re.compile(r"\b(\d+(?:\.\d+)?)\s*k\b", re.I)
_TOKEN = re.compile(r"[^\s.,!?;:()\[\]{}]+")

# Generic travel/place keywords fixed dynamically via difflib (no hardcoded city list).
_FUZZY_PLACE_WORDS: tuple[str, ...] = (
    "airport", "station", "railway", "terminal", "sector", "hospital",
    "market", "junction", "highway", "expressway", "university", "college",
    "colony", "temple", "stadium", "bridge", "metro", "central", "international",
    "hotel", "garden", "palace", "tower", "avenue", "circle", "square",
)

# Multi-word fixes applied before single-token replacements.
_PHRASE_FIXES = sorted(
    ((k, v) for k, v in SPELLING_FIXES.items() if " " in k or "-" in k),
    key=lambda pair: len(pair[0]),
    reverse=True,
)


class TextNormalizer:
    """Fast, pure-Python text normalization for English, Hindi & Hinglish."""

    def __init__(self, spelling_fixes: dict[str, str] | None = None) -> None:
        self.fixes = spelling_fixes if spelling_fixes is not None else SPELLING_FIXES

    def normalize(self, text: str) -> str:
        """Return a cleaned, lowercase, typo-corrected string for matching."""
        if not text:
            return ""
        s = text.strip().lower()
        # Normalize currency formats like "₹1,000" -> "1000", "1.5k" -> "1500"
        s = _THOUSANDS_COMMA.sub("", s)
        s = _SHORT_K.sub(lambda m: str(int(round(float(m.group(1)) * 1000))), s)
        s = _CURRENCY.sub("₹", s)
        s = _MULTI_SPACE.sub(" ", s)
        for bad, good in _PHRASE_FIXES:
            if bad in s:
                s = re.sub(rf"\b{re.escape(bad)}\b", good, s)
        # Single-token spelling fixes + dynamic fuzzy fix for common travel words.
        def _fix_word(match: re.Match) -> str:
            word = match.group(0)
            if word in self.fixes:
                return self.fixes[word]
            if len(word) >= 5 and word.isascii() and word.isalpha():
                hit = difflib.get_close_matches(word, _FUZZY_PLACE_WORDS, n=1, cutoff=0.78)
                if hit:
                    return hit[0]
            return word

        s = _TOKEN.sub(_fix_word, s)
        s = _MULTI_SPACE.sub(" ", s)
        return _EDGE_PUNCT.sub("", s)

    def tokens(self, text: str) -> list[str]:
        norm = self.normalize(text)
        return re.findall(r"[\w\u0900-\u097f']+", norm)
