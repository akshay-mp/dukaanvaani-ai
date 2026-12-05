"""ADK runner.run_live() orchestrator, Vertex AI Live session manager, and Flash-Lite extractors."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import struct
import threading
import time
import uuid
from datetime import date, timedelta
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)

from google import genai
from google.adk.agents import Agent, LiveRequestQueue, RunConfig
from google.adk.agents.run_config import StreamingMode
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from app.config import get_settings
from app.db.firestore_client import get_db
from app.guardrails.model_armor import ModelArmorGuard
from app.guardrails.policy_gateway import PolicyViolationError
from app.tools.billing_tools import (
    InsufficientStockError,
    ProductNotInCatalogError,
    apply_cart_discount,
    build_copilot_cart_hint,
    build_stock_alert_event,
    finalize_bill_and_send_whatsapp,
    get_cart,
    remove_cart_item,
    upsert_cart_item,
)
from app.tools.clearance_tools import (
    get_past_buyers,
    reserve_stock,
    send_whatsapp_clearance_offer,
)
from app.tools.inventory_tools import (
    _normalize_tokens,
    get_catalog_summary,
    get_expiring_batches,
    get_stock_recommendations,
    search_inventory,
    update_sku_stock,
    upsert_sku_batch,
)


EventBroadcaster = Callable[[dict[str, Any]], Awaitable[None]]


def _ensure_vertex_env() -> None:
    settings = get_settings()
    if settings.GOOGLE_GENAI_USE_VERTEXAI:
        os.environ["GOOGLE_GENAI_USE_VERTEXAI"] = "TRUE"
        os.environ["GOOGLE_CLOUD_PROJECT"] = settings.GOOGLE_CLOUD_PROJECT
        os.environ["GOOGLE_CLOUD_LOCATION"] = settings.GOOGLE_CLOUD_LOCATION


class LiveSessionSlotTracker:
    """Enforces MAX_CONCURRENT_LIVE_SESSIONS to protect $100 GCP credits."""

    def __init__(self, max_sessions: int) -> None:
        self.max_sessions = max_sessions
        self._lock = threading.Lock()
        self._active: set[str] = set()

    def acquire(self, session_id: str) -> bool:
        with self._lock:
            if session_id in self._active:
                return True
            if len(self._active) >= self.max_sessions:
                return False
            self._active.add(session_id)
            return True

    def release(self, session_id: str) -> None:
        with self._lock:
            self._active.discard(session_id)

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._active)


_slot_tracker = LiveSessionSlotTracker(get_settings().MAX_CONCURRENT_LIVE_SESSIONS)


_BILLING_WAKE_RE = re.compile(
    r"(?:gemini|geminy|jemini|jamini|ಜೆಮಿನಿ|ಜಮಿನಿ|जेमिनी|जमिनी)",
    re.IGNORECASE,
)
_BILLING_ACTION_RE = re.compile(
    r"(?:bill\w*|ಬಿಲ್\w*|बिल\w*|madu|maadu|madi|maadi|ಮಾಡು|ಮಾಡಿ|karo|banao|bhej)",
    re.IGNORECASE,
)


def is_billing_wake_phrase(text: str) -> bool:
    """Return True only when the speaker uses the explicit Gemini billing wake keyword."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    return bool(_BILLING_WAKE_RE.search(cleaned) and _BILLING_ACTION_RE.search(cleaned))


