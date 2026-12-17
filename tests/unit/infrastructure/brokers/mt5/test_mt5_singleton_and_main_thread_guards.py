"""Tests for MT5Client singleton unification and elimination of direct main-thread MT5 C-API calls."""

from __future__ import annotations

from datetime import datetime, timezone
import io
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from monika.core.container import ServiceContainer
from monika.infrastructure.adapters.agent_runtime_ops_adapter import InfrastructureAgentRuntimeOpsAdapter
from monika.infrastructure.adapters.broker_gateway_adapter import InfrastructureBrokerGatewayAdapter
from monika.infrastructure.adapters.tool_market_runtime_adapter import InfrastructureToolMarketRuntimeAdapter
from monika.infrastructure.adapters.tool_runtime_adapter import InfrastructureToolRuntimeAdapter
from monika.infrastructure.brokers.mt5.broker_time import BrokerTimeResolver
from monika.infrastructure.brokers.mt5.client import MT5Client
from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter
from monika.infrastructure.data_ingestion.sources import vix_mt5


def test_mt5_client_singleton_unification_across_adapters() -> None:
    MT5Client.reset()
    try:
        gw = InfrastructureBrokerGatewayAdapter()
        ops = InfrastructureAgentRuntimeOpsAdapter()

        # First creation with empty settings, then reset & upgrade when non-empty settings arrive
        c_empty = gw.create_terminal_client({})
        c_full = gw.create_terminal_client({"trading": {"mt5": {"broker_utc_offset_hours": 2}}})
        assert isinstance(c_full, MT5Client)
        assert c_full is not c_empty
        assert gw.create_terminal_client({"trading": {"mt5": {"broker_utc_offset_hours": 2}}}) is c_full

        # ops.create_broker_client & MT5LiveAdapter reuse the SAME canonical singleton
        assert ops.create_broker_client({"trading": {"mt5": {"broker_utc_offset_hours": 2}}}) is c_full
        assert MT5LiveAdapter(settings={}).mt5 is c_full

        # Empty singleton reset path on ops.create_broker_client as well
        MT5Client.reset()
        c_e2 = ops.create_broker_client({})
        c_f2 = ops.create_broker_client({"paper_trading": {"enabled": True}})
        assert c_f2 is not c_e2
        assert ops.create_broker_client({}) is c_f2
    finally:
        MT5Client.reset()


def test_builder_syncs_mt5_client_and_singleton_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.bootstrap as boot_mod
    import monika.core.container as container_mod
    from monika.application.orchestrator import TradingAgent

    base_settings: dict[str, Any] = {
        "environment": "test",
        "paper_trading": {"enabled": True, "initial_balance": 10000.0},
        "trading": {
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "asset_universe": ["EURUSD"],
            "decision_mode": "hybrid",
            "mt5": {"magic": 20250101},
        },
        "execution": {"mt5_common_dir": ""},
    }

    fake_gw = SimpleNamespace(
        create_terminal_client=MagicMock(return_value=SimpleNamespace(tag="new_gw")),
        resolve_broker=lambda _s: None,
        create_heartbeat_manager=lambda **_kw: SimpleNamespace(get_watchdog=lambda: MagicMock()),
    )
    orig_resolve = container_mod.resolve_port

    def _fake_resolve(name: str, cls: Any = None, override: Any = None) -> Any:
        if name == "broker_gateway_port":
            return fake_gw
        if name == "notification_port":
            return SimpleNamespace(create_notifier=lambda **_kw: MagicMock())
        return orig_resolve(name, cls, override)

    monkeypatch.setattr(container_mod, "resolve_port", _fake_resolve)
    monkeypatch.setattr(boot_mod, "resolve_shared_position_sizer", lambda **_kw: MagicMock())
    monkeypatch.setattr(boot_mod, "resolve_shared_risk_gate", lambda **_kw: MagicMock())
    monkeypatch.setattr(boot_mod, "resolve_shared_execution_service", lambda **_kw: MagicMock())

    # Case 1: singleton:mt5_client pre-registered before builder runs -> synced into mt5_client & TradingAgent
    c1 = ServiceContainer()
    pre = SimpleNamespace(tag="pre_singleton")
    c1.register_instance("singleton:mt5_client", pre)
    monkeypatch.setattr(boot_mod, "bootstrap_application", lambda settings=None, overrides=None: c1)
    agent1 = TradingAgent(base_settings, dry_run=True)
    agent1.container = c1
    agent1._init_components()
    assert agent1.mt5_client is pre
    assert c1.get("mt5_client") is pre
    assert c1.get("singleton:mt5_client") is pre
    fake_gw.create_terminal_client.assert_not_called()

    # Case 2: empty container -> creates client once and registers under BOTH keys
    c2 = ServiceContainer()
    monkeypatch.setattr(boot_mod, "bootstrap_application", lambda settings=None, overrides=None: c2)
    agent2 = TradingAgent(base_settings, dry_run=True)
    agent2.container = c2
    agent2._init_components()
    assert agent2.mt5_client is c2.get("mt5_client")
    assert c2.get("singleton:mt5_client") is c2.get("mt5_client")
    fake_gw.create_terminal_client.assert_called_once()


