"""PyMySQL repository for Phase 1 Dynamic Cab Management System.

Provides:
- Non-destructive SQL migration execution (`migrations/001_cab_admin_schema.sql`)
- Idempotent seed data (admin user, categories, brands, models, vehicles, drivers, assignments, locations, pricing)
- Full CRUD with business rule enforcement (no duplicate active assignments, audit logging)
- Live dashboard aggregations (zero hardcoded stats)
"""

import json
import logging
import os
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app import auth, config, db
from app.fare_service import FareCalculationService, select_pricing_rule

log = logging.getLogger(__name__)
MIGRATION_FILE = config.ROOT / "migrations" / "001_cab_admin_schema.sql"
fare_service = FareCalculationService()


def _serialize_row(row: dict | None) -> dict | None:
    if row is None:
        return None
    out = {}
    for k, v in row.items():
        if isinstance(v, (datetime, date)):
            out[k] = v.isoformat()
        elif isinstance(v, Decimal):
            out[k] = float(v)
        else:
            out[k] = v
    return out


def _serialize_rows(rows: list[dict]) -> list[dict]:
    return [_serialize_row(r) for r in rows]  # type: ignore[misc]


def run_migrations() -> bool:
    """Apply SQL migration statements idempotently without touching existing data."""
    if not db.is_enabled():
        return False
    sql = MIGRATION_FILE.read_text(encoding="utf-8")
    statements = [s.strip() for s in sql.split(";") if s.strip() and not all(ln.strip().startswith("--") for ln in s.splitlines() if ln.strip())]
    with db.connect() as conn, conn.cursor() as cur:
        for stmt in statements:
            cur.execute(stmt)
    return True


