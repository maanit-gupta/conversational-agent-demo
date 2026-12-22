"""Per-session log: logs/<session_id>.jsonl, one JSON object per turn (SPEC section 9).

Holds the transcript, Groq's action JSON, endpoint requests and responses, the
reply, stage timings and cost. Never API keys, and never audio.
"""

import json
import re
import time

from app import config

_SECRETS = re.compile(r"(gsk_[A-Za-z0-9]{10,}|sk_[A-Za-z0-9_]{10,}|vercel_blob_rw_[A-Za-z0-9_]+)")
# Payment details are never wanted: a run of 12+ digits (a card or account number, spaced or not)
# and anything shaped like a UPI ID (name@bank).
_CARD = re.compile(r"(?<!\d)\d(?:[ -]?\d){11,}(?!\d)")
_UPI = re.compile(r"[\w.\-]{2,}@[A-Za-z][A-Za-z0-9.]+")


def path_for(session_id: str):
    # session_id comes from the browser, so it must not be able to name another path.
    return config.LOG_DIR / (re.sub(r"[^A-Za-z0-9_-]", "_", session_id)[:100] + ".jsonl")


def scrub(text: str) -> str:
    """Belt and braces: drop anything shaped like a key, a card number or a UPI ID, and the
    configured keys themselves."""
    for key in (config.GROQ_API_KEY, config.SARVAM_API_KEY, config.BLOB_TOKEN):
        if key:
            text = text.replace(key, "[redacted]")
    for pattern in (_SECRETS, _UPI, _CARD):
        text = pattern.sub("[redacted]", text)
    return text


def _scrubbed(value):
    """Scrub every string and long number in a record. The record's own ts and session_id are
    added afterwards: a timestamp or a random ID can hold a long run of digits."""
    if isinstance(value, dict):
        return {key: _scrubbed(v) for key, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrubbed(v) for v in value]
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, int) and abs(value) >= 10 ** 11:
        return "[redacted]"
    return value


def write(session_id: str, record: dict) -> None:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    line = json.dumps({"ts": time.time(), "session_id": session_id, **_scrubbed(record)}, ensure_ascii=False)
    with path_for(session_id).open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def read(session_id: str) -> list[dict]:
    try:
        return [json.loads(l) for l in path_for(session_id).read_text(encoding="utf-8").splitlines() if l]
    except FileNotFoundError:
        return []
