# ==============================================================================
# File: tests/unit/domain/risk/test_risk_gate_mutation_hardening.py
# Description: Outcome-asserting mutation hardening tests for RiskGate
# ==============================================================================

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

from monika.domain.risk import defaults as _rd
from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.risk_gate import RiskGate, get_current_risk_state


class _RecordingEvaluator:
    def __init__(self) -> None:
        self.bound_contexts: list[Any] = []
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def bind_context(self, ctx: Any) -> None:
        self.bound_contexts.append(ctx)

    def __getattr__(self, name: str) -> Any:
        def _sync_or_async(*args: Any, **kwargs: Any) -> Any:
            if name in ("_resolve_risk_provider", "_resolve_is_paper"):
                self.calls.append((name, args, kwargs))
                return (name, args, kwargs)

            async def _coro() -> Any:
                self.calls.append((name, args, kwargs))
                if name == "check_not_paused":
                    return (True, "ok")
                return (True, name)

            return _coro()

        return _sync_or_async


def _make_sizing(symbol: str = "EURUSD") -> SizingResult:
    return SizingResult(
        symbol=symbol,
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        account_equity=10000.0,
        risk_percent=1.0,
        risk_amount_usd=100.0,
        sl_distance_price=0.0050,
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=0.2,
        recommended_lots=0.2,
        rr_ratio=2.0,
        is_valid=True,
    )


def _make_gate_with_recorders(
    settings: dict[str, Any] | None = None,
) -> tuple[RiskGate, dict[str, _RecordingEvaluator]]:
    evs = {
        "execution": _RecordingEvaluator(),
        "portfolio": _RecordingEvaluator(),
        "market": _RecordingEvaluator(),
        "intelligence": _RecordingEvaluator(),
    }
    cfg: Any = {"paper_trading": {"enabled": True}} if settings is None else settings
    gate = RiskGate(
        settings=cfg,
        execution_checks=evs["execution"],
        portfolio_checks=evs["portfolio"],
        market_checks=evs["market"],
        intelligence_checks=evs["intelligence"],
    )
    return gate, evs


def test_risk_gate_init_defaults_di_and_top_level_risk() -> None:
    """Verify RiskGate init initializes exact defaults, top-level risk fallback, and DI collaborators."""
    bad_settings: Any = "not_a_dict"
    with patch("monika.domain.risk.risk_gate.init_heat_and_cppi_attrs") as mock_init_heat:
        gate_bad = RiskGate(settings=bad_settings)
    assert mock_init_heat.call_args.args[1] == {}
    assert gate_bad.max_daily_drawdown_pct == 0.0
    assert gate_bad.max_weekly_drawdown_pct == 0.0
    assert gate_bad.max_portfolio_heat_pct == 0.0
    assert gate_bad.max_daily_new_entry_heat_pct is None
    assert gate_bad.max_concurrent == 0
    assert gate_bad.max_daily_trades == 0
    assert gate_bad.us_equity_max_concurrent == 0
    assert gate_bad.metals_max_concurrent == 0
    assert gate_bad.metals_risk_multiplier == 0.0
    assert gate_bad.slot_decay_weights == []
    assert gate_bad.correlation_limit == 0
    assert gate_bad.news_window_minutes == 0
    assert gate_bad.max_risk_pct == 0.0
    assert gate_bad._risk_override_baseline == {}
    assert gate_bad._override_generation == 0
    assert gate_bad._pending_auto_unpause is None
    assert gate_bad._collaborators is None
    assert gate_bad._sizer is None
    assert gate_bad.correlation_matrix is gate_bad.dynamic_correlation_matrix
    assert gate_bad.dynamic_correlation_matrix.rolling_days == int(_rd.DEFAULT_CORRELATION_ROLLING_DAYS)
    assert gate_bad.dynamic_correlation_matrix.correlation_threshold == float(_rd.DEFAULT_CORRELATION_THRESHOLD)
    assert gate_bad.execution_checks._host() is gate_bad
    assert gate_bad.portfolio_checks._host() is gate_bad
    assert gate_bad.market_checks._host() is gate_bad
    assert gate_bad.intelligence_checks._host() is gate_bad

    # Top-level risk section fallback + explicit DI collaborators & evaluators
    top_risk = {"risk": {"correlation_rolling_days": 45, "correlation_threshold": 0.65}}
    sentinel_collab = SimpleNamespace(data_provider=object(), broker_client=object())
    sentinel_reg = object()
    sentinel_sizer = object()
    evs = {k: _RecordingEvaluator() for k in ("ex", "po", "ma", "in")}
    gate_di = RiskGate(
        settings=top_risk,
        modular_risk_registry=sentinel_reg,
        collaborators=sentinel_collab,
        position_sizer=sentinel_sizer,
        execution_checks=evs["ex"],
        portfolio_checks=evs["po"],
        market_checks=evs["ma"],
        intelligence_checks=evs["in"],
    )
    assert gate_di._collaborators is sentinel_collab
    assert gate_di._sizer is sentinel_sizer
    assert gate_di.modular_risk_registry is sentinel_reg
    assert gate_di.dynamic_correlation_matrix.rolling_days == 45
    assert gate_di.dynamic_correlation_matrix.correlation_threshold == 0.65
    for ev in evs.values():
        assert ev.bound_contexts == [gate_di]

    # Evaluator without bind_context does not fail
    plain_ev = SimpleNamespace()
    gate_plain = RiskGate(settings={}, execution_checks=plain_ev)
    assert gate_plain.execution_checks is plain_ev

    # Lazy data_provider passes self.settings
    dp_sentinel = object()
    with patch("monika.domain.ports.get_default_risk_data_provider", return_value=dp_sentinel) as mock_dp:
        assert gate_bad.data_provider() is dp_sentinel
    mock_dp.assert_called_once_with(settings=bad_settings)