def seed_defaults() -> None:
    """Idempotently seed initial admin account and sample dynamic cab catalog."""
    if not db.is_enabled():
        return
    admin_email = os.environ.get("ADMIN_EMAIL", "admin@demo.local").strip().lower()
    admin_password = os.environ.get("ADMIN_PASSWORD", "Admin@12345").strip()

    with db.connect() as conn, conn.cursor() as cur:
        # 1. Default admin user
        cur.execute("SELECT id FROM admin_users WHERE email = %s", (admin_email,))
        if not cur.fetchone():
            cur.execute(
                "INSERT INTO admin_users (email, password_hash, full_name, role) VALUES (%s,%s,%s,%s)",
                (admin_email, auth.hash_password(admin_password), "Platform Admin", "super_admin"),
            )

        # 2. Only seed catalog when vehicle_categories is empty.
        cur.execute("SELECT COUNT(*) AS cnt FROM vehicle_categories")
        if cur.fetchone()["cnt"] > 0:
            return

        categories = [
            ("Auto", "auto", "Budget three-wheeler for short city trips", "auto", 3, 1, 0, 1),
            ("Mini", "mini", "Compact hatchback for everyday rides", "car", 4, 2, 1, 2),
            ("Sedan", "sedan", "Spacious AC sedan with extra boot space", "sedan", 4, 3, 1, 3),
            ("SUV", "suv", "Large 6-seater for families and luggage", "suv", 6, 5, 1, 4),
        ]
        cat_ids: dict[str, int] = {}
        for name, code, desc, icon, pax, bags, ac, order in categories:
            cur.execute(
                """INSERT INTO vehicle_categories
                   (name, code, description, icon, default_passengers, default_luggage, ac_available, display_order)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (name, code, desc, icon, pax, bags, ac, order),
            )
            cat_ids[code] = cur.lastrowid

        brands = ["Bajaj", "Maruti Suzuki", "Hyundai", "Toyota"]
        brand_ids: dict[str, int] = {}
        for b in brands:
            cur.execute("INSERT INTO vehicle_brands (name, country) VALUES (%s, %s)", (b, "India" if b in ("Bajaj", "Maruti Suzuki") else "Global"))
            brand_ids[b] = cur.lastrowid

        models = [
            ("Bajaj", "auto", "Bajaj RE", "CNG", "cng", "manual", 3, 1, 0, 35.0),
            ("Maruti Suzuki", "mini", "WagonR", "VXi", "petrol", "manual", 4, 2, 1, 24.0),
            ("Hyundai", "sedan", "Aura", "SX", "petrol", "manual", 4, 3, 1, 20.0),
            ("Toyota", "suv", "Innova Crysta", "GX", "diesel", "automatic", 6, 5, 1, 14.0),
        ]
        model_ids: dict[str, int] = {}
        for brand, cat, name, variant, fuel, trans, pax, bags, ac, mileage in models:
            cur.execute(
                """INSERT INTO vehicle_models
                   (brand_id, category_id, name, variant, fuel_type, transmission, passenger_capacity, luggage_capacity, ac_available, avg_mileage)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (brand_ids[brand], cat_ids[cat], name, variant, fuel, trans, pax, bags, ac, mileage),
            )
            model_ids[cat] = cur.lastrowid

        vehicles = [
            ("VEH-AUTO-01", "auto", "KA 01 AE 1024", 2023, "Yellow/Green", "cng", "available"),
            ("VEH-MINI-01", "mini", "KA 05 MN 4421", 2024, "White", "petrol", "available"),
            ("VEH-SEDN-01", "sedan", "DL 01 SD 7782", 2024, "Silver", "petrol", "available"),
            ("VEH-SUV-01", "suv", "KA 51 UC 1188", 2024, "Black", "diesel", "available"),
        ]
        veh_ids: dict[str, int] = {}
        for code, cat, reg, yr, color, fuel, status in vehicles:
            cur.execute(
                """INSERT INTO vehicles (vehicle_code, model_id, registration_number, year, color, fuel_type, operational_status)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (code, model_ids[cat], reg, yr, color, fuel, status),
            )
            veh_ids[cat] = cur.lastrowid

        drivers = [
            ("DRV-001", "Harpreet Singh", "+919876543201", "harpreet@fleet.local", "Bengaluru", "Karnataka", "KA0120200011223", "online", 4.9),
            ("DRV-002", "Ravi Kumar", "+919876543202", "ravi@fleet.local", "Bengaluru", "Karnataka", "KA0520190044556", "online", 4.8),
            ("DRV-003", "Priya Sharma", "+919876543203", "priya@fleet.local", "Delhi", "Delhi", "DL0120210077889", "online", 4.9),
            ("DRV-004", "Arjun Verma", "+919876543204", "arjun@fleet.local", "Chandigarh", "Chandigarh", "CH0120220033445", "offline", 4.7),
        ]
        drv_ids: list[int] = []
        for code, name, mobile, email, city, state, lic, avail, rating in drivers:
            cur.execute(
                """INSERT INTO drivers
                   (driver_code, full_name, mobile, email, city, state, licence_number, availability_status, account_status, avg_rating)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'active',%s)""",
                (code, name, mobile, email, city, state, lic, avail, rating),
            )
            drv_ids.append(cur.lastrowid)

        for drv_id, cat in zip(drv_ids, ("auto", "mini", "sedan", "suv")):
            cur.execute(
                "INSERT INTO driver_vehicle_assignments (driver_id, vehicle_id, remarks) VALUES (%s,%s,%s)",
                (drv_id, veh_ids[cat], "Initial seeded assignment"),
            )

        locations = [
            ("Bengaluru", "Karnataka", "India", "City Center", 0, 30.0, 12.9716, 77.5946),
            ("Bengaluru", "Karnataka", "India", "Kempegowda Airport", 1, 10.0, 13.1986, 77.7066),
            ("Delhi", "Delhi", "India", "IGI Airport", 1, 15.0, 28.5562, 77.1000),
            ("Chandigarh", "Chandigarh", "India", "Tricity", 0, 20.0, 30.7333, 76.7794),
        ]
        for city, state, country, zone, is_ap, radius, lat, lng in locations:
            cur.execute(
                """INSERT INTO service_locations
                   (city, state, country, zone_name, is_airport, service_radius_km, center_lat, center_lng)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (city, state, country, zone, is_ap, radius, lat, lng),
            )

        rules = [
            ("Global Auto", cat_ids["auto"], 30, 50, 15, 0, 0, 0, 2, 5, 40, 1.25, 30, 0, 0, 5),
            ("Global Mini", cat_ids["mini"], 50, 80, 18, 0, 0, 0, 3, 5, 60, 1.30, 50, 0, 0, 5),
            ("Global Sedan", cat_ids["sedan"], 80, 120, 22, 0, 0, 0, 4, 5, 80, 1.35, 70, 0, 0, 5),
            ("Global SUV", cat_ids["suv"], 120, 180, 30, 0, 0, 0, 5, 5, 100, 1.40, 100, 0, 0, 5),
        ]
        for scope, cid, base, minf, pkm, pmin, ikm, imin, wmin, fwait, night, peak, airport, bfee, pfee, tax in rules:
            cur.execute(
                """INSERT INTO pricing_rules
                   (scope_name, category_id, billing_mode, base_fare, min_fare, per_km_rate, per_min_rate,
                    included_km, included_min, waiting_rate_per_min, free_waiting_min, night_charge,
                    peak_multiplier, airport_surcharge, booking_fee, platform_fee, tax_percent)
                   VALUES (%s,%s,'distance',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (scope, cid, base, minf, pkm, pmin, ikm, imin, wmin, fwait, night, peak, airport, bfee, pfee, tax),
            )
        cur.execute(
            "INSERT INTO audit_logs (actor, action, entity_type, entity_id, details_json) VALUES (%s,%s,%s,%s,%s)",
            ("system", "SEED", "system", "init", json.dumps({"categories": 4, "drivers": 4, "vehicles": 4})),
        )


def log_audit(actor: str, action: str, entity_type: str, entity_id: Any = None, details: dict | None = None) -> None:
    if not db.is_enabled():
        return
    try:
        with db.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO audit_logs (actor, action, entity_type, entity_id, details_json) VALUES (%s,%s,%s,%s,%s)",
                (actor, action, entity_type, str(entity_id) if entity_id is not None else None,
                 json.dumps(details or {}, ensure_ascii=False, default=str)),
            )
    except Exception as e:
        log.warning("Audit log write failed: %s", e)


def get_admin_by_email(email: str) -> dict | None:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM admin_users WHERE email = %s AND is_active = 1", (email.strip().lower(),))
        return cur.fetchone()


def get_dashboard() -> dict:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT
                 COUNT(*) AS total,
                 SUM(account_status = 'active') AS active,
                 SUM(availability_status = 'online') AS online,
                 SUM(availability_status = 'offline') AS offline,
                 SUM(availability_status IN ('reserved','on_trip')) AS busy,
                 ROUND(AVG(avg_rating), 2) AS avg_rating
               FROM drivers WHERE is_active = 1"""
        )
        d = cur.fetchone()
        cur.execute(
            """SELECT
                 COUNT(*) AS total,
                 SUM(operational_status = 'available') AS available,
                 SUM(operational_status = 'maintenance') AS maintenance,
                 SUM(operational_status = 'on_trip') AS on_trip
               FROM vehicles WHERE is_active = 1"""
        )
        v = cur.fetchone()
        cur.execute(
            """SELECT
                 COUNT(*) AS total,
                 SUM(DATE(created_at) = CURDATE()) AS today,
                 SUM(status IN ('driver_assigned','scheduled')) AS active,
                 SUM(status = 'completed') AS completed,
                 SUM(status = 'cancelled') AS cancelled,
                 COALESCE(SUM(CASE WHEN DATE(created_at) = CURDATE() AND status != 'cancelled' THEN fare_inr ELSE 0 END), 0) AS today_revenue,
                 COALESCE(SUM(CASE WHEN status != 'cancelled' THEN fare_inr ELSE 0 END), 0) AS total_revenue,
                 ROUND(COALESCE(AVG(CASE WHEN status != 'cancelled' THEN fare_inr END), 0), 2) AS avg_fare,
                 ROUND(COALESCE(AVG(CASE WHEN status != 'cancelled' THEN distance_km END), 0), 2) AS avg_distance_km
               FROM cab_bookings"""
        )
        b = cur.fetchone()
        cur.execute("SELECT COUNT(*) AS total FROM food_orders")
        food_total = cur.fetchone()["total"]
        cur.execute("SELECT COUNT(*) AS total FROM handoffs WHERE status = 'waiting'")
        handoff_waiting = cur.fetchone()["total"]
        cur.execute("SELECT * FROM cab_bookings ORDER BY created_at DESC LIMIT 8")
        recent_rides = _serialize_rows(cur.fetchall())
    return {
        "drivers": _serialize_row(d),
        "vehicles": _serialize_row(v),
        "rides": _serialize_row(b),
        "food_orders_total": int(food_total or 0),
        "handoffs_waiting": int(handoff_waiting or 0),
        "recent_rides": recent_rides,
    }


