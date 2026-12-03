"""Deterministic billing and live-cart tools strictly matched against saved inventory."""

from __future__ import annotations

import threading
import urllib.parse
import uuid
from typing import Any

from app.config import get_settings
from app.db.firestore_client import DatabaseClient, get_db, utc_now_iso
from app.guardrails.policy_gateway import PolicyGateway
from app.integrations.whatsapp import WhatsAppClient
from app.tools.inventory_tools import get_catalog_summary, search_inventory


class ProductNotInCatalogError(LookupError):
    """Raised when a spoken/requested item does not match any saved inventory product."""

    def __init__(self, query: str, suggestions: list[dict[str, Any]]) -> None:
        self.query = query
        self.suggestions = suggestions
        names = ", ".join(s["name"] for s in suggestions[:4])
        msg = (
            f"Product '{query}' was not found in saved store inventory (on-the-fly creation disabled). "
            + (f"Saved items include: {names}." if names else "Please stock items in Catalog first.")
        )
        super().__init__(msg)


class InsufficientStockError(ValueError):
    """Raised when requested cart quantity exceeds available saved stock."""

    def __init__(self, sku_id: str, name: str, requested_qty: int, available_stock: int) -> None:
        self.sku_id = sku_id
        self.name = name
        self.requested_qty = requested_qty
        self.available_stock = available_stock
        super().__init__(
            f"Insufficient saved stock for '{name}': requested {requested_qty}, only {available_stock} in stock."
        )


_cart_lock = threading.RLock()
_active_carts: dict[str, list[dict[str, Any]]] = {}
_cart_verified: dict[str, bool] = {}
_cart_discounts: dict[str, float] = {}


def get_cart(session_id: str = "default", db: DatabaseClient | None = None) -> dict[str, Any]:
    """Return current live cart items (enriched with live available stock), subtotal, discount, and total."""
    database = db or get_db()
    catalog_by_sku = {item["sku_id"]: item for item in get_catalog_summary(database)}
    with _cart_lock:
        raw_items = [dict(i) for i in _active_carts.get(session_id, [])]
        verified = bool(_cart_verified.get(session_id, False))
        negotiated_discount = float(_cart_discounts.get(session_id, 0.0))

    enriched: list[dict[str, Any]] = []
    for item in raw_items:
        saved = catalog_by_sku.get(item["sku_id"])
        if saved:
            item["available_stock"] = saved["available_stock"]
            item["mrp"] = saved["mrp"]
            item["category"] = saved["category"]
            item["image_url"] = saved.get("image_url", "")
        enriched.append(item)

    items_subtotal = round(sum(float(i["agreed_price"]) * int(i["qty"]) for i in enriched), 2)
    mrp_subtotal = round(
        sum(float(i.get("mrp") or i["agreed_price"]) * int(i["qty"]) for i in enriched),
        2,
    )
    if not enriched:
        negotiated_discount = 0.0
    else:
        negotiated_discount = round(min(negotiated_discount, items_subtotal), 2)

    item_discount = round(max(0.0, mrp_subtotal - items_subtotal), 2)
    discount_amount = round(item_discount + negotiated_discount, 2)
    total = round(max(0.0, items_subtotal - negotiated_discount), 2)
    max_discount_pct = int(get_settings().MAX_CLEARANCE_DISCOUNT_PCT)
    max_discount_amount = round(mrp_subtotal * (max_discount_pct / 100.0), 2)
    remaining_discount_headroom = round(max(0.0, max_discount_amount - discount_amount), 2)
    min_allowed_total = round(max(0.0, mrp_subtotal - max_discount_amount), 2)
    return {
        "session_id": session_id,
        "items": enriched,
        "mrp_subtotal": mrp_subtotal,
        "items_subtotal": items_subtotal,
        "negotiated_discount_amount": negotiated_discount,
        "discount_amount": discount_amount,
        "total_amount": total,
        "max_discount_pct": max_discount_pct,
        "max_discount_amount": max_discount_amount,
        "remaining_discount_headroom": remaining_discount_headroom,
        "min_allowed_total": min_allowed_total,
        "verified": verified,
    }


