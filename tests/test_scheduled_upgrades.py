"""Automated tests for Scheduled Cab Booking, Driver Availability Engine,
NL Date/Time Parsing (EN/HI/Hinglish), Phase 1 Voice Transcript Regressions,
and Admin Schedule API guardrails."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from app import auth, availability_service, dialogue, schedule_service
from app.local_engine.engine import ConversationEngine
from app.server import app
from app.services import SERVICES

IST = timezone(timedelta(hours=5, minutes=30), name="IST")
FIXED_NOW = datetime(2026, 6, 15, 10, 0, tzinfo=IST)  # Monday 10:00 AM IST


# ---- 1. Natural-language date/time parsing (EN / HI / Hinglish) ----

@pytest.mark.parametrize("phrase", [
    "now",
    "right now",
    "immediately",
    "asap",
    "abhi",
    "turant",
    "instant",
])
def test_parse_immediate(phrase):
    r = schedule_service.parse_schedule(phrase, now=FIXED_NOW)
    assert r.kind == "now"
    assert r.label == "now"


@pytest.mark.parametrize("phrase,exp_day_offset,exp_hr,exp_mn", [
    ("today at 4 PM", 0, 16, 0),
    ("4:00 PM today", 0, 16, 0),
    ("aaj shaam 4 baje", 0, 16, 0),
    ("tomorrow at 10 am", 1, 10, 0),
    ("kal subah 10 baje", 1, 10, 0),
    ("kal shaam 6 baje", 1, 18, 0),
    ("tomorrow evening at 6", 1, 18, 0),
    ("tomorrow morning", 1, 9, 0),
    ("tomorrow evening", 1, 18, 0),
    ("day after tomorrow at 9 am", 2, 9, 0),
    ("parso 11:30 am", 2, 11, 30),
    ("in 2 hours", 0, 12, 0),
    ("in two hours", 0, 12, 0),
    ("do ghante baad", 0, 12, 0),
    ("after 30 minutes", 0, 10, 30),
    ("aadhe ghante baad", 0, 10, 30),
    ("next monday at 9 am", 7, 9, 0),
    ("this friday at 5 pm", 4, 17, 0),
    ("monday ko 5 baje pm", 7, 17, 0),
])
def test_parse_scheduled_en_hi(phrase, exp_day_offset, exp_hr, exp_mn):
    r = schedule_service.parse_schedule(phrase, now=FIXED_NOW)
    assert r.kind == "scheduled", f"{phrase!r} -> {r}"
    expected_date = (FIXED_NOW + timedelta(days=exp_day_offset)).date()
    assert r.pickup_dt_local.date() == expected_date
    assert (r.pickup_dt_local.hour, r.pickup_dt_local.minute) == (exp_hr, exp_mn)


def test_parse_date_only_then_time_merge():
    d = schedule_service.parse_schedule("tomorrow", now=FIXED_NOW)
    assert d.kind == "date_only"
    assert d.label == "2026-06-16"
    t = schedule_service.parse_schedule("4 PM", now=FIXED_NOW, existing_date=d.label)
    assert t.kind == "scheduled"
    assert t.pickup_dt_local.date().isoformat() == "2026-06-16"
    assert t.pickup_dt_local.hour == 16


def test_parse_past_time_rejected():
    r = schedule_service.parse_schedule("today at 8 AM", now=FIXED_NOW)
    assert r.kind == "past"


def test_parse_ambiguous_time_asks_am_pm():
    r = schedule_service.parse_schedule("tomorrow at 4", now=FIXED_NOW)
    assert r.kind == "ambiguous"
    assert "AM or" in (r.message or "")


def test_parse_year_end_rollover():
    dec_now = datetime(2026, 12, 30, 10, 0, tzinfo=IST)
    r = schedule_service.parse_schedule("2nd January at 10 AM", now=dec_now)
    assert r.kind == "scheduled"
    assert r.pickup_dt_local.year == 2027
    assert (r.pickup_dt_local.month, r.pickup_dt_local.day) == (1, 2)


def test_parse_month_end_rollover():
    jan_now = datetime(2026, 1, 31, 10, 0, tzinfo=IST)
    r = schedule_service.parse_schedule("tomorrow at 9 AM", now=jan_now)
    assert r.kind == "scheduled"
    assert (r.pickup_dt_local.month, r.pickup_dt_local.day) == (2, 1)


def test_parse_advance_limit_rejected():
    r = schedule_service.parse_schedule("25th December at 10 AM", now=FIXED_NOW)
    assert r.kind == "invalid"
    assert "days" in (r.message or "").lower()


# ---- 2. Driver Availability Engine ----

_MON_SAT_SCHED = [
    {"day_of_week": d, "start_time": "08:00", "end_time": "22:00", "is_working_day": 1 if d < 6 else 0}
    for d in range(7)
]


def test_offline_or_ontrip_driver_free_tomorrow():
    # Engine intentionally ignores live online/offline/on_trip status for future trips.
    dt = datetime(2026, 6, 16, 10, 0)  # Tuesday 10 AM
    res = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=_MON_SAT_SCHED,
        exceptions=[],
        reservations=[],
        pickup_dt=dt,
        duration_min=60,
        turnaround_min=30,
    )
    assert res["available"] is True


@pytest.mark.parametrize("acct", ["inactive", "suspended", "pending"])
def test_non_active_account_rejected(acct):
    res = availability_service.evaluate_scheduled_availability(
        account_status=acct,
        schedules=_MON_SAT_SCHED,
        exceptions=[],
        reservations=[],
        pickup_dt=datetime(2026, 6, 16, 10, 0),
    )
    assert res["available"] is False
    assert f"account_{acct}" == res["reason"]


def test_outside_working_hours_rejected():
    res = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=_MON_SAT_SCHED,
        exceptions=[],
        reservations=[],
        pickup_dt=datetime(2026, 6, 16, 6, 0),
    )
    assert res["available"] is False
    assert res["reason"] == "outside_working_hours"


def test_sunday_off_rejected_without_extra_hours():
    sun = datetime(2026, 6, 21, 10, 0)
    res = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=_MON_SAT_SCHED,
        exceptions=[],
        reservations=[],
        pickup_dt=sun,
    )
    assert res["available"] is False


def test_extra_hours_overrides_sunday_off():
    sun = datetime(2026, 6, 21, 10, 0)
    res = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=_MON_SAT_SCHED,
        exceptions=[{
            "exception_type": "extra_hours",
            "start_dt": datetime(2026, 6, 21, 8, 0),
            "end_dt": datetime(2026, 6, 21, 18, 0),
        }],
        reservations=[],
        pickup_dt=sun,
    )
    assert res["available"] is True


@pytest.mark.parametrize("etype", ["leave", "break", "unavailable"])
def test_blocking_exceptions_prevent_overlap(etype):
    res = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=_MON_SAT_SCHED,
        exceptions=[{
            "exception_type": etype,
            "start_dt": datetime(2026, 6, 16, 10, 0),
            "end_dt": datetime(2026, 6, 16, 12, 0),
        }],
        reservations=[],
        pickup_dt=datetime(2026, 6, 16, 11, 0),
    )
    assert res["available"] is False
    assert res["reason"] == f"exception_{etype}"


def test_non_overlapping_break_allows_trip():
    res = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=_MON_SAT_SCHED,
        exceptions=[{
            "exception_type": "break",
            "start_dt": datetime(2026, 6, 16, 13, 0),
            "end_dt": datetime(2026, 6, 16, 14, 0),
        }],
        reservations=[],
        pickup_dt=datetime(2026, 6, 16, 10, 0),
        duration_min=60,
        turnaround_min=30,
    )
    assert res["available"] is True


def test_overnight_shift_covers_late_night_and_early_morning():
    night_sched = [
        {"day_of_week": d, "start_time": "22:00", "end_time": "06:00", "is_working_day": 1}
        for d in range(7)
    ]
    late = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=night_sched,
        exceptions=[],
        reservations=[],
        pickup_dt=datetime(2026, 6, 16, 23, 0),
        duration_min=60,
        turnaround_min=30,
    )
    early = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=night_sched,
        exceptions=[],
        reservations=[],
        pickup_dt=datetime(2026, 6, 17, 2, 0),
        duration_min=60,
        turnaround_min=30,
    )
    midday = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=night_sched,
        exceptions=[],
        reservations=[],
        pickup_dt=datetime(2026, 6, 17, 12, 0),
    )
    assert late["available"] is True
    assert early["available"] is True
    assert midday["available"] is False


def test_overlapping_reservation_blocked_with_booking_id():
    res = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=_MON_SAT_SCHED,
        exceptions=[],
        reservations=[{
            "booking_id": "CAB-111",
            "status": "active",
            "reserved_from": datetime(2026, 6, 16, 10, 0),
            "reserved_until": datetime(2026, 6, 16, 12, 0),
        }],
        pickup_dt=datetime(2026, 6, 16, 11, 0),
    )
    assert res["available"] is False
    assert res["reason"] == "conflicting_reservation"
    assert res["conflict_booking_id"] == "CAB-111"


def test_cancelled_reservation_does_not_block():
    res = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=_MON_SAT_SCHED,
        exceptions=[],
        reservations=[{
            "booking_id": "CAB-222",
            "status": "cancelled",
            "reserved_from": datetime(2026, 6, 16, 10, 0),
            "reserved_until": datetime(2026, 6, 16, 12, 0),
        }],
        pickup_dt=datetime(2026, 6, 16, 10, 30),
    )
    assert res["available"] is True


def test_adjacent_non_overlapping_reservation_allowed():
    res = availability_service.evaluate_scheduled_availability(
        account_status="active",
        schedules=_MON_SAT_SCHED,
        exceptions=[],
        reservations=[{
            "booking_id": "CAB-333",
            "status": "active",
            "reserved_from": datetime(2026, 6, 16, 8, 0),
            "reserved_until": datetime(2026, 6, 16, 10, 0),
        }],
        pickup_dt=datetime(2026, 6, 16, 10, 0),
    )
    assert res["available"] is True


def test_cab_booking_scheduled_dt_helper():
    svc = SERVICES["cab_booking"]
    assert svc._scheduled_dt({"time": "now"}) is None
    assert svc._scheduled_dt({"time": None}) is None
    dt = svc._scheduled_dt({"time": "tomorrow at 4 PM"})
    assert dt is not None
    assert dt.hour == 16


# ---- 3. Phase 1 Failed Voice Transcript Regressions ----

def _engine() -> ConversationEngine:
    return ConversationEngine()


def test_regression_command_prefix_route_extraction():
    eng = _engine()
    sess = dialogue.Session()
    res = eng.process(sess, "Can you book a cab for me Chandigarh to Delhi?")
    assert res.step.intent == "cab_booking"
    assert (sess.slots.get("pickup") or "").lower() == "chandigarh"
    assert (sess.slots.get("drop") or "").lower() == "delhi"


def test_regression_stt_back_mapped_to_bag():
    eng = _engine()
    sess = dialogue.Session()
    sess.intent = "cab_booking"
    sess.slots = {"pickup": "Bangalore", "drop": "Mumbai"}
    sess.stage = "collecting"
    sess.ask = {"key": "passengers", "text": "How many people are travelling, and how many bags?"}
    res = eng.process(sess, "2 people, one guy, one back.")
    assert sess.prefs.get("passengers") == 2 or res.entities.passengers == 2
    assert sess.prefs.get("luggage") == 1 or res.entities.luggage == 1


@pytest.mark.parametrize("brand_text", ["Maruti Suzuki", "Bharati Suzuki", "Bharti Suzuki", "Maruthi"])
def test_regression_fuzzy_brand_resolves_to_mini_and_keeps_time(brand_text):
    eng = _engine()
    sess = dialogue.Session()
    sess.intent = "cab_booking"
    sess.slots = {"pickup": "Bangalore", "drop": "Mumbai", "time": "4:00 PM today"}
    sess.prefs = {**sess.prefs, "passengers": 2, "luggage": 1}
    sess.skipped = ["budget_inr"]
    sess.stage = "quoting"
    res = eng.process(sess, brand_text)
    assert res.entities.vehicle == "mini" or sess.slots.get("vehicle") == "mini"
    assert sess.slots.get("time") == "4:00 PM today"


def test_regression_bare_later_does_not_overwrite_confirmed_time():
    eng = _engine()
    sess = dialogue.Session()
    sess.intent = "cab_booking"
    sess.slots = {"pickup": "Bangalore", "drop": "Mumbai", "time": "4:00 PM today"}
    sess.stage = "quoting"
    eng.process(sess, "later")
    assert sess.slots.get("time") == "4:00 PM today"


def test_regression_collects_when_before_checking_live_driver_availability():
    """When pickup+drop are known but time is NOT, dialogue.step must ask for passengers/luggage/time
    BEFORE calling selling.cab_options() so future rides aren't rejected prematurely."""
    eng = _engine()
    sess = dialogue.Session()
    with patch("app.selling.cab_options", side_effect=AssertionError("cab_options called too early!")):
        res = eng.process(sess, "Can you book a cab for me Chandigarh to Delhi?")
        assert res.step.action == "ask_followup"
        assert res.step.stage == "collecting"


