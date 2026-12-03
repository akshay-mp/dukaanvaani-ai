"""WhatsApp Cloud API sender + zero-cost Simulator Mode for reliable demos."""

from __future__ import annotations

import uuid
from typing import Any

import httpx

from app.config import get_settings
from app.db.firestore_client import DatabaseClient, get_db, utc_now_iso


class WhatsAppClient:
    """Sends itemized bills and regional clearance offers via Meta Cloud API or Simulator."""

    def __init__(self, db: DatabaseClient | None = None) -> None:
        self.db = db or get_db()
        self.settings = get_settings()

    @property
    def simulator_mode(self) -> bool:
        return bool(
            self.settings.WHATSAPP_SIMULATOR_MODE
            or not self.settings.WHATSAPP_API_TOKEN
            or not self.settings.WHATSAPP_PHONE_NUMBER_ID
        )

    def send_text_message(
        self,
        to_phone: str,
        message_text: str,
        msg_type: str = "bill",
        customer_name: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send WhatsApp text message via Meta Graph API or record in simulator feed."""
        msg_id = f"wa_{uuid.uuid4().hex[:10]}"
        delivery_mode = "simulator" if self.simulator_mode else "meta_cloud_api"
        delivery_status = "delivered"

        if not self.simulator_mode:
            url = (
                f"https://graph.facebook.com/v21.0/"
                f"{self.settings.WHATSAPP_PHONE_NUMBER_ID}/messages"
            )
            headers = {
                "Authorization": f"Bearer {self.settings.WHATSAPP_API_TOKEN}",
                "Content-Type": "application/json",
            }
            payload = {
                "messaging_product": "whatsapp",
                "to": to_phone.lstrip("+"),
                "type": "text",
                "text": {"body": message_text},
            }
            try:
                with httpx.Client(timeout=8.0) as client:
                    resp = client.post(url, headers=headers, json=payload)
                    if resp.status_code >= 400:
                        delivery_status = f"api_error_{resp.status_code}"
                    else:
                        data = resp.json()
                        messages = data.get("messages") or []
                        if messages and messages[0].get("id"):
                            msg_id = messages[0]["id"]
            except Exception as exc:
                delivery_status = f"network_error_{type(exc).__name__}"

        record = {
            "message_id": msg_id,
            "direction": "outbound",
            "msg_type": msg_type,
            "phone": to_phone,
            "customer_name": customer_name or to_phone,
            "text": message_text,
            "mode": delivery_mode,
            "status": delivery_status,
            "metadata": metadata or {},
            "timestamp": utc_now_iso(),
        }
        self.db.set_doc("whatsapp_messages", msg_id, record)
        return record

    def record_inbound_message(
        self,
        from_phone: str,
        text: str,
        customer_name: str = "",
        is_voice_note: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Store inbound WhatsApp text or transcribed voice-note reply in activity feed."""
        msg_id = f"wa_in_{uuid.uuid4().hex[:10]}"
        record = {
            "message_id": msg_id,
            "direction": "inbound",
            "msg_type": "voice_note_reply" if is_voice_note else "text_reply",
            "phone": from_phone,
            "customer_name": customer_name or from_phone,
            "text": text,
            "mode": "webhook",
            "status": "received",
            "metadata": metadata or {},
            "timestamp": utc_now_iso(),
        }
        self.db.set_doc("whatsapp_messages", msg_id, record)
        return record
