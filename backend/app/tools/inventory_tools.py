"""Deterministic inventory tools: catalog CRUD, saved-stock search, and expiry evaluation."""

from __future__ import annotations

import math
import re
import uuid
from datetime import date, datetime, timezone
from typing import Any

from app.config import get_settings
from app.db.firestore_client import DatabaseClient, get_db, utc_now_iso
from app.guardrails.policy_gateway import PolicyGateway
from app.tools.expiry_rules import _parse_iso_date, evaluate_batch_expiry, evaluate_old_stock


def _normalize_tokens(text: str) -> set[str]:
    raw_tokens = re.findall(r"[a-z0-9]+", (text or "").lower())
    normalized: set[str] = set()
    for tok in raw_tokens:
        if len(tok) <= 1:
            continue
        normalized.add(tok)
        if tok.endswith("ies") and len(tok) > 4:
            normalized.add(tok[:-3] + "y")
        elif tok.endswith("es") and len(tok) > 4:
            normalized.add(tok[:-2])
        elif tok.endswith("s") and len(tok) > 3:
            normalized.add(tok[:-1])
    return normalized


def get_catalog_summary(db: DatabaseClient | None = None) -> list[dict[str, Any]]:
    """Aggregate all saved inventory batches by SKU with total available stock."""
    database = db or get_db()
    batches = database.list_docs("inventory_batches")
    by_sku: dict[str, dict[str, Any]] = {}

    for b in sorted(batches, key=lambda x: x.get("expiry_date", "9999-12-31")):
        sku_id = b.get("sku_id", "")
        if not sku_id:
            continue
        qty = int(b.get("quantity", 0))
        if sku_id not in by_sku:
            by_sku[sku_id] = {
                "sku_id": sku_id,
                "batch_id": b.get("batch_id", ""),
                "name": b.get("name", sku_id),
                "category": b.get("category", "packaged_grocery"),
                "mrp": float(b.get("mrp", 0.0)),
                "available_stock": qty,
                "expiry_date": b.get("expiry_date", ""),
                "image_url": b.get("image_url", ""),
                "description": b.get("description", ""),
            }
        else:
            by_sku[sku_id]["available_stock"] += qty
            if not by_sku[sku_id]["image_url"] and b.get("image_url"):
                by_sku[sku_id]["image_url"] = b["image_url"]

    return sorted(by_sku.values(), key=lambda x: x["name"].lower())


def search_inventory(
    query: str,
    limit: int = 5,
    include_out_of_stock: bool = True,
    db: DatabaseClient | None = None,
) -> list[dict[str, Any]]:
    """Search ONLY saved inventory SKUs by exact ID, substring, or fuzzy token overlap."""
    catalog = get_catalog_summary(db)
    if not include_out_of_stock:
        catalog = [item for item in catalog if item["available_stock"] > 0]

    needle = (query or "").strip().lower()
    if not needle:
        return catalog[:limit]

    q_tokens = _normalize_tokens(needle)
    scored: list[tuple[float, dict[str, Any]]] = []

    for item in catalog:
        sku_lower = item["sku_id"].lower()
        name_lower = item["name"].lower()
        cat_lower = item["category"].lower()
        desc_lower = item.get("description", "").lower()

        if sku_lower == needle or name_lower == needle:
            scored.append((100.0, item))
            continue

        score = 0.0
        if needle in name_lower:
            score += 60.0
        elif needle in sku_lower:
            score += 55.0
        elif needle in desc_lower:
            score += 25.0

        item_tokens = _normalize_tokens(f"{name_lower} {sku_lower.replace('_', ' ')} {cat_lower.replace('_', ' ')} {desc_lower}")
        overlap = q_tokens & item_tokens
        if overlap:
            # Weight name token hits higher than generic description/category hits
            name_tokens = _normalize_tokens(f"{name_lower} {sku_lower.replace('_', ' ')}")
            name_hits = q_tokens & name_tokens
            coverage = len(overlap) / max(1, len(q_tokens))
            score += len(name_hits) * 18.0 + len(overlap) * 8.0 + coverage * 20.0

        if score >= 18.0:
            scored.append((score, item))

    scored.sort(key=lambda pair: (-pair[0], -pair[1]["available_stock"], pair[1]["name"]))
    return [item for _, item in scored[:limit]]


