"""Tests for cascading factor hierarchy and provenance tracking."""

from __future__ import annotations

from datetime import date

import pytest

from reorder_engine.config import GlobalEngineConfig
from reorder_engine.engine import run_reorder_calculation

from .conftest import insert_sales_series

REF_DATE = date(2026, 11, 15)


def test_factor_hierarchy_precedence_and_provenance(db_conn) -> None:
    r_id = db_conn.execute(
        "INSERT INTO routes (code, name, default_lead_time_days) VALUES ('R1', 'Metro', 5)"
    ).lastrowid
    s_id = db_conn.execute(
        """
        INSERT INTO stores (
            code, name, route_id, store_tier, lead_time_days,
            safety_stock_days, ideal_coverage_days, store_factor, max_capacity_units, is_active
        ) VALUES ('ST-1', 'Centro', ?, 'A', 5, 10, 30, 1.15, 0, 1)
        """,
        (r_id,),
    ).lastrowid

    cat_with_default = db_conn.execute(
        "INSERT INTO categories (code, name, default_factor) VALUES ('C1', 'Audio', 1.25)"
    ).lastrowid
    cat_without_default = db_conn.execute(
        "INSERT INTO categories (code, name, default_factor) VALUES ('C2', 'Home', NULL)"
    ).lastrowid
    cat_store_override = db_conn.execute(
        "INSERT INTO categories (code, name, default_factor) VALUES ('C3', 'Smart', 1.20)"
    ).lastrowid

    # 4 products targeting each level of the hierarchy
    p_sku = db_conn.execute(
        "INSERT INTO products (sku, name, category_id, unit_cost, display_min_qty, is_active) VALUES ('P-SKU', 'SKU Override', ?, 10, 2, 1)",
        (cat_store_override,),
    ).lastrowid
    p_store_cat = db_conn.execute(
        "INSERT INTO products (sku, name, category_id, unit_cost, display_min_qty, is_active) VALUES ('P-SC', 'StoreCat Override', ?, 10, 2, 1)",
        (cat_store_override,),
    ).lastrowid
    p_cat = db_conn.execute(
        "INSERT INTO products (sku, name, category_id, unit_cost, display_min_qty, is_active) VALUES ('P-CAT', 'Cat Default', ?, 10, 2, 1)",
        (cat_with_default,),
    ).lastrowid
    p_store = db_conn.execute(
        "INSERT INTO products (sku, name, category_id, unit_cost, display_min_qty, is_active) VALUES ('P-ST', 'Store Fallback', ?, 10, 2, 1)",
        (cat_without_default,),
    ).lastrowid

    # Configure overrides
    db_conn.execute(
        "INSERT INTO store_category_factors (store_id, category_id, factor) VALUES (?, ?, 1.40)",
        (s_id, cat_store_override),
    )
    db_conn.execute(
        "INSERT INTO sku_store_factors (store_id, product_id, factor) VALUES (?, ?, 1.75)",
        (s_id, p_sku),
    )

    for pid in (p_sku, p_store_cat, p_cat, p_store):
        db_conn.execute(
            "INSERT INTO central_hub_inventory (product_id, on_hand_qty) VALUES (?, 500)",
            (pid,),
        )
        db_conn.execute(
            "INSERT INTO store_inventory (store_id, product_id, on_hand_qty, in_transit_qty) VALUES (?, ?, 1, 0)",
            (s_id, pid),
        )
        insert_sales_series(db_conn, int(s_id), int(pid), REF_DATE, [(d, 1, 10) for d in range(1, 11)])

    res = run_reorder_calculation(db_conn, GlobalEngineConfig(reference_date=REF_DATE))
    assert res.status == "completed"

    rows = {
        r["sku"]: (r["effective_factor"], r["factor_source"])
        for r in db_conn.execute(
            """
            SELECT p.sku, rl.effective_factor, rl.factor_source
            FROM reorder_lines rl
            JOIN products p ON p.id = rl.product_id
            """
        ).fetchall()
    }

    assert rows["P-SKU"] == (pytest.approx(1.75), "sku_store_override")
    assert rows["P-SC"] == (pytest.approx(1.40), "store_category_factor")
    assert rows["P-CAT"] == (pytest.approx(1.25), "category_factor")
    assert rows["P-ST"] == (pytest.approx(1.15), "store_factor")
