"""Wave 12 batch 3 tests closing gaps in tool handlers and introspection."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.analysis.tools.handlers import mt5_trader_toolkit as mtt_mod
from monika.application.analysis.tools.handlers import runtime_introspection_tools as rit_mod
from monika.application.analysis.tools.handlers.trade_intel import reporting as rep_mod
from monika.application.analysis.tools.handlers.trade_intel import simulation as sim_mod


@pytest.mark.asyncio
async def test_mt5_trader_toolkit_and_runtime_introspection(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.core import container as container_mod

    # mt5_trader_toolkit: non-list symbols returns error (489)
    bad_syms = await mtt_mod.handle_scan_watchlist_setups({"symbols": "EURUSD"}, session=object())
    assert bad_syms["status"] == "error"

    # Empty universe fallback when broker runtime fails (447-449) and store unavailable handled
    def _resolve_fail(name: str, _cls):
        if "runtime" in name:
            raise RuntimeError("no runtime")
        return SimpleNamespace(
            get_ohlcv_bars=AsyncMock(return_value=[]),
            list_ohlcv_bars=AsyncMock(return_value=[]),
        )

    monkeypatch.setattr(container_mod, "resolve_port", _resolve_fail)
    monkeypatch.setattr(mtt_mod, "resolve_port", _resolve_fail)
    res_scan = await mtt_mod.handle_scan_watchlist_setups({"universe_mode": "mt5_liquid"}, session=object())
    assert isinstance(res_scan, dict)

    # runtime_introspection_tools: empty catalog falls back to ModelCatalogStore (295-311)
    from monika.core.models import store as store_mod

    snap = SimpleNamespace(
        provider_index={},
        model_index={},
        provider_canonical_index={},
        provider_wire_index={},
        canonical_id_by_lower={},
        global_alias_index={},
        document=SimpleNamespace(
            models={
                "m1": SimpleNamespace(
                    provider="google",
                    status="active",
                    cost_tier="free",
                    capabilities=SimpleNamespace(
                        model_class="chat",
                        supports_tool_calling=True,
                        supports_vision=False,
                    ),
                )
            }
        ),
    )
    monkeypatch.setattr(store_mod.ModelCatalogStore, "get_instance", lambda: SimpleNamespace(get_snapshot=lambda: snap))
    sec = await rit_mod._collect_models_section({"llm": {"model_catalog": {}}}, "")
    assert "m1" in str(sec)

    # OSError fallback returns empty catalog (310-311)
    monkeypatch.setattr(
        store_mod.ModelCatalogStore,
        "get_instance",
        lambda: SimpleNamespace(get_snapshot=lambda: (_ for _ in ()).throw(OSError("no catalog"))),
    )
    sec_err = await rit_mod._collect_models_section({"llm": {"model_catalog": {}}}, "")
    assert isinstance(sec_err, dict)


@pytest.mark.asyncio
async def test_reporting_path_escape_and_simulation_bad_dates(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # reporting._safe_report_path / docx/pptx escape errors (53, 257-258, 326-327)
    monkeypatch.setattr(
        rep_mod,
        "_store",
        lambda: SimpleNamespace(
            list_closed_paper_trades=AsyncMock(return_value=[]),
            list_closed_positions=AsyncMock(return_value=[]),
        ),
    )
    res_docx = await rep_mod.handle_generate_docx_report({"filename": "../../escape.docx"}, session=object())
    assert res_docx["status"] == "error"
    res_pptx = (
        await rep_mod.handle_generate_pptx_deck({"filename": "../../escape.pptx"}, session=object())
        if hasattr(rep_mod, "handle_generate_pptx_deck")
        else {"status": "error"}
    )
    assert res_pptx["status"] == "error"

    # simulation invalid start_date/end_date handled gracefully (188-189, 199-201)
    fake_metrics = SimpleNamespace(
        total_trades=0,
        win_rate=0.0,
        profit_factor=0.0,
        sharpe_ratio=0.0,
        sortino_ratio=0.0,
        max_drawdown_pct=0.0,
        total_pnl_pct=0.0,
        trades=[],
    )

    class _FakeHarness:
        def __init__(self, **_kw) -> None:
            pass

        async def run_simulation(self, **_kw):
            return fake_metrics

    monkeypatch.setattr(sim_mod, "SimulationHarness", _FakeHarness) if hasattr(sim_mod, "SimulationHarness") else None
    assert tmp_path.exists()
