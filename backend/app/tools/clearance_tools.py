"""Deterministic clearance campaign and stock reservation tools."""

from __future__ import annotations

import uuid
from typing import Any

from app.db.firestore_client import DatabaseClient, get_db, utc_now_iso
from app.guardrails.policy_gateway import PolicyGateway
from app.integrations.whatsapp import WhatsAppClient
from app.tools.billing_tools import build_whatsapp_share_url


def get_past_buyers(
    sku_id: str,
    db: DatabaseClient | None = None,
) -> list[dict[str, Any]]:
    """Return customers who previously purchased sku_id."""
    database = db or get_db()
    customers = database.list_docs("customers")
    return [c for c in customers if sku_id in (c.get("past_skus") or [])]


def _format_regional_offer(
    customer: dict[str, Any],
    batch: dict[str, Any],
    discount_pct: float,
) -> str:
    mrp = float(batch.get("mrp", 0))
    offer_price = round(mrp * (1.0 - discount_pct / 100.0), 0)
    lang = customer.get("preferred_language", "en")
    name = customer.get("name", "Customer")
    product = batch.get("name", batch.get("sku_id", "Item"))

    if lang == "kn":
        return (
            f"ನಮಸ್ಕಾರ {name}! ನಮ್ಮ ಅಂಗಡಿಯಲ್ಲಿ *{product}* ಮೇಲೆ ಇಂದು *{int(discount_pct)}% ರಿಯಾಯಿತಿ* "
            f"(MRP ₹{mrp:.0f} → ₹{offer_price:.0f}). ಬೇಕಿದ್ದರೆ '2 packet side alli ittu bidi' ಎಂದು reply ಮಾಡಿ!"
        )
    if lang == "hi":
        return (
            f"नमस्ते {name}! आपकी पसंदीदा *{product}* पर आज *{int(discount_pct)}% की छूट* है "
            f"(MRP ₹{mrp:.0f} → ₹{offer_price:.0f})। बुक करने के लिए reply करें (जैसे '2 packet rakh do')!"
        )
    return (
        f"Hi {name}! Special *{int(discount_pct)}% off* today on *{product}* "
        f"(MRP ₹{mrp:.0f} → ₹{offer_price:.0f}). Reply 'Keep 2 packets for me' to reserve!"
    )


def send_whatsapp_clearance_offer(
    batch_id: str,
    discount_pct: float,
    approved_by_voice: bool = False,
    agent_name: str = "ExpiryClearanceAgent",
    db: DatabaseClient | None = None,
) -> dict[str, Any]:
    """Broadcast regional WhatsApp clearance offers after Policy Gateway checks."""
    database = db or get_db()
    gateway = PolicyGateway(database)

    batch = database.get_doc("inventory_batches", batch_id)
    if batch is None:
        raise ValueError(f"Batch not found: {batch_id}")

    gateway.evaluate_and_log(
        agent_name,
        "send_whatsapp_clearance_offer",
        {
            "batch_id": batch_id,
            "sku_id": batch["sku_id"],
            "discount_pct": float(discount_pct),
            "approved_by_voice": bool(approved_by_voice),
        },
    )

    buyers = get_past_buyers(batch["sku_id"], database)
    if not buyers:
        buyers = database.list_docs("customers")[:3]

    wa_client = WhatsAppClient(database)
    sent_messages = []
    for buyer in buyers:
        offer_text = _format_regional_offer(buyer, batch, float(discount_pct))
        msg = wa_client.send_text_message(
            to_phone=buyer["phone"],
            message_text=offer_text,
            msg_type="clearance_offer",
            customer_name=buyer.get("name", ""),
            metadata={
                "batch_id": batch_id,
                "sku_id": batch["sku_id"],
                "discount_pct": float(discount_pct),
                "language": buyer.get("preferred_language", "en"),
                "whatsapp_share_url": build_whatsapp_share_url(buyer["phone"], offer_text),
            },
        )
        sent_messages.append(msg)

    campaign_id = f"cmp_{uuid.uuid4().hex[:10]}"
    campaign = {
        "campaign_id": campaign_id,
        "batch_id": batch_id,
        "sku_id": batch["sku_id"],
        "product_name": batch["name"],
        "discount_pct": float(discount_pct),
        "approved_by_voice": bool(approved_by_voice),
        "target_phones": [b["phone"] for b in buyers],
        "status": "sent",
        "created_at": utc_now_iso(),
    }
    database.set_doc("clearance_campaigns", campaign_id, campaign)
    return {"campaign": campaign, "messages_sent": sent_messages}


def reserve_stock(
    sku_id: str,
    qty: int,
    customer_phone: str,
    discount_pct: float = 20.0,
    agent_name: str = "WhatsAppWebhook",
    idempotency_key: str | None = None,
    db: DatabaseClient | None = None,
) -> dict[str, Any]:
    """Reserve stock from an inbound customer WhatsApp reply and log audit trail."""
    database = db or get_db()
    gateway = PolicyGateway(database)

    # Idempotency guard: Meta retries the same webhook payload, so replaying an
    # already-seen idempotency_key must return the original order without re-deducting stock.
    clean_key = (idempotency_key or "").strip()
    if clean_key:
        for existing_order in database.list_docs("orders"):
            if existing_order.get("idempotency_key") == clean_key:
                remaining_total = sum(
                    int(b.get("quantity", 0))
                    for b in database.find_batches_by_sku(sku_id)
                )
                return {
                    "order": existing_order,
                    "inventory": {
                        "sku_id": sku_id,
                        "deducted": 0,
                        "remaining_total": remaining_total,
                        "duplicate": True,
                    },
                    "duplicate": True,
                }

    batches = database.find_batches_by_sku(sku_id)
    if not batches:
        raise ValueError(f"SKU not found in inventory: {sku_id}")

    lead_batch = batches[0]
    mrp = float(lead_batch.get("mrp", 0))
    safe_discount = min(float(discount_pct), float(gateway.settings.MAX_CLEARANCE_DISCOUNT_PCT))
    agreed_price = round(mrp * (1.0 - safe_discount / 100.0), 2)

    gateway.evaluate_and_log(
        agent_name,
        "reserve_stock",
        {
            "sku_id": sku_id,
            "qty": int(qty),
            "customer_phone": customer_phone,
            "agreed_price": agreed_price,
        },
    )

    reservation = database.reserve_stock(
        sku_id=sku_id,
        qty=int(qty),
        customer_phone=customer_phone,
        agreed_price=agreed_price,
        item_name=lead_batch.get("name", sku_id),
        source="whatsapp_clearance",
    )
    if clean_key:
        order = dict(reservation["order"])
        order["idempotency_key"] = clean_key
        database.set_doc("orders", order["order_id"], order)
        reservation["order"] = order
    return reservation
