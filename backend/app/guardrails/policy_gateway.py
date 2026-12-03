"""Agent Gateway policy enforcement: 25% max clearance discount, role scopes, audit trails."""

from __future__ import annotations

import uuid
from typing import Any

from app.config import get_settings
from app.db.firestore_client import DatabaseClient, get_db, utc_now_iso


ALLOWED_AGENT_ACTIONS: dict[str, set[str]] = {
    "StockIntakeAgent": {"upsert_sku_batch", "update_sku_stock"},
    "CounterListenerAgent": {
        "search_inventory",
        "get_stock_recommendations",
        "upsert_cart_item",
        "remove_cart_item",
        "apply_cart_discount",
        "update_sku_stock",
        "finalize_bill_and_send_whatsapp",
        "decrement_inventory",
    },
    "ExpiryClearanceAgent": {
        "get_expiring_batches",
        "get_stock_recommendations",
        "get_past_buyers",
        "send_whatsapp_clearance_offer",
        "reserve_stock",
    },
    "DukaanVaaniOrchestrator": {
        "search_inventory",
        "get_stock_recommendations",
        "upsert_sku_batch",
        "update_sku_stock",
        "upsert_cart_item",
        "remove_cart_item",
        "apply_cart_discount",
        "finalize_bill_and_send_whatsapp",
        "decrement_inventory",
        "get_expiring_batches",
        "get_past_buyers",
        "send_whatsapp_clearance_offer",
        "reserve_stock",
    },
    "WhatsAppWebhook": {"reserve_stock", "screen_inbound_message"},
    "RetailerUI": {
        "get_stock_recommendations",
        "upsert_sku_batch",
        "update_sku_stock",
        "upsert_cart_item",
        "remove_cart_item",
        "apply_cart_discount",
        "finalize_bill_and_send_whatsapp",
        "send_whatsapp_clearance_offer",
        "reserve_stock",
    },
}


class PolicyViolationError(PermissionError):
    """Raised when an agent action violates Agent Gateway policy."""


class PolicyGateway:
    """Deterministic policy gateway enforcing discount caps, voice approvals, and audit logging."""

    def __init__(self, db: DatabaseClient | None = None) -> None:
        self.db = db or get_db()
        self.settings = get_settings()

    def _write_audit(
        self,
        agent_name: str,
        action: str,
        payload: dict[str, Any],
        status: str,
        reason: str = "",
    ) -> dict[str, Any]:
        log_id = f"log_{uuid.uuid4().hex[:10]}"
        entry = {
            "log_id": log_id,
            "agent_name": agent_name,
            "action": action,
            "payload": payload,
            "policy_status": status,
            "reason": reason,
            "timestamp": utc_now_iso(),
        }
        self.db.set_doc("audit_logs", log_id, entry)
        return entry

    def log_blocked(
        self,
        agent_name: str,
        action: str,
        payload: dict[str, Any],
        reason: str,
    ) -> dict[str, Any]:
        """Write an explicit BLOCKED audit entry (e.g., unstocked product rejected)."""
        return self._write_audit(agent_name, action, payload, "BLOCKED", reason)

    def evaluate_and_log(
        self,
        agent_name: str,
        action: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Validate role scope + action-specific guardrails and log ALLOWED or BLOCKED."""
        allowed_actions = ALLOWED_AGENT_ACTIONS.get(agent_name, set())
        if action not in allowed_actions:
            reason = f"Role scope violation: {agent_name} is not permitted to invoke {action}."
            self._write_audit(agent_name, action, payload, "BLOCKED", reason)
            raise PolicyViolationError(reason)

        if action == "send_whatsapp_clearance_offer":
            discount_pct = float(payload.get("discount_pct", 0))
            max_cap = float(self.settings.MAX_CLEARANCE_DISCOUNT_PCT)
            if discount_pct <= 0 or discount_pct > max_cap:
                reason = (
                    f"Discount {discount_pct}% exceeds hard Policy Gateway cap of {max_cap}%."
                )
                self._write_audit(agent_name, action, payload, "BLOCKED", reason)
                raise PolicyViolationError(reason)

            if not payload.get("approved_by_voice", False):
                reason = "Clearance broadcast requires explicit retailer voice/UI approval."
                self._write_audit(agent_name, action, payload, "BLOCKED", reason)
                raise PolicyViolationError(reason)

        if action == "upsert_cart_item":
            agreed_price = float(payload.get("agreed_price", 0))
            mrp = payload.get("mrp")
            if agreed_price <= 0:
                reason = f"Invalid negative or zero agreed_price: {agreed_price}"
                self._write_audit(agent_name, action, payload, "BLOCKED", reason)
                raise PolicyViolationError(reason)
            if mrp is not None and float(mrp) > 0:
                min_floor = float(mrp) * (1.0 - float(self.settings.MAX_CLEARANCE_DISCOUNT_PCT) / 100.0)
                if agreed_price < min_floor - 0.01:
                    reason = (
                        f"Agreed price ₹{agreed_price:.2f} violates minimum floor ₹{min_floor:.2f} "
                        f"(max {self.settings.MAX_CLEARANCE_DISCOUNT_PCT}% off MRP ₹{float(mrp):.2f})."
                    )
                    self._write_audit(agent_name, action, payload, "BLOCKED", reason)
                    raise PolicyViolationError(reason)

        if action == "apply_cart_discount":
            mrp_subtotal = float(payload.get("mrp_subtotal", 0))
            total_discount = float(payload.get("total_discount", 0))
            if total_discount < 0:
                reason = f"Invalid negative discount: {total_discount}"
                self._write_audit(agent_name, action, payload, "BLOCKED", reason)
                raise PolicyViolationError(reason)
            if mrp_subtotal > 0:
                max_discount = mrp_subtotal * (float(self.settings.MAX_CLEARANCE_DISCOUNT_PCT) / 100.0)
                if total_discount > max_discount + 0.01:
                    reason = (
                        f"Negotiated discount ₹{total_discount:.2f} exceeds hard Policy Gateway cap of "
                        f"{self.settings.MAX_CLEARANCE_DISCOUNT_PCT}% (max ₹{max_discount:.2f})."
                    )
                    self._write_audit(agent_name, action, payload, "BLOCKED", reason)
                    raise PolicyViolationError(reason)

        if action == "finalize_bill_and_send_whatsapp":
            if not payload.get("verified_by_retailer", False):
                reason = "Bill generation requires explicit retailer verification before sending."
                self._write_audit(agent_name, action, payload, "BLOCKED", reason)
                raise PolicyViolationError(reason)

        return self._write_audit(agent_name, action, payload, "ALLOWED", "Policy check passed.")
