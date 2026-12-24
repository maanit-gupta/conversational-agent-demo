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
MIGRATION_FILES = (
    config.ROOT / "migrations" / "001_cab_admin_schema.sql",
    config.ROOT / "migrations" / "002_sarvam_webhooks.sql",
    config.ROOT / "migrations" / "003_schedules_and_reservations.sql",
)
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
    with db.connect() as conn, conn.cursor() as cur:
        for mig in MIGRATION_FILES:
            if not mig.is_file():
                continue
            sql = mig.read_text(encoding="utf-8")
            statements = [
                s.strip() for s in sql.split(";")
                if s.strip() and not all(ln.strip().startswith("--") for ln in s.splitlines() if ln.strip())
            ]
            for stmt in statements:
                cur.execute(stmt)
        # Safe incremental column upgrades on cab_bookings (idempotent)
        for col, ddl in (
            ("booking_type", "VARCHAR(24) NOT NULL DEFAULT 'immediate'"),
            ("scheduled_pickup_at", "DATETIME NULL DEFAULT NULL"),
            ("estimated_drop_at", "DATETIME NULL DEFAULT NULL"),
            ("pickup_timezone", "VARCHAR(64) NOT NULL DEFAULT 'Asia/Kolkata'"),
            ("assignment_status", "VARCHAR(32) NOT NULL DEFAULT 'assigned'"),
            ("completed_at", "DATETIME NULL DEFAULT NULL"),
            ("closed_at", "DATETIME NULL DEFAULT NULL"),
            ("closed_by", "VARCHAR(120) NULL DEFAULT NULL"),
            ("closure_reason", "VARCHAR(120) NULL DEFAULT NULL"),
            ("admin_notes", "TEXT NULL DEFAULT NULL"),
            ("final_fare_inr", "INT NULL DEFAULT NULL"),
            ("payment_status", "VARCHAR(32) NOT NULL DEFAULT 'pending'"),
        ):
            cur.execute(
                """SELECT COUNT(*) AS cnt FROM information_schema.COLUMNS
                   WHERE TABLE_SCHEMA = %s AND TABLE_NAME = 'cab_bookings' AND COLUMN_NAME = %s""",
                (config.DB_NAME, col),
            )
            if cur.fetchone()["cnt"] == 0:
                cur.execute(f"ALTER TABLE cab_bookings ADD COLUMN {col} {ddl}")
        # Seed default Mon-Sat 08:00-22:00 working schedule for drivers with none yet.
        cur.execute("SELECT id FROM drivers WHERE is_active = 1")
        for drv in cur.fetchall():
            did = drv["id"]
            cur.execute("SELECT COUNT(*) AS cnt FROM driver_working_schedules WHERE driver_id = %s", (did,))
            if cur.fetchone()["cnt"] == 0:
                for dow in range(7):
                    working = 1 if dow < 6 else 0
                    cur.execute(
                        """INSERT INTO driver_working_schedules
                           (driver_id, day_of_week, start_time, end_time, is_working_day, timezone)
                           VALUES (%s,%s,'08:00','22:00',%s,'Asia/Kolkata')""",
                        (did, dow, working),
                    )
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


_CITY_MATCH_RADIUS_KM = 50.0


def _driver_city_in_pickup(cur, pickup: str) -> str | None:
    """Dynamically match pickup to the nearest driver city using real coordinates.

    Replaces static city alias dicts: resolves both pickup and each DB driver city
    via cached free OpenStreetMap Nominatim geocoding, so "Bangalore" == "Bengaluru",
    "Indiranagar" == "Bengaluru", "IGI Airport" == "Delhi", "Bombay" == "Mumbai", etc.
    Falls back to simple substring/fuzzy match only if geocoding is unavailable.
    """
    import difflib

    from app.services.cab_booking import _geocode_sync, _haversine_km

    low = (pickup or "").strip().lower()
    if not low:
        return None
    cur.execute("SELECT DISTINCT city FROM drivers WHERE is_active = 1 AND city IS NOT NULL AND city != ''")
    cities = [str(row["city"]).strip() for row in cur.fetchall() if row.get("city")]
    if not cities:
        return None

    # 1. Fast exact/substring check first (0 ms, no network).
    for city in cities:
        if city.lower() in low:
            return city

    # 2. Dynamic coordinate-based matching (handles aliases, suburbs, airports, typos).
    pickup_pt = _geocode_sync(pickup)
    if pickup_pt:
        nearest_city: str | None = None
        nearest_km = float("inf")
        for city in cities:
            city_pt = _geocode_sync(city)
            if not city_pt:
                continue
            km = _haversine_km(pickup_pt, city_pt)
            if km <= _CITY_MATCH_RADIUS_KM and km < nearest_km:
                nearest_km = km
                nearest_city = city
        if nearest_city:
            return nearest_city

    # 3. Offline fuzzy fallback on city names.
    close = difflib.get_close_matches(low, [c.lower() for c in cities], n=1, cutoff=0.72)
    if close:
        return next(c for c in cities if c.lower() == close[0])
    return None


