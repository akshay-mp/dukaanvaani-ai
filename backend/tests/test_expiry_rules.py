"""Unit tests for variable category & remaining shelf-life % expiry rules."""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.firestore_client import DatabaseClient
from app.db.seed_data import build_seed_inventory, seed_database
from app.tools.expiry_rules import evaluate_batch_expiry, evaluate_old_stock
from app.tools.inventory_tools import get_stock_recommendations


def test_seed_triggers_three_variable_categories() -> None:
    today = date(2026, 12, 1)
    batches = build_seed_inventory(reference_date=today)
    assert len(batches) == 15

    alerts = [evaluate_batch_expiry(b, reference_date=today) for b in batches]
    triggered = [a for a in alerts if a is not None]
    triggered_skus = {a["sku_id"] for a in triggered}

    assert triggered_skus == {
        "sku_masala_buns",     # bakery_dairy: 3 days left (<= 5d)
        "sku_almond_cookies",  # short_life_food: 18 days left (<= 20d)
        "sku_ragi_cereal",     # long_life_fmcg: 150 days left (<= 180d)
    }


def test_remaining_shelf_life_percentage_triggers_before_flat_days() -> None:
    today = date(2026, 12, 1)
    # packaged_grocery with 50 days remaining (> 45d flat), but 50/200 = 25% <= 35%
    batch = {
        "batch_id": "b_pct_1",
        "sku_id": "sku_test_pct",
        "name": "Test Grocery",
        "category": "packaged_grocery",
        "mrp": 100.0,
        "quantity": 10,
        "mfg_date": (today - timedelta(days=150)).isoformat(),
        "expiry_date": (today + timedelta(days=50)).isoformat(),
    }
    alert = evaluate_batch_expiry(batch, reference_date=today)
    assert alert is not None
    assert "shelf_life" in alert["trigger_reason"]
    assert alert["remaining_shelf_life_pct"] == 25.0


def test_custom_alert_days_overrides_category_default() -> None:
    today = date(2026, 12, 1)
    # long_life_fmcg at 150 days would normally trigger <= 180d,
    # but custom_alert_days=30 suppresses it until <= 30d.
    batch = {
        "batch_id": "b_override_1",
        "sku_id": "sku_override",
        "name": "Custom Override Item",
        "category": "long_life_fmcg",
        "mrp": 200.0,
        "quantity": 5,
        "mfg_date": (today - timedelta(days=200)).isoformat(),
        "expiry_date": (today + timedelta(days=150)).isoformat(),
        "custom_alert_days": 30,
    }
    assert evaluate_batch_expiry(batch, reference_date=today) is None

    batch["expiry_date"] = (today + timedelta(days=25)).isoformat()
    alert = evaluate_batch_expiry(batch, reference_date=today)
    assert alert is not None
    assert "custom_override" in alert["trigger_reason"]


def test_mock_db_seed_and_atomic_decrement() -> None:
    db = DatabaseClient(use_mock=True)
    db.reset_mock()
    res = seed_database(db, force=True)
    assert res["batches_written"] == 15
    assert res["customers_written"] == 10

    deduct = db.decrement_inventory("sku_masala_buns", 3)
    assert deduct["deducted"] == 3
    assert deduct["remaining_total"] == 15


def test_old_stock_detection_and_db_recommendations() -> None:
    today = date(2026, 12, 1)
    db = DatabaseClient(use_mock=True)
    db.reset_mock()
    seed_database(db, force=True)

    # Seed batches have mfg_date: e.g. sku_mysore_sandal (60d old, 50 qty, 600d to expiry),
    # sku_basmati_rice (60d old, 35 qty, 280d to expiry). Simulate high recent sales on rice so it's NOT old_stock!
    db.set_doc(
        "orders",
        "ord_fast_rice",
        {
            "order_id": "ord_fast_rice",
            "customer_phone": "+919845000002",
            "items": [{"sku_id": "sku_basmati_rice", "qty": 12, "agreed_price": 140.0}],
            "status": "billed",
        },
    )

    old_eval = evaluate_old_stock(
        {
            "batch_id": "b_plastic_old",
            "sku_id": "sku_plastic_tub",
            "name": "Red Plastic Tub",
            "category": "plastic_product",
            "mrp": 199.0,
            "quantity": 20,
            "stocked_at": (today - timedelta(days=95)).isoformat(),
            "expiry_date": (today + timedelta(days=900)).isoformat(),
        },
        recent_sold_qty=0,
        reference_date=today,
    )
    assert old_eval is not None
    assert old_eval["alert_type"] == "old_stock"
    assert old_eval["days_in_stock"] == 95
    assert old_eval["suggested_discount_pct"] == 15

    recs = get_stock_recommendations(
        customer_phone="+919845000001",  # Past buyer of sku_masala_buns & sku_almond_cookies
        limit=15,
        reference_date=today,
        db=db,
    )
    alert_types = {r["alert_type"] for r in recs}
    assert "expiring" in alert_types
    assert "old_stock" in alert_types

    rec_skus = {r["sku_id"] for r in recs}
    # Fast-moving sku_basmati_rice (12 sold >= threshold) should NOT be flagged as old_stock
    assert "sku_basmati_rice" not in rec_skus
    assert "sku_mysore_sandal" in rec_skus

    # Policy safety: recommended_price must never go below 25% discount floor
    for r in recs:
        mrp = float(r["mrp"])
        min_floor = mrp * 0.75
        assert float(r["recommended_price"]) >= min_floor - 0.01
        assert float(r["suggested_discount_pct"]) <= 25.0