def build_orchestrator_agent(
    session_id: str,
    emit_sync: Callable[[dict[str, Any]], None],
    billing_gate: dict[str, float] | None = None,
) -> Agent:
    """Build the single root ADK Agent strictly grounded in saved store inventory."""
    settings = get_settings()

    catalog = get_catalog_summary()
    if catalog:
        catalog_lines = "\n".join(
            f"- {c['sku_id']} | {c['name']} ({c['category']}) | MRP ₹{c['mrp']:.0f} | stock: {c['available_stock']}"
            for c in catalog[:50]
        )
    else:
        catalog_lines = "(No products stocked yet — tell retailer to stock products in Catalog first.)"

    recs = get_stock_recommendations(limit=6)
    if recs:
        rec_lines = "\n".join(
            (
                f"- {r['sku_id']} | {r['name']} | EXPIRING ({r['days_remaining']}d left)"
                if r.get("alert_type") == "expiring"
                else f"- {r['sku_id']} | {r['name']} | OLD_STOCK ({r.get('days_in_stock', 0)}d on shelf, {r['quantity']} unsold)"
            )
            + f" | MRP ₹{r['mrp']:.0f} → Offer ₹{r['recommended_price']:.0f} ({int(r['suggested_discount_pct'])}% off) | batch: {r['batch_id']}"
            for r in recs
        )
    else:
        rec_lines = "(No expiring or old/slow-moving stock currently flagged.)"

    def tool_search_inventory(query: str) -> dict[str, Any]:
        """Look up saved products in store inventory and flash MRP, safe floor, and stock on the retailer screen."""
        matches = search_inventory(query, limit=5, include_out_of_stock=True)
        max_cap = float(settings.MAX_CLEARANCE_DISCOUNT_PCT)
        enriched = [
            {
                "sku_id": m["sku_id"],
                "name": m["name"],
                "mrp": float(m["mrp"]),
                "min_price": round(float(m["mrp"]) * (1.0 - max_cap / 100.0), 0),
                "available_stock": int(m["available_stock"]),
                "expiry_date": m.get("expiry_date", ""),
            }
            for m in matches[:3]
        ]
        if enriched:
            emit_sync({"type": "price_lookup", "query": query, "items": enriched})
            top = enriched[0]
            stock_txt = (
                "OUT OF STOCK (0 left)"
                if top["available_stock"] <= 0
                else f"{top['available_stock']} in stock"
            )
            emit_sync(
                {
                    "type": "copilot_hint",
                    "kind": "stock" if top["available_stock"] <= 0 else "bill",
                    "text": f"Price check → {top['name']}: MRP ₹{top['mrp']:.0f} (floor ₹{top['min_price']:.0f}) • {stock_txt}",
                }
            )
            if top["available_stock"] <= 0:
                emit_sync(
                    {
                        "type": "stock_alert",
                        "severity": "out_of_stock",
                        "sku_id": top["sku_id"],
                        "name": top["name"],
                        "requested_qty": 1,
                        "available_stock": 0,
                        "message": f"{top['name']} is OUT OF STOCK (0 left). MRP was ₹{top['mrp']:.0f}.",
                    }
                )
        elif any(ch.isascii() and ch.isalnum() for ch in query):
            emit_sync({"type": "price_lookup", "query": query, "items": []})
            msg_text = f"'{query}' is NOT available in store catalog."
            emit_sync(
                {
                    "type": "stock_alert",
                    "severity": "out_of_stock",
                    "sku_id": "",
                    "name": query,
                    "requested_qty": 1,
                    "available_stock": 0,
                    "message": msg_text,
                }
            )
            emit_sync({"type": "copilot_hint", "kind": "stock", "text": msg_text})
        return {"query": query, "matches": matches, "count": len(matches)}

    def tool_upsert_cart_item(
        sku_id_or_name: str,
        qty: int,
        agreed_price: float,
        replace_sku: str = "",
    ) -> dict[str, Any]:
        """Add, update, or swap a SAVED catalog product in the live cart. Rejects unstocked items."""
        try:
            cart = upsert_cart_item(
                sku_id_or_name=sku_id_or_name,
                qty=qty,
                agreed_price=agreed_price,
                session_id=session_id,
                replace_sku=replace_sku or None,
                agent_name="CounterListenerAgent",
            )
            emit_sync({"type": "cart_updated", "cart": cart})
            emit_sync(build_copilot_cart_hint(cart, prefix="Cart updated"))
            matched_item = next(
                (i for i in cart.get("items", []) if i.get("sku_id") == sku_id_or_name or sku_id_or_name.lower() in i.get("name", "").lower()),
                None,
            )
            if matched_item:
                max_cap = float(settings.MAX_CLEARANCE_DISCOUNT_PCT)
                item_mrp = float(matched_item.get("mrp") or matched_item["agreed_price"])
                emit_sync(
                    {
                        "type": "price_lookup",
                        "query": matched_item["name"],
                        "items": [
                            {
                                "sku_id": matched_item["sku_id"],
                                "name": matched_item["name"],
                                "mrp": item_mrp,
                                "min_price": round(item_mrp * (1.0 - max_cap / 100.0), 0),
                                "available_stock": int(matched_item.get("available_stock", 0)),
                                "expiry_date": "",
                            }
                        ],
                    }
                )
                emit_sync(
                    {
                        "type": "transcript_delta",
                        "speaker": "system",
                        "text": f"Extracted → {matched_item['name']} × {matched_item['qty']} @ ₹{matched_item['agreed_price']:.0f}",
                        "is_partial": False,
                    }
                )
            return cart
        except ProductNotInCatalogError as exc:
            suggestions = [s["name"] for s in exc.suggestions[:3]]
            sugg_text = f" Closest saved: {', '.join(suggestions)}." if suggestions else ""
            msg_text = f"'{exc.query}' is NOT available in store catalog.{sugg_text}"
            emit_sync(
                {
                    "type": "catalog_miss",
                    "query": exc.query,
                    "reason": str(exc),
                    "suggestions": suggestions,
                }
            )
            emit_sync(
                {
                    "type": "stock_alert",
                    "severity": "out_of_stock",
                    "sku_id": "",
                    "name": exc.query,
                    "requested_qty": int(qty),
                    "available_stock": 0,
                    "message": msg_text,
                }
            )
            emit_sync(
                {
                    "type": "copilot_hint",
                    "kind": "stock",
                    "text": msg_text,
                }
            )
            return {
                "error": str(exc),
                "not_found": True,
                "suggestions": [
                    {"sku_id": s["sku_id"], "name": s["name"], "mrp": s["mrp"], "stock": s["available_stock"]}
                    for s in exc.suggestions[:5]
                ],
            }
        except InsufficientStockError as exc:
            alert = build_stock_alert_event(exc)
            emit_sync(alert)
            emit_sync({"type": "copilot_hint", "kind": "stock", "text": alert["message"]})
            emit_sync({"type": "policy_blocked", "reason": str(exc)})
            return {
                "error": str(exc),
                "insufficient_stock": True,
                "out_of_stock": exc.available_stock <= 0,
                "available_stock": exc.available_stock,
            }
        except PolicyViolationError as exc:
            emit_sync({"type": "policy_blocked", "reason": str(exc)})
            return {"error": str(exc), "policy_status": "BLOCKED"}

    def tool_remove_cart_item(sku_id_or_name: str) -> dict[str, Any]:
        """Remove an item from the live counter cart."""
        cart = remove_cart_item(
            sku_id_or_name=sku_id_or_name,
            session_id=session_id,
            agent_name="CounterListenerAgent",
        )
        emit_sync({"type": "cart_updated", "cart": cart})
        return cart

    def tool_apply_cart_discount(
        discount_amount: float = 0.0,
        discount_pct: float = 0.0,
        negotiated_total: float = 0.0,
    ) -> dict[str, Any]:
        """Capture a negotiated overall bill discount or agreed final total (capped at 25% of MRP)."""
        try:
            cart = apply_cart_discount(
                session_id=session_id,
                discount_amount=discount_amount if discount_amount > 0 else None,
                discount_pct=discount_pct if discount_pct > 0 else None,
                negotiated_total=negotiated_total if negotiated_total > 0 else None,
                agent_name="CounterListenerAgent",
            )
            emit_sync({"type": "cart_updated", "cart": cart})
            emit_sync(build_copilot_cart_hint(cart, prefix="Negotiated bill"))
            emit_sync(
                {
                    "type": "transcript_delta",
                    "speaker": "system",
                    "text": f"Negotiated Discount → -₹{cart['discount_amount']:.0f} • Final Total ₹{cart['total_amount']:.0f}",
                    "is_partial": False,
                }
            )
            return cart
        except (PolicyViolationError, ValueError) as exc:
            emit_sync({"type": "policy_blocked", "reason": str(exc)})
            return {"error": str(exc), "policy_status": "BLOCKED"}

    def tool_update_stock(sku_id_or_name: str, new_quantity: int) -> dict[str, Any]:
        """Correct the saved inventory stock count for an existing catalog SKU when the retailer asks."""
        try:
            res = update_sku_stock(
                sku_id_or_name=sku_id_or_name,
                new_quantity=new_quantity,
                agent_name="CounterListenerAgent",
            )
            emit_sync({"type": "inventory_updated", "batch": res["batch"]})
            emit_sync({"type": "cart_updated", "cart": get_cart(session_id)})
            return res
        except Exception as exc:
            return {"error": str(exc)}

    def tool_finalize_bill(
        customer_phone: str = "+919845000001",
        customer_name: str = "Ravi K.",
        verified_by_retailer: bool = False,
    ) -> dict[str, Any]:
        """Deduct saved stock and generate a shareable WhatsApp bill ONLY after the 'Gemini ... bill' wake keyword."""
        if billing_gate is not None and time.monotonic() > billing_gate.get("armed_until", 0.0):
            return {
                "status": "listening",
                "reason": "Billing wake keyword ('Gemini do the billing' / 'Gemini bill madu') not spoken yet. Keep listening.",
            }
        if not get_cart(session_id).get("items"):
            return {"status": "listening", "reason": "Cart is empty or already billed."}
        try:
            res = finalize_bill_and_send_whatsapp(
                customer_phone=customer_phone,
                customer_name=customer_name,
                session_id=session_id,
                verified_by_retailer=verified_by_retailer,
                agent_name="CounterListenerAgent",
            )
            if billing_gate is not None:
                billing_gate["armed_until"] = 0.0
            emit_sync({"type": "cart_updated", "cart": get_cart(session_id)})
            emit_sync({"type": "whatsapp_sent", "message": res["whatsapp_message"]})
            emit_sync(
                {
                    "type": "bill_generated",
                    "order": res["order"],
                    "receipt_text": res["receipt_text"],
                    "whatsapp_share_url": res["whatsapp_share_url"],
                }
            )
            emit_sync({"type": "inventory_updated"})
            emit_sync(
                {
                    "type": "copilot_hint",
                    "kind": "bill",
                    "text": f"Wake keyword heard → Bill #{res['order']['bill_code']} generated (₹{res['order']['total_amount']:.0f}).",
                }
            )
            return {
                "status": "billed",
                "order_id": res["order"]["order_id"],
                "total": res["order"]["total_amount"],
                "whatsapp_share_url": res["whatsapp_share_url"],
            }
        except Exception as exc:
            emit_sync({"type": "policy_blocked", "reason": str(exc)})
            return {"error": str(exc)}

    def tool_get_expiring_batches() -> list[dict[str, Any]]:
        """List inventory batches triggering variable category & shelf-life % expiry rules."""
        alerts = get_expiring_batches()
        emit_sync({"type": "expiry_alert", "alerts": alerts})
        return alerts

    def tool_get_stock_recommendations(customer_phone: str = "") -> dict[str, Any]:
        """Check Firestore for expiring & old/slow-moving stock to recommend to the customer or retailer."""
        cart_skus = [item["sku_id"] for item in get_cart(session_id).get("items", [])]
        recs_list = get_stock_recommendations(
            cart_sku_ids=cart_skus,
            customer_phone=customer_phone or None,
            limit=6,
        )
        emit_sync({"type": "recommendations_updated", "recommendations": recs_list})
        return {"recommendations": recs_list, "count": len(recs_list)}

    def tool_send_clearance_offer(
        batch_id: str,
        discount_pct: float,
        approved_by_voice: bool = True,
    ) -> dict[str, Any]:
        """Send regional WhatsApp clearance offers to past buyers (max 25% discount cap)."""
        try:
            res = send_whatsapp_clearance_offer(
                batch_id=batch_id,
                discount_pct=discount_pct,
                approved_by_voice=approved_by_voice,
                agent_name="ExpiryClearanceAgent",
            )
            for msg in res["messages_sent"]:
                emit_sync({"type": "whatsapp_sent", "message": msg})
            emit_sync({"type": "clearance_sent", "campaign": res["campaign"]})
            return {"status": "sent", "campaign": res["campaign"], "count": len(res["messages_sent"])}
        except PolicyViolationError as exc:
            emit_sync({"type": "policy_blocked", "reason": str(exc)})
            return {"error": str(exc), "policy_status": "BLOCKED"}

    return Agent(
        name="DukaanVaaniOrchestrator",
        model=settings.VERTEX_LIVE_MODEL,
        description="Ambient retail store voice co-pilot strictly grounded in saved store inventory.",
        instruction=(
            "You are DukaanVaani AI, a 100% SILENT real-time tool-calling listener at an Indian retail counter.\n"
            "SAVED STORE CATALOG (ONLY THESE PRODUCTS EXIST IN STORAGE):\n"
            f"{catalog_lines}\n\n"
            "EXPIRING & OLD STOCK TO RECOMMEND TODAY (FROM DATABASE):\n"
            f"{rec_lines}\n\n"
            "MANDATORY SILENT TOOL-CALLING RULES (READ CAREFULLY):\n"
            "- The retailer CANNOT hear you. NEVER speak to the customer or retailer. Your ONLY way to update the bill or warn the retailer screen is by calling tools.\n"
            "- INSTANT PRICE & STOCK LOOKUP: Whenever a customer asks a product's price, rate, or availability (e.g. 'how much is ghee?', 'ತುಪ್ಪ ಎಷ್ಟು?', 'kitna hai?', 'do you have sugar?', 'coconut rate?'), IMMEDIATELY call `tool_search_inventory(query=...)` so the product's exact MRP, safe minimum price, and live stock count appear on the retailer's screen at once.\n"
            "- For EVERY product the customer or shopkeeper asks to buy/add — IMMEDIATELY call `tool_upsert_cart_item(sku_id_or_name=..., qty=..., agreed_price=...)`.\n"
            "- CRITICAL: EVEN IF a requested item has `stock: 0` (e.g. Sunflower Oil) OR is NOT in SAVED STORE CATALOG at all (e.g. Sugar / 'ಶುಗರ್' / 'ಸಕ್ಕರೆ'), call `tool_upsert_cart_item` ONCE for that item so the backend triggers the red OUT OF STOCK / NOT AVAILABLE alert on the retailer's screen. Do NOT re-call it when the shopkeeper merely confirms 'illa / nahi / out of stock'.\n"
            "- Handle Kannada, Hindi, Tamil, Telugu, and noisy ASR phonetic variants aggressively:\n"
            "  • 'ಗೋಧಿ' / 'ಗೋಧಿ ಹಿಟ್ಟು' / 'ಗೋಧಿ ಇಟ್ಟು' / 'ಆಟಾ' / 'wheat flour' -> `sku_aashirvaad_atta`\n"
            "  • 'ಸನ್ ಫ್ಲವರ್ ಆಯಿಲ್' / 'ಸನ್ ಫ್ಲೂರ್ ಆಯಿಲ್' / 'ಎಣ್ಣೆ' / 'sunflower oil' -> `sku_sunflower_oil`\n"
            "  • 'ಶುಗರ್' / 'ಸಕ್ಕರೆ' / 'ಚೀನಿ' / 'sugar' -> 'Sugar'\n"
            "  • 'ತೆಂಗಿನಕಾಯಿ' / 'ನಾರಿಯಲ್' / 'coconut' -> matching coconut SKU from catalog\n"
            "  • 'ತೂರ್ ದಾಲ್' / 'ತೊಗರಿ ಬೇಳೆ' -> `sku_toor_dal`\n"
            "  • 'ಅಕ್ಕಿ' / 'ಬಾಸ್ಮತಿ' -> `sku_basmati_rice`\n"
            "  • 'ತುಪ್ಪ' / 'ನಂದಿನಿ ತುಪ್ಪ' -> `sku_nandini_ghee`\n"
            "  • 'ಮೊಸರು' / 'curd' -> `sku_nandini_curd`\n"
            "  • 'ಬೆಲ್ಲ' / 'jaggery' -> `sku_organic_jaggery`\n"
            "  • 'ಬನ್' / 'ಮಸಾಲಾ ಬನ್' -> `sku_masala_buns`\n"
            "- Always pass the exact `sku_id` from SAVED STORE CATALOG when a match exists; use the catalog MRP as `agreed_price` unless a different price is spoken. Default `qty` to 1 if unspecified.\n"
            "- PACK-SIZE vs QUANTITY RULE (CRITICAL): Many catalog SKUs ALREADY include pack weight/volume in their name — e.g. `Aashirvaad Whole Wheat Atta (5kg)`, `Basmati Rice (2kg)`, `Nandini Pure Ghee (500ml)`, `Sunflower Oil (1L)`, `Fresh Masala Buns (4-pack)`. If the customer asks for '5 kg atta' / 'ಗೋಧಿ ಹಿಟ್ಟು 5 kg', that means `qty=1` pack of the 5kg bag (NOT `qty=5`!). Likewise '2 kg rice' = `qty=1` of `Basmati Rice (2kg)`, '1L oil' = `qty=1` of `Sunflower Oil (1L)`, '500ml ghee' = `qty=1` of `Nandini Pure Ghee (500ml)`. Only pass `qty > 1` when they ask for multiple packs (e.g. '10 kg atta' -> `qty=2`, 'two packs' -> `qty=2`).\n"
            "- LIVE PRICE UPDATES: If the retailer or customer states or revises a specific item's price (e.g. 'coconut is 45 rupees', 'ತೆಂಗಿನಕಾಯಿ 45 ರೂಪಾಯಿ', 'make coconut 45'), IMMEDIATELY call `tool_upsert_cart_item(sku_id_or_name=..., qty=..., agreed_price=45)` to update that item's price in the cart.\n"
            "- LIVE BARGAINING & DISCOUNTS: If the customer and retailer negotiate a discount or final total (e.g. '10 rupees off', 'give 20 rupees discount', '20 ರೂಪಾಯಿ ಕಮ್ಮಿ ಮಾಡಿ', '20 rupees ok', '10% off', 'make it ₹280'), IMMEDIATELY call `tool_apply_cart_discount(discount_amount=..., discount_pct=..., negotiated_total=...)`. If bargaining moves from ₹10 to ₹20 off, call `tool_apply_cart_discount(discount_amount=20)` again to update it.\n"
            "- If the retailer corrects a product, quantity, or stock count, call `tool_upsert_cart_item`, `tool_remove_cart_item`, or `tool_update_stock`.\n"
            "- BILLING WAKE KEYWORD (STRICT): NEVER call `tool_finalize_bill` during normal conversation or bargaining! ONLY call `tool_finalize_bill(verified_by_retailer=True)` when the retailer speaks the exact wake phrase: 'Gemini do the billing', 'Gemini bill madu', 'ಜೆಮಿನಿ ಬಿಲ್ ಮಾಡು', 'ಜೆಮಿನಿ ಬಿಲ್ ಮಾಡಿ', or 'जेमिनी बिल करो'. Otherwise keep listening silently.\n"
            "- For expiry clearance, ONLY call `tool_send_clearance_offer` (<=25% discount) after explicit spoken approval.\n"
            "- Keep your text/audio output empty after calling tools."
        ),
        tools=[
            tool_search_inventory,
            tool_upsert_cart_item,
            tool_remove_cart_item,
            tool_apply_cart_discount,
            tool_update_stock,
            tool_finalize_bill,
            tool_get_expiring_batches,
            tool_get_stock_recommendations,
            tool_send_clearance_offer,
        ],
    )


