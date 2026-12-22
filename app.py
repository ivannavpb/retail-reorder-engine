"""Clean-room ERP-style Streamlit UI for the Multi-Store Retail Reorder Point Engine."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

ROOT_DIR = Path(__file__).resolve().parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from reorder_engine.analytics import (  # noqa: E402
    fetch_active_lines_df,
    fetch_active_orders_df,
    fetch_commitments_df,
    fetch_hub_availability_df,
    fetch_latest_exclusions_df,
    fetch_runs_df,
    fetch_store_params_df,
    fetch_transfers_df,
)
from reorder_engine.commitments import (  # noqa: E402
    CommitmentError,
    cancel_order,
    cancel_transfer,
    complete_transfer,
    process_order_to_transfer,
)
from reorder_engine.config import GlobalEngineConfig  # noqa: E402
from reorder_engine.database import get_connection, init_schema  # noqa: E402
from reorder_engine.engine import run_reorder_calculation  # noqa: E402
from reorder_engine.seed import DEFAULT_REFERENCE_DATE, seed_demo_database  # noqa: E402

DB_PATH = ROOT_DIR / "data" / "novaretail.db"

FACTOR_SOURCE_LABELS = {
    "sku_store_override": "SKU específico por tienda",
    "store_category_factor": "Categoría específica por tienda",
    "category_factor": "Categoría global",
    "store_factor": "Factor de tienda",
    "default": "Base (1.0)",
}

STATE_LABELS = {
    "suggested": "Sugerido",
    "processed": "Procesado",
    "cancelled": "Cancelado",
    "reserved": "Reservado",
    "linked": "Vinculado a traslado",
    "done": "Completado",
    "released": "Liberado",
    "ready": "Listo",
}

SCOPE_LABELS = {
    "inactive_product": "Producto inactivo",
    "global_sku": "Exclusión global SKU",
    "store_sku": "Exclusión tienda + SKU",
    "store_category": "Exclusión tienda + categoría",
}

NAV_ITEMS = [
    ("pedidos", "Pedidos por Tienda"),
    ("detalle", "Detalle por Producto"),
    ("calcular", "Ejecutar Cálculo"),
    ("reportes", "Reportes"),
    ("config", "Configuración"),
]


def ensure_initialized_db() -> None:
    """Initialize and seed the demo database automatically on first launch."""
    conn = get_connection(DB_PATH)
    try:
        init_schema(conn)
        store_count = conn.execute("SELECT COUNT(*) FROM stores").fetchone()[0]
        if store_count == 0:
            seed_demo_database(conn, reference_date=DEFAULT_REFERENCE_DATE)
            run_reorder_calculation(
                conn,
                GlobalEngineConfig(reference_date=DEFAULT_REFERENCE_DATE),
                scope_label="Por Ruta(s): Todas las rutas",
            )
    finally:
        conn.close()


def init_session_state() -> None:
    st.session_state.setdefault("nav", "pedidos")
    st.session_state.setdefault("selected_order_id", None)
    st.session_state.setdefault("selected_line_id", None)
    st.session_state.setdefault("lookback_days", 60)
    st.session_state.setdefault("use_display_floor", True)
    st.session_state.setdefault("report_subview", "historial")
    st.session_state.setdefault("config_subview", "variables")


def render_html(html: str, container=None) -> None:
    """Render raw HTML without CommonMark treating indented lines as code blocks."""
    cleaned = "\n".join(line.strip() for line in html.splitlines() if line.strip())
    target = container if container is not None else st
    target.markdown(cleaned, unsafe_allow_html=True)


def inject_erp_css() -> None:
    render_html(
        """
        <style>
        /* Clean ERP canvas */
        .stApp {
            background-color: #F6F7F9;
        }
        header[data-testid="stHeader"] {
            background: transparent;
        }
        .block-container {
            padding-top: 1.2rem;
            padding-bottom: 2.5rem;
            max-width: 1380px;
        }

        /* Top ERP Navbar */
        .erp-topbar {
            background: #FFFFFF;
            border-bottom: 1px solid #E5E7EB;
            padding: 10px 18px;
            border-radius: 10px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            margin-bottom: 14px;
            box-shadow: 0 1px 2px rgba(15, 23, 42, 0.04);
        }
        .erp-brand {
            display: flex;
            align-items: center;
            gap: 10px;
            font-size: 1.08rem;
            font-weight: 700;
            color: #1F2937;
        }
        .erp-brand-icon {
            background: #714B67;
            color: #FFFFFF;
            width: 30px;
            height: 30px;
            border-radius: 7px;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            font-size: 1rem;
        }
        .erp-env-pill {
            background: #F3E8F0;
            color: #714B67;
            font-size: 0.78rem;
            font-weight: 600;
            padding: 4px 10px;
            border-radius: 999px;
        }

        /* Kanban column titles */
        .kanban-col-header {
            font-size: 1.05rem;
            font-weight: 700;
            color: #1F2937;
            padding: 4px 2px 10px 2px;
            display: flex;
            align-items: center;
            justify-content: space-between;
            border-bottom: 2px solid #E5E7EB;
            margin-bottom: 12px;
        }
        .kanban-count {
            background: #E5E7EB;
            color: #374151;
            font-size: 0.78rem;
            font-weight: 700;
            padding: 2px 9px;
            border-radius: 999px;
        }

        /* ERP Kanban Card */
        .erp-kanban-card {
            background: #FFFFFF;
            border: 1px solid #E5E7EB;
            border-radius: 12px;
            padding: 16px 18px 14px 18px;
            box-shadow: 0 2px 6px rgba(15, 23, 42, 0.05);
            margin-bottom: 6px;
        }
        .erp-kanban-title {
            font-size: 0.96rem;
            font-weight: 700;
            color: #1F2937;
            margin-bottom: 14px;
            letter-spacing: 0.01em;
        }
        .erp-kanban-kpis {
            display: grid;
            grid-template-columns: 1fr 1fr;
            text-align: center;
            padding: 6px 0 12px 0;
            border-bottom: 1px solid #F1F5F9;
            margin-bottom: 10px;
        }
        .erp-kanban-kpi-left {
            border-right: 1px solid #E5E7EB;
        }
        .erp-kpi-label {
            font-size: 0.68rem;
            font-weight: 700;
            color: #6B7280;
            letter-spacing: 0.05em;
            text-transform: uppercase;
        }
        .erp-kpi-val {
            font-size: 1.25rem;
            font-weight: 800;
            color: #111827;
            margin-top: 2px;
        }
        .erp-kpi-val-plum {
            font-size: 1.25rem;
            font-weight: 800;
            color: #714B67;
            margin-top: 2px;
        }
        .erp-meta-row {
            font-size: 0.82rem;
            color: #4B5563;
            margin: 5px 0;
            display: flex;
            align-items: center;
            gap: 6px;
        }
        .erp-chip {
            background: #F3F4F6;
            color: #111827;
            font-weight: 700;
            font-size: 0.76rem;
            padding: 2px 8px;
            border-radius: 6px;
        }
        .erp-kanban-footer {
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-top: 12px;
            padding-top: 10px;
            border-top: 1px solid #F3F4F6;
            font-size: 0.78rem;
            color: #6B7280;
        }

        /* Status Pills */
        .pill-suggested {
            background: #0E9F9F;
            color: #FFFFFF;
            padding: 3px 12px;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 700;
        }
        .pill-processed {
            background: #2E9E46;
            color: #FFFFFF;
            padding: 3px 12px;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 700;
        }
        .pill-danger {
            background: #DC2626;
            color: #FFFFFF;
            padding: 3px 11px;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 700;
        }
        .pill-warn {
            background: #FEF3C7;
            color: #92400E;
            border: 1px solid #F59E0B;
            padding: 3px 10px;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 700;
        }
        .pill-plum {
            background: #714B67;
            color: #FFFFFF;
            padding: 4px 12px;
            border-radius: 6px;
            font-size: 0.80rem;
            font-weight: 700;
            display: inline-block;
            margin-bottom: 6px;
        }

        /* ERP Form Sheet */
        .erp-sheet {
            background: #FFFFFF;
            border: 1px solid #E5E7EB;
            border-radius: 10px;
            padding: 22px 26px;
            box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
            margin-top: 8px;
            margin-bottom: 16px;
        }

        /* Chevron Statusbar */
        .erp-statusbar {
            display: flex;
            justify-content: flex-end;
            gap: 6px;
            align-items: center;
        }
        .erp-stage {
            padding: 6px 16px;
            font-size: 0.83rem;
            font-weight: 600;
            border-radius: 6px;
            border: 1px solid #D1D5DB;
            background: #F9FAFB;
            color: #6B7280;
        }
        .erp-stage-active {
            background: #E6F4F4;
            border-color: #017E84;
            color: #017E84;
            font-weight: 700;
        }

        /* Info Banner inside Form Sheet */
        .erp-banner {
            background: #FFFFFF;
            border: 1px solid #E5E7EB;
            border-radius: 10px;
            padding: 12px 16px;
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 12px;
        }
        .erp-banner-title {
            font-size: 0.70rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            color: #6B7280;
        }
        .erp-banner-body {
            font-size: 0.93rem;
            font-weight: 600;
            color: #111827;
            margin-top: 2px;
        }

        /* Left-accent Diagnostic & Traceability Cards */
        .erp-accent-card {
            background: #FFFFFF;
            border: 1px solid #EDF0F3;
            border-radius: 8px;
            padding: 11px 14px;
            margin-bottom: 10px;
            box-shadow: 0 1px 2px rgba(15, 23, 42, 0.03);
        }
        .accent-blue { border-left: 4px solid #2563EB; }
        .accent-amber { border-left: 4px solid #F59E0B; }
        .accent-red { border-left: 4px solid #DC2626; }
        .accent-green { border-left: 4px solid #16A34A; }
        .accent-slate { border-left: 4px solid #475569; }

        .erp-accent-title {
            font-size: 0.73rem;
            font-weight: 800;
            text-transform: uppercase;
            letter-spacing: 0.04em;
            margin-bottom: 3px;
        }
        .erp-accent-sub {
            font-size: 0.78rem;
            color: #6B7280;
            margin-bottom: 5px;
        }
        .erp-accent-val {
            font-size: 0.96rem;
            font-weight: 700;
            color: #111827;
        }

        /* Algorithm Variable Numbered Cards */
        .erp-var-card {
            background: #FFFFFF;
            border: 1px solid #E5E7EB;
            border-radius: 12px;
            padding: 18px 20px;
            margin-bottom: 14px;
            box-shadow: 0 1px 3px rgba(15, 23, 42, 0.04);
        }
        .erp-var-header {
            display: flex;
            align-items: center;
            gap: 10px;
            margin-bottom: 10px;
        }
        .erp-num-badge {
            background: #EAB308;
            color: #FFFFFF;
            width: 26px;
            height: 26px;
            border-radius: 999px;
            display: inline-flex;
            align-items: center;
            justify-content: center;
            font-weight: 800;
            font-size: 0.85rem;
        }
        .erp-var-title {
            font-size: 0.96rem;
            font-weight: 800;
            color: #1F2937;
            letter-spacing: 0.02em;
        }
        .erp-tag-gray {
            background: #E5E7EB;
            color: #4B5563;
            font-size: 0.72rem;
            font-weight: 700;
            padding: 2px 8px;
            border-radius: 4px;
        }
        .erp-tag-gold {
            background: #EAB308;
            color: #FFFFFF;
            font-size: 0.72rem;
            font-weight: 700;
            padding: 2px 8px;
            border-radius: 4px;
        }
        .erp-formula-box {
            background: #F8FAFC;
            border: 1px dashed #CBD5E1;
            border-radius: 8px;
            padding: 10px 14px;
            font-family: monospace;
            font-size: 0.88rem;
            color: #334155;
            margin: 10px 0;
        }
        .erp-holiday-callout {
            background: #FFFBEB;
            border-left: 4px solid #EAB308;
            border-radius: 6px;
            padding: 10px 14px;
            font-size: 0.84rem;
            color: #78350F;
            margin-top: 10px;
        }

        /* Section headers inside form */
        .erp-section-title {
            font-size: 0.78rem;
            font-weight: 800;
            color: #374151;
            letter-spacing: 0.05em;
            text-transform: uppercase;
            border-bottom: 1px solid #E5E7EB;
            padding-bottom: 6px;
            margin-bottom: 12px;
        }
        .erp-product-headline {
            font-size: 1.45rem;
            font-weight: 800;
            color: #017E84;
            line-height: 1.25;
            margin: 4px 0 8px 0;
        }
        .erp-store-headline {
            font-size: 1.65rem;
            font-weight: 700;
            color: #111827;
            margin: 8px 0 18px 0;
            letter-spacing: 0.01em;
        }
        .erp-progress-track {
            background: #E5E7EB;
            border-radius: 6px;
            height: 16px;
            width: 100%;
            overflow: hidden;
            margin-top: 4px;
        }
        .erp-progress-fill {
            background: #714B67;
            height: 100%;
            border-radius: 6px;
        }
        </style>
        """
    )


def render_top_navbar() -> None:
    render_html(
        """
        <div class="erp-topbar">
            <div class="erp-brand">
                <span class="erp-brand-icon">📦</span>
                <span>Punto de Reorden</span>
            </div>
            <span class="erp-env-pill">NovaRetail · Demo ERP Clean-Room</span>
        </div>
        """
    )

    cols = st.columns([1.2, 1.3, 1.15, 0.9, 1.05, 1.2])
    for col, (key, label) in zip(cols[:5], NAV_ITEMS, strict=True):
        is_active = st.session_state["nav"] == key
        if col.button(
            label,
            key=f"nav_{key}",
            type="primary" if is_active else "secondary",
            width="stretch",
        ):
            st.session_state["nav"] = key
            if key == "pedidos":
                st.session_state["selected_order_id"] = None
            st.rerun()

    if cols[5].button("🔄 Reiniciar Demo", key="nav_reset", width="stretch"):
        conn = get_connection(DB_PATH)
        try:
            seed_demo_database(conn, reference_date=DEFAULT_REFERENCE_DATE)
            res = run_reorder_calculation(
                conn,
                GlobalEngineConfig(
                    lookback_days=st.session_state["lookback_days"],
                    use_display_floor=st.session_state["use_display_floor"],
                    reference_date=DEFAULT_REFERENCE_DATE,
                ),
                scope_label="Por Ruta(s): Todas las rutas",
            )
            st.session_state["selected_order_id"] = None
            st.session_state["selected_line_id"] = None
            st.session_state["flash_msg"] = (
                "info",
                f"Datos sintéticos NovaRetail reiniciados. {res.summary_message}",
            )
        finally:
            conn.close()
        st.rerun()


def _format_dt_short(iso_str: str | None) -> str:
    if not iso_str:
        return "-"
    return iso_str.replace("T", " ").replace("+00:00", "")


# ==================== VIEW 1: PEDIDOS POR TIENDA (KANBAN + FICHA) ====================
def render_orders_view(conn) -> None:
    orders_df = fetch_active_orders_df(conn)
    lines_df = fetch_active_lines_df(conn)
    transfers_df = fetch_transfers_df(conn)
    transfer_by_order = (
        {int(r["order_id"]): r for _, r in transfers_df.iterrows()}
        if not transfers_df.empty
        else {}
    )

    selected_oid = st.session_state.get("selected_order_id")
    if selected_oid is not None and not orders_df.empty:
        match = orders_df[orders_df["order_id"] == selected_oid]
        if not match.empty:
            render_order_detail_sheet(conn, match.iloc[0], lines_df, transfer_by_order.get(int(selected_oid)))
            return
        st.session_state["selected_order_id"] = None

    # Control bar (ERP search + view toggle)
    c_title, c_search, c_mode = st.columns([1.4, 2.2, 1.0])
    c_title.markdown("### Pedidos por tienda")
    search_q = c_search.text_input(
        "Buscar",
        placeholder="🔍 Buscar tienda, código de pedido o ruta...",
        label_visibility="collapsed",
    )
    view_mode = c_mode.segmented_control(
        "Vista",
        options=["Kanban", "Lista"],
        default="Kanban",
        label_visibility="collapsed",
    )

    if orders_df.empty:
        st.info("No hay pedidos activos. Ve a **Ejecutar Cálculo** para generar sugerencias.")
        return

    filtered = orders_df.copy()
    if search_q:
        q = search_q.strip().lower()
        mask = (
            filtered["store_name"].str.lower().str.contains(q)
            | filtered["store_code"].str.lower().str.contains(q)
            | filtered["order_code"].str.lower().str.contains(q)
            | filtered["route_name"].str.lower().str.contains(q)
        )
        filtered = filtered[mask]

    if view_mode == "Lista":
        tbl = filtered[
            [
                "order_code",
                "store_code",
                "store_name",
                "route_name",
                "store_tier",
                "total_lines",
                "total_units",
                "total_cost",
                "state",
            ]
        ].copy()
        tbl["state"] = tbl["state"].map(STATE_LABELS)
        tbl.columns = [
            "Pedido",
            "Código",
            "Tienda",
            "Ruta",
            "Tier",
            "SKUs a pedir",
            "Total unidades",
            "Costo estimado (USD)",
            "Estado",
        ]
        st.dataframe(tbl, width="stretch", hide_index=True)
        pick_options = {
            f"{r['order_code']} · [{r['store_code']}] - {r['store_name']} ({STATE_LABELS[r['state']]})": int(
                r["order_id"]
            )
            for _, r in filtered.iterrows()
        }
        chosen = st.selectbox("Abrir ficha de pedido:", options=list(pick_options.keys()))
        if st.button("Abrir pedido seleccionado", type="primary"):
            st.session_state["selected_order_id"] = pick_options[chosen]
            st.rerun()
        return

    # Kanban 2-column view (Sugerido | Procesado)
    suggested_df = filtered[filtered["state"] == "suggested"]
    processed_df = filtered[filtered["state"] == "processed"]

    col_sug, col_proc = st.columns(2, gap="large")

    with col_sug:
        st.markdown(
            f'<div class="kanban-col-header"><span>Sugerido</span>'
            f'<span class="kanban-count">{len(suggested_df)}</span></div>',
            unsafe_allow_html=True,
        )
        if suggested_df.empty:
            st.caption("Sin pedidos sugeridos pendientes.")
        for _, row in suggested_df.iterrows():
            _render_kanban_card(row, transfer_by_order.get(int(row["order_id"])))

    with col_proc:
        st.markdown(
            f'<div class="kanban-col-header"><span>Procesado</span>'
            f'<span class="kanban-count">{len(processed_df)}</span></div>',
            unsafe_allow_html=True,
        )
        if processed_df.empty:
            st.caption("Aún no hay pedidos procesados. Abre un pedido sugerido y pulsa «Procesar».")
        for _, row in processed_df.iterrows():
            _render_kanban_card(row, transfer_by_order.get(int(row["order_id"])))


def _render_kanban_card(row: pd.Series, transfer_row: pd.Series | None) -> None:
    is_suggested = row["state"] == "suggested"
    pill_html = (
        '<span class="pill-suggested">Sugerido</span>'
        if is_suggested
        else '<span class="pill-processed">Procesado</span>'
    )
    transfer_html = ""
    if transfer_row is not None:
        trf_label = STATE_LABELS.get(str(transfer_row["state"]), str(transfer_row["state"]))
        transfer_html = (
            f'<div class="erp-meta-row">🚚 Traslado: <strong>{transfer_row["transfer_code"]}</strong> '
            f'<span class="erp-chip">{trf_label}</span></div>'
        )

    render_html(
        f"""
        <div class="erp-kanban-card">
            <div class="erp-kanban-title">🏠 [ {row['store_code']} ] - {row['store_name'].upper()}</div>
            <div class="erp-kanban-kpis">
                <div class="erp-kanban-kpi-left">
                    <div class="erp-kpi-label">SKUs a pedir</div>
                    <div class="erp-kpi-val">{int(row['total_lines'])}</div>
                </div>
                <div>
                    <div class="erp-kpi-label">Total unidades</div>
                    <div class="erp-kpi-val-plum">{int(row['total_units']):,},00</div>
                </div>
            </div>
            <div class="erp-meta-row">📍 Ruta: <span class="erp-chip">{row['route_name']}</span></div>
            <div class="erp-meta-row">🎚️ Nivel Tienda: <span class="erp-chip">Tier {row['store_tier']}</span></div>
            {transfer_html}
            <div class="erp-kanban-footer">
                <span>📅 {_format_dt_short(row['created_at'])}</span>
                {pill_html}
            </div>
        </div>
        """
    )
    if st.button(
        f"Abrir pedido {row['order_code']} →",
        key=f"open_ord_{row['order_id']}",
        width="stretch",
    ):
        st.session_state["selected_order_id"] = int(row["order_id"])
        st.rerun()
    st.markdown("<div style='height:8px'></div>", unsafe_allow_html=True)


def render_order_detail_sheet(
    conn,
    order_row: pd.Series,
    all_lines_df: pd.DataFrame,
    transfer_row: pd.Series | None,
) -> None:
    order_id = int(order_row["order_id"])
    is_suggested = order_row["state"] == "suggested"
    order_lines = all_lines_df[all_lines_df["order_id"] == order_id].copy()

    # Breadcrumb + Action bar + Statusbar
    b_back, b_action, b_cancel, b_status = st.columns([1.2, 1.0, 0.9, 2.1])
    if b_back.button("← Pedidos por Tienda", width="stretch"):
        st.session_state["selected_order_id"] = None
        st.rerun()

    if is_suggested:
        if b_action.button("Procesar", type="primary", width="stretch"):
            try:
                trf_id = process_order_to_transfer(conn, order_id)
                st.session_state["flash_msg"] = (
                    "success",
                    f"Pedido {order_row['order_code']} procesado. Traslado interno #{trf_id} generado en estado Listo.",
                )
            except CommitmentError as exc:
                st.session_state["flash_msg"] = ("error", str(exc))
            st.rerun()
        if b_cancel.button("Cancelar", width="stretch"):
            try:
                cancel_order(conn, order_id)
                st.session_state["selected_order_id"] = None
                st.session_state["flash_msg"] = (
                    "info",
                    f"Pedido {order_row['order_code']} cancelado y compromisos virtuales liberados.",
                )
            except CommitmentError as exc:
                st.session_state["flash_msg"] = ("error", str(exc))
            st.rerun()
    elif transfer_row is not None and transfer_row["state"] == "ready":
        if b_action.button("Confirmar Recepción", type="primary", width="stretch"):
            complete_transfer(conn, int(transfer_row["transfer_id"]))
            st.session_state["flash_msg"] = (
                "success",
                f"Traslado {transfer_row['transfer_code']} recibido en tienda. Inventario actualizado.",
            )
            st.rerun()
        if b_cancel.button("Cancelar Traslado", width="stretch"):
            cancel_transfer(conn, int(transfer_row["transfer_id"]))
            st.session_state["selected_order_id"] = None
            st.session_state["flash_msg"] = (
                "info",
                f"Traslado {transfer_row['transfer_code']} cancelado y stock en tránsito revertido.",
            )
            st.rerun()

    sug_cls = "erp-stage erp-stage-active" if is_suggested else "erp-stage"
    proc_cls = "erp-stage erp-stage-active" if not is_suggested else "erp-stage"
    render_html(
        f"""
        <div class="erp-statusbar">
            <span class="{sug_cls}">Sugerido</span>
            <span style="color:#9CA3AF;">›</span>
            <span class="{proc_cls}">Procesado</span>
        </div>
        """,
        container=b_status,
    )

    # Diagnostic counts for the order
    scarcity_cnt = int(order_lines["scarcity_adjusted"].sum()) if not order_lines.empty else 0
    low_hist_cnt = int((order_lines["days_with_stock"] <= 15).sum()) if not order_lines.empty else 0
    zero_stock_cnt = int((order_lines["store_on_hand"] == 0).sum()) if not order_lines.empty else 0
    total_store_inv = int(order_lines["effective_store_stock"].sum()) if not order_lines.empty else 0
    total_hub_inv = int(order_lines["hub_available_before"].sum()) if not order_lines.empty else 0

    alert_badge = (
        '<span class="pill-danger">! Atención</span>'
        if (scarcity_cnt > 0 or zero_stock_cnt > 0)
        else '<span class="pill-processed">Óptimo</span>'
    )

    render_html(
        f"""
        <div class="erp-sheet">
            <div class="erp-banner">
                <div>
                    <div class="erp-banner-title">🛒 Resumen del Pedido · {order_row['order_code']}</div>
                    <div class="erp-banner-body">
                        Pedido {'sugerido' if is_suggested else 'procesado'}:
                        <strong>{int(order_row['total_lines'])} SKUs</strong> por
                        <strong>{int(order_row['total_units'])} unidades</strong> en total
                        (USD {order_row['total_cost']:,.2f}).
                    </div>
                </div>
                {alert_badge}
            </div>
            <div style="display:grid; grid-template-columns: repeat(3, 1fr); gap:12px; margin-bottom:14px;">
                <div class="erp-accent-card accent-amber">
                    <div class="erp-accent-title" style="color:#B45309;">Quiebre en Tienda</div>
                    <div class="erp-accent-val">{zero_stock_cnt} SKUs sin stock físico</div>
                </div>
                <div class="erp-accent-card accent-red">
                    <div class="erp-accent-title" style="color:#B91C1C;">Escasez en CD</div>
                    <div class="erp-accent-val">{scarcity_cnt} SKUs con reparto proporcional</div>
                </div>
                <div class="erp-accent-card accent-slate">
                    <div class="erp-accent-title" style="color:#334155;">Histórico Corto (≤15 días)</div>
                    <div class="erp-accent-val">{low_hist_cnt} SKUs</div>
                </div>
            </div>
            <div class="erp-store-headline">[ {order_row['store_code']} ] - {order_row['store_name'].upper()}</div>
            <div style="display:grid; grid-template-columns: 1fr 1fr; gap:28px;">
                <div>
                    <div class="erp-section-title">Información de Tienda</div>
                    <div class="erp-meta-row"><strong>Tienda / Almacén:</strong> [ {order_row['store_code']} ] - {order_row['store_name']}</div>
                    <div class="erp-meta-row"><strong>Ruta de despacho:</strong> {order_row['route_name']}</div>
                    <div class="erp-meta-row"><strong>Clasificación / Tier:</strong> Tier {order_row['store_tier']}</div>
                    <div class="erp-meta-row"><strong>Fecha de generación:</strong> {_format_dt_short(order_row['created_at'])}</div>
                </div>
                <div>
                    <div class="erp-section-title">Resumen del Pedido</div>
                    <div class="erp-meta-row"><strong>SKUs a Pedir:</strong> {int(order_row['total_lines'])}</div>
                    <div class="erp-meta-row"><strong>Total Unidades a Pedir:</strong> {int(order_row['total_units'])},00</div>
                    <div class="erp-meta-row"><strong>Inventario Efectivo Tienda:</strong> {total_store_inv},00</div>
                    <div class="erp-meta-row"><strong>Disponible CD (al cálculo):</strong> {total_hub_inv},00</div>
                </div>
            </div>
        </div>
        """
    )

    st.markdown("#### Líneas del Pedido")
    view_df = order_lines[
        [
            "sku",
            "product_name",
            "category_name",
            "daily_demand",
            "effective_store_stock",
            "reorder_point",
            "target_ceiling",
            "raw_suggested_qty",
            "allocated_qty",
            "scarcity_adjusted",
        ]
    ].copy()
    view_df["scarcity_adjusted"] = view_df["scarcity_adjusted"].map({1: "⚠️ Escasez CD", 0: "Normal"})
    view_df.columns = [
        "SKU",
        "Producto",
        "Categoría",
        "Consumo/día",
        "Stock Efectivo",
        "Punto Reorden",
        "Techo Ideal",
        "Pedido Bruto",
        "Pedido Final",
        "Reparto CD",
    ]
    st.dataframe(view_df, width="stretch", hide_index=True)

    c_inspect, c_dl = st.columns([2.2, 1.0])
    if not order_lines.empty:
        sku_opts = {
            f"{r['sku']} · {r['product_name']} ({int(r['allocated_qty'])} uds)": int(r["line_id"])
            for _, r in order_lines.iterrows()
        }
        chosen_sku = c_inspect.selectbox(
            "Auditar cálculo y trazabilidad de un producto de este pedido:",
            options=list(sku_opts.keys()),
        )
        if c_inspect.button("🔍 Ver Detalle por Producto", type="primary"):
            st.session_state["selected_line_id"] = sku_opts[chosen_sku]
            st.session_state["nav"] = "detalle"
            st.rerun()

    csv_bytes = view_df.to_csv(index=False).encode("utf-8")
    c_dl.download_button(
        "⬇️ Exportar pedido (CSV)",
        data=csv_bytes,
        file_name=f"{order_row['order_code']}.csv",
        mime="text/csv",
        width="stretch",
    )


# ==================== VIEW 2: DETALLE POR PRODUCTO (EXPLICACIÓN + TRAZA) ====================
def render_product_detail_view(conn) -> None:
    lines_df = fetch_active_lines_df(conn)
    st.markdown("### Detalle por Producto")

    if lines_df.empty:
        st.info("No hay líneas activas para inspeccionar. Ejecuta un cálculo primero.")
        return

    labels = {
        f"[{r['store_code']}] {r['store_name']}  |  {r['sku']} · {r['product_name']}  ({int(r['allocated_qty'])} uds)": int(
            r["line_id"]
        )
        for _, r in lines_df.iterrows()
    }
    label_list = list(labels.keys())
    default_idx = 0
    current_lid = st.session_state.get("selected_line_id")
    if current_lid is not None:
        for i, lbl in enumerate(label_list):
            if labels[lbl] == current_lid:
                default_idx = i
                break

    selected_lbl = st.selectbox("Registro de cálculo (Tienda · SKU)", options=label_list, index=default_idx)
    line_id = labels[selected_lbl]
    st.session_state["selected_line_id"] = line_id
    row = lines_df[lines_df["line_id"] == line_id].iloc[0]
    trace = json.loads(row["trace_json"])

    # Determine transfer state label
    trf_row = conn.execute(
        "SELECT transfer_code, state FROM stock_transfers WHERE order_id = ?",
        (int(row["order_id"]),),
    ).fetchone()
    if trf_row:
        trf_status = f"Traslado {trf_row['transfer_code']} — {STATE_LABELS.get(trf_row['state'], trf_row['state'])}"
    else:
        trf_status = "Pendiente de traslado (Pedido en estado Sugerido)"

    # Diagnostic badges
    has_warn = trace["scarcity_adjusted"] or trace["store_on_hand"] == 0 or trace["days_with_stock"] <= 15
    banner_pill = (
        '<span class="pill-warn">▲ Aviso</span>'
        if has_warn
        else '<span class="pill-processed">OK</span>'
    )

    explanation = (
        f"Necesidad = Techo Ideal ({trace['target_ceiling']:.2f}) − Inventario efectivo ({trace['effective_store_stock']}) "
        f"= {trace['raw_suggested_qty']} uds. Pedido sugerido final: {trace['allocated_qty']} uds."
    )
    if trace["scarcity_adjusted"]:
        explanation += (
            f" Ajustado proporcionalmente por escasez en CD (disponible CD: {trace['hub_available_before']} uds)."
        )

    # Alert cards (matching 08_detalle_explicacion.jpg)
    alerts_html = ""
    if trace["store_on_hand"] == 0:
        alerts_html += """
        <div class="erp-accent-card accent-amber">
            <div class="erp-accent-title" style="color:#B45309;">Inventario Tienda</div>
            <div class="erp-accent-sub">La tienda tiene 0 unidades físicas disponibles (quiebre actual).</div>
        </div>
        """
    if trace["scarcity_adjusted"]:
        alerts_html += f"""
        <div class="erp-accent-card accent-red">
            <div class="erp-accent-title" style="color:#B91C1C;">Reparto por Escasez CD</div>
            <div class="erp-accent-sub">
                Demanda bruta {trace['raw_suggested_qty']} uds reducida a {trace['allocated_qty']} uds
                para evitar sobreasignación en CD ({trace['hub_available_before']} uds disponibles).
            </div>
        </div>
        """
    if trace["days_with_stock"] < trace["lookback_days"]:
        stockout_days = trace["lookback_days"] - trace["days_with_stock"]
        alerts_html += f"""
        <div class="erp-accent-card accent-blue">
            <div class="erp-accent-title" style="color:#1D4ED8;">Ajuste Anti-Quiebre en Demanda</div>
            <div class="erp-accent-sub">
                Se filtraron {stockout_days} días sin stock/feriados. Demanda calculada solo sobre
                {trace['days_with_stock']} días con stock real.
            </div>
        </div>
        """
    if trace["allocated_qty"] <= 3:
        alerts_html += f"""
        <div class="erp-accent-card accent-slate">
            <div class="erp-accent-title" style="color:#334155;">Pedido Bajo</div>
            <div class="erp-accent-sub">Reposición puntual de {trace['allocated_qty']} uds para completar el techo ideal.</div>
        </div>
        """

    render_html(
        f"""
        <div class="erp-sheet">
            <span class="pill-plum">[ {row['store_code']} ] - {row['store_name'].upper()}</span>
            <div class="erp-product-headline">[{row['sku']}] {row['product_name'].upper()}</div>
            <div style="font-size:0.84rem; color:#6B7280; margin-bottom:14px;">
                📁 Categoría: <strong>{row['category_name']}</strong> &nbsp;|&nbsp;
                🚚 Ruta: <strong>{row['route_name']}</strong> &nbsp;|&nbsp;
                🧾 Pedido: <strong>{row['order_code']}</strong> &nbsp;|&nbsp;
                📅 Ventana: <strong>{trace['window_start']} → {trace['reference_date']}</strong>
            </div>
            <div class="erp-banner">
                <div>
                    <div class="erp-banner-title">🧮 Explicación del Pedido</div>
                    <div class="erp-banner-body">{explanation}</div>
                </div>
                {banner_pill}
            </div>
            <div class="erp-banner">
                <div>
                    <div class="erp-banner-title">🚚 Estado de Traslado</div>
                    <div class="erp-banner-body">{trf_status}</div>
                </div>
            </div>
            <div style="display:grid; grid-template-columns: repeat(3, 1fr); gap:10px; margin-top:10px;">
                {alerts_html}
            </div>
        </div>
        """
    )

    # Visual comparison bar
    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            y=["Stock"],
            x=[trace["effective_store_stock"]],
            orientation="h",
            name="Stock Efectivo Actual",
            marker_color="#64748B",
        )
    )
    fig.add_trace(
        go.Bar(
            y=["Stock"],
            x=[trace["allocated_qty"]],
            orientation="h",
            name="+ Pedido Asignado",
            marker_color="#714B67",
        )
    )
    fig.add_vline(
        x=trace["reorder_point"],
        line_dash="dash",
        line_color="#D97706",
        annotation_text=f"Punto Reorden ({trace['reorder_point']:.1f})",
    )
    fig.add_vline(
        x=trace["target_ceiling"],
        line_dash="dot",
        line_color="#017E84",
        annotation_text=f"Techo Ideal ({trace['target_ceiling']:.1f})",
    )
    fig.update_layout(
        barmode="stack",
        height=165,
        margin=dict(l=10, r=10, t=28, b=10),
        paper_bgcolor="#FFFFFF",
        plot_bgcolor="#FFFFFF",
        xaxis_title="Unidades",
    )
    st.plotly_chart(fig, width="stretch")

    # Trazabilidad de la publicación (2-column colored-border grid matching 09_detalle_traza.jpg)
    factor_source_text = FACTOR_SOURCE_LABELS.get(trace["factor_source"], trace["factor_source"])
    render_html(
        f"""
        <div class="erp-sheet">
            <div class="erp-section-title">🕒 Trazabilidad de la Publicación y Datos de Origen</div>
            <div style="display:grid; grid-template-columns: 1fr 1fr; gap:12px;">
                <div class="erp-accent-card accent-blue">
                    <div class="erp-accent-title" style="color:#1D4ED8;">Consumo Diario Ajustado</div>
                    <div class="erp-accent-sub">{trace['total_valid_sales']} uds vendidas / {trace['days_with_stock']} días con stock real</div>
                    <div class="erp-accent-val">{trace['daily_demand']:.2f} uds/día</div>
                </div>
                <div class="erp-accent-card accent-amber">
                    <div class="erp-accent-title" style="color:#B45309;">Jerarquía de Factor Aplicada</div>
                    <div class="erp-accent-sub">Regla ganadora en cascada</div>
                    <div class="erp-accent-val" style="color:#B45309;">{factor_source_text}: ×{trace['effective_factor']:.2f}</div>
                </div>
                <div class="erp-accent-card accent-green">
                    <div class="erp-accent-title" style="color:#15803D;">Stock de Seguridad</div>
                    <div class="erp-accent-sub">{trace['daily_demand']:.2f} × {trace['safety_stock_days']} días de colchón</div>
                    <div class="erp-accent-val" style="color:#15803D;">{trace['safety_stock']:.2f} uds</div>
                </div>
                <div class="erp-accent-card accent-slate">
                    <div class="erp-accent-title" style="color:#334155;">Base PR y Tiempo de Distribución</div>
                    <div class="erp-accent-sub">Tránsito: {trace['lead_time_days']} días · ({trace['daily_demand']:.2f} × {trace['lead_time_days']}) + {trace['safety_stock']:.2f}</div>
                    <div class="erp-accent-val">{trace['base_rop']:.2f} uds</div>
                </div>
                <div class="erp-accent-card accent-blue">
                    <div class="erp-accent-title" style="color:#1D4ED8;">Punto de Reorden (PR)</div>
                    <div class="erp-accent-sub">Base PR ({trace['base_rop']:.2f}) + Exhibición ({trace['display_min_qty']})</div>
                    <div class="erp-accent-val">{trace['reorder_point']:.2f} uds</div>
                </div>
                <div class="erp-accent-card accent-green">
                    <div class="erp-accent-title" style="color:#15803D;">Inventario Ideal + Exhibición (Techo)</div>
                    <div class="erp-accent-sub">({trace['daily_demand']:.2f} × {trace['ideal_coverage_days']} días × {trace['effective_factor']:.2f}) + {trace['display_min_qty']}</div>
                    <div class="erp-accent-val" style="color:#15803D;">{trace['target_ceiling']:.2f} uds</div>
                </div>
                <div class="erp-accent-card accent-slate">
                    <div class="erp-accent-title" style="color:#334155;">Inventario Efectivo Tienda</div>
                    <div class="erp-accent-sub">Físico ({trace['store_on_hand']}) + En tránsito ({trace['store_in_transit']})</div>
                    <div class="erp-accent-val">{trace['effective_store_stock']} uds</div>
                </div>
                <div class="erp-accent-card accent-green">
                    <div class="erp-accent-title" style="color:#15803D;">Ventana de Ventas y Disponible CD</div>
                    <div class="erp-accent-sub">Ventana: {trace['lookback_days']} días · CD disponible: {trace['hub_available_before']} uds</div>
                    <div class="erp-accent-val" style="color:#714B67;">Pedido Final: {trace['allocated_qty']} uds</div>
                </div>
            </div>
        </div>
        """
    )


# ==================== VIEW 3: WIZARD EJECUTAR CÁLCULO ====================
def render_wizard_view(conn) -> None:
    routes_df = pd.read_sql_query("SELECT id, code, name, default_lead_time_days FROM routes ORDER BY id", conn)
    stores_df = pd.read_sql_query(
        "SELECT id, code, name, route_id FROM stores WHERE is_active = 1 ORDER BY code",
        conn,
    )
    cats_df = pd.read_sql_query("SELECT id, code, name FROM categories ORDER BY id", conn)
    prods_df = pd.read_sql_query("SELECT id, sku, name FROM products WHERE is_active = 1 ORDER BY sku", conn)

    _, center, _ = st.columns([0.5, 2.6, 0.5])
    with center:
        render_html(
            """
            <div class="erp-sheet" style="margin-bottom:0;">
                <h3 style="margin:0 0 4px 0; color:#111827;">Calcular Punto de Reorden</h3>
                <p style="margin:0; font-size:0.86rem; color:#6B7280;">
                    Selecciona el modo de ejecución y filtros opcionales. El motor ejecuta el cálculo en tabla temporal SQL
                    (Zero-Waste) y reserva virtualmente el stock del Centro de Distribución.
                </p>
            </div>
            """
        )
        with st.container(border=True):
            mode = st.radio(
                "Modo de Ejecución",
                options=["Por Ruta(s)", "Personalizado"],
                horizontal=True,
            )

            route_ids = None
            store_ids = None
            scope_parts: list[str] = []

            if mode == "Por Ruta(s)":
                route_map = {
                    f"{r['code']} · {r['name']} ({r['default_lead_time_days']}d tránsito)": int(r["id"])
                    for _, r in routes_df.iterrows()
                }
                chosen_routes = st.multiselect(
                    "Rutas",
                    options=list(route_map.keys()),
                    placeholder="Deja vacío para calcular todas las rutas",
                )
                route_ids = [route_map[r] for r in chosen_routes] or None
                scope_parts.append(
                    f"Por Ruta(s): {', '.join(chosen_routes)}" if chosen_routes else "Por Ruta(s): Todas"
                )
            else:
                store_map = {f"[{r['code']}] - {r['name']}": int(r["id"]) for _, r in stores_df.iterrows()}
                chosen_stores = st.multiselect(
                    "Tiendas específicas",
                    options=list(store_map.keys()),
                    placeholder="Selecciona una o varias tiendas",
                )
                store_ids = [store_map[s] for s in chosen_stores] or None
                scope_parts.append(
                    f"Personalizado: {len(chosen_stores)} tienda(s)" if chosen_stores else "Personalizado: Todas"
                )

            st.markdown('<div class="erp-section-title" style="margin-top:12px;">Filtrar (Opcional)</div>', unsafe_allow_html=True)
            f1, f2 = st.columns(2)
            cat_map = {r["name"]: int(r["id"]) for _, r in cats_df.iterrows()}
            chosen_cats = f1.multiselect("Categoría", options=list(cat_map.keys()), placeholder="Todas")
            prod_map = {f"{r['sku']} · {r['name']}": int(r["id"]) for _, r in prods_df.iterrows()}
            chosen_prods = f2.multiselect("Productos", options=list(prod_map.keys()), placeholder="Todos")

            category_ids = [cat_map[c] for c in chosen_cats] or None
            product_ids = [prod_map[p] for p in chosen_prods] or None

            st.divider()
            b1, b2, _ = st.columns([1.2, 0.9, 2.0])
            if b1.button("Ejecutar Cálculo", type="primary", width="stretch"):
                res = run_reorder_calculation(
                    conn,
                    GlobalEngineConfig(
                        lookback_days=st.session_state["lookback_days"],
                        use_display_floor=st.session_state["use_display_floor"],
                        reference_date=DEFAULT_REFERENCE_DATE,
                    ),
                    store_ids=store_ids,
                    route_ids=route_ids,
                    category_ids=category_ids,
                    product_ids=product_ids,
                    scope_label=" | ".join(scope_parts),
                )
                st.session_state["selected_order_id"] = None
                st.session_state["nav"] = "pedidos"
                st.session_state["flash_msg"] = (
                    "success" if res.status == "completed" else "warning",
                    res.summary_message,
                )
                st.rerun()
            if b2.button("Cancelar", width="stretch"):
                st.session_state["nav"] = "pedidos"
                st.rerun()


# ==================== VIEW 4: REPORTES (HISTORIAL, EXCLUSIONES, CD) ====================
def render_reports_view(conn) -> None:
    st.markdown("### Reportes y Monitoreo")
    sub = st.segmented_control(
        "Sección de Reportes",
        options=["Historial de Ejecuciones", "Exclusiones por Tienda", "Centro de Distribución y Compromisos"],
        default="Historial de Ejecuciones",
        label_visibility="collapsed",
    )

    if sub == "Historial de Ejecuciones":
        runs_df = fetch_runs_df(conn)
        if runs_df.empty:
            st.info("No hay ejecuciones registradas.")
            return

        latest = runs_df.iloc[0]
        is_ok = latest["status"] == "completed"
        pct = 100
        render_html(
            f"""
            <div class="erp-sheet">
                <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:14px;">
                    <h2 style="margin:0; color:#111827;">PR-{int(latest['run_id']):04d}-{latest['reference_date'].replace('-', '')}</h2>
                    <div class="erp-statusbar">
                        <span class="erp-stage">Pendiente</span>
                        <span class="erp-stage">En Ejecución</span>
                        <span class="erp-stage erp-stage-active">{'Finalizado' if is_ok else 'Sin Cambios'}</span>
                    </div>
                </div>
                <div style="display:grid; grid-template-columns: 1fr 1fr; gap:24px;">
                    <div>
                        <div class="erp-section-title">Progreso</div>
                        <div class="erp-meta-row"><strong>Paso actual:</strong> Completado ({latest['scope_label']})</div>
                        <div class="erp-meta-row"><strong>Progreso:</strong> {pct}%</div>
                        <div class="erp-progress-track"><div class="erp-progress-fill" style="width:{pct}%;"></div></div>
                        <div class="erp-meta-row" style="margin-top:10px;"><strong>Resumen:</strong> {latest['summary_message']}</div>
                    </div>
                    <div>
                        <div class="erp-section-title">Embudo Diagnóstico (Zero-Waste DB)</div>
                        <div class="erp-meta-row"><strong>Pares evaluados:</strong> {int(latest['evaluated_pairs'])}</div>
                        <div class="erp-meta-row"><strong>Excluidos por reglas/estado:</strong> {int(latest['excluded_pairs'])}</div>
                        <div class="erp-meta-row"><strong>Bajo Punto de Reorden:</strong> {int(latest['below_rop_pairs'])}</div>
                        <div class="erp-meta-row"><strong>Líneas persistidas:</strong> {int(latest['persisted_lines'])} ({int(latest['total_units_suggested'])} uds)</div>
                    </div>
                </div>
            </div>
            """
        )

        hist_tbl = runs_df[
            [
                "run_id",
                "run_at",
                "status",
                "scope_label",
                "evaluated_pairs",
                "excluded_pairs",
                "below_rop_pairs",
                "persisted_lines",
                "total_units_suggested",
            ]
        ].copy()
        hist_tbl.columns = [
            "Run",
            "Fecha/Hora",
            "Estado",
            "Alcance",
            "Evaluados",
            "Excluidos",
            "Bajo PR",
            "Persistidos",
            "Unidades",
        ]
        st.dataframe(hist_tbl, width="stretch", hide_index=True)

    elif sub == "Exclusiones por Tienda":
        ex_df = fetch_latest_exclusions_df(conn)
        if ex_df.empty:
            st.info("No se registraron exclusiones en la última corrida.")
        else:
            ex_view = ex_df.copy()
            ex_view["rule_scope"] = ex_view["rule_scope"].map(SCOPE_LABELS)
            ex_view.columns = [
                "Run",
                "Cod. Tienda",
                "Tienda",
                "SKU",
                "Producto",
                "Categoría",
                "Tipo de Regla",
                "Motivo",
            ]
            st.dataframe(ex_view, width="stretch", hide_index=True)

    else:
        hub_df = fetch_hub_availability_df(conn)
        transfers_df = fetch_transfers_df(conn)
        commitments_df = fetch_commitments_df(conn)

        st.markdown("#### Disponibilidad Real en Centro de Distribución")
        hub_v = hub_df[
            ["bin_location", "sku", "product_name", "physical_qty", "reserved_qty", "linked_qty", "available_qty"]
        ].copy()
        hub_v.columns = [
            "Ubicación",
            "SKU",
            "Producto",
            "Stock Físico",
            "Reservado (Sugerido)",
            "Vinculado (Traslado)",
            "Disponible Real",
        ]
        st.dataframe(hub_v, width="stretch", hide_index=True)

        st.markdown("#### Traslados Internos y Compromisos Virtuales")
        if not transfers_df.empty:
            trf_v = transfers_df[["transfer_code", "order_code", "store_name", "state", "total_units", "created_at"]].copy()
            trf_v["state"] = trf_v["state"].map(STATE_LABELS)
            trf_v.columns = ["Traslado", "Pedido", "Tienda", "Estado", "Unidades", "Creado"]
            st.dataframe(trf_v, width="stretch", hide_index=True)

        if not commitments_df.empty:
            cm_v = commitments_df[["commitment_id", "state", "sku", "store_name", "order_code", "transfer_code", "quantity"]].copy()
            cm_v["state"] = cm_v["state"].map(STATE_LABELS)
            cm_v.columns = ["ID", "Estado", "SKU", "Tienda", "Pedido", "Traslado", "Cantidad"]
            st.dataframe(cm_v.head(40), width="stretch", hide_index=True)


# ==================== VIEW 5: CONFIGURACIÓN (VARIABLES DEL ALGORITMO + TIENDAS) ====================
def render_config_view(conn) -> None:
    st.markdown("### Configuración")
    sub = st.segmented_control(
        "Sección de Configuración",
        options=["Variables del Algoritmo", "Parámetros por Tienda", "Rutas y Exclusiones"],
        default="Variables del Algoritmo",
        label_visibility="collapsed",
    )

    if sub == "Variables del Algoritmo":
        render_html(
            """
            <div style="margin: 8px 0 14px 0;">
                <h2 style="margin:0; color:#111827;">Variables del Algoritmo</h2>
                <p style="margin:2px 0 0 0; color:#6B7280; font-size:0.9rem;">
                    Ajusta los parámetros globales y fechas festivas excluidas que usa el motor de Punto de Reorden.
                </p>
            </div>
            """
        )

        v1, v2 = st.columns(2, gap="large")
        with v1:
            render_html(
                """
                <div class="erp-var-card">
                    <div class="erp-var-header">
                        <span class="erp-num-badge">1</span>
                        <span class="erp-var-title">CANTIDAD VENDIDA</span>
                        <span class="erp-tag-gray">Dato Fijo</span>
                    </div>
                    <div style="font-size:0.86rem; color:#4B5563;">
                        Unidades vendidas en la ventana de histórico filtrando <strong>únicamente días con stock real</strong>
                        y omitiendo fechas festivas configuradas.
                    </div>
                    <div class="erp-holiday-callout">
                        🔔 <strong>Exclusión días festivos:</strong> las fechas registradas no distorsionan el divisor de días con stock.
                    </div>
                </div>
                """
            )
            new_lookback = st.number_input(
                "Ventana de ventas (días)",
                min_value=15,
                max_value=90,
                value=int(st.session_state["lookback_days"]),
                step=5,
            )
            holidays_df = pd.read_sql_query(
                "SELECT holiday_date AS Fecha, description AS Descripción FROM excluded_holidays ORDER BY holiday_date DESC",
                conn,
            )
            st.dataframe(holidays_df, width="stretch", hide_index=True)

        with v2:
            render_html(
                """
                <div class="erp-var-card">
                    <div class="erp-var-header">
                        <span class="erp-num-badge">2</span>
                        <span class="erp-var-title">INVENTARIO IDEAL Y EXHIBICIÓN</span>
                        <span class="erp-tag-gold">Cálculo</span>
                    </div>
                    <div style="font-size:0.86rem; color:#4B5563;">
                        Meta base calculada con los días de cobertura ideal de cada tienda y la jerarquía de factores.
                    </div>
                    <div class="erp-formula-box">
                        Base PR = (Consumo × T. Distribución) + Stock Seguridad<br/>
                        Techo Ideal = (Consumo × Días Ideal × Factor) + Exhibición
                    </div>
                    <div style="font-size:0.82rem; color:#6B7280;">
                        <strong>Prioridad de Factor:</strong> SKU-Tienda &gt; Tienda-Categoría &gt; Categoría Global &gt; Tienda.
                    </div>
                </div>
                """
            )
            new_display = st.toggle(
                "Activar Mínimo de Exhibición (Imagen) en Punto de Reorden y Techo Ideal",
                value=bool(st.session_state["use_display_floor"]),
            )
            if st.button("💾 Guardar Variables y Recalcular", type="primary", width="stretch"):
                st.session_state["lookback_days"] = int(new_lookback)
                st.session_state["use_display_floor"] = bool(new_display)
                res = run_reorder_calculation(
                    conn,
                    GlobalEngineConfig(
                        lookback_days=int(new_lookback),
                        use_display_floor=bool(new_display),
                        reference_date=DEFAULT_REFERENCE_DATE,
                    ),
                    scope_label="Recálculo tras cambio de Variables del Algoritmo",
                )
                st.session_state["flash_msg"] = (
                    "success" if res.status == "completed" else "warning",
                    res.summary_message,
                )
                st.rerun()

    elif sub == "Parámetros por Tienda":
        store_params_df = fetch_store_params_df(conn)
        st.caption("Edita los parámetros operativos por tienda y recalcula al instante.")
        edited = st.data_editor(
            store_params_df,
            hide_index=True,
            width="stretch",
            disabled=["store_id", "code", "name", "route_name", "store_tier"],
            column_config={
                "store_id": None,
                "code": "Código",
                "name": "Tienda",
                "route_name": "Ruta",
                "store_tier": "Tier",
                "lead_time_days": st.column_config.NumberColumn("T. Distribución (días)", min_value=1, max_value=30, step=1),
                "safety_stock_days": st.column_config.NumberColumn("Stock Seguridad (días)", min_value=0, max_value=30, step=1),
                "ideal_coverage_days": st.column_config.NumberColumn("Inventario Ideal (días)", min_value=5, max_value=90, step=1),
                "store_factor": st.column_config.NumberColumn("Factor Tienda", min_value=0.2, max_value=3.0, step=0.05, format="%.2f"),
                "max_capacity_units": st.column_config.NumberColumn("Capacidad Máx (uds)", min_value=0, max_value=1000, step=10),
            },
        )
        if st.button("💾 Guardar Parámetros por Tienda y Recalcular", type="primary"):
            for _, srow in edited.iterrows():
                conn.execute(
                    """
                    UPDATE stores
                    SET lead_time_days = ?, safety_stock_days = ?, ideal_coverage_days = ?,
                        store_factor = ?, max_capacity_units = ?
                    WHERE id = ?
                    """,
                    (
                        int(srow["lead_time_days"]),
                        int(srow["safety_stock_days"]),
                        int(srow["ideal_coverage_days"]),
                        float(srow["store_factor"]),
                        int(srow["max_capacity_units"]),
                        int(srow["store_id"]),
                    ),
                )
            conn.commit()
            res = run_reorder_calculation(
                conn,
                GlobalEngineConfig(
                    lookback_days=st.session_state["lookback_days"],
                    use_display_floor=st.session_state["use_display_floor"],
                    reference_date=DEFAULT_REFERENCE_DATE,
                ),
                scope_label="Recálculo por edición de Parámetros por Tienda",
            )
            st.session_state["flash_msg"] = (
                "success" if res.status == "completed" else "warning",
                res.summary_message,
            )
            st.rerun()

    else:
        r1, r2 = st.columns(2)
        with r1:
            st.markdown("#### Rutas de Despacho")
            routes_v = pd.read_sql_query(
                "SELECT code AS Código, name AS Ruta, default_lead_time_days AS 'T. Distribución Base (días)' FROM routes ORDER BY id",
                conn,
            )
            st.dataframe(routes_v, width="stretch", hide_index=True)

        with r2:
            st.markdown("#### Reglas de Exclusión Activas")
            rules_v = pd.read_sql_query(
                """
                SELECT
                    er.scope AS Alcance,
                    COALESCE(s.name, 'Todas') AS Tienda,
                    COALESCE(p.sku, c.name, '-') AS Objetivo,
                    er.reason AS Motivo
                FROM exclusion_rules er
                LEFT JOIN stores s ON s.id = er.store_id
                LEFT JOIN products p ON p.id = er.product_id
                LEFT JOIN categories c ON c.id = er.category_id
                WHERE er.is_active = 1
                """,
                conn,
            )
            rules_v["Alcance"] = rules_v["Alcance"].map(SCOPE_LABELS)
            st.dataframe(rules_v, width="stretch", hide_index=True)


def main() -> None:
    st.set_page_config(
        page_title="Punto de Reorden · NovaRetail ERP",
        page_icon="📦",
        layout="wide",
        initial_sidebar_state="collapsed",
    )
    init_session_state()
    inject_erp_css()
    ensure_initialized_db()
    render_top_navbar()

    if "flash_msg" in st.session_state:
        level, text = st.session_state.pop("flash_msg")
        if level == "success":
            st.success(text)
        elif level == "warning":
            st.warning(text)
        elif level == "error":
            st.error(text)
        else:
            st.info(text)

    conn = get_connection(DB_PATH)
    try:
        nav = st.session_state["nav"]
        if nav == "pedidos":
            render_orders_view(conn)
        elif nav == "detalle":
            render_product_detail_view(conn)
        elif nav == "calcular":
            render_wizard_view(conn)
        elif nav == "reportes":
            render_reports_view(conn)
        else:
            render_config_view(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