def list_table(table: str, *, search: str = "", limit: int = 100) -> list[dict]:
    limit = max(1, min(int(limit), 500))
    queries = {
        "categories": "SELECT * FROM vehicle_categories ORDER BY display_order, name LIMIT %s",
        "brands": "SELECT * FROM vehicle_brands ORDER BY name LIMIT %s",
        "models": """SELECT m.*, b.name AS brand_name, c.name AS category_name, c.code AS category_code
                     FROM vehicle_models m
                     JOIN vehicle_brands b ON b.id = m.brand_id
                     JOIN vehicle_categories c ON c.id = m.category_id
                     ORDER BY c.display_order, b.name, m.name LIMIT %s""",
        "vehicles": """SELECT v.*, m.name AS model_name, b.name AS brand_name, c.name AS category_name,
                              d.full_name AS assigned_driver_name, d.driver_code AS assigned_driver_code
                       FROM vehicles v
                       JOIN vehicle_models m ON m.id = v.model_id
                       JOIN vehicle_brands b ON b.id = m.brand_id
                       JOIN vehicle_categories c ON c.id = m.category_id
                       LEFT JOIN driver_vehicle_assignments a ON a.vehicle_id = v.id AND a.is_active = 1
                       LEFT JOIN drivers d ON d.id = a.driver_id
                       ORDER BY v.id DESC LIMIT %s""",
        "drivers": """SELECT d.*, v.registration_number AS assigned_vehicle_reg, m.name AS assigned_model_name
                      FROM drivers d
                      LEFT JOIN driver_vehicle_assignments a ON a.driver_id = d.id AND a.is_active = 1
                      LEFT JOIN vehicles v ON v.id = a.vehicle_id
                      LEFT JOIN vehicle_models m ON m.id = v.model_id
                      ORDER BY d.id DESC LIMIT %s""",
        "assignments": """SELECT a.*, d.full_name AS driver_name, d.driver_code,
                                 v.registration_number, v.vehicle_code, m.name AS model_name
                          FROM driver_vehicle_assignments a
                          JOIN drivers d ON d.id = a.driver_id
                          JOIN vehicles v ON v.id = a.vehicle_id
                          JOIN vehicle_models m ON m.id = v.model_id
                          ORDER BY a.is_active DESC, a.assigned_at DESC LIMIT %s""",
        "locations": "SELECT * FROM service_locations ORDER BY city, zone_name LIMIT %s",
        "pricing": """SELECT p.*, c.name AS category_name, c.code AS category_code,
                             m.name AS model_name, l.city AS location_city, l.zone_name AS location_zone
                      FROM pricing_rules p
                      LEFT JOIN vehicle_categories c ON c.id = p.category_id
                      LEFT JOIN vehicle_models m ON m.id = p.model_id
                      LEFT JOIN service_locations l ON l.id = p.location_id
                      ORDER BY p.is_active DESC, p.id DESC LIMIT %s""",
        "rides": "SELECT * FROM cab_bookings ORDER BY created_at DESC LIMIT %s",
        "audit_logs": "SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT %s",
    }
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(queries[table], (limit,))
        rows = _serialize_rows(cur.fetchall())
    if search:
        q = search.strip().lower()
        rows = [r for r in rows if any(q in str(v).lower() for v in r.values() if v is not None)]
    return rows