def build_stock_alert_event(exc: InsufficientStockError) -> dict[str, Any]:
    """Build a structured retailer-screen stock alert for out-of-stock or low-stock requests."""
    is_oos = exc.available_stock <= 0
    return {
        "type": "stock_alert",
        "severity": "out_of_stock" if is_oos else "low_stock",
        "sku_id": exc.sku_id,
        "name": exc.name,
        "requested_qty": exc.requested_qty,
        "available_stock": exc.available_stock,
        "message": (
            f"{exc.name} is OUT OF STOCK (0 left)."
            if is_oos
            else f"Low stock for {exc.name}: customer asked for {exc.requested_qty}, only {exc.available_stock} left."
        ),
    }


def build_copilot_cart_hint(cart: dict[str, Any], prefix: str = "Final bill") -> dict[str, Any]:
    """Build a concise retailer-only live co-pilot cue summarizing final bill, stock, and max discount."""
    items = cart.get("items") or []
    if not items:
        return {
            "type": "copilot_hint",
            "kind": "bill",
            "text": "Cart is empty. Ready for next counter conversation.",
        }
    total = float(cart.get("total_amount", 0.0))
    max_pct = int(cart.get("max_discount_pct", 25))
    headroom = float(cart.get("remaining_discount_headroom", 0.0))
    floor_total = float(cart.get("min_allowed_total", total))
    low_items = [
        f"{i['name']} ({max(0, int(i.get('available_stock', 0)) - int(i.get('qty', 0)))} left after bill)"
        for i in items
        if int(i.get("available_stock", 0)) - int(i.get("qty", 0)) <= 3
    ]
    disc_note = (
        f"Max extra discount: ₹{headroom:.0f} (floor ₹{floor_total:.0f}, {max_pct}% cap)"
        if headroom > 0
        else f"{max_pct}% discount cap reached — hold at ₹{total:.0f}"
    )
    stock_note = f" • Low stock: {', '.join(low_items[:2])}" if low_items else ""
    return {
        "type": "copilot_hint",
        "kind": "discount" if headroom <= 0 else "bill",
        "text": f"{prefix}: ₹{total:.0f} • {disc_note}{stock_note}",
    }


def clear_cart(session_id: str = "default") -> None:
    """Reset the live cart after bill finalization."""
    with _cart_lock:
        _active_carts[session_id] = []
        _cart_verified[session_id] = False
        _cart_discounts[session_id] = 0.0


def apply_cart_discount(
    session_id: str = "default",
    discount_amount: float | None = None,
    discount_pct: float | None = None,
    negotiated_total: float | None = None,
    agent_name: str = "CounterListenerAgent",
    db: DatabaseClient | None = None,
) -> dict[str, Any]:
    """Capture a cart-level negotiated discount or final agreed total (capped by Policy Gateway)."""
    database = db or get_db()
    gateway = PolicyGateway(database)
    cart_state = get_cart(session_id, db=database)
    if not cart_state["items"]:
        raise ValueError("Cannot apply discount to an empty cart.")

    items_subtotal = float(cart_state["items_subtotal"])
    mrp_subtotal = float(cart_state["mrp_subtotal"])
    item_discount = round(max(0.0, mrp_subtotal - items_subtotal), 2)

    if negotiated_total is not None and float(negotiated_total) > 0:
        extra_discount = round(items_subtotal - float(negotiated_total), 2)
    elif discount_pct is not None and float(discount_pct) > 0:
        extra_discount = round(items_subtotal * (float(discount_pct) / 100.0), 2)
    elif discount_amount is not None:
        extra_discount = round(float(discount_amount), 2)
    else:
        extra_discount = 0.0

    total_discount = round(item_discount + extra_discount, 2)
    gateway.evaluate_and_log(
        agent_name,
        "apply_cart_discount",
        {
            "session_id": session_id,
            "mrp_subtotal": mrp_subtotal,
            "items_subtotal": items_subtotal,
            "negotiated_discount": extra_discount,
            "total_discount": total_discount,
        },
    )

    with _cart_lock:
        _cart_discounts[session_id] = max(0.0, extra_discount)
        _cart_verified[session_id] = False
    return get_cart(session_id, db=database)


def set_cart_verified(session_id: str, verified: bool, db: DatabaseClient | None = None) -> dict[str, Any]:
    """Mark cart verification state."""
    with _cart_lock:
        _cart_verified[session_id] = bool(verified)
    return get_cart(session_id, db=db)


