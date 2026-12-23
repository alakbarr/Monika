"""Commit 4 tests: Bug #13 MT5 D1 session shift, HF9 PIT parity, and evaluate_proposal() routing."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from types import SimpleNamespace
from typing import Any, Collection, Optional

import pytest

from monika.application.backtest._d1_session_helpers import (
    bar_et_date,
    d1_query_start,
    entry_ny_date,
    evaluate_backtest_proposal,
    filter_d1_entry_bars,
    filter_d1_prior_bars,
)
from monika.application.backtest.outcome_evaluator import OutcomeEvaluator
from monika.application.backtest.pit_ai_runner import (
    _check_ai_track_admission,
    _effective_ai_risk_cfg,
    _record_ai_daily_entry,
    _tag_sizing_identity,
)
from monika.application.backtest.pit_quant_runner import (
    _apply_hybrid_risk_defaults,
    _attach_sizing_identity,
    _check_quant_dual_track_admission,
    _pit_group_of,
)
from monika.application.backtest.point_in_time_engine import PointInTimeBacktestEngine
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT, MACRO_COUNCIL_SLOT
from monika.core.risk.sleeve_policy import get_priority_tier, get_sleeve_policy
import monika.domain.ports.backtest_port as backtest_port_mod
import monika.domain.ports.runtime_ports as runtime_ports_mod


def _fake_session_scope():
    @asynccontextmanager
    async def _cm():
        yield SimpleNamespace(info={})

    return _cm()


class _RecordingBacktestPort:
    def __init__(self, ohlcv_by_tf: dict[str, list[dict[str, Any]]]) -> None:
        self.ohlcv_by_tf = ohlcv_by_tf
        self.queries: list[tuple[str, Optional[datetime], Optional[datetime]]] = []

    async def get_ohlcv_bars(
        self,
        symbols: Collection[str],
        timeframe: str,
        *,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
        limit: Optional[int] = None,
        ascending: bool = True,
        use_canonical_ts: bool = False,
    ) -> list[dict[str, Any]]:
        tf_up = timeframe.upper()
        self.queries.append((tf_up, start_date, end_date))
        rows = [
            dict(r)
            for r in self.ohlcv_by_tf.get(tf_up, [])
            if (start_date is None or r["timestamp"] >= start_date) and (end_date is None or r["timestamp"] <= end_date)
        ]
        rows.sort(key=lambda x: x["timestamp"], reverse=not ascending)
        return rows[:limit] if limit is not None else rows


def test_d1_session_date_alignment_helpers() -> None:
    assert entry_ny_date(datetime(2026, 5, 4, 21, 0)) == date(2026, 5, 5)
    assert entry_ny_date(datetime(2026, 5, 4, 22, 0, tzinfo=timezone.utc)) == date(2026, 5, 5)
    assert entry_ny_date(datetime(2026, 5, 4, 23, 0, tzinfo=timezone.utc)) == date(2026, 5, 5)
    assert entry_ny_date(datetime(2026, 5, 5, 0, 0, tzinfo=timezone.utc)) == date(2026, 5, 5)
    assert entry_ny_date(datetime(2026, 5, 5, 13, 35, tzinfo=timezone.utc)) == date(2026, 5, 5)
    assert entry_ny_date(datetime(2026, 5, 5, 2, 0, tzinfo=timezone.utc)) == date(2026, 5, 4)

    assert bar_et_date(datetime(2026, 5, 4, 21, 0, tzinfo=timezone.utc)) == date(2026, 5, 5)
    assert bar_et_date("2026-05-04T22:00:00Z") == date(2026, 5, 5)
    assert bar_et_date("not-a-timestamp") is None
    assert bar_et_date(12345) is None

    t0 = datetime(2026, 5, 5, 13, 35, tzinfo=timezone.utc)
    assert d1_query_start(t0, "D1") == datetime(2026, 5, 4, 13, 35, tzinfo=timezone.utc)
    assert d1_query_start(t0, "d1") == datetime(2026, 5, 4, 13, 35, tzinfo=timezone.utc)
    assert d1_query_start(t0, "H1") == t0

    bars = [
        SimpleNamespace(timestamp=datetime(2026, 5, 3, 21, 0, tzinfo=timezone.utc), close=190.0),
        SimpleNamespace(timestamp=datetime(2026, 5, 4, 21, 0, tzinfo=timezone.utc), close=195.0),
        SimpleNamespace(timestamp=datetime(2026, 5, 5, 21, 0, tzinfo=timezone.utc), close=205.0),
        SimpleNamespace(timestamp="bad-ts", close=0.0),
    ]
    assert [b.close for b in filter_d1_entry_bars(bars, t0)] == [195.0, 205.0]
    assert [b.close for b in filter_d1_prior_bars(bars, t0)] == [190.0]


@pytest.mark.asyncio
async def test_evaluate_backtest_proposal_routing_and_fallbacks() -> None:
    captured: dict[str, Any] = {}

    class _ProposalGate:
        async def evaluate_proposal(self, **kwargs: Any) -> Any:
            captured.update(kwargs)
            return SimpleNamespace(approved=True, rejection_reasons=[])

    sizing = SimpleNamespace(
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        recommended_lots=0.10,
        metadata={"existing": True},
    )
    analysis = SimpleNamespace(
        confluence_score=25,
        confidence=1.4,
        source_strategy_id="connors_rsi2_equity",
        decision_source="quant_hybrid",
    )
    verdict = await evaluate_backtest_proposal(
        _ProposalGate(),
        session=None,
        symbol="EURUSD",
        direction="buy",
        sizing=sizing,
        account_equity=10000.0,
        analysis=analysis,
        as_of=datetime(2026, 5, 5, 13, 35, tzinfo=timezone.utc),
        simulated_positions=[],
        simulated_daily_pnl=0.0,
        is_backtest=True,
        is_paper=True,
        pair_group_id="USD_MAJORS",
    )
    assert verdict.approved is True
    prop = captured["proposal"]
    assert prop.symbol == "EURUSD"
    assert prop.direction == "BUY"
    assert prop.confluence_score == 20.0
    assert prop.confidence_override == 1.0
    assert prop.allow_open_tp is False
    assert prop.metadata["source_strategy_id"] == "connors_rsi2_equity"
    assert prop.metadata["decision_source"] == "quant_hybrid"
    assert prop.metadata["pair_group_id"] == "USD_MAJORS"
    assert prop.metadata["existing"] is True

    # Open TP + non-dict metadata + analysis=None + already-present metadata keys
    sizing_open = SimpleNamespace(
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=None,
        recommended_lots=0.10,
        metadata=None,
    )
    verdict_open = await evaluate_backtest_proposal(
        _ProposalGate(),
        session=None,
        symbol="EURUSD",
        direction="buy",
        sizing=sizing_open,
        account_equity=10000.0,
        analysis=None,
    )
    assert verdict_open.approved is True
    assert captured["proposal"].allow_open_tp is True

    # Existing metadata keys are preserved (not overwritten by analysis/pair_group_id)
    sizing_keep = SimpleNamespace(
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        recommended_lots=0.10,
        metadata={"source_strategy_id": "keep_sid", "decision_source": "keep_dec", "pair_group_id": "KEEP"},
    )
    await evaluate_backtest_proposal(
        _ProposalGate(),
        session=None,
        symbol="EURUSD",
        direction="buy",
        sizing=sizing_keep,
        account_equity=10000.0,
        analysis=SimpleNamespace(source_strategy_id="other", decision_source="other", confluence_score="bad"),
        pair_group_id="OTHER",
    )
    assert captured["proposal"].metadata["source_strategy_id"] == "keep_sid"
    assert captured["proposal"].metadata["decision_source"] == "keep_dec"
    assert captured["proposal"].metadata["pair_group_id"] == "KEEP"
    assert captured["proposal"].confluence_score == 0.0

    # Invalid geometry fails closed
    bad_sizing = SimpleNamespace(
        entry_price=1.1000, stop_loss=1.1100, take_profit=1.1200, recommended_lots=0.10, metadata={}
    )
    bad_verdict = await evaluate_backtest_proposal(
        _ProposalGate(),
        session=None,
        symbol="EURUSD",
        direction="buy",
        sizing=bad_sizing,
        account_equity=10000.0,
    )
    assert bad_verdict.approved is False
    assert bad_verdict.checks_failed == ["trade_proposal_invalid"]

    # Legacy fallbacks: check() then evaluate()
    seen: list[str] = []

    class _CheckOnlyGate:
        async def check(self, **kwargs: Any) -> Any:
            seen.append("check")
            return SimpleNamespace(approved=True)

    class _EvalOnlyGate:
        async def evaluate(self, **kwargs: Any) -> Any:
            seen.append("evaluate")
            return SimpleNamespace(approved=True)

    await evaluate_backtest_proposal(
        _CheckOnlyGate(),
        session=None,
        symbol="EURUSD",
        direction="buy",
        sizing=sizing,
        account_equity=10000.0,
    )
    await evaluate_backtest_proposal(
        _EvalOnlyGate(),
        session=None,
        symbol="EURUSD",
        direction="buy",
        sizing=sizing,
        account_equity=10000.0,
    )
    assert seen == ["check", "evaluate"]


@pytest.mark.asyncio
async def test_bug13_outcome_evaluator_d1_fallback_and_causal_prior(monkeypatch: pytest.MonkeyPatch) -> None:
    entry_dt = datetime(2026, 5, 5, 13, 35, tzinfo=timezone.utc)
    d1_bars = [
        {
            "timestamp": datetime(2026, 5, 3, 21, 0, tzinfo=timezone.utc),
            "open": 190.0,
            "high": 194.0,
            "low": 189.0,
            "close": 193.0,
            "volume": 100.0,
        },
        {
            "timestamp": datetime(2026, 5, 4, 21, 0, tzinfo=timezone.utc),
            "open": 195.0,
            "high": 206.0,
            "low": 194.0,
            "close": 204.0,
            "volume": 120.0,
        },
    ]
    port = _RecordingBacktestPort(ohlcv_by_tf={"H1": [], "D1": d1_bars})
    monkeypatch.setattr("monika.application.backtest.outcome_evaluator.get_session", _fake_session_scope)
    prev_factory = backtest_port_mod._BACKTEST_DATA_PORT_FACTORY
    backtest_port_mod.register_backtest_data_port_factory(lambda _s=None: port)
    try:
        ev = OutcomeEvaluator(settings={"backtest": {"apply_costs": False}})
        trade = SimpleNamespace(
            symbol="AAPL.NAS",
            direction="buy",
            entry_time=entry_dt,
            entry_price=195.0,
            stop_loss=185.0,
            take_profit=205.0,
            executed_lots=1.0,
        )
        out = await ev.evaluate_trade(trade, apply_costs=False)
        assert out["exit_reason"] == "tp_hit"
        assert out["exit_price"] == 205.0
        d1_starts = [s for tf, s, _ in port.queries if tf == "D1" and s is not None]
        assert d1_starts and d1_starts[0] == entry_dt - (datetime(2026, 5, 5) - datetime(2026, 5, 4))
    finally:
        backtest_port_mod._BACKTEST_DATA_PORT_FACTORY = prev_factory
        _ = runtime_ports_mod


@pytest.mark.asyncio
async def test_simulate_risk_gate_uses_evaluate_proposal() -> None:
    calls: list[Any] = []

    class _PropGate:
        async def evaluate_proposal(self, **kwargs: Any) -> Any:
            calls.append(kwargs["proposal"])
            return SimpleNamespace(approved=True, rejection_reasons=[])

    prev_sess = runtime_ports_mod._SESSION_SCOPE_FACTORY
    runtime_ports_mod.register_db_session_scope_factory(_fake_session_scope)
    try:
        ev = OutcomeEvaluator(settings={})
        trade = SimpleNamespace(
            symbol="EURUSD",
            direction="buy",
            entry_time=datetime(2026, 5, 5, 10, 0, tzinfo=timezone.utc),
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1100,
            executed_lots=0.1,
            source_strategy_id="connors_rsi2_equity",
            decision_source="quant_hybrid",
        )
        ok, reason = await ev.simulate_risk_gate(trade, _PropGate())
        assert ok is True and reason == ""
        assert len(calls) == 1
        assert calls[0].metadata["source_strategy_id"] == "connors_rsi2_equity"
        assert calls[0].metadata["decision_source"] == "quant_hybrid"
    finally:
        runtime_ports_mod.register_db_session_scope_factory(prev_sess)


@pytest.mark.asyncio
async def test_hf9_e8_e5_e3_exit_modes_and_short_parity(monkeypatch: pytest.MonkeyPatch) -> None:
    for sid, expected_mode in (
        ("equity_gap_fade_bear_short", "equity_sma5_d1"),
        ("fx_yield_carry_jpy", "d1_atr_trail"),
        ("crypto_asymmetric_trend", "d1_atr_trail"),
    ):
        pol = get_sleeve_policy(sid)
        assert pol is not None and pol.exit_mode == expected_mode
        kw = PointInTimeBacktestEngine._evaluation_kwargs_for_trade(
            SimpleNamespace(source_strategy_id=sid, decision_source="quant_hybrid")
        )
        assert kw["timeframe"] == "D1"
        assert kw["exit_mode"] == expected_mode

    # E8 short-side equity_sma5_d1 exits when close drops below SMA5 (causal prior bars only)
    entry_dt = datetime(2026, 5, 10, 13, 35, tzinfo=timezone.utc)
    prior_closes = [210.0, 212.0, 211.0, 209.0, 208.0]
    d1_rows = [
        {
            "timestamp": datetime(2026, 5, 4 + idx, 21, 0, tzinfo=timezone.utc),
            "open": c,
            "high": c + 1.0,
            "low": c - 1.0,
            "close": c,
            "volume": 100.0,
        }
        for idx, c in enumerate(prior_closes)
    ]
    d1_rows.append(
        {
            "timestamp": datetime(2026, 5, 9, 21, 0, tzinfo=timezone.utc),  # maps to 2026-05-10!
            "open": 208.0,
            "high": 209.0,
            "low": 199.0,
            "close": 200.0,
            "volume": 120.0,
        }
    )
    port = _RecordingBacktestPort(ohlcv_by_tf={"D1": d1_rows})
    monkeypatch.setattr("monika.application.backtest.outcome_evaluator.get_session", _fake_session_scope)
    prev_factory = backtest_port_mod._BACKTEST_DATA_PORT_FACTORY
    backtest_port_mod.register_backtest_data_port_factory(lambda _s=None: port)
    try:
        ev = OutcomeEvaluator(settings={"backtest": {"apply_costs": False}})
        e8_trade = SimpleNamespace(
            symbol="AAPL.NAS",
            direction="sell",
            entry_time=entry_dt,
            entry_price=208.0,
            stop_loss=220.0,
            take_profit=180.0,
            executed_lots=1.0,
            source_strategy_id="equity_gap_fade_bear_short",
            decision_source="quant_hybrid",
        )
        out = await ev.evaluate_trade(e8_trade, apply_costs=False)
        assert out["exit_reason"] == "equity_sma5_d1"
        assert out["exit_price"] == 200.0
    finally:
        backtest_port_mod._BACKTEST_DATA_PORT_FACTORY = prev_factory


def test_hf9_priority_tiering_groups_and_dual_track_budgets() -> None:
    # Bug #14 ordering: S1/S2 (1) < S3/S4/E3/E5 (2) < S5 (3) < E8 (4) < AI (5)
    sample = [
        "equity_gap_fade_bear_short",
        "equity_intraday_gap_fade",
        "crypto_asymmetric_trend",
        "fx_yield_carry_jpy",
        "connors_rsi2_equity",
        "index_ibs_pullback",
    ]
    sample.sort(key=lambda s: (get_priority_tier(s), s))
    assert sample[:2] == ["connors_rsi2_equity", "index_ibs_pullback"]
    assert sample[2:4] == ["crypto_asymmetric_trend", "fx_yield_carry_jpy"]
    assert sample[4] == "equity_intraday_gap_fade"
    assert sample[5] == "equity_gap_fade_bear_short"

    assert _pit_group_of("USDJPY", "cta_d1_trend") == "USD_MAJORS"
    assert _pit_group_of("EURJPY", "fx_yield_carry_jpy") == "FX_CROSSES"
    assert _pit_group_of("BTCUSD", "crypto_asymmetric_trend") == "CRYPTO"

    eff = _apply_hybrid_risk_defaults({"trading": {"risk": {}}}, "hybrid")
    rc = eff["trading"]["risk"]
    assert rc["quant_max_concurrent"] == 24
    assert rc["ai_council_max_concurrent"] == 4
    assert rc["quant_daily_new_entry_heat_pct"] == 6.5
    assert rc["ai_daily_new_entry_heat_pct"] == 2.0
    assert rc["quant_max_daily_trades"] == 30
    assert rc["ai_max_daily_trades"] == 5
    assert rc["max_single_trade_risk_pct"] == 1.85

    eff["trading"]["risk"]["index_overlap_policy"] = "quant_priority_exclusive"
    day = date(2026, 5, 5)
    active_council = {
        f"US100:{MACRO_COUNCIL_SLOT}": {
            "symbol": "US100",
            "source_strategy_id": MACRO_COUNCIL_SLOT,
            "decision_source": MACRO_COUNCIL_SLOT,
        }
    }
    assert (
        _check_quant_dual_track_admission(
            eff,
            "hybrid",
            active_council,
            {},
            day_key=day,
            symbol="US100",
            sid="index_ibs_pullback",
            decision_source="quant_hybrid",
            risk_percent=0.5,
        )
        is False
    )
    assert (
        _check_quant_dual_track_admission(
            eff,
            "hybrid",
            {},
            {},
            day_key=day,
            symbol="AAPL.NAS",
            sid="connors_rsi2_equity",
            decision_source="quant_hybrid",
            risk_percent=1.90,
        )
        is False
    )
    assert (
        _check_quant_dual_track_admission(
            eff,
            "hybrid",
            {},
            {day: (30, 1.0)},
            day_key=day,
            symbol="AAPL.NAS",
            sid="connors_rsi2_equity",
            decision_source="quant_hybrid",
            risk_percent=0.5,
        )
        is False
    )
    assert (
        _check_quant_dual_track_admission(
            eff,
            "hybrid",
            {},
            {day: (2, 6.2)},
            day_key=day,
            symbol="AAPL.NAS",
            sid="connors_rsi2_equity",
            decision_source="quant_hybrid",
            risk_percent=0.5,
        )
        is False
    )
    assert (
        _check_quant_dual_track_admission(
            eff,
            "hybrid",
            {},
            {day: (2, 1.0)},
            day_key=day,
            symbol="AAPL.NAS",
            sid="connors_rsi2_equity",
            decision_source="quant_hybrid",
            risk_percent=0.5,
        )
        is True
    )

    ai_rc = _effective_ai_risk_cfg(eff)
    assert ai_rc["ai_council_max_concurrent"] == 4
    assert ai_rc["ai_council_risk_percent_per_trade"] == 0.90
    ai_store: dict[Any, tuple[int, float]] = {}
    _record_ai_daily_entry(ai_store, day, 0.9)
    assert ai_store[day] == (1, 0.9)
    assert _check_ai_track_admission(eff, ai_rc, [], ai_store, day, 0.9) is True
    assert _check_ai_track_admission(eff, ai_rc, [], {day: (5, 0.5)}, day, 0.5) is False
    assert _check_ai_track_admission(eff, ai_rc, [], {day: (1, 1.8)}, day, 0.5) is False
    four_ai = [{"source_strategy_id": AI_DISCRETIONARY_SLOT, "decision_source": "point_in_time_pipeline"}] * 4
    assert _check_ai_track_admission(eff, ai_rc, four_ai, {}, day, 0.5) is False

    sz = SimpleNamespace(metadata={})
    _attach_sizing_identity(sz, "connors_rsi2_equity", "quant_hybrid")
    assert sz.metadata == {"source_strategy_id": "connors_rsi2_equity", "decision_source": "quant_hybrid"}
    _tag_sizing_identity(sz, AI_DISCRETIONARY_SLOT, "point_in_time_pipeline")
    assert sz.metadata == {"source_strategy_id": AI_DISCRETIONARY_SLOT, "decision_source": "point_in_time_pipeline"}


def test_clamp_single_trade_risk_cap_all_branches_and_sizer_parity() -> None:
    from monika.domain.risk._quant_sleeve_sizing import clamp_single_trade_risk_cap
    from monika.domain.risk.position_sizing import PositionSizer

    assert clamp_single_trade_risk_cap(2.5, 2.5, None) == (2.5, 2.5)
    assert clamp_single_trade_risk_cap(2.5, 2.5, {}) == (2.5, 2.5)
    assert clamp_single_trade_risk_cap(2.5, 2.5, {"max_single_trade_risk_pct": True}) == (2.5, 2.5)
    assert clamp_single_trade_risk_cap(2.5, 2.5, {"max_single_trade_risk_pct": "bad"}) == (2.5, 2.5)
    assert clamp_single_trade_risk_cap(2.5, 2.5, {"max_single_trade_risk_pct": -1.0}) == (2.5, 2.5)
    assert clamp_single_trade_risk_cap(2.5, 2.5, {"max_single_trade_risk_pct": float("nan")}) == (2.5, 2.5)
    assert clamp_single_trade_risk_cap(2.5, None, {"max_single_trade_risk_pct": 1.85}) == (1.85, None)
    assert clamp_single_trade_risk_cap(2.5, 2.5, {"max_single_trade_risk_pct": 1.85}) == (1.85, 1.85)
    assert clamp_single_trade_risk_cap(1.2, 1.5, {"max_single_trade_risk_pct": 1.85}) == (1.2, 1.5)
    assert clamp_single_trade_risk_cap(float("inf"), float("nan"), {"max_single_trade_risk_pct": 1.85})[0] == float(
        "inf"
    )

    hf9_settings = {
        "trading": {
            "decision_mode": "hybrid",
            "risk": {
                "risk_percent_per_trade": 1.0,
                "max_single_trade_risk_pct": 1.85,
                "sleeve_vol_parity_multipliers": {"connors_rsi2_equity": 2.50},
            },
        }
    }
    sizer = PositionSizer(settings=hf9_settings)
    res = sizer.calculate(
        symbol="#AAPL",
        direction="buy",
        entry_price=200.0,
        stop_loss=190.0,
        take_profit=220.0,
        account_equity=50000.0,
        risk_percent_override=1.0,
        slot_decay_multiplier=2.50,
        enforce_risk_ceiling=True,
        source_strategy_id="connors_rsi2_equity",
        decision_source="quant_hybrid",
        is_backtest=True,
    )
    assert res.is_valid is True
    assert res.risk_percent == pytest.approx(1.85)


def _make_d1_trend_bars(
    closes: list[float], *, spread_hl: float = 1.0, last_high: float | None = None, last_low: float | None = None
) -> list[dict[str, Any]]:
    from datetime import timedelta

    base = datetime(2025, 1, 1, 0, 0, tzinfo=timezone.utc)
    bars: list[dict[str, Any]] = []
    for idx, c in enumerate(closes):
        h = c + spread_hl
        lo = c - spread_hl
        if idx == len(closes) - 1:
            if last_high is not None:
                h = last_high
            if last_low is not None:
                lo = last_low
        bars.append(
            {
                "timestamp": base + timedelta(days=idx),
                "open": c,
                "high": h,
                "low": lo,
                "close": c,
                "volume": 100.0,
            }
        )
    return bars


def test_track_a_champion_detector_all_archetypes_and_fail_closed_branches() -> None:
    import pandas as pd

    from monika.application.analysis.calculators._track_a_champion_detector import (
        _build_packet,
        _compute_dxy_ratio,
        _last_val,
        detect_track_a_champion_setup,
    )

    assert _last_val(pd.Series(dtype=float)) is None
    assert _compute_dxy_ratio([100.0] * 5) == 1.0
    assert _compute_dxy_ratio([0.0] * 25) == 1.0
    assert (
        _build_packet(
            symbol="XAGUSD",
            asset_class="Metals",
            archetype_id="A1_METALS_PB",
            direction="BUY",
            entry_price=1.0,
            atr14=1.0,
            sl_mult=2.5,
            tp_mult=4.5,
            exit_mode="equity_sma5_d1",
            max_hold_days=7,
            rsi2=10.0,
            ibs=0.2,
            dxy_ratio=1.0,
            vix_spot=18.0,
        )
        is None
    )

    # Reject unknown symbols, reserved XAUUSD, insufficient bars, missing cols, non-finite ATR
    assert detect_track_a_champion_setup("US500", d1_bars=[], dxy_vals=[], vix_vals=[]) is None
    assert (
        detect_track_a_champion_setup("XAUUSD", d1_bars=[], dxy_vals=[], vix_vals=[], london_gold_reserved=True) is None
    )
    assert detect_track_a_champion_setup("XAGUSD", d1_bars=[{"close": 1.0}] * 10, dxy_vals=[], vix_vals=[]) is None
    assert detect_track_a_champion_setup("XAGUSD", d1_bars=[{"close": 1.0}] * 210, dxy_vals=[], vix_vals=[]) is None
    nan_bars = [{"open": "bad", "high": "bad", "low": "bad", "close": "bad"}] * 210
    assert detect_track_a_champion_setup("XAGUSD", d1_bars=nan_bars, dxy_vals=[], vix_vals=[]) is None
    flat_bars = _make_d1_trend_bars([100.0] * 210, spread_hl=0.0)
    assert detect_track_a_champion_setup("XAGUSD", d1_bars=flat_bars, dxy_vals=[], vix_vals=[]) is None

    # A1 Metals Pullback (uptrend + sharp 2-day pullback + low IBS)
    up_pb = [100.0 + i * 0.5 for i in range(210)] + [202.0, 200.0]
    a1_bars = _make_d1_trend_bars(up_pb, spread_hl=1.5, last_high=205.0, last_low=199.5)
    a1 = detect_track_a_champion_setup("XAGUSD", d1_bars=a1_bars, dxy_vals=[100.0] * 50, vix_vals=[18.0])
    assert a1 is not None and a1["archetype_id"] == "A1_METALS_PB" and a1["exit_mode"] == "equity_sma5_d1"

    # A2 Metals Breakout (uptrend + new 20D high)
    up_brk = [100.0 + i * 0.5 for i in range(215)] + [225.0]
    a2_bars = _make_d1_trend_bars(up_brk, spread_hl=1.0)
    a2 = detect_track_a_champion_setup("XAGUSD", d1_bars=a2_bars, dxy_vals=[99.0] + [100.0] * 49, vix_vals=[18.0])
    assert a2 is not None and a2["archetype_id"] == "A2_METALS_BRK" and a2["exit_mode"] == "d1_atr_trail"
    assert (
        detect_track_a_champion_setup("XAGUSD", d1_bars=a2_bars, dxy_vals=[105.0] + [100.0] * 49, vix_vals=[]) is None
    )

    # A4 FX Majors BUY & SELL + no-match
    a4_buy = detect_track_a_champion_setup("EURUSD", d1_bars=a2_bars, dxy_vals=[98.0] + [100.0] * 49, vix_vals=[18.0])
    assert a4_buy is not None and a4_buy["archetype_id"] == "A4_FX_MAJORS_MACRO_TREND" and a4_buy["direction"] == "BUY"
    dn_brk = [300.0 - i * 0.5 for i in range(215)] + [170.0]
    dn_bars = _make_d1_trend_bars(dn_brk, spread_hl=1.0)
    a4_sell = detect_track_a_champion_setup("EURUSD", d1_bars=dn_bars, dxy_vals=[102.0] + [100.0] * 49, vix_vals=[18.0])
    assert (
        a4_sell is not None and a4_sell["archetype_id"] == "A4_FX_MAJORS_MACRO_TREND" and a4_sell["direction"] == "SELL"
    )
    assert detect_track_a_champion_setup("EURUSD", d1_bars=dn_bars, dxy_vals=[98.0] + [100.0] * 49, vix_vals=[]) is None

    # A5 Crypto Panic Dip & VIX gate
    a5 = detect_track_a_champion_setup("BTCUSD", d1_bars=a1_bars, dxy_vals=[], vix_vals=[20.0])
    assert a5 is not None and a5["archetype_id"] == "A5_CRYPTO_PANIC_DIP" and a5["exit_mode"] == "equity_sma5_d1"
    assert detect_track_a_champion_setup("BTCUSD", d1_bars=a1_bars, dxy_vals=[], vix_vals=[30.0]) is None

    # PointInTimeBacktestEngine._evaluation_kwargs_for_trade respects _pit_exit_mode
    tr = SimpleNamespace(source_strategy_id="macro_regime_council", decision_source="macro_regime_council")
    tr.__dict__["_pit_exit_mode"] = "d1_atr_trail"
    tr.__dict__["_pit_max_hold_hours"] = 480
    assert PointInTimeBacktestEngine._evaluation_kwargs_for_trade(tr, decision_mode="hybrid") == {
        "timeframe": "D1",
        "exit_mode": "d1_atr_trail",
        "max_holding_hours": 480,
    }


@pytest.mark.asyncio
async def test_build_grounding_packet_hybrid_track_a_paths() -> None:
    from monika.application.analysis.calculators.macro_regime_grounding import build_grounding_packet

    now = datetime(2026, 9, 15, 0, 0, tzinfo=timezone.utc)
    up_pb = [100.0 + i * 0.5 for i in range(210)] + [202.0, 200.0]
    a1_bars = _make_d1_trend_bars(up_pb, spread_hl=1.5, last_high=205.0, last_low=199.5)

    class _FakeAnalysis:
        def __init__(self, bars: list[dict[str, Any]]) -> None:
            self._bars = bars

        async def get_ohlcv_bars(self, *_a: Any, **_k: Any) -> list[dict[str, Any]]:
            return list(self._bars)

    class _FakeMacro:
        async def get_latest_dxy(self, **_k: Any) -> list[dict[str, Any]]:
            return [{"close": 100.0}] * 50

        async def get_vix_series(self, **_k: Any) -> list[dict[str, Any]]:
            return [{"close": 18.0}] * 10

        async def get_macro_metrics_by_type(self, *_a: Any, **_k: Any) -> dict[str, list[Any]]:
            return {}

        async def get_fear_greed_series(self, **_k: Any) -> list[dict[str, Any]]:
            return []

        async def get_cot_reports(self, *_a: Any, **_k: Any) -> list[dict[str, Any]]:
            return []

        async def has_upcoming_high_impact_event(self, *_a: Any, **_k: Any) -> bool:
            return False

    hybrid_cfg = {
        "trading": {
            "decision_mode": "hybrid",
            "edge_strategy": {"strategies": {"london_gold_breakout": {"enabled": True}}},
            "risk": {"max_spread_to_tp_ratio": 0.50},
        }
    }
    # 1. XAUUSD reserved when london_gold_breakout enabled in hybrid mode
    assert (
        await build_grounding_packet(
            symbol="XAUUSD",
            decision_time_utc=now,
            analysis_data=_FakeAnalysis(a1_bars),
            macro_data=_FakeMacro(),
            settings=hybrid_cfg,
        )
        is None
    )
    # 2. Non-Track-A symbol rejected fail-closed in hybrid mode
    assert (
        await build_grounding_packet(
            symbol="US500",
            decision_time_utc=now,
            analysis_data=_FakeAnalysis(a1_bars),
            macro_data=_FakeMacro(),
            settings=hybrid_cfg,
        )
        is None
    )
    # 3. Empty bars -> setup None
    assert (
        await build_grounding_packet(
            symbol="XAGUSD",
            decision_time_utc=now,
            analysis_data=_FakeAnalysis([]),
            macro_data=_FakeMacro(),
            settings=hybrid_cfg,
        )
        is None
    )
    # 4. XAUUSD with london_gold disabled + holding_days=3.0 -> evaluate_track_a_archetype_gate rejects multiday overlap
    hybrid_no_lg = {"trading": {"decision_mode": "hybrid", "risk": {"max_spread_to_tp_ratio": 0.50}}}
    assert (
        await build_grounding_packet(
            symbol="XAUUSD",
            decision_time_utc=now,
            analysis_data=_FakeAnalysis(a1_bars),
            macro_data=_FakeMacro(),
            settings=hybrid_no_lg,
            holding_days=3.0,
        )
        is None
    )
    # 5. Valid XAGUSD A1_METALS_PB returns grounded packet with equity_sma5_d1 trailing_override
    pkt = await build_grounding_packet(
        symbol="XAGUSD",
        decision_time_utc=now,
        analysis_data=_FakeAnalysis(a1_bars),
        macro_data=_FakeMacro(),
        settings=hybrid_cfg,
    )
    assert pkt is not None
    assert pkt["archetype_id"] == "A1_METALS_PB"
    assert pkt["trailing_override"]["mode"] == "equity_sma5_d1"


@pytest.mark.asyncio
async def test_s5_d1_eod_same_session_exit_catalog_v5_and_guardian_budget_bypass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from monika.core.config.strategy_profiles import StrategyProfileService
    from monika.infrastructure.providers.failover import slot_runner

    # 1. HF9 catalog preserves calibrated v5.0 S5/E8/E5/E3 params (no stale override)
    strats = StrategyProfileService.get_profile("hyper_fortress_9").strategies
    assert strats["equity_intraday_gap_fade"]["atr_sl_mult"] == 1.6
    assert strats["equity_intraday_gap_fade"]["max_vol_shock"] == 1.70
    assert strats["equity_gap_fade_bear_short"]["atr_sl_mult"] == 2.5
    assert strats["equity_gap_fade_bear_short"]["max_hold_trading_days"] == 5
    assert strats["fx_yield_carry_jpy"]["atr_tp_mult"] == 4.5
    assert strats["fx_yield_carry_jpy"]["trail_trigger_r"] == 1.6
    assert strats["crypto_asymmetric_trend"]["trail_trigger_r"] == 1.8

    # 2. equity_intraday_eod on MT5 D1 fallback exits on Day-0 session close (NEVER holds into Day-1 overnight!)
    entry_dt = datetime(2026, 7, 1, 13, 35, tzinfo=timezone.utc)
    d1_bars = [
        {
            "timestamp": datetime(2026, 6, 30, 22, 0, tzinfo=timezone.utc),  # July 1 NYSE session
            "open": 100.0,
            "high": 103.0,
            "low": 99.0,
            "close": 102.5,
            "volume": 100.0,
        },
        {
            "timestamp": datetime(2026, 7, 1, 22, 0, tzinfo=timezone.utc),  # July 2 overnight crash
            "open": 85.0,
            "high": 86.0,
            "low": 80.0,
            "close": 82.0,
            "volume": 100.0,
        },
    ]
    port = _RecordingBacktestPort(ohlcv_by_tf={"M15": [], "H1": [], "D1": d1_bars})
    monkeypatch.setattr("monika.application.backtest.outcome_evaluator.get_session", _fake_session_scope)
    prev_factory = backtest_port_mod._BACKTEST_DATA_PORT_FACTORY
    backtest_port_mod.register_backtest_data_port_factory(lambda _s=None: port)
    try:
        ev = OutcomeEvaluator(settings={"backtest": {"apply_costs": False}})
        trade = SimpleNamespace(
            symbol="#KLAC",
            direction="buy",
            entry_time=entry_dt,
            entry_price=100.0,
            stop_loss=95.0,
            take_profit=110.0,
            executed_lots=1.0,
            source_strategy_id="equity_intraday_gap_fade",
        )
        out = await ev.evaluate_trade(trade, timeframe="M15", exit_mode="equity_intraday_eod", apply_costs=False)
        assert out["exit_reason"] == "equity_intraday_eod"
        assert out["exit_price"] == 102.5
    finally:
        backtest_port_mod._BACKTEST_DATA_PORT_FACTORY = prev_factory

    # 3. decision_position_guard bypasses trading AI budget-pause in slot_runner
    seen_bypass: list[bool] = []

    class _FakeWrapper:
        task_role = "decision_position_guard"
        primary = "gemini-decision-2"
        role_config: dict[str, Any] = {}
        _budget_bucket = "trading"
        _slot_cooldowns: dict[str, float] = {}
        _primary_cooldown_until = 0.0

        def _maybe_restore_primary(self) -> None:
            return None

        def _is_budget_paused_now(self, bypass: bool, bucket: str = "trading") -> bool:
            _ = bucket
            seen_bypass.append(bypass)
            return False if bypass else True

    monkeypatch.setattr(slot_runner, "sync_runtime_hot_models", lambda _w: None)
    monkeypatch.setattr(slot_runner, "resolve_candidate_models", lambda _w: [])
    await slot_runner.execute_with_fallback(_FakeWrapper(), "classify_json")
    assert seen_bypass == [True]
