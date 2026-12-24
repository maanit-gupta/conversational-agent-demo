"""MySQL persistence layer for cab bookings, food orders, conflicts, and handoffs.

Uses PyMySQL with credentials loaded from environment variables (`.env`).
If DB_* variables are not configured (e.g. during isolated unit tests), every
helper is a safe no-op so the app and tests never fail.
"""

import json
import logging
import ssl
from contextlib import contextmanager
from typing import Any

from app import config

log = logging.getLogger(__name__)

SCHEMA_SQL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS sessions (
        session_id VARCHAR(100) NOT NULL PRIMARY KEY,
        language VARCHAR(20) DEFAULT 'en-IN',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS cab_bookings (
        ride_id VARCHAR(40) NOT NULL PRIMARY KEY,
        session_id VARCHAR(100) NOT NULL,
        pickup VARCHAR(255) NOT NULL,
        drop_location VARCHAR(255) NOT NULL,
        ride_time VARCHAR(64) DEFAULT 'now',
        vehicle VARCHAR(160) NOT NULL,
        driver VARCHAR(120) DEFAULT NULL,
        distance_km DECIMAL(8, 2) DEFAULT NULL,
        fare_inr INT NOT NULL,
        eta_minutes INT DEFAULT NULL,
        passengers INT DEFAULT NULL,
        luggage INT DEFAULT NULL,
        budget_inr INT DEFAULT NULL,
        payment VARCHAR(20) DEFAULT 'cash',
        note VARCHAR(255) DEFAULT NULL,
        status VARCHAR(40) DEFAULT 'driver_assigned',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        INDEX idx_cab_session (session_id),
        INDEX idx_cab_created (created_at),
        CONSTRAINT fk_cab_session FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS food_orders (
        order_id VARCHAR(40) NOT NULL PRIMARY KEY,
        session_id VARCHAR(100) NOT NULL,
        restaurant VARCHAR(255) NOT NULL,
        items_json JSON NOT NULL,
        delivery_fee_inr INT DEFAULT 0,
        total_inr INT NOT NULL,
        deliver_to VARCHAR(255) DEFAULT 'Saved address',
        eta_minutes INT DEFAULT NULL,
        payment VARCHAR(20) DEFAULT 'cash',
        spice VARCHAR(32) DEFAULT NULL,
        allergies VARCHAR(255) DEFAULT NULL,
        note VARCHAR(255) DEFAULT NULL,
        status VARCHAR(40) DEFAULT 'confirmed',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
        INDEX idx_food_session (session_id),
        INDEX idx_food_created (created_at),
        CONSTRAINT fk_food_session FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS conflicts (
        ticket_id VARCHAR(40) NOT NULL PRIMARY KEY,
        session_id VARCHAR(100) NOT NULL,
        order_id VARCHAR(40) DEFAULT NULL,
        issue TEXT NOT NULL,
        resolution TEXT DEFAULT NULL,
        status VARCHAR(40) DEFAULT 'open',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        INDEX idx_conflict_session (session_id),
        CONSTRAINT fk_conflict_session FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
    """
    CREATE TABLE IF NOT EXISTS handoffs (
        handoff_id VARCHAR(40) NOT NULL PRIMARY KEY,
        session_id VARCHAR(100) NOT NULL,
        agent VARCHAR(120) DEFAULT NULL,
        reason VARCHAR(255) DEFAULT NULL,
        summary TEXT DEFAULT NULL,
        queue_position INT DEFAULT NULL,
        wait_minutes INT DEFAULT NULL,
        status VARCHAR(40) DEFAULT 'waiting',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        INDEX idx_handoff_session (session_id),
        CONSTRAINT fk_handoff_session FOREIGN KEY (session_id) REFERENCES sessions(session_id) ON DELETE CASCADE
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
    """,
)


def is_enabled() -> bool:
    return bool(config.DB_ENABLED)


def _ssl_arg() -> ssl.SSLContext | None:
    if config.DB_SSL in ("0", "false", "disabled", "off", "none"):
        return None
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


@contextmanager
def connect():
    import pymysql

    kwargs: dict[str, Any] = {
        "host": config.DB_HOST,
        "port": config.DB_PORT,
        "user": config.DB_USER,
        "password": config.DB_PASSWORD,
        "database": config.DB_NAME,
        "charset": "utf8mb4",
        "connect_timeout": 10,
        "read_timeout": 15,
        "write_timeout": 15,
        "autocommit": True,
        "cursorclass": pymysql.cursors.DictCursor,
    }
    ssl_ctx = _ssl_arg()
    if ssl_ctx is not None:
        kwargs["ssl"] = ssl_ctx

    try:
        conn = pymysql.connect(**kwargs)
    except Exception:
        if "ssl" in kwargs and config.DB_SSL == "preferred":
            # SslMode=Preferred falls back to plaintext if server doesn't support TLS.
            kwargs.pop("ssl", None)
            conn = pymysql.connect(**kwargs)
        else:
            raise
    try:
        yield conn
    finally:
        conn.close()


def init_db() -> bool:
    """Create all required tables if they don't exist."""
    if not is_enabled():
        return False
    try:
        with connect() as conn, conn.cursor() as cur:
            for ddl in SCHEMA_SQL:
                cur.execute(ddl)
        log.info("MySQL schema initialized on %s/%s", config.DB_HOST, config.DB_NAME)
        return True
    except Exception as e:
        log.error("Failed to initialize MySQL schema: %s", e)
        return False


def _ensure_session(cur, session_id: str, language: str = "en-IN") -> None:
    cur.execute(
        """
        INSERT INTO sessions (session_id, language)
        VALUES (%s, %s)
        ON DUPLICATE KEY UPDATE language = VALUES(language)
        """,
        (session_id, language),
    )


def save_cab_booking(session_id: str, request_slots: dict, response: dict, language: str = "en-IN") -> bool:
    if not is_enabled():
        return False
    try:
        with connect() as conn, conn.cursor() as cur:
            _ensure_session(cur, session_id, language)
            cur.execute(
                """
                INSERT INTO cab_bookings (
                    ride_id, session_id, pickup, drop_location, ride_time, vehicle, driver,
                    distance_km, fare_inr, eta_minutes, passengers, luggage, budget_inr,
                    payment, note, status, booking_type, scheduled_pickup_at, estimated_drop_at,
                    pickup_timezone, assignment_status
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE
                    status = VALUES(status),
                    fare_inr = VALUES(fare_inr),
                    driver = VALUES(driver),
                    booking_type = VALUES(booking_type),
                    scheduled_pickup_at = VALUES(scheduled_pickup_at),
                    estimated_drop_at = VALUES(estimated_drop_at),
                    assignment_status = VALUES(assignment_status)
                """,
                (
                    response["ride_id"],
                    session_id,
                    response.get("pickup", ""),
                    response.get("drop", ""),
                    response.get("time", "now"),
                    response.get("vehicle", ""),
                    response.get("driver"),
                    response.get("distance_km"),
                    int(response.get("fare_inr", 0)),
                    response.get("eta_minutes"),
                    request_slots.get("passengers"),
                    request_slots.get("luggage"),
                    request_slots.get("budget_inr"),
                    response.get("payment", "cash"),
                    response.get("note") or request_slots.get("note"),
                    response.get("status", "driver_assigned"),
                    response.get("booking_type", "immediate"),
                    response.get("scheduled_pickup_at"),
                    response.get("estimated_drop_at"),
                    response.get("pickup_timezone", "Asia/Kolkata"),
                    response.get("assignment_status", "assigned"),
                ),
            )
        return True
    except Exception as e:
        log.error("Could not save cab booking %s: %s", response.get("ride_id"), e)
        return False


def save_food_order(session_id: str, request_slots: dict, response: dict, language: str = "en-IN") -> bool:
    if not is_enabled():
        return False
    try:
        allergies = response.get("allergies") or request_slots.get("allergies")
        if isinstance(allergies, list):
            allergies = ", ".join(str(a) for a in allergies)
        with connect() as conn, conn.cursor() as cur:
            _ensure_session(cur, session_id, language)
            cur.execute(
                """
                INSERT INTO food_orders (
                    order_id, session_id, restaurant, items_json, delivery_fee_inr, total_inr,
                    deliver_to, eta_minutes, payment, spice, allergies, note, status
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE
                    status = VALUES(status),
                    total_inr = VALUES(total_inr)
                """,
                (
                    response["order_id"],
                    session_id,
                    response.get("restaurant", ""),
                    json.dumps(response.get("items", []), ensure_ascii=False),
                    int(response.get("delivery_fee_inr", 0)),
                    int(response.get("total_inr", 0)),
                    response.get("deliver_to", "Saved address"),
                    response.get("eta_minutes"),
                    response.get("payment", "cash"),
                    response.get("spice") or request_slots.get("spice"),
                    allergies,
                    response.get("note") or request_slots.get("note"),
                    response.get("status", "confirmed"),
                ),
            )
        return True
    except Exception as e:
        log.error("Could not save food order %s: %s", response.get("order_id"), e)
        return False


def save_conflict(session_id: str, request_slots: dict, response: dict, language: str = "en-IN") -> bool:
    if not is_enabled():
        return False
    try:
        with connect() as conn, conn.cursor() as cur:
            _ensure_session(cur, session_id, language)
            cur.execute(
                """
                INSERT INTO conflicts (ticket_id, session_id, order_id, issue, resolution, status)
                VALUES (%s,%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE resolution = VALUES(resolution), status = VALUES(status)
                """,
                (
                    response["ticket_id"],
                    session_id,
                    request_slots.get("order_id") or response.get("order_id"),
                    request_slots.get("issue") or response.get("issue") or "",
                    response.get("resolution"),
                    response.get("status", "open"),
                ),
            )
        return True
    except Exception as e:
        log.error("Could not save conflict %s: %s", response.get("ticket_id"), e)
        return False


def save_handoff(session_id: str, request_slots: dict, response: dict, language: str = "en-IN") -> bool:
    if not is_enabled():
        return False
    try:
        with connect() as conn, conn.cursor() as cur:
            _ensure_session(cur, session_id, language)
            cur.execute(
                """
                INSERT INTO handoffs (
                    handoff_id, session_id, agent, reason, summary, queue_position, wait_minutes, status
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE status = VALUES(status)
                """,
                (
                    response["handoff_id"],
                    session_id,
                    response.get("agent"),
                    request_slots.get("reason"),
                    request_slots.get("summary") or response.get("summary"),
                    response.get("queue_position"),
                    response.get("wait_minutes"),
                    "waiting",
                ),
            )
        return True
    except Exception as e:
        log.error("Could not save handoff %s: %s", response.get("handoff_id"), e)
        return False


def update_status(item_id: str, status: str) -> bool:
    """Update status (e.g. 'cancelled') for a cab ride or food order."""
    if not is_enabled() or not item_id:
        return False
    try:
        with connect() as conn, conn.cursor() as cur:
            if item_id.upper().startswith("CAB-"):
                if status in ("cancelled", "completed"):
                    from app import admin_repo
                    return admin_repo.release_driver_for_ride(item_id, status)
                cur.execute("UPDATE cab_bookings SET status = %s WHERE ride_id = %s", (status, item_id))
            elif item_id.upper().startswith("FD-"):
                cur.execute("UPDATE food_orders SET status = %s WHERE order_id = %s", (status, item_id))
            else:
                return False
        return True
    except Exception as e:
        log.error("Could not update status for %s: %s", item_id, e)
        return False


def list_records(limit: int = 50) -> dict:
    """Fetch recent saved bookings, orders, conflicts, and handoffs."""
    if not is_enabled():
        return {"enabled": False, "cab_bookings": [], "food_orders": [], "conflicts": [], "handoffs": []}
    limit = max(1, min(int(limit), 200))
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM cab_bookings ORDER BY created_at DESC LIMIT %s", (limit,))
        cabs = cur.fetchall()
        cur.execute("SELECT * FROM food_orders ORDER BY created_at DESC LIMIT %s", (limit,))
        foods = cur.fetchall()
        cur.execute("SELECT * FROM conflicts ORDER BY created_at DESC LIMIT %s", (limit,))
        conflicts = cur.fetchall()
        cur.execute("SELECT * FROM handoffs ORDER BY created_at DESC LIMIT %s", (limit,))
        handoffs = cur.fetchall()
    return {
        "enabled": True,
        "cab_bookings": cabs,
        "food_orders": foods,
        "conflicts": conflicts,
        "handoffs": handoffs,
    }