def _load_driver_availability_inputs(cur, driver_id: int, vehicle_id: int) -> tuple[list[dict], list[dict], list[dict]]:
    """Fetch schedules, exceptions, and active reservations for a driver+vehicle pair."""
    cur.execute("SELECT * FROM driver_working_schedules WHERE driver_id = %s", (driver_id,))
    schedules = cur.fetchall()
    cur.execute("SELECT * FROM driver_schedule_exceptions WHERE driver_id = %s", (driver_id,))
    exceptions = cur.fetchall()
    cur.execute(
        """SELECT * FROM driver_reservations
           WHERE status = 'active' AND (driver_id = %s OR vehicle_id = %s)""",
        (driver_id, vehicle_id),
    )
    reservations = cur.fetchall()
    return schedules, exceptions, reservations


def _make_naive_local(dt):
    """Strip tzinfo for MySQL DATETIME comparison in local pickup timezone."""
    return dt.replace(tzinfo=None) if getattr(dt, "tzinfo", None) is not None else dt


def live_cab_types(pickup: str = "", scheduled_dt=None) -> dict[str, dict] | None:
    """Return active DB-backed cab categories with default model & pricing.

    When `pickup` is given:
    - For immediate rides (`scheduled_dt is None`), only categories with an `online`,
      `available` driver in that city are returned.
    - For scheduled rides (`scheduled_dt` provided), evaluates each active driver's
      schedule, exceptions, and reservations via `availability_service` — ignoring
      current live `offline` / `on_trip` status.
    Returns `None` only when the database is disabled.
    """
    if not db.is_enabled():
        return None
    with db.connect() as conn, conn.cursor() as cur:
        city = _driver_city_in_pickup(cur, pickup)
        if pickup and not city:
            return {}
        if city and scheduled_dt is not None:
            from app import availability_service

            cur.execute(
                """SELECT d.id AS driver_id, d.account_status, v.id AS vehicle_id,
                          c.id AS category_id, c.code, c.name, c.description,
                          c.default_passengers, c.default_luggage,
                          m.id AS model_id, m.name AS model_name, b.name AS brand_name,
                          m.passenger_capacity, m.luggage_capacity,
                          p.base_fare, p.per_km_rate
                   FROM drivers d
                   JOIN driver_vehicle_assignments a ON a.driver_id = d.id AND a.is_active = 1
                   JOIN vehicles v ON v.id = a.vehicle_id AND v.is_active = 1
                        AND v.operational_status NOT IN ('maintenance', 'inactive')
                   JOIN vehicle_models m ON m.id = v.model_id AND m.is_active = 1
                   JOIN vehicle_brands b ON b.id = m.brand_id
                   JOIN vehicle_categories c ON c.id = m.category_id AND c.is_active = 1
                   LEFT JOIN pricing_rules p ON p.category_id = c.id AND p.model_id IS NULL
                        AND p.location_id IS NULL AND p.is_active = 1
                   WHERE d.is_active = 1
                     AND d.account_status = 'active'
                     AND LOWER(d.city) = LOWER(%s)
                   ORDER BY c.display_order, c.id, m.id""",
                (city,),
            )
            pickup_naive = _make_naive_local(scheduled_dt)
            rows = []
            for cand in cur.fetchall():
                scheds, excs, ress = _load_driver_availability_inputs(cur, cand["driver_id"], cand["vehicle_id"])
                verdict = availability_service.evaluate_scheduled_availability(
                    account_status=cand["account_status"],
                    schedules=scheds,
                    exceptions=excs,
                    reservations=ress,
                    pickup_dt=pickup_naive,
                )
                if verdict["available"]:
                    rows.append(cand)
        elif city:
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
            rows = cur.fetchall()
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


