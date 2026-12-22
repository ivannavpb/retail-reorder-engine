"""Core set-based SQL + Python Reorder Point (ROP) calculation engine.

Key engineering principles:
1. Stockout-adjusted & holiday-excluded daily demand over a configurable lookback window.
2. Cascading factor hierarchy with full provenance:
   SKU-Store > Store-Category > Category > Store > Default (1.0).
3. Zero-Waste DB staging: evaluates all store-SKU combinations inside a SQL TEMP TABLE
   and persists only actionable lines (needs_reorder=True AND allocated_qty > 0).
4. Anti-over-allocation via virtual commitments and proportional Largest Remainder
   allocation when Central Hub stock is scarce.
5. Safe rollback/no-op semantics when a scoped run yields zero actionable lines,
   preserving existing suggestions and commitments intact.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta

from .config import GlobalEngineConfig


@dataclass(frozen=True)
class FunnelMetrics:
    """Diagnostic counts explaining how evaluated pairs narrowed down to persisted lines."""

    evaluated_pairs: int = 0
    excluded_pairs: int = 0
    below_rop_pairs: int = 0
    hub_available_pairs: int = 0
    persisted_lines: int = 0
    total_units_suggested: int = 0

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass(frozen=True)
class CalculationResult:
    """Result summary returned by a single reorder point calculation run."""

    run_id: int
    status: str  # 'completed' | 'no_changes'
    order_ids: list[int]
    funnel: FunnelMetrics
    summary_message: str


def _utc_now_iso() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _infer_reference_date(conn: sqlite3.Connection) -> date:
    row = conn.execute("SELECT MAX(sale_date) AS max_date FROM daily_sales_history").fetchone()
    if row and row["max_date"]:
        return date.fromisoformat(row["max_date"]) + timedelta(days=1)
    return date.today()


def _largest_remainder_allocate(
    demands: dict[int, int],
    available_qty: int,
) -> dict[int, int]:
    """Allocate scarce integer stock proportionally without exceeding available_qty or demand.

    Uses the Largest Remainder (Hamilton) method with deterministic tie-breaking
    (higher fractional remainder, then higher raw demand, then lower key ID).
    """
    if available_qty <= 0 or not demands:
        return {key: 0 for key in demands}

    total_demand = sum(demands.values())
    if total_demand <= 0:
        return {key: 0 for key in demands}
    if total_demand <= available_qty:
        return dict(demands)

    exact_shares = {
        key: (available_qty * qty) / total_demand
        for key, qty in demands.items()
    }
    floors = {
        key: min(demands[key], int(math.floor(share)))
        for key, share in exact_shares.items()
    }
    allocated = dict(floors)
    remaining = available_qty - sum(allocated.values())

    if remaining > 0:
        ranked_keys = sorted(
            demands.keys(),
            key=lambda k: (
                -(exact_shares[k] - floors[k]),
                -demands[k],
                k,
            ),
        )
        for key in ranked_keys:
            if remaining <= 0:
                break
            if allocated[key] < demands[key]:
                allocated[key] += 1
                remaining -= 1

    return allocated


def _build_no_lines_reason(funnel: FunnelMetrics) -> str:
    """Explain in plain Spanish why a run produced no actionable replenishment lines."""
    if funnel.evaluated_pairs <= 0:
        detail = (
            "No existen combinaciones tienda-producto activas dentro del filtro seleccionado."
        )
    elif funnel.evaluated_pairs == funnel.excluded_pairs:
        detail = (
            "Todos los productos evaluados fueron excluidos por estado inactivo o reglas de exclusión."
        )
    elif funnel.below_rop_pairs <= 0:
        detail = (
            "Ningún producto está por debajo de su punto de reorden: las tiendas tienen cobertura suficiente."
        )
    elif funnel.hub_available_pairs <= 0:
        detail = (
            "Existen productos bajo punto de reorden, pero no hay stock disponible en el Centro de Distribución."
        )
    else:
        detail = "El reparto con topes de capacidad y disponibilidad no dejó líneas mayores a cero."

    return (
        f"Sin cambios: {detail} Se conservaron las sugerencias y compromisos previos. "
        f"(Evaluados: {funnel.evaluated_pairs} | Excluidos: {funnel.excluded_pairs} | "
        f"Bajo PR: {funnel.below_rop_pairs} | Con stock CD: {funnel.hub_available_pairs})"
    )


def _format_in_clause(values: Iterable[int]) -> tuple[str, list[int]]:
    items = sorted({int(v) for v in values})
    if not items:
        return "(NULL)", []
    placeholders = ",".join("?" for _ in items)
    return f"({placeholders})", items


def run_reorder_calculation(
    conn: sqlite3.Connection,
    config: GlobalEngineConfig | None = None,
    *,
    store_ids: Iterable[int] | None = None,
    route_ids: Iterable[int] | None = None,
    category_ids: Iterable[int] | None = None,
    product_ids: Iterable[int] | None = None,
    scope_label: str = "Cálculo general",
) -> CalculationResult:
    """Execute the full reorder point calculation pipeline and persist actionable orders."""
    cfg = config or GlobalEngineConfig()
    cfg.validate()

    ref_date = cfg.reference_date or _infer_reference_date(conn)
    window_start = ref_date - timedelta(days=cfg.lookback_days)
    now_iso = _utc_now_iso()

    # Resolve target store IDs
    store_query = "SELECT id, code, name, max_capacity_units FROM stores WHERE is_active = 1"
    store_params: list[int] = []
    if store_ids is not None:
        clause, params = _format_in_clause(store_ids)
        store_query += f" AND id IN {clause}"
        store_params.extend(params)
    if route_ids is not None:
        clause, params = _format_in_clause(route_ids)
        store_query += f" AND route_id IN {clause}"
        store_params.extend(params)
    store_query += " ORDER BY id"

    target_stores = conn.execute(store_query, store_params).fetchall()
    target_store_ids = [r["id"] for r in target_stores]
    store_caps = {r["id"]: int(r["max_capacity_units"]) for r in target_stores}
    store_codes = {r["id"]: r["code"] for r in target_stores}

    # Resolve target product IDs (includes inactive so exclusion audit captures them)
    prod_query = "SELECT id, sku, name, unit_cost FROM products WHERE 1=1"
    prod_params: list[int] = []
    if category_ids is not None:
        clause, params = _format_in_clause(category_ids)
        prod_query += f" AND category_id IN {clause}"
        prod_params.extend(params)
    if product_ids is not None:
        clause, params = _format_in_clause(product_ids)
        prod_query += f" AND id IN {clause}"
        prod_params.extend(params)
    prod_query += " ORDER BY id"

    target_products = conn.execute(prod_query, prod_params).fetchall()
    target_product_ids = [r["id"] for r in target_products]
    product_costs = {r["id"]: float(r["unit_cost"]) for r in target_products}

    if not target_store_ids or not target_product_ids:
        empty_funnel = FunnelMetrics()
        msg = _build_no_lines_reason(empty_funnel)
        cur = conn.execute(
            """
            INSERT INTO calculation_runs (
                run_at, reference_date, status, scope_label, lookback_days,
                use_display_floor, summary_message
            ) VALUES (?, ?, 'no_changes', ?, ?, ?, ?)
            """,
            (
                now_iso,
                ref_date.isoformat(),
                scope_label,
                cfg.lookback_days,
                1 if cfg.use_display_floor else 0,
                msg,
            ),
        )
        conn.commit()
        return CalculationResult(
            run_id=int(cur.lastrowid),
            status="no_changes",
            order_ids=[],
            funnel=empty_funnel,
            summary_message=msg,
        )

    store_in_sql, store_in_params = _format_in_clause(target_store_ids)
    prod_in_sql, prod_in_params = _format_in_clause(target_product_ids)
    use_display_int = 1 if cfg.use_display_floor else 0

    # Transactional savepoint ensures rollback preserves previous suggestions on no-op
    conn.execute("SAVEPOINT sp_reorder_run")
    try:
        # 1. Release existing 'suggested' orders & 'reserved' commitments ONLY for target stores
        old_orders = conn.execute(
            f"""
            SELECT id FROM reorder_orders
            WHERE state = 'suggested' AND store_id IN {store_in_sql}
            """,
            store_in_params,
        ).fetchall()
        old_order_ids = [r["id"] for r in old_orders]
        if old_order_ids:
            old_in_sql, old_in_params = _format_in_clause(old_order_ids)
            conn.execute(
                f"""
                UPDATE stock_commitments
                SET state = 'released', updated_at = ?
                WHERE state = 'reserved' AND order_id IN {old_in_sql}
                """,
                [now_iso, *old_in_params],
            )
            conn.execute(
                f"""
                UPDATE reorder_orders
                SET state = 'cancelled'
                WHERE id IN {old_in_sql}
                """,
                old_in_params,
            )

        # 2. Build Zero-Waste TEMP TABLE with set-based SQL demand, factor hierarchy & ROP math
        conn.execute("DROP TABLE IF EXISTS tmp_reorder_candidates")
        conn.execute(
            f"""
            CREATE TEMP TABLE tmp_reorder_candidates AS
            WITH valid_sales AS (
                SELECT
                    h.store_id,
                    h.product_id,
                    COUNT(*) AS days_with_stock,
                    COALESCE(SUM(h.units_sold), 0) AS total_valid_sales
                FROM daily_sales_history h
                LEFT JOIN excluded_holidays eh
                    ON eh.holiday_date = h.sale_date
                WHERE h.store_id IN {store_in_sql}
                  AND h.product_id IN {prod_in_sql}
                  AND h.sale_date >= ?
                  AND h.sale_date < ?
                  AND eh.id IS NULL
                  AND (h.closing_stock > 0 OR h.units_sold > 0)
                GROUP BY h.store_id, h.product_id
            ),
            active_commitments AS (
                SELECT
                    product_id,
                    COALESCE(SUM(quantity), 0) AS committed_qty
                FROM stock_commitments
                WHERE state IN ('reserved', 'linked')
                GROUP BY product_id
            ),
            base_pairs AS (
                SELECT
                    s.id AS store_id,
                    s.code AS store_code,
                    s.name AS store_name,
                    p.id AS product_id,
                    p.sku AS sku,
                    p.name AS product_name,
                    p.category_id AS category_id,
                    c.name AS category_name,
                    p.is_active AS product_is_active,
                    COALESCE(s.lead_time_days, ?) AS lead_time_days,
                    COALESCE(s.safety_stock_days, ?) AS safety_stock_days,
                    COALESCE(s.ideal_coverage_days, ?) AS ideal_coverage_days,
                    p.display_min_qty AS display_min_qty,
                    COALESCE(vs.days_with_stock, 0) AS days_with_stock,
                    COALESCE(vs.total_valid_sales, 0) AS total_valid_sales,
                    CASE
                        WHEN COALESCE(vs.days_with_stock, 0) > 0
                            THEN CAST(vs.total_valid_sales AS REAL) / vs.days_with_stock
                        ELSE 0.0
                    END AS daily_demand,
                    CASE
                        WHEN ssf.factor IS NOT NULL THEN ssf.factor
                        WHEN scf.factor IS NOT NULL THEN scf.factor
                        WHEN c.default_factor IS NOT NULL THEN c.default_factor
                        WHEN s.store_factor IS NOT NULL AND s.store_factor > 0 THEN s.store_factor
                        ELSE 1.0
                    END AS effective_factor,
                    CASE
                        WHEN ssf.factor IS NOT NULL THEN 'sku_store_override'
                        WHEN scf.factor IS NOT NULL THEN 'store_category_factor'
                        WHEN c.default_factor IS NOT NULL THEN 'category_factor'
                        WHEN s.store_factor IS NOT NULL AND s.store_factor > 0 THEN 'store_factor'
                        ELSE 'default'
                    END AS factor_source,
                    COALESCE(si.on_hand_qty, 0) AS store_on_hand,
                    COALESCE(si.in_transit_qty, 0) AS store_in_transit,
                    COALESCE(si.on_hand_qty, 0) + COALESCE(si.in_transit_qty, 0) AS effective_store_stock,
                    MAX(0, COALESCE(hub.on_hand_qty, 0) - COALESCE(ac.committed_qty, 0)) AS hub_available_before,
                    CASE
                        WHEN p.is_active = 0 THEN 'inactive_product'
                        WHEN er_store_sku.id IS NOT NULL THEN 'store_sku'
                        WHEN er_global_sku.id IS NOT NULL THEN 'global_sku'
                        WHEN er_store_cat.id IS NOT NULL THEN 'store_category'
                        ELSE NULL
                    END AS exclusion_scope,
                    CASE
                        WHEN p.is_active = 0 THEN 'Producto inactivo / descontinuado en catálogo'
                        WHEN er_store_sku.id IS NOT NULL THEN er_store_sku.reason
                        WHEN er_global_sku.id IS NOT NULL THEN er_global_sku.reason
                        WHEN er_store_cat.id IS NOT NULL THEN er_store_cat.reason
                        ELSE NULL
                    END AS exclusion_reason
                FROM stores s
                CROSS JOIN products p
                JOIN categories c ON c.id = p.category_id
                LEFT JOIN valid_sales vs
                    ON vs.store_id = s.id AND vs.product_id = p.id
                LEFT JOIN sku_store_factors ssf
                    ON ssf.store_id = s.id AND ssf.product_id = p.id
                LEFT JOIN store_category_factors scf
                    ON scf.store_id = s.id AND scf.category_id = p.category_id
                LEFT JOIN store_inventory si
                    ON si.store_id = s.id AND si.product_id = p.id
                LEFT JOIN central_hub_inventory hub
                    ON hub.product_id = p.id
                LEFT JOIN active_commitments ac
                    ON ac.product_id = p.id
                LEFT JOIN exclusion_rules er_store_sku
                    ON er_store_sku.is_active = 1
                   AND er_store_sku.scope = 'store_sku'
                   AND er_store_sku.store_id = s.id
                   AND er_store_sku.product_id = p.id
                LEFT JOIN exclusion_rules er_global_sku
                    ON er_global_sku.is_active = 1
                   AND er_global_sku.scope = 'global_sku'
                   AND er_global_sku.product_id = p.id
                LEFT JOIN exclusion_rules er_store_cat
                    ON er_store_cat.is_active = 1
                   AND er_store_cat.scope = 'store_category'
                   AND er_store_cat.store_id = s.id
                   AND er_store_cat.category_id = p.category_id
                WHERE s.id IN {store_in_sql}
                  AND p.id IN {prod_in_sql}
            ),
            computed AS (
                SELECT
                    bp.*,
                    (bp.daily_demand * bp.safety_stock_days) AS safety_stock,
                    (bp.daily_demand * bp.lead_time_days) + (bp.daily_demand * bp.safety_stock_days) AS base_rop,
                    CASE
                        WHEN ? = 1 THEN bp.display_min_qty
                        ELSE 0
                    END AS active_display_min,
                    (bp.daily_demand * bp.ideal_coverage_days) * bp.effective_factor AS ideal_inventory
                FROM base_pairs bp
            )
            SELECT
                c.*,
                (c.base_rop + c.active_display_min) AS reorder_point,
                (c.ideal_inventory + c.active_display_min) AS target_ceiling,
                CASE
                    WHEN c.exclusion_scope IS NULL
                     AND c.effective_store_stock <= (c.base_rop + c.active_display_min)
                     AND (c.ideal_inventory + c.active_display_min) > c.effective_store_stock
                        THEN 1
                    ELSE 0
                END AS needs_reorder
            FROM computed c
            """,
            [
                *store_in_params,
                *prod_in_params,
                window_start.isoformat(),
                ref_date.isoformat(),
                cfg.default_lead_time_days,
                cfg.default_safety_stock_days,
                cfg.default_ideal_coverage_days,
                *store_in_params,
                *prod_in_params,
                use_display_int,
            ],
        )

        # 3. Inspect staging table for funnel metrics & exclusions
        all_rows = conn.execute(
            "SELECT * FROM tmp_reorder_candidates ORDER BY store_id, product_id"
        ).fetchall()

        evaluated_pairs = len(all_rows)
        excluded_rows = [r for r in all_rows if r["exclusion_scope"] is not None]
        below_rop_rows = [r for r in all_rows if r["needs_reorder"] == 1]

        # Compute integer raw_suggested_qty = ceil(target_ceiling - effective_store_stock)
        raw_qty_by_pair: dict[tuple[int, int], int] = {}
        row_by_pair: dict[tuple[int, int], sqlite3.Row] = {}
        for row in below_rop_rows:
            gap = float(row["target_ceiling"]) - float(row["effective_store_stock"])
            raw_qty = max(0, int(math.ceil(gap)))
            if raw_qty > 0:
                key = (int(row["store_id"]), int(row["product_id"]))
                raw_qty_by_pair[key] = raw_qty
                row_by_pair[key] = row

        # 4. Apply optional per-store capacity cap (max_capacity_units)
        capped_qty_by_pair: dict[tuple[int, int], int] = dict(raw_qty_by_pair)
        capacity_capped_pairs: set[tuple[int, int]] = set()
        by_store_pairs: dict[int, dict[int, int]] = defaultdict(dict)
        for (sid, pid), qty in raw_qty_by_pair.items():
            by_store_pairs[sid][pid] = qty

        for sid, prod_demands in by_store_pairs.items():
            cap = store_caps.get(sid, 0)
            if cap > 0 and sum(prod_demands.values()) > cap:
                allocated_for_store = _largest_remainder_allocate(prod_demands, cap)
                for pid, alloc in allocated_for_store.items():
                    capped_qty_by_pair[(sid, pid)] = alloc
                    if alloc < prod_demands[pid]:
                        capacity_capped_pairs.add((sid, pid))

        # 5. Apply Central Hub anti-over-allocation across competing stores per SKU
        by_product_demands: dict[int, dict[int, int]] = defaultdict(dict)
        hub_avail_by_prod: dict[int, int] = {}
        for (sid, pid), qty in capped_qty_by_pair.items():
            if qty > 0:
                by_product_demands[pid][sid] = qty
                hub_avail_by_prod[pid] = int(row_by_pair[(sid, pid)]["hub_available_before"])

        hub_available_pairs = sum(
            1
            for (sid, pid), qty in capped_qty_by_pair.items()
            if qty > 0 and hub_avail_by_prod.get(pid, 0) > 0
        )

        allocated_by_pair: dict[tuple[int, int], int] = {}
        scarcity_adjusted_pairs: set[tuple[int, int]] = set()
        for pid, store_demands in by_product_demands.items():
            avail = hub_avail_by_prod.get(pid, 0)
            total_req = sum(store_demands.values())
            alloc_map = _largest_remainder_allocate(store_demands, avail)
            is_scarce = total_req > avail
            for sid, alloc in alloc_map.items():
                if alloc > 0:
                    allocated_by_pair[(sid, pid)] = alloc
                    if is_scarce and alloc < store_demands[sid]:
                        scarcity_adjusted_pairs.add((sid, pid))

        persisted_lines = len(allocated_by_pair)
        total_units = sum(allocated_by_pair.values())
        funnel = FunnelMetrics(
            evaluated_pairs=evaluated_pairs,
            excluded_pairs=len(excluded_rows),
            below_rop_pairs=len(raw_qty_by_pair),
            hub_available_pairs=hub_available_pairs,
            persisted_lines=persisted_lines,
            total_units_suggested=total_units,
        )

        # 6. Safe No-Op Rollback if zero actionable lines
        if persisted_lines == 0:
            conn.execute("ROLLBACK TO SAVEPOINT sp_reorder_run")
            conn.execute("RELEASE SAVEPOINT sp_reorder_run")
            msg = _build_no_lines_reason(funnel)
            cur = conn.execute(
                """
                INSERT INTO calculation_runs (
                    run_at, reference_date, status, scope_label, lookback_days,
                    use_display_floor, evaluated_pairs, excluded_pairs,
                    below_rop_pairs, hub_available_pairs, persisted_lines,
                    total_units_suggested, summary_message
                ) VALUES (?, ?, 'no_changes', ?, ?, ?, ?, ?, ?, ?, 0, 0, ?)
                """,
                (
                    now_iso,
                    ref_date.isoformat(),
                    scope_label,
                    cfg.lookback_days,
                    use_display_int,
                    funnel.evaluated_pairs,
                    funnel.excluded_pairs,
                    funnel.below_rop_pairs,
                    funnel.hub_available_pairs,
                    msg,
                ),
            )
            run_id = int(cur.lastrowid)
            if excluded_rows:
                conn.executemany(
                    """
                    INSERT INTO exclusion_audit_log (run_id, store_id, product_id, rule_scope, reason)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    [
                        (run_id, r["store_id"], r["product_id"], r["exclusion_scope"], r["exclusion_reason"])
                        for r in excluded_rows
                    ],
                )
            conn.commit()
            return CalculationResult(
                run_id=run_id,
                status="no_changes",
                order_ids=[],
                funnel=funnel,
                summary_message=msg,
            )

        # 7. Zero-Waste Persistence: insert run, exclusion audit, orders, lines & virtual commitments
        summary_msg = (
            f"Cálculo completado: {persisted_lines} líneas accionables ({total_units} unidades) "
            f"distribuidas en {len({sid for sid, _ in allocated_by_pair})} tiendas."
        )
        run_cur = conn.execute(
            """
            INSERT INTO calculation_runs (
                run_at, reference_date, status, scope_label, lookback_days,
                use_display_floor, evaluated_pairs, excluded_pairs,
                below_rop_pairs, hub_available_pairs, persisted_lines,
                total_units_suggested, summary_message
            ) VALUES (?, ?, 'completed', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso,
                ref_date.isoformat(),
                scope_label,
                cfg.lookback_days,
                use_display_int,
                funnel.evaluated_pairs,
                funnel.excluded_pairs,
                funnel.below_rop_pairs,
                funnel.hub_available_pairs,
                funnel.persisted_lines,
                funnel.total_units_suggested,
                summary_msg,
            ),
        )
        run_id = int(run_cur.lastrowid)

        if excluded_rows:
            conn.executemany(
                """
                INSERT INTO exclusion_audit_log (run_id, store_id, product_id, rule_scope, reason)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (run_id, r["store_id"], r["product_id"], r["exclusion_scope"], r["exclusion_reason"])
                    for r in excluded_rows
                ],
            )

        # Group actionable lines by store to build Store Reorder Orders
        lines_by_store: dict[int, list[tuple[int, int]]] = defaultdict(list)
        for (sid, pid), alloc in sorted(allocated_by_pair.items()):
            lines_by_store[sid].append((pid, alloc))

        created_order_ids: list[int] = []
        for sid, items in sorted(lines_by_store.items()):
            store_units = sum(qty for _, qty in items)
            store_cost = round(sum(qty * product_costs.get(pid, 0.0) for pid, qty in items), 2)
            order_code = f"ROP-{run_id:04d}-{store_codes[sid]}"
            ord_cur = conn.execute(
                """
                INSERT INTO reorder_orders (
                    run_id, order_code, store_id, state, created_at,
                    total_lines, total_units, total_cost
                ) VALUES (?, ?, ?, 'suggested', ?, ?, ?, ?)
                """,
                (run_id, order_code, sid, now_iso, len(items), store_units, store_cost),
            )
            order_id = int(ord_cur.lastrowid)
            created_order_ids.append(order_id)

            for pid, alloc_qty in items:
                r = row_by_pair[(sid, pid)]
                raw_qty = raw_qty_by_pair[(sid, pid)]
                capped_qty = capped_qty_by_pair[(sid, pid)]
                is_scarcity = 1 if (sid, pid) in scarcity_adjusted_pairs else 0
                is_cap_adjusted = (sid, pid) in capacity_capped_pairs

                trace = {
                    "window_start": window_start.isoformat(),
                    "reference_date": ref_date.isoformat(),
                    "lookback_days": cfg.lookback_days,
                    "days_with_stock": int(r["days_with_stock"]),
                    "total_valid_sales": int(r["total_valid_sales"]),
                    "daily_demand": round(float(r["daily_demand"]), 4),
                    "safety_stock_days": int(r["safety_stock_days"]),
                    "safety_stock": round(float(r["safety_stock"]), 2),
                    "lead_time_days": int(r["lead_time_days"]),
                    "base_rop": round(float(r["base_rop"]), 2),
                    "use_display_floor": bool(cfg.use_display_floor),
                    "display_min_qty": int(r["active_display_min"]),
                    "reorder_point": round(float(r["reorder_point"]), 2),
                    "ideal_coverage_days": int(r["ideal_coverage_days"]),
                    "effective_factor": round(float(r["effective_factor"]), 3),
                    "factor_source": r["factor_source"],
                    "ideal_inventory": round(float(r["ideal_inventory"]), 2),
                    "target_ceiling": round(float(r["target_ceiling"]), 2),
                    "store_on_hand": int(r["store_on_hand"]),
                    "store_in_transit": int(r["store_in_transit"]),
                    "effective_store_stock": int(r["effective_store_stock"]),
                    "raw_suggested_qty": raw_qty,
                    "capacity_capped": is_cap_adjusted,
                    "post_capacity_qty": capped_qty,
                    "hub_available_before": int(r["hub_available_before"]),
                    "scarcity_adjusted": bool(is_scarcity),
                    "allocated_qty": alloc_qty,
                }

                line_cur = conn.execute(
                    """
                    INSERT INTO reorder_lines (
                        order_id, run_id, store_id, product_id,
                        days_with_stock, total_valid_sales, daily_demand,
                        lead_time_days, safety_stock_days, ideal_coverage_days,
                        safety_stock, base_rop, display_min_qty, reorder_point,
                        effective_factor, factor_source, ideal_inventory, target_ceiling,
                        store_on_hand, store_in_transit, effective_store_stock,
                        hub_available_before, raw_suggested_qty, allocated_qty,
                        scarcity_adjusted, trace_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        order_id,
                        run_id,
                        sid,
                        pid,
                        int(r["days_with_stock"]),
                        int(r["total_valid_sales"]),
                        round(float(r["daily_demand"]), 4),
                        int(r["lead_time_days"]),
                        int(r["safety_stock_days"]),
                        int(r["ideal_coverage_days"]),
                        round(float(r["safety_stock"]), 2),
                        round(float(r["base_rop"]), 2),
                        int(r["active_display_min"]),
                        round(float(r["reorder_point"]), 2),
                        round(float(r["effective_factor"]), 3),
                        r["factor_source"],
                        round(float(r["ideal_inventory"]), 2),
                        round(float(r["target_ceiling"]), 2),
                        int(r["store_on_hand"]),
                        int(r["store_in_transit"]),
                        int(r["effective_store_stock"]),
                        int(r["hub_available_before"]),
                        raw_qty,
                        alloc_qty,
                        is_scarcity,
                        json.dumps(trace, ensure_ascii=False),
                    ),
                )
                line_id = int(line_cur.lastrowid)

                # Create active virtual commitment to protect Central Hub stock
                conn.execute(
                    """
                    INSERT INTO stock_commitments (
                        product_id, store_id, order_id, line_id,
                        quantity, state, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'reserved', ?, ?)
                    """,
                    (pid, sid, order_id, line_id, alloc_qty, now_iso, now_iso),
                )

        conn.execute("RELEASE SAVEPOINT sp_reorder_run")
        conn.commit()
        return CalculationResult(
            run_id=run_id,
            status="completed",
            order_ids=created_order_ids,
            funnel=funnel,
            summary_message=summary_msg,
        )
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sp_reorder_run")
        conn.execute("RELEASE SAVEPOINT sp_reorder_run")
        raise
