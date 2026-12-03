"""CounterListenerAgent: ambient code-switched counter bargaining and WhatsApp billing."""

from __future__ import annotations

from google.adk.agents import Agent

from app.config import get_settings
from app.tools.billing_tools import finalize_bill_and_send_whatsapp, upsert_cart_item


def build_counter_listener_agent() -> Agent:
    """Create the CounterListenerAgent for ambient bargaining & billing."""
    settings = get_settings()
    return Agent(
        name="CounterListenerAgent",
        model=settings.VERTEX_LIVE_MODEL,
        description=(
            "Listens passively to noisy Kannada/Hindi-English counter negotiations, "
            "tracks item swaps and agreed prices, and sends itemized WhatsApp bills."
        ),
        instruction=(
            "You are CounterListenerAgent at a busy Indian retail counter. "
            "Listen continuously to Kannada, Hindi, and English code-switched negotiations "
            "(e.g., '2kg rice plus 1L oil 240 ge kodi', 'change bun to cookies'). "
            "Update the live cart via upsert_cart_item on agreed prices/swaps. "
            "Only call finalize_bill_and_send_whatsapp when the retailer/customer explicitly "
            "confirms checkout ('bill bhej do', 'bill kalisi', 'finalize bill')."
        ),
        tools=[upsert_cart_item, finalize_bill_and_send_whatsapp],
    )