def match_scheduled_driver_and_vehicle(
    category_code: str,
    pickup: str,
    pickup_dt_local,
    duration_min: int = 60,
    turnaround_min: int = 30,
) -> dict | None:
    """Find the best active driver+vehicle free for a FUTURE trip using schedules,
    exceptions, and reservations — independent of current live online/on_trip status."""
    if not db.is_enabled():
        return None
    from app import availability_service

    pickup_naive = _make_naive_local(pickup_dt_local)
    with db.connect() as conn, conn.cursor() as cur:
        city = _driver_city_in_pickup(cur, pickup)
        if pickup and not city:
            return None
        params: list = [category_code]
        city_sql = ""
        if city:
            city_sql = "AND LOWER(d.city) = LOWER(%s)"
            params.append(city)
        cur.execute(
            f"""SELECT d.id AS driver_id, d.driver_code, d.full_name, d.city,
                       d.account_status, d.avg_rating,
                       v.id AS vehicle_id, v.registration_number, v.color,
                       m.id AS model_id, m.name AS model_name, b.name AS brand_name,
                       c.code AS category_code, c.name AS category_name
                FROM drivers d
                JOIN driver_vehicle_assignments a ON a.driver_id = d.id AND a.is_active = 1
                JOIN vehicles v ON v.id = a.vehicle_id AND v.is_active = 1
                     AND v.operational_status NOT IN ('maintenance', 'inactive')
                JOIN vehicle_models m ON m.id = v.model_id AND m.is_active = 1
                JOIN vehicle_brands b ON b.id = m.brand_id
                JOIN vehicle_categories c ON c.id = m.category_id AND c.is_active = 1
                WHERE d.is_active = 1
                  AND d.account_status = 'active'
                  AND LOWER(c.code) = LOWER(%s)
                  {city_sql}
                ORDER BY d.avg_rating DESC, d.total_rides ASC, d.id ASC""",
            tuple(params),
        )
        for cand in cur.fetchall():
            scheds, excs, ress = _load_driver_availability_inputs(cur, cand["driver_id"], cand["vehicle_id"])
            verdict = availability_service.evaluate_scheduled_availability(
                account_status=cand["account_status"],
                schedules=scheds,
                exceptions=excs,
                reservations=ress,
                pickup_dt=pickup_naive,
                duration_min=duration_min,
                turnaround_min=turnaround_min,
            )
            if verdict["available"]:
                out = _serialize_row(cand) or {}
                out["reserved_from"] = verdict["reserved_from"]
                out["reserved_until"] = verdict["reserved_until"]
                return out
    return None


def create_reservation(
    driver_id: int,
    vehicle_id: int,
    booking_id: str,
    reserved_from,
    reserved_until,
) -> bool:
    """Transactionally reserve a driver+vehicle interval if no active overlap exists."""
    if not db.is_enabled():
        return True
    rf = _make_naive_local(reserved_from)
    ru = _make_naive_local(reserved_until)
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT id FROM driver_reservations
               WHERE status = 'active'
                 AND (driver_id = %s OR vehicle_id = %s)
                 AND reserved_from < %s AND %s < reserved_until
               LIMIT 1 FOR UPDATE""",
            (driver_id, vehicle_id, ru, rf),
        )
        if cur.fetchone():
            return False
        cur.execute(
            """INSERT INTO driver_reservations
               (driver_id, vehicle_id, booking_id, reserved_from, reserved_until, status)
               VALUES (%s,%s,%s,%s,%s,'active')""",
            (driver_id, vehicle_id, booking_id, rf, ru),
        )
    return True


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
        res_status = "completed" if new_status == "completed" else ("cancelled" if new_status == "cancelled" else "released")
        cur.execute(
            "UPDATE driver_reservations SET status = %s WHERE booking_id = %s AND status = 'active'",
            (res_status, ride_id),
        )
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


def get_driver_schedule(driver_id: int) -> list[dict]:
    if not db.is_enabled():
        return []
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM driver_working_schedules WHERE driver_id = %s ORDER BY day_of_week", (driver_id,))
        return _serialize_rows(cur.fetchall())


def save_driver_schedule(driver_id: int, days: list[dict], actor: str = "admin") -> list[dict]:
    if not db.is_enabled():
        return []
    with db.connect() as conn, conn.cursor() as cur:
        for d in days:
            cur.execute(
                """INSERT INTO driver_working_schedules
                   (driver_id, day_of_week, start_time, end_time, is_working_day, timezone)
                   VALUES (%s,%s,%s,%s,%s,%s)
                   ON DUPLICATE KEY UPDATE
                     start_time = VALUES(start_time),
                     end_time = VALUES(end_time),
                     is_working_day = VALUES(is_working_day),
                     timezone = VALUES(timezone)""",
                (
                    driver_id, int(d["day_of_week"]),
                    str(d.get("start_time", "08:00"))[:5],
                    str(d.get("end_time", "22:00"))[:5],
                    int(bool(d.get("is_working_day", True))),
                    str(d.get("timezone", "Asia/Kolkata")),
                ),
            )
    log_audit(actor, "SCHEDULE_UPDATE", "driver", driver_id, {"days": len(days)})
    return get_driver_schedule(driver_id)


def list_driver_exceptions(driver_id: int) -> list[dict]:
    if not db.is_enabled():
        return []
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM driver_schedule_exceptions WHERE driver_id = %s ORDER BY start_dt DESC LIMIT 100", (driver_id,))
        return _serialize_rows(cur.fetchall())


def add_driver_exception(driver_id: int, start_dt: str, end_dt: str, exception_type: str, reason: str = "", actor: str = "admin") -> int:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO driver_schedule_exceptions (driver_id, start_dt, end_dt, exception_type, reason)
               VALUES (%s,%s,%s,%s,%s)""",
            (driver_id, start_dt, end_dt, exception_type.lower(), reason or None),
        )
        eid = cur.lastrowid
    log_audit(actor, "SCHEDULE_EXCEPTION", "driver", driver_id, {"id": eid, "type": exception_type})
    return eid


