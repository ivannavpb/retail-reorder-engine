"""Command-line interface to seed, execute, and inspect the reorder engine."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from reorder_engine.analytics import fetch_active_orders_df, fetch_hub_availability_df  # noqa: E402
from reorder_engine.config import GlobalEngineConfig  # noqa: E402
from reorder_engine.database import get_connection, init_schema  # noqa: E402
from reorder_engine.engine import run_reorder_calculation  # noqa: E402
from reorder_engine.seed import DEFAULT_REFERENCE_DATE, seed_demo_database  # noqa: E402

DEFAULT_DB = ROOT_DIR / "data" / "novaretail.db"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="NovaRetail Multi-Store Reorder Point Engine CLI"
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=DEFAULT_DB,
        help="Path to SQLite database file (default: data/novaretail.db)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("seed", help="Reset and populate synthetic NovaRetail data")

    run_p = sub.add_parser("run", help="Run the reorder point calculation engine")
    run_p.add_argument("--lookback-days", type=int, default=60)
    run_p.add_argument("--no-display-floor", action="store_true")

    sub.add_parser("status", help="Show active store orders and Central Hub commitments")

    args = parser.parse_args()
    conn = get_connection(args.db)
    try:
        init_schema(conn)
        if args.command == "seed":
            counts = seed_demo_database(conn, reference_date=DEFAULT_REFERENCE_DATE)
            print("Seeded NovaRetail synthetic dataset:", counts)
            return 0

        if args.command == "run":
            result = run_reorder_calculation(
                conn,
                GlobalEngineConfig(
                    lookback_days=args.lookback_days,
                    use_display_floor=not args.no_display_floor,
                    reference_date=DEFAULT_REFERENCE_DATE,
                ),
            )
            print(f"Run #{result.run_id} [{result.status}]")
            print(result.summary_message)
            print("Funnel:", result.funnel.to_dict())
            return 0

        if args.command == "status":
            orders = fetch_active_orders_df(conn)
            hub = fetch_hub_availability_df(conn)
            print("=== Pedidos Activos ===")
            print(orders[["order_code", "store_name", "state", "total_lines", "total_units", "total_cost"]].to_string(index=False) if not orders.empty else "Sin pedidos activos.")
            print("\n=== Top 10 SKUs Comprometidos en CD ===")
            print(hub[["sku", "physical_qty", "reserved_qty", "linked_qty", "available_qty"]].head(10).to_string(index=False))
            return 0
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