def test_regression_full_phase1_replay_never_loops_or_forgets_time():
    eng = _engine()
    sess = dialogue.Session()

    # Turn 1: route in one sentence
    r1 = eng.process(sess, "Can you book a cab for me Chandigarh to Delhi?")
    assert sess.slots.get("pickup", "").lower() == "chandigarh"
    assert sess.slots.get("drop", "").lower() == "delhi"
    assert r1.step.stage == "collecting"

    # Turn 2: pax + STT "back" -> bag
    r2 = eng.process(sess, "2 people, one guy, one back.")
    assert sess.prefs["passengers"] == 2
    assert sess.prefs["luggage"] == 1
    assert r2.step.action == "ask_followup"

    # Turn 3: specific time
    eng.process(sess, "4:00 PM today.")
    assert sess.slots.get("time") is not None
    saved_time = sess.slots["time"]
    assert "4" in saved_time

    # Turn 4: skip budget
    r4 = eng.process(sess, "Skip.")
    assert "budget_inr" in sess.skipped
    assert r4.step.stage == "quoting"

    # Turn 5: choose Maruti Suzuki -> must NOT re-ask time
    r5 = eng.process(sess, "Maruti Suzuki.")
    assert sess.slots.get("time") == saved_time
    assert sess.slots.get("vehicle") == "mini"
    assert "what time" not in (r5.step.question or "").lower()