def delete_driver_exception(exception_id: int, actor: str = "admin") -> bool:
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM driver_schedule_exceptions WHERE id = %s", (exception_id,))
        ok = cur.rowcount > 0
    if ok:
        log_audit(actor, "DELETE_EXCEPTION", "driver_exception", exception_id)
    return ok


def list_scheduled_bookings(filter_scope: str = "all") -> list[dict]:
    if not db.is_enabled():
        return []
    where = "WHERE (booking_type = 'scheduled' OR scheduled_pickup_at IS NOT NULL)"
    if filter_scope == "today":
        where += " AND DATE(scheduled_pickup_at) = CURDATE()"
    elif filter_scope == "tomorrow":
        where += " AND DATE(scheduled_pickup_at) = DATE_ADD(CURDATE(), INTERVAL 1 DAY)"
    elif filter_scope == "week":
        where += " AND scheduled_pickup_at BETWEEN NOW() AND DATE_ADD(NOW(), INTERVAL 7 DAY)"
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT * FROM cab_bookings {where} ORDER BY scheduled_pickup_at ASC, created_at DESC LIMIT 200")
        return _serialize_rows(cur.fetchall())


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


# ---- Phase 4: Operations Dashboard, Live Trips, Complete/Close, Timeline ----

_ACTIVE_RIDE_STATUSES = ("driver_assigned", "in_progress", "arrived", "scheduled")
_IN_PROGRESS_STATUSES = ("driver_assigned", "in_progress", "arrived")


def _driver_is_on_duty_now(cur, driver_id: int) -> bool:
    """Return True if driver is scheduled to work right now and has no blocking exception."""
    from datetime import datetime, timedelta, timezone
    from app import availability_service

    now_local = datetime.now(timezone(timedelta(hours=5, minutes=30))).replace(tzinfo=None)
    cur.execute("SELECT * FROM driver_working_schedules WHERE driver_id = %s", (driver_id,))
    scheds = cur.fetchall()
    cur.execute("SELECT * FROM driver_schedule_exceptions WHERE driver_id = %s", (driver_id,))
    excs = cur.fetchall()
    verdict = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=scheds,
        exceptions=excs,
        reservations=[],
        pickup_dt=now_local,
        duration_min=15,
        turnaround_min=0,
    )
    return bool(verdict["available"])


def _extract_plate_from_vehicle(vehicle_text: str | None) -> str:
    txt = str(vehicle_text or "")
    return txt.rsplit(",", 1)[-1].strip() if "," in txt else ""


