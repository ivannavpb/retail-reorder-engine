"""Virtual stock commitment lifecycle and internal transfer workflow."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime


def _utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


class CommitmentError(ValueError):
    """Raised when a commitment or transfer state transition is invalid."""


def process_order_to_transfer(conn: sqlite3.Connection, order_id: int) -> int:
    """Convert a 'suggested' reorder order into a 'ready' internal transfer.

    State transitions:
    - reorder_orders: suggested -> processed
    - stock_commitments: reserved -> linked (attached to new transfer_id)
    - store_inventory: in_transit_qty += transferred_qty
    - central_hub_inventory: validated live against other active commitments
    """
    now_iso = _utc_now_iso()
    order = conn.execute(
        """
        SELECT o.id, o.order_code, o.store_id, o.state, s.code AS store_code
        FROM reorder_orders o
        JOIN stores s ON s.id = o.store_id
        WHERE o.id = ?
        """,
        (order_id,),
    ).fetchone()
    if not order:
        raise CommitmentError(f"Order {order_id} not found.")
    if order["state"] != "suggested":
        raise CommitmentError(
            f"Order {order['order_code']} cannot be processed from state '{order['state']}'."
        )

    lines = conn.execute(
        """
        SELECT rl.id AS line_id, rl.product_id, rl.allocated_qty, p.sku
        FROM reorder_lines rl
        JOIN products p ON p.id = rl.product_id
        WHERE rl.order_id = ?
        ORDER BY rl.id
        """,
        (order_id,),
    ).fetchall()
    if not lines:
        raise CommitmentError(f"Order {order['order_code']} has no lines to transfer.")

    conn.execute("SAVEPOINT sp_process_order")
    try:
        transfer_lines: list[tuple[int, int, int]] = []  # (line_id, product_id, qty)
        for line in lines:
            pid = int(line["product_id"])
            req_qty = int(line["allocated_qty"])

            hub_row = conn.execute(
                "SELECT on_hand_qty FROM central_hub_inventory WHERE product_id = ?",
                (pid,),
            ).fetchone()
            physical_hub = int(hub_row["on_hand_qty"]) if hub_row else 0

            # Active commitments belonging to OTHER orders
            other_row = conn.execute(
                """
                SELECT COALESCE(SUM(quantity), 0) AS qty
                FROM stock_commitments
                WHERE product_id = ?
                  AND state IN ('reserved', 'linked')
                  AND order_id != ?
                """,
                (pid, order_id),
            ).fetchone()
            other_committed = int(other_row["qty"])
            available_now = max(0, physical_hub - other_committed)
            final_qty = min(req_qty, available_now)
            if final_qty > 0:
                transfer_lines.append((int(line["line_id"]), pid, final_qty))

        if not transfer_lines:
            raise CommitmentError(
                f"No hay inventario físico disponible en CD para procesar {order['order_code']}."
            )

        total_units = sum(q for _, _, q in transfer_lines)
        transfer_code = f"TRF-{order['id']:04d}-{order['store_code']}"
        trf_cur = conn.execute(
            """
            INSERT INTO stock_transfers (
                transfer_code, order_id, store_id, state, created_at, total_units
            ) VALUES (?, ?, ?, 'ready', ?, ?)
            """,
            (transfer_code, order_id, order["store_id"], now_iso, total_units),
        )
        transfer_id = int(trf_cur.lastrowid)

        for line_id, pid, qty in transfer_lines:
            conn.execute(
                """
                INSERT INTO stock_transfer_lines (transfer_id, product_id, quantity)
                VALUES (?, ?, ?)
                """,
                (transfer_id, pid, qty),
            )
            conn.execute(
                """
                UPDATE stock_commitments
                SET state = 'linked', transfer_id = ?, quantity = ?, updated_at = ?
                WHERE line_id = ? AND state = 'reserved'
                """,
                (transfer_id, qty, now_iso, line_id),
            )
            conn.execute(
                """
                INSERT INTO store_inventory (store_id, product_id, on_hand_qty, in_transit_qty)
                VALUES (?, ?, 0, ?)
                ON CONFLICT(store_id, product_id)
                DO UPDATE SET in_transit_qty = in_transit_qty + excluded.in_transit_qty
                """,
                (order["store_id"], pid, qty),
            )

        # Release any reserved commitments on lines that had zero live stock
        conn.execute(
            """
            UPDATE stock_commitments
            SET state = 'released', updated_at = ?
            WHERE order_id = ? AND state = 'reserved'
            """,
            (now_iso, order_id),
        )
        conn.execute(
            """
            UPDATE reorder_orders
            SET state = 'processed', processed_at = ?, total_units = ?
            WHERE id = ?
            """,
            (now_iso, total_units, order_id),
        )

        conn.execute("RELEASE SAVEPOINT sp_process_order")
        conn.commit()
        return transfer_id
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sp_process_order")
        conn.execute("RELEASE SAVEPOINT sp_process_order")
        raise


def complete_transfer(conn: sqlite3.Connection, transfer_id: int) -> None:
    """Confirm physical receipt of an internal transfer at the destination store.

    State transitions:
    - stock_transfers: ready -> done
    - stock_commitments: linked -> done
    - central_hub_inventory: on_hand_qty -= qty
    - store_inventory: in_transit_qty -= qty, on_hand_qty += qty
    """
    now_iso = _utc_now_iso()
    transfer = conn.execute(
        "SELECT id, transfer_code, store_id, state FROM stock_transfers WHERE id = ?",
        (transfer_id,),
    ).fetchone()
    if not transfer:
        raise CommitmentError(f"Transfer {transfer_id} not found.")
    if transfer["state"] != "ready":
        raise CommitmentError(
            f"Transfer {transfer['transfer_code']} cannot be completed from state '{transfer['state']}'."
        )

    lines = conn.execute(
        "SELECT product_id, quantity FROM stock_transfer_lines WHERE transfer_id = ?",
        (transfer_id,),
    ).fetchall()

    conn.execute("SAVEPOINT sp_complete_transfer")
    try:
        for line in lines:
            pid = int(line["product_id"])
            qty = int(line["quantity"])
            conn.execute(
                """
                UPDATE central_hub_inventory
                SET on_hand_qty = MAX(0, on_hand_qty - ?)
                WHERE product_id = ?
                """,
                (qty, pid),
            )
            conn.execute(
                """
                UPDATE store_inventory
                SET in_transit_qty = MAX(0, in_transit_qty - ?),
                    on_hand_qty = on_hand_qty + ?
                WHERE store_id = ? AND product_id = ?
                """,
                (qty, qty, transfer["store_id"], pid),
            )

        conn.execute(
            """
            UPDATE stock_commitments
            SET state = 'done', updated_at = ?
            WHERE transfer_id = ? AND state = 'linked'
            """,
            (now_iso, transfer_id),
        )
        conn.execute(
            """
            UPDATE stock_transfers
            SET state = 'done', completed_at = ?
            WHERE id = ?
            """,
            (now_iso, transfer_id),
        )
        conn.execute("RELEASE SAVEPOINT sp_complete_transfer")
        conn.commit()
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sp_complete_transfer")
        conn.execute("RELEASE SAVEPOINT sp_complete_transfer")
        raise


def cancel_order(conn: sqlite3.Connection, order_id: int) -> None:
    """Cancel a 'suggested' order and release all its reserved virtual commitments."""
    now_iso = _utc_now_iso()
    order = conn.execute(
        "SELECT id, order_code, state FROM reorder_orders WHERE id = ?",
        (order_id,),
    ).fetchone()
    if not order:
        raise CommitmentError(f"Order {order_id} not found.")
    if order["state"] != "suggested":
        raise CommitmentError(
            f"Only 'suggested' orders can be cancelled directly (current: '{order['state']}')."
        )

    conn.execute(
        """
        UPDATE stock_commitments
        SET state = 'released', updated_at = ?
        WHERE order_id = ? AND state = 'reserved'
        """,
        (now_iso, order_id),
    )
    conn.execute(
        "UPDATE reorder_orders SET state = 'cancelled' WHERE id = ?",
        (order_id,),
    )
    conn.commit()


def cancel_transfer(conn: sqlite3.Connection, transfer_id: int) -> None:
    """Cancel a 'ready' transfer, release linked commitments, and revert in-transit stock."""
    now_iso = _utc_now_iso()
    transfer = conn.execute(
        "SELECT id, transfer_code, order_id, store_id, state FROM stock_transfers WHERE id = ?",
        (transfer_id,),
    ).fetchone()
    if not transfer:
        raise CommitmentError(f"Transfer {transfer_id} not found.")
    if transfer["state"] != "ready":
        raise CommitmentError(
            f"Transfer {transfer['transfer_code']} cannot be cancelled from state '{transfer['state']}'."
        )

    lines = conn.execute(
        "SELECT product_id, quantity FROM stock_transfer_lines WHERE transfer_id = ?",
        (transfer_id,),
    ).fetchall()

    conn.execute("SAVEPOINT sp_cancel_transfer")
    try:
        for line in lines:
            conn.execute(
                """
                UPDATE store_inventory
                SET in_transit_qty = MAX(0, in_transit_qty - ?)
                WHERE store_id = ? AND product_id = ?
                """,
                (int(line["quantity"]), transfer["store_id"], int(line["product_id"])),
            )
        conn.execute(
            """
            UPDATE stock_commitments
            SET state = 'released', updated_at = ?
            WHERE transfer_id = ? AND state = 'linked'
            """,
            (now_iso, transfer_id),
        )
        conn.execute(
            "UPDATE stock_transfers SET state = 'cancelled' WHERE id = ?",
            (transfer_id,),
        )
        conn.execute(
            "UPDATE reorder_orders SET state = 'cancelled' WHERE id = ?",
            (transfer["order_id"],),
        )
        conn.execute("RELEASE SAVEPOINT sp_cancel_transfer")
        conn.commit()
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sp_cancel_transfer")
        conn.execute("RELEASE SAVEPOINT sp_cancel_transfer")
        raise
