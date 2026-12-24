"""Automated tests for Phase 4 Admin Operations & Live Trip Management endpoints."""

from unittest.mock import patch

from fastapi.testclient import TestClient

from app import auth
from app.server import app


def _headers() -> dict[str, str]:
    token = auth.create_token({"id": 1, "email": "admin@demo.local", "role": "super_admin"})
    return {"Authorization": f"Bearer {token}"}


def test_ops_endpoints_require_auth():
    client = TestClient(app)
    for method, url, kwargs in (
        ("get", "/api/admin/drivers-ops", {}),
        ("get", "/api/admin/drivers-timeline?date=2026-12-24", {}),
        ("get", "/api/admin/trips/live", {}),
        ("get", "/api/admin/trips/history", {}),
        ("get", "/api/admin/rides/CAB-123", {}),
        ("post", "/api/admin/rides/CAB-123/complete", {"json": {}}),
        ("post", "/api/admin/rides/CAB-123/close", {"json": {"closure_reason": "Driver emergency"}}),
        ("post", "/api/admin/rides/CAB-123/reschedule", {"json": {"new_pickup_at": "2026-12-25T10:00"}}),
        ("patch", "/api/admin/rides/CAB-123/status", {"json": {"status": "in_progress"}}),
    ):
        r = getattr(client, method)(url, **kwargs)
        assert r.status_code == 401, f"{method.upper()} {url} -> {r.status_code}"


def test_drivers_ops_returns_summary_and_items():
    client = TestClient(app)
    fake = {
        "summary": {
            "total": 4, "available_now": 2, "on_trip": 2, "offline": 0,
            "scheduled_today": 1, "scheduled_tomorrow": 2, "pending_assignments": 0,
        },
        "items": [{"id": 1, "full_name": "Harpreet Singh", "availability_status": "online"}],
    }
    with patch("app.db.is_enabled", return_value=True), patch("app.admin_repo.get_drivers_ops", return_value=fake):
        r = client.get("/api/admin/drivers-ops", headers=_headers())
    assert r.status_code == 200
    assert r.json()["summary"]["on_trip"] == 2
    assert r.json()["items"][0]["full_name"] == "Harpreet Singh"


def test_drivers_timeline_validates_date_format():
    client = TestClient(app)
    with patch("app.db.is_enabled", return_value=True):
        bad = client.get("/api/admin/drivers-timeline?date=not-a-date", headers=_headers())
    assert bad.status_code == 400


def test_complete_trip_endpoint_preserves_pending_payment():
    client = TestClient(app)
    fake_res = {
        "ride_id": "CAB-100", "status": "completed",
        "final_fare_inr": 650, "payment_status": "pending", "driver_availability": "online",
    }
    with patch("app.db.is_enabled", return_value=True), patch("app.admin_repo.complete_trip_tx", return_value=fake_res) as mock_fn:
        r = client.post(
            "/api/admin/rides/CAB-100/complete",
            json={"final_fare_inr": 650, "payment_status": "pending", "admin_notes": "Smooth trip"},
            headers=_headers(),
        )
    assert r.status_code == 200
    assert r.json()["payment_status"] == "pending"
    mock_fn.assert_called_once()


def test_complete_trip_duplicate_returns_409():
    client = TestClient(app)
    with patch("app.db.is_enabled", return_value=True), patch(
        "app.admin_repo.complete_trip_tx", side_effect=ValueError("Ride cannot be completed from status 'completed'.")
    ):
        r = client.post("/api/admin/rides/CAB-100/complete", json={}, headers=_headers())
    assert r.status_code == 409


def test_close_trip_requires_reason():
    client = TestClient(app)
    with patch("app.db.is_enabled", return_value=True):
        r = client.post("/api/admin/rides/CAB-100/close", json={"closure_reason": ""}, headers=_headers())
    assert r.status_code == 422


def test_close_trip_vehicle_breakdown_returns_maintenance_flag():
    client = TestClient(app)
    fake = {
        "ride_id": "CAB-200", "status": "closed",
        "closure_reason": "Vehicle breakdown", "vehicle_maintenance": True, "driver_availability": "offline",
    }
    with patch("app.db.is_enabled", return_value=True), patch("app.admin_repo.close_trip_tx", return_value=fake):
        r = client.post(
            "/api/admin/rides/CAB-200/close",
            json={"closure_reason": "Vehicle breakdown", "admin_notes": "Flat tyre"},
            headers=_headers(),
        )
    assert r.status_code == 200
    assert r.json()["vehicle_maintenance"] is True
    assert r.json()["status"] == "closed"


def test_reschedule_conflict_returns_409():
    client = TestClient(app)
    with patch("app.db.is_enabled", return_value=True), patch(
        "app.admin_repo.reschedule_ride", side_effect=ValueError("Schedule conflict with booking CAB-300.")
    ):
        r = client.post(
            "/api/admin/rides/CAB-200/reschedule",
            json={"new_pickup_at": "2026-12-25T10:00", "reason": "Customer requested"},
            headers=_headers(),
        )
    assert r.status_code == 409
    assert "conflict" in r.text.lower()


def test_ride_detail_404_when_missing():
    client = TestClient(app)
    with patch("app.db.is_enabled", return_value=True), patch("app.admin_repo.get_ride_detail", return_value=None):
        r = client.get("/api/admin/rides/CAB-MISSING", headers=_headers())
    assert r.status_code == 404


def test_admin_html_contains_no_raw_on_trip_action_label():
    """Verify the redesigned UI shows human-readable 'On Trip' labels and complete/close controls."""
    from pathlib import Path
    html = Path("static/admin.html").read_text(encoding="utf-8")
    assert "on_trip: 'On Trip'" in html
    assert "openCompleteModal" in html
    assert "openCloseModal" in html
    assert "openTripDrawer" in html
    assert "drawCalendarSub" in html
    assert "Driver Calendar" in html
    assert "Trip History" in html
    assert "Live Trips" in html