def get_drivers_ops() -> dict:
    """Return enriched operational drivers list + dynamic KPI summary cards."""
    if not db.is_enabled():
        return {"summary": {}, "items": []}
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT d.*,
                      v.id AS assigned_vehicle_id,
                      v.registration_number AS assigned_vehicle_reg,
                      v.operational_status AS assigned_vehicle_status,
                      m.name AS assigned_model_name,
                      b.name AS assigned_brand_name,
                      c.name AS assigned_category_name
               FROM drivers d
               LEFT JOIN driver_vehicle_assignments a ON a.driver_id = d.id AND a.is_active = 1
               LEFT JOIN vehicles v ON v.id = a.vehicle_id
               LEFT JOIN vehicle_models m ON m.id = v.model_id
               LEFT JOIN vehicle_brands b ON b.id = m.brand_id
               LEFT JOIN vehicle_categories c ON c.id = m.category_id
               WHERE d.is_active = 1
               ORDER BY d.id ASC"""
        )
        drivers = _serialize_rows(cur.fetchall())

        cur.execute(
            """SELECT * FROM cab_bookings
               WHERE status IN ('driver_assigned', 'in_progress', 'arrived')
               ORDER BY created_at DESC"""
        )
        active_rides = _serialize_rows(cur.fetchall())

        cur.execute(
            """SELECT * FROM cab_bookings
               WHERE (booking_type = 'scheduled' OR scheduled_pickup_at IS NOT NULL)
                 AND status IN ('scheduled', 'driver_assigned')
               ORDER BY scheduled_pickup_at ASC"""
        )
        scheduled_rides = _serialize_rows(cur.fetchall())

        cur.execute(
            """SELECT COUNT(*) AS cnt FROM cab_bookings
               WHERE (booking_type = 'scheduled' OR scheduled_pickup_at IS NOT NULL)
                 AND DATE(scheduled_pickup_at) = CURDATE()
                 AND status NOT IN ('cancelled', 'closed')"""
        )
        sched_today = int(cur.fetchone()["cnt"] or 0)

        cur.execute(
            """SELECT COUNT(*) AS cnt FROM cab_bookings
               WHERE (booking_type = 'scheduled' OR scheduled_pickup_at IS NOT NULL)
                 AND DATE(scheduled_pickup_at) = DATE_ADD(CURDATE(), INTERVAL 1 DAY)
                 AND status NOT IN ('cancelled', 'closed')"""
        )
        sched_tomorrow = int(cur.fetchone()["cnt"] or 0)

        cur.execute(
            """SELECT COUNT(*) AS cnt FROM cab_bookings
               WHERE assignment_status = 'unassigned'
                 AND status NOT IN ('cancelled', 'completed', 'closed')"""
        )
        pending_assignments = int(cur.fetchone()["cnt"] or 0)

        cur.execute("SELECT * FROM driver_working_schedules WHERE day_of_week = WEEKDAY(CURDATE())")
        today_scheds = {r["driver_id"]: r for r in cur.fetchall()}

        cur.execute(
            """SELECT * FROM driver_schedule_exceptions
               WHERE DATE(start_dt) <= CURDATE() AND DATE(end_dt) >= CURDATE()"""
        )
        today_excs: dict[int, list[dict]] = {}
        for ex in _serialize_rows(cur.fetchall()):
            today_excs.setdefault(ex["driver_id"], []).append(ex)

    for drv in drivers:
        did = drv["id"]
        name_low = str(drv.get("full_name") or "").lower()
        plate = str(drv.get("assigned_vehicle_reg") or "").strip().lower()
        # Match active trip by plate or driver name
        cur_trip = next(
            (r for r in active_rides if (plate and plate in str(r.get("vehicle") or "").lower())
             or (name_low and name_low == str(r.get("driver") or "").lower())),
            None,
        )
        drv["current_trip"] = cur_trip
        drv_sched = [
            r for r in scheduled_rides
            if (name_low and name_low == str(r.get("driver") or "").lower())
            or (plate and plate in str(r.get("vehicle") or "").lower())
        ]
        drv["upcoming_count"] = len(drv_sched)
        drv["next_scheduled"] = drv_sched[0] if drv_sched else None
        st = today_scheds.get(did)
        if st and int(st.get("is_working_day", 0)):
            drv["schedule_today_label"] = f"{st['start_time']}–{st['end_time']}"
            drv["working_today"] = True
        else:
            drv["schedule_today_label"] = "Off Duty"
            drv["working_today"] = False
        excs = today_excs.get(did, [])
        drv["has_leave_today"] = any(e.get("exception_type") in ("leave", "unavailable") for e in excs)
        drv["exceptions_today"] = excs

    summary = {
        "total": len(drivers),
        "available_now": sum(1 for d in drivers if d.get("availability_status") == "online"),
        "on_trip": sum(1 for d in drivers if d.get("availability_status") == "on_trip"),
        "offline": sum(1 for d in drivers if d.get("availability_status") == "offline"),
        "scheduled_today": sched_today,
        "scheduled_tomorrow": sched_tomorrow,
        "pending_assignments": pending_assignments,
    }
    return {"summary": summary, "items": drivers}


def list_live_trips() -> list[dict]:
    if not db.is_enabled():
        return []
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT b.*,
                      TIMESTAMPDIFF(MINUTE, b.created_at, NOW()) AS elapsed_minutes
               FROM cab_bookings b
               WHERE b.status IN ('driver_assigned', 'in_progress', 'arrived')
               ORDER BY b.created_at DESC"""
        )
        return _serialize_rows(cur.fetchall())


