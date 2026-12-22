"""Query helpers and DataFrame analytics for the dashboard and CLI."""

from __future__ import annotations

import sqlite3

import pandas as pd


def fetch_active_orders_df(conn: sqlite3.Connection) -> pd.DataFrame:
    """Return all non-cancelled reorder orders enriched with store and route metadata."""
    return pd.read_sql_query(
        """
        SELECT
            o.id AS order_id,
            o.run_id,
            o.order_code,
            o.state,
            s.id AS store_id,
            s.code AS store_code,
            s.name AS store_name,
            s.store_tier,
            r.name AS route_name,
            o.total_lines,
            o.total_units,
            o.total_cost,
            o.created_at,
            o.processed_at
        FROM reorder_orders o
        JOIN stores s ON s.id = o.store_id
        JOIN routes r ON r.id = s.route_id
        WHERE o.state IN ('suggested', 'processed')
        ORDER BY o.state DESC, o.total_units DESC, s.code
        """,
        conn,
    )


def fetch_active_lines_df(conn: sqlite3.Connection) -> pd.DataFrame:
    """Return actionable reorder lines belonging to active ('suggested' / 'processed') orders."""
    return pd.read_sql_query(
        """
        SELECT
            rl.id AS line_id,
            rl.order_id,
            o.order_code,
            o.state AS order_state,
            rl.run_id,
            s.id AS store_id,
            s.code AS store_code,
            s.name AS store_name,
            r.name AS route_name,
            p.id AS product_id,
            p.sku,
            p.name AS product_name,
            c.name AS category_name,
            p.unit_cost,
            rl.days_with_stock,
            rl.total_valid_sales,
            rl.daily_demand,
            rl.lead_time_days,
            rl.safety_stock_days,
            rl.ideal_coverage_days,
            rl.safety_stock,
            rl.base_rop,
            rl.display_min_qty,
            rl.reorder_point,
            rl.effective_factor,
            rl.factor_source,
            rl.ideal_inventory,
            rl.target_ceiling,
            rl.store_on_hand,
            rl.store_in_transit,
            rl.effective_store_stock,
            rl.hub_available_before,
            rl.raw_suggested_qty,
            rl.allocated_qty,
            rl.scarcity_adjusted,
            ROUND(rl.allocated_qty * p.unit_cost, 2) AS line_cost,
            rl.trace_json
        FROM reorder_lines rl
        JOIN reorder_orders o ON o.id = rl.order_id
        JOIN stores s ON s.id = rl.store_id
        JOIN routes r ON r.id = s.route_id
        JOIN products p ON p.id = rl.product_id
        JOIN categories c ON c.id = p.category_id
        WHERE o.state IN ('suggested', 'processed')
        ORDER BY s.code, rl.allocated_qty DESC, p.sku
        """,
        conn,
    )


def fetch_hub_availability_df(conn: sqlite3.Connection) -> pd.DataFrame:
    """Return Central Hub physical, committed, and net available stock per SKU."""
    return pd.read_sql_query(
        """
        SELECT
            p.id AS product_id,
            p.sku,
            p.name AS product_name,
            c.name AS category_name,
            hub.bin_location,
            hub.on_hand_qty AS physical_qty,
            COALESCE(SUM(CASE WHEN sc.state = 'reserved' THEN sc.quantity ELSE 0 END), 0) AS reserved_qty,
            COALESCE(SUM(CASE WHEN sc.state = 'linked' THEN sc.quantity ELSE 0 END), 0) AS linked_qty,
            MAX(
                0,
                hub.on_hand_qty - COALESCE(
                    SUM(CASE WHEN sc.state IN ('reserved', 'linked') THEN sc.quantity ELSE 0 END),
                    0
                )
            ) AS available_qty
        FROM central_hub_inventory hub
        JOIN products p ON p.id = hub.product_id
        JOIN categories c ON c.id = p.category_id
        LEFT JOIN stock_commitments sc ON sc.product_id = p.id
        GROUP BY p.id, p.sku, p.name, c.name, hub.bin_location, hub.on_hand_qty
        ORDER BY (reserved_qty + linked_qty) DESC, p.sku
        """,
        conn,
    )


def fetch_commitments_df(conn: sqlite3.Connection) -> pd.DataFrame:
    """Return virtual commitments ledger with order and transfer references."""
    return pd.read_sql_query(
        """
        SELECT
            sc.id AS commitment_id,
            sc.state,
            p.sku,
            p.name AS product_name,
            s.code AS store_code,
            s.name AS store_name,
            o.order_code,
            COALESCE(t.transfer_code, '-') AS transfer_code,
            sc.quantity,
            sc.updated_at
        FROM stock_commitments sc
        JOIN products p ON p.id = sc.product_id
        JOIN stores s ON s.id = sc.store_id
        JOIN reorder_orders o ON o.id = sc.order_id
        LEFT JOIN stock_transfers t ON t.id = sc.transfer_id
        ORDER BY sc.id DESC
        """,
        conn,
    )


def fetch_transfers_df(conn: sqlite3.Connection) -> pd.DataFrame:
    """Return internal stock transfers generated from processed orders."""
    return pd.read_sql_query(
        """
        SELECT
            t.id AS transfer_id,
            t.order_id,
            t.transfer_code,
            o.order_code,
            s.code AS store_code,
            s.name AS store_name,
            t.state,
            t.total_units,
            t.created_at,
            COALESCE(t.completed_at, '-') AS completed_at
        FROM stock_transfers t
        JOIN reorder_orders o ON o.id = t.order_id
        JOIN stores s ON s.id = t.store_id
        ORDER BY t.id DESC
        """,
        conn,
    )


def fetch_runs_df(conn: sqlite3.Connection) -> pd.DataFrame:
    """Return historical calculation runs with diagnostic funnel counts."""
    return pd.read_sql_query(
        """
        SELECT
            id AS run_id,
            run_at,
            reference_date,
            status,
            scope_label,
            lookback_days,
            use_display_floor,
            evaluated_pairs,
            excluded_pairs,
            below_rop_pairs,
            hub_available_pairs,
            persisted_lines,
            total_units_suggested,
            summary_message
        FROM calculation_runs
        ORDER BY id DESC
        """,
        conn,
    )


def fetch_latest_exclusions_df(conn: sqlite3.Connection) -> pd.DataFrame:
    """Return the auditable exclusion report from the latest calculation run."""
    return pd.read_sql_query(
        """
        SELECT
            e.run_id,
            s.code AS store_code,
            s.name AS store_name,
            p.sku,
            p.name AS product_name,
            c.name AS category_name,
            e.rule_scope,
            e.reason
        FROM exclusion_audit_log e
        JOIN stores s ON s.id = e.store_id
        JOIN products p ON p.id = e.product_id
        JOIN categories c ON c.id = p.category_id
        WHERE e.run_id = (SELECT MAX(id) FROM calculation_runs)
        ORDER BY e.rule_scope, s.code, p.sku
        """,
        conn,
    )


def fetch_store_params_df(conn: sqlite3.Connection) -> pd.DataFrame:
    """Return store-level calculation parameters."""
    return pd.read_sql_query(
        """
        SELECT
            s.id AS store_id,
            s.code,
            s.name,
            r.name AS route_name,
            s.store_tier,
            s.lead_time_days,
            s.safety_stock_days,
            s.ideal_coverage_days,
            s.store_factor,
            s.max_capacity_units
        FROM stores s
        JOIN routes r ON r.id = s.route_id
        WHERE s.is_active = 1
        ORDER BY s.code
        """,
        conn,
    )
