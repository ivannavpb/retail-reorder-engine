"""Tests for Central Hub anti-over-allocation, commitments, and transfer lifecycle."""

from __future__ import annotations

from datetime import date

from reorder_engine.commitments import (
    cancel_transfer,
    complete_transfer,
    process_order_to_transfer,
)
from reorder_engine.config import GlobalEngineConfig
from reorder_engine.engine import run_reorder_calculation

from .conftest import insert_sales_series

REF_DATE = date(2026, 11, 15)


def _setup_competing_stores(conn, hub_qty: int = 25) -> tuple[list[int], int]:
    r_id = conn.execute(
        "INSERT INTO routes (code, name, default_lead_time_days) VALUES ('R1', 'Metro', 5)"
    ).lastrowid
    c_id = conn.execute(
        "INSERT INTO categories (code, name, default_factor) VALUES ('C1', 'Audio', NULL)"
    ).lastrowid
    p_id = conn.execute(
        "INSERT INTO products (sku, name, category_id, unit_cost, display_min_qty, is_active) VALUES ('SKU-SCARCE', 'Scarce Item', ?, 20.0, 0, 1)",
        (c_id,),
    ).lastrowid
    conn.execute(
        "INSERT INTO central_hub_inventory (product_id, on_hand_qty) VALUES (?, ?)",
        (p_id, hub_qty),
    )

    store_ids: list[int] = []
    # Demands: Store 1 -> 2/day (ideal 60), Store 2 -> 1/day (ideal 30), Store 3 -> 1/day (ideal 30)
    specs = [("ST-1", "Store 1", 2), ("ST-2", "Store 2", 1), ("ST-3", "Store 3", 1)]
    for code, name, daily_qty in specs:
        sid = conn.execute(
            """
            INSERT INTO stores (
                code, name, route_id, store_tier, lead_time_days,
                safety_stock_days, ideal_coverage_days, store_factor, max_capacity_units, is_active
            ) VALUES (?, ?, ?, 'A', 5, 10, 30, 1.0, 0, 1)
            """,
            (code, name, r_id),
        ).lastrowid
        conn.execute(
            "INSERT INTO store_inventory (store_id, product_id, on_hand_qty, in_transit_qty) VALUES (?, ?, 0, 0)",
            (sid, p_id),
        )
        insert_sales_series(conn, int(sid), int(p_id), REF_DATE, [(d, daily_qty, 10) for d in range(1, 11)])
        store_ids.append(int(sid))
    conn.commit()
    return store_ids, int(p_id)


def test_scarce_hub_stock_never_overallocates(db_conn) -> None:
    store_ids, p_id = _setup_competing_stores(db_conn, hub_qty=25)

    res = run_reorder_calculation(
        db_conn,
        GlobalEngineConfig(use_display_floor=False, reference_date=REF_DATE),
    )
    assert res.status == "completed"
    assert res.funnel.total_units_suggested == 25

    lines = db_conn.execute(
        "SELECT store_id, raw_suggested_qty, allocated_qty, scarcity_adjusted FROM reorder_lines ORDER BY store_id"
    ).fetchall()
    alloc_by_store = {r["store_id"]: r["allocated_qty"] for r in lines}
    assert sum(alloc_by_store.values()) == 25
    # Store 1 had 50% of demand (60/120), Stores 2 & 3 had 25% each -> 13, 6, 6 or 12, 7, 6
    assert alloc_by_store[store_ids[0]] >= alloc_by_store[store_ids[1]]
    assert all(r["scarcity_adjusted"] == 1 for r in lines)

    committed = db_conn.execute(
        "SELECT SUM(quantity) FROM stock_commitments WHERE product_id = ? AND state = 'reserved'",
        (p_id,),
    ).fetchone()[0]
    assert committed == 25


def test_scoped_run_protects_other_stores_virtual_commitments(db_conn) -> None:
    store_ids, p_id = _setup_competing_stores(db_conn, hub_qty=70)

    # First run ONLY Store 1 (requests 60 -> reserves 60 of 70 CD units)
    res1 = run_reorder_calculation(
        db_conn,
        GlobalEngineConfig(use_display_floor=False, reference_date=REF_DATE),
        store_ids=[store_ids[0]],
        scope_label="Solo Store 1",
    )
    assert res1.funnel.total_units_suggested == 60

    # Second run ONLY Store 2 (requests 30, but only 10 remain uncommitted in CD!)
    res2 = run_reorder_calculation(
        db_conn,
        GlobalEngineConfig(use_display_floor=False, reference_date=REF_DATE),
        store_ids=[store_ids[1]],
        scope_label="Solo Store 2",
    )
    assert res2.funnel.total_units_suggested == 10

    total_active = db_conn.execute(
        "SELECT SUM(quantity) FROM stock_commitments WHERE product_id = ? AND state IN ('reserved', 'linked')",
        (p_id,),
    ).fetchone()[0]
    assert total_active == 70