def list_trip_history(status: str = "", search: str = "", limit: int = 200) -> list[dict]:
    if not db.is_enabled():
        return []
    limit = max(1, min(int(limit), 500))
    clauses = ["status IN ('completed', 'cancelled', 'closed', 'no_driver_available')"]
    params: list[Any] = []
    if status and status != "all":
        clauses = ["status = %s"]
        params.append(status)
    if search:
        like = f"%{search.strip()}%"
        clauses.append("(ride_id LIKE %s OR pickup LIKE %s OR drop_location LIKE %s OR driver LIKE %s OR vehicle LIKE %s)")
        params.extend([like, like, like, like, like])
    params.append(limit)
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"SELECT * FROM cab_bookings WHERE {' AND '.join(clauses)} ORDER BY updated_at DESC LIMIT %s",
            tuple(params),
        )
        return _serialize_rows(cur.fetchall())


def get_ride_detail(ride_id: str) -> dict | None:
    if not db.is_enabled():
        return None
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM cab_bookings WHERE ride_id = %s", (ride_id,))
        ride = cur.fetchone()
        if not ride:
            return None
        cur.execute(
            "SELECT * FROM audit_logs WHERE entity_id = %s ORDER BY created_at DESC LIMIT 50",
            (ride_id,),
        )
        timeline = _serialize_rows(cur.fetchall())
        cur.execute(
            "SELECT * FROM driver_reservations WHERE booking_id = %s ORDER BY id DESC LIMIT 10",
            (ride_id,),
        )
        reservations = _serialize_rows(cur.fetchall())
    return {"ride": _serialize_row(ride), "timeline": timeline, "reservations": reservations}


def _recalc_driver_and_vehicle_after_trip(
    cur,
    ride: dict,
    *,
    mark_vehicle_maintenance: bool = False,
    reservation_status: str = "completed",
) -> str:
    """Release reservation, update vehicle, and recalculate driver status from working hours."""
    ride_id = ride["ride_id"]
    cur.execute(
        "UPDATE driver_reservations SET status = %s WHERE booking_id = %s AND status = 'active'",
        (reservation_status, ride_id),
    )
    plate = _extract_plate_from_vehicle(ride.get("vehicle"))
    driver_id = None
    if plate:
        new_veh_status = "maintenance" if mark_vehicle_maintenance else "available"
        cur.execute(
            "UPDATE vehicles SET operational_status = %s WHERE registration_number = %s",
            (new_veh_status, plate),
        )
        cur.execute(
            """SELECT d.id, d.account_status FROM drivers d
               JOIN driver_vehicle_assignments a ON a.driver_id = d.id AND a.is_active = 1
               JOIN vehicles v ON v.id = a.vehicle_id
               WHERE v.registration_number = %s LIMIT 1""",
            (plate,),
        )
        drow = cur.fetchone()
        if drow:
            driver_id = drow["id"]
    if driver_id is None and ride.get("driver"):
        cur.execute("SELECT id, account_status FROM drivers WHERE full_name = %s LIMIT 1", (ride["driver"],))
        drow = cur.fetchone()
        if drow:
            driver_id = drow["id"]

    new_driver_status = "offline"
    if driver_id is not None:
        if not mark_vehicle_maintenance and _driver_is_on_duty_now(cur, driver_id):
            new_driver_status = "online"
        cur.execute(
            "UPDATE drivers SET availability_status = %s WHERE id = %s AND availability_status = 'on_trip'",
            (new_driver_status, driver_id),
        )
    return new_driver_status


def complete_trip_tx(
    ride_id: str,
    actor: str,
    *,
    final_fare_inr: int | None = None,
    payment_status: str | None = None,
    admin_notes: str | None = None,
) -> dict:
    """Transactionally complete an active ride without auto-marking payment received
    or forcing an off-duty driver online."""
    if not db.is_enabled():
        return {"ride_id": ride_id, "status": "completed"}
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM cab_bookings WHERE ride_id = %s FOR UPDATE", (ride_id,))
        ride = cur.fetchone()
        if not ride:
            raise LookupError("Ride not found.")
        prev_status = ride["status"]
        if prev_status not in _ACTIVE_RIDE_STATUSES:
            raise ValueError(f"Ride cannot be completed from status '{prev_status}'.")
        fare = int(final_fare_inr) if final_fare_inr is not None else int(ride["fare_inr"] or 0)
        pstatus = (payment_status or ride.get("payment_status") or "pending").lower()
        if pstatus not in ("pending", "received", "waived", "refunded"):
            pstatus = "pending"
        cur.execute(
            """UPDATE cab_bookings
               SET status = 'completed',
                   completed_at = NOW(),
                   final_fare_inr = %s,
                   payment_status = %s,
                   admin_notes = COALESCE(%s, admin_notes)
               WHERE ride_id = %s""",
            (fare, pstatus, admin_notes, ride_id),
        )
        new_drv_status = _recalc_driver_and_vehicle_after_trip(cur, ride, reservation_status="completed")
    log_audit(actor, "COMPLETE_TRIP", "ride", ride_id, {
        "previous_status": prev_status,
        "updated_status": "completed",
        "driver": ride.get("driver"),
        "driver_new_availability": new_drv_status,
        "final_fare_inr": fare,
        "payment_status": pstatus,
        "notes": admin_notes or "",
    })
    return {
        "ride_id": ride_id,
        "status": "completed",
        "final_fare_inr": fare,
        "payment_status": pstatus,
        "driver_availability": new_drv_status,
    }