def upsert_sku_batch(
    name: str,
    category: str,
    mrp: float,
    quantity: int,
    expiry_date: str,
    mfg_date: str | None = None,
    custom_alert_days: int | None = None,
    sku_id: str | None = None,
    batch_id: str | None = None,
    image_url: str = "",
    description: str = "",
    agent_name: str = "StockIntakeAgent",
    db: DatabaseClient | None = None,
) -> dict[str, Any]:
    """Create or update a SKU batch record in Firestore with Policy Gateway audit logging."""
    database = db or get_db()
    gateway = PolicyGateway(database)

    slug = "".join(ch if ch.isalnum() else "_" for ch in name.lower()).strip("_")[:24]
    resolved_sku = sku_id or f"sku_{slug or uuid.uuid4().hex[:6]}"
    resolved_batch = batch_id or f"batch_{slug[:10]}_{uuid.uuid4().hex[:5]}"

    payload = {
        "batch_id": resolved_batch,
        "sku_id": resolved_sku,
        "name": name,
        "category": category,
        "mrp": float(mrp),
        "quantity": int(quantity),
        "mfg_date": mfg_date,
        "stocked_at": utc_now_iso(),
        "expiry_date": expiry_date,
        "custom_alert_days": custom_alert_days,
        "image_url": image_url,
        "description": description,
    }
    gateway.evaluate_and_log(agent_name, "upsert_sku_batch", payload)
    stored = database.set_doc("inventory_batches", resolved_batch, payload)
    alert = evaluate_batch_expiry(stored)
    return {"status": "saved", "batch": stored, "expiry_alert": alert}


def update_sku_stock(
    sku_id_or_name: str,
    new_quantity: int,
    agent_name: str = "RetailerUI",
    db: DatabaseClient | None = None,
) -> dict[str, Any]:
    """Correct the stock count of an existing saved SKU (never creates a new SKU)."""
    if int(new_quantity) < 0:
        raise ValueError("Stock quantity cannot be negative.")
    database = db or get_db()
    gateway = PolicyGateway(database)

    matches = search_inventory(sku_id_or_name, limit=1, db=database)
    if not matches:
        raise LookupError(f"Saved product not found in inventory: {sku_id_or_name}")
    target_sku = matches[0]["sku_id"]
    batches = database.find_batches_by_sku(target_sku)
    if not batches:
        raise LookupError(f"No inventory batch found for SKU: {target_sku}")

    lead_batch = dict(batches[0])
    old_qty = int(lead_batch.get("quantity", 0))
    lead_batch["quantity"] = int(new_quantity)
    gateway.evaluate_and_log(
        agent_name,
        "update_sku_stock",
        {
            "sku_id": target_sku,
            "batch_id": lead_batch["batch_id"],
            "old_quantity": old_qty,
            "new_quantity": int(new_quantity),
        },
    )
    updated = database.set_doc("inventory_batches", lead_batch["batch_id"], lead_batch)
    return {"status": "updated", "batch": updated, "old_quantity": old_qty, "new_quantity": int(new_quantity)}


def decrement_inventory(
    sku_id: str,
    qty: int,
    agent_name: str = "CounterListenerAgent",
    db: DatabaseClient | None = None,
) -> dict[str, Any]:
    """Atomically decrement inventory for sku_id and write audit log."""
    database = db or get_db()
    gateway = PolicyGateway(database)
    gateway.evaluate_and_log(
        agent_name, "decrement_inventory", {"sku_id": sku_id, "qty": int(qty)}
    )
    return database.decrement_inventory(sku_id, int(qty))


def get_expiring_batches(
    agent_name: str = "ExpiryClearanceAgent",
    db: DatabaseClient | None = None,
) -> list[dict[str, Any]]:
    """Evaluate all inventory batches using variable category & shelf-life % rules."""
    database = db or get_db()
    batches = database.list_docs("inventory_batches")
    alerts: list[dict[str, Any]] = []
    for batch in batches:
        evaluated = evaluate_batch_expiry(batch)
        if evaluated is not None:
            alerts.append(evaluated)
    return sorted(alerts, key=lambda item: item["days_remaining"])


