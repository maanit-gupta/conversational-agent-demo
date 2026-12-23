"""FastAPI routes for the Phase 1 Dynamic Cab Management Admin Panel."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from app import admin_repo, auth, config, db

router = APIRouter()


class LoginBody(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    email: str = Field(min_length=3, max_length=160)
    password: str = Field(min_length=1, max_length=200)


class CategoryBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    code: str = Field(min_length=1, max_length=40)
    description: str | None = None
    icon: str = "car"
    default_passengers: int = Field(default=4, ge=1, le=20)
    default_luggage: int = Field(default=2, ge=0, le=20)
    ac_available: bool = True
    display_order: int = 0
    is_active: bool = True


class BrandBody(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    country: str = "India"
    is_active: bool = True


class ModelBody(BaseModel):
    brand_id: int
    category_id: int
    name: str = Field(min_length=1, max_length=100)
    variant: str | None = None
    fuel_type: str = "petrol"
    transmission: str = "manual"
    passenger_capacity: int = Field(default=4, ge=1, le=20)
    luggage_capacity: int = Field(default=2, ge=0, le=20)
    ac_available: bool = True
    avg_mileage: float | None = None
    image_url: str | None = None
    is_active: bool = True


class VehicleBody(BaseModel):
    vehicle_code: str = Field(min_length=1, max_length=40)
    model_id: int
    registration_number: str = Field(min_length=3, max_length=40)
    year: int | None = None
    color: str | None = None
    fuel_type: str | None = None
    insurance_number: str | None = None
    insurance_expiry: str | None = None
    puc_expiry: str | None = None
    permit_expiry: str | None = None
    fitness_expiry: str | None = None
    odometer_km: int = 0
    operational_status: str = "available"
    verification_status: str = "verified"
    is_active: bool = True


class DriverBody(BaseModel):
    driver_code: str = Field(min_length=1, max_length=40)
    full_name: str = Field(min_length=2, max_length=120)
    mobile: str = Field(min_length=6, max_length=24)
    email: str | None = None
    city: str | None = None
    state: str | None = None
    licence_number: str = Field(min_length=3, max_length=64)
    licence_expiry: str | None = None
    verification_status: str = "verified"
    availability_status: str = "offline"
    account_status: str = "active"
    is_active: bool = True


class DriverStatusBody(BaseModel):
    availability_status: str | None = None
    account_status: str | None = None
    verification_status: str | None = None


class AssignmentBody(BaseModel):
    driver_id: int
    vehicle_id: int
    remarks: str = ""


class LocationBody(BaseModel):
    city: str = Field(min_length=1, max_length=80)
    state: str = Field(min_length=1, max_length=80)
    country: str = "India"
    zone_name: str | None = None
    is_airport: bool = False
    service_radius_km: float = 25.0
    center_lat: float | None = None
    center_lng: float | None = None
    is_active: bool = True


class PricingBody(BaseModel):
    scope_name: str = Field(min_length=1, max_length=120)
    category_id: int | None = None
    model_id: int | None = None
    location_id: int | None = None
    billing_mode: str = "distance"
    base_fare: float = 0
    min_fare: float = 0
    per_km_rate: float = 0
    per_min_rate: float = 0
    included_km: float = 0
    included_min: float = 0
    waiting_rate_per_min: float = 0
    free_waiting_min: int = 5
    night_charge: float = 0
    peak_multiplier: float = 1.0
    airport_surcharge: float = 0
    booking_fee: float = 0
    platform_fee: float = 0
    tax_percent: float = 5.0
    is_active: bool = True


class FarePreviewBody(BaseModel):
    category_id: int | None = None
    model_id: int | None = None
    location_id: int | None = None
    distance_km: float = Field(ge=0)
    duration_min: float = Field(default=0, ge=0)
    waiting_min: float = Field(default=0, ge=0)
    is_night: bool = False
    is_peak: bool = False
    is_airport: bool = False
    toll_inr: float = Field(default=0, ge=0)
    discount_inr: float = Field(default=0, ge=0)


def _db_required():
    if not db.is_enabled():
        raise HTTPException(status_code=503, detail="Database is not configured.")


@router.get("/admin")
async def admin_page() -> FileResponse:
    return FileResponse(config.ROOT / "static" / "admin.html")


@router.post("/api/admin/auth/login")
async def admin_login(body: LoginBody) -> dict:
    _db_required()
    user = admin_repo.get_admin_by_email(body.email)
    if not user or not auth.verify_password(body.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Invalid email or password.")
    token = auth.create_token(user)
    return {
        "token": token,
        "user": {"id": user["id"], "email": user["email"], "full_name": user["full_name"], "role": user["role"]},
    }


@router.get("/api/admin/auth/me")
async def admin_me(user: dict = Depends(auth.require_admin)) -> dict:
    return {"user": user}


@router.get("/api/admin/dashboard")
async def admin_dashboard(_: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    return admin_repo.get_dashboard()


@router.get("/api/admin/vehicle-categories")
async def list_categories(q: str = "", _: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    return {"items": admin_repo.list_table("categories", search=q)}


@router.post("/api/admin/vehicle-categories")
async def create_category(body: CategoryBody, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    try:
        with db.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO vehicle_categories
                   (name, code, description, icon, default_passengers, default_luggage, ac_available, display_order, is_active)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (body.name, body.code.lower(), body.description, body.icon, body.default_passengers,
                 body.default_luggage, int(body.ac_available), body.display_order, int(body.is_active)),
            )
            cid = cur.lastrowid
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    admin_repo.log_audit(user["email"], "CREATE", "vehicle_category", cid, body.model_dump())
    return {"id": cid}


@router.put("/api/admin/vehicle-categories/{item_id}")
async def update_category(item_id: int, body: CategoryBody, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE vehicle_categories SET name=%s, code=%s, description=%s, icon=%s,
               default_passengers=%s, default_luggage=%s, ac_available=%s, display_order=%s, is_active=%s
               WHERE id=%s""",
            (body.name, body.code.lower(), body.description, body.icon, body.default_passengers,
             body.default_luggage, int(body.ac_available), body.display_order, int(body.is_active), item_id),
        )
    admin_repo.log_audit(user["email"], "UPDATE", "vehicle_category", item_id, body.model_dump())
    return {"id": item_id}


