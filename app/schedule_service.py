"""Natural-language date & time parsing (English, Hindi, Hinglish) with deterministic validation.

Uses dynamic current time in the pickup location's timezone (default Asia/Kolkata).
Never hardcodes dates; rejects past pickup times and preserves confirmed date/time parts.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

DEFAULT_TZ = "Asia/Kolkata"
MAX_ADVANCE_DAYS = 90

_WEEKDAYS = {
    "monday": 0, "mon": 0, "somwar": 0,
    "tuesday": 1, "tue": 1, "mangalwar": 1,
    "wednesday": 2, "wed": 2, "budhwar": 2,
    "thursday": 3, "thu": 3, "guruwar": 3,
    "friday": 4, "fri": 4, "shukrawar": 4,
    "saturday": 5, "sat": 5, "shanivar": 5,
    "sunday": 6, "sun": 6, "ravivar": 6,
}

_MONTHS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3,
    "apr": 4, "april": 4, "may": 5, "jun": 6, "june": 6, "jul": 7, "july": 7,
    "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}

_WORD_NUMS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "half": 0.5, "aadha": 0.5, "aadhe": 0.5, "ek": 1, "do": 2, "teen": 3,
}

_NOW_RE = re.compile(r"\b(right\s+now|now|immediately|asap|abhi|turant|instant)\b", re.I)
_REL_MIN_RE = re.compile(r"\b(?:in|after)\s+(\d+|aadhe?|half)\s*(?:min(?:ute)?s?)\b|\b(aadhe?)\s+ghante\s+baad\b", re.I)
_REL_HR_RE = re.compile(r"\b(?:in|after)\s+(\d+|one|two|three|four|ek|do|teen)\s*(?:hours?|hrs?)\b|\b(\d+|ek|do|teen)\s+ghante\s+baad\b", re.I)
_CLOCK_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)\b", re.I)
_BARE_CLOCK_RE = re.compile(r"\b(?:at|around|by)?\s*(\d{1,2}):(\d{2})\b|\b(\d{1,2})\s*(?:baje|o'?clock)\b|\b(?:at|around)\s+(\d{1,2})\b", re.I)
_DATE_MD_RE = re.compile(
    r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + "|".join(_MONTHS) + r")\b"
    r"|\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2})(?:st|nd|rd|th)?\b",
    re.I,
)
_WEEKDAY_RE = re.compile(r"\b(?:next|this)?\s*(" + "|".join(_WEEKDAYS) + r")\b", re.I)


@dataclass(frozen=True)
class ParsedSchedule:
    kind: str  # "now" | "scheduled" | "date_only" | "time_only" | "ambiguous" | "past" | "invalid"
    pickup_dt_local: datetime | None = None
    pickup_dt_utc: datetime | None = None
    label: str | None = None
    message: str | None = None


def _tz(tz_name: str = DEFAULT_TZ):
    try:
        return ZoneInfo(tz_name)
    except Exception:
        if tz_name in (DEFAULT_TZ, "Asia/Calcutta", "IST"):
            return timezone(timedelta(hours=5, minutes=30), name="IST")
        try:
            return ZoneInfo(DEFAULT_TZ)
        except Exception:
            return timezone(timedelta(hours=5, minutes=30), name="IST")


def _extract_time_parts(low: str) -> tuple[int, int, bool] | None:
    """Return (hour_24, minute, is_unambiguous_meridiem)."""
    if m := _CLOCK_RE.search(low):
        hr = int(m.group(1))
        mn = int(m.group(2) or 0)
        mer = m.group(3).lower().replace(".", "")
        if not (1 <= hr <= 12 and 0 <= mn <= 59):
            return None
        if mer == "pm" and hr != 12:
            hr += 12
        elif mer == "am" and hr == 12:
            hr = 0
        return hr, mn, True

    if m := _BARE_CLOCK_RE.search(low):
        if m.group(1) is not None:
            hr, mn = int(m.group(1)), int(m.group(2))
            if 0 <= hr <= 23 and 0 <= mn <= 59:
                return hr, mn, True
        else:
            raw_hr = int(m.group(3) or m.group(4))
            if 1 <= raw_hr <= 12:
                # Contextual hint: explicit AM/PM or morning/subah vs evening/shaam/raat/afternoon
                if re.search(r"\b(pm|p\.m\.)\b", low):
                    return (raw_hr + 12 if raw_hr < 12 else 12), 0, True
                if re.search(r"\b(am|a\.m\.)\b", low):
                    return (0 if raw_hr == 12 else raw_hr), 0, True
                if any(w in low for w in ("evening", "shaam", "night", "raat", "tonight", "afternoon", "dopahar")):
                    hr = raw_hr + 12 if raw_hr < 12 else 12
                    return hr, 0, True
                if any(w in low for w in ("morning", "subah")):
                    hr = 0 if raw_hr == 12 else raw_hr
                    return hr, 0, True
                return raw_hr, 0, False
    return None


def _extract_date(low: str, now_local: datetime) -> date | str | None:
    if any(w in low for w in ("day after tomorrow", "parso", "परसों")):
        return (now_local + timedelta(days=2)).date()
    if any(w in low for w in ("tomorrow", "kal", "कल")):
        return (now_local + timedelta(days=1)).date()
    if any(w in low for w in ("today", "tonight", "aaj", "आज")):
        return now_local.date()

    if m := _DATE_MD_RE.search(low):
        if m.group(1):
            day, mon_name = int(m.group(1)), m.group(2).lower()
        else:
            mon_name, day = m.group(3).lower(), int(m.group(4))
        month = _MONTHS[mon_name]
        year = now_local.year
        try:
            candidate = datetime(year, month, day).date()
        except ValueError:
            return "INVALID_DATE"
        if candidate < now_local.date():
            try:
                candidate = datetime(year + 1, month, day).date()
            except ValueError:
                return "INVALID_DATE"
        return candidate

    if m := _WEEKDAY_RE.search(low):
        target = _WEEKDAYS[m.group(1).lower()]
        delta = (target - now_local.weekday()) % 7
        if "next " in low or delta == 0:
            delta = delta or 7
        return (now_local + timedelta(days=delta)).date()
    return None


def parse_schedule(
    text: str,
    *,
    tz_name: str = DEFAULT_TZ,
    now: datetime | None = None,
    existing_date: str | None = None,
) -> ParsedSchedule:
    """Parse natural-language pickup date/time dynamically using current local time."""
    low = (text or "").strip().lower()
    if not low:
        return ParsedSchedule("invalid", message="When would you like the cab?")

    tz = _tz(tz_name)
    now_local = (now.astimezone(tz) if now and now.tzinfo else (now.replace(tzinfo=tz) if now else datetime.now(tz)))

    # 1. Immediate
    if _NOW_RE.search(low) and not any(w in low for w in ("tomorrow", "kal", "parso", "today", "pm", "am")):
        return ParsedSchedule("now", pickup_dt_local=now_local, pickup_dt_utc=now_local.astimezone(timezone.utc), label="now")

    # 2. Relative minutes / hours
    if m := _REL_MIN_RE.search(low):
        mins = 30 if (m.group(2) or (m.group(1) or "").lower().startswith(("half", "aadh"))) else int(m.group(1))
        dt_loc = now_local + timedelta(minutes=mins)
        return ParsedSchedule("scheduled", dt_loc, dt_loc.astimezone(timezone.utc), dt_loc.strftime("%d %b, %I:%M %p"))

    if m := _REL_HR_RE.search(low):
        raw = (m.group(1) or m.group(2) or "1").lower()
        hrs = float(raw) if raw.isdigit() else float(_WORD_NUMS.get(raw, 1))
        dt_loc = now_local + timedelta(hours=hrs)
        return ParsedSchedule("scheduled", dt_loc, dt_loc.astimezone(timezone.utc), dt_loc.strftime("%d %b, %I:%M %p"))

    # 3. Date + Time extraction
    parsed_date = _extract_date(low, now_local)
    if parsed_date == "INVALID_DATE":
        return ParsedSchedule("invalid", message="That date isn't valid. Please choose a real calendar date.")
    if parsed_date is None and existing_date:
        try:
            parsed_date = datetime.fromisoformat(existing_date).date()
        except ValueError:
            parsed_date = None

    time_parts = _extract_time_parts(low)
    if parsed_date and not time_parts:
        # Handle "tomorrow morning" / "tomorrow evening" cleanly
        if "morning" in low or "subah" in low:
            time_parts = (9, 0, True)
        elif "evening" in low or "shaam" in low:
            time_parts = (18, 0, True)
        elif "afternoon" in low or "dopahar" in low:
            time_parts = (14, 0, True)
        elif "night" in low or "raat" in low:
            time_parts = (21, 0, True)
        else:
            return ParsedSchedule("date_only", label=parsed_date.isoformat(), message=f"What time on {parsed_date.strftime('%d %b')}?")

    if not parsed_date and time_parts:
        hr, mn, unambiguous = time_parts
        if not unambiguous:
            return ParsedSchedule("ambiguous", message=f"Did you mean {hr}:00 AM or {hr}:00 PM?")
        # Default to today if still in future, else tomorrow.
        dt_loc = datetime.combine(now_local.date(), time(hr, mn), tzinfo=tz)
        if dt_loc <= now_local:
            dt_loc += timedelta(days=1)
        return ParsedSchedule("scheduled", dt_loc, dt_loc.astimezone(timezone.utc), dt_loc.strftime("%d %b, %I:%M %p"))

    if parsed_date and time_parts:
        hr, mn, unambiguous = time_parts
        if not unambiguous:
            return ParsedSchedule("ambiguous", label=parsed_date.isoformat(), message=f"Did you mean {hr}:00 AM or {hr}:00 PM on {parsed_date.strftime('%d %b')}?")
        dt_loc = datetime.combine(parsed_date, time(hr, mn), tzinfo=tz)
        if dt_loc <= now_local - timedelta(minutes=1):
            return ParsedSchedule("past", message="That pickup time is in the past. Please choose a future time.")
        if (dt_loc - now_local).days > MAX_ADVANCE_DAYS:
            return ParsedSchedule("invalid", message=f"Please pick a date within the next {MAX_ADVANCE_DAYS} days.")
        return ParsedSchedule("scheduled", dt_loc, dt_loc.astimezone(timezone.utc), dt_loc.strftime("%d %b, %I:%M %p"))

    return ParsedSchedule("invalid", message="Could you tell me the date and time (for example, 'now' or 'tomorrow at 4 PM')?")