def get_stock_recommendations(
    cart_sku_ids: list[str] | None = None,
    customer_phone: str | None = None,
    limit: int = 10,
    reference_date: date | None = None,
    db: DatabaseClient | None = None,
) -> list[dict[str, Any]]:
    """Query DB batches, orders, and customers to recommend expiring & old/slow-moving stock."""
    database = db or get_db()
    settings = get_settings()
    today = reference_date or datetime.now(timezone.utc).date()

    batches = sorted(
        database.list_docs("inventory_batches"),
        key=lambda x: x.get("expiry_date", "9999-12-31"),
    )
    orders = database.list_docs("orders")
    customers = database.list_docs("customers")

    sold_by_sku: dict[str, int] = {}
    customer_order_skus: set[str] = set()
    clean_phone = (customer_phone or "").strip()

    for order in orders:
        ord_phone = str(order.get("customer_phone", "")).strip()
        for item in order.get("items") or []:
            sku_id = item.get("sku_id", "")
            if not sku_id:
                continue
            sold_by_sku[sku_id] = sold_by_sku.get(sku_id, 0) + int(item.get("qty", 0))
            if clean_phone and ord_phone == clean_phone:
                customer_order_skus.add(sku_id)

    past_buyers_by_sku: dict[str, list[str]] = {}
    customer_past_skus: set[str] = set(customer_order_skus)
    for cust in customers:
        phone = str(cust.get("phone", "")).strip()
        past_skus = cust.get("past_skus") or []
        for sku_id in past_skus:
            past_buyers_by_sku.setdefault(sku_id, []).append(phone)
        if clean_phone and phone == clean_phone:
            customer_past_skus.update(past_skus)

    exclude_skus = set(cart_sku_ids or [])
    max_cap = float(settings.MAX_CLEARANCE_DISCOUNT_PCT)
    base_urgency_scores = {
        ("expiring", "critical"): 100,
        ("expiring", "high"): 80,
        ("expiring", "medium"): 60,
        ("old_stock", "high"): 55,
        ("old_stock", "medium"): 40,
    }

    best_by_sku: dict[str, dict[str, Any]] = {}

    for batch in batches:
        sku_id = batch.get("sku_id", "")
        qty = int(batch.get("quantity", 0))
        if not sku_id or sku_id in exclude_skus or qty <= 0:
            continue

        recent_sold = sold_by_sku.get(sku_id, 0)
        exp_eval = evaluate_batch_expiry(batch, reference_date=today)
        evaluated: dict[str, Any] | None = None
        alert_type = ""

        if exp_eval is not None:
            alert_type = "expiring"
            age_anchor = (
                _parse_iso_date(batch.get("stocked_at"))
                or _parse_iso_date(batch.get("mfg_date"))
                or _parse_iso_date(batch.get("created_at"))
            )
            days_in_stock = max(0, (today - age_anchor).days) if age_anchor is not None else None
            evaluated = {
                **exp_eval,
                "alert_type": "expiring",
                "days_in_stock": days_in_stock,
                "recent_sold_qty": recent_sold,
            }
        else:
            old_eval = evaluate_old_stock(batch, recent_sold_qty=recent_sold, reference_date=today)
            if old_eval is not None:
                alert_type = "old_stock"
                evaluated = old_eval

        if evaluated is None:
            continue

        mrp = float(evaluated.get("mrp", 0.0))
        suggested_discount_pct = min(float(evaluated["suggested_discount_pct"]), max_cap)
        min_floor = mrp * (1.0 - max_cap / 100.0)
        recommended_price = max(
            round(min_floor, 2),
            float(math.ceil(mrp * (1.0 - suggested_discount_pct / 100.0))),
        )
        savings_amount = round(max(0.0, mrp - recommended_price), 2)

        customer_match = sku_id in customer_past_skus
        past_buyer_count = len(past_buyers_by_sku.get(sku_id, []))
        urgency = str(evaluated.get("urgency", "medium"))
        priority_score = base_urgency_scores.get((alert_type, urgency), 40)
        if customer_match:
            priority_score += 25
        priority_score += min(15, qty // 5)
        if recent_sold == 0:
            priority_score += 10

        disc_int = int(round(suggested_discount_pct))
        if alert_type == "expiring":
            days_rem = evaluated.get("days_remaining")
            prefix = f"Expires in {days_rem}d"
        else:
            days_shelf = evaluated.get("days_in_stock", 0)
            prefix = f"Old stock: {days_shelf}d on shelf, {qty} unsold"

        buyer_tag = " • Past buyer match" if customer_match else ""
        pitch_hint = (
            f"{prefix}{buyer_tag} — push at ₹{recommended_price:.0f} ({disc_int}% off)"
        )

        rec = {
            **evaluated,
            "suggested_discount_pct": suggested_discount_pct,
            "recommended_price": recommended_price,
            "savings_amount": savings_amount,
            "customer_match": customer_match,
            "past_buyer_count": past_buyer_count,
            "priority_score": priority_score,
            "pitch_hint": pitch_hint,
        }

        existing = best_by_sku.get(sku_id)
        if existing is None or rec["priority_score"] > existing["priority_score"]:
            best_by_sku[sku_id] = rec

    ranked = sorted(
        best_by_sku.values(),
        key=lambda item: (
            -int(item["priority_score"]),
            item["days_remaining"] if item.get("days_remaining") is not None else 9999,
        ),
    )
    return ranked[:limit]
