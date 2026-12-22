"""Shared pytest fixtures for the reorder point engine test suite."""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta

import pytest

from reorder_engine.database import get_connection, init_schema
from reorder_engine.seed import DEFAULT_REFERENCE_DATE, seed_demo_database


@pytest.fixture()
def db_conn() -> sqlite3.Connection:
    conn = get_connection(":memory:")
    init_schema(conn)
    yield conn
    conn.close()


@pytest.fixture()
def seeded_conn() -> sqlite3.Connection:
    conn = get_connection(":memory:")
    seed_demo_database(conn, reference_date=DEFAULT_REFERENCE_DATE)
    yield conn
    conn.close()


def insert_sales_series(
    conn: sqlite3.Connection,
    store_id: int,
    product_id: int,
    reference_date: date,
    entries: list[tuple[int, int, int]],
) -> None:
    """Insert sales rows given list of (days_before_ref, units_sold, closing_stock)."""
    conn.executemany(
        """
        INSERT INTO daily_sales_history (store_id, product_id, sale_date, units_sold, closing_stock)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            (
                store_id,
                product_id,
                (reference_date - timedelta(days=offset)).isoformat(),
                sold,
                closing,
            )
            for offset, sold, closing in entries
        ],
    )
    conn.commit()
