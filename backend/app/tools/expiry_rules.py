"""Variable expiry window evaluator based on batch overrides, category, and remaining shelf-life %."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any


CATEGORY_RULES: dict[str, dict[str, float | int | None]] = {
    "bakery_dairy": {"max_days": 5, "min_shelf_life_pct": 30.0},
    "short_life_food": {"max_days": 20, "min_shelf_life_pct": 30.0},
    "packaged_grocery": {"max_days": 45, "min_shelf_life_pct": 35.0},
    "long_life_fmcg": {"max_days": 180, "min_shelf_life_pct": None},
    "plastic_product": {"max_days": 180, "min_shelf_life_pct": None},
}

OLD_STOCK_RULES: dict[str, dict[str, int]] = {
    "bakery_dairy": {"min_age_days": 3, "min_qty": 10},
    "short_life_food": {"min_age_days": 30, "min_qty": 15},
    "packaged_grocery": {"min_age_days": 45, "min_qty": 20},
    "long_life_fmcg": {"min_age_days": 45, "min_qty": 25},
    "plastic_product": {"min_age_days": 45, "min_qty": 15},
}


def _parse_iso_date(value: str | date | None) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def evaluate_batch_expiry(
    batch: dict[str, Any],
    reference_date: date | None = None,
) -> dict[str, Any] | None:
    """Return expiry alert metadata if batch triggers variable rules, else None.

    Priority order:
    1. Batch override (`custom_alert_days`)
    2. Category + remaining shelf-life % rules
    """
    qty = int(batch.get("quantity", 0))
    if qty <= 0:
        return None

    today = reference_date or datetime.now(timezone.utc).date()
    expiry_date = _parse_iso_date(batch.get("expiry_date"))
    if expiry_date is None:
        return None

    days_remaining = (expiry_date - today).days
    mfg_date = _parse_iso_date(batch.get("mfg_date"))
    remaining_shelf_life_pct: float | None = None
    if mfg_date is not None and expiry_date > mfg_date:
        total_life = (expiry_date - mfg_date).days
        remaining_shelf_life_pct = round(max(0.0, (days_remaining / total_life) * 100.0), 1)

    category = batch.get("category", "packaged_grocery")
    custom_days = batch.get("custom_alert_days")
    trigger_reason: str | None = None

    if custom_days is not None:
        if days_remaining <= int(custom_days):
            trigger_reason = f"custom_override (<= {custom_days}d)"
    else:
        rule = CATEGORY_RULES.get(category, CATEGORY_RULES["packaged_grocery"])
        max_days = int(rule["max_days"])  # type: ignore[arg-type]
        min_pct = rule["min_shelf_life_pct"]
        if days_remaining <= max_days:
            trigger_reason = f"{category}_days (<= {max_days}d)"
        elif (
            min_pct is not None
            and remaining_shelf_life_pct is not None
            and remaining_shelf_life_pct <= float(min_pct)
        ):
            trigger_reason = f"{category}_shelf_life (<= {min_pct}%)"

    if trigger_reason is None:
        return None

    urgency = "critical" if days_remaining <= 5 else ("high" if days_remaining <= 20 else "medium")
    suggested_discount_pct = 20 if days_remaining <= 20 else 15

    return {
        **batch,
        "days_remaining": days_remaining,
        "remaining_shelf_life_pct": remaining_shelf_life_pct,
        "trigger_reason": trigger_reason,
        "urgency": urgency,
        "suggested_discount_pct": suggested_discount_pct,
    }


def evaluate_old_stock(
    batch: dict[str, Any],
    recent_sold_qty: int = 0,
    reference_date: date | None = None,
) -> dict[str, Any] | None:
    """Detect slow-moving / old stock by shelf age, remaining quantity, and low sales velocity."""
    qty = int(batch.get("quantity", 0))
    if qty <= 0:
        return None

    today = reference_date or datetime.now(timezone.utc).date()
    age_anchor = (
        _parse_iso_date(batch.get("stocked_at"))
        or _parse_iso_date(batch.get("mfg_date"))
        or _parse_iso_date(batch.get("created_at"))
    )
    if age_anchor is None:
        return None

    days_in_stock = max(0, (today - age_anchor).days)
    category = batch.get("category", "packaged_grocery")
    rule = OLD_STOCK_RULES.get(category, OLD_STOCK_RULES["packaged_grocery"])
    min_age_days = int(rule["min_age_days"])
    min_qty = int(rule["min_qty"])

    slow_velocity_threshold = max(3, int(qty * 0.15))
    is_slow_or_old = (
        (days_in_stock >= min_age_days and qty >= min_qty and int(recent_sold_qty) < slow_velocity_threshold)
        or batch.get("is_old_stock") is True
    )
    if not is_slow_or_old:
        return None

    expiry_date = _parse_iso_date(batch.get("expiry_date"))
    days_remaining = (expiry_date - today).days if expiry_date is not None else None
    urgency = "high" if days_in_stock >= 90 else "medium"
    suggested_discount_pct = 15 if days_in_stock >= 90 else 10

    return {
        **batch,
        "alert_type": "old_stock",
        "days_in_stock": days_in_stock,
        "recent_sold_qty": int(recent_sold_qty),
        "days_remaining": days_remaining,
        "remaining_shelf_life_pct": None,
        "trigger_reason": f"old_stock ({days_in_stock}d on shelf, {qty} unsold, {int(recent_sold_qty)} sold)",
        "urgency": urgency,
        "suggested_discount_pct": suggested_discount_pct,
    }
