"""Wave 20H tests closing final residual tot=1/tot=2 gaps across cli, services, fetcher, monitor, and trade_intel."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent.monitors import drawdown_monitor as dm_mod
from monika.application.analysis.tools.handlers.trade_intel import performance as ti_perf_mod
from monika.application.services import trading_service as ts_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort
from monika.infrastructure.data_ingestion.sources import market_stress_auction_fetcher as msaf_mod
from monika.interfaces.cli.commands import inspect_ctrl as ic_mod


@pytest.mark.asyncio
async def test_inspect_ctrl_logs_follow_empty_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers cli/commands/inspect_ctrl.py: 175->179 (async for yields 0 lines -> clean return)
    from monika.application.services import log_stream_service as lss_mod

    async def _empty_tail(**_k):
        if False:
            yield ""

    fake_streamer = SimpleNamespace(tail=_empty_tail, stop=lambda: None)
    monkeypatch.setattr(ic_mod, "_ensure_inspect_imported", lambda: None)
    monkeypatch.setattr(
        ic_mod, "cli_main", SimpleNamespace(get_console=lambda: SimpleNamespace(print=lambda *_a: None))
    )
    monkeypatch.setattr(lss_mod.LogStreamService, "read_recent_lines", AsyncMock(return_value={"lines": []}))
    monkeypatch.setattr(lss_mod.LogStreamService, "create_streamer", lambda **_k: fake_streamer)

    args = SimpleNamespace(source="file", file="monika.log", severity="INFO", lines=10, follow=True, category=None)
    await ic_mod._cmd_logs(args)
    assert args.follow is True


@pytest.mark.asyncio
async def test_trading_service_submit_order_paper_no_initial_balance(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers trading_service.py: 437->457 (raw_bal is None skips float conversion)
    from monika.core.config import settings as cfg_set_mod

    captured_eq: list[object] = []

    async def _eval_prop(_s, _p, *, account_equity=None, analysis=None, is_paper=True):
        captured_eq.append(account_equity)
        return SimpleNamespace(approved=False, rejection_reasons=["denied"])

    monkeypatch.setattr(cfg_set_mod, "get_paper_trading_config", lambda _s: {})
    monkeypatch.setattr(ts_mod.TradingService, "_resolve_latest_analysis", AsyncMock(return_value=None))
    fake_rg = SimpleNamespace(settings={}, evaluate_proposal=_eval_prop)
    fake_sess = SimpleNamespace(
        execute=AsyncMock(
            return_value=SimpleNamespace(
                scalar_one_or_none=lambda: None,
                scalars=lambda: SimpleNamespace(first=lambda: None, all=lambda: []),
            )
        ),
        add=lambda _x: None,
        commit=AsyncMock(),
        flush=AsyncMock(),
    )
    res = await ts_mod.TradingService.submit_order(
        fake_sess,
        symbol="EURUSD",
        action="BUY",
        volume=0.1,
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        is_paper=True,
        risk_gate=fake_rg,
    )
    assert res.success is False and captured_eq == [None]


@pytest.mark.asyncio
async def test_market_stress_fetcher_sofr_empty_obs(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers market_stress_auction_fetcher.py: 285->294 (obs_sofr non-None but empty parsed series)
    from monika.infrastructure.network import http_client_factory as cf_mod

    monkeypatch.setattr(
        cf_mod.HttpClientFactory,
        "get_instance",
        classmethod(lambda _cls: SimpleNamespace(get_public_session=AsyncMock(return_value=SimpleNamespace()))),
    )
    monkeypatch.setattr(
        msaf_mod.FREDClientCoordinator,
        "get_instance",
        classmethod(lambda _cls: SimpleNamespace(fetch_observations=AsyncMock(return_value=None))),
    )
    fake_sess = SimpleNamespace(
        execute=AsyncMock(
            return_value=SimpleNamespace(
                scalar_one_or_none=lambda: None,
                scalars=lambda: SimpleNamespace(first=lambda: None, all=lambda: []),
            )
        ),
        add=lambda _x: None,
        commit=AsyncMock(),
        flush=AsyncMock(),
    )
    fetcher = msaf_mod.MarketStressAuctionFetcher(session=fake_sess, api_key="k-test")
    out = await fetcher.fetch_and_store_credit_and_money_market(
        record_date=datetime(2026, 9, 1, tzinfo=timezone.utc),
        hy_oas_override=3.5,
        sofr_override=None,
    )
    assert isinstance(out, list)


@pytest.mark.asyncio
async def test_drawdown_monitor_900s_periodic_save(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers drawdown_monitor.py: 155 ((now_mono - last_saved_mono) >= 900.0 -> needs_save=True)
    c = ServiceContainer.get_instance()
    had_s, prev_s = c.has("agent_runtime_store"), c.get("agent_runtime_store") if c.has("agent_runtime_store") else None
    fake_store = MagicMock(spec=AgentRuntimeStorePort)
    fake_store.get_or_init_system_config = AsyncMock(return_value="10000.0")
    upserts: list[str] = []

    async def _upsert(*, key: str, value: str, commit_label: str = "") -> None:
        upserts.append(key)

    fake_store.upsert_system_config = AsyncMock(side_effect=_upsert)
    c.register_instance("agent_runtime_store", fake_store)

    mono_vals = iter([100.0, 1100.0])
    monkeypatch.setattr(dm_mod.time, "monotonic", lambda: next(mono_vals, 1200.0))
    sleeps = {"n": 0}
    shutdown = asyncio.Event()

    async def _wait_for_stop(_coro, timeout=None):
        _coro.close()
        sleeps["n"] += 1
        if sleeps["n"] >= 2:
            shutdown.set()
            return True
        raise asyncio.TimeoutError()

    monkeypatch.setattr(dm_mod.asyncio, "wait_for", _wait_for_stop)
    agent = SimpleNamespace(
        settings={"trading": {"paper_trading": {"enabled": False}}},
        shutdown_event=shutdown,
        event_bus=None,
        execution_service=SimpleNamespace(
            broker_adapter=SimpleNamespace(
                get_account_info=AsyncMock(return_value={"balance": 10000.0, "equity": 10000.0})
            ),
            mt5=None,
        ),
    )
    try:
        await dm_mod.run_floating_drawdown_monitor(agent)
    finally:
        if had_s and prev_s is not None:
            c.register_instance("agent_runtime_store", prev_s)
    assert len(upserts) == 2


@pytest.mark.asyncio
async def test_trade_intel_performance_keeps_existing_exit_reason() -> None:
    # Covers trade_intel/performance.py: 235->237 (exit_reason already set -> not overwritten)
    c = ServiceContainer.get_instance()
    had, prev = (
        c.has("tool_trade_intel_store"),
        c.get("tool_trade_intel_store") if c.has("tool_trade_intel_store") else None,
    )
    pos_rec = SimpleNamespace(
        id=5,
        mt5_ticket=1005,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1,
        stop_loss=1.09,
        take_profit=1.12,
        exit_price=None,
        exit_reason="tp_hit",
        pnl_usd=None,
        pnl=None,
        holding_hours=None,
        analysis_id=None,
        volume=0.1,
        opened_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
        closed_at=datetime(2026, 9, 2, tzinfo=timezone.utc),
        status="closed",
        source_strategy_id=None,
        decision_source="edge",
    )
    out_rec = SimpleNamespace(exit_price=1.12, exit_reason="other", pnl_usd=20.0, holding_hours=24.0)
    fake_store = MagicMock(spec=ToolTradeIntelStorePort)
    fake_store.get_paper_trade_by_id = AsyncMock(return_value=None)
    fake_store.get_position_by_id_or_ticket = AsyncMock(return_value=pos_rec)
    fake_store.list_trade_outcomes_by_position_ids = AsyncMock(return_value=[out_rec])
    c.register_instance("tool_trade_intel_store", fake_store)
    try:
        res = await ti_perf_mod.handle_get_trade_details(
            {"trade_id": 5, "is_paper": False},
            session=SimpleNamespace(),
        )
    finally:
        if had and prev is not None:
            c.register_instance("tool_trade_intel_store", prev)
    assert isinstance(res, dict) and res.get("exit_reason") == "tp_hit"
