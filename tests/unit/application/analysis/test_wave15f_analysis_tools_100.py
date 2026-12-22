"""Wave 15F tests closing exact residual gaps in reporting, simulation, and system_tools."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.analysis.tools.handlers.trade_intel import reporting as rep_mod
from monika.application.analysis.tools.handlers.trade_intel import simulation as sim_mod
from monika.application.analysis.tools.mixins import system_tools as st_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort


def _swap(container: ServiceContainer, key: str, value: object) -> tuple[bool, object]:
    had = container.has(key)
    prev = container.get(key) if had else None
    container.register_instance(key, value)
    return had, prev


def _restore(container: ServiceContainer, key: str, had: bool, prev: object) -> None:
    if had and prev is not None:
        container.register_instance(key, prev)


@pytest.mark.asyncio
async def test_reporting_path_escape_missing_pending_and_pdf_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Covers reporting.py: 53 (is_relative_to guard), 207->exit (missing abs_path), 401-403 (weasyprint fallback to html)
    from monika.core import paths as paths_mod

    monkeypatch.setattr(paths_mod, "get_data_dir", lambda: tmp_path)
    orig_resolve = Path.resolve

    def _escape_resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "escape.html":
            return Path(tmp_path.parent / "escaped_outside.html")
        return orig_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", _escape_resolve)
    with pytest.raises(ValueError, match="escapes reports directory"):
        rep_mod._resolve_safe_report_path("escape.html", default_filename="d.html", allowed_exts=(".html",))
    monkeypatch.setattr(Path, "resolve", orig_resolve)

    added: list[dict[str, object]] = []
    exec_obj = SimpleNamespace(add_pending_file=lambda **kw: added.append(kw))
    await rep_mod._deliver_pending_report_file(
        executor=exec_obj, filepath=str(tmp_path / "does_not_exist.xlsx"), caption="c"
    )
    assert added == []

    # PDF fallback when weasyprint raises
    import builtins

    real_import = builtins.__import__

    def _block_weasy(name: str, *args: object, **kwargs: object) -> object:
        if name == "weasyprint":
            raise ImportError("no weasyprint")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_weasy)
    res = await rep_mod.handle_generate_tearsheet_report({"format": "pdf"}, session=None, executor=exec_obj)
    assert res["status"] == "success"
    assert res["filepath"].endswith(".html")
    assert len(added) == 1


@pytest.mark.asyncio
async def test_simulation_invalid_dates_and_live_scan_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers simulation.py: 188-189 (invalid end_date), 199-201 (invalid start_date), 691 (live_candidates populated)
    from monika.application.analysis.scanner import multitf_opportunity_scanner as scan_mod
    from monika.application.analysis.strategies import registry as reg_mod
    from monika.application.backtest import isolated_strategy_harness as ish_mod
    from monika.application.backtest import weekly_consistency as wc_mod

    class _DummyStrat:
        pass

    class _DummyHarness:
        def __init__(self, **_kw: object) -> None:
            return None

        async def run_simulation(self, **_kw: object) -> object:
            return SimpleNamespace(
                total_trades=0,
                winning_trades=0,
                losing_trades=0,
                win_rate_pct=0.0,
                profit_factor=0.0,
                net_pnl_usd=0.0,
                net_pnl_pct=0.0,
                total_pnl_pct=0.0,
                max_drawdown_pct=0.0,
                sharpe_ratio=0.0,
                sortino_ratio=0.0,
                trades=[],
            )

    monkeypatch.setattr(reg_mod, "STRATEGY_REGISTRY", {"smc_fvg": _DummyStrat})
    monkeypatch.setattr(ish_mod, "IsolatedStrategyBacktestHarness", _DummyHarness)
    monkeypatch.setattr(wc_mod, "compute_weekly_and_robustness_metrics", lambda *_a, **_k: {})

    res_sim = await sim_mod.handle_run_strategy_backtest(
        {"symbol": "EURUSD", "strategy": "smc_fvg", "start_date": "bad-start", "end_date": "bad-end"},
        session=SimpleNamespace(),
    )
    assert res_sim["status"] == "success"

    container = ServiceContainer.get_instance()
    fake_trade_store = MagicMock(spec=ToolTradeIntelStorePort)
    fake_trade_store.get_latest_fundamental_brief = AsyncMock(
        return_value=SimpleNamespace(
            risk_sentiment="risk_on",
            confidence=0.8,
            generated_at=datetime(2026, 8, 10, 12, 0, tzinfo=timezone.utc),
            structured_json='{"macro_themes": []}',
        )
    )
    fake_trade_store.list_asset_analyses = AsyncMock(return_value=[])
    fake_mkt_store = MagicMock(spec=ToolMarketStorePort)
    had_t, prev_t = _swap(container, "tool_trade_intel_store", fake_trade_store)
    had_m, prev_m = _swap(container, "tool_market_store", fake_mkt_store)
    monkeypatch.setattr(
        scan_mod,
        "load_and_scan_from_store",
        AsyncMock(return_value={"candidates": [{"symbol": "EURUSD", "score": 0.9}]}),
    )
    try:
        res_scan = await sim_mod.handle_trigger_market_scan(
            {"symbols": "EURUSD"},
            session=SimpleNamespace(),
            executor=SimpleNamespace(settings={}),
        )
        assert res_scan["status"] == "success"
        assert res_scan["live_multitf_candidates"] == [{"symbol": "EURUSD", "score": 0.9}]
    finally:
        _restore(container, "tool_trade_intel_store", had_t, prev_t)
        _restore(container, "tool_market_store", had_m, prev_m)


@pytest.mark.asyncio
async def test_system_tools_brief_and_paper_perf_with_symbol(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers system_tools.py: 77-83 (_tool_get_comprehensive_asset_brief), 201 (clean_sym branch in paper perf)
    from monika.application.analysis.tools.handlers import comprehensive_asset_brief as cab_mod
    from monika.application.analytics import paper_tracker as pt_mod

    monkeypatch.setattr(
        cab_mod.ComprehensiveAssetBriefHandler,
        "execute",
        AsyncMock(return_value={"ok": True}),
    )
    monkeypatch.setattr(
        pt_mod.PaperTracker,
        "get_statistics",
        AsyncMock(return_value={"total_trades": 2, "wins": 1, "losses": 1, "win_rate_pct": 50.0}),
    )
    monkeypatch.setattr(pt_mod.PaperTracker, "simulate_equity_curve", AsyncMock(return_value=[]))
    monkeypatch.setattr(pt_mod.PaperTracker, "get_suspended_symbols", AsyncMock(return_value=[]))

    comp = st_mod.SystemToolsComponent.__new__(st_mod.SystemToolsComponent)
    comp.settings = {}
    comp.session = SimpleNamespace()
    brief = await comp._tool_get_comprehensive_asset_brief({"symbol": "EURUSD"})
    assert brief == {"ok": True}

    perf = await comp._tool_get_paper_trading_performance({"symbol": "EUR/USD", "days_back": 7})
    assert perf["symbol_filter"] == "EURUSD" and perf["total_trades"] == 2
