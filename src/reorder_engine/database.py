"""SQLite database connection and schema management."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    default_lead_time_days INTEGER NOT NULL CHECK (default_lead_time_days >= 0)
);

CREATE TABLE IF NOT EXISTS stores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    route_id INTEGER NOT NULL REFERENCES routes(id),
    store_tier TEXT NOT NULL DEFAULT 'B',
    lead_time_days INTEGER NOT NULL CHECK (lead_time_days >= 0),
    safety_stock_days INTEGER NOT NULL CHECK (safety_stock_days >= 0),
    ideal_coverage_days INTEGER NOT NULL CHECK (ideal_coverage_days > 0),
    store_factor REAL NOT NULL DEFAULT 1.0 CHECK (store_factor > 0),
    max_capacity_units INTEGER NOT NULL DEFAULT 0 CHECK (max_capacity_units >= 0),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS categories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    default_factor REAL DEFAULT NULL CHECK (default_factor IS NULL OR default_factor > 0)
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    unit_cost REAL NOT NULL DEFAULT 0.0 CHECK (unit_cost >= 0),
    display_min_qty INTEGER NOT NULL DEFAULT 0 CHECK (display_min_qty >= 0),
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS store_category_factors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    factor REAL NOT NULL CHECK (factor > 0),
    UNIQUE (store_id, category_id)
);

CREATE TABLE IF NOT EXISTS sku_store_factors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    factor REAL NOT NULL CHECK (factor > 0),
    UNIQUE (store_id, product_id)
);

CREATE TABLE IF NOT EXISTS excluded_holidays (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    holiday_date TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS exclusion_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL CHECK (scope IN ('global_sku', 'store_sku', 'store_category')),
    store_id INTEGER REFERENCES stores(id) ON DELETE CASCADE,
    product_id INTEGER REFERENCES products(id) ON DELETE CASCADE,
    category_id INTEGER REFERENCES categories(id) ON DELETE CASCADE,
    reason TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1))
);

CREATE TABLE IF NOT EXISTS central_hub_inventory (
    product_id INTEGER PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
    on_hand_qty INTEGER NOT NULL DEFAULT 0 CHECK (on_hand_qty >= 0),
    bin_location TEXT NOT NULL DEFAULT 'CD-A01'
);

CREATE TABLE IF NOT EXISTS store_inventory (
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    on_hand_qty INTEGER NOT NULL DEFAULT 0 CHECK (on_hand_qty >= 0),
    in_transit_qty INTEGER NOT NULL DEFAULT 0 CHECK (in_transit_qty >= 0),
    PRIMARY KEY (store_id, product_id)
);

CREATE TABLE IF NOT EXISTS daily_sales_history (
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    sale_date TEXT NOT NULL,
    units_sold INTEGER NOT NULL DEFAULT 0 CHECK (units_sold >= 0),
    closing_stock INTEGER NOT NULL DEFAULT 0 CHECK (closing_stock >= 0),
    PRIMARY KEY (store_id, product_id, sale_date)
);

CREATE TABLE IF NOT EXISTS calculation_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at TEXT NOT NULL,
    reference_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('completed', 'no_changes', 'cancelled')),
    scope_label TEXT NOT NULL,
    lookback_days INTEGER NOT NULL,
    use_display_floor INTEGER NOT NULL CHECK (use_display_floor IN (0, 1)),
    evaluated_pairs INTEGER NOT NULL DEFAULT 0,
    excluded_pairs INTEGER NOT NULL DEFAULT 0,
    below_rop_pairs INTEGER NOT NULL DEFAULT 0,
    hub_available_pairs INTEGER NOT NULL DEFAULT 0,
    persisted_lines INTEGER NOT NULL DEFAULT 0,
    total_units_suggested INTEGER NOT NULL DEFAULT 0,
    summary_message TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS reorder_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES calculation_runs(id) ON DELETE CASCADE,
    order_code TEXT NOT NULL UNIQUE,
    store_id INTEGER NOT NULL REFERENCES stores(id),
    state TEXT NOT NULL DEFAULT 'suggested' CHECK (state IN ('suggested', 'processed', 'cancelled')),
    created_at TEXT NOT NULL,
    processed_at TEXT,
    total_lines INTEGER NOT NULL DEFAULT 0,
    total_units INTEGER NOT NULL DEFAULT 0,
    total_cost REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS reorder_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id INTEGER NOT NULL REFERENCES reorder_orders(id) ON DELETE CASCADE,
    run_id INTEGER NOT NULL REFERENCES calculation_runs(id) ON DELETE CASCADE,
    store_id INTEGER NOT NULL REFERENCES stores(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    days_with_stock INTEGER NOT NULL,
    total_valid_sales INTEGER NOT NULL,
    daily_demand REAL NOT NULL,
    lead_time_days INTEGER NOT NULL,
    safety_stock_days INTEGER NOT NULL,
    ideal_coverage_days INTEGER NOT NULL,
    safety_stock REAL NOT NULL,
    base_rop REAL NOT NULL,
    display_min_qty INTEGER NOT NULL,
    reorder_point REAL NOT NULL,
    effective_factor REAL NOT NULL,
    factor_source TEXT NOT NULL,
    ideal_inventory REAL NOT NULL,
    target_ceiling REAL NOT NULL,
    store_on_hand INTEGER NOT NULL,
    store_in_transit INTEGER NOT NULL,
    effective_store_stock INTEGER NOT NULL,
    hub_available_before INTEGER NOT NULL,
    raw_suggested_qty INTEGER NOT NULL,
    allocated_qty INTEGER NOT NULL,
    scarcity_adjusted INTEGER NOT NULL DEFAULT 0 CHECK (scarcity_adjusted IN (0, 1)),
    trace_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stock_transfers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transfer_code TEXT NOT NULL UNIQUE,
    order_id INTEGER NOT NULL REFERENCES reorder_orders(id),
    store_id INTEGER NOT NULL REFERENCES stores(id),
    state TEXT NOT NULL DEFAULT 'ready' CHECK (state IN ('ready', 'done', 'cancelled')),
    created_at TEXT NOT NULL,
    completed_at TEXT,
    total_units INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS stock_transfer_lines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    transfer_id INTEGER NOT NULL REFERENCES stock_transfers(id) ON DELETE CASCADE,
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0)
);

CREATE TABLE IF NOT EXISTS stock_commitments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id INTEGER NOT NULL REFERENCES products(id),
    store_id INTEGER NOT NULL REFERENCES stores(id),
    order_id INTEGER NOT NULL REFERENCES reorder_orders(id),
    line_id INTEGER NOT NULL REFERENCES reorder_lines(id),
    transfer_id INTEGER REFERENCES stock_transfers(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    state TEXT NOT NULL DEFAULT 'reserved' CHECK (state IN ('reserved', 'linked', 'done', 'released')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exclusion_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES calculation_runs(id) ON DELETE CASCADE,
    store_id INTEGER NOT NULL REFERENCES stores(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    rule_scope TEXT NOT NULL,
    reason TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sales_store_prod_date
    ON daily_sales_history (store_id, product_id, sale_date);
CREATE INDEX IF NOT EXISTS idx_commitments_prod_state
    ON stock_commitments (product_id, state);
CREATE INDEX IF NOT EXISTS idx_commitments_order
    ON stock_commitments (order_id, state);
CREATE INDEX IF NOT EXISTS idx_reorder_lines_order
    ON reorder_lines (order_id);
CREATE INDEX IF NOT EXISTS idx_exclusion_audit_run
    ON exclusion_audit_log (run_id);
"""


def get_connection(db_path: str | Path) -> sqlite3.Connection:
    """Open a SQLite connection configured with row factory and foreign keys."""
    path_str = str(db_path)
    if path_str != ":memory:":
        Path(path_str).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path_str)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """Create all tables and indexes if they do not exist."""
    conn.executescript(SCHEMA_SQL)
    conn.commit()