@pytest.mark.asyncio
async def test_main_thread_guards_calc_margin_broker_time_vix_and_adapters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    MT5Client.reset()
    BrokerTimeResolver.reset_cache()
    vix_mt5.MT5VIXFetcher.reset_cache()
    try:
        # 1. BrokerTimeResolver skips invalid tick tuples + skips raw probe when _process_worker is active
        bad_ticks: Any = [
            ("BAD_LEN",),
            ("BOOL_VAL", True),
            ("OK", datetime.now(timezone.utc).timestamp() + 7200),
        ]
        off = BrokerTimeResolver.resolve_offset_from_ticks(
            bad_ticks,
            settings={"trading": {"mt5": {"broker_utc_offset_hours": 2}}},
        )
        assert off == 7200

        c = MT5Client.get_instance(
            settings={"trading": {"mt5": {"broker_utc_offset_hours": 3, "_force_process_isolation": True}}}
        )
        c._connected = True
        c._process_worker = SimpleNamespace(last_trade_mode=0)
        assert BrokerTimeResolver.resolve_offset_seconds(c.settings, force_refresh=True) == 10800

        # 2. calc_margin under process isolation never resolves symbol on main thread & passes broker_sym=None
        captured_calls: list[Any] = []

        async def _fake_run(fn: Any, *_a: Any, **_kw: Any) -> Any:
            captured_calls.append(fn)
            return (125.0, 1.15)

        monkeypatch.setattr(c, "ensure_connected", AsyncMock(return_value=True))
        monkeypatch.setattr(c, "_run", _fake_run)
        fake_mt5_sym = SimpleNamespace(
            symbol_info=lambda *_a: (_ for _ in ()).throw(AssertionError("main thread call")),
            symbol_select=lambda *_a: (_ for _ in ()).throw(AssertionError("main thread call")),
        )
        with patch.dict("sys.modules", {"MetaTrader5": fake_mt5_sym}):
            cm = await c.calc_margin("EURUSD", 0.1, action="buy", price=None)
        assert cm["required_margin_usd"] == 125.0 and cm["price"] == 1.15
        assert len(captured_calls) == 1 and captured_calls[0].args[-1] is None

        # 3. fetch_and_save_all with counts_by_pair
        c.get_ohlcv = AsyncMock(return_value=None)
        res_map = await c.fetch_and_save_all(
            MagicMock(), ["EURUSD"], ["H1"], count=300, counts_by_pair={("EURUSD", "H1"): 5}
        )
        assert res_map == {"EURUSD/H1": 0}
        c.get_ohlcv.assert_awaited_once_with("EURUSD", "H1", 5)

        # 4. get_terminal_info connected vs disconnected
        monkeypatch.setattr(c, "ensure_connected", AsyncMock(return_value=False))
        assert await c.get_terminal_info() is None
        monkeypatch.setattr(c, "ensure_connected", AsyncMock(return_value=True))
        monkeypatch.setattr(c, "_run", AsyncMock(return_value=SimpleNamespace(connected=True, data_path="D:/MT5")))
        ti = await c.get_terminal_info()
        assert ti is not None and c._cached_terminal_info is ti
        monkeypatch.setattr(c, "_run", AsyncMock(return_value=None))
        assert await c.get_terminal_info() is None

        # 5. ToolRuntimeAdapter & ToolMarketRuntimeAdapter return cached record when native .pyd + isolated
        tr = InfrastructureToolRuntimeAdapter()
        tmr = InfrastructureToolMarketRuntimeAdapter()
        native_like = SimpleNamespace(
            _core=SimpleNamespace(__file__="C:/MT5/_core.cp314-win_amd64.pyd"),
            terminal_info=lambda: (_ for _ in ()).throw(AssertionError("should not probe raw")),
        )
        with (
            patch("monika.infrastructure.brokers.mt5_compat.ensure_mt5_module", return_value=native_like),
            patch("monika.infrastructure.brokers.mt5_compat.is_native_mt5_available", return_value=True),
        ):
            assert tr.get_terminal_info() is ti
            assert tmr.get_broker_terminal_info(require_bridge_available=True) is ti

        # Fallback to native bridge.terminal_info() when MT5Client._instance is None
        MT5Client.reset()
        native_ok = SimpleNamespace(
            _core=SimpleNamespace(__file__="C:/MT5/_core.cp314-win_amd64.pyd"), terminal_info=lambda: "RAW_OK"
        )
        with (
            patch("monika.infrastructure.brokers.mt5_compat.ensure_mt5_module", return_value=native_ok),
            patch("monika.infrastructure.brokers.mt5_compat.is_native_mt5_available", return_value=True),
        ):
            assert tmr.get_broker_terminal_info(require_bridge_available=True) == "RAW_OK"
        c = MT5Client.get_instance(
            settings={"trading": {"mt5": {"broker_utc_offset_hours": 3, "_force_process_isolation": True}}}
        )

        # 6. MT5VIXFetcher with process-isolated client caches "__NO_VIX_SYMBOL__" & passes offset
        assert str(vix_mt5._NO_VIX_SYMBOL) == "__NO_VIX_SYMBOL__"
        c._broker_utc_offset_seconds = 7200
        seen_probes: list[Any] = []

        async def _mock_exec(fn: Any, **_kw: Any) -> Any:
            seen_probes.append(fn)
            return "__NO_VIX_SYMBOL__"

        monkeypatch.setattr(c, "_run_in_executor", _mock_exec)
        assert await vix_mt5.MT5VIXFetcher.fetch_vix() is None
        assert len(seen_probes) == 1
        assert await vix_mt5.MT5VIXFetcher.fetch_vix() is None
        assert len(seen_probes) == 1  # hit negative cache

        # Also exercise fresh_off & get_configured_offset_hours fallback in vix_mt5
        vix_mt5.MT5VIXFetcher.reset_cache()
        c._broker_utc_offset_seconds = None
        BrokerTimeResolver._CACHED_OFFSET_SECONDS = None
        monkeypatch.setattr(c, "_run_in_executor", AsyncMock(return_value=(20.5, datetime.now(timezone.utc))))
        res_vix = await vix_mt5.MT5VIXFetcher.fetch_vix()
        assert res_vix is not None and res_vix[0] == 20.5

        with patch(
            "monika.infrastructure.brokers.mt5.broker_time.BrokerTimeResolver.resolve_offset_seconds", return_value=0
        ):
            with patch.dict(
                "sys.modules", {"MetaTrader5": SimpleNamespace(terminal_info=lambda: SimpleNamespace(connected=False))}
            ):
                assert vix_mt5._probe_vix_sync(offset_seconds=3600) is None
            with patch.dict(
                "sys.modules",
                {
                    "MetaTrader5": SimpleNamespace(
                        terminal_info=lambda: SimpleNamespace(connected=True), symbol_info=lambda _s: None
                    )
                },
            ):
                assert vix_mt5._probe_vix_sync(offset_seconds=3600) is vix_mt5._NO_VIX_SYMBOL
    finally:
        vix_mt5.MT5VIXFetcher.reset_cache()
        BrokerTimeResolver.reset_cache()
        MT5Client.reset()


