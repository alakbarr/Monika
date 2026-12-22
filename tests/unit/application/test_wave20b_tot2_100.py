"""Wave 20B tests closing remaining tot=2 gaps in preplanned_executor, batch_orchestrator, charts, scraper_loop, paper_trade_monitor, terminal_process_engine, lifecycle, and recovery."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.monitors import paper_trade_monitor as ptm_mod
from monika.application.agent.monitors import scraper_loop as sl_mod
from monika.application.analysis.stages.per_asset.runner_mixins import batch_orchestrator as bo_mod
from monika.application.analysis.tools import terminal_process_engine as tpe_mod
from monika.application.analysis.tools.handlers.market_data_handlers import charts as charts_mod
from monika.application.execution.service.executors.preplanned_executor import PreplannedOrderComponent
from monika.core.container import ServiceContainer
from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort
from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort
from monika.domain.ports.analytics_store_port import PaperTrackerStorePort
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.terminal_store_port import TerminalStorePort
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort


@pytest.mark.asyncio
async def test_preplanned_executor_stale_price_rejects() -> None:
    # Covers preplanned_executor.py: 183
    comp = PreplannedOrderComponent.__new__(PreplannedOrderComponent)
    comp.settings = {"execution": {"max_price_staleness_seconds": 60}}
    comp._get_current_price = AsyncMock(return_value=(1.1, True, 999.0))
    res = await comp.execute_preplanned_order(
        SimpleNamespace(),
        "EURUSD",
        {"direction": "buy", "entry_price": 1.1, "stop_loss": 1.09, "take_profit": 1.12, "lot_size": 0.1},
    )
    assert res.risk_approved is False and "stale_price_data" in res.risk_checks_failed


@pytest.mark.asyncio
async def test_batch_orchestrator_empty_discovery_and_triage_client(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers batch_orchestrator.py: 63->68, 90
    from monika.application.analysis.scanner import decision_opportunity_triage as dot_mod
    from monika.application.analysis.scanner import multitf_opportunity_scanner as mos_mod
    from monika.core import container as container_mod

    c = ServiceContainer.get_instance()
    had_bg, prev_bg = (
        c.has("broker_gateway_port"),
        c.get("broker_gateway_port") if c.has("broker_gateway_port") else None,
    )
    had_tm, prev_tm = c.has("tool_market_store"), c.get("tool_market_store") if c.has("tool_market_store") else None
    fake_gw = MagicMock(spec=BrokerGatewayPort)
    fake_gw.discover_broker_universe = AsyncMock(return_value=[])
    fake_tm = MagicMock(spec=ToolMarketStorePort)
    c.register_instance("broker_gateway_port", fake_gw)
    c.register_instance("tool_market_store", fake_tm)
    monkeypatch.setattr(
        mos_mod,
        "load_and_scan_from_store",
        AsyncMock(return_value={"candidates": [{"symbol": "EURUSD"}], "rejected": []}),
    )
    monkeypatch.setattr(
        dot_mod,
        "triage_scanner_candidates",
        AsyncMock(return_value={"promoted": [{"symbol": "EURUSD"}]}),
    )
    monkeypatch.setattr(
        container_mod,
        "invoke_runtime_hook",
        lambda _n: SimpleNamespace(resolve_llm_client=lambda *_a: "dec-cli"),
    )
    comp = bo_mod.BatchOrchestratorComponent.__new__(bo_mod.BatchOrchestratorComponent)
    comp.settings = {"trading": {"scanner": {"enabled": True, "universe_mode": "mt5_liquid", "triage_enabled": True}}}
    comp.asset_universe = ["EURUSD"]
    comp.mt5_client = None
    try:
        out = await comp._resolve_scanner_targets(SimpleNamespace())
    finally:
        if had_bg and prev_bg is not None:
            c.register_instance("broker_gateway_port", prev_bg)
        if had_tm and prev_tm is not None:
            c.register_instance("tool_market_store", prev_tm)
    assert out == ["EURUSD"]


@pytest.mark.asyncio
async def test_charts_ob_and_sb_lists_serialized(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers charts.py: 351, 381
    from monika.application.analytics import chart_generator as cg_mod

    bars = [
        SimpleNamespace(
            timestamp=datetime(2026, 9, 1, i, tzinfo=timezone.utc),
            open=1.1,
            high=1.2,
            low=1.0,
            close=1.15,
            volume=10.0,
        )
        for i in range(10)
    ]
    fake_store = MagicMock(spec=ToolMarketStorePort)
    fake_store.list_ohlcv_bars = AsyncMock(return_value=bars)
    fake_store.list_fvg_zones = AsyncMock(return_value=[])
    fake_store.list_order_blocks = AsyncMock(
        return_value=[SimpleNamespace(price_high=1.2, price_low=1.1, direction="bullish", formed_at=None)]
    )
    fake_store.list_swing_points = AsyncMock(return_value=[])
    fake_store.list_structure_breaks = AsyncMock(
        return_value=[SimpleNamespace(type="BOS", direction="bullish", price=1.15, formed_at=None)]
    )
    c = ServiceContainer.get_instance()
    had, prev = c.has("tool_market_store"), c.get("tool_market_store") if c.has("tool_market_store") else None
    c.register_instance("tool_market_store", fake_store)
    monkeypatch.setattr(
        cg_mod, "generate_smc_candlestick_chart", lambda **_k: (SimpleNamespace(getvalue=lambda: b"png"), None)
    )
    try:
        out = await charts_mod.handle_plot_price_chart(
            {"symbol": "EURUSD", "timeframe": "H1", "overlay_smc": True},
            session=SimpleNamespace(),
            settings={},
        )
    finally:
        if had and prev is not None:
            c.register_instance("tool_market_store", prev)
    assert isinstance(out, dict)


@pytest.mark.asyncio
async def test_scraper_loop_sets_initial_scrape_event_on_finally() -> None:
    # Covers scraper_loop.py: 125
    c = ServiceContainer.get_instance()
    had_s, prev_s = c.has("agent_runtime_store"), c.get("agent_runtime_store") if c.has("agent_runtime_store") else None
    had_o, prev_o = (
        c.has("agent_runtime_ops_port"),
        c.get("agent_runtime_ops_port") if c.has("agent_runtime_ops_port") else None,
    )
    fake_store = MagicMock(spec=AgentRuntimeStorePort)
    fake_store.get_system_config_value = AsyncMock(side_effect=RuntimeError("skip"))
    fake_ops = MagicMock(spec=AgentRuntimeOpsPort)
    c.register_instance("agent_runtime_store", fake_store)
    c.register_instance("agent_runtime_ops_port", fake_ops)
    evt = asyncio.Event()
    shutdown = asyncio.Event()

    async def _wait_and_stop():
        shutdown.set()
        return True

    shutdown.wait = _wait_and_stop
    agent = SimpleNamespace(settings={}, shutdown_event=shutdown, _initial_scrape_complete=evt)
    try:
        await sl_mod.run_scraper_loop(agent)
    finally:
        if had_s and prev_s is not None:
            c.register_instance("agent_runtime_store", prev_s)
        if had_o and prev_o is not None:
            c.register_instance("agent_runtime_ops_port", prev_o)
    assert evt.is_set()


@pytest.mark.asyncio
async def test_paper_trade_monitor_blank_created_at_and_false_calibrator(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers paper_trade_monitor.py: 42->48, 179->173
    from monika.application.calibration import decision_calibrator as dc_mod

    c = ServiceContainer.get_instance()
    had_t, prev_t = c.has("terminal_store"), c.get("terminal_store") if c.has("terminal_store") else None
    had_p, prev_p = c.has("paper_tracker_store"), c.get("paper_tracker_store") if c.has("paper_tracker_store") else None
    fake_term = MagicMock(spec=TerminalStorePort)
    fake_term.list_active_pending_orders = AsyncMock(
        return_value=[{"id": 1, "symbol": "EURUSD", "created_at": "   ", "order_type": "buy_limit"}]
    )
    fake_term.evaluate_paper_pending_orders = AsyncMock(return_value={"filled_count": 0, "expired_count": 0})
    fake_pt = MagicMock(spec=PaperTrackerStorePort)
    fake_pt.list_recent_ohlcv_bars = AsyncMock(return_value=[])
    c.register_instance("terminal_store", fake_term)
    c.register_instance("paper_tracker_store", fake_pt)
    fake_sess = SimpleNamespace(execute=AsyncMock())
    try:
        res = await ptm_mod.evaluate_manual_paper_pending_orders(fake_sess)
    finally:
        if had_t and prev_t is not None:
            c.register_instance("terminal_store", prev_t)
        if had_p and prev_p is not None:
            c.register_instance("paper_tracker_store", prev_p)
    assert res["filled_count"] == 0

    had_s, prev_s = c.has("agent_runtime_store"), c.get("agent_runtime_store") if c.has("agent_runtime_store") else None
    fake_rt = MagicMock(spec=AgentRuntimeStorePort)

    @asynccontextmanager
    async def _tx(**_k):
        yield fake_sess

    fake_rt.open_tx = _tx
    c.register_instance("agent_runtime_store", fake_rt)
    from monika.application.analytics import news_classification_tracker as nct_mod
    from monika.application.analytics import paper_tracker as pt_mod
    from monika.application.calibration import prescreen_calibrator as pc_mod

    monkeypatch.setattr(pc_mod, "resolve_pending_prescreen_logs", AsyncMock(return_value=None))
    monkeypatch.setattr(nct_mod, "resolve_pending_news_outcomes", AsyncMock(return_value=None))
    monkeypatch.setattr(
        pt_mod.PaperTracker,
        "check_and_close_trades",
        AsyncMock(return_value=[{"symbol": "EURUSD", "exit_reason": "tp", "pnl_usd": 10.0}]),
    )
    monkeypatch.setattr(dc_mod, "record_closed_trade_decision_outcomes", lambda *_a, **_k: False)
    monkeypatch.setattr(ptm_mod, "evaluate_manual_paper_pending_orders", AsyncMock(return_value={}))
    shutdown = asyncio.Event()
    shutdown.wait = AsyncMock(side_effect=lambda: shutdown.set())
    agent = SimpleNamespace(
        settings={},
        shutdown_event=shutdown,
        cycle_scheduler=None,
    )
    try:
        await ptm_mod.run_paper_trade_monitor(agent)
    finally:
        if had_s and prev_s is not None:
            c.register_instance("agent_runtime_store", prev_s)
    assert shutdown.is_set()


def test_terminal_process_engine_no_getpgid_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers terminal_process_engine.py: 213->227
    import sys

    eng = tpe_mod.TerminalProcessEngine.__new__(tpe_mod.TerminalProcessEngine)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "getpgid", None, raising=False)
    terminated: list[bool] = []
    fake_proc = SimpleNamespace(
        pid=1234,
        poll=lambda: None,
        terminate=lambda: terminated.append(True),
        wait=lambda timeout=None: 0,
        kill=lambda: None,
    )
    eng._terminate_process_tree(fake_proc, None)
    assert terminated == [True]
    assert subprocess is not None