def remove_cart_item(
    sku_id_or_name: str,
    session_id: str = "default",
    agent_name: str = "CounterListenerAgent",
    db: DatabaseClient | None = None,
) -> dict[str, Any]:
    """Remove an item from the live cart and clear verification flag."""
    database = db or get_db()
    gateway = PolicyGateway(database)
    matches = search_inventory(sku_id_or_name, limit=1, db=database)
    target_sku = matches[0]["sku_id"] if matches else sku_id_or_name

    gateway.evaluate_and_log(
        agent_name,
        "remove_cart_item",
        {"sku_id": target_sku, "session_id": session_id},
    )
    with _cart_lock:
        cart = _active_carts.setdefault(session_id, [])
        needle = sku_id_or_name.strip().lower()
        cart[:] = [
            item
            for item in cart
            if item["sku_id"] != target_sku
            and item["sku_id"].lower() != needle
            and needle not in item["name"].lower()
        ]
        # A cart-level negotiated discount is tied to the cart contents it was agreed on;
        # never let it survive an item removal (including emptying the cart).
        _cart_discounts[session_id] = 0.0
        _cart_verified[session_id] = False
    return get_cart(session_id, db=database)


def upsert_cart_item(
    sku_id_or_name: str,
    qty: int,
    agreed_price: float | None = None,
    session_id: str = "default",
    replace_sku: str | None = None,
    agent_name: str = "CounterListenerAgent",
    db: DatabaseClient | None = None,
) -> dict[str, Any]:
    """Add, update, or swap a saved catalog item in the live cart.

    NEVER creates a product on the fly: `sku_id_or_name` MUST match a saved inventory SKU
    with sufficient stock.
    """
    database = db or get_db()
    gateway = PolicyGateway(database)

    matches = search_inventory(sku_id_or_name, limit=5, include_out_of_stock=True, db=database)
    if not matches:
        all_saved = get_catalog_summary(database)[:5]
        gateway.log_blocked(
            agent_name,
            "upsert_cart_item",
            {"query": sku_id_or_name, "qty": int(qty)},
            f"Rejected unstocked product '{sku_id_or_name}' (not in saved store catalog).",
        )
        raise ProductNotInCatalogError(sku_id_or_name, all_saved)

    matched = matches[0]
    resolved_sku = matched["sku_id"]
    item_name = matched["name"]
    mrp = float(matched["mrp"])
    available_stock = int(matched["available_stock"])
    effective_price = float(agreed_price) if agreed_price is not None and float(agreed_price) > 0 else mrp

    if int(qty) > 0 and int(qty) > available_stock:
        gateway.log_blocked(
            agent_name,
            "upsert_cart_item",
            {"sku_id": resolved_sku, "qty": int(qty), "available_stock": available_stock},
            f"Insufficient saved stock for '{item_name}': requested {qty}, available {available_stock}.",
        )
        raise InsufficientStockError(resolved_sku, item_name, int(qty), available_stock)

    gateway.evaluate_and_log(
        agent_name,
        "upsert_cart_item",
        {
            "sku_id": resolved_sku,
            "name": item_name,
            "qty": int(qty),
            "agreed_price": effective_price,
            "mrp": mrp,
            "available_stock": available_stock,
            "replace_sku": replace_sku,
        },
    )

    with _cart_lock:
        cart = _active_carts.setdefault(session_id, [])
        cart_changed = bool(replace_sku)
        if replace_sku:
            rep_matches = search_inventory(replace_sku, limit=1, db=database)
            rep_id = rep_matches[0]["sku_id"] if rep_matches else replace_sku
            cart[:] = [item for item in cart if item["sku_id"] != rep_id]

        existing = next((i for i in cart if i["sku_id"] == resolved_sku), None)
        if int(qty) <= 0:
            if existing:
                cart[:] = [item for item in cart if item["sku_id"] != resolved_sku]
                cart_changed = True
        elif existing:
            existing["qty"] = int(qty)
            existing["agreed_price"] = round(effective_price, 2)
            existing["available_stock"] = available_stock
            cart_changed = True
        else:
            cart.append(
                {
                    "sku_id": resolved_sku,
                    "name": item_name,
                    "category": matched["category"],
                    "qty": int(qty),
                    "agreed_price": round(effective_price, 2),
                    "mrp": mrp,
                    "available_stock": available_stock,
                    "image_url": matched.get("image_url", ""),
                    "matched_from_catalog": True,
                }
            )
            cart_changed = True
        if cart_changed:
            # The negotiated cart-level discount applied to the previous cart contents;
            # reset it so it cannot stack onto a newly added/updated clearance item.
            _cart_discounts[session_id] = 0.0
        _cart_verified[session_id] = False

    return get_cart(session_id, db=database)


