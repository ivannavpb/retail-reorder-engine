"""Deterministic synthetic retail dataset generator for NovaRetail (clean-room)."""

from __future__ import annotations

import random
import sqlite3
from datetime import date, timedelta

from .database import init_schema

DEFAULT_REFERENCE_DATE = date(2026, 11, 15)


def seed_demo_database(
    conn: sqlite3.Connection,
    reference_date: date = DEFAULT_REFERENCE_DATE,
    seed: int = 42,
) -> dict[str, int]:
    """Reset and populate the database with a realistic fictional NovaRetail dataset.

    The dataset intentionally covers key supply-chain scenarios:
    - Multi-route stores with distinct lead times, safety buffers, and capacity caps.
    - Stockout windows in sales history (to test stockout-adjusted daily demand).
    - Configured holidays excluded from demand averages.
    - Multi-level factor hierarchy (SKU-Store > Store-Category > Category > Store).
    - Scarce Central Hub inventory triggering proportional anti-over-allocation.
    - Out-of-stock hub SKUs, healthy/in-transit store stock, inactive SKUs, and exclusion rules.
    """
    init_schema(conn)
    rng = random.Random(seed)

    # Clear existing records in FK-safe order
    tables_to_clear = [
        "stock_commitments",
        "stock_transfer_lines",
        "stock_transfers",
        "reorder_lines",
        "reorder_orders",
        "exclusion_audit_log",
        "calculation_runs",
        "daily_sales_history",
        "store_inventory",
        "central_hub_inventory",
        "exclusion_rules",
        "excluded_holidays",
        "sku_store_factors",
        "store_category_factors",
        "products",
        "categories",
        "stores",
        "routes",
    ]
    for table in tables_to_clear:
        conn.execute(f"DELETE FROM {table}")

    # 1. Dispatch routes
    routes = [
        ("R-MET", "Ruta Metropolitana", 4),
        ("R-REG", "Ruta Regional", 7),
        ("R-EXP", "Ruta Interior", 10),
    ]
    conn.executemany(
        "INSERT INTO routes (code, name, default_lead_time_days) VALUES (?, ?, ?)",
        routes,
    )
    route_ids = {
        row["code"]: row["id"]
        for row in conn.execute("SELECT id, code FROM routes").fetchall()
    }

    # 2. Fictional NovaRetail stores
    stores = [
        ("ST-01", "Nova Centro", route_ids["R-MET"], "A", 4, 8, 30, 1.25, 220, 1),
        ("ST-02", "Nova Norte", route_ids["R-MET"], "A", 4, 8, 30, 1.15, 200, 1),
        ("ST-03", "Nova Este", route_ids["R-REG"], "B", 7, 10, 30, 1.00, 150, 1),
        ("ST-04", "Nova Oeste", route_ids["R-REG"], "B", 7, 10, 30, 0.95, 140, 1),
        ("ST-05", "Nova Sur", route_ids["R-EXP"], "B", 10, 12, 30, 1.05, 160, 1),
        ("ST-06", "Nova Express", route_ids["R-EXP"], "C", 10, 10, 25, 0.80, 90, 1),
    ]
    conn.executemany(
        """
        INSERT INTO stores (
            code, name, route_id, store_tier, lead_time_days,
            safety_stock_days, ideal_coverage_days, store_factor,
            max_capacity_units, is_active
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        stores,
    )
    store_rows = conn.execute("SELECT id, code, store_tier FROM stores").fetchall()
    store_ids = {r["code"]: r["id"] for r in store_rows}

    # 3. Product categories (HOME leaves default_factor NULL so store_factor applies)
    categories = [
        ("AUDIO", "Audio & Accesorios", 1.10),
        ("SMART", "Dispositivos Inteligentes", 1.20),
        ("HOME", "Hogar Conectado", None),
        ("ENERGY", "Carga y Energía", 1.15),
    ]
    conn.executemany(
        "INSERT INTO categories (code, name, default_factor) VALUES (?, ?, ?)",
        categories,
    )
    cat_ids = {
        r["code"]: r["id"]
        for r in conn.execute("SELECT id, code FROM categories").fetchall()
    }

    # 4. Fictional catalog (20 SKUs)
    # tuple: (sku, name, cat_code, unit_cost, display_min_qty, is_active, hub_qty, bin_loc, base_daily_velocity)
    catalog = [
        ("NR-AUD-01", "Audífonos Inalámbricos Nova Air", "AUDIO", 28.0, 4, 1, 140, "CD-A01", 1.4),
        ("NR-AUD-02", "Parlante Portátil Pulse Mini", "AUDIO", 35.0, 3, 1, 18, "CD-A02", 1.1),  # Scarce at hub!
        ("NR-AUD-03", "Micrófono USB Studio Compact", "AUDIO", 42.0, 2, 1, 75, "CD-A03", 0.6),
        ("NR-AUD-04", "Audífonos Over-Ear ANC Pro", "AUDIO", 68.0, 2, 1, 15, "CD-A04", 0.8),   # Scarce at hub!
        ("NR-AUD-05", "Cable Auxiliar Trenzado 2m", "AUDIO", 6.5, 5, 1, 250, "CD-A05", 1.8),
        ("NR-SMT-01", "Reloj Inteligente Nova Fit S2", "SMART", 55.0, 3, 1, 24, "CD-B01", 1.2),  # Scarce at hub!
        ("NR-SMT-02", "Banda Deportiva Active Lite", "SMART", 24.0, 4, 1, 130, "CD-B02", 1.3),
        ("NR-SMT-03", "Localizador Bluetooth TagPack", "SMART", 19.0, 4, 1, 160, "CD-B03", 1.0),
        ("NR-SMT-04", "Tablet Educativa Nova Tab 10", "SMART", 145.0, 2, 1, 0, "CD-B04", 0.5),  # Out of stock at hub!
        ("NR-SMT-05", "Lápiz Óptico Magnético Stylus", "SMART", 29.0, 2, 1, 60, "CD-B05", 0.5),
        ("NR-HOM-01", "Bombillo Wi-Fi RGB SmartGlow", "HOME", 11.0, 6, 1, 220, "CD-C01", 1.6),
        ("NR-HOM-02", "Enchufe Inteligente EcoPlug", "HOME", 14.0, 4, 1, 110, "CD-C02", 0.9),
        ("NR-HOM-03", "Cámara Interior 2K PanTilt", "HOME", 39.0, 3, 1, 22, "CD-C03", 0.9),     # Scarce at hub!
        ("NR-HOM-04", "Sensor de Puerta Zigbee", "HOME", 16.0, 3, 1, 80, "CD-C04", 0.4),
        ("NR-HOM-05", "Regleta Inteligente 4 Tomas", "HOME", 27.0, 2, 1, 65, "CD-C05", 0.6),
        ("NR-ENR-01", "Cargador GaN 65W Dual USB-C", "ENERGY", 31.0, 4, 1, 150, "CD-D01", 1.5),
        ("NR-ENR-02", "PowerBank 20.000mAh FastCharge", "ENERGY", 38.0, 3, 1, 20, "CD-D02", 1.0),  # Scarce at hub!
        ("NR-ENR-03", "Base de Carga Inalámbrica 3en1", "ENERGY", 33.0, 2, 1, 90, "CD-D03", 0.7),
        ("NR-ENR-04", "Cable USB-C 100W Reforzado", "ENERGY", 9.0, 6, 1, 300, "CD-D04", 2.0),
        ("NR-ENR-05", "Adaptador Viajero Legacy V1", "ENERGY", 15.0, 2, 0, 40, "CD-D05", 0.3),  # Inactive / Discontinued
    ]

    for sku, name, cat_code, cost, disp_min, active, _hub_qty, _bin_loc, _vel in catalog:
        conn.execute(
            """
            INSERT INTO products (sku, name, category_id, unit_cost, display_min_qty, is_active)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (sku, name, cat_ids[cat_code], cost, disp_min, active),
        )

    prod_ids = {
        r["sku"]: r["id"]
        for r in conn.execute("SELECT id, sku FROM products").fetchall()
    }

    for sku, _name, _cat, _cost, _disp, _active, hub_qty, bin_loc, _vel in catalog:
        conn.execute(
            """
            INSERT INTO central_hub_inventory (product_id, on_hand_qty, bin_location)
            VALUES (?, ?, ?)
            """,
            (prod_ids[sku], hub_qty, bin_loc),
        )

    # 5. Factor hierarchy overrides
    # Store-Category specific overrides
    conn.executemany(
        """
        INSERT INTO store_category_factors (store_id, category_id, factor)
        VALUES (?, ?, ?)
        """,
        [
            (store_ids["ST-01"], cat_ids["SMART"], 1.40),
            (store_ids["ST-02"], cat_ids["AUDIO"], 1.30),
            (store_ids["ST-06"], cat_ids["HOME"], 0.70),
        ],
    )
    # SKU-Store highest precedence overrides
    conn.executemany(
        """
        INSERT INTO sku_store_factors (store_id, product_id, factor)
        VALUES (?, ?, ?)
        """,
        [
            (store_ids["ST-01"], prod_ids["NR-AUD-01"], 1.50),
            (store_ids["ST-03"], prod_ids["NR-ENR-01"], 1.35),
        ],
    )

    # 6. Excluded holidays (within the 60-day lookback window)
    holiday_1 = (reference_date - timedelta(days=14)).isoformat()
    holiday_2 = (reference_date - timedelta(days=34)).isoformat()
    conn.executemany(
        "INSERT INTO excluded_holidays (holiday_date, description) VALUES (?, ?)",
        [
            (holiday_1, "Feriado Nacional - Día de Cierre"),
            (holiday_2, "Jornada de Inventario General"),
        ],
    )
    holiday_set = {holiday_1, holiday_2}

    # 7. Active exclusion rules
    conn.executemany(
        """
        INSERT INTO exclusion_rules (scope, store_id, product_id, category_id, reason, is_active)
        VALUES (?, ?, ?, ?, ?, 1)
        """,
        [
            (
                "store_category",
                store_ids["ST-06"],
                None,
                cat_ids["HOME"],
                "Formato Express sin exhibición para línea Hogar Conectado",
            ),
            (
                "store_sku",
                store_ids["ST-04"],
                prod_ids["NR-AUD-03"],
                None,
                "SKU en rotación de vitrina temporal en Nova Oeste",
            ),
            (
                "global_sku",
                None,
                prod_ids["NR-HOM-04"],
                None,
                "SKU pausado temporalmente por actualización de empaque",
            ),
        ],
    )

    # 8. Store inventory & 65 days of daily sales history (including realistic stockouts)
    tier_multiplier = {"A": 1.30, "B": 1.00, "C": 0.65}
    sales_rows: list[tuple[int, int, str, int, int]] = []
    inv_rows: list[tuple[int, int, int, int]] = []

    for s_idx, s_row in enumerate(store_rows):
        sid = s_row["id"]
        t_mult = tier_multiplier[s_row["store_tier"]]

        for p_idx, (sku, _name, _cat, _cost, disp_min, _active, _hub_qty, _bin, base_vel) in enumerate(catalog):
            pid = prod_ids[sku]
            expected_daily = max(0.2, base_vel * t_mult * rng.uniform(0.85, 1.15))

            # Intentionally create a realistic stockout period for ~30% of pairs
            has_stockout_window = (s_idx + p_idx) % 3 == 0
            stockout_start = 18 + (p_idx % 10)
            stockout_end = stockout_start + 12

            for day_offset in range(65, 0, -1):
                day_str = (reference_date - timedelta(days=day_offset)).isoformat()
                if day_str in holiday_set:
                    # Holiday: zero sales and store closed
                    sales_rows.append((sid, pid, day_str, 0, 10))
                    continue

                if has_stockout_window and stockout_start <= day_offset <= stockout_end:
                    # Out of stock during this window -> must NOT drag down daily demand
                    sales_rows.append((sid, pid, day_str, 0, 0))
                    continue

                # Poisson-like discrete draw
                sold = max(0, int(round(rng.gauss(expected_daily, max(0.4, expected_daily * 0.45)))))
                closing = rng.randint(4, 30)
                sales_rows.append((sid, pid, day_str, sold, closing))

            # Craft varied current store inventory states:
            # - Low stock / stockout -> triggers reorder
            # - Healthy stock -> no reorder needed (prevents overstock)
            # - Low on-hand + in-transit -> demonstrates effective stock = on_hand + in_transit
            scenario_mod = (s_idx * 5 + p_idx) % 7
            if scenario_mod in (0, 1, 2):
                # Below ROP: needs replenishment
                on_hand = rng.randint(0, max(2, disp_min + 2))
                in_transit = 0
            elif scenario_mod == 3:
                # Very low on-hand, small in-transit (still below ROP)
                on_hand = rng.randint(1, 3)
                in_transit = rng.randint(2, 4)
            elif scenario_mod == 4:
                # Low on-hand, LARGE in-transit (covers demand -> no reorder!)
                on_hand = rng.randint(2, 5)
                in_transit = int(round(expected_daily * 35)) + disp_min + 5
            else:
                # Healthy stock above ROP -> no reorder
                on_hand = int(round(expected_daily * 32)) + disp_min + 8
                in_transit = 0

            inv_rows.append((sid, pid, on_hand, in_transit))

    conn.executemany(
        """
        INSERT INTO store_inventory (store_id, product_id, on_hand_qty, in_transit_qty)
        VALUES (?, ?, ?, ?)
        """,
        inv_rows,
    )
    conn.executemany(
        """
        INSERT INTO daily_sales_history (store_id, product_id, sale_date, units_sold, closing_stock)
        VALUES (?, ?, ?, ?, ?)
        """,
        sales_rows,
    )
    conn.commit()

    return {
        "routes": len(routes),
        "stores": len(stores),
        "categories": len(categories),
        "products": len(catalog),
        "sales_rows": len(sales_rows),
        "inventory_rows": len(inv_rows),
    }