def create_assignment(driver_id: int, vehicle_id: int, remarks: str = "", actor: str = "admin") -> dict:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, account_status, availability_status FROM drivers WHERE id = %s AND is_active = 1", (driver_id,))
        drv = cur.fetchone()
        if not drv:
            raise ValueError("Driver not found.")
        if drv["availability_status"] == "on_trip":
            raise ValueError("Cannot reassign driver during an active ride.")

        cur.execute("SELECT id, operational_status FROM vehicles WHERE id = %s AND is_active = 1", (vehicle_id,))
        veh = cur.fetchone()
        if not veh:
            raise ValueError("Vehicle not found.")
        if veh["operational_status"] in ("inactive", "maintenance", "on_trip"):
            raise ValueError(f"Vehicle is currently {veh['operational_status']}.")

        cur.execute("SELECT id FROM driver_vehicle_assignments WHERE driver_id = %s AND is_active = 1", (driver_id,))
        if cur.fetchone():
            raise ValueError("Driver already has an active vehicle assignment. Unassign first.")
        cur.execute("SELECT id FROM driver_vehicle_assignments WHERE vehicle_id = %s AND is_active = 1", (vehicle_id,))
        if cur.fetchone():
            raise ValueError("Vehicle is already assigned to another driver. Unassign first.")

        cur.execute(
            "INSERT INTO driver_vehicle_assignments (driver_id, vehicle_id, remarks) VALUES (%s,%s,%s)",
            (driver_id, vehicle_id, remarks or None),
        )
        aid = cur.lastrowid
    log_audit(actor, "ASSIGN", "assignment", aid, {"driver_id": driver_id, "vehicle_id": vehicle_id})
    return {"id": aid, "driver_id": driver_id, "vehicle_id": vehicle_id, "is_active": 1}


