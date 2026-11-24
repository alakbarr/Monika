from __future__ import annotations

import asyncio
import io
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from monika.interfaces.telegram.controllers import (
    market_charts,
    market_intel,
    system_analytics,
    system_ops,
    trading_control,
    trading_orders,
    trading_overrides,
)


def _make_bot(*, is_auth: bool = True, is_admin: bool = True, execution_service=None, cycle_scheduler=None):
    return SimpleNamespace(
        settings={},
        execution_service=execution_service,
        cycle_scheduler=cycle_scheduler,
        task_registry=None,
        _is_authorized=lambda _u: is_auth,
        _is_admin=lambda _u: is_admin,
        _reject_unauthorized=AsyncMock(),
        _reject_non_admin=AsyncMock(),
        _chat_agents={},
        _active_nonces={},
        _background_tasks=set(),
        _router=SimpleNamespace(allowed_user_ids=set()),
        _chunk_text=lambda t, **_kw: [t],
        _build_brief_text=AsyncMock(return_value="brief"),
        _build_analysis_text=AsyncMock(return_value="analysis"),
        _build_fedwatch_text=AsyncMock(return_value="fedwatch"),
        _build_yields_text=AsyncMock(return_value="yields"),
        _build_fear_greed_text=AsyncMock(return_value="fg"),
        _build_cot_text=AsyncMock(return_value="cot"),
        _build_vix_text=AsyncMock(return_value="vix"),
        _build_stats_text=AsyncMock(return_value="stats"),
        _build_credits_text=AsyncMock(return_value="credits"),
        _build_status_text=AsyncMock(return_value="status"),
        _build_pipeline_text=AsyncMock(return_value="pipeline"),
        _build_history_text=AsyncMock(return_value="history"),
        _build_risk_text=AsyncMock(return_value="risk"),
        _build_risk_deep_text=AsyncMock(return_value="risk_deep"),
        _build_tokens_text=AsyncMock(return_value="tokens"),
        _build_weekly_report=AsyncMock(return_value="report"),
        _build_reconcile_text=AsyncMock(return_value="reconcile"),
        _build_trailing_text=AsyncMock(return_value="trailing"),
        topic_manager=SimpleNamespace(get_session_for_topic=AsyncMock(return_value="topic_1")),
    )


def _make_upd(user_id: int = 100, chat_id: int = 100, thread_id=None):
    msg = SimpleNamespace(
        message_thread_id=thread_id,
        chat=SimpleNamespace(send_action=AsyncMock()),
        reply_text=AsyncMock(return_value=SimpleNamespace(edit_text=AsyncMock())),
        reply_photo=AsyncMock(),
    )
    return SimpleNamespace(
        message=msg,
        effective_message=msg,
        effective_user=SimpleNamespace(id=user_id, username="op", first_name="Op"),
        effective_chat=SimpleNamespace(id=chat_id),
    )