def close_trip_tx(
    ride_id: str,
    actor: str,
    *,
    closure_reason: str,
    admin_notes: str = "",
    final_fare_inr: int | None = None,
    payment_status: str | None = None,
) -> dict:
    """Administratively close a ride (distinct from completed).
    If reason is 'Vehicle breakdown', marks the vehicle as 'maintenance'."""
    if not closure_reason or not closure_reason.strip():
        raise ValueError("Closure reason is required.")
    if not db.is_enabled():
        return {"ride_id": ride_id, "status": "closed"}
    is_breakdown = "breakdown" in closure_reason.lower()
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM cab_bookings WHERE ride_id = %s FOR UPDATE", (ride_id,))
        ride = cur.fetchone()
        if not ride:
            raise LookupError("Ride not found.")
        prev_status = ride["status"]
        if prev_status in ("completed", "closed", "cancelled"):
            raise ValueError(f"Ride is already '{prev_status}'.")
        fare = int(final_fare_inr) if final_fare_inr is not None else int(ride["fare_inr"] or 0)
        pstatus = (payment_status or ride.get("payment_status") or "pending").lower()
        if pstatus not in ("pending", "received", "waived", "refunded"):
            pstatus = "pending"
        cur.execute(
            """UPDATE cab_bookings
               SET status = 'closed',
                   closed_at = NOW(),
                   closed_by = %s,
                   closure_reason = %s,
                   admin_notes = %s,
                   final_fare_inr = %s,
                   payment_status = %s
               WHERE ride_id = %s""",
            (actor, closure_reason.strip(), admin_notes.strip(), fare, pstatus, ride_id),
        )
        new_drv_status = _recalc_driver_and_vehicle_after_trip(
            cur,
            ride,
            mark_vehicle_maintenance=is_breakdown,
            reservation_status="released",
        )
    log_audit(actor, "CLOSE_TRIP", "ride", ride_id, {
        "previous_status": prev_status,
        "updated_status": "closed",
        "driver": ride.get("driver"),
        "reason": closure_reason.strip(),
        "vehicle_maintenance": is_breakdown,
        "driver_new_availability": new_drv_status,
        "final_fare_inr": fare,
        "payment_status": pstatus,
        "notes": admin_notes.strip(),
    })
    return {
        "ride_id": ride_id,
        "status": "closed",
        "closure_reason": closure_reason.strip(),
        "vehicle_maintenance": is_breakdown,
        "driver_availability": new_drv_status,
    }


def reschedule_ride(ride_id: str, actor: str, new_pickup_at: str, reason: str = "") -> dict:
    """Reschedule a future booking to a new datetime and update its active reservation."""
    from datetime import datetime, timedelta

    cleaned = new_pickup_at.replace("T", " ").strip()
    if len(cleaned) == 16:
        cleaned += ":00"
    new_dt = datetime.fromisoformat(cleaned)
    new_end = new_dt + timedelta(minutes=90)
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM cab_bookings WHERE ride_id = %s FOR UPDATE", (ride_id,))
        ride = cur.fetchone()
        if not ride:
            raise LookupError("Ride not found.")
        if ride["status"] in ("completed", "closed", "cancelled"):
            raise ValueError(f"Cannot reschedule ride in status '{ride['status']}'.")
        old_time = str(ride.get("scheduled_pickup_at") or ride.get("ride_time") or "")
        # Check reservation overlap if a reservation exists
        cur.execute("SELECT * FROM driver_reservations WHERE booking_id = %s AND status = 'active' LIMIT 1", (ride_id,))
        res = cur.fetchone()
        if res:
            cur.execute(
                """SELECT booking_id FROM driver_reservations
                   WHERE status = 'active'
                     AND booking_id != %s
                     AND (driver_id = %s OR vehicle_id = %s)
                     AND reserved_from < %s AND %s < reserved_until
                   LIMIT 1""",
                (ride_id, res["driver_id"], res["vehicle_id"], new_end, new_dt),
            )
            conflict = cur.fetchone()
            if conflict:
                raise ValueError(f"Schedule conflict with booking {conflict['booking_id']}.")
            cur.execute(
                "UPDATE driver_reservations SET reserved_from = %s, reserved_until = %s WHERE id = %s",
                (new_dt, new_end, res["id"]),
            )
        cur.execute(
            """UPDATE cab_bookings
               SET booking_type = 'scheduled',
                   status = 'scheduled',
                   ride_time = %s,
                   scheduled_pickup_at = %s,
                   estimated_drop_at = %s
               WHERE ride_id = %s""",
            (new_dt.strftime("%d %b, %I:%M %p"), new_dt, new_end, ride_id),
        )
    log_audit(actor, "RESCHEDULE", "ride", ride_id, {
        "previous_time": old_time,
        "updated_time": new_dt.isoformat(sep=" "),
        "reason": reason,
    })
    return {"ride_id": ride_id, "scheduled_pickup_at": new_dt.isoformat(sep=" "), "status": "scheduled"}