def unassign(assignment_id: int, actor: str = "admin") -> bool:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE driver_vehicle_assignments SET is_active = 0, unassigned_at = NOW() WHERE id = %s AND is_active = 1",
            (assignment_id,),
        )
        ok = cur.rowcount > 0
    if ok:
        log_audit(actor, "UNASSIGN", "assignment", assignment_id)
    return ok


def _driver_city_in_pickup(cur, pickup: str) -> str | None:
    """If pickup mentions a city where we have active drivers, return that canonical city name."""
    low = (pickup or "").lower()
    if not low:
        return None
    cur.execute("SELECT DISTINCT city FROM drivers WHERE is_active = 1 AND city IS NOT NULL AND city != ''")
    for row in cur.fetchall():
        city = str(row["city"]).strip()
        if city and city.lower() in low:
            return city
    return None


def live_cab_types(pickup: str = "") -> dict[str, dict] | None:
    """Return active DB-backed cab categories with default model & pricing.

    When `pickup` is given, only categories with an online, available driver
    in that city are returned (returns `{}` when no driver is available there).
    Returns `None` only when the database is disabled.
    """
    if not db.is_enabled():
        return None
    with db.connect() as conn, conn.cursor() as cur:
        city = _driver_city_in_pickup(cur, pickup)
        if pickup and not city:
            return {}
        if city:
            cur.execute(
                """SELECT c.id AS category_id, c.code, c.name, c.description,
                          c.default_passengers, c.default_luggage,
                          m.id AS model_id, m.name AS model_name, b.name AS brand_name,
                          m.passenger_capacity, m.luggage_capacity,
                          p.base_fare, p.per_km_rate
                   FROM drivers d
                   JOIN driver_vehicle_assignments a ON a.driver_id = d.id AND a.is_active = 1
                   JOIN vehicles v ON v.id = a.vehicle_id AND v.is_active = 1 AND v.operational_status = 'available'
                   JOIN vehicle_models m ON m.id = v.model_id AND m.is_active = 1
                   JOIN vehicle_brands b ON b.id = m.brand_id
                   JOIN vehicle_categories c ON c.id = m.category_id AND c.is_active = 1
                   LEFT JOIN pricing_rules p ON p.category_id = c.id AND p.model_id IS NULL
                        AND p.location_id IS NULL AND p.is_active = 1
                   WHERE d.is_active = 1
                     AND d.account_status = 'active'
                     AND d.availability_status = 'online'
                     AND LOWER(d.city) = LOWER(%s)
                   ORDER BY c.display_order, c.id, m.id""",
                (city,),
            )
        else:
            cur.execute(
                """SELECT c.id AS category_id, c.code, c.name, c.description,
                          c.default_passengers, c.default_luggage,
                          m.id AS model_id, m.name AS model_name, b.name AS brand_name,
                          m.passenger_capacity, m.luggage_capacity,
                          p.base_fare, p.per_km_rate
                   FROM vehicle_categories c
                   LEFT JOIN vehicle_models m ON m.category_id = c.id AND m.is_active = 1
                   LEFT JOIN vehicle_brands b ON b.id = m.brand_id
                   LEFT JOIN pricing_rules p ON p.category_id = c.id AND p.model_id IS NULL
                        AND p.location_id IS NULL AND p.is_active = 1
                   WHERE c.is_active = 1
                   ORDER BY c.display_order, c.id, m.id"""
            )
        rows = cur.fetchall()
    out: dict[str, dict] = {}
    for r in rows:
        code = str(r["code"]).lower()
        if code in out:
            continue
        bname = (r.get("brand_name") or "").strip()
        mname = (r.get("model_name") or "").strip()
        if bname and mname:
            model_label = mname if mname.lower().startswith(bname.lower()) else f"{bname} {mname}"
        else:
            model_label = mname or bname or r["name"]
        out[code] = {
            "category_id": r["category_id"],
            "model_id": r.get("model_id"),
            "model": model_label,
            "base_inr": float(r["base_fare"]) if r.get("base_fare") is not None else 50.0,
            "per_km_inr": float(r["per_km_rate"]) if r.get("per_km_rate") is not None else 18.0,
            "aliases": [],
            "seats": int(r.get("passenger_capacity") or r["default_passengers"] or 4),
            "bags": int(r.get("luggage_capacity") or r["default_luggage"] or 2),
            "line": r.get("description") or f"{r['name']} with {r.get('passenger_capacity') or r['default_passengers']} seats.",
        }
    return out