@pytest.mark.asyncio
async def test_async_handlers_and_telegram_chart_use_isolated_client(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.analysis.tools.handlers import execution_handlers, system_info
    from monika.interfaces.telegram.controllers import market_charts

    iso_client = SimpleNamespace(
        _uses_process_isolation=lambda: True,
        get_terminal_info=AsyncMock(
            return_value=SimpleNamespace(
                connected=True, trade_allowed=True, ping_last=5000, company="FBS", name="MT5", path="p", data_path="d"
            )
        ),
    )
    fake_port = SimpleNamespace(
        get_broker_client=lambda: iso_client,
        get_terminal_info=lambda: None,
        get_broker_terminal_info=lambda **_kw: None,
    )

    monkeypatch.setattr(execution_handlers, "resolve_port", lambda *_a: fake_port)
    res_exec = await execution_handlers.handle_get_mt5_terminal_info({})
    assert res_exec["status"] == "online" and res_exec["trade_allowed"] is True

    monkeypatch.setattr(system_info, "_runtime_port", lambda: fake_port)
    assert (await system_info._fetch_live_terminal_info(fake_port, require_bridge_available=True)).connected is True

    # Telegram cmd_chart with async get_ohlcv client (no copy_rates_from_pos)
    df = pd.DataFrame(
        {
            "time": [pd.Timestamp("2026-12-09 01:00", tz="UTC"), pd.Timestamp("2026-12-09 02:00", tz="UTC")],
            "open": [1.1, 1.2],
            "high": [1.3, 1.4],
            "low": [1.0, 1.1],
            "close": [1.2, 1.3],
            "volume": [10.0, 20.0],
        }
    )
    async_mt5 = SimpleNamespace(get_ohlcv=AsyncMock(side_effect=[pd.DataFrame(), df]))
    bot = SimpleNamespace(
        _is_authorized=lambda _u: True,
        execution_service=SimpleNamespace(mt5_client=async_mt5),
    )
    upd = SimpleNamespace(
        message=SimpleNamespace(
            chat=SimpleNamespace(send_action=AsyncMock()),
            reply_text=AsyncMock(),
            reply_photo=AsyncMock(),
        )
    )
    with (
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.get_ohlcv_and_smc_data",
            new=AsyncMock(return_value={"rows": []}),
        ),
        patch(
            "monika.application.analytics.chart_generator.generate_candlestick_chart_async",
            new=AsyncMock(return_value=io.BytesIO(b"png")),
        ),
        patch("monika.interfaces.telegram.controllers.market_charts.record_command_reply_outbound", new=AsyncMock()),
    ):
        await market_charts.cmd_chart(bot, upd, SimpleNamespace(args=["EURUSD", "H1"]))
        upd.message.reply_text.assert_awaited_once()
        await market_charts.cmd_chart(bot, upd, SimpleNamespace(args=["EURUSD", "H1"]))
        upd.message.reply_photo.assert_awaited_once()
