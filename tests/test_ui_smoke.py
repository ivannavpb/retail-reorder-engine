"""End-to-end Streamlit UI smoke tests covering all ERP views and order workflow."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

APP_PATH = Path(__file__).resolve().parent.parent / "app.py"


def _assert_clean_render(at: AppTest) -> None:
    assert not at.exception, [str(e) for e in at.exception]
    indented_html = [
        m.value[:80]
        for m in at.markdown
        if any(line.startswith("    <") for line in m.value.splitlines())
    ]
    assert not indented_html, f"Found HTML lines indented as Markdown code blocks: {indented_html}"


def test_erp_ui_navigation_and_order_processing_flow() -> None:
    at = AppTest.from_file(str(APP_PATH), default_timeout=30)
    at.run()
    _assert_clean_render(at)

    # Reset demo to guarantee clean starting state
    at.button(key="nav_reset").click().run()
    _assert_clean_render(at)

    # Open first suggested order -> click Procesar -> click Confirmar Recepción
    open_btns = [b for b in at.button if (b.key or "").startswith("open_ord_")]
    assert open_btns, "Expected at least one Kanban order card button"
    open_btns[0].click().run()
    _assert_clean_render(at)

    proc_btns = [b for b in at.button if b.label == "Procesar"]
    assert proc_btns, "Expected 'Procesar' button in suggested order sheet"
    proc_btns[0].click().run()
    _assert_clean_render(at)

    recv_btns = [b for b in at.button if b.label == "Confirmar Recepción"]
    assert recv_btns, "Expected 'Confirmar Recepción' button after processing order"
    recv_btns[0].click().run()
    _assert_clean_render(at)

    # Navigate across all remaining views
    for nav_key in ("detalle", "calcular", "reportes", "config", "pedidos"):
        at.button(key=f"nav_{nav_key}").click().run()
        _assert_clean_render(at)

    # Restore clean demo state for local users
    at.button(key="nav_reset").click().run()
    _assert_clean_render(at)