def match_driver_and_vehicle(category_code: str, pickup: str = "") -> dict | None:
    """Find the best real online driver with an active available assigned vehicle.

    Strictly matches the pickup city when pickup mentions a known driver city
    (so a Delhi pickup never assigns a Chandigarh/Bengaluru driver).
    """
    if not db.is_enabled():
        return None
    with db.connect() as conn, conn.cursor() as cur:
        city = _driver_city_in_pickup(cur, pickup)
        if city:
            cur.execute(
                """SELECT d.id AS driver_id, d.driver_code, d.full_name, d.city, d.avg_rating,
                          v.id AS vehicle_id, v.registration_number, v.color,
                          m.id AS model_id, m.name AS model_name, b.name AS brand_name,
                          c.code AS category_code, c.name AS category_name
                   FROM drivers d
                   JOIN driver_vehicle_assignments a ON a.driver_id = d.id AND a.is_active = 1
                   JOIN vehicles v ON v.id = a.vehicle_id AND v.is_active = 1
                        AND v.operational_status = 'available'
                   JOIN vehicle_models m ON m.id = v.model_id AND m.is_active = 1
                   JOIN vehicle_brands b ON b.id = m.brand_id
                   JOIN vehicle_categories c ON c.id = m.category_id AND c.is_active = 1
                   WHERE d.is_active = 1
                     AND d.account_status = 'active'
                     AND d.availability_status = 'online'
                     AND LOWER(c.code) = LOWER(%s)
                     AND LOWER(d.city) = LOWER(%s)
                   ORDER BY d.avg_rating DESC, d.total_rides ASC, d.id ASC""",
                (category_code, city),
            )
        else:
            cur.execute(
                """SELECT d.id AS driver_id, d.driver_code, d.full_name, d.city, d.avg_rating,
                          v.id AS vehicle_id, v.registration_number, v.color,
                          m.id AS model_id, m.name AS model_name, b.name AS brand_name,
                          c.code AS category_code, c.name AS category_name
                   FROM drivers d
                   JOIN driver_vehicle_assignments a ON a.driver_id = d.id AND a.is_active = 1
                   JOIN vehicles v ON v.id = a.vehicle_id AND v.is_active = 1
                        AND v.operational_status = 'available'
                   JOIN vehicle_models m ON m.id = v.model_id AND m.is_active = 1
                   JOIN vehicle_brands b ON b.id = m.brand_id
                   JOIN vehicle_categories c ON c.id = m.category_id AND c.is_active = 1
                   WHERE d.is_active = 1
                     AND d.account_status = 'active'
                     AND d.availability_status = 'online'
                     AND LOWER(c.code) = LOWER(%s)
                   ORDER BY d.avg_rating DESC, d.total_rides ASC, d.id ASC""",
                (category_code,),
            )
        candidates = _serialize_rows(cur.fetchall())
    return candidates[0] if candidates else None


