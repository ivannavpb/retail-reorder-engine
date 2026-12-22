"""Tests for exclusion rules, audit log, no-op rollback, and end-to-end NovaRetail demo."""

from __future__ import annotations

from reorder_engine.analytics import fetch_hub_availability_df
from reorder_engine.config import GlobalEngineConfig
from reorder_engine.engine import run_reorder_calculation
from reorder_engine.seed import DEFAULT_REFERENCE_DATE


def test_demo_seed_end_to_end_and_zero_overallocation(seeded_conn) -> None:
    res = run_reorder_calculation(
        seeded_conn,
        GlobalEngineConfig(reference_date=DEFAULT_REFERENCE_DATE),
        scope_label="E2E NovaRetail",
    )
    assert res.status == "completed"
    assert res.funnel.evaluated_pairs == 6 * 20
    assert res.funnel.excluded_pairs > 0
    assert res.funnel.persisted_lines > 0
    assert res.funnel.total_units_suggested > 0

    # Zero-Waste invariant: every persisted line has allocated_qty > 0
    zero_lines = seeded_conn.execute(
        "SELECT COUNT(*) FROM reorder_lines WHERE allocated_qty <= 0"
    ).fetchone()[0]
    assert zero_lines == 0

    # Anti-over-allocation invariant: committed <= physical for EVERY SKU
    hub_df = fetch_hub_availability_df(seeded_conn)
    assert ((hub_df["reserved_qty"] + hub_df["linked_qty"]) <= hub_df["physical_qty"]).all()
    assert (hub_df["available_qty"] >= 0).all()

    # Exclusion audit log captures inactive SKU + active exclusion rules
    scopes = {
        r[0]
        for r in seeded_conn.execute(
            "SELECT DISTINCT rule_scope FROM exclusion_audit_log WHERE run_id = ?",
            (res.run_id,),
        ).fetchall()
    }
    assert {"inactive_product", "global_sku", "store_sku", "store_category"}.issubset(scopes)


def test_noop_run_rolls_back_and_preserves_prior_suggestions(seeded_conn) -> None:
    # Run initial calculation -> generates suggested orders & reserved commitments
    first = run_reorder_calculation(
        seeded_conn,
        GlobalEngineConfig(reference_date=DEFAULT_REFERENCE_DATE),
    )
    assert first.status == "completed"
    initial_orders = seeded_conn.execute(
        "SELECT COUNT(*) FROM reorder_orders WHERE state = 'suggested'"
    ).fetchone()[0]
    initial_commitments = seeded_conn.execute(
        "SELECT SUM(quantity) FROM stock_commitments WHERE state = 'reserved'"
    ).fetchone()[0]
    assert initial_orders > 0
    assert initial_commitments > 0

    # Pick the out-of-stock hub product (NR-SMT-04) and run a scoped calculation for it
    oos_pid = seeded_conn.execute(
        "SELECT id FROM products WHERE sku = 'NR-SMT-04'"
    ).fetchone()[0]
    second = run_reorder_calculation(
        seeded_conn,
        GlobalEngineConfig(reference_date=DEFAULT_REFERENCE_DATE),
        product_ids=[int(oos_pid)],
        scope_label="Solo SKU sin stock CD",
    )
    assert second.status == "no_changes"
    assert "Sin cambios" in second.summary_message

    # Verify prior suggested orders and commitments were preserved intact via SAVEPOINT rollback
    after_orders = seeded_conn.execute(
        "SELECT COUNT(*) FROM reorder_orders WHERE state = 'suggested'"
    ).fetchone()[0]
    after_commitments = seeded_conn.execute(
        "SELECT SUM(quantity) FROM stock_commitments WHERE state = 'reserved'"
    ).fetchone()[0]
    assert after_orders == initial_orders
    assert after_commitments == initial_commitments