async def test_risk_gate_evaluate_and_proposal_task_scoping_and_forwarding(caplog: Any) -> None:
    """Verify session task caching, re-entrancy isolation, cleanup, debug logging, and kwarg forwarding."""
    gate, _ = _make_gate_with_recorders({"paper_trading": {"enabled": True}})
    sizing = _make_sizing()
    ts = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    analysis = SimpleNamespace(id=10)
    sim_pos = [{"symbol": "GBPUSD"}]

    class _Session:
        def __init__(self) -> None:
            pass

    sess = _Session()
    gate._pending_auto_unpause = {"reason": "stale"}
    current_task = asyncio.current_task()

    seen_eval: dict[str, Any] = {}

    async def _fake_run_entry(self_gate: Any, **kwargs: Any) -> str:
        assert self_gate is gate
        seen_eval.update(kwargs)
        assert sess.__dict__.get("_risk_eval_task") is current_task
        return "entry_ok"

    with patch("monika.domain.risk.risk_gate.run_entry_evaluation", side_effect=_fake_run_entry):
        res = await gate.evaluate(
            sess,
            "EURUSD",
            "buy",
            sizing,
            account_equity=5000.0,
            analysis=analysis,
            as_of=ts,
            simulated_positions=sim_pos,
            simulated_equity=4900.0,
            simulated_daily_pnl=-50.0,
            is_backtest=False,
            pair_group_id="pg1",
            is_paper=True,
        )
    assert res == "entry_ok"
    assert gate._pending_auto_unpause is None
    assert "_risk_eval_task" not in sess.__dict__
    assert seen_eval == {
        "session": sess,
        "symbol": "EURUSD",
        "direction": "buy",
        "sizing": sizing,
        "account_equity": 5000.0,
        "analysis": analysis,
        "as_of": ts,
        "simulated_positions": sim_pos,
        "simulated_equity": 4900.0,
        "simulated_daily_pnl": -50.0,
        "is_backtest": False,
        "pair_group_id": "pg1",
        "is_paper": True,
    }

    # Nested evaluation under a DIFFERENT task isolates eff_session to None
    other_task = asyncio.create_task(asyncio.sleep(0))
    await other_task
    sess.__dict__["_risk_eval_task"] = other_task
    seen_nested: dict[str, Any] = {}

    async def _fake_nested(self_gate: Any, **kwargs: Any) -> str:
        seen_nested.update(kwargs)
        return "nested_ok"

    with patch("monika.domain.risk.risk_gate.run_entry_evaluation", side_effect=_fake_nested):
        await gate.evaluate(sess, "EURUSD", "buy", sizing)
    assert seen_nested["session"] is None
    assert seen_nested["is_backtest"] is False
    assert sess.__dict__["_risk_eval_task"] is other_task
    sess.__dict__.pop("_risk_eval_task", None)

    # Read-only __dict__ triggers debug log message in evaluate & evaluate_proposal
    class _RODict(dict):
        def __setitem__(self, key: str, value: Any) -> None:
            raise TypeError("read-only")

    class _ROSession:
        pass

    ro_sess = _ROSession()
    object.__setattr__(ro_sess, "__dict__", _RODict())
    caplog.clear()
    with (
        caplog.at_level(logging.DEBUG, logger="monika.domain.risk.risk_gate"),
        patch("monika.domain.risk.risk_gate.run_entry_evaluation", new_callable=AsyncMock, return_value="ro_ok"),
    ):
        await gate.evaluate(ro_sess, "EURUSD", "buy", sizing)
    assert any("Unable to cache _risk_eval_task on session" in r.message and r.args for r in caplog.records)

    # evaluate_proposal: top-level caching + cleanup + kwarg forwarding + cross-task isolation
    seen_prop: dict[str, Any] = {}
    proposal = SimpleNamespace(symbol="XAUUSD")

    async def _fake_prop(self_gate: Any, **kwargs: Any) -> str:
        assert self_gate is gate
        seen_prop.update(kwargs)
        assert sess.__dict__.get("_risk_eval_task") is current_task
        return "prop_ok"

    with patch("monika.domain.risk.risk_gate.evaluate_trade_proposal", side_effect=_fake_prop):
        prop_res = await gate.evaluate_proposal(
            sess,
            proposal,
            account_equity=7500.0,
            analysis=analysis,
            as_of=ts,
            is_backtest=False,
            is_paper=True,
        )
    assert prop_res == "prop_ok"
    assert "_risk_eval_task" not in sess.__dict__
    assert seen_prop == {
        "session": sess,
        "proposal": proposal,
        "account_equity": 7500.0,
        "analysis": analysis,
        "as_of": ts,
        "is_backtest": False,
        "is_paper": True,
        "simulated_positions": None,
        "simulated_daily_pnl": None,
        "pair_group_id": None,
    }

    # Same-task nested proposal preserves session and does NOT pop parent marker
    sess.__dict__["_risk_eval_task"] = current_task
    seen_same: dict[str, Any] = {}

    async def _fake_prop_same(self_gate: Any, **kwargs: Any) -> str:
        seen_same.update(kwargs)
        return "same_ok"

    with patch("monika.domain.risk.risk_gate.evaluate_trade_proposal", side_effect=_fake_prop_same):
        await gate.evaluate_proposal(sess, proposal)
    assert seen_same["session"] is sess
    assert seen_same["is_backtest"] is False
    assert sess.__dict__.get("_risk_eval_task") is current_task
    sess.__dict__.pop("_risk_eval_task", None)

    # Other-task proposal sets eff_session=None
    sess.__dict__["_risk_eval_task"] = other_task
    seen_other: dict[str, Any] = {}

    async def _fake_prop_other(self_gate: Any, **kwargs: Any) -> str:
        seen_other.update(kwargs)
        return "other_ok"

    with patch("monika.domain.risk.risk_gate.evaluate_trade_proposal", side_effect=_fake_prop_other):
        await gate.evaluate_proposal(sess, proposal)
    assert seen_other["session"] is None

    caplog.clear()
    with (
        caplog.at_level(logging.DEBUG, logger="monika.domain.risk.risk_gate"),
        patch("monika.domain.risk.risk_gate.evaluate_trade_proposal", new_callable=AsyncMock, return_value="ro_prop"),
    ):
        await gate.evaluate_proposal(ro_sess, proposal)
    assert any("Unable to cache _risk_eval_task on session" in r.message and r.args for r in caplog.records)