@pytest.mark.asyncio
async def test_market_charts_and_intel_all_branches() -> None:
    mt5 = SimpleNamespace(
        copy_rates_from_pos=MagicMock(
            return_value=[
                SimpleNamespace(timestamp=1, open=1, high=2, low=0.5, close=1.5, volume=10),
                SimpleNamespace(timestamp=2, open=1.5, high=2.5, low=1, close=2, volume=20),
            ]
        )
    )
    bot = _make_bot(execution_service=SimpleNamespace(mt5_client=mt5))
    bot_unauth = _make_bot(is_auth=False)

    # cmd_chart
    await market_charts.cmd_chart(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_charts.cmd_chart(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with (
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.get_ohlcv_and_smc_data",
            new_callable=AsyncMock,
            side_effect=[{"rows": []}, {"rows": []}, {"rows": []}, {"rows": []}],
        ),
        patch(
            "monika.application.analytics.chart_generator.generate_candlestick_chart_async",
            new_callable=AsyncMock,
            side_effect=[io.BytesIO(b"png"), RuntimeError("chart err"), asyncio.CancelledError()],
        ),
    ):
        mt5.copy_rates_from_pos.return_value = []
        await market_charts.cmd_chart(bot, _make_upd(), SimpleNamespace(args=["EURUSD", "M15"]))  # type: ignore[arg-type]
        mt5.copy_rates_from_pos.return_value = [
            SimpleNamespace(timestamp=1, open=1, high=2, low=0.5, close=1.5, volume=10),
            SimpleNamespace(timestamp=2, open=1.5, high=2.5, low=1, close=2, volume=20),
        ]
        await market_charts.cmd_chart(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await market_charts.cmd_chart(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        with pytest.raises(asyncio.CancelledError):
            await market_charts.cmd_chart(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_smc
    await market_charts.cmd_smc(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_charts.cmd_smc(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    rows_2 = [
        SimpleNamespace(timestamp=1, open=1, high=2, low=0.5, close=1.5, volume=10),
        SimpleNamespace(timestamp=2, open=1.5, high=2.5, low=1, close=2, volume=20),
    ]
    with (
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.get_ohlcv_and_smc_data",
            new_callable=AsyncMock,
            side_effect=[{"rows": []}, {"rows": rows_2}, {"rows": rows_2}, {"rows": rows_2}],
        ),
        patch(
            "monika.application.analytics.chart_generator.generate_smc_candlestick_chart",
            side_effect=[(io.BytesIO(b"smc"), None), RuntimeError("smc err"), asyncio.CancelledError()],
        ),
    ):
        await market_charts.cmd_smc(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await market_charts.cmd_smc(bot, _make_upd(), SimpleNamespace(args=["XAUUSD", "H4"]))  # type: ignore[arg-type]
        await market_charts.cmd_smc(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        with pytest.raises(asyncio.CancelledError):
            await market_charts.cmd_smc(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_regime
    await market_charts.cmd_regime(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_charts.cmd_regime(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_regime_snapshot",
        new_callable=AsyncMock,
        return_value={"regime": "TREND", "quality": 0.9, "adx": 30, "vol_ratio": 1.2, "vix_val": 15.0},
    ):
        await market_charts.cmd_regime(bot, _make_upd(), SimpleNamespace(args=["EURUSD"]))  # type: ignore[arg-type]

    # cmd_backtest & run_backtest_and_notify
    await market_charts.cmd_backtest(bot, _make_upd(), SimpleNamespace(args=["0"]))  # type: ignore[arg-type]
    await market_charts.cmd_backtest(bot, _make_upd(), SimpleNamespace(args=["abc"]))  # type: ignore[arg-type]
    bot._run_backtest_and_notify = AsyncMock()
    with patch.object(market_charts.asyncio, "create_task", side_effect=lambda c: (c.close(), MagicMock())[1]):
        await market_charts.cmd_backtest(bot, _make_upd(), SimpleNamespace(args=["15", "replay", "bad_eq"]))  # type: ignore[arg-type]

    await market_charts.run_backtest_and_notify(bot, SimpleNamespace(message=None), 7)  # type: ignore[arg-type]
    with patch("monika.application.backtest.walk_forward_engine.WalkForwardEngine") as m_wf:
        m_wf.return_value.run = AsyncMock(
            return_value=SimpleNamespace(
                overall_wfe=0.8,
                aggregate_is_sharpe=1.5,
                aggregate_oos_sharpe=1.2,
                total_oos_trades=10,
                is_overfit=False,
            )
        )
        await market_charts.run_backtest_and_notify(bot, _make_upd(), 7, mode="walk_forward")  # type: ignore[arg-type]
    with patch("monika.application.backtest.point_in_time_engine.PointInTimeBacktestEngine") as m_bt:
        m_bt.return_value.trades = [
            SimpleNamespace(symbol="XAUUSD", pnl_pct=1.5),
            SimpleNamespace(symbol="XAUUSD", pnl_pct=-0.5),
        ]
        m_bt.return_value.run = AsyncMock(
            side_effect=[
                SimpleNamespace(
                    final_equity=10100,
                    initial_equity=10000,
                    total_trades=2,
                    win_rate=50.0,
                    profit_factor=1.5,
                    sharpe_ratio=1.2,
                    max_drawdown_pct=2.0,
                ),
                RuntimeError("bt err"),
                asyncio.CancelledError(),
            ]
        )
        await market_charts.run_backtest_and_notify(bot, _make_upd(), 7, mode="full")  # type: ignore[arg-type]
        await market_charts.run_backtest_and_notify(bot, _make_upd(), 7, mode="full")  # type: ignore[arg-type]
        with pytest.raises(asyncio.CancelledError):
            await market_charts.run_backtest_and_notify(bot, _make_upd(), 7, mode="full")  # type: ignore[arg-type]

    # cmd_calendar
    await market_charts.cmd_calendar(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_charts.cmd_calendar(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_upcoming_calendar_36h",
        new_callable=AsyncMock,
        side_effect=[
            [],
            [
                SimpleNamespace(
                    impact="high",
                    event_time=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    actual="1",
                    forecast="2",
                    currency="USD",
                    event_name="NFP",
                ),
                SimpleNamespace(
                    impact="medium", event_time=None, actual=None, forecast=None, currency="EUR", event_name="CPI"
                ),
                SimpleNamespace(
                    impact="low", event_time=None, actual=None, forecast=None, currency="GBP", event_name="PMI"
                ),
            ],
            RuntimeError("cal err"),
        ],
    ):
        await market_charts.cmd_calendar(bot, _make_upd(), SimpleNamespace(args=["USD"]))  # type: ignore[arg-type]
        await market_charts.cmd_calendar(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await market_charts.cmd_calendar(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # market_intel commands
    for fn, args_ok in (
        (market_intel.cmd_brief, []),
        (market_intel.cmd_fedwatch, []),
        (market_intel.cmd_yields, []),
        (market_intel.cmd_fear_greed, []),
        (market_intel.cmd_cot, ["XAU"]),
        (market_intel.cmd_vix, []),
    ):
        await fn(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await fn(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await fn(bot, _make_upd(), SimpleNamespace(args=args_ok))  # type: ignore[arg-type]

    await market_intel.cmd_analysis(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_intel.cmd_analysis(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_intel.cmd_analysis(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_intel.cmd_analysis(bot, _make_upd(), SimpleNamespace(args=["XAUUSD"]))  # type: ignore[arg-type]

    # cmd_macro_weekly
    await market_intel.cmd_macro_weekly(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_intel.cmd_macro_weekly(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_weekly_macro_summary",
        new_callable=AsyncMock,
        return_value={"formatted_summary": "ok"},
    ):
        await market_intel.cmd_macro_weekly(bot, _make_upd(), SimpleNamespace(args=["14"]))  # type: ignore[arg-type]
        await market_intel.cmd_macro_weekly(bot, _make_upd(), SimpleNamespace(args=["USD", "7"]))  # type: ignore[arg-type]

    # cmd_monte_carlo & cmd_stress_test
    await market_intel.cmd_monte_carlo(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_intel.cmd_monte_carlo(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.analysis.tools.handlers.trade_intel.handle_run_monte_carlo_simulation",
        new_callable=AsyncMock,
        return_value={
            "final_equity_distribution": {"p5": 9000, "median_p50": 10000, "p95": 11000},
            "num_simulations": 100,
            "sample_source": "db",
            "sample_trades_count": 50,
            "symbol_filter": "XAUUSD",
            "var_95_drawdown_pct": 5,
            "var_99_drawdown_pct": 8,
            "median_drawdown_pct": 2,
            "ruin_probability_pct": 0.1,
        },
    ):
        await market_intel.cmd_monte_carlo(bot, _make_upd(), SimpleNamespace(args=["XAUUSD", "bad"]))  # type: ignore[arg-type]

    await market_intel.cmd_stress_test(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_intel.cmd_stress_test(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch("monika.application.evals.hostile_market_probe.HostileMarketProbe") as m_probe:
        m_probe.return_value.verify_resilience.side_effect = lambda fn: (
            fn({"bid": 0, "ask": 1, "spread_pips": 1, "timestamp": 1e12}),
            fn({"bid": 2, "ask": 1, "spread_pips": 1, "timestamp": 1e12}),
            fn({"bid": 1.08, "ask": 1.081, "spread_pips": 20.0, "timestamp": 1e12}),
            fn({"bid": 1.08, "ask": 1.081, "spread_pips": 1.0, "timestamp": 1.0}),
            fn({"bid": 0.5, "ask": 0.501, "spread_pips": 1.0, "timestamp": 1e12}),
            fn({"bid": 1.085, "ask": 1.0851, "spread_pips": 1.0, "timestamp": 1e12}),
            {
                "total_tested": 1,
                "passed_count": 1,
                "details": [{"scenario": "s1", "is_resilient": True, "reason": "ok"}],
                "all_resilient": True,
            },
        )[-1]
        await market_intel.cmd_stress_test(bot, _make_upd(), SimpleNamespace(args=["EURUSD"]))  # type: ignore[arg-type]

    # cmd_factors & cmd_alpha
    await market_intel.cmd_factors(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_intel.cmd_factors(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    factors_9 = [
        SimpleNamespace(category="mom", name=f"f{i}", min_warmup_bars=5, direction="bullish", description="d")
        for i in range(9)
    ]
    with patch(
        "monika.domain.indicators.alpha_zoo.registry.FactorRegistry.list_factors",
        side_effect=[[], factors_9, RuntimeError("f err")],
    ):
        await market_intel.cmd_factors(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await market_intel.cmd_factors(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await market_intel.cmd_factors(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await market_intel.cmd_alpha(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_intel.cmd_alpha(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_intel.cmd_alpha(bot, _make_upd(), SimpleNamespace(args=["XAUUSD"]))  # type: ignore[arg-type]
    with (
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.get_ohlcv_and_smc_data",
            new_callable=AsyncMock,
            side_effect=[
                {"rows": []},
                {"rows": rows_2},
                {"rows": rows_2},
                {"rows": rows_2},
                {"rows": rows_2},
                {"rows": rows_2},
                RuntimeError("alpha err"),
            ],
        ),
        patch(
            "monika.domain.indicators.alpha_zoo.registry.FactorRegistry.get",
            side_effect=[
                (None, SimpleNamespace(direction="neutral_volatility", category="vol", description="d")),
                (None, SimpleNamespace(direction="neutral_volatility", category="vol", description="d")),
                (None, SimpleNamespace(direction="positive_bearish", category="mom", description="d")),
                (None, SimpleNamespace(direction="positive_bullish", category="mom", description="d")),
                KeyError("unknown"),
            ],
        ),
        patch(
            "monika.domain.indicators.alpha_zoo.registry.FactorRegistry.compute",
            side_effect=[
                pd.Series([float("nan")]),
                pd.Series([1.5]),
                pd.Series([1.5]),
                pd.Series([-1.5]),
            ],
        ),
        patch(
            "monika.domain.indicators.alpha_zoo.registry.FactorRegistry.list_factors",
            return_value=[SimpleNamespace(name="f1")],
        ),
    ):
        await market_intel.cmd_alpha(bot, _make_upd(), SimpleNamespace(args=["XAUUSD", "f1"]))  # type: ignore[arg-type]
        await market_intel.cmd_alpha(bot, _make_upd(), SimpleNamespace(args=["XAUUSD", "f1"]))  # type: ignore[arg-type]
        await market_intel.cmd_alpha(bot, _make_upd(), SimpleNamespace(args=["XAUUSD", "f1"]))  # type: ignore[arg-type]
        await market_intel.cmd_alpha(bot, _make_upd(), SimpleNamespace(args=["XAUUSD", "f1"]))  # type: ignore[arg-type]
        await market_intel.cmd_alpha(bot, _make_upd(), SimpleNamespace(args=["XAUUSD", "f1"]))  # type: ignore[arg-type]
        await market_intel.cmd_alpha(bot, _make_upd(), SimpleNamespace(args=["XAUUSD", "missing"]))  # type: ignore[arg-type]
        await market_intel.cmd_alpha(bot, _make_upd(), SimpleNamespace(args=["XAUUSD", "f1"]))  # type: ignore[arg-type]

    # cmd_pair, cmd_intel, cmd_archive_intel
    await market_intel.cmd_pair(bot, SimpleNamespace(message=None, effective_user=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    mgr = SimpleNamespace(
        is_user_paired=MagicMock(side_effect=[True, False, False, False]),
        create_pairing_request=MagicMock(return_value=("code 1234", None)),
        verify_pairing_code=MagicMock(side_effect=[(True, "ok"), (False, "bad")]),
    )
    with patch("monika.application.services.pairing_service.get_pairing_manager", return_value=mgr):
        await market_intel.cmd_pair(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await market_intel.cmd_pair(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await market_intel.cmd_pair(bot, _make_upd(), SimpleNamespace(args=["1234"]))  # type: ignore[arg-type]
        await market_intel.cmd_pair(bot, _make_upd(), SimpleNamespace(args=["0000"]))  # type: ignore[arg-type]

    await market_intel.cmd_intel(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await market_intel.cmd_intel(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_active_market_intel",
        new_callable=AsyncMock,
        side_effect=[
            [],
            [
                SimpleNamespace(
                    id=1,
                    intel_type="macro",
                    title="CPI",
                    affected_symbols_list=["USD"],
                    directive="bullish",
                    target_cycle="next",
                    expires_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
                    summary="sum",
                )
            ],
        ],
    ):
        await market_intel.cmd_intel(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await market_intel.cmd_intel(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await market_intel.cmd_archive_intel(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.archive_market_intel",
        new_callable=AsyncMock,
        side_effect=["not_found", "already_inactive", "archived"],
    ):
        await market_intel.cmd_archive_intel(bot, _make_upd(), SimpleNamespace(args=["1"]))  # type: ignore[arg-type]
        await market_intel.cmd_archive_intel(bot, _make_upd(), SimpleNamespace(args=["1"]))  # type: ignore[arg-type]
        await market_intel.cmd_archive_intel(bot, _make_upd(), SimpleNamespace(args=["1"]))  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_system_analytics_and_ops_all_branches() -> None:
    mt5 = SimpleNamespace(
        get_account_info=AsyncMock(
            side_effect=[
                None,
                {
                    "login": 1,
                    "server": "S",
                    "currency": "USD",
                    "balance": 1000.0,
                    "equity": 1000.0,
                    "margin": 100.0,
                    "margin_free": 900.0,
                    "margin_level": 250.0,
                    "leverage": 100,
                },
                RuntimeError("mt5 err"),
            ]
        )
    )
    bot = _make_bot(execution_service=SimpleNamespace(mt5=mt5))
    bot_no_mt5 = _make_bot(execution_service=None)
    bot_unauth = _make_bot(is_auth=False)

    # cmd_account
    await system_analytics.cmd_account(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_analytics.cmd_account(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_analytics.cmd_account(bot_no_mt5, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_analytics.cmd_account(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_analytics.cmd_account(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_analytics.cmd_account(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_tasks
    await system_analytics.cmd_tasks(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_analytics.cmd_tasks(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.agent.task_registry.TaskRegistry.get_formatted_status_table",
        side_effect=["|task|", RuntimeError("t err")],
    ):
        await system_analytics.cmd_tasks(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await system_analytics.cmd_tasks(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_audit
    await system_analytics.cmd_audit(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_analytics.cmd_audit(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    pos_obj = SimpleNamespace(
        symbol="XAUUSD",
        direction="BUY",
        volume=0.1,
        entry_price=2000,
        sl=1990,
        tp=2010,
        status="OPEN",
        pnl=5.0,
        opened_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        mt5_ticket=10,
        id=1,
    )
    ana_obj = SimpleNamespace(confluence_score=80, confidence=0.85, market_regime_at_analysis="TREND", rationale="good")
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_audit_trail",
        new_callable=AsyncMock,
        side_effect=[
            {"found": False},
            {"found": True, "pos": pos_obj, "analysis": ana_obj},
            {"positions": []},
            {"positions": [pos_obj]},
        ],
    ):
        await system_analytics.cmd_audit(bot, _make_upd(), SimpleNamespace(args=["10"]))  # type: ignore[arg-type]
        await system_analytics.cmd_audit(bot, _make_upd(), SimpleNamespace(args=["10"]))  # type: ignore[arg-type]
        await system_analytics.cmd_audit(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await system_analytics.cmd_audit(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_tearsheet & cmd_report
    await system_analytics.cmd_tearsheet(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_analytics.cmd_tearsheet(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with (
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.get_tearsheet_trades",
            new_callable=AsyncMock,
            side_effect=[[], [pos_obj], [pos_obj], RuntimeError("ts err")],
        ),
        patch(
            "monika.core.telemetry.reporting.tearsheet_generator.QuantTearsheetGenerator.generate_from_trades",
            return_value=SimpleNamespace(to_telegram_html=lambda: "<b>TS</b>"),
        ),
        patch(
            "monika.application.analytics.chart_generator.generate_equity_curve_chart",
            side_effect=[(io.BytesIO(b"eq"), None), RuntimeError("eq err")],
        ),
    ):
        await system_analytics.cmd_tearsheet(bot, _make_upd(), SimpleNamespace(args=["bad"]))  # type: ignore[arg-type]
        await system_analytics.cmd_tearsheet(bot, _make_upd(), SimpleNamespace(args=["7"]))  # type: ignore[arg-type]
        await system_analytics.cmd_tearsheet(bot, _make_upd(), SimpleNamespace(args=["7"]))  # type: ignore[arg-type]
        await system_analytics.cmd_tearsheet(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await system_analytics.cmd_report(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_analytics.cmd_report(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_analytics.cmd_report(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # system_ops
    await system_ops.cmd_start(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_ops.cmd_start(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_ops.cmd_start(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await system_ops.cmd_help(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_ops.cmd_help(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch("monika.interfaces.telegram.command_router.CommandRouter.build_help_text", return_value="help"):
        bot_help = _make_bot()
        bot_help._chunk_text = lambda _t: ["  ", "part1"]
        upd_h = _make_upd()
        upd_h.message.reply_text = AsyncMock(side_effect=[RuntimeError("md err"), None])
        await system_ops.cmd_help(bot_help, upd_h, SimpleNamespace(args=[]))  # type: ignore[arg-type]

    for fn in (
        system_ops.cmd_stats,
        system_ops.cmd_credits,
        system_ops.cmd_status,
        system_ops.cmd_pipeline,
        system_ops.cmd_history,
        system_ops.cmd_risk,
        system_ops.cmd_risk_deep,
        system_ops.cmd_tokens,
    ):
        await fn(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await fn(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await fn(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await system_ops.cmd_cost(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_ops.cmd_cost(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_cost_report",
        new_callable=AsyncMock,
        side_effect=[
            (
                {
                    "monthly_budget": 10.0,
                    "daily_budget": 1.0,
                    "daily_cost": 0.5,
                    "mtd_cost": 5.0,
                    "usage_pct": 50.0,
                    "is_paused": False,
                },
                {"cost_7d": 3.0, "cycles_7d": 5, "avg_per_cycle": 0.6, "projected_monthly": 20.0},
            ),
            RuntimeError("cost err"),
        ],
    ):
        await system_ops.cmd_cost(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await system_ops.cmd_cost(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await system_ops.cmd_calibration(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_ops.cmd_calibration(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_calibration_lines",
        new_callable=AsyncMock,
        side_effect=[["hdr"], RuntimeError("cal err")],
    ):
        await system_ops.cmd_calibration(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await system_ops.cmd_calibration(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await system_ops.cmd_edge(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_ops.cmd_edge(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_edge_assessment",
        new_callable=AsyncMock,
        side_effect=[
            (
                {"win_rate_pct": 55, "total_trades": 20},
                {"overall_accuracy_4h_pct": 60},
                {"factor_effectiveness": {"f1": {"win_rate": 70, "wins": 7, "total": 10}}},
            ),
            ({"win_rate_pct": 0, "total_trades": 0}, {"insufficient_data": True, "direction_accuracy_4h": 50}, {}),
        ],
    ):
        await system_ops.cmd_edge(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await system_ops.cmd_edge(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await system_ops.cmd_positions(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_ops.cmd_positions(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_open_positions",
        new_callable=AsyncMock,
        side_effect=[RuntimeError("pos err"), [pos_obj, pos_obj]],
    ):
        await system_ops.cmd_positions(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await system_ops.cmd_positions(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await system_ops.cmd_debate(
        bot, _make_upd(), SimpleNamespace(args=["XAUUSD"])
    )  # already covered? Cover success & error
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.run_debate",
        new_callable=AsyncMock,
        side_effect=[
            {"decision": "BUY", "confidence": 0.8, "rationale": "r", "bull_summary": "b", "bear_summary": "s"},
            RuntimeError("deb err"),
        ],
    ):
        await system_ops.cmd_debate(bot, _make_upd(), SimpleNamespace(args=["EURUSD"]))  # type: ignore[arg-type]
        await system_ops.cmd_debate(bot, _make_upd(), SimpleNamespace(args=["EURUSD"]))  # type: ignore[arg-type]
    assert mt5.get_account_info.await_count == 3


@pytest.mark.asyncio
async def test_trading_control_orders_overrides_all_branches() -> None:
    mt5 = SimpleNamespace(
        get_pending_orders=AsyncMock(
            side_effect=[
                [{"ticket": 1, "symbol": "XAUUSD", "type_str": "buy_limit", "volume": 0.1, "price_open": 2000}],
                [],
                RuntimeError("mt5 err"),
            ]
        ),
        cancel_order=AsyncMock(side_effect=[{"success": True}, {"success": False, "error": "nope"}]),
    )
    es = SimpleNamespace(
        mt5=mt5,
        close_all_positions=AsyncMock(side_effect=[{"closed": 1, "total": 1}, RuntimeError("ca err")]),
        kill_switch=AsyncMock(return_value={"closed": 1, "total": 1}),
        execute_by_analysis_id=AsyncMock(side_effect=[SimpleNamespace(summary=lambda: "ok"), RuntimeError("ap err")]),
    )
    cs = SimpleNamespace(
        run_once=AsyncMock(
            side_effect=[
                {"per_asset": {"XAUUSD": {"decision": "BUY", "confidence": 0.8}}},
                {"per_asset": {"XAUUSD": {"decision": "BUY", "confidence": 0.8}}},
                RuntimeError("run err"),
                asyncio.CancelledError(),
            ]
        )
    )
    bot = _make_bot(execution_service=es, cycle_scheduler=cs)
    bot_unauth = _make_bot(is_auth=False)

    # trading_control: cmd_interrupt & cmd_resume_proposals
    await trading_control.cmd_interrupt(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_control.cmd_interrupt(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    bot._chat_agents = {
        "topic_1": SimpleNamespace(
            interrupt=MagicMock(side_effect=[True, False]), resume_proposals=MagicMock(return_value="resumed")
        )
    }
    await trading_control.cmd_interrupt(bot, _make_upd(thread_id=5), SimpleNamespace(args=["stop"]))  # type: ignore[arg-type]
    await trading_control.cmd_interrupt(bot, _make_upd(thread_id=5), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    bot._chat_agents = {}
    await trading_control.cmd_interrupt(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await trading_control.cmd_resume_proposals(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_control.cmd_resume_proposals(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_control.cmd_resume_proposals(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    bot._chat_agents = {"topic_1": SimpleNamespace(resume_proposals=MagicMock(return_value="resumed"))}
    await trading_control.cmd_resume_proposals(bot, _make_upd(thread_id=5), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # cmd_pause (m, d, h, text reason, -y), cmd_resume, cmd_suspend, cmd_unsuspend, cmd_kill, cmd_emergency
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.pause_trading",
        new_callable=AsyncMock,
    ):
        await trading_control.cmd_pause(bot, _make_upd(), SimpleNamespace(args=["30m", "news"]))  # type: ignore[arg-type]
        await trading_control.cmd_pause(bot, _make_upd(), SimpleNamespace(args=["2d"]))  # type: ignore[arg-type]
        await trading_control.cmd_pause(bot, _make_upd(), SimpleNamespace(args=["4h", "-y"]))  # type: ignore[arg-type]
        await trading_control.cmd_pause(bot, _make_upd(), SimpleNamespace(args=["manual", "-y"]))  # type: ignore[arg-type]

    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.resume_trading",
        new_callable=AsyncMock,
    ):
        await trading_control.cmd_resume(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    with (
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.get_suspended_symbols",
            new_callable=AsyncMock,
            side_effect=[["EURUSD"], []],
        ),
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.suspend_symbol",
            new_callable=AsyncMock,
            return_value={"until": "later"},
        ),
    ):
        await trading_control.cmd_suspend(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await trading_control.cmd_suspend(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await trading_control.cmd_suspend(bot, _make_upd(), SimpleNamespace(args=["EURUSD", "30m", "news"]))  # type: ignore[arg-type]
        await trading_control.cmd_suspend(bot, _make_upd(), SimpleNamespace(args=["GBPUSD", "spike"]))  # type: ignore[arg-type]

    with (
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.unsuspend_all",
            new_callable=AsyncMock,
            side_effect=[["EURUSD"], []],
        ),
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.unsuspend_symbol",
            new_callable=AsyncMock,
            side_effect=[True, False],
        ),
    ):
        await trading_control.cmd_unsuspend(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await trading_control.cmd_unsuspend(bot, _make_upd(), SimpleNamespace(args=["all"]))  # type: ignore[arg-type]
        await trading_control.cmd_unsuspend(bot, _make_upd(), SimpleNamespace(args=["all", "-y"]))  # type: ignore[arg-type]
        await trading_control.cmd_unsuspend(bot, _make_upd(), SimpleNamespace(args=["all", "-y"]))  # type: ignore[arg-type]
        await trading_control.cmd_unsuspend(bot, _make_upd(), SimpleNamespace(args=["EURUSD"]))  # type: ignore[arg-type]
        await trading_control.cmd_unsuspend(bot, _make_upd(), SimpleNamespace(args=["GBPUSD"]))  # type: ignore[arg-type]

    await trading_control.cmd_kill(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.risk_control_service.RiskControlService.emergency_kill",
        new_callable=AsyncMock,
        side_effect=[
            SimpleNamespace(executed=True, liquidation_result={"closed": 1, "total": 1}),
            SimpleNamespace(executed=False, timed_out=True),
            SimpleNamespace(executed=False, timed_out=False),
        ],
    ):
        await trading_control.cmd_emergency(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await trading_control.cmd_emergency(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await trading_control.cmd_emergency(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # trading_orders
    await trading_orders.cmd_approvals(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance") as m_hub:
        m_hub.return_value.get_open_requests.side_effect = [
            [SimpleNamespace(token="tok12345", symbol="XAUUSD", action="BUY", lots=0.1, confidence=0.9, reason="ok")],
            RuntimeError("hub err"),
        ]
        await trading_orders.cmd_approvals(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await trading_orders.cmd_approvals(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await trading_orders.cmd_reconcile(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await trading_orders.cmd_orders(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_orders.cmd_orders(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_broker_pending_orders",
        side_effect=[
            [{"ticket": 10, "symbol": "XAUUSD", "direction": "BUY", "volume": 0.1, "price_open": 2000}],
            RuntimeError("ord err"),
        ],
    ):
        await trading_orders.cmd_orders(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await trading_orders.cmd_orders(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    await trading_orders.cmd_close(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_orders.cmd_close(bot, _make_upd(), SimpleNamespace(args=["abc"]))  # type: ignore[arg-type]
    await trading_orders.cmd_close(bot, _make_upd(), SimpleNamespace(args=["1", "bad%"]))  # type: ignore[arg-type]
    await trading_orders.cmd_close(bot, _make_upd(), SimpleNamespace(args=["1", "200%"]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.compute_partial_close_volume",
        new_callable=AsyncMock,
        side_effect=[(False, "no pos"), (True, 0.05), RuntimeError("db err")],
    ):
        await trading_orders.cmd_close(bot, _make_upd(), SimpleNamespace(args=["1", "50%"]))  # type: ignore[arg-type]
        await trading_orders.cmd_close(bot, _make_upd(), SimpleNamespace(args=["1", "50%"]))  # type: ignore[arg-type]
        await trading_orders.cmd_close(bot, _make_upd(), SimpleNamespace(args=["1", "50%"]))  # type: ignore[arg-type]
    await trading_orders.cmd_close(bot, _make_upd(), SimpleNamespace(args=["1", "bad_vol"]))  # type: ignore[arg-type]
    await trading_orders.cmd_close(bot, _make_upd(), SimpleNamespace(args=["1", "-1"]))  # type: ignore[arg-type]
    await trading_orders.cmd_close(bot, _make_upd(), SimpleNamespace(args=["1", "0.1"]))  # type: ignore[arg-type]

    await trading_orders.cmd_cancel(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_orders.cmd_cancel(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_orders.cmd_cancel(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_orders.cmd_cancel(bot, _make_upd(), SimpleNamespace(args=["bad"]))  # type: ignore[arg-type]
    await trading_orders.cmd_cancel(_make_bot(execution_service=None), _make_upd(), SimpleNamespace(args=["1"]))  # type: ignore[arg-type]
    await trading_orders.cmd_cancel(bot, _make_upd(), SimpleNamespace(args=["1"]))  # type: ignore[arg-type]
    await trading_orders.cmd_cancel(bot, _make_upd(), SimpleNamespace(args=["2"]))  # type: ignore[arg-type]

    await trading_orders.cmd_closeall(_make_bot(execution_service=None), _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_orders.cmd_closeall(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_orders.cmd_closeall(bot, _make_upd(), SimpleNamespace(args=["-y"]))  # type: ignore[arg-type]
    await trading_orders.cmd_closeall(bot, _make_upd(), SimpleNamespace(args=["-y"]))  # type: ignore[arg-type]
    bot_ks_only = _make_bot(
        execution_service=SimpleNamespace(kill_switch=AsyncMock(return_value={"closed": 1, "total": 1}))
    )
    await trading_orders.cmd_closeall(bot_ks_only, _make_upd(), SimpleNamespace(args=["-y"]))  # type: ignore[arg-type]
    await trading_orders.cmd_closeall(
        _make_bot(execution_service=SimpleNamespace()), _make_upd(), SimpleNamespace(args=["-y"])
    )  # type: ignore[arg-type]

    await trading_orders.cmd_approve(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_orders.cmd_approve(bot, _make_upd(), SimpleNamespace(args=["abc"]))  # type: ignore[arg-type]
    await trading_orders.cmd_approve(_make_bot(execution_service=None), _make_upd(), SimpleNamespace(args=["1"]))  # type: ignore[arg-type]
    with patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance") as m_hub:
        m_hub.return_value.approve = AsyncMock(side_effect=RuntimeError("hub err"))
        await trading_orders.cmd_approve(bot, _make_upd(), SimpleNamespace(args=["1"]))  # type: ignore[arg-type]
    await trading_orders.cmd_approve(bot, _make_upd(), SimpleNamespace(args=["2"]))  # type: ignore[arg-type]

    await trading_orders.cmd_reject(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with (
        patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance") as m_hub,
        patch(
            "monika.application.services.telegram_command_service.TelegramCommandService.reject_trade_proposal",
            new_callable=AsyncMock,
        ),
    ):
        m_hub.return_value.reject = AsyncMock(side_effect=RuntimeError("rej err"))
        await trading_orders.cmd_reject(bot, _make_upd(), SimpleNamespace(args=["5"]))  # type: ignore[arg-type]

    # trading_overrides
    await trading_overrides.cmd_override(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_overrides.cmd_override(bot, _make_upd(), SimpleNamespace(args=["bad_p", "1"]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.risk_control_service.RiskControlService.validate_risk_override_fields",
        side_effect=[
            ValueError("out of bounds"),
            {"risk_percent_per_trade": 1.5},
            {"auto_execute": True},
            {"max_concurrent_positions": 3},
        ],
    ):
        await trading_overrides.cmd_override(bot, _make_upd(), SimpleNamespace(args=["max_risk", "99"]))  # type: ignore[arg-type]
        await trading_overrides.cmd_override(bot, _make_upd(), SimpleNamespace(args=["max_risk", "1.5"]))  # type: ignore[arg-type]
        with (
            patch(
                "monika.application.services.telegram_command_service.TelegramCommandService.apply_risk_override",
                new_callable=AsyncMock,
                return_value={"current_overrides": {"auto_execute": True}},
            ),
            patch(
                "monika.core.streaming.live_event_hub.broadcast_live_event",
                new_callable=AsyncMock,
                side_effect=RuntimeError("hub"),
            ),
        ):
            await trading_overrides.cmd_override(bot, _make_upd(), SimpleNamespace(args=["auto_execute", "true", "-y"]))  # type: ignore[arg-type]
            await trading_overrides.cmd_override(bot, _make_upd(), SimpleNamespace(args=["max_positions", "3", "-y"]))  # type: ignore[arg-type]
            await trading_overrides.cmd_override(bot, _make_upd(), SimpleNamespace(args=["reset", "all", "-y"]))  # type: ignore[arg-type]

    await trading_overrides.cmd_run(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await asyncio.sleep(0)
    await trading_overrides.cmd_run(_make_bot(cycle_scheduler=None), _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_overrides.run_cycle_and_notify(bot, SimpleNamespace(message=None))  # type: ignore[arg-type]
    await trading_overrides.run_cycle_and_notify(bot, _make_upd())  # type: ignore[arg-type]
    await trading_overrides.run_cycle_and_notify(bot, _make_upd())  # type: ignore[arg-type]
    with pytest.raises(asyncio.CancelledError):
        await trading_overrides.run_cycle_and_notify(bot, _make_upd())  # type: ignore[arg-type]

    await trading_overrides.cmd_steer(bot, _make_upd(), SimpleNamespace(args=["EURUSD"]))  # type: ignore[arg-type]
    with patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance") as m_hub:
        m_hub.return_value.steer = AsyncMock(
            side_effect=[{"symbol": "EURUSD", "timestamp": 1000}, RuntimeError("steer err")]
        )
        await trading_overrides.cmd_steer(bot, _make_upd(), SimpleNamespace(args=["EURUSD", "focus"]))  # type: ignore[arg-type]
        await trading_overrides.cmd_steer(bot, _make_upd(), SimpleNamespace(args=["EURUSD", "focus"]))  # type: ignore[arg-type]

    await trading_overrides.cmd_trailing(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_overrides.cmd_trailing(bot_unauth, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_overrides.cmd_trailing(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_overrides.cmd_trailing(_make_bot(is_admin=False), _make_upd(), SimpleNamespace(args=["10"]))  # type: ignore[arg-type]
    await trading_overrides.cmd_trailing(bot, _make_upd(), SimpleNamespace(args=["bad"]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.set_trailing_override",
        new_callable=AsyncMock,
        side_effect=[
            {"success": True, "symbol": "XAUUSD"},
            {"success": False},
            {"success": True, "symbol": "XAUUSD"},
            {"success": False},
            {"success": True, "symbol": "XAUUSD"},
            {"success": False},
        ],
    ):
        await trading_overrides.cmd_trailing(bot, _make_upd(), SimpleNamespace(args=["1", "reset"]))  # type: ignore[arg-type]
        await trading_overrides.cmd_trailing(bot, _make_upd(), SimpleNamespace(args=["1", "reset"]))  # type: ignore[arg-type]
        await trading_overrides.cmd_trailing(bot, _make_upd(), SimpleNamespace(args=["1", "off"]))  # type: ignore[arg-type]
        await trading_overrides.cmd_trailing(bot, _make_upd(), SimpleNamespace(args=["1", "off"]))  # type: ignore[arg-type]
        await trading_overrides.cmd_trailing(bot, _make_upd(), SimpleNamespace(args=["1", "1.5", "1.0"]))  # type: ignore[arg-type]
        await trading_overrides.cmd_trailing(bot, _make_upd(), SimpleNamespace(args=["1", "1.5"]))  # type: ignore[arg-type]
    await trading_overrides.cmd_trailing(bot, _make_upd(), SimpleNamespace(args=["1", "bad_float"]))  # type: ignore[arg-type]

    # Remaining branches across market_charts, market_intel, system_analytics, system_ops, trading_control, trading_orders, trading_overrides:
    # - market_charts: cmd_chart rows=[] + es no mt5_client, mt5_client without copy_rates_from_pos; cmd_backtest no msg, no args, other mode, 1 arg; run_backtest_and_notify without Optional metrics
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_ohlcv_and_smc_data",
        new_callable=AsyncMock,
        return_value={"rows": []},
    ):
        await market_charts.cmd_chart(
            _make_bot(execution_service=SimpleNamespace()), _make_upd(), SimpleNamespace(args=[])
        )  # type: ignore[arg-type]
        await market_charts.cmd_chart(
            _make_bot(execution_service=SimpleNamespace(mt5_client=SimpleNamespace())),
            _make_upd(),
            SimpleNamespace(args=[]),
        )  # type: ignore[arg-type]
    await market_charts.cmd_backtest.__wrapped__(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[attr-defined]
    bot._run_backtest_and_notify = AsyncMock()
    with patch.object(market_charts.asyncio, "create_task", side_effect=lambda c: (c.close(), MagicMock())[1]):
        await market_charts.cmd_backtest(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await market_charts.cmd_backtest(bot, _make_upd(), SimpleNamespace(args=["10"]))  # type: ignore[arg-type]
        await market_charts.cmd_backtest(bot, _make_upd(), SimpleNamespace(args=["10", "unknown_mode"]))  # type: ignore[arg-type]
    with patch("monika.application.backtest.point_in_time_engine.PointInTimeBacktestEngine") as m_bt2:
        m_bt2.return_value.trades = []
        m_bt2.return_value.run = AsyncMock(
            return_value=SimpleNamespace(trades=[], total_trades=0, win_rate=None, initial_equity=0, final_equity=None)
        )
        await market_charts.run_backtest_and_notify(bot, _make_upd(), 7)  # type: ignore[arg-type]

    # - market_intel: cmd_macro_weekly no args, cmd_monte_carlo 1 arg, cmd_factors <= 8 items, cmd_pair without set, cmd_archive_intel no msg
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_weekly_macro_summary",
        new_callable=AsyncMock,
        return_value={"formatted_summary": "ok"},
    ):
        await market_intel.cmd_macro_weekly(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.analysis.tools.handlers.trade_intel.handle_run_monte_carlo_simulation",
        new_callable=AsyncMock,
        return_value={"final_equity_distribution": {}},
    ):
        await market_intel.cmd_monte_carlo(bot, _make_upd(), SimpleNamespace(args=["XAUUSD"]))  # type: ignore[arg-type]
    with patch(
        "monika.domain.indicators.alpha_zoo.registry.FactorRegistry.list_factors",
        return_value=[SimpleNamespace(name="f1", category="c1", min_warmup_bars=5, direction="long", description="d")],
    ):
        await market_intel.cmd_factors(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    bot_no_set = _make_bot()
    bot_no_set._router.allowed_user_ids = None
    with patch(
        "monika.application.services.pairing_service.get_pairing_manager",
        return_value=SimpleNamespace(is_user_paired=lambda *_a: False, verify_pairing_code=lambda *_a: (True, "ok")),
    ):
        await market_intel.cmd_pair(bot_no_set, _make_upd(), SimpleNamespace(args=["1234"]))  # type: ignore[arg-type]
    await market_intel.cmd_archive_intel.__wrapped__(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[attr-defined]

    # - system_analytics: cmd_audit found=True analysis=None
    pos_obj = SimpleNamespace(
        symbol="XAUUSD",
        direction="BUY",
        volume=0.1,
        entry_price=2000,
        sl=1990,
        tp=2010,
        status="OPEN",
        pnl=5.0,
        opened_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        mt5_ticket=10,
        id=1,
    )
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_audit_trail",
        new_callable=AsyncMock,
        return_value={"found": True, "pos": pos_obj, "analysis": None},
    ):
        await system_analytics.cmd_audit(bot, _make_upd(), SimpleNamespace(args=["10"]))  # type: ignore[arg-type]

    # - system_ops: cmd_cost within budget, cmd_edge dir_acc={} & non-dict factor, cmd_positions non-admin & single pos without ticket, cmd_debate no msg
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_cost_report",
        new_callable=AsyncMock,
        return_value=(
            {
                "monthly_budget": 100.0,
                "daily_budget": 1.0,
                "daily_cost": 0.1,
                "mtd_cost": 1.0,
                "usage_pct": 1.0,
                "is_paused": True,
            },
            {"cost_7d": 1.0, "cycles_7d": 1, "avg_per_cycle": 1.0, "projected_monthly": 10.0},
        ),
    ):
        await system_ops.cmd_cost(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_edge_assessment",
        new_callable=AsyncMock,
        return_value=({"win_rate_pct": 0, "total_trades": 0}, {}, {"factor_effectiveness": {"f1": "not_dict"}}),
    ):
        await system_ops.cmd_edge(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    pos_noticket = SimpleNamespace(
        symbol="XAUUSD",
        direction="BUY",
        volume=0.1,
        entry_price=2000,
        sl=1990,
        tp=2010,
        status="OPEN",
        pnl=5.0,
        opened_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        mt5_ticket=None,
        ticket=None,
        id=1,
    )
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_open_positions",
        new_callable=AsyncMock,
        side_effect=[[pos_noticket], [pos_obj]],
    ):
        await system_ops.cmd_positions(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
        await system_ops.cmd_positions(_make_bot(is_admin=False), _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await system_ops.cmd_debate.__wrapped__(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[attr-defined]

    # - trading_control: cmd_interrupt & cmd_resume_proposals topic_session None, cmd_pause no args & no message, no-message on resume/suspend/unsuspend/kill/emergency
    bot_none_topic = _make_bot()
    bot_none_topic.topic_manager.get_session_for_topic = AsyncMock(return_value=None)
    await trading_control.cmd_interrupt(bot_none_topic, _make_upd(thread_id=5), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_control.cmd_resume_proposals(bot_none_topic, _make_upd(thread_id=5), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_control.cmd_pause(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    for fn in (
        trading_control.cmd_pause,
        trading_control.cmd_resume,
        trading_control.cmd_suspend,
        trading_control.cmd_unsuspend,
        trading_control.cmd_kill,
        trading_control.cmd_emergency,
    ):
        await fn.__wrapped__(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[attr-defined]

    # - trading_orders: no-message on approvals/reconcile/close/cancel/closeall/approve/reject, cmd_orders order without ticket, cmd_close 1 arg, cmd_cancel no es no args
    for fn in (
        trading_orders.cmd_approvals,
        trading_orders.cmd_reconcile,
        trading_orders.cmd_close,
        trading_orders.cmd_cancel,
        trading_orders.cmd_closeall,
        trading_orders.cmd_approve,
        trading_orders.cmd_reject,
    ):
        await fn.__wrapped__(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[attr-defined]
    with patch(
        "monika.application.services.telegram_command_service.TelegramCommandService.get_broker_pending_orders",
        return_value=[{"ticket": None, "symbol": "XAUUSD", "direction": "BUY", "volume": 0.1, "price_open": 2000}],
    ):
        await trading_orders.cmd_orders(bot, _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]
    await trading_orders.cmd_close(bot, _make_upd(), SimpleNamespace(args=["1"]))  # type: ignore[arg-type]
    await trading_orders.cmd_cancel(_make_bot(execution_service=None), _make_upd(), SimpleNamespace(args=[]))  # type: ignore[arg-type]

    # - trading_overrides: no-message on cmd_override, cmd_run, cmd_steer
    for fn in (trading_overrides.cmd_override, trading_overrides.cmd_run, trading_overrides.cmd_steer):
        await fn.__wrapped__(bot, SimpleNamespace(message=None), SimpleNamespace(args=[]))  # type: ignore[attr-defined]