def build_whatsapp_share_url(customer_phone: str, receipt_text: str) -> str:
    """Create a direct https://wa.me/... deep link pre-filled with the formatted bill."""
    digits = "".join(ch for ch in (customer_phone or "") if ch.isdigit())
    encoded = urllib.parse.quote(receipt_text)
    return f"https://wa.me/{digits}?text={encoded}" if digits else f"https://wa.me/?text={encoded}"


def finalize_bill_and_send_whatsapp(
    customer_phone: str = "+919845000001",
    customer_name: str = "Ravi K.",
    session_id: str = "default",
    verified_by_retailer: bool = True,
    agent_name: str = "CounterListenerAgent",
    db: DatabaseClient | None = None,
) -> dict[str, Any]:
    """Verify cart against saved stock, deduct inventory, persist order, and generate shareable WhatsApp bill."""
    database = db or get_db()
    gateway = PolicyGateway(database)
    cart_state = get_cart(session_id, db=database)
    items = cart_state["items"]
    if not items:
        raise ValueError("Cannot finalize an empty cart.")

    # Verify every cart item still exists in saved inventory and has sufficient stock
    for item in items:
        batches = database.find_batches_by_sku(item["sku_id"])
        total_avail = sum(int(b.get("quantity", 0)) for b in batches)
        if not batches:
            raise ProductNotInCatalogError(item["name"], get_catalog_summary(database)[:5])
        if int(item["qty"]) > total_avail:
            raise InsufficientStockError(item["sku_id"], item["name"], int(item["qty"]), total_avail)

    gateway.evaluate_and_log(
        agent_name,
        "finalize_bill_and_send_whatsapp",
        {
            "customer_phone": customer_phone,
            "item_count": len(items),
            "total_amount": cart_state["total_amount"],
            "verified_by_retailer": bool(verified_by_retailer),
        },
    )

    deductions = []
    for item in items:
        deductions.append(database.decrement_inventory(item["sku_id"], int(item["qty"])))

    order_id = f"ord_{uuid.uuid4().hex[:10]}"
    bill_code = order_id[-6:].upper()
    order = {
        "order_id": order_id,
        "bill_code": bill_code,
        "customer_phone": customer_phone,
        "customer_name": customer_name,
        "items": items,
        "mrp_subtotal": cart_state["mrp_subtotal"],
        "discount_amount": cart_state["discount_amount"],
        "total_amount": cart_state["total_amount"],
        "source": "ambient_counter",
        "status": "billed",
        "verified_by_retailer": bool(verified_by_retailer),
        "created_at": utc_now_iso(),
    }

    lines = [
        f"• {i['name']} × {i['qty']} @ ₹{float(i['agreed_price']):.0f} = ₹{float(i['agreed_price']) * int(i['qty']):.0f}"
        for i in items
    ]
    discount_line = (
        f"MRP Subtotal: ₹{cart_state['mrp_subtotal']:.0f}\n"
        f"Negotiated Discount: -₹{cart_state['discount_amount']:.0f}\n"
        if cart_state["discount_amount"] > 0
        else ""
    )
    receipt_text = (
        f"🧾 *DukaanVaani Bill #{bill_code}*\n"
        f"Customer: {customer_name}\n"
        f"──────────────────\n"
        + "\n".join(lines)
        + f"\n──────────────────\n"
        + discount_line
        + f"*Total Payable: ₹{cart_state['total_amount']:.0f}*\n"
        + "Thank you / Dhanyavaadagalu!"
    )
    whatsapp_share_url = build_whatsapp_share_url(customer_phone, receipt_text)
    order["receipt_text"] = receipt_text
    order["whatsapp_share_url"] = whatsapp_share_url
    database.set_doc("orders", order_id, order)

    wa_client = WhatsAppClient(database)
    wa_record = wa_client.send_text_message(
        to_phone=customer_phone,
        message_text=receipt_text,
        msg_type="bill",
        customer_name=customer_name,
        metadata={
            "order_id": order_id,
            "bill_code": bill_code,
            "total_amount": cart_state["total_amount"],
            "whatsapp_share_url": whatsapp_share_url,
        },
    )

    clear_cart(session_id)
    return {
        "order": order,
        "inventory_deductions": deductions,
        "whatsapp_message": wa_record,
        "receipt_text": receipt_text,
        "whatsapp_share_url": whatsapp_share_url,
    }
