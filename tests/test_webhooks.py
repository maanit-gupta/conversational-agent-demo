"""Automated tests for the Sarvam webhook receiver and HMAC verification."""

import json
import time

from fastapi.testclient import TestClient

from app import config, webhook_routes
from app.server import app

client = TestClient(app)


def test_webhook_accepts_valid_hmac_signature(monkeypatch):
    secret = "whsec_test_secret_123"
    monkeypatch.setattr(config, "SARVAM_WEBHOOK_SECRET", secret)
    body = json.dumps({"event": "turn.completed", "id": "evt_101", "session_id": "s1"}).encode("utf-8")
    ts = str(int(time.time()))
    sig = webhook_routes.compute_signature(body, ts, secret)

    res = client.post(
        "/api/webhooks/sarvam",
        content=body,
        headers={"Content-Type": "application/json", "Sarvam-Timestamp": ts, "Sarvam-Signature": sig},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["ok"] is True
    assert data["event_type"] == "turn.completed"
    assert data["event_id"] == "evt_101"
    assert data["signature_valid"] is True


def test_webhook_rejects_invalid_hmac_signature(monkeypatch):
    monkeypatch.setattr(config, "SARVAM_WEBHOOK_SECRET", "whsec_real")
    body = json.dumps({"event": "turn.failed", "id": "evt_102"}).encode("utf-8")
    res = client.post(
        "/api/webhooks/sarvam",
        content=body,
        headers={"Content-Type": "application/json", "Sarvam-Timestamp": "1700000000", "Sarvam-Signature": "bad_sig"},
    )
    assert res.status_code == 401


def test_admin_webhooks_requires_auth():
    assert client.get("/api/admin/webhooks").status_code == 401
