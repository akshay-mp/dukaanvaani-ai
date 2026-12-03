"""Seed 15 realistic Indian retail SKUs, variable expiry batches, and 10 repeat customers."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any

from app.db.firestore_client import DatabaseClient, utc_now_iso


def _iso_offset(today: date, days: int) -> str:
    return (today + timedelta(days=days)).isoformat()


def build_seed_inventory(reference_date: date | None = None) -> list[dict[str, Any]]:
    """Return 15 realistic Indian retail SKU batches including 3 variable expiry triggers."""
    today = reference_date or datetime.now(timezone.utc).date()

    return [
        # --- 3 Variable Expiry Trigger Batches ---
        {
            "batch_id": "batch_bun_001",
            "sku_id": "sku_masala_buns",
            "name": "Fresh Masala Buns (4-pack)",
            "category": "bakery_dairy",
            "mrp": 45.0,
            "quantity": 18,
            "mfg_date": _iso_offset(today, -3),
            "expiry_date": _iso_offset(today, 3),  # Triggers bakery_dairy <= 5 days
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_cook_001",
            "sku_id": "sku_almond_cookies",
            "name": "Artisan Almond Cookies (200g)",
            "category": "short_life_food",
            "mrp": 140.0,
            "quantity": 24,
            "mfg_date": _iso_offset(today, -45),
            "expiry_date": _iso_offset(today, 18),  # Triggers short_life_food <= 20 days
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_cer_001",
            "sku_id": "sku_ragi_cereal",
            "name": "Millet Baby Cereal (300g)",
            "category": "long_life_fmcg",
            "mrp": 220.0,
            "quantity": 18,
            "mfg_date": _iso_offset(today, -210),
            "expiry_date": _iso_offset(today, 150),  # ~5 months -> triggers long_life_fmcg <= 180d
            "custom_alert_days": None,
            "image_url": "",
        },
        # --- 12 Healthy / Active Store SKUs ---
        {
            "batch_id": "batch_rice_001",
            "sku_id": "sku_basmati_rice",
            "name": "Basmati Rice (2kg)",
            "category": "packaged_grocery",
            "mrp": 140.0,
            "quantity": 35,
            "mfg_date": _iso_offset(today, -60),
            "expiry_date": _iso_offset(today, 280),
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_oil_001",
            "sku_id": "sku_sunflower_oil",
            "name": "Sunflower Oil (1L)",
            "category": "packaged_grocery",
            "mrp": 135.0,
            "quantity": 40,
            "mfg_date": _iso_offset(today, -45),
            "expiry_date": _iso_offset(today, 260),
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_ghee_001",
            "sku_id": "sku_nandini_ghee",
            "name": "Nandini Pure Ghee (500ml)",
            "category": "bakery_dairy",
            "mrp": 325.0,
            "quantity": 22,
            "mfg_date": _iso_offset(today, -20),
            "expiry_date": _iso_offset(today, 160),
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_atta_001",
            "sku_id": "sku_aashirvaad_atta",
            "name": "Aashirvaad Whole Wheat Atta (5kg)",
            "category": "packaged_grocery",
            "mrp": 265.0,
            "quantity": 28,
            "mfg_date": _iso_offset(today, -15),
            "expiry_date": _iso_offset(today, 105),
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_mtr_001",
            "sku_id": "sku_mtr_puliogare",
            "name": "MTR Puliogare Powder (200g)",
            "category": "packaged_grocery",
            "mrp": 98.0,
            "quantity": 40,
            "mfg_date": _iso_offset(today, -40),
            "expiry_date": _iso_offset(today, 220),
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_curd_001",
            "sku_id": "sku_nandini_curd",
            "name": "Nandini Curd (500ml)",
            "category": "bakery_dairy",
            "mrp": 28.0,
            "quantity": 30,
            "mfg_date": _iso_offset(today, -1),
            "expiry_date": _iso_offset(today, 8),
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_chai_001",
            "sku_id": "sku_red_label_tea",
            "name": "Brooke Bond Red Label Tea (250g)",
            "category": "long_life_fmcg",
            "mrp": 145.0,
            "quantity": 32,
            "mfg_date": _iso_offset(today, -50),
            "expiry_date": _iso_offset(today, 310),
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_dal_001",
            "sku_id": "sku_toor_dal",
            "name": "Unpolished Toor Dal (1kg)",
            "category": "packaged_grocery",
            "mrp": 165.0,
            "quantity": 26,
            "mfg_date": _iso_offset(today, -30),
            "expiry_date": _iso_offset(today, 210),
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_paneer_001",
            "sku_id": "sku_milky_paneer",
            "name": "Milky Mist Paneer (200g)",
            "category": "bakery_dairy",
            "mrp": 95.0,
            "quantity": 16,
            "mfg_date": _iso_offset(today, -2),
            "expiry_date": _iso_offset(today, 12),
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_jaggery_001",
            "sku_id": "sku_organic_jaggery",
            "name": "Organic Bella / Jaggery Cubes (500g)",
            "category": "packaged_grocery",
            "mrp": 75.0,
            "quantity": 25,
            "mfg_date": _iso_offset(today, -25),
            "expiry_date": _iso_offset(today, 240),
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_biscuit_001",
            "sku_id": "sku_parle_gold",
            "name": "Parle-G Gold Biscuits (500g)",
            "category": "short_life_food",
            "mrp": 65.0,
            "quantity": 45,
            "mfg_date": _iso_offset(today, -20),
            "expiry_date": _iso_offset(today, 120),
            "custom_alert_days": None,
            "image_url": "",
        },
        {
            "batch_id": "batch_soap_001",
            "sku_id": "sku_mysore_sandal",
            "name": "Mysore Sandal Soap (150g)",
            "category": "long_life_fmcg",
            "mrp": 82.0,
            "quantity": 50,
            "mfg_date": _iso_offset(today, -60),
            "expiry_date": _iso_offset(today, 600),
            "custom_alert_days": None,
            "image_url": "",
        },
    ]


def build_seed_customers() -> list[dict[str, Any]]:
    """Return 10 repeat neighbourhood customers with kn/hi/en language preferences."""
    return [
        {"phone": "+919845000001", "name": "Ravi Kumar", "preferred_language": "kn", "past_skus": ["sku_masala_buns", "sku_basmati_rice", "sku_almond_cookies"]},
        {"phone": "+919845000002", "name": "Lakshmi Devi", "preferred_language": "kn", "past_skus": ["sku_almond_cookies", "sku_ragi_cereal", "sku_nandini_ghee"]},
        {"phone": "+919845000003", "name": "Suresh Sharma", "preferred_language": "hi", "past_skus": ["sku_almond_cookies", "sku_aashirvaad_atta", "sku_sunflower_oil"]},
        {"phone": "+919845000004", "name": "Priya Nair", "preferred_language": "en", "past_skus": ["sku_ragi_cereal", "sku_milky_paneer", "sku_masala_buns"]},
        {"phone": "+919845000005", "name": "Manjunath Gowda", "preferred_language": "kn", "past_skus": ["sku_mtr_puliogare", "sku_masala_buns", "sku_nandini_curd"]},
        {"phone": "+919845000006", "name": "Anitha Rao", "preferred_language": "en", "past_skus": ["sku_almond_cookies", "sku_red_label_tea"]},
        {"phone": "+919845000007", "name": "Imran Khan", "preferred_language": "hi", "past_skus": ["sku_basmati_rice", "sku_sunflower_oil", "sku_masala_buns"]},
        {"phone": "+919845000008", "name": "Deepa Shetty", "preferred_language": "kn", "past_skus": ["sku_ragi_cereal", "sku_organic_jaggery"]},
        {"phone": "+919845000009", "name": "Vikram Verma", "preferred_language": "hi", "past_skus": ["sku_parle_gold", "sku_almond_cookies"]},
        {"phone": "+919845000010", "name": "Kavitha Menon", "preferred_language": "en", "past_skus": ["sku_mysore_sandal", "sku_ragi_cereal"]},
    ]


def seed_database(db: DatabaseClient, force: bool = False) -> dict[str, int]:
    """Seed inventory_batches and customers if empty (or when force=True)."""
    existing_batches = db.list_docs("inventory_batches")
    existing_customers = db.list_docs("customers")

    batches_written = 0
    customers_written = 0

    if force or len(existing_batches) == 0:
        for batch in build_seed_inventory():
            db.set_doc("inventory_batches", batch["batch_id"], batch)
            batches_written += 1

    if force or len(existing_customers) == 0:
        for cust in build_seed_customers():
            db.set_doc("customers", cust["phone"], cust)
            customers_written += 1

    if force or len(db.list_docs("audit_logs")) == 0:
        db.set_doc(
            "audit_logs",
            "log_seed_init",
            {
                "log_id": "log_seed_init",
                "agent_name": "SystemBootstrap",
                "action": "seed_database",
                "payload": {"batches": batches_written, "customers": customers_written},
                "policy_status": "ALLOWED",
                "timestamp": utc_now_iso(),
            },
        )

    return {"batches_written": batches_written, "customers_written": customers_written}