def reserve_driver_and_vehicle(driver_id: int, vehicle_id: int) -> bool:
    """Atomically mark driver & assigned vehicle on_trip so two rides can't book the same driver."""
    if not db.is_enabled():
        return True
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE drivers
               SET availability_status = 'on_trip', total_rides = total_rides + 1
               WHERE id = %s AND availability_status = 'online' AND account_status = 'active'""",
            (driver_id,),
        )
        if cur.rowcount != 1:
            return False
        cur.execute(
            """UPDATE vehicles
               SET operational_status = 'on_trip'
               WHERE id = %s AND operational_status = 'available'""",
            (vehicle_id,),
        )
        if cur.rowcount != 1:
            cur.execute("UPDATE drivers SET availability_status = 'online', total_rides = GREATEST(0, total_rides - 1) WHERE id = %s", (driver_id,))
            return False
    return True


def release_driver_for_ride(ride_id: str, new_status: str = "completed") -> bool:
    """Update ride status and free its driver & vehicle back to online/available."""
    if not db.is_enabled() or not ride_id:
        return False
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT driver, vehicle, status FROM cab_bookings WHERE ride_id = %s", (ride_id,))
        ride = cur.fetchone()
        if not ride:
            return False
        cur.execute("UPDATE cab_bookings SET status = %s WHERE ride_id = %s", (new_status, ride_id))
        veh_text = str(ride.get("vehicle") or "")
        plate = veh_text.rsplit(",", 1)[-1].strip() if "," in veh_text else ""
        if plate:
            cur.execute(
                "UPDATE vehicles SET operational_status = 'available' WHERE registration_number = %s AND operational_status = 'on_trip'",
                (plate,),
            )
            cur.execute(
                """UPDATE drivers d
                   JOIN driver_vehicle_assignments a ON a.driver_id = d.id AND a.is_active = 1
                   JOIN vehicles v ON v.id = a.vehicle_id
                   SET d.availability_status = 'online'
                   WHERE v.registration_number = %s AND d.availability_status = 'on_trip'""",
                (plate,),
            )
        elif ride.get("driver"):
            cur.execute(
                "UPDATE drivers SET availability_status = 'online' WHERE full_name = %s AND availability_status = 'on_trip'",
                (ride["driver"],),
            )
    return True


def preview_fare(
    *,
    category_id: int | None = None,
    model_id: int | None = None,
    location_id: int | None = None,
    distance_km: float,
    duration_min: float = 0,
    waiting_min: float = 0,
    is_night: bool = False,
    is_peak: bool = False,
    is_airport: bool = False,
    toll_inr: float = 0,
    discount_inr: float = 0,
) -> dict:
    rules = list_table("pricing", limit=200)
    rule = select_pricing_rule(rules, category_id=category_id, model_id=model_id, location_id=location_id)
    if not rule:
        raise ValueError("No active pricing rule matches this category/model/location.")
    return fare_service.calculate(
        rule,
        distance_km=distance_km,
        duration_min=duration_min,
        waiting_min=waiting_min,
        is_night=is_night,
        is_peak=is_peak,
        is_airport=is_airport,
        toll_inr=toll_inr,
        discount_inr=discount_inr,
    )
