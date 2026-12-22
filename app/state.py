"""A conversation that survives the server instance changing.

Vercel may answer the next request from a different process, with none of the
first one's memory. So every response carries `state`: a compressed, HMAC-signed
snapshot of the session (its fields except the lock, the paused flag, the tracked
orders and rides, and a revision number). The browser sends it back and the server
loads it into an empty session.

A tampered or foreign snapshot is ignored. When the server's own copy has a newer
revision (for example after the agent desk handed the customer back), the server's
copy wins.
"""

import base64
import hashlib
import hmac
import json
import zlib

from app import config, handoff, services, tracking
from app.dialogue import Session

VERSION = 1
MAX_STATE_CHARS = 200_000   # what a request may carry
MAX_JSON_BYTES = 1_000_000  # what a snapshot may unpack to


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(body: bytes) -> bytes:
    return hmac.new(config.SESSION_SECRET.encode(), body, hashlib.sha256).digest()


def pack(payload: dict) -> str:
    body = zlib.compress(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(), 9)
    return f"{_b64(body)}.{_b64(_sign(body))}"


def unpack(token: str | None) -> dict | None:
    """The payload of a genuine snapshot, or None for anything else."""
    if not token or len(token) > MAX_STATE_CHARS or token.count(".") != 1:
        return None
    try:
        body, signature = (_unb64(part) for part in token.split("."))
        if not hmac.compare_digest(signature, _sign(body)):
            return None
        inflater = zlib.decompressobj()
        raw = inflater.decompress(body, MAX_JSON_BYTES)
        if inflater.unconsumed_tail:
            return None
        payload = json.loads(raw)
    except (ValueError, zlib.error):
        return None
    return payload if isinstance(payload, dict) and payload.get("v") == VERSION else None


def snapshot(session_id: str, session: Session) -> str:
    return pack({"v": VERSION, "sid": session_id, "session": session.to_dict(),
                 "paused": handoff.is_paused(session_id), "tracked": tracking.export(session_id)})


def restore(session_id: str, session: Session, token: str | None) -> bool:
    """Load a saved copy into `session` if it is genuine, is this session's, and is newer than
    what the server holds. Returns whether it was loaded."""
    payload = unpack(token)
    if not payload or payload.get("sid") != session_id:
        return False
    saved = payload.get("session")
    if not isinstance(saved, dict) or not isinstance(saved.get("revision"), int) \
            or saved["revision"] <= session.revision:
        return False
    session.load(saved)
    (handoff.pause if payload.get("paused") else handoff.resume)(session_id)
    tracked = [t for t in payload.get("tracked") or [] if isinstance(t, dict)]
    tracking.restore(session_id, tracked)
    # An order that was placed before this server saw it must not have its ID issued again.
    services.reserve_ids(str(t.get("id", "")) for t in tracked)
    handoff.rebuild(session_id, session.history)
    return True