async def test_risk_gate_delegations_forward_all_args_and_defaults() -> None:
    """Verify every RiskGate wrapper forwards exact positional, keyword, and default arguments."""
    cfg = {"paper_trading": {"enabled": True}, "tag": "rg_cfg"}
    gate, evs = _make_gate_with_recorders(cfg)
    sess = object()
    sizing = _make_sizing()
    analysis = SimpleNamespace(id=7)
    proposal = SimpleNamespace(id=9)
    sim_pos = [{"symbol": "EURUSD"}]
    ts = datetime(2026, 7, 1, 8, 30, tzinfo=UTC)

    # Module-level function delegations
    with (
        patch("monika.domain.risk.risk_gate.clear_expired_override", return_value=True) as m_clear,
        patch("monika.domain.risk.risk_gate.sync_override_from_db", new_callable=AsyncMock) as m_sync,
        patch("monika.domain.risk.risk_gate.evaluate_exit_verdict", return_value="exit_ok") as m_exit,
        patch(
            "monika.domain.risk.risk_gate.evaluate_slave_limits", new_callable=AsyncMock, return_value=(True, "sl")
        ) as m_slave,
        patch(
            "monika.domain.risk.risk_gate.check_behavioral_quarantine",
            new_callable=AsyncMock,
            return_value=(True, "bq"),
        ) as m_bq,
        patch("monika.domain.risk.risk_gate.record_verdict_log", new_callable=AsyncMock) as m_log,
        patch("monika.domain.risk.risk_gate.pause_trading_state", new_callable=AsyncMock) as m_pause,
        patch("monika.domain.risk.risk_gate.resume_trading_state", new_callable=AsyncMock) as m_resume,
        patch(
            "monika.domain.risk.risk_gate.build_current_scorecard", new_callable=AsyncMock, return_value={"ok": 1}
        ) as m_sc,
        patch(
            "monika.domain.risk.risk_gate.fetch_current_risk_state", new_callable=AsyncMock, return_value={"st": 1}
        ) as m_st,
    ):
        assert gate.clear_expired_override_if_needed(now_ts=123.0) is True
        m_clear.assert_called_once_with(gate, now_ts=123.0)

        await gate.sync_risk_override_from_db(sess)
        m_sync.assert_awaited_once_with(gate, sess)

        assert gate.evaluate_exit("XAUUSD", 0.5, 1.0) == "exit_ok"
        m_exit.assert_called_once_with("XAUUSD", 0.5, 1.0)

        assert await gate.check_slave_limits("acc1", "EURUSD", 0.3, slave_info={"bal": 1000}) == (True, "sl")
        m_slave.assert_awaited_once_with(gate, "acc1", "EURUSD", 0.3, slave_info={"bal": 1000})

        assert await gate._check_behavioral_quarantine(sess, as_of=ts) == (True, "bq")
        m_bq.assert_awaited_once_with(gate, sess, as_of=ts, is_backtest=False)

        await gate._log_verdict(sess, "EURUSD", "sell", sizing, "verdict_obj")
        m_log.assert_awaited_once_with(gate, sess, "EURUSD", "sell", sizing, "verdict_obj")

        await gate.pause_trading(sess, "manual", duration_hours=2.5)
        m_pause.assert_awaited_once_with(gate, sess, "manual", duration_hours=2.5)

        await gate.resume_trading(sess)
        m_resume.assert_awaited_once_with(gate, sess, allow_clear_emergency=False, clear_disk_flag=False)
        m_resume.reset_mock()
        await gate.resume_trading(sess, allow_clear_emergency=True, clear_disk_flag=True)
        m_resume.assert_awaited_once_with(gate, sess, allow_clear_emergency=True, clear_disk_flag=True)

        assert await gate.get_current_scorecard(sess, equity=5555.0) == {"ok": 1}
        m_sc.assert_awaited_once_with(gate, sess, symbol="EURUSD", equity=5555.0)

        assert await gate.get_current_risk_state(sess) == {"st": 1}
        m_st.assert_awaited_once_with(session=sess, settings=cfg)
        m_st.reset_mock()
        assert await get_current_risk_state(session=sess, settings=cfg) == {"st": 1}
        m_st.assert_awaited_once_with(session=sess, settings=cfg)

    # Evaluator delegations
    assert gate._resolve_risk_provider(sess) == ("_resolve_risk_provider", (sess,), {})
    assert gate._resolve_is_paper(True) == ("_resolve_is_paper", (True,), {})
    await gate._check_consecutive_losses(
        sess, "EURUSD", is_backtest=True, proposed_sizing=sizing, is_paper=False, source_strategy_id="s1"
    )
    await gate._check_daily_trade_count(sess, is_backtest=True, is_paper=False)
    await gate._check_max_spread(sess, "EURUSD", is_backtest=True, is_paper=False, sizing=sizing, analysis=analysis)
    await gate._check_max_positions(
        sess,
        simulated_positions=sim_pos,
        is_paper=False,
        symbol="EURUSD",
        source_strategy_id="s1",
        decision_source="ai",
        exclude_order_id="o1",
    )
    await gate._check_no_duplicate(
        sess,
        "EURUSD",
        simulated_positions=sim_pos,
        pair_group_id="pg",
        is_paper=False,
        direction="buy",
        source_strategy_id="s1",
        decision_source="ai",
        exclude_order_id="o1",
    )
    await gate._check_post_loss_cooldown(
        sess, "EURUSD", as_of=ts, is_backtest=True, is_paper=False, source_strategy_id="s1"
    )
    assert await gate.is_trading_paused(sess, is_backtest=True) is False

    assert evs["execution"].calls[2] == (
        "check_consecutive_losses",
        (sess, "EURUSD"),
        {"is_backtest": True, "proposed_sizing": sizing, "is_paper": False, "source_strategy_id": "s1"},
    )
    assert evs["execution"].calls[3] == ("check_daily_trade_count", (sess,), {"is_backtest": True, "is_paper": False})
    assert evs["execution"].calls[4] == (
        "check_max_spread",
        (sess, "EURUSD"),
        {"is_backtest": True, "is_paper": False, "sizing": sizing, "analysis": analysis},
    )
    assert evs["execution"].calls[5] == (
        "check_max_positions",
        (sess,),
        {
            "simulated_positions": sim_pos,
            "is_paper": False,
            "symbol": "EURUSD",
            "source_strategy_id": "s1",
            "decision_source": "ai",
            "exclude_order_id": "o1",
        },
    )
    assert evs["execution"].calls[6] == (
        "check_no_duplicate",
        (sess, "EURUSD"),
        {
            "simulated_positions": sim_pos,
            "pair_group_id": "pg",
            "is_paper": False,
            "direction": "buy",
            "source_strategy_id": "s1",
            "decision_source": "ai",
            "exclude_order_id": "o1",
            "allow_manual_pending": False,
        },
    )
    assert evs["execution"].calls[7] == (
        "check_post_loss_cooldown",
        (sess, "EURUSD"),
        {"as_of": ts, "is_backtest": True, "is_paper": False, "source_strategy_id": "s1"},
    )
    assert evs["execution"].calls[8] == ("check_not_paused", (sess,), {"is_backtest": True})

    await gate._check_strategy_factor_exposure(sess, analysis, simulated_positions=sim_pos, is_paper=False)
    await gate._check_weekly_drawdown(sess, equity=9000.0, is_backtest=True, is_paper=False)
    await gate.check_correlation_exposure(
        sess,
        "EURUSD",
        "buy",
        simulated_positions=sim_pos,
        as_of=ts,
        open_positions=sim_pos,
        volume=0.4,
        is_paper=False,
        sizing=sizing,
        account_equity=9000.0,
        source_strategy_id="s1",
        decision_source="ai",
        exclude_order_id="o2",
    )
    await gate._check_correlation(
        sess,
        "EURUSD",
        "buy",
        simulated_positions=sim_pos,
        as_of=ts,
        volume=0.4,
        is_paper=False,
        sizing=sizing,
        account_equity=9000.0,
        source_strategy_id="s1",
        decision_source="ai",
        exclude_order_id="o2",
    )
    await gate._get_dynamic_correlation(sess, "EURUSD", "GBPUSD", as_of=ts)
    await gate._check_total_portfolio_heat(sess, sizing, equity=9000.0, simulated_positions=sim_pos, is_paper=False)
    await gate._check_daily_new_entry_heat(sess, sizing, simulated_positions=sim_pos, is_paper=False)
    await gate._check_copula_tail_risk(sess, "EURUSD", simulated_positions=sim_pos, as_of=ts, is_paper=False)

    assert evs["portfolio"].calls == [
        ("check_strategy_factor_exposure", (sess, analysis), {"simulated_positions": sim_pos, "is_paper": False}),
        ("check_weekly_drawdown", (sess,), {"equity": 9000.0, "is_backtest": True, "is_paper": False}),
        (
            "check_correlation_exposure",
            (sess, "EURUSD", "buy"),
            {
                "simulated_positions": sim_pos,
                "as_of": ts,
                "open_positions": sim_pos,
                "volume": 0.4,
                "is_paper": False,
                "sizing": sizing,
                "account_equity": 9000.0,
                "source_strategy_id": "s1",
                "decision_source": "ai",
                "exclude_order_id": "o2",
            },
        ),
        (
            "check_correlation",
            (sess, "EURUSD", "buy"),
            {
                "simulated_positions": sim_pos,
                "as_of": ts,
                "volume": 0.4,
                "is_paper": False,
                "sizing": sizing,
                "account_equity": 9000.0,
                "source_strategy_id": "s1",
                "decision_source": "ai",
                "exclude_order_id": "o2",
            },
        ),
        ("get_dynamic_correlation", (sess, "EURUSD", "GBPUSD"), {"as_of": ts}),
        (
            "check_total_portfolio_heat",
            (sess, sizing),
            {"equity": 9000.0, "simulated_positions": sim_pos, "is_paper": False},
        ),
        (
            "check_daily_new_entry_heat",
            (sess, sizing),
            {"simulated_positions": sim_pos, "is_backtest": False, "is_paper": False},
        ),
        (
            "check_copula_tail_risk",
            (sess, "EURUSD"),
            {
                "simulated_positions": sim_pos,
                "as_of": ts,
                "is_backtest": False,
                "is_paper": False,
                "source_strategy_id": None,
                "decision_source": None,
            },
        ),
    ]

    await gate._check_data_freshness(sess, "EURUSD", as_of=ts, is_backtest=True)
    await gate._check_flash_crash_cooldown("EURUSD", is_backtest=True)
    await gate.assess_weekend_gap_risk(sess, "EURUSD", as_of=ts)
    await gate._check_rollover_window("EURUSD", as_of=ts)
    await gate._check_news_window(sess, "EURUSD", as_of=ts, is_backtest=True, is_paper=False)
    await gate._check_schmitt_regime(
        sess,
        "EURUSD",
        simulated_positions=sim_pos,
        is_backtest=True,
        is_paper=False,
        source_strategy_id="s1",
        decision_source="ai",
    )
    await gate._check_macro_regime(sess, "EURUSD", "buy", as_of=ts, proposal=proposal)
    await gate._check_vpin_toxicity(sess, "EURUSD", as_of=ts, is_backtest=True)
    await gate._check_adv_liquidity(sess, "EURUSD", sizing, as_of=ts)

    assert evs["market"].calls == [
        ("check_data_freshness", (sess, "EURUSD"), {"as_of": ts, "is_backtest": True}),
        ("check_flash_crash_cooldown", ("EURUSD",), {"is_backtest": True}),
        ("assess_weekend_gap_risk", (sess, "EURUSD"), {"as_of": ts}),
        ("check_rollover_window", ("EURUSD",), {"as_of": ts}),
        ("check_news_window", (sess, "EURUSD"), {"as_of": ts, "is_backtest": True, "is_paper": False}),
        (
            "check_schmitt_regime",
            (sess, "EURUSD"),
            {
                "simulated_positions": sim_pos,
                "is_backtest": True,
                "is_paper": False,
                "source_strategy_id": "s1",
                "decision_source": "ai",
            },
        ),
        ("check_macro_regime", (sess, "EURUSD", "buy"), {"as_of": ts, "is_backtest": False, "proposal": proposal}),
        ("check_vpin_toxicity", (sess, "EURUSD"), {"as_of": ts, "is_backtest": True, "is_paper": False}),
        ("check_adv_liquidity", (sess, "EURUSD", sizing), {"as_of": ts, "is_backtest": False}),
    ]

    await gate._check_timesfm_expectancy(sess, "EURUSD", "buy", sizing, is_backtest=True, proposal=proposal)
    await gate._check_analysis_quality_scores(analysis, session=sess, as_of=ts)
    await gate._check_edge_status_not_paused(sess, is_backtest=True)
    await gate._check_evidence_gate(sess, "EURUSD", analysis=analysis, is_backtest=True)
    await gate._check_bounded_mandate(sess, "EURUSD", sizing, as_of=ts, simulated_positions=sim_pos, is_paper=False)

    assert evs["intelligence"].calls == [
        ("check_timesfm_expectancy", (sess, "EURUSD", "buy", sizing), {"is_backtest": True, "proposal": proposal}),
        ("check_analysis_quality_scores", (analysis,), {"session": sess, "as_of": ts}),
        ("check_edge_status_not_paused", (sess,), {"is_backtest": True}),
        ("check_evidence_gate", (sess, "EURUSD"), {"analysis": analysis, "is_backtest": True}),
        (
            "check_bounded_mandate",
            (sess, "EURUSD", sizing),
            {"as_of": ts, "simulated_positions": sim_pos, "is_paper": False},
        ),
    ]


