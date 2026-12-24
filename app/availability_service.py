"""Single-source-of-truth Driver Availability Engine.

Separates CURRENT live status (`online` / `offline` / `on_trip`) from
FUTURE scheduled availability (working schedule, overnight shifts, leave/break
exceptions, and overlapping `driver_reservations`).

Used identically by:
- Voice AI / Local Conversation Engine
- Cab Booking Service
- Admin Drivers Page & Manage Schedule Calendar
- Scheduled Bookings Admin Page
"""

from datetime import datetime, time, timedelta

DEFAULT_TURNAROUND_MIN = 30
DEFAULT_DURATION_MIN = 60


def _hhmm(value: str) -> time:
    hh, mm = str(value).strip().split(":", 1)
    return time(int(hh), int(mm))


def covers_shift(start_hhmm: str, end_hhmm: str, req_start: datetime, req_end: datetime) -> bool:
    """Return True if a driver's shift (including overnight shifts where end < start)
    covers the requested local datetime interval [req_start, req_end]."""
    st = _hhmm(start_hhmm)
    et = _hhmm(end_hhmm)
    base_date = req_start.date()

    shift_start = datetime.combine(base_date, st, tzinfo=req_start.tzinfo)
    if et <= st:
        # Overnight shift (e.g. 22:00 -> 06:00 next morning)
        shift_end = datetime.combine(base_date + timedelta(days=1), et, tzinfo=req_start.tzinfo)
        # Also allow matching the morning tail of the previous night's shift
        prev_start = shift_start - timedelta(days=1)
        prev_end = shift_end - timedelta(days=1)
        if prev_start <= req_start and req_end <= prev_end:
            return True
    else:
        shift_end = datetime.combine(base_date, et, tzinfo=req_start.tzinfo)

    return shift_start <= req_start and req_end <= shift_end


def intervals_overlap(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    """True if half-open intervals [a_start, a_end) and [b_start, b_end) overlap."""
    return a_start < b_end and b_start < a_end


def evaluate_scheduled_availability(
    *,
    account_status: str,
    schedules: list[dict],
    exceptions: list[dict],
    reservations: list[dict],
    pickup_dt: datetime,
    duration_min: int = DEFAULT_DURATION_MIN,
    turnaround_min: int = DEFAULT_TURNAROUND_MIN,
) -> dict:
    """Evaluate whether a driver is free for a FUTURE trip [pickup_dt, drop_dt].

    Crucially, does NOT reject a driver simply because their CURRENT live status
    is `offline` or `on_trip` right now.
    """
    if account_status != "active":
        return {"available": False, "reason": f"account_{account_status}"}

    req_start = pickup_dt
    req_end = pickup_dt + timedelta(minutes=max(15, int(duration_min)) + max(0, int(turnaround_min)))
    weekday = req_start.weekday()
    prev_weekday = (weekday - 1) % 7

    # 1. Check extra_hours exception (overrides off-duty day)
    has_extra = False
    for exc in exceptions:
        etype = str(exc.get("exception_type") or "").lower()
        es, ee = exc["start_dt"], exc["end_dt"]
        if etype == "extra_hours" and es <= req_start and req_end <= ee:
            has_extra = True
        elif etype in ("leave", "break", "unavailable") and intervals_overlap(req_start, req_end, es, ee):
            return {"available": False, "reason": f"exception_{etype}"}

    # 2. Check weekly working schedule (including overnight shift from previous day)
    if not has_extra:
        covered = False
        for s in schedules:
            if not int(s.get("is_working_day", 0)):
                continue
            dow = int(s["day_of_week"])
            if dow == weekday and covers_shift(s["start_time"], s["end_time"], req_start, req_end):
                covered = True
                break
            if dow == prev_weekday and _hhmm(s["end_time"]) <= _hhmm(s["start_time"]):
                if covers_shift(s["start_time"], s["end_time"], req_start, req_end):
                    covered = True
                    break
        if not covered:
            return {"available": False, "reason": "outside_working_hours"}

    # 3. Check overlapping active reservations
    for res in reservations:
        if str(res.get("status", "active")) != "active":
            continue
        if intervals_overlap(req_start, req_end, res["reserved_from"], res["reserved_until"]):
            return {"available": False, "reason": "conflicting_reservation", "conflict_booking_id": res.get("booking_id")}

    return {"available": True, "reason": "ok", "reserved_from": req_start, "reserved_until": req_end}