@router.get("/api/admin/vehicle-brands")
async def list_brands(q: str = "", _: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    return {"items": admin_repo.list_table("brands", search=q)}


@router.post("/api/admin/vehicle-brands")
async def create_brand(body: BrandBody, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    try:
        with db.connect() as conn, conn.cursor() as cur:
            cur.execute("INSERT INTO vehicle_brands (name, country, is_active) VALUES (%s,%s,%s)",
                        (body.name, body.country, int(body.is_active)))
            bid = cur.lastrowid
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    admin_repo.log_audit(user["email"], "CREATE", "vehicle_brand", bid, body.model_dump())
    return {"id": bid}


@router.get("/api/admin/vehicle-models")
async def list_models(q: str = "", _: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    return {"items": admin_repo.list_table("models", search=q)}


@router.post("/api/admin/vehicle-models")
async def create_model(body: ModelBody, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    try:
        with db.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO vehicle_models
                   (brand_id, category_id, name, variant, fuel_type, transmission, passenger_capacity,
                    luggage_capacity, ac_available, avg_mileage, image_url, is_active)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (body.brand_id, body.category_id, body.name, body.variant, body.fuel_type, body.transmission,
                 body.passenger_capacity, body.luggage_capacity, int(body.ac_available), body.avg_mileage,
                 body.image_url, int(body.is_active)),
            )
            mid = cur.lastrowid
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    admin_repo.log_audit(user["email"], "CREATE", "vehicle_model", mid, body.model_dump())
    return {"id": mid}


@router.get("/api/admin/vehicles")
async def list_vehicles(q: str = "", _: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    return {"items": admin_repo.list_table("vehicles", search=q)}


@router.post("/api/admin/vehicles")
async def create_vehicle(body: VehicleBody, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    try:
        with db.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO vehicles
                   (vehicle_code, model_id, registration_number, year, color, fuel_type, insurance_number,
                    insurance_expiry, puc_expiry, permit_expiry, fitness_expiry, odometer_km,
                    operational_status, verification_status, is_active)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (body.vehicle_code, body.model_id, body.registration_number.upper(), body.year, body.color,
                 body.fuel_type, body.insurance_number, body.insurance_expiry or None, body.puc_expiry or None,
                 body.permit_expiry or None, body.fitness_expiry or None, body.odometer_km,
                 body.operational_status, body.verification_status, int(body.is_active)),
            )
            vid = cur.lastrowid
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    admin_repo.log_audit(user["email"], "CREATE", "vehicle", vid, body.model_dump())
    return {"id": vid}


@router.get("/api/admin/drivers")
async def list_drivers(q: str = "", _: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    return {"items": admin_repo.list_table("drivers", search=q)}


@router.post("/api/admin/drivers")
async def create_driver(body: DriverBody, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    try:
        with db.connect() as conn, conn.cursor() as cur:
            cur.execute(
                """INSERT INTO drivers
                   (driver_code, full_name, mobile, email, city, state, licence_number, licence_expiry,
                    verification_status, availability_status, account_status, is_active)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (body.driver_code, body.full_name, body.mobile, body.email, body.city, body.state,
                 body.licence_number.upper(), body.licence_expiry or None, body.verification_status,
                 body.availability_status, body.account_status, int(body.is_active)),
            )
            did = cur.lastrowid
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    admin_repo.log_audit(user["email"], "CREATE", "driver", did, body.model_dump())
    return {"id": did}


@router.patch("/api/admin/drivers/{driver_id}/status")
async def patch_driver_status(driver_id: int, body: DriverStatusBody, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    updates, params = [], []
    for field in ("availability_status", "account_status", "verification_status"):
        val = getattr(body, field)
        if val is not None:
            updates.append(f"{field} = %s")
            params.append(val)
    if not updates:
        raise HTTPException(status_code=400, detail="No status fields provided.")
    params.append(driver_id)
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(f"UPDATE drivers SET {', '.join(updates)} WHERE id = %s", params)
    admin_repo.log_audit(user["email"], "STATUS", "driver", driver_id, body.model_dump(exclude_none=True))
    return {"id": driver_id, "updated": True}


@router.get("/api/admin/assignments")
async def list_assignments(_: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    return {"items": admin_repo.list_table("assignments")}


@router.post("/api/admin/assignments")
async def create_assignment(body: AssignmentBody, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    try:
        return admin_repo.create_assignment(body.driver_id, body.vehicle_id, body.remarks, actor=user["email"])
    except ValueError as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.post("/api/admin/assignments/{assignment_id}/unassign")
async def unassign_vehicle(assignment_id: int, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    ok = admin_repo.unassign(assignment_id, actor=user["email"])
    if not ok:
        raise HTTPException(status_code=404, detail="Active assignment not found.")
    return {"id": assignment_id, "is_active": 0}


@router.get("/api/admin/locations")
async def list_locations(q: str = "", _: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    return {"items": admin_repo.list_table("locations", search=q)}


@router.post("/api/admin/locations")
async def create_location(body: LocationBody, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO service_locations
               (city, state, country, zone_name, is_airport, service_radius_km, center_lat, center_lng, is_active)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (body.city, body.state, body.country, body.zone_name, int(body.is_airport),
             body.service_radius_km, body.center_lat, body.center_lng, int(body.is_active)),
        )
        lid = cur.lastrowid
    admin_repo.log_audit(user["email"], "CREATE", "location", lid, body.model_dump())
    return {"id": lid}


@router.get("/api/admin/pricing")
async def list_pricing(q: str = "", _: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    return {"items": admin_repo.list_table("pricing", search=q)}


@router.post("/api/admin/pricing")
async def create_pricing(body: PricingBody, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO pricing_rules
               (scope_name, category_id, model_id, location_id, billing_mode, base_fare, min_fare,
                per_km_rate, per_min_rate, included_km, included_min, waiting_rate_per_min, free_waiting_min,
                night_charge, peak_multiplier, airport_surcharge, booking_fee, platform_fee, tax_percent, is_active)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (body.scope_name, body.category_id, body.model_id, body.location_id, body.billing_mode,
             body.base_fare, body.min_fare, body.per_km_rate, body.per_min_rate, body.included_km,
             body.included_min, body.waiting_rate_per_min, body.free_waiting_min, body.night_charge,
             body.peak_multiplier, body.airport_surcharge, body.booking_fee, body.platform_fee,
             body.tax_percent, int(body.is_active)),
        )
        pid = cur.lastrowid
    admin_repo.log_audit(user["email"], "CREATE", "pricing_rule", pid, body.model_dump())
    return {"id": pid}


@router.put("/api/admin/pricing/{rule_id}")
async def update_pricing(rule_id: int, body: PricingBody, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    with db.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE pricing_rules SET scope_name=%s, category_id=%s, model_id=%s, location_id=%s,
               billing_mode=%s, base_fare=%s, min_fare=%s, per_km_rate=%s, per_min_rate=%s,
               included_km=%s, included_min=%s, waiting_rate_per_min=%s, free_waiting_min=%s,
               night_charge=%s, peak_multiplier=%s, airport_surcharge=%s, booking_fee=%s, platform_fee=%s,
               tax_percent=%s, is_active=%s WHERE id=%s""",
            (body.scope_name, body.category_id, body.model_id, body.location_id, body.billing_mode,
             body.base_fare, body.min_fare, body.per_km_rate, body.per_min_rate, body.included_km,
             body.included_min, body.waiting_rate_per_min, body.free_waiting_min, body.night_charge,
             body.peak_multiplier, body.airport_surcharge, body.booking_fee, body.platform_fee,
             body.tax_percent, int(body.is_active), rule_id),
        )
    admin_repo.log_audit(user["email"], "UPDATE", "pricing_rule", rule_id, body.model_dump())
    return {"id": rule_id}


@router.post("/api/admin/pricing/preview")
async def preview_pricing(body: FarePreviewBody, _: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    try:
        return admin_repo.preview_fare(**body.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.get("/api/admin/rides")
async def list_rides(q: str = "", _: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    return {"items": admin_repo.list_table("rides", search=q)}


@router.post("/api/admin/rides/{ride_id}/complete")
async def complete_ride(ride_id: str, user: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    ok = admin_repo.release_driver_for_ride(ride_id, "completed")
    if not ok:
        raise HTTPException(status_code=404, detail="Ride not found.")
    admin_repo.log_audit(user["email"], "COMPLETE", "ride", ride_id)
    return {"ride_id": ride_id, "status": "completed"}


@router.get("/api/admin/audit-logs")
async def list_audit_logs(_: dict = Depends(auth.require_admin)) -> dict:
    _db_required()
    return {"items": admin_repo.list_table("audit_logs")}


@router.get("/api/cabs/catalog")
async def public_cab_catalog() -> dict:
    """Public read-only catalog of active DB-backed categories, models, and pricing."""
    _db_required()
    return {
        "categories": [c for c in admin_repo.list_table("categories") if c.get("is_active")],
        "models": [m for m in admin_repo.list_table("models") if m.get("is_active")],
        "pricing": [p for p in admin_repo.list_table("pricing") if p.get("is_active")],
    }