def update_ride_status_admin(ride_id: str, actor: str, new_status: str, reason: str = "") -> dict:
    allowed = ("in_progress", "cancelled", "arrived")
    if new_status not in allowed:
        raise ValueError(f"Status must be one of {allowed}.")
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM cab_bookings WHERE ride_id = %s FOR UPDATE", (ride_id,))
        ride = cur.fetchone()
        if not ride:
            raise LookupError("Ride not found.")
        prev = ride["status"]
        if prev in ("completed", "closed"):
            raise ValueError(f"Cannot modify ride already in '{prev}'.")
        cur.execute("UPDATE cab_bookings SET status = %s WHERE ride_id = %s", (new_status, ride_id))
        if new_status == "cancelled":
            _recalc_driver_and_vehicle_after_trip(cur, ride, reservation_status="cancelled")
    log_audit(actor, f"RIDE_{new_status.upper()}", "ride", ride_id, {
        "previous_status": prev,
        "updated_status": new_status,
        "driver": ride.get("driver"),
        "reason": reason,
    })
    return {"ride_id": ride_id, "status": new_status}


def get_drivers_timeline(date_str: str) -> dict:
    """Return Day timeline data for all active drivers on YYYY-MM-DD."""
    from datetime import date as dt_date

    if not db.is_enabled():
        return {"date": date_str, "drivers": []}
    target_date = dt_date.fromisoformat(date_str)
    dow = target_date.weekday()
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, driver_code, full_name, city, availability_status FROM drivers WHERE is_active = 1 ORDER BY id")
        drivers = _serialize_rows(cur.fetchall())
        cur.execute("SELECT * FROM driver_working_schedules WHERE day_of_week = %s", (dow,))
        sched_map = {r["driver_id"]: _serialize_row(r) for r in cur.fetchall()}
        cur.execute(
            """SELECT * FROM driver_schedule_exceptions
               WHERE DATE(start_dt) <= %s AND DATE(end_dt) >= %s""",
            (date_str, date_str),
        )
        exc_map: dict[int, list[dict]] = {}
        for ex in _serialize_rows(cur.fetchall()):
            exc_map.setdefault(ex["driver_id"], []).append(ex)
        cur.execute(
            """SELECT r.*, b.pickup, b.drop_location, b.status AS booking_status, b.fare_inr
               FROM driver_reservations r
               LEFT JOIN cab_bookings b ON b.ride_id = r.booking_id
               WHERE r.status = 'active'
                 AND DATE(r.reserved_from) <= %s AND DATE(r.reserved_until) >= %s""",
            (date_str, date_str),
        )
        res_map: dict[int, list[dict]] = {}
        for rv in _serialize_rows(cur.fetchall()):
            res_map.setdefault(rv["driver_id"], []).append(rv)
        cur.execute(
            """SELECT * FROM cab_bookings
               WHERE status IN ('driver_assigned', 'in_progress', 'arrived')"""
        )
        active_rides = _serialize_rows(cur.fetchall())

    out = []
    for d in drivers:
        did = d["id"]
        name_low = str(d.get("full_name") or "").lower()
        active_trip = next((r for r in active_rides if str(r.get("driver") or "").lower() == name_low), None)
        out.append({
            **d,
            "schedule": sched_map.get(did),
            "exceptions": exc_map.get(did, []),
            "reservations": res_map.get(did, []),
            "active_trip": active_trip,
        })
    return {"date": date_str, "drivers": out}