async def run_adk_live_session(
    websocket: Any,
    session_id: str,
    broadcast: EventBroadcaster,
    language: str = "kn",
) -> None:
    """Manage a bidirectional WebSocket session with ADK runner.run_live() + fallback."""
    settings = get_settings()
    if not _slot_tracker.acquire(session_id):
        await websocket.send_json(
            {
                "type": "session_status",
                "status": "rejected",
                "reason": (
                    f"Max concurrent live sessions ({settings.MAX_CONCURRENT_LIVE_SESSIONS}) "
                    "reached to protect GCP credits."
                ),
            }
        )
        await websocket.close(code=1008)
        return

    _ensure_vertex_env()
    loop = asyncio.get_running_loop()

    def emit_sync(event: dict[str, Any]) -> None:
        asyncio.run_coroutine_threadsafe(broadcast(event), loop)

    guard = ModelArmorGuard()
    live_queue = LiveRequestQueue()
    session_service = InMemorySessionService()
    session_started_at = time.monotonic()
    billing_gate: dict[str, float] = {"armed_until": 0.0}
    tx_buffer: list[str] = []

    async def _trigger_wake_billing(utterance: str) -> None:
        """Deterministically finalize the live cart when the explicit Gemini billing wake keyword is heard."""
        billing_gate["armed_until"] = time.monotonic() + 15.0
        cart_now = get_cart(session_id)
        if not cart_now.get("items"):
            await broadcast(
                {
                    "type": "copilot_hint",
                    "kind": "bill",
                    "text": "Billing wake keyword heard, but cart is empty — keep listening.",
                }
            )
            return
        try:
            res = finalize_bill_and_send_whatsapp(
                session_id=session_id,
                verified_by_retailer=True,
                agent_name="CounterListenerAgent",
            )
            billing_gate["armed_until"] = 0.0
            await broadcast({"type": "cart_updated", "cart": get_cart(session_id)})
            await broadcast({"type": "whatsapp_sent", "message": res["whatsapp_message"]})
            await broadcast(
                {
                    "type": "bill_generated",
                    "order": res["order"],
                    "receipt_text": res["receipt_text"],
                    "whatsapp_share_url": res["whatsapp_share_url"],
                }
            )
            await broadcast({"type": "inventory_updated"})
            await broadcast(
                {
                    "type": "copilot_hint",
                    "kind": "bill",
                    "text": f"Wake keyword heard → Bill #{res['order']['bill_code']} generated (₹{res['order']['total_amount']:.0f}).",
                }
            )
        except Exception as exc:
            await broadcast({"type": "policy_blocked", "reason": str(exc)})

    async def _send_ws(payload: dict[str, Any]) -> None:
        try:
            await websocket.send_json(payload)
        except Exception:
            pass

    async def _run_model_stream(model_name: str, is_reconnect: bool = False) -> float:
        """Run one Vertex ADK live stream attempt and return how many seconds it stayed alive."""
        attempt_started = time.monotonic()
        agent = build_orchestrator_agent(session_id, emit_sync, billing_gate=billing_gate)
        agent.model = model_name
        runner = Runner(
            app_name="dukaanvaani_ai",
            agent=agent,
            session_service=session_service,
        )
        adk_session_id = f"{session_id}_{uuid.uuid4().hex[:8]}"
        adk_session = await session_service.create_session(
            app_name="dukaanvaani_ai",
            user_id="retailer",
            session_id=adk_session_id,
        )
        lang_map = {
            "kn": ["kn-IN", "en-IN"],
            "hi": ["hi-IN", "en-IN"],
            "en": ["en-IN"],
        }
        language_codes = lang_map.get((language or "kn").lower(), ["kn-IN", "en-IN"])
        catalog_vocab = [c["name"] for c in get_catalog_summary()[:30]]
        custom_vocab = list(
            dict.fromkeys(
                [
                    "ತೆಂಗಿನಕಾಯಿ",
                    "ಗೋಧಿ ಹಿಟ್ಟು",
                    "ನಂದಿನಿ ತುಪ್ಪ",
                    "ಮಸಾಲಾ ಬನ್",
                    "ಸಕ್ಕರೆ",
                    "ಶುಗರ್",
                    "ಸನ್ ಫ್ಲವರ್ ಆಯಿಲ್",
                    "ತೊಗರಿ ಬೇಳೆ",
                    "ಬಾಸ್ಮತಿ ಅಕ್ಕಿ",
                    "ಮೊಸರು",
                    "ಬೆಲ್ಲ",
                    "ಜೆಮಿನಿ ಬಿಲ್ ಮಾಡು",
                    "ಜೆಮಿನಿ ಬಿಲ್ ಮಾಡಿ",
                    "Gemini bill madu",
                    "Gemini do the billing",
                    "Coconut",
                    "Sugar",
                    *catalog_vocab,
                ]
            )
        )
        run_config = RunConfig(
            streaming_mode=StreamingMode.BIDI,
            response_modalities=[types.Modality.AUDIO],
            input_audio_transcription=types.AudioTranscriptionConfig(
                language_codes=language_codes,
                custom_vocabulary=custom_vocab,
            ),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            context_window_compression=types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow()
            ),
        )
        if not is_reconnect:
            await _send_ws(
                {
                    "type": "session_status",
                    "status": "connected",
                    "model": model_name,
                    "max_seconds": settings.MAX_LIVE_SESSION_SECONDS,
                }
            )

        async for event in runner.run_live(
            user_id="retailer",
            session_id=adk_session.id,
            live_request_queue=live_queue,
            run_config=run_config,
        ):
            if time.monotonic() - session_started_at >= settings.MAX_LIVE_SESSION_SECONDS:
                await _send_ws(
                    {
                        "type": "session_status",
                        "status": "timeout_paused",
                        "reason": "5-minute credit-saver cap reached. Click Resume to continue.",
                    }
                )
                break

            if getattr(event, "interrupted", False):
                await _send_ws({"type": "interrupted"})

            # Passive Counter <-> Customer listener mode: do NOT forward assistant audio or assistant
            # speech to the counter speaker. Only forward Counter/Customer input transcription and
            # deterministic tool/cart updates.
            in_tx = getattr(event, "input_transcription", None)
            if in_tx and getattr(in_tx, "text", None):
                in_finished = bool(getattr(in_tx, "finished", True))
                tx_buffer.append(in_tx.text)
                if in_finished:
                    full_text = "".join(tx_buffer).strip()
                    tx_buffer.clear()
                    screen = guard.screen_text(full_text, source="live_audio_input")
                    if not screen.allowed:
                        await _send_ws({"type": "policy_blocked", "reason": screen.reason})
                        continue
                    if is_billing_wake_phrase(full_text):
                        await _trigger_wake_billing(full_text)
                await _send_ws(
                    {
                        "type": "transcript_delta",
                        "speaker": "counter",
                        "text": in_tx.text,
                        "is_partial": not in_finished,
                    }
                )
        return time.monotonic() - attempt_started

    async def _pump_client_messages() -> None:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            msg_type = msg.get("type")

            if msg_type == "audio_chunk":
                pcm_bytes = base64.b64decode(msg["data"])
                live_queue.send_realtime(
                    types.Blob(data=pcm_bytes, mime_type="audio/pcm;rate=16000")
                )
            elif msg_type == "image_frame":
                jpeg_bytes = base64.b64decode(msg["data"])
                live_queue.send_realtime(
                    types.Blob(data=jpeg_bytes, mime_type="image/jpeg")
                )
            elif msg_type == "audio_end":
                live_queue.send_activity_end()
            elif msg_type == "text_turn":
                text = str(msg.get("text", "")).strip()
                screen = guard.screen_text(text, source="live_text_input")
                if not screen.allowed:
                    await _send_ws({"type": "policy_blocked", "reason": screen.reason})
                    continue
                await _send_ws(
                    {"type": "transcript_delta", "speaker": "counter", "text": text}
                )
                if is_billing_wake_phrase(text):
                    await _trigger_wake_billing(text)
                    continue
                live_queue.send_content(
                    types.Content(role="user", parts=[types.Part(text=text)])
                )
            elif msg_type == "close":
                break

    async def _run_live_with_fallback() -> None:
        current_model = settings.VERTEX_LIVE_MODEL
        reconnects = 0
        max_reconnects = 5
        while time.monotonic() - session_started_at < settings.MAX_LIVE_SESSION_SECONDS:
            attempt_started = time.monotonic()
            try:
                elapsed = await _run_model_stream(current_model, is_reconnect=reconnects > 0)
                if time.monotonic() - session_started_at >= settings.MAX_LIVE_SESSION_SECONDS:
                    break
                # Upstream closed cleanly mid-conversation -> seamlessly resume without dropping mic
                reconnects += 1
                if reconnects > max_reconnects:
                    break
                logger.warning(
                    "Live model %s stream ended after %.1fs; reconnecting (%d/%d).",
                    current_model,
                    elapsed,
                    reconnects,
                    max_reconnects,
                )
                await asyncio.sleep(0.4)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                lived = time.monotonic() - attempt_started
                logger.warning(
                    "Live model %s failed after %.1fs: %s: %s",
                    current_model,
                    lived,
                    type(exc).__name__,
                    exc,
                )
                reconnects += 1
                if reconnects > max_reconnects:
                    await _send_ws(
                        {
                            "type": "session_status",
                            "status": "offline_demo_ready",
                            "reason": f"Live Vertex socket interrupted ({type(exc).__name__}); click Start Mic to resume.",
                        }
                    )
                    break
                # If primary model failed quickly on connect, switch to fallback model;
                # if it dropped after running for a while, reconnect the same primary model seamlessly.
                if current_model == settings.VERTEX_LIVE_MODEL and lived < 5.0:
                    current_model = settings.VERTEX_LIVE_FALLBACK_MODEL
                    await _send_ws(
                        {
                            "type": "session_status",
                            "status": "fallback",
                            "model": current_model,
                            "reason": f"Switching to {current_model} ({type(exc).__name__}).",
                        }
                    )
                await asyncio.sleep(0.5)

    try:
        client_task = asyncio.create_task(_pump_client_messages())
        model_task = asyncio.create_task(_run_live_with_fallback())
        done, pending = await asyncio.wait(
            {client_task, model_task},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        for task in done:
            _ = task.exception() if not task.cancelled() else None
    except Exception:
        pass
    finally:
        live_queue.close()
        _slot_tracker.release(session_id)


def _deterministic_intake_fallback(note_text: str) -> dict[str, Any]:
    text = note_text.strip()
    lower = text.lower()
    mrp_match = re.search(r"(?:mrp|rs\.?|₹)\s*(\d+(?:\.\d+)?)", lower)
    qty_match = re.search(
        r"(\d+)\s+(?:pcs|pieces|packs|packets|units|boxes|kg|bottles|nos|numbers)\b",
        lower,
    ) or re.search(r"\b(?:stock|qty|quantity)\s*[:=]?\s*(\d+)\b", lower)
    days_match = re.search(r"(?:exp(?:iry)?\s*(?:in)?\s*|in\s+)(\d+)\s*(day|days|month|months)", lower)

    mrp = float(mrp_match.group(1)) if mrp_match else 85.0
    qty = int(qty_match.group(1)) if qty_match else 20

    days_offset = 12
    if days_match:
        val = int(days_match.group(1))
        days_offset = val * 30 if "month" in days_match.group(2) else val

    category = "packaged_grocery"
    if any(k in lower for k in ("bun", "bread", "milk", "curd", "paneer", "cake", "dairy")):
        category = "bakery_dairy"
    elif any(k in lower for k in ("cookie", "biscuit", "snack", "chips", "mixture")):
        category = "short_life_food"
    elif any(k in lower for k in ("plastic", "bucket", "basket", "tub", "container", "crate", "storage box")):
        category = "plastic_product"
    elif any(k in lower for k in ("soap", "tea", "cereal", "shampoo", "oil")):
        category = "long_life_fmcg"

    name = text.split(",")[0].strip()[:48] or "Vendor Non-Barcoded Item"
    expiry_date = (date.today() + timedelta(days=days_offset)).isoformat()
    return {
        "name": name,
        "category": category,
        "mrp": mrp,
        "quantity": qty,
        "expiry_date": expiry_date,
    }


def classify_product_photo(
    filename: str = "product.jpg",
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
) -> dict[str, Any]:
    """Classify and label a product photo using Gemini 2.5 Flash-Lite for bulk catalog creation."""
    stem = (filename.rsplit(".", 1)[0] or "Retail Product").replace("_", " ").replace("-", " ").strip()
    clean_name = stem.title()[:48] or "Retail Product"
    lower = clean_name.lower()
    category = "packaged_grocery"
    if any(k in lower for k in ("bun", "bread", "milk", "curd", "paneer", "cake", "dairy", "ghee")):
        category = "bakery_dairy"
    elif any(k in lower for k in ("cookie", "biscuit", "snack", "chips", "mixture")):
        category = "short_life_food"
    elif any(k in lower for k in ("plastic", "bucket", "basket", "tub", "container", "crate", "storage box")):
        category = "plastic_product"
    elif any(k in lower for k in ("soap", "tea", "cereal", "shampoo", "oil")):
        category = "long_life_fmcg"

    fallback = {
        "name": clean_name,
        "category": category,
        "description": f"{clean_name} — ready for stock count & MRP confirmation.",
        "suggested_mrp": 100.0,
    }
    settings = get_settings()
    if settings.USE_MOCK_DB or not image_bytes:
        return fallback

    try:
        _ensure_vertex_env()
        client = genai.Client(
            vertexai=True,
            project=settings.GOOGLE_CLOUD_PROJECT,
            location=settings.VERTEX_FAST_LOCATION,
        )
        prompt = (
            "You are cataloging an Indian kirana/general store product from a photo. "
            "Classify and label it cleanly. Return ONLY valid JSON with keys: "
            "name (concise product name with size if visible), "
            "category (strictly one of: bakery_dairy, short_life_food, packaged_grocery, long_life_fmcg, plastic_product — "
            "use plastic_product for any plastic household item, container, storage box, bucket, basket, tub, or bottle), "
            "description (short 1-line product description), "
            "suggested_mrp (numeric Indian Rupee MRP price without currency symbol, e.g. 60)."
        )
        resp = client.models.generate_content(
            model=settings.VERTEX_FAST_MODEL,
            contents=[
                types.Part(text=prompt),
                types.Part.from_bytes(data=image_bytes, mime_type=image_mime),
            ],
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        parsed = json.loads(resp.text or "{}")
        if all(k in parsed for k in ("name", "category", "description")):
            raw_mrp = str(parsed.get("suggested_mrp", "100"))
            mrp_num = re.search(r"\d+(?:\.\d+)?", raw_mrp)
            parsed["suggested_mrp"] = float(mrp_num.group(0)) if mrp_num else 100.0
            allowed_cats = (
                "bakery_dairy",
                "short_life_food",
                "packaged_grocery",
                "long_life_fmcg",
                "plastic_product",
            )
            if parsed["category"] not in allowed_cats:
                parsed["category"] = "long_life_fmcg"
            name_lower = str(parsed["name"]).lower()
            if "plastic" in name_lower or any(k in name_lower for k in ("storage box", "bucket", "basket", "tub", "crate")):
                parsed["category"] = "plastic_product"
            return parsed
    except Exception:
        pass
    return fallback


def analyze_product_photo(
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
) -> dict[str, Any]:
    """Identify product from camera frame and generate a spoken question for MRP, qty, and expiry."""
    fallback = {
        "name": "Fresh Store Product",
        "category": "packaged_grocery",
        "question_text": (
            "I see your product photo. Please tell me the product name, MRP price, "
            "pack quantity, and expiry date."
        ),
    }
    settings = get_settings()
    if settings.USE_MOCK_DB or not image_bytes:
        return fallback

    try:
        _ensure_vertex_env()
        client = genai.Client(
            vertexai=True,
            project=settings.GOOGLE_CLOUD_PROJECT,
            location=settings.VERTEX_FAST_LOCATION,
        )
        prompt = (
            "Identify this Indian retail product from the photo. Return ONLY JSON with keys: "
            "name (short product name), category (one of bakery_dairy, short_life_food, "
            "packaged_grocery, long_life_fmcg, plastic_product), and question_text (a short, friendly spoken "
            "sentence naming what you see and asking the shopkeeper for MRP, quantity, and expiry date)."
        )
        resp = client.models.generate_content(
            model=settings.VERTEX_FAST_MODEL,
            contents=[
                types.Part(text=prompt),
                types.Part.from_bytes(data=image_bytes, mime_type=image_mime),
            ],
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        parsed = json.loads(resp.text or "{}")
        if all(k in parsed for k in ("name", "category", "question_text")):
            return parsed
    except Exception:
        pass
    return fallback


def extract_intake_from_multimodal(
    note_text: str,
    image_bytes: bytes | None = None,
    image_mime: str = "image/jpeg",
) -> dict[str, Any]:
    """Use cheap Gemini 2.5 Flash-Lite on Vertex AI to extract SKU metadata, with deterministic fallback."""
    settings = get_settings()
    if settings.USE_MOCK_DB:
        return _deterministic_intake_fallback(note_text)

    try:
        _ensure_vertex_env()
        client = genai.Client(
            vertexai=True,
            project=settings.GOOGLE_CLOUD_PROJECT,
            location=settings.VERTEX_FAST_LOCATION,
        )
        prompt = (
            "Extract retail SKU intake JSON from the product photo and retailer voice/text note. "
            f"Note: {note_text!r}. Today is {date.today().isoformat()}. "
            "Return ONLY valid JSON with keys: name (str), category (one of bakery_dairy, "
            "short_life_food, packaged_grocery, long_life_fmcg), mrp (number), quantity (int), "
            "expiry_date (YYYY-MM-DD)."
        )
        parts: list[Any] = [types.Part(text=prompt)]
        if image_bytes:
            parts.append(types.Part.from_bytes(data=image_bytes, mime_type=image_mime))

        resp = client.models.generate_content(
            model=settings.VERTEX_FAST_MODEL,
            contents=parts,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        parsed = json.loads(resp.text or "{}")
        if all(k in parsed for k in ("name", "category", "mrp", "quantity", "expiry_date")):
            return parsed
    except Exception:
        pass
    return _deterministic_intake_fallback(note_text)


GENERIC_PLACEHOLDER_NAMES = {
    "product",
    "item",
    "this",
    "this item",
    "this product",
    "retail product",
    "vendor non-barcoded item",
    "unknown",
    "none",
    "",
}


def extract_voice_patch(
    transcript: str,
    current_name: str = "",
    current_category: str = "packaged_grocery",
    current_mrp: float | None = None,
    current_quantity: int | None = None,
    current_expiry_date: str = "",
    current_description: str = "",
) -> dict[str, Any]:
    """Extract ONLY user-mentioned fields from a voice transcript, preserving Gemini photo labels."""
    text = (transcript or "").strip()
    base = {
        "name": current_name or "Retail Product",
        "category": current_category or "packaged_grocery",
        "mrp": float(current_mrp if current_mrp is not None else 100.0),
        "quantity": int(current_quantity if current_quantity is not None else 10),
        "expiry_date": current_expiry_date or (date.today() + timedelta(days=30)).isoformat(),
        "description": current_description,
    }
    if not text:
        return base

    def _heuristic_patch() -> dict[str, Any]:
        lower = text.lower()
        out = dict(base)
        mrp_m = re.search(r"(?:mrp|rs\.?|₹|price)\s*[:=]?\s*(\d+(?:\.\d+)?)", lower)
        if mrp_m:
            out["mrp"] = float(mrp_m.group(1))
        qty_m = re.search(
            r"(\d+)\s+(?:pcs|pieces|packs|packets|units|boxes|kg|bottles|nos|numbers)\b",
            lower,
        ) or re.search(r"\b(?:stock|qty|quantity)\s*[:=]?\s*(\d+)\b", lower)
        if qty_m:
            out["quantity"] = int(qty_m.group(1))
        days_m = re.search(
            r"(?:exp(?:iry)?\s*(?:in)?\s*|in\s+)(\d+)\s*(day|days|month|months)", lower
        )
        if days_m:
            val = int(days_m.group(1))
            offset = val * 30 if "month" in days_m.group(2) else val
            out["expiry_date"] = (date.today() + timedelta(days=offset)).isoformat()
        # Only override name if user explicitly says "name is X" or "label X"
        name_m = re.search(r"(?:product\s+name|name|label)\s*(?:is|:)\s*([a-z0-9\s\-]{3,40})", text, re.IGNORECASE)
        if name_m:
            cand = name_m.group(1).strip(" ,.")
            if cand.lower() not in GENERIC_PLACEHOLDER_NAMES:
                out["name"] = cand
        return out

    settings = get_settings()
    if settings.USE_MOCK_DB:
        return _heuristic_patch()

    try:
        _ensure_vertex_env()
        client = genai.Client(
            vertexai=True,
            project=settings.GOOGLE_CLOUD_PROJECT,
            location=settings.VERTEX_FAST_LOCATION,
        )
        prompt = (
            "You are updating an existing retail catalog item from a retailer's spoken voice note "
            "(which may be in Kannada, Hindi, English, or code-switched).\n"
            f"Existing item -> name: {base['name']!r}, category: {base['category']!r}, "
            f"mrp: {base['mrp']}, quantity: {base['quantity']}, expiry_date: {base['expiry_date']!r}.\n"
            f"Retailer said: {text!r}. Today is {date.today().isoformat()}.\n\n"
            "Return ONLY a JSON object with keys: name, category, mrp, quantity, expiry_date, description.\n"
            "STRICT RULES:\n"
            "1. ONLY fill a field if the retailer EXPLICITLY mentioned or corrected that field. Set ALL unmentioned fields to null.\n"
            "2. Keep `name` as null unless the retailer explicitly states a new/different product name. NEVER output generic placeholders like 'Product', 'Item', or 'This'.\n"
            "3. Keep `category` as null unless explicitly mentioned (if mentioned, must be one of bakery_dairy, short_life_food, packaged_grocery, long_life_fmcg, plastic_product).\n"
            "4. Keep `description` as null unless the retailer explicitly dictates product features/description (do NOT copy stock/price sentences into description).\n"
            "5. Convert spoken Kannada/Hindi/English numbers (e.g., 'ಇಪ್ಪತ್ತು' -> 20, 'ನಲವತ್ತು' -> 40, 'बीस' -> 20) accurately."
        )
        resp = client.models.generate_content(
            model=settings.VERTEX_FAST_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        patch = json.loads(resp.text or "{}")
        merged = dict(base)

        cand_name = patch.get("name")
        if isinstance(cand_name, str) and cand_name.strip().lower() not in GENERIC_PLACEHOLDER_NAMES:
            merged["name"] = cand_name.strip()

        cand_cat = patch.get("category")
        if cand_cat in (
            "bakery_dairy",
            "short_life_food",
            "packaged_grocery",
            "long_life_fmcg",
            "plastic_product",
        ):
            merged["category"] = cand_cat

        if patch.get("mrp") is not None:
            merged["mrp"] = float(patch["mrp"])
        if patch.get("quantity") is not None:
            merged["quantity"] = int(patch["quantity"])

        cand_exp = patch.get("expiry_date")
        if isinstance(cand_exp, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", cand_exp.strip()):
            merged["expiry_date"] = cand_exp.strip()

        cand_desc = patch.get("description")
        if isinstance(cand_desc, str) and cand_desc.strip():
            merged["description"] = cand_desc.strip()

        return merged
    except Exception:
        return _heuristic_patch()


def parse_whatsapp_reply_intent(reply_text: str) -> dict[str, Any]:
    """Parse customer Kannada/Hindi/English reply via Flash-Lite with regex fallback."""
    text = (reply_text or "").strip()
    lower = text.lower()
    qty_match = re.search(r"\b(\d+)\b", lower)
    qty = int(qty_match.group(1)) if qty_match else 2

    def _heuristic() -> dict[str, Any]:
        reserve_keywords = ("keep", "send", "rakh", "ittu", "bidi", "kodi", "book", "pack", "packet", "reserve", "yes", "haan")
        is_reserve = any(k in lower for k in reserve_keywords)
        sku_hint = ""
        if "bun" in lower:
            sku_hint = "sku_masala_buns"
        elif "cookie" in lower:
            sku_hint = "sku_almond_cookies"
        elif "cereal" in lower or "ragi" in lower:
            sku_hint = "sku_ragi_cereal"
        return {
            "intent": "reserve" if is_reserve else "other",
            "quantity": max(1, min(qty, 20)),
            "sku_hint": sku_hint,
        }

    settings = get_settings()
    if settings.USE_MOCK_DB:
        return _heuristic()

    try:
        _ensure_vertex_env()
        client = genai.Client(
            vertexai=True,
            project=settings.GOOGLE_CLOUD_PROJECT,
            location=settings.VERTEX_FAST_LOCATION,
        )
        prompt = (
            "Parse this Indian retail customer WhatsApp reply (Kannada/Hindi/English) into JSON: "
            f"{text!r}. Keys: intent ('reserve' or 'other'), quantity (int), "
            "sku_hint (optional string like 'bun', 'cookies', 'cereal', or '')."
        )
        resp = client.models.generate_content(
            model=settings.VERTEX_FAST_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        parsed = json.loads(resp.text or "{}")
        if "intent" in parsed:
            parsed.setdefault("quantity", qty)
            parsed.setdefault("sku_hint", "")
            return parsed
    except Exception:
        pass
    return _heuristic()


# Spoken approval cues (English / Hindi / Kannada romanized) for clearance broadcasts.
_CLEARANCE_APPROVAL_CUE_RE = re.compile(
    r"\b("
    r"yes|yeah|yep|ok|okay|okey|approve[ds]?|confirm(?:ed)?|"
    r"send|sent|offer|whatsapp|broadcast|haan|han|hanji|bhej\w*|kalisi|kalisu|kaliyali|"
    r"sari|saree|houdu|hodu|maadi|madi|kardo|karo|kar\s*do"
    r")\b",
    re.IGNORECASE,
)
# Native Kannada & Hindi Devanagari approval/rejection cues (substring match; \b fails on Indic vowel signs).
_INDIC_APPROVAL_CUES: tuple[str, ...] = (
    "ಹೌದು",
    "ಸರಿ",
    "ಕಳಿಸಿ",
    "ಕಳುಹಿಸಿ",
    "ಮಾಡಿ",
    "ಓಕೆ",
    "ಕೊಡಿ",
    "ವಾಟ್ಸಾಪ್",
    "ಆಫರ್",
    "ಸೆಂಡ್",
    "हाँ",
    "हां",
    "भेज",
    "भेजो",
    "करो",
    "ठीक",
    "व्हाट्सएप",
    "ऑफर",
)
_INDIC_REJECTION_CUES: tuple[str, ...] = (
    "ಬೇಡ",
    "ಬೇಡಾ",
    "ಇಲ್ಲ",
    "ಕ್ಯಾನ್ಸಲ್",
    "नहीं",
    "मत",
    "कैंसल",
)
# Spoken rejection cues: any of these vetoes the approval even if an approval cue is present.
_CLEARANCE_REJECTION_CUE_RE = re.compile(
    r"\b(no|nope|cancel(?:l?ed|ation)?|reject(?:ed)?|beda|beḍa|nahi|nahin|nahee)\b",
    re.IGNORECASE,
)
# Quantity phrases like "2 packets" must not be mistaken for a discount percentage.
_QTY_PHRASE_RE = re.compile(
    r"\b\d+\s*(?:pcs|pieces|packs|packets|pack|units|boxes|bottles|nos|numbers|kg|kgs|g|gm|gms|ml|l)\b",
    re.IGNORECASE,
)
# Generic ID tokens that carry no product meaning when matching recommendations.
_GENERIC_REC_TOKENS = {"sku", "batch", "id", "no", "type"}


def _extract_clearance_discount_pct(text_lower: str, default_pct: float) -> float:
    """Pull an explicit discount percentage from a spoken approval, else return default."""
    cleaned = _QTY_PHRASE_RE.sub(" ", text_lower)

    pct_match = re.search(r"(\d+(?:\.\d+)?)\s*%", cleaned)
    if pct_match:
        return float(pct_match.group(1))

    word_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:percent|persent|pct|pc)\b", cleaned)
    if word_match:
        return float(word_match.group(1))

    disc_match = re.search(
        r"(?:discount|off|kam|less|chhoot)\s*(?:of|by|at)?\s*(?:₹|rs\.?|rupees?)?\s*(\d+(?:\.\d+)?)",
        cleaned,
    ) or re.search(
        r"(\d+(?:\.\d+)?)\s*(?:discount|off|kam|less|chhoot)\b",
        cleaned,
    )
    if disc_match:
        return float(disc_match.group(1))

    # A lone number ("40", "haan 40") in an approval reply is the discount itself.
    numbers = {int(n) for n in re.findall(r"\b(\d{1,3})\b", cleaned)}
    if len(numbers) == 1:
        only = numbers.pop()
        if 1 <= only <= 100:
            return float(only)

    return float(default_pct)


def _match_clearance_recommendation(
    text_lower: str,
    recommendations: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Pick the recommendation whose product tokens overlap the transcript most."""
    if not recommendations:
        return None
    transcript_tokens = _normalize_tokens(text_lower) - _GENERIC_REC_TOKENS
    best: dict[str, Any] | None = None
    best_score = 0
    for rec in recommendations:
        rec_tokens = _normalize_tokens(
            f"{rec.get('name', '')} {str(rec.get('sku_id', '')).replace('_', ' ')}"
        ) - _GENERIC_REC_TOKENS
        score = len(transcript_tokens & rec_tokens)
        if score > best_score:
            best, best_score = rec, score
    # No specific product mentioned -> default to the top-ranked recommendation.
    return best if best is not None else recommendations[0]


def parse_clearance_voice_approval(
    transcript: str,
    recommendations: list[dict[str, Any]],
) -> dict[str, Any]:
    """Parse a retailer's spoken clearance approval (English/Hindi/Kannada) deterministically,
    with optional Gemini Flash-Lite refinement when live Vertex AI is enabled."""
    text = (transcript or "").strip()
    lower = text.lower()

    def _deterministic() -> dict[str, Any]:
        matched = _match_clearance_recommendation(lower, recommendations)
        default_pct = (
            float(matched.get("suggested_discount_pct"))
            if matched is not None and matched.get("suggested_discount_pct") is not None
            else 20.0
        )
        has_approval = bool(
            _CLEARANCE_APPROVAL_CUE_RE.search(lower)
            or any(cue in text for cue in _INDIC_APPROVAL_CUES)
        )
        has_rejection = bool(
            _CLEARANCE_REJECTION_CUE_RE.search(lower)
            or any(cue in text for cue in _INDIC_REJECTION_CUES)
        )
        approved = has_approval and not has_rejection
        return {
            "approved": approved,
            "discount_pct": _extract_clearance_discount_pct(lower, default_pct),
            "batch_id": str(matched.get("batch_id", "")) if matched is not None else "",
            "product_name": str(matched.get("name", "")) if matched is not None else "",
            "sku_id": str(matched.get("sku_id", "")) if matched is not None else "",
            "parser_source": "deterministic",
        }

    result = _deterministic()
    settings = get_settings()
    if settings.USE_MOCK_DB or not recommendations:
        return result

    # Optional Flash-Lite refinement: overlay ONLY validated fields so the deterministic
    # result stays the safe fallback on any error or malformed model output.
    try:
        _ensure_vertex_env()
        client = genai.Client(
            vertexai=True,
            project=settings.GOOGLE_CLOUD_PROJECT,
            location=settings.VERTEX_FAST_LOCATION,
        )
        rec_lines = "\n".join(
            f"- {r.get('batch_id', '')} | {r.get('name', '')} | {r.get('sku_id', '')} | "
            f"suggested {r.get('suggested_discount_pct', 20)}% off"
            for r in recommendations[:10]
        )
        prompt = (
            "Parse this Indian retailer's spoken clearance-campaign approval "
            "(Kannada script, Hindi Devanagari, English, or code-switched) into JSON.\n"
            f"Available clearance recommendations (batch_id | product | sku_id | suggested discount):\n"
            f"{rec_lines}\n"
            f"Retailer said: {text!r}\n\n"
            "IMPORTANT: Phrases like 'ಕಳಿಸಿ' / 'ಕಳುಹಿಸಿ' / 'ಹೌದು' / 'ಸರಿ' / 'ವಾಟ್ಸಾಪ್ ಆಫರ್ ಕಳಿಸಿ' / "
            "'हाँ भेज दो' / 'send WhatsApp offer' mean approved=true. Only set approved=false if they "
            "explicitly refuse ('ಬೇಡ' / 'ಇಲ್ಲ' / 'no' / 'cancel') or say something unrelated.\n"
            "Match Kannada/Hindi product names to the right batch_id (e.g. 'ಮಸಾಲಾ ಬನ್ಸ್'/'ಬನ್' -> masala buns, "
            "'ಕುಕೀಸ್'/'ಬಿಸ್ಕೆಟ್' -> cookies, 'ಉದ್ದಿನ ಬೇಳೆ' -> urad dal, 'ರಾಗಿ'/'ಸೆರಿಯಲ್' -> ragi cereal).\n"
            "Return ONLY valid JSON with keys: "
            "approved (bool), "
            "discount_pct (number: explicit discount % asked for, else null), "
            "batch_id (exact batch_id from the list they refer to, else null)."
        )
        resp = client.models.generate_content(
            model=settings.VERTEX_FAST_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        parsed = json.loads(resp.text or "{}")
        if not isinstance(parsed, dict):
            return result

        if isinstance(parsed.get("approved"), bool):
            result["approved"] = parsed["approved"]

        cand_pct = parsed.get("discount_pct")
        if isinstance(cand_pct, (int, float)) and not isinstance(cand_pct, bool):
            if 0 < float(cand_pct) <= 100:
                result["discount_pct"] = float(cand_pct)

        cand_batch = parsed.get("batch_id")
        if isinstance(cand_batch, str) and cand_batch.strip():
            matched_rec = next(
                (r for r in recommendations if str(r.get("batch_id", "")) == cand_batch.strip()),
                None,
            )
            if matched_rec is not None:
                result["batch_id"] = str(matched_rec.get("batch_id", ""))
                result["product_name"] = str(matched_rec.get("name", ""))
                result["sku_id"] = str(matched_rec.get("sku_id", ""))

        result["parser_source"] = "gemini_flash_refined"
        return result
    except Exception:
        return result


def _pcm24k_to_wav(pcm_bytes: bytes) -> bytes:
    """Wrap 24kHz 16-bit mono PCM bytes in a standard RIFF/WAVE header."""
    sample_rate = 24000
    channels = 1
    bits_per_sample = 16
    byte_rate = sample_rate * channels * bits_per_sample // 8
    block_align = channels * bits_per_sample // 8
    data_size = len(pcm_bytes)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        data_size,
    )
    return header + pcm_bytes


async def synthesize_human_speech(text: str) -> bytes | None:
    """Synthesize natural multilingual speech (Kannada/Hindi/English) via Gemini 3.8 Flash TTS."""
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    settings = get_settings()
    if settings.USE_MOCK_DB:
        return None

    try:
        _ensure_vertex_env()
        client = genai.Client(
            vertexai=True,
            project=settings.GOOGLE_CLOUD_PROJECT,
            location=settings.VERTEX_FAST_LOCATION,
        )
        resp = await asyncio.to_thread(
            client.models.generate_content,
            model=settings.VERTEX_TTS_MODEL,
            contents=cleaned,
            config=types.GenerateContentConfig(
                response_modalities=["AUDIO"],
                speech_config=types.SpeechConfig(
                    voice_config=types.VoiceConfig(
                        prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Kore")
                    )
                ),
            ),
        )
        candidates = getattr(resp, "candidates", None) or []
        if candidates and candidates[0].content and candidates[0].content.parts:
            for part in candidates[0].content.parts:
                inline = getattr(part, "inline_data", None)
                if inline and inline.data:
                    mime = (inline.mime_type or "").lower()
                    if "wav" in mime:
                        return bytes(inline.data)
                    return _pcm24k_to_wav(bytes(inline.data))
    except Exception:
        pass
    return None


def transcribe_audio_bytes(
    audio_bytes: bytes,
    mime_type: str = "audio/webm",
) -> str:
    """Transcribe retailer voice recording (Kannada/Hindi/English) using Gemini 3.5 Flash."""
    if not audio_bytes:
        return ""
    settings = get_settings()
    if settings.USE_MOCK_DB:
        return "25 units, MRP 80, expiry in 10 days"

    try:
        _ensure_vertex_env()
        client = genai.Client(
            vertexai=True,
            project=settings.GOOGLE_CLOUD_PROJECT,
            location=settings.VERTEX_FAST_LOCATION,
        )
        prompt = (
            "Transcribe this Indian retail shopkeeper's spoken audio accurately. "
            "It may be in Kannada, Hindi, English, or code-switched. "
            "Focus on the main speaker and return ONLY the plain transcribed text without extra commentary."
        )
        resp = client.models.generate_content(
            model=settings.VERTEX_FAST_MODEL,
            contents=[
                types.Part(text=prompt),
                types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
            ],
        )
        return (resp.text or "").strip()
    except Exception:
        return ""


def apply_voice_cart_correction(
    transcript: str,
    session_id: str = "default",
    db=None,
) -> dict[str, Any]:
    """Parse a retailer's spoken correction before billing and apply it strictly against saved stock."""
    database = db or get_db()
    text = (transcript or "").strip()
    cart_before = get_cart(session_id, db=database)
    catalog = get_catalog_summary(database)
    changes: list[str] = []
    warnings: list[str] = []
    inventory_updated = False

    if not text:
        return {
            "cart": cart_before,
            "changes": changes,
            "warnings": ["No spoken correction provided."],
            "inventory_updated": False,
        }

    def _apply_actions(actions: list[dict[str, Any]]) -> None:
        nonlocal inventory_updated
        current_items = get_cart(session_id, db=database)["items"]
        for act in actions:
            op = str(act.get("op", "")).lower()
            target_q = str(act.get("target_sku_or_name") or "").strip()
            new_q = str(act.get("new_sku_or_name") or "").strip()
            qty_val = act.get("qty")
            price_val = act.get("agreed_price")
            stock_val = act.get("new_stock")

            # Default target to sole cart item if unspecified
            if not target_q and len(current_items) == 1:
                target_q = current_items[0]["sku_id"]

            try:
                if op == "remove" and target_q:
                    remove_cart_item(target_q, session_id=session_id, agent_name="RetailerUI", db=database)
                    changes.append(f"Removed {target_q} from cart.")
                elif op == "update_stock" and target_q and stock_val is not None:
                    res = update_sku_stock(target_q, int(stock_val), agent_name="RetailerUI", db=database)
                    inventory_updated = True
                    changes.append(
                        f"Updated saved stock for {res['batch']['name']} from {res['old_quantity']} to {res['new_quantity']}."
                    )
                elif op == "swap" and target_q and new_q:
                    existing = next(
                        (
                            i
                            for i in current_items
                            if i["sku_id"] == target_q or target_q.lower() in i["name"].lower()
                        ),
                        None,
                    )
                    use_qty = int(qty_val) if qty_val is not None else (existing["qty"] if existing else 1)
                    use_price = float(price_val) if price_val is not None else None
                    upsert_cart_item(
                        sku_id_or_name=new_q,
                        qty=use_qty,
                        agreed_price=use_price,
                        session_id=session_id,
                        replace_sku=existing["sku_id"] if existing else target_q,
                        agent_name="RetailerUI",
                        db=database,
                    )
                    changes.append(f"Swapped {target_q} → {new_q} (qty {use_qty}).")
                elif op in ("update_item", "add") and (target_q or new_q):
                    lookup = new_q or target_q
                    existing = next(
                        (
                            i
                            for i in current_items
                            if i["sku_id"] == lookup or lookup.lower() in i["name"].lower()
                        ),
                        None,
                    )
                    use_qty = int(qty_val) if qty_val is not None else (existing["qty"] if existing else 1)
                    use_price = (
                        float(price_val)
                        if price_val is not None
                        else (existing["agreed_price"] if existing else None)
                    )
                    upsert_cart_item(
                        sku_id_or_name=lookup,
                        qty=use_qty,
                        agreed_price=use_price,
                        session_id=session_id,
                        agent_name="RetailerUI",
                        db=database,
                    )
                    changes.append(f"Updated {lookup} (qty {use_qty}" + (f", ₹{use_price:.0f}" if use_price else "") + ").")
                elif op == "apply_discount":
                    disc_amt = act.get("discount_amount")
                    disc_pct = act.get("discount_pct")
                    neg_total = act.get("negotiated_total")
                    res_cart = apply_cart_discount(
                        session_id=session_id,
                        discount_amount=float(disc_amt) if disc_amt is not None else None,
                        discount_pct=float(disc_pct) if disc_pct is not None else None,
                        negotiated_total=float(neg_total) if neg_total is not None else None,
                        agent_name="RetailerUI",
                        db=database,
                    )
                    changes.append(
                        f"Applied negotiated discount (-₹{res_cart['discount_amount']:.0f}); final total ₹{res_cart['total_amount']:.0f}."
                    )
            except (ProductNotInCatalogError, InsufficientStockError, PolicyViolationError, LookupError, ValueError) as exc:
                warnings.append(str(exc))

    def _heuristic_actions() -> list[dict[str, Any]]:
        lower = text.lower()
        items = cart_before["items"]

        # 0) Overall bill discount / negotiated total: "give 20 discount", "10% discount", "make total 290"
        pct_m = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(?:off|discount)?", lower)
        if pct_m and ("discount" in lower or "off" in lower):
            return [{"op": "apply_discount", "discount_pct": float(pct_m.group(1))}]
        disc_m = re.search(r"(?:discount|less|off)\s*(?:of|by)?\s*(?:₹|rs\.?|rupees?)?\s*(\d+(?:\.\d+)?)", lower)
        if disc_m:
            return [{"op": "apply_discount", "discount_amount": float(disc_m.group(1))}]
        tot_m = re.search(r"(?:make\s+total|total\s+to|final\s+total|agreed\s+total)\s*(?:₹|rs\.?)?\s*(\d+(?:\.\d+)?)", lower)
        if tot_m:
            return [{"op": "apply_discount", "negotiated_total": float(tot_m.group(1))}]

        # 1) Stock adjustment: "stock of rice is 25" / "update stock to 15"
        stock_m = re.search(r"\bstock\b.*?\b(?:to|is|=)?\s*(\d+)\b", lower)
        if stock_m:
            target = ""
            for item in items:
                if any(tok in lower for tok in item["name"].lower().split() if len(tok) > 2):
                    target = item["sku_id"]
                    break
            if not target:
                matches = search_inventory(text, limit=1, db=database)
                if matches:
                    target = matches[0]["sku_id"]
            return [{"op": "update_stock", "target_sku_or_name": target, "new_stock": int(stock_m.group(1))}]

        # 2) Swap: "change X to Y" / "replace X with Y" / "swap X to Y"
        swap_m = re.search(r"(?:change|replace|swap)\s+(.+?)\s+(?:to|with)\s+(.+)", text, re.IGNORECASE)
        if swap_m:
            left = swap_m.group(1).strip()
            right = swap_m.group(2).strip()
            # If right side is purely a number, treat as quantity or price update
            num_only = re.match(r"^(?:qty|quantity)?\s*(\d+)\s*(?:pcs|packs|units)?$", right, re.IGNORECASE)
            if num_only:
                return [{"op": "update_item", "target_sku_or_name": left, "qty": int(num_only.group(1))}]
            return [{"op": "swap", "target_sku_or_name": left, "new_sku_or_name": right}]

        # 3) Remove: "remove X" / "delete X"
        rem_m = re.search(r"(?:remove|delete|drop)\s+(.+)", text, re.IGNORECASE)
        if rem_m:
            return [{"op": "remove", "target_sku_or_name": rem_m.group(1).strip()}]

        # 4) Quantity / price update on a matched item
        qty_m = re.search(r"(?:qty|quantity|make|set)\s*(?:to|is)?\s*(\d+)\b|\b(\d+)\s+(?:pcs|packs|packets|units)\b", lower)
        price_m = re.search(r"(?:price|rate|rs\.?|₹)\s*(?:to|is)?\s*(\d+(?:\.\d+)?)\b", lower)
        target = ""
        for item in items:
            if any(tok in lower for tok in item["name"].lower().split() if len(tok) > 2):
                target = item["sku_id"]
                break
        if not target:
            matches = search_inventory(text, limit=1, db=database)
            if matches:
                target = matches[0]["sku_id"]
        if qty_m or price_m:
            qty_str = qty_m.group(1) or qty_m.group(2) if qty_m else None
            return [
                {
                    "op": "update_item",
                    "target_sku_or_name": target,
                    "qty": int(qty_str) if qty_str else None,
                    "agreed_price": float(price_m.group(1)) if price_m else None,
                }
            ]
        return [{"op": "add", "new_sku_or_name": text}]

    settings = get_settings()
    if settings.USE_MOCK_DB:
        _apply_actions(_heuristic_actions())
        return {
            "cart": get_cart(session_id, db=database),
            "changes": changes,
            "warnings": warnings,
            "inventory_updated": inventory_updated,
        }

    try:
        _ensure_vertex_env()
        client = genai.Client(
            vertexai=True,
            project=settings.GOOGLE_CLOUD_PROJECT,
            location=settings.VERTEX_FAST_LOCATION,
        )
        cart_desc = json.dumps(
            [{"sku_id": i["sku_id"], "name": i["name"], "qty": i["qty"], "agreed_price": i["agreed_price"]} for i in cart_before["items"]]
        )
        cat_desc = json.dumps(
            [{"sku_id": c["sku_id"], "name": c["name"], "mrp": c["mrp"], "stock": c["available_stock"]} for c in catalog[:50]]
        )
        prompt = (
            "Parse the retailer's pre-billing voice correction (Kannada/Hindi/English) into JSON actions.\n"
            f"Current cart: {cart_desc}\n"
            f"Saved store catalog (ONLY valid products): {cat_desc}\n"
            f"Retailer said: {text!r}\n\n"
            "Return ONLY valid JSON: {\"actions\": [...]}. Each action has:\n"
            "- op: one of 'update_item', 'swap', 'remove', 'add', 'update_stock', 'apply_discount'\n"
            "- target_sku_or_name: exact sku_id from cart or saved catalog (if replacing/updating/removing/updating stock)\n"
            "- new_sku_or_name: exact sku_id from saved catalog if adding or swapping (if spoken item is NOT in catalog, pass the spoken name so backend rejects it cleanly)\n"
            "- qty: integer or null\n"
            "- agreed_price: number or null\n"
            "- new_stock: integer or null (ONLY for op='update_stock')\n"
            "- discount_amount: number or null (ONLY for op='apply_discount', e.g. 'give 20 off')\n"
            "- discount_pct: number or null (ONLY for op='apply_discount', e.g. '10% discount')\n"
            "- negotiated_total: number or null (ONLY for op='apply_discount', e.g. 'make total 290')"
        )
        resp = client.models.generate_content(
            model=settings.VERTEX_FAST_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        parsed = json.loads(resp.text or "{}")
        actions = parsed.get("actions") if isinstance(parsed, dict) else None
        if isinstance(actions, list) and actions:
            _apply_actions(actions)
        else:
            _apply_actions(_heuristic_actions())
    except Exception:
        _apply_actions(_heuristic_actions())

    return {
        "cart": get_cart(session_id, db=database),
        "changes": changes,
        "warnings": warnings,
        "inventory_updated": inventory_updated,
    }