def test_commitment_and_transfer_full_lifecycle(db_conn) -> None:
    store_ids, p_id = _setup_competing_stores(db_conn, hub_qty=100)
    res = run_reorder_calculation(
        db_conn,
        GlobalEngineConfig(use_display_floor=False, reference_date=REF_DATE),
        store_ids=[store_ids[0]],
    )
    order_id = res.order_ids[0]

    # Step 1: Process order -> transfer created ('ready'), commitment 'linked', store in_transit += 60
    transfer_id = process_order_to_transfer(db_conn, order_id)
    order_state = db_conn.execute("SELECT state FROM reorder_orders WHERE id = ?", (order_id,)).fetchone()[0]
    cm_state = db_conn.execute("SELECT state FROM stock_commitments WHERE order_id = ?", (order_id,)).fetchone()[0]
    inv = db_conn.execute(
        "SELECT on_hand_qty, in_transit_qty FROM store_inventory WHERE store_id = ? AND product_id = ?",
        (store_ids[0], p_id),
    ).fetchone()
    assert order_state == "processed"
    assert cm_state == "linked"
    assert inv["on_hand_qty"] == 0
    assert inv["in_transit_qty"] == 60

    # Step 2: Complete transfer -> hub on_hand -= 60, store on_hand += 60, in_transit == 0, commitment 'done'
    complete_transfer(db_conn, transfer_id)
    hub_after = db_conn.execute(
        "SELECT on_hand_qty FROM central_hub_inventory WHERE product_id = ?", (p_id,)
    ).fetchone()[0]
    inv_after = db_conn.execute(
        "SELECT on_hand_qty, in_transit_qty FROM store_inventory WHERE store_id = ? AND product_id = ?",
        (store_ids[0], p_id),
    ).fetchone()
    cm_after = db_conn.execute("SELECT state FROM stock_commitments WHERE order_id = ?", (order_id,)).fetchone()[0]
    assert hub_after == 40
    assert inv_after["on_hand_qty"] == 60
    assert inv_after["in_transit_qty"] == 0
    assert cm_after == "done"


def test_cancel_transfer_reverts_in_transit_and_releases_commitments(db_conn) -> None:
    store_ids, p_id = _setup_competing_stores(db_conn, hub_qty=100)
    res = run_reorder_calculation(
        db_conn,
        GlobalEngineConfig(use_display_floor=False, reference_date=REF_DATE),
        store_ids=[store_ids[0]],
    )
    transfer_id = process_order_to_transfer(db_conn, res.order_ids[0])
    cancel_transfer(db_conn, transfer_id)

    inv = db_conn.execute(
        "SELECT in_transit_qty FROM store_inventory WHERE store_id = ? AND product_id = ?",
        (store_ids[0], p_id),
    ).fetchone()
    active_cm = db_conn.execute(
        "SELECT COUNT(*) FROM stock_commitments WHERE product_id = ? AND state IN ('reserved', 'linked')",
        (p_id,),
    ).fetchone()[0]
    assert inv["in_transit_qty"] == 0
    assert active_cm == 0


def test_store_capacity_cap_bounds_total_units(db_conn) -> None:
    r_id = db_conn.execute(
        "INSERT INTO routes (code, name, default_lead_time_days) VALUES ('R1', 'Metro', 5)"
    ).lastrowid
    c_id = db_conn.execute(
        "INSERT INTO categories (code, name, default_factor) VALUES ('C1', 'Audio', NULL)"
    ).lastrowid
    s_id = db_conn.execute(
        """
        INSERT INTO stores (
            code, name, route_id, store_tier, lead_time_days,
            safety_stock_days, ideal_coverage_days, store_factor, max_capacity_units, is_active
        ) VALUES ('ST-CAP', 'Express Cap', ?, 'C', 5, 10, 30, 1.0, 20, 1)
        """,
        (r_id,),
    ).lastrowid

    for sku in ("SKU-A", "SKU-B"):
        pid = db_conn.execute(
            "INSERT INTO products (sku, name, category_id, unit_cost, display_min_qty, is_active) VALUES (?, ?, ?, 10, 0, 1)",
            (sku, sku, c_id),
        ).lastrowid
        db_conn.execute("INSERT INTO central_hub_inventory (product_id, on_hand_qty) VALUES (?, 500)", (pid,))
        db_conn.execute("INSERT INTO store_inventory (store_id, product_id, on_hand_qty, in_transit_qty) VALUES (?, ?, 0, 0)", (s_id, pid))
        insert_sales_series(db_conn, int(s_id), int(pid), REF_DATE, [(d, 1, 10) for d in range(1, 11)])

    res = run_reorder_calculation(
        db_conn,
        GlobalEngineConfig(use_display_floor=False, reference_date=REF_DATE),
    )
    assert res.status == "completed"
    # Raw demand is 30 + 30 = 60, capped to store max_capacity_units = 20
    assert res.funnel.total_units_suggested == 20
