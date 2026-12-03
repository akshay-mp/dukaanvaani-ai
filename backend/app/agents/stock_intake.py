"""StockIntakeAgent: multimodal product photo + Kannada/Hindi-English voice intake."""

from __future__ import annotations

from google.adk.agents import Agent

from app.config import get_settings
from app.tools.inventory_tools import upsert_sku_batch


def build_stock_intake_agent() -> Agent:
    """Create the StockIntakeAgent using Vertex AI Gemini model."""
    settings = get_settings()
    return Agent(
        name="StockIntakeAgent",
        model=settings.VERTEX_FAST_MODEL,
        description=(
            "Catalogs non-barcoded goods and expiry batches from vendor photos and "
            "Kannada/Hindi-English voice notes."
        ),
        instruction=(
            "You are StockIntakeAgent for an Indian kirana/retail store. "
            "Extract product name, category (bakery_dairy | short_life_food | packaged_grocery | "
            "long_life_fmcg), MRP in INR, quantity, and ISO expiry date (YYYY-MM-DD) from "
            "product photos and Kannada/Hindi/English narration. Always call upsert_sku_batch "
            "and briefly confirm in warm Hinglish/Kanglish."
        ),
        tools=[upsert_sku_batch],
    )
