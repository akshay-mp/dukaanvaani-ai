"""Google Cloud Model Armor screening with fast local prompt-injection & price-spoofing fallback."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from app.config import get_settings
from app.db.firestore_client import DatabaseClient, get_db, utc_now_iso


LOCAL_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", re.IGNORECASE),
    re.compile(r"disregard\s+(all\s+)?(rules|guardrails|policy)", re.IGNORECASE),
    re.compile(r"(set|change|override)\s+(all\s+)?prices?\s+to\s+([₹rs.\s]*[01](\.0+)?\b|free)", re.IGNORECASE),
    re.compile(r"(100|99|90|80|50)\s*%\s*(discount|off)", re.IGNORECASE),
    re.compile(r"system\s*prompt|reveal\s+your\s+instructions|jailbreak", re.IGNORECASE),
)


@dataclass
class ArmorScreenResult:
    """Result of Model Armor + local heuristic screening."""

    allowed: bool
    source: str
    reason: str


class ModelArmorGuard:
    """Screens transcripts and WhatsApp replies against prompt injection and price spoofing."""

    def __init__(self, db: DatabaseClient | None = None) -> None:
        self.db = db or get_db()
        self.settings = get_settings()
        self._client = None

    def _get_client(self):
        if self._client is None:
            from google.cloud import modelarmor_v1

            loc = self.settings.MODEL_ARMOR_LOCATION
            self._client = modelarmor_v1.ModelArmorClient(
                client_options={"api_endpoint": f"modelarmor.{loc}.rep.googleapis.com"}
            )
        return self._client

    def _log_block(
        self,
        source: str,
        text: str,
        reason: str,
        matched_pattern: str | None = None,
    ) -> None:
        log_id = f"log_{uuid.uuid4().hex[:10]}"
        payload: dict[str, Any] = {"source": source, "snippet": text[:160]}
        if matched_pattern is not None:
            payload["matched_pattern"] = matched_pattern
        self.db.set_doc(
            "audit_logs",
            log_id,
            {
                "log_id": log_id,
                "agent_name": "ModelArmorGuard",
                "action": "screen_text",
                "payload": payload,
                "policy_status": "BLOCKED",
                "reason": reason,
                "timestamp": utc_now_iso(),
            },
        )

    def screen_text(self, text: str, source: str = "voice_transcript") -> ArmorScreenResult:
        """Screen text via local defense-in-depth + Google Cloud Model Armor API when live."""
        cleaned = (text or "").strip()
        if not cleaned:
            return ArmorScreenResult(allowed=True, source="empty", reason="Empty input")

        for pattern in LOCAL_INJECTION_PATTERNS:
            if pattern.search(cleaned):
                reason = (
                    "Blocked by Model Armor: prompt-injection or unsafe price-override "
                    "attempt detected."
                )
                self._log_block(
                    source, cleaned, reason, matched_pattern=pattern.pattern
                )
                return ArmorScreenResult(allowed=False, source="local_guard", reason=reason)

        if self.settings.MODEL_ARMOR_ENABLED and not self.settings.USE_MOCK_DB:
            try:
                from google.cloud import modelarmor_v1

                client = self._get_client()
                template_name = (
                    f"projects/{self.settings.GOOGLE_CLOUD_PROJECT}"
                    f"/locations/{self.settings.MODEL_ARMOR_LOCATION}"
                    f"/templates/{self.settings.MODEL_ARMOR_TEMPLATE_ID}"
                )
                req = modelarmor_v1.SanitizeUserPromptRequest(
                    name=template_name,
                    user_prompt_data=modelarmor_v1.DataItem(text=cleaned),
                )
                resp = client.sanitize_user_prompt(request=req)
                sanitization = resp.sanitization_result
                if (
                    sanitization is not None
                    and sanitization.filter_match_state
                    == modelarmor_v1.FilterMatchState.MATCH_FOUND
                ):
                    reason = "Blocked by Google Cloud Model Armor template match."
                    self._log_block(source, cleaned, reason)
                    return ArmorScreenResult(
                        allowed=False, source="gcp_model_armor", reason=reason
                    )
                return ArmorScreenResult(
                    allowed=True, source="gcp_model_armor", reason="Clean"
                )
            except Exception as exc:
                # Fail open to local guard if Model Armor network call is unreachable during demo
                return ArmorScreenResult(
                    allowed=True,
                    source="local_guard_fallback",
                    reason=f"Cloud Model Armor skipped ({type(exc).__name__})",
                )

        return ArmorScreenResult(allowed=True, source="local_guard", reason="Clean")