# ---- 4. Admin Schedule API & Guardrails ----

def test_admin_schedule_endpoints_require_auth():
    client = TestClient(app)
    assert client.get("/api/admin/drivers/1/schedule").status_code == 401
    assert client.put("/api/admin/drivers/1/schedule", json={"days": []}).status_code == 401
    assert client.get("/api/admin/drivers/1/exceptions").status_code == 401
    assert client.get("/api/admin/scheduled-bookings").status_code == 401


def test_cannot_force_on_trip_driver_online_without_completing_trip():
    client = TestClient(app)
    token = auth.create_token({"id": 1, "email": "admin@demo.local", "role": "super_admin"})
    headers = {"Authorization": f"Bearer {token}"}

    class _FakeCur:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def execute(self, *a, **kw):
            pass
        def fetchone(self):
            return {"availability_status": "on_trip"}

    class _FakeConn:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def cursor(self):
            return _FakeCur()

    with patch("app.db.is_enabled", return_value=True), patch("app.db.connect", return_value=_FakeConn()):
        r = client.patch(
            "/api/admin/drivers/9/status",
            json={"availability_status": "online"},
            headers=headers,
        )
    assert r.status_code == 409
    assert "on_trip" in r.text.lower() or "complete ride" in r.text.lower()


def test_scheduled_bookings_endpoint_authenticated():
    client = TestClient(app)
    token = auth.create_token({"id": 1, "email": "admin@demo.local", "role": "super_admin"})
    headers = {"Authorization": f"Bearer {token}"}
    with patch("app.db.is_enabled", return_value=True), patch("app.admin_repo.list_scheduled_bookings", return_value=[{"ride_id": "CAB-999"}]):
        r = client.get("/api/admin/scheduled-bookings?scope=tomorrow", headers=headers)
    assert r.status_code == 200
    assert r.json()["items"][0]["ride_id"] == "CAB-999"