async def test_risk_gate_remaining_mutation_boundaries(caplog: Any) -> None:
    """Kill remaining RiskGate init, default-flag, None-session, and formatted debug-log mutants."""
    g_def = RiskGate(settings={})
    assert g_def.dynamic_correlation_matrix.correlation_threshold == float(_rd.DEFAULT_CORRELATION_THRESHOLD)
    assert g_def.execution_checks._host() is g_def
    assert g_def.portfolio_checks._host() is g_def
    assert g_def.market_checks._host() is g_def
    assert g_def.intelligence_checks._host() is g_def

    g_thr = RiskGate(settings={"trading": {"risk": {"correlation_threshold": 0.42}}})
    assert g_thr.dynamic_correlation_matrix.correlation_threshold == 0.42

    gate, evs = _make_gate_with_recorders({"paper_trading": {"enabled": True}})
    sizing = _make_sizing()
    proposal = SimpleNamespace(symbol="EURUSD")

    with (
        patch("monika.domain.risk.risk_gate.run_entry_evaluation", new_callable=AsyncMock, return_value="ok") as m_re,
        patch(
            "monika.domain.risk.risk_gate.evaluate_trade_proposal", new_callable=AsyncMock, return_value="ok"
        ) as m_ep,
    ):
        await gate.evaluate(None, "EURUSD", "buy", sizing)
        assert m_re.call_args.kwargs["session"] is None
        await gate._evaluate_internal(None, "EURUSD", "buy", sizing)
        assert m_re.call_args.kwargs["is_backtest"] is False

        await gate.evaluate_proposal(None, proposal, is_backtest=True)
        assert m_ep.call_args.kwargs["session"] is None
        assert m_ep.call_args.kwargs["is_backtest"] is True
        await gate._evaluate_proposal_internal(None, proposal)
        assert m_ep.call_args.kwargs["is_backtest"] is False

    await gate._check_flash_crash_cooldown("EURUSD")
    assert evs["market"].calls[-1] == ("check_flash_crash_cooldown", ("EURUSD",), {"is_backtest": False})

    class _RODict(dict):
        def __setitem__(self, key: str, value: Any) -> None:
            raise TypeError("ro_err_msg")

    class _ROSession:
        pass

    ro_sess = _ROSession()
    object.__setattr__(ro_sess, "__dict__", _RODict())
    caplog.clear()
    with (
        caplog.at_level(logging.DEBUG, logger="monika.domain.risk.risk_gate"),
        patch("monika.domain.risk.risk_gate.run_entry_evaluation", new_callable=AsyncMock, return_value="ok"),
        patch("monika.domain.risk.risk_gate.evaluate_trade_proposal", new_callable=AsyncMock, return_value="ok"),
    ):
        await gate.evaluate(ro_sess, "EURUSD", "buy", sizing)
        await gate.evaluate_proposal(ro_sess, proposal)
    msgs = [r.getMessage() for r in caplog.records]
    assert msgs.count("Unable to cache _risk_eval_task on session: ro_err_msg") == 2
