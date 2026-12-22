"""Unit tests for Commit 2 Wave 2B-1 (Risk Fortress & Dual-Track Execution Checks)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.monitors import paper_trade_monitor as ptm_mod
from monika.application.analytics import paper_suspension as ps_mod
from monika.application.analytics.paper_tracker import PaperTracker
from monika.application.execution.service.executors._preplanned_order_helpers import evaluate_sizing_via_proposal
from monika.application.services.telegram_command_service import TelegramCommandService
from monika.core.container import ServiceContainer
from monika.core.risk.quant_scorecard import MACRO_COUNCIL_SLOT
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort, PaperTrackerStorePort
from monika.domain.ports.terminal_store_port import TerminalStorePort
from monika.domain.risk.evaluators import _portfolio_corr_dual_track as pcdt
from monika.domain.risk.evaluators._council_risk_helpers import (
    check_index_overlap_policy,
    classify_engine_leg,
)
from monika.domain.risk.evaluators._daily_heat_checks import (
    check_daily_new_entry_heat,
    check_max_single_trade_risk_pct,
    clear_daily_heat_reservations,
    release_daily_heat_reservation,
)
from monika.domain.risk.evaluators._xau_exclusivity import check_xau_metals_exclusivity
from monika.domain.risk.position_sizing import SizingResult
from monika.domain.risk.risk_gate import RiskGate
from monika.domain.risk.risk_state_manager import RiskVerdict
from monika.domain.risk.trade_proposal import TradeProposal


def _sizing(
    symbol: str = "EURUSD",
    direction: str = "buy",
    entry: float = 1.1000,
    sl: float = 1.0950,
    tp: float | None = 1.1100,
    lots: float = 0.1,
    risk_pct: float = 1.0,
    risk_usd: float = 100.0,
    metadata: dict[str, object] | None = None,
) -> SizingResult:
    return SizingResult(
        symbol=symbol,
        direction=direction,
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        account_equity=10000.0,
        risk_percent=risk_pct,
        risk_amount_usd=risk_usd,
        sl_distance_price=abs(entry - sl),
        sl_distance_pips=50.0,
        pip_value_per_lot=10.0,
        raw_lots=lots,
        recommended_lots=lots,
        rr_ratio=(abs(tp - entry) / abs(entry - sl)) if tp else None,
        is_valid=True,
        metadata=dict(metadata or {}),
    )


def _bars(n: int = 35, start_price: float = 1.1000, step: float = 0.001) -> list[tuple[datetime, float]]:
    base = datetime(2026, 7, 1, 0, 0, tzinfo=UTC)
    return [(base + timedelta(hours=i), start_price + i * step) for i in range(n)]


# ---------------------------------------------------------------------------
# 1. _portfolio_corr_dual_track.py — 100% statement + branch coverage
# ---------------------------------------------------------------------------


def test_pcdt_decimal_and_slot_decay_and_copula_scoping() -> None:
    assert pcdt.to_decimal_strict(None) is None
    assert pcdt.to_decimal_strict(True) is None
    assert pcdt.to_decimal_strict("bad") is None
    assert pcdt.to_decimal_strict(float("nan")) is None
    assert pcdt.to_decimal_strict(float("inf")) is None
    assert pcdt.to_decimal_strict(Decimal("1.85")) == Decimal("1.85")
    assert pcdt.to_decimal_strict(1.85) == Decimal("1.85")

    assert pcdt.is_slot_decay_eligible("#AAPL", None, None, {"slot_decay_weights": [1.0, 0.8]}) is True
    assert (
        pcdt.is_slot_decay_eligible("BTCUSD", "crypto_asymmetric_trend", None, {"group_slot_decay_weights": {"C": [1]}})
        is True
    )
    assert (
        pcdt.is_slot_decay_eligible("EURUSD", "ai_confluence", None, {"group_slot_decay_weights": {"C": [1]}}) is False
    )

    entries = [
        {"symbol": "EURUSD", "source_strategy_id": "ai_confluence"},
        {"symbol": "GBPUSD", "source_strategy_id": MACRO_COUNCIL_SLOT},
        {"symbol": "GBPUSD", "source_strategy_id": "ai_confluence"},  # duplicate sym skipped
        {"symbol": "#AAPL", "source_strategy_id": "connors_rsi2_equity"},
        {"symbol": "USDJPY"},  # untagged default kept
        {"symbol": ""},  # empty skipped
    ]
    ai_scoped = pcdt.scope_copula_symbols(entries, exclude_symbol="EURUSD", source_strategy_id="ai_confluence")
    assert ai_scoped == ["GBPUSD", "USDJPY"]
    def_scoped = pcdt.scope_copula_symbols(entries, exclude_symbol="EURUSD", source_strategy_id="legacy_unmapped")
    assert def_scoped == ["GBPUSD", "#AAPL", "USDJPY"]


@pytest.mark.asyncio
async def test_pcdt_dynamic_corr_matrix_and_copula_pairs() -> None:
    # Matrix returns None / empty
    dm_empty = SimpleNamespace(get_matrix=AsyncMock(return_value={}))
    assert (
        await pcdt.evaluate_dynamic_correlation_matrix(
            dm_empty, None, {"symbol": "EURUSD"}, [], eff_corr_limit=3.0, has_slot_decay_eq=False
        )
        is None
    )
    # Matrix rejects heat > limit
    dm_heat = SimpleNamespace(
        get_matrix=AsyncMock(return_value={"EURUSD": {"EURUSD": 1.0}}),
        calculate_portfolio_heat=lambda *_a: {"portfolio_heat": 4.2, "is_fused": False},
    )
    rej_heat = await pcdt.evaluate_dynamic_correlation_matrix(
        dm_heat, None, {"symbol": "EURUSD"}, [], eff_corr_limit=3.0, has_slot_decay_eq=False
    )
    assert rej_heat is not None and rej_heat[0] is False and "portfolio heat" in rej_heat[1]
    # Matrix rejects fused when not slot_decay_eq; allows when slot_decay_eq
    dm_fused = SimpleNamespace(
        get_matrix=AsyncMock(return_value={"EURUSD": {"EURUSD": 1.0}}),
        calculate_portfolio_heat=lambda *_a: {"portfolio_heat": 1.0, "is_fused": True, "edge_density": 0.45},
    )
    rej_fused = await pcdt.evaluate_dynamic_correlation_matrix(
        dm_fused, None, {"symbol": "EURUSD"}, [], eff_corr_limit=3.0, has_slot_decay_eq=False
    )
    assert rej_fused is not None and rej_fused[0] is False and "contagion fused" in rej_fused[1]
    assert (
        await pcdt.evaluate_dynamic_correlation_matrix(
            dm_fused, None, {"symbol": "EURUSD"}, [], eff_corr_limit=3.0, has_slot_decay_eq=True
        )
        is None
    )
    # Matrix exception falls back to None
    dm_err = SimpleNamespace(get_matrix=AsyncMock(side_effect=RuntimeError("boom")))
    assert (
        await pcdt.evaluate_dynamic_correlation_matrix(
            dm_err, None, {"symbol": "EURUSD"}, [], eff_corr_limit=3.0, has_slot_decay_eq=False
        )
        is None
    )

    # Copula: fitter unavailable
    repo = SimpleNamespace(get_series_points=AsyncMock(return_value=_bars(35)))
    with patch("monika.domain.ports.get_default_copula_tail_risk_fitter", return_value=None):
        assert (await pcdt.evaluate_copula_tail_risk_pairs(repo, None, "EURUSD", ["GBPUSD"]))[0] is True

    # Copula: insufficient candidate bars
    repo_short = SimpleNamespace(get_series_points=AsyncMock(return_value=_bars(10)))
    with patch("monika.domain.ports.get_default_copula_tail_risk_fitter", return_value=lambda _a, _b: {}):
        assert (await pcdt.evaluate_copula_tail_risk_pairs(repo_short, None, "EURUSD", ["GBPUSD"]))[0] is True

    # Copula: peer short bars, disjoint timestamps, non-finite lambda, high tail lambda, clean pass
    c_bars = _bars(35)
    shifted_bars = [(ts + timedelta(days=5), px) for ts, px in c_bars]
    seq_repo = SimpleNamespace(get_series_points=AsyncMock(side_effect=[c_bars, _bars(10), shifted_bars, c_bars]))
    with patch(
        "monika.domain.ports.get_default_copula_tail_risk_fitter",
        return_value=lambda _a, _b: {"lower_tail_dependence": 0.12},
    ):
        ok, _ = await pcdt.evaluate_copula_tail_risk_pairs(seq_repo, None, "EURUSD", ["SHORT", "DISJOINT", "GBPUSD"])
        assert ok is True

    repo_nf = SimpleNamespace(get_series_points=AsyncMock(side_effect=[c_bars, c_bars]))
    with patch(
        "monika.domain.ports.get_default_copula_tail_risk_fitter",
        return_value=lambda _a, _b: {"lower_tail_dependence": float("nan")},
    ):
        assert (await pcdt.evaluate_copula_tail_risk_pairs(repo_nf, None, "EURUSD", ["GBPUSD"]))[0] is False

    repo_hi = SimpleNamespace(get_series_points=AsyncMock(side_effect=[c_bars, c_bars]))
    with patch(
        "monika.domain.ports.get_default_copula_tail_risk_fitter",
        return_value=lambda _a, _b: {"lower_tail_dependence": 0.72},
    ):
        ok_hi, msg_hi = await pcdt.evaluate_copula_tail_risk_pairs(repo_hi, None, "EURUSD", ["GBPUSD"])
        assert ok_hi is False and "0.72" in msg_hi


# ---------------------------------------------------------------------------
# 2. Pure Decimal max_single_trade_risk_pct & atomic daily heat reservations
# ---------------------------------------------------------------------------


def test_max_single_trade_risk_pct_decimal_fail_closed() -> None:
    assert check_max_single_trade_risk_pct(5.0, {})[0] is True
    hf9 = {"trading": {"risk": {"max_single_trade_risk_pct": 1.85}}}
    assert check_max_single_trade_risk_pct(1.85, hf9)[0] is True
    assert check_max_single_trade_risk_pct("1.8501", hf9)[0] is False
    assert check_max_single_trade_risk_pct(float("nan"), hf9)[0] is False
    assert check_max_single_trade_risk_pct(float("inf"), hf9)[0] is False
    assert check_max_single_trade_risk_pct(0.0, hf9)[0] is False
    assert check_max_single_trade_risk_pct(True, hf9)[0] is False
    assert check_max_single_trade_risk_pct(1.0, {"trading": {"risk": {"max_single_trade_risk_pct": -1.0}}})[0] is False
    assert check_max_single_trade_risk_pct(1.0, {"trading": {"risk": {"max_single_trade_risk_pct": "bad"}}})[0] is False


@pytest.mark.asyncio
async def test_atomic_daily_heat_reservation_prevents_double_spend() -> None:
    clear_daily_heat_reservations()
    settings = {"trading": {"risk": {"max_daily_new_entry_heat_pct": 3.0}}}
    repo = SimpleNamespace(get_daily_new_entry_heat_pct=AsyncMock(return_value=1.0))
    ev = SimpleNamespace(
        _host=lambda: SimpleNamespace(max_daily_new_entry_heat_pct=3.0, dry_run=True),
        _host_settings=lambda: settings,
        _resolve_risk_provider=lambda _s: repo,
        _resolve_is_paper=lambda p=None: True if p is None else bool(p),
    )
    sz = _sizing(risk_pct=1.2)
    r1, r2 = await asyncio.gather(
        check_daily_new_entry_heat(ev, None, sz, reservation_id="req-1"),
        check_daily_new_entry_heat(ev, None, sz, reservation_id="req-2"),
    )
    assert sorted([r1[0], r2[0]]) == [False, True]
    # Re-checking same reservation_id replaces its own reserved amount rather than double-counting
    ok_same, _ = await check_daily_new_entry_heat(ev, None, sz, reservation_id="req-1")
    ok_same2, _ = await check_daily_new_entry_heat(ev, None, sz, reservation_id="req-2")
    assert ok_same or ok_same2
    release_daily_heat_reservation("req-1", is_paper=True)
    release_daily_heat_reservation("req-2", is_paper=True)
    clear_daily_heat_reservations()


# ---------------------------------------------------------------------------
# 3. Single evaluate_proposal() + evaluate_sizing_via_proposal() + HF9 cap
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_evaluate_proposal_forwards_sim_kwargs_and_enforces_risk_cap() -> None:
    settings = {"paper_trading": True, "trading": {"risk": {"max_single_trade_risk_pct": 1.85}}}
    gate = RiskGate(settings=settings)
    captured: dict[str, object] = {}

    async def _fake_eval(**kwargs: object) -> RiskVerdict:
        captured.update(kwargs)
        return RiskVerdict(approved=True, symbol="EURUSD", proposed_lots=0.1, checks_passed=["ok"], checks_failed=[])

    prop = TradeProposal.from_analysis(
        symbol="EURUSD",
        decision="BUY",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        lot_size=0.1,
        account_equity=10000.0,
    )
    sim_pos = [{"symbol": "GBPUSD", "direction": "buy", "lot_size": 0.1}]
    with patch.object(gate, "evaluate", side_effect=_fake_eval):
        v = await gate.evaluate_proposal(
            None,
            prop,
            account_equity=10000.0,
            is_backtest=True,
            is_paper=True,
            simulated_positions=sim_pos,
            simulated_daily_pnl=-25.0,
            pair_group_id="pg_42",
        )
    assert v.approved is True
    assert captured["simulated_positions"] == sim_pos
    assert captured["simulated_daily_pnl"] == -25.0
    assert captured["pair_group_id"] == "pg_42"

    # Lot size producing risk > 1.85% is rejected fail-closed
    prop_big = TradeProposal.from_analysis(
        symbol="EURUSD",
        decision="BUY",
        entry_price=1.1000,
        stop_loss=1.0900,
        take_profit=1.1250,
        lot_size=0.3,  # 100 pips * $10/pip * 0.3 = $300 = 3.0% > 1.85%
        account_equity=10000.0,
    )
    v_big = await gate.evaluate_proposal(None, prop_big, account_equity=10000.0, is_backtest=True, is_paper=True)
    assert v_big.approved is False
    assert "max_single_trade_risk_pct" in v_big.checks_failed

    # evaluate_sizing_via_proposal handles invalid sizing & invalid proposal geometry fail-closed
    v_inv = await evaluate_sizing_via_proposal(
        gate,
        session=None,
        symbol="EURUSD",
        direction="buy",
        sizing=SimpleNamespace(is_valid=False, recommended_lots=0.0, rejection_reasons=["bad"]),
    )
    assert v_inv.approved is False and v_inv.checks_failed == ["sizing_valid"]
    v_geom = await evaluate_sizing_via_proposal(
        gate,
        session=None,
        symbol="EURUSD",
        direction="buy",
        sizing=_sizing(entry=1.1000, sl=1.1050, tp=1.1100),
    )
    assert v_geom.approved is False and v_geom.checks_failed == ["trade_proposal_invalid"]


# ---------------------------------------------------------------------------
# 4. ai_confluence -> ai_council, bidirectional overlaps & XAU exclusivity
# ---------------------------------------------------------------------------


def test_bidirectional_index_and_xau_exclusivity_and_ai_confluence() -> None:
    assert classify_engine_leg("ai_confluence", "llm_stage2", "EURUSD") == "ai_council"
    assert classify_engine_leg("macro_regime_council", None, "DE30") == "ai_council"
    assert classify_engine_leg("crypto_asymmetric_trend", None, "BTCUSD") == "trend_crypto"
    assert classify_engine_leg("fx_yield_carry_jpy", None, "USDJPY") == "fx_carry"

    cfg = {"index_overlap_policy": "quant_priority_exclusive"}
    assert (
        check_index_overlap_policy(
            [{"symbol": "US100", "source_strategy_id": "index_ibs_pullback"}],
            symbol="US100",
            source_strategy_id="ai_confluence",
            risk_cfg=cfg,
        )[0]
        is False
    )
    assert (
        check_index_overlap_policy(
            [{"symbol": "US500", "source_strategy_id": "ai_confluence"}],
            symbol="US500",
            source_strategy_id="index_ibs_pullback",
            risk_cfg=cfg,
        )[0]
        is False
    )
    assert (
        check_xau_metals_exclusivity(
            [{"symbol": "XAUUSD", "source_strategy_id": "metals_donchian_trend"}],
            symbol="XAUUSD",
            source_strategy_id="ai_confluence",
        )[0]
        is False
    )
    assert (
        check_xau_metals_exclusivity(
            [{"symbol": "XAUUSD", "source_strategy_id": "macro_regime_council"}],
            symbol="XAUUSD",
            source_strategy_id="london_gold_breakout",
        )[0]
        is False
    )


# ---------------------------------------------------------------------------
# 5. SleevePolicy exemptions (E3/E5/E8/S5) & _get_step_val bar-vs-hour fix
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sleeve_policy_exemptions_and_timesfm_bar_step_indexing() -> None:
    gate = RiskGate(settings={"trading": {"timesfm": {"enabled": True, "expectancy_gate": {"enabled": True}}}})
    for sid in (
        "crypto_asymmetric_trend",
        "fx_yield_carry_jpy",
        "equity_gap_fade_bear_short",
        "equity_intraday_gap_fade",
    ):
        ok_m, msg_m = await gate.market_checks.check_macro_regime(
            None, "EURUSD", "buy", proposal={"source_strategy_id": sid}
        )
        assert ok_m is True and sid in msg_m

    for exempt_sid in ("crypto_asymmetric_trend", "fx_yield_carry_jpy", "equity_intraday_gap_fade"):
        ok_t, msg_t = await gate.intelligence_checks.check_timesfm_expectancy(
            None, "EURUSD", "buy", _sizing(), proposal={"source_strategy_id": exempt_sid}
        )
        assert ok_t is True and exempt_sid in msg_t

    # E8 (equity_gap_fade_bear_short) is NOT exempt from TimesFM expectancy
    # Bar-vs-hour check: on D1 (24h/bar), horizon_hours=24 -> bar index 0 (NOT bar index 23!)
    q_d1 = {
        "q10": [1.080] + [1.000] * 23,
        "q30": [1.096] + [1.000] * 23,
        "q70": [1.110] * 24,
        "q90": [1.150] * 24,
    }
    e8_prop = SimpleNamespace(
        source_strategy_id="equity_gap_fade_bear_short",
        metadata={"horizon_hours": 24.0, "timesfm_forecast": {"timeframe": "D1", "quantiles": q_d1}},
    )
    ok_e8, msg_e8 = await gate.intelligence_checks.check_timesfm_expectancy(
        None, "AAPL", "buy", _sizing(entry=1.100, sl=1.097, tp=1.120), proposal=e8_prop
    )
    # With bar index 0: q30=1.096, sl=1.097 > 1.096 and entry-sl=0.003 < (1.100-1.080)*0.2=0.004 -> rejected!
    assert ok_e8 is False and "noise cone" in msg_e8


# ---------------------------------------------------------------------------
# 6. Scoped paper suspensions & pending-fill RiskGate precheck
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scoped_paper_suspensions_and_telegram_forwarding() -> None:
    store_data: dict[str, str] = {}

    mem = MagicMock(spec=AnalyticsQueryStorePort)
    mem.get_config_value = AsyncMock(side_effect=lambda key, **_k: store_data.get(key))
    mem.upsert_config_value = AsyncMock(side_effect=lambda key, val, **_k: store_data.__setitem__(key, val))
    mem.list_closed_trades = AsyncMock(return_value=[])
    await ps_mod.suspend_symbol(None, "AAPL", 24.0, "streak", strategy_id="equity_gap_fade_bear_short", store=mem)
    assert await ps_mod.get_suspended_symbols(None, strategy_id="equity_gap_fade_bear_short", store=mem) == ["AAPL"]
    assert await ps_mod.get_suspended_symbols(None, strategy_id="connors_rsi2_equity", store=mem) == []
    assert await ps_mod.get_suspended_symbols(None, track="ai", store=mem) == []
    assert await ps_mod.get_suspended_symbols(None, store=mem) == ["AAPL"]

    await ps_mod.suspend_symbol(None, "AAPL", 24.0, "ai_streak", strategy_id="ai_confluence", store=mem)
    assert await ps_mod.unsuspend_symbol(None, "AAPL", strategy_id="equity_gap_fade_bear_short", store=mem) is True
    assert await ps_mod.get_suspended_symbols(None, strategy_id="equity_gap_fade_bear_short", store=mem) == []
    assert await ps_mod.get_suspended_symbols(None, strategy_id="ai_confluence", store=mem) == ["AAPL"]

    container = ServiceContainer.get_instance()
    had_a = container.has("analytics_query_store")
    prev_a = container.get("analytics_query_store") if had_a else None
    had_op = container.has("service_operator_store")
    prev_op = container.get("service_operator_store") if had_op else None
    from contextlib import asynccontextmanager
    from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort

    @asynccontextmanager
    async def _dummy_tx():
        yield SimpleNamespace()

    fake_op = MagicMock(spec=ServiceOperatorStorePort)
    fake_op.open_tx = _dummy_tx
    container.register_instance("analytics_query_store", mem)
    container.register_instance("service_operator_store", fake_op)
    try:
        tracker = PaperTracker({})
        assert await tracker.get_suspended_symbols(None, strategy_id="ai_confluence") == ["AAPL"]
        assert await tracker.get_suspended_symbols(None, strategy_id="connors_rsi2_equity") == []
        res_tg = await TelegramCommandService.get_suspended_symbols({}, strategy_id="connors_rsi2_equity")
        assert res_tg == []
    finally:
        if had_a and prev_a is not None:
            container.register_instance("analytics_query_store", prev_a)
        if had_op and prev_op is not None:
            container.register_instance("service_operator_store", prev_op)


@pytest.mark.asyncio
async def test_paper_trade_monitor_blocks_pending_fill_when_risk_gate_rejects() -> None:
    container = ServiceContainer.get_instance()
    had_t = container.has("terminal_store")
    prev_t = container.get("terminal_store") if had_t else None
    had_p = container.has("paper_tracker_store")
    prev_p = container.get("paper_tracker_store") if had_p else None

    seen_bars: list[dict[str, object]] = []
    now = datetime.now(UTC)

    async def _eval_pending(bars: dict[str, object], **_k: object) -> dict[str, object]:
        seen_bars.append(dict(bars))
        return {"evaluated": 1, "filled_count": len(bars), "expired_count": 0}

    fake_term = MagicMock(spec=TerminalStorePort)
    fake_term.list_active_pending_orders = AsyncMock(
        return_value=[{"id": "o1", "symbol": "EURUSD", "direction": "buy", "created_at": now.isoformat()}]
    )
    fake_term.evaluate_paper_pending_orders = AsyncMock(side_effect=_eval_pending)

    fake_pt = MagicMock(spec=PaperTrackerStorePort)
    fake_pt.list_bars_since = AsyncMock(
        return_value=[SimpleNamespace(timestamp=now, open=1.1, high=1.11, low=1.09, close=1.105)]
    )
    fake_pt.commit_tx = AsyncMock()

    fake_risk_repo = SimpleNamespace(
        get_pause_and_kill_status=AsyncMock(
            return_value={"pause_configs": [{"key": "manual_trading_paused", "value": "true:test_paused"}]}
        )
    )
    container.register_instance("terminal_store", fake_term)
    container.register_instance("paper_tracker_store", fake_pt)
    try:
        sess = SimpleNamespace(execute=AsyncMock())
        with patch("monika.domain.risk.evaluators.base.get_default_risk_data_provider", return_value=fake_risk_repo):
            res = await ptm_mod.evaluate_manual_paper_pending_orders(sess, settings={"paper_trading": True})
        assert res["blocked_count"] == 1
        assert res["filled_count"] == 0
        assert all("EURUSD" not in b for b in seen_bars)
    finally:
        if had_t and prev_t is not None:
            container.register_instance("terminal_store", prev_t)
        if had_p and prev_p is not None:
            container.register_instance("paper_tracker_store", prev_p)
