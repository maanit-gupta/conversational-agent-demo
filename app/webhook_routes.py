"""Sarvam AI Webhook receiver with HMAC-SHA256 verification and MySQL logging."""

import hashlib
import hmac
import json
import logging
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request

from app import auth, config, db
from app.events import bus

log = logging.getLogger(__name__)
router = APIRouter()


def compute_signature(raw_body: bytes, timestamp: str, secret: str) -> str:
    """Compute HMAC-SHA256 hex digest over `{timestamp}.{raw_body}`."""
    key = secret.encode("utf-8")
    message = timestamp.encode("utf-8") + b"." + raw_body
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def verify_sarvam_signature(raw_body: bytes, signature: str, timestamp: str, secret: str) -> bool:
    """Constant-time check against `Sarvam-Signature` (accepts raw hex or `v1=<hex>`)."""
    if not signature or not timestamp or not secret:
        return False
    expected = compute_signature(raw_body, timestamp, secret)
    provided = signature.strip()
    if provided.startswith("v1="):
        provided = provided[3:]
    elif provided.startswith("sha256="):
        provided = provided[7:]
    return hmac.compare_digest(expected, provided.lower())


def _save_webhook_event(provider: str, event_type: str, event_id: str | None, sig_valid: bool | None, payload: dict) -> int | None:
    if not db.is_enabled():
        return None
    try:
        with db.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO webhook_events (provider, event_type, event_id, signature_valid, payload_json)
                   VALUES (%s, %s, %s, %s, %s)""",
                (
                    provider,
                    event_type,
                    event_id,
                    None if sig_valid is None else int(sig_valid),
                    json.dumps(payload, ensure_ascii=False, default=str),
                ),
            )
            return cur.lastrowid
    except Exception as e:
        log.error("Failed to persist webhook event: %s", e)
        return None


@router.post("/api/webhooks/sarvam")
async def sarvam_webhook(request: Request) -> dict:
    """Receive async webhook callbacks from Sarvam AI (turns, calls, campaigns)."""
    raw = await request.body()
    sig = request.headers.get("Sarvam-Signature", "")
    ts = request.headers.get("Sarvam-Timestamp", "")

    sig_valid: bool | None = None
    if config.SARVAM_WEBHOOK_SECRET:
        sig_valid = verify_sarvam_signature(raw, sig, ts, config.SARVAM_WEBHOOK_SECRET)
        if not sig_valid:
            raise HTTPException(status_code=401, detail="Invalid Sarvam webhook signature.")

    try:
        payload = json.loads(raw.decode("utf-8")) if raw else {}
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Invalid JSON payload.")

    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Webhook payload must be a JSON object.")

    event_type = str(payload.get("event") or payload.get("type") or payload.get("event_type") or "unknown")
    event_id = str(payload.get("id") or payload.get("event_id") or f"wh_{uuid.uuid4().hex[:10]}")

    row_id = _save_webhook_event("sarvam", event_type, event_id, sig_valid, payload)
    bus.publish({
        "id": f"evt_wh_{uuid.uuid4().hex[:8]}",
        "ts": time.time(),
        "session_id": payload.get("session_id"),
        "type": "webhook",
        "provider": "sarvam",
        "event_type": event_type,
        "event_id": event_id,
        "signature_valid": sig_valid,
    })
    return {"ok": True, "id": row_id, "event_id": event_id, "event_type": event_type, "signature_valid": sig_valid}


@router.get("/api/admin/webhooks")
async def list_webhooks(limit: int = 100, _: dict = Depends(auth.require_admin)) -> dict:
    """List recent webhook events logged in MySQL (Admin only)."""
    if not db.is_enabled():
        return {"items": []}
    limit = max(1, min(int(limit), 500))
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM webhook_events ORDER BY received_at DESC, id DESC LIMIT %s", (limit,))
        rows = cur.fetchall()
    items = []
    for r in rows:
        items.append({
            **r,
            "received_at": r["received_at"].isoformat() if r.get("received_at") else None,
        })
    return {"items": items}
