"""Centralized Decimal-based FareCalculationService.

Pricing priority:
  1. Location-specific model pricing
  2. Location-specific category pricing
  3. Global model pricing
  4. Global category pricing

Never trusts client-submitted fares; returns an itemized breakdown, applied rule
snapshot, and quote expiry timestamp.
"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

QUOTE_TTL_MINUTES = 5


def _dec(value: Any, default: str = "0") -> Decimal:
    if value is None or value == "":
        return Decimal(default)
    return Decimal(str(value))


def _money(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def select_pricing_rule(
    rules: list[dict],
    *,
    category_id: int | None = None,
    model_id: int | None = None,
    location_id: int | None = None,
) -> dict | None:
    """Resolve the highest-priority active pricing rule for a scope."""
    active = [r for r in rules if int(r.get("is_active", 1)) == 1]

    checks = (
        lambda r: model_id is not None and location_id is not None and r.get("model_id") == model_id and r.get("location_id") == location_id,
        lambda r: category_id is not None and location_id is not None and r.get("category_id") == category_id and r.get("location_id") == location_id and r.get("model_id") is None,
        lambda r: model_id is not None and r.get("model_id") == model_id and r.get("location_id") is None,
        lambda r: category_id is not None and r.get("category_id") == category_id and r.get("model_id") is None and r.get("location_id") is None,
    )
    for pred in checks:
        matches = [r for r in active if pred(r)]
        if matches:
            return sorted(matches, key=lambda r: int(r.get("id", 0)), reverse=True)[0]
    return None


class FareCalculationService:
    """Pure Decimal fare calculation with itemized breakdown."""

    def calculate(
        self,
        rule: dict,
        *,
        distance_km: float | Decimal,
        duration_min: float | Decimal = 0,
        waiting_min: float | Decimal = 0,
        is_night: bool = False,
        is_peak: bool = False,
        is_airport: bool = False,
        toll_inr: float | Decimal = 0,
        discount_inr: float | Decimal = 0,
    ) -> dict:
        dist = max(Decimal("0"), _dec(distance_km))
        dur = max(Decimal("0"), _dec(duration_min))
        wait = max(Decimal("0"), _dec(waiting_min))

        mode = str(rule.get("billing_mode") or "distance")
        base_fare = _dec(rule.get("base_fare"))
        min_fare = _dec(rule.get("min_fare"))
        per_km = _dec(rule.get("per_km_rate"))
        per_min = _dec(rule.get("per_min_rate"))
        included_km = _dec(rule.get("included_km"))
        included_min = _dec(rule.get("included_min"))
        wait_rate = _dec(rule.get("waiting_rate_per_min"))
        free_wait = _dec(rule.get("free_waiting_min"))

        billable_km = max(Decimal("0"), dist - included_km)
        distance_charge = _money(billable_km * per_km)

        if mode == "distance_time":
            billable_min = max(Decimal("0"), dur - included_min)
            time_charge = _money(billable_min * per_min)
        else:
            billable_min = Decimal("0")
            time_charge = Decimal("0.00")

        billable_wait = max(Decimal("0"), wait - free_wait)
        waiting_charge = _money(billable_wait * wait_rate)

        subtotal = _money(base_fare + distance_charge + time_charge)
        multiplier = _dec(rule.get("peak_multiplier"), "1.00") if is_peak else Decimal("1.00")
        adjusted = _money(max(min_fare, subtotal * multiplier))

        night_charge = _money(_dec(rule.get("night_charge"))) if is_night else Decimal("0.00")
        airport_charge = _money(_dec(rule.get("airport_surcharge"))) if is_airport else Decimal("0.00")
        booking_fee = _money(_dec(rule.get("booking_fee")))
        platform_fee = _money(_dec(rule.get("platform_fee")))
        tolls = _money(max(Decimal("0"), _dec(toll_inr)))
        discount = _money(max(Decimal("0"), _dec(discount_inr)))

        pre_tax = adjusted + waiting_charge + night_charge + airport_charge + booking_fee + platform_fee + tolls - discount
        pre_tax = max(Decimal("0.00"), pre_tax)
        tax_pct = _dec(rule.get("tax_percent"))
        tax_amount = _money(pre_tax * tax_pct / Decimal("100"))
        total = _money(pre_tax + tax_amount)

        expires = (datetime.now(timezone.utc) + timedelta(minutes=QUOTE_TTL_MINUTES)).isoformat()
        return {
            "pricing_rule_id": rule.get("id"),
            "scope_name": rule.get("scope_name"),
            "billing_mode": mode,
            "distance_km": float(_money(dist)),
            "billable_km": float(_money(billable_km)),
            "duration_min": float(_money(dur)),
            "billable_min": float(_money(billable_min)),
            "waiting_min": float(_money(wait)),
            "breakdown": {
                "base_fare": float(_money(base_fare)),
                "distance_charge": float(distance_charge),
                "time_charge": float(time_charge),
                "ride_subtotal": float(subtotal),
                "multiplier": float(multiplier),
                "adjusted_fare": float(adjusted),
                "waiting_charge": float(waiting_charge),
                "night_charge": float(night_charge),
                "airport_surcharge": float(airport_charge),
                "booking_fee": float(booking_fee),
                "platform_fee": float(platform_fee),
                "toll_charges": float(tolls),
                "discount": float(discount),
                "tax_percent": float(tax_pct),
                "tax_amount": float(tax_amount),
            },
            "total_fare_inr": float(total),
            "quote_expires_at": expires,
        }
