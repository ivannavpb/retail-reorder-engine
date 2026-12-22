"""Tests for stockout-adjusted demand, holiday exclusion, and ROP math."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from reorder_engine.config import GlobalEngineConfig
from reorder_engine.engine import run_reorder_calculation

from .conftest import insert_sales_series

REF_DATE = date(2026, 11, 15)


def _setup_single_store_product(
    conn,
    *,
    lead_time: int = 5,
    safety_days: int = 10,
    ideal_days: int = 30,
    store_factor: float = 1.0,
    display_min: int = 4,
    store_on_hand: int = 5,
    store_in_transit: int = 0,
    hub_qty: int = 500,
) -> tuple[int, int]:
    r_id = conn.execute(
        "INSERT INTO routes (code, name, default_lead_time_days) VALUES ('R1', 'Metro', ?)",
        (lead_time,),
    ).lastrowid
    s_id = conn.execute(
        """
        INSERT INTO stores (
            code, name, route_id, store_tier, lead_time_days,
            safety_stock_days, ideal_coverage_days, store_factor, max_capacity_units, is_active
        ) VALUES ('ST-1', 'Store Alpha', ?, 'A', ?, ?, ?, ?, 0, 1)
        """,
        (r_id, lead_time, safety_days, ideal_days, store_factor),
    ).lastrowid
    c_id = conn.execute(
        "INSERT INTO categories (code, name, default_factor) VALUES ('CAT1', 'General', NULL)"
    ).lastrowid
    p_id = conn.execute(
        """
        INSERT INTO products (sku, name, category_id, unit_cost, display_min_qty, is_active)
        VALUES ('SKU-1', 'Test Product', ?, 10.0, ?, 1)
        """,
        (c_id, display_min),
    ).lastrowid
    conn.execute(
        "INSERT INTO central_hub_inventory (product_id, on_hand_qty) VALUES (?, ?)",
        (p_id, hub_qty),
    )
    conn.execute(
        "INSERT INTO store_inventory (store_id, product_id, on_hand_qty, in_transit_qty) VALUES (?, ?, ?, ?)",
        (s_id, p_id, store_on_hand, store_in_transit),
    )
    conn.commit()
    return int(s_id), int(p_id)


def test_stockout_days_do_not_dilute_daily_demand(db_conn) -> None:
    s_id, p_id = _setup_single_store_product(db_conn, store_on_hand=2)
    # 10 days with stock selling 2 units/day + 20 stockout days (0 sales, 0 stock)
    entries = [(d, 2, 10) for d in range(1, 11)] + [(d, 0, 0) for d in range(11, 31)]
    insert_sales_series(db_conn, s_id, p_id, REF_DATE, entries)

    res = run_reorder_calculation(
        db_conn,
        GlobalEngineConfig(lookback_days=60, use_display_floor=True, reference_date=REF_DATE),
    )
    assert res.status == "completed"
    line = db_conn.execute("SELECT * FROM reorder_lines").fetchone()
    assert line["days_with_stock"] == 10
    assert line["total_valid_sales"] == 20
    assert line["daily_demand"] == pytest.approx(2.0)


def test_excluded_holidays_are_ignored_in_demand_denominator(db_conn) -> None:
    s_id, p_id = _setup_single_store_product(db_conn, store_on_hand=2)
    holiday = (REF_DATE - timedelta(days=5)).isoformat()
    db_conn.execute(
        "INSERT INTO excluded_holidays (holiday_date, description) VALUES (?, 'Holiday')",
        (holiday,),
    )
    # 4 normal days selling 3 units/day + 1 holiday with 0 sales and closing stock > 0
    entries = [
        (1, 3, 10),
        (2, 3, 10),
        (3, 3, 10),
        (4, 3, 10),
        (5, 0, 10),  # holiday -> must be excluded
    ]
    insert_sales_series(db_conn, s_id, p_id, REF_DATE, entries)

    run_reorder_calculation(
        db_conn,
        GlobalEngineConfig(lookback_days=30, reference_date=REF_DATE),
    )
    line = db_conn.execute("SELECT * FROM reorder_lines").fetchone()
    assert line["days_with_stock"] == 4
    assert line["daily_demand"] == pytest.approx(3.0)


def test_rop_formula_with_and_without_display_floor(db_conn) -> None:
    s_id, p_id = _setup_single_store_product(
        db_conn,
        lead_time=5,
        safety_days=10,
        ideal_days=30,
        store_factor=1.2,
        display_min=6,
        store_on_hand=10,
    )
    # daily_demand = 2.0
    insert_sales_series(db_conn, s_id, p_id, REF_DATE, [(d, 2, 10) for d in range(1, 11)])

    # With display floor ON:
    # safety_stock = 20, base_rop = 2*5 + 20 = 30, rop = 36
    # ideal = 2*30*1.2 = 72, ceiling = 78 -> raw = 78 - 10 = 68
    run_reorder_calculation(
        db_conn,
        GlobalEngineConfig(use_display_floor=True, reference_date=REF_DATE),
    )
    line_on = db_conn.execute("SELECT * FROM reorder_lines ORDER BY id DESC LIMIT 1").fetchone()
    assert line_on["safety_stock"] == pytest.approx(20.0)
    assert line_on["base_rop"] == pytest.approx(30.0)
    assert line_on["reorder_point"] == pytest.approx(36.0)
    assert line_on["ideal_inventory"] == pytest.approx(72.0)
    assert line_on["target_ceiling"] == pytest.approx(78.0)
    assert line_on["allocated_qty"] == 68

    # With display floor OFF:
    # rop = 30, ceiling = 72 -> raw = 72 - 10 = 62
    run_reorder_calculation(
        db_conn,
        GlobalEngineConfig(use_display_floor=False, reference_date=REF_DATE),
    )
    line_off = db_conn.execute("SELECT * FROM reorder_lines ORDER BY id DESC LIMIT 1").fetchone()
    assert line_off["display_min_qty"] == 0
    assert line_off["reorder_point"] == pytest.approx(30.0)
    assert line_off["target_ceiling"] == pytest.approx(72.0)
    assert line_off["allocated_qty"] == 62


def test_in_transit_stock_prevents_overordering(db_conn) -> None:
    s_id, p_id = _setup_single_store_product(
        db_conn,
        lead_time=5,
        safety_days=10,
        ideal_days=30,
        display_min=4,
        store_on_hand=2,
        store_in_transit=40,  # effective_stock = 42 > rop (34)
    )
    insert_sales_series(db_conn, s_id, p_id, REF_DATE, [(d, 2, 10) for d in range(1, 11)])

    res = run_reorder_calculation(
        db_conn,
        GlobalEngineConfig(use_display_floor=True, reference_date=REF_DATE),
    )
    assert res.status == "no_changes"
    assert res.funnel.below_rop_pairs == 0
    assert res.funnel.persisted_lines == 0
