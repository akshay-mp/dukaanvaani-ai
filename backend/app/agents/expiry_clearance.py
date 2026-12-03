"""ExpiryClearanceAgent: variable expiry monitoring, voice approval, and WhatsApp clearance."""

from __future__ import annotations

from google.adk.agents import Agent

from app.config import get_settings
from app.tools.clearance_tools import (
    get_past_buyers,
    reserve_stock,
    send_whatsapp_clearance_offer,
)
from app.tools.inventory_tools import get_expiring_batches


def build_expiry_clearance_agent() -> Agent:
    """Create the ExpiryClearanceAgent governed by Policy Gateway."""
    settings = get_settings()
    return Agent(
        name="ExpiryClearanceAgent",
        model=settings.VERTEX_LIVE_MODEL,
        description=(
            "Identifies stock nearing expiry using variable category/shelf-life rules, "
            "requests retailer voice approval, and broadcasts capped (<=25%) WhatsApp offers."
        ),
        instruction=(
            "You are ExpiryClearanceAgent for DukaanVaani AI. "
            "Use get_expiring_batches to inspect variable expiry triggers. "
            "Never exceed 25% clearance discount. Before calling send_whatsapp_clearance_offer, "
            "proactively alert the retailer and wait for explicit spoken approval "
            "('Haan bhej do', 'kalisi', 'yes send')."
        ),
        tools=[
            get_expiring_batches,
            get_past_buyers,
            send_whatsapp_clearance_offer,
            reserve_stock,
        ],
    )
