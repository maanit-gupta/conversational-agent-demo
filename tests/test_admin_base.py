"""Automated tests for Phase 1 Admin Base: auth, FareCalculationService, and RBAC guards."""

from fastapi.testclient import TestClient

from app import auth
from app.fare_service import FareCalculationService, select_pricing_rule
from app.server import app

client = TestClient(app)


def test_password_hash_and_verify():
    hashed = auth.hash_password("Admin@12345")
    assert hashed.startswith("scrypt$")
    assert auth.verify_password("Admin@12345", hashed) is True
    assert auth.verify_password("wrong-pass", hashed) is False


def test_token_create_decode_and_tamper():
    token = auth.create_token({"id": 1, "email": "admin@demo.local", "full_name": "Admin", "role": "super_admin"})
    payload = auth.decode_token(token)
    assert payload is not None
    assert payload["email"] == "admin@demo.local"
    assert payload["role"] == "super_admin"
    assert auth.decode_token(token + "x") is None


def test_admin_endpoints_require_auth():
    assert client.get("/api/admin/dashboard").status_code == 401
    assert client.get("/api/admin/drivers").status_code == 401
    assert client.get("/api/admin/pricing").status_code == 401
    assert client.get("/api/admin/rides").status_code == 401
    assert client.get("/admin").status_code == 200


def test_pricing_rule_priority():
    rules = [
        {"id": 1, "scope_name": "Global Cat", "category_id": 2, "model_id": None, "location_id": None, "is_active": 1},
        {"id": 2, "scope_name": "Global Model", "category_id": 2, "model_id": 5, "location_id": None, "is_active": 1},
        {"id": 3, "scope_name": "Loc Cat", "category_id": 2, "model_id": None, "location_id": 9, "is_active": 1},
        {"id": 4, "scope_name": "Loc Model", "category_id": 2, "model_id": 5, "location_id": 9, "is_active": 1},
    ]
    assert select_pricing_rule(rules, category_id=2, model_id=5, location_id=9)["id"] == 4
    assert select_pricing_rule(rules, category_id=2, model_id=99, location_id=9)["id"] == 3
    assert select_pricing_rule(rules, category_id=2, model_id=5, location_id=None)["id"] == 2
    assert select_pricing_rule(rules, category_id=2, model_id=None, location_id=None)["id"] == 1


def test_fare_calculation_distance_and_surcharges():
    svc = FareCalculationService()
    rule = {
        "id": 10,
        "scope_name": "Global Mini",
        "billing_mode": "distance",
        "base_fare": 50,
        "min_fare": 80,
        "per_km_rate": 18,
        "per_min_rate": 2,
        "included_km": 2,
        "included_min": 0,
        "waiting_rate_per_min": 3,
        "free_waiting_min": 5,
        "night_charge": 60,
        "peak_multiplier": 1.25,
        "airport_surcharge": 50,
        "booking_fee": 10,
        "platform_fee": 5,
        "tax_percent": 5,
    }
    res = svc.calculate(rule, distance_km=12, waiting_min=10, is_night=True, is_peak=True, is_airport=True)
    b = res["breakdown"]
    # billable_km = 10 -> 180; subtotal = 50 + 180 = 230; peak 1.25x = 287.50
    assert res["billable_km"] == 10.0
    assert b["distance_charge"] == 180.0
    assert b["time_charge"] == 0.0  # distance mode ignores per_min_rate
    assert b["adjusted_fare"] == 287.5
    assert b["waiting_charge"] == 15.0  # (10-5)*3
    assert b["night_charge"] == 60.0
    assert b["airport_surcharge"] == 50.0
    assert res["total_fare_inr"] == 448.88
    assert "quote_expires_at" in res


def test_fare_calculation_minimum_fare_floor():
    svc = FareCalculationService()
    rule = {"id": 1, "billing_mode": "distance_time", "base_fare": 20, "min_fare": 100, "per_km_rate": 10, "per_min_rate": 2, "tax_percent": 0}
    res = svc.calculate(rule, distance_km=1, duration_min=5)
    assert res["breakdown"]["adjusted_fare"] == 100.0
    assert res["total_fare_inr"] == 100.0
