"""
Safety audit reproduction tests and Hypothesis fuzzing (with NaN/Inf/bool)
for _sizing_core, execution_checks, market_checks, and portfolio_sizing_helpers.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import math
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from hypothesis import given, settings as h_settings, strategies as st
import pytest

from monika.domain.risk._sizing_core import calculate_core_sizing
from monika.domain.risk.instruments.instruments import InstrumentSpec
from monika.domain.risk.position_sizing import PositionSizer, SizingResult
from monika.domain.risk.risk_gate import RiskGate
from monika.domain.risk.evaluators.portfolio_sizing_helpers import (
    compute_open_position_heat_usd,
    compute_risk_unit_from_open_position,
    finite_pos_float,
    resolve_effective_equity,
)


def _eurusd_spec() -> InstrumentSpec:
    return InstrumentSpec(
        symbol="EURUSD",
        pip_size=0.0001,
        pip_value_usd=10.0,
        contract_size=100_000.0,
        min_lot=0.01,
        max_lot=100.0,
        lot_step=0.01,
        digits=5,
        stops_level_pips=0.0,
    )


def _valid_sizing_result() -> SizingResult:
    return SizingResult(
        symbol="EURUSD",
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


# ---------------------------------------------------------------------------
# 1. _sizing_core.py: NaN / Inf / Bool / Zero / Min-Lot / Margin / RR Guards
# ---------------------------------------------------------------------------
def test_sizing_core_rejects_nan_inf_bool_and_zero_inputs() -> None:
    sizer = PositionSizer({"trading": {"risk": {"risk_percent_per_trade": 1.0, "min_rr_ratio": 1.5}}})
    spec = _eurusd_spec()

    bad_cases = [
        {"account_equity": float("nan")},
        {"account_equity": float("inf")},
        {"account_equity": True},
        {"entry_price": float("nan")},
        {"entry_price": True},
        {"stop_loss": float("inf")},
        {"stop_loss": True},
        {"take_profit": 0.0},
        {"take_profit": -1.0},
        {"take_profit": True},
        {"take_profit": float("nan")},
        {"risk_pct": True},
        {"live_used_margin": float("nan")},
        {"live_used_margin": float("-inf")},
        {"live_used_margin": -10.0},
        {"live_used_margin": True},
        {"mt5_margin_usd": float("nan")},
        {"mt5_margin_usd": float("inf")},
        {"mt5_margin_usd": -5.0},
        {"mt5_margin_usd": True},
    ]
    for overrides in bad_cases:
        kw = {
            "symbol": "EURUSD",
            "direction": "buy",
            "entry_price": 1.1000,
            "stop_loss": 1.0950,
            "take_profit": 1.1100,
            "account_equity": 10000.0,
            "risk_pct": 1.0,
            "spec": spec,
            "emit_log": False,
            **overrides,
        }
        res = calculate_core_sizing(sizer, SizingResult, **kw)
        assert res.is_valid is False, f"Expected fail-closed for {overrides}"
        assert res.recommended_lots == 0.0, f"Expected 0.0 lots for {overrides}"


def test_sizing_core_rejects_corrupt_cfg_and_spec_nan_inf_bool() -> None:
    spec = _eurusd_spec()

    # max_lot_size=NaN previously triggered min(100.0, nan) -> 100.0 lots bypass!
    for bad_cfg in (
        {"max_lot_size": float("nan")},
        {"max_lot_size": True},
        {"max_lot_size": -1.0},
        {"min_margin_level_pct": float("nan")},
        {"min_margin_level_pct": -50.0},
        {"min_margin_level_pct": True},
        {"max_risk_amount_usd": float("nan")},
        {"max_risk_amount_usd": True},
    ):
        sizer = PositionSizer({"trading": {"risk": {"risk_percent_per_trade": 1.0, "min_rr_ratio": 1.5, **bad_cfg}}})
        res = calculate_core_sizing(
            sizer,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1100,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=spec,
            emit_log=False,
        )
        assert res.is_valid is False, f"Expected fail-closed for cfg {bad_cfg}"
        assert res.recommended_lots == 0.0

    # Corrupt min_rr = NaN / True
    sizer_bad_rr = PositionSizer({"trading": {"risk": {"risk_percent_per_trade": 1.0}}})
    sizer_bad_rr.min_rr = float("nan")
    res_bad_rr = calculate_core_sizing(
        sizer_bad_rr,
        SizingResult,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1010,
        account_equity=10000.0,
        risk_pct=1.0,
        spec=spec,
        emit_log=False,
    )
    assert res_bad_rr.is_valid is False
    assert res_bad_rr.recommended_lots == 0.0

    # Corrupt spec fields (NaN / Inf / bool / <= 0)
    for field_override in (
        {"pip_size": float("nan")},
        {"pip_size": 0.0},
        {"pip_size": True},
        {"pip_value_usd": float("nan")},
        {"pip_value_usd": 0.0},
        {"pip_value_usd": True},
        {"lot_step": float("nan")},
        {"lot_step": 0.0},
        {"min_lot": float("nan")},
        {"min_lot": 0.0},
        {"max_lot": float("nan")},
        {"max_lot": 0.0},
        {"contract_size": float("nan")},
        {"stops_level_pips": float("nan")},
    ):
        bad_spec = InstrumentSpec(
            symbol="EURUSD",
            pip_size=field_override.get("pip_size", 0.0001),
            pip_value_usd=field_override.get("pip_value_usd", 10.0),
            contract_size=field_override.get("contract_size", 100_000.0),
            min_lot=field_override.get("min_lot", 0.01),
            max_lot=field_override.get("max_lot", 100.0),
            lot_step=field_override.get("lot_step", 0.01),
            digits=5,
            stops_level_pips=field_override.get("stops_level_pips", 0.0),
        )
        sizer_ok = PositionSizer({"trading": {"risk": {"risk_percent_per_trade": 1.0, "min_rr_ratio": 1.5}}})
        res = calculate_core_sizing(
            sizer_ok,
            SizingResult,
            symbol="EURUSD",
            direction="buy",
            entry_price=1.1000,
            stop_loss=1.0950,
            take_profit=1.1100,
            account_equity=10000.0,
            risk_pct=1.0,
            spec=bad_spec,
            emit_log=False,
        )
        assert res.is_valid is False, f"Expected fail-closed for spec {field_override}"
        assert res.recommended_lots == 0.0


def test_sizing_core_extreme_decimal_values_and_min_lot_budget_never_exceeded() -> None:
    sizer = PositionSizer({"trading": {"risk": {"risk_percent_per_trade": 1.0, "min_rr_ratio": 1.5}}})
    spec = _eurusd_spec()

    # Extreme floats (1e30) previously caused decimal.InvalidOperation on .quantize()
    res_huge = calculate_core_sizing(
        sizer,
        SizingResult,
        symbol="EURUSD",
        direction="buy",
        entry_price=1e30,
        stop_loss=1.0,
        take_profit=2e30,
        account_equity=10000.0,
        risk_pct=1.0,
        spec=spec,
        emit_log=False,
    )
    assert res_huge.is_valid is False
    assert res_huge.recommended_lots == 0.0

    # Min-lot boundary: raw_lots just under 0.01 (0.009999999999999998) must NEVER round UP to 0.01
    res_boundary = calculate_core_sizing(
        sizer,
        SizingResult,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10000,
        stop_loss=1.00000,  # 1000 pips * $10 = $10,000 per lot
        take_profit=1.30000,
        account_equity=9999.999999,  # 1% = $99.99999999 < $100 min_lot risk
        risk_pct=1.0,
        spec=spec,
        is_cent=False,
        emit_log=False,
    )
    assert res_boundary.is_valid is False
    assert res_boundary.recommended_lots == 0.0


# ---------------------------------------------------------------------------
# 2. execution_checks.py: Crossed Quote & Paper-Mode Corrupt Spread Rejects
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("is_paper", [False, True])
async def test_check_max_spread_rejects_crossed_and_corrupt_quotes_both_modes(is_paper: bool) -> None:
    # 1. Crossed quote via get_tick (ask < bid) must NEVER clamp to 0.0
    tick_client = MagicMock()
    tick_client.is_connected = AsyncMock(return_value=True)
    del tick_client.get_spread
    for bad_tick in (
        {"bid": 1.1005, "ask": 1.1000},
        {"bid": float("nan"), "ask": 1.1000},
        {"bid": 1.1000, "ask": float("inf")},
        {"bid": -1.1000, "ask": 1.1000},
        {"bid": 0.0, "ask": 1.1000},
        {"bid": True, "ask": 1.1000},
        {"bid": "bad", "ask": 1.1000},
    ):
        tick_client.get_tick = AsyncMock(return_value=bad_tick)
        gate = RiskGate(settings={"paper_trading": {"enabled": is_paper}}, mt5_client=tick_client)
        ok, _ = await gate._check_max_spread(MagicMock(), "EURUSD", is_paper=is_paper)
        assert ok is False, f"Expected crossed/corrupt tick {bad_tick!r} to fail closed (is_paper={is_paper})"

    # 2. Corrupt spread_points or crossed bid/ask via get_spread
    spread_client = MagicMock()
    spread_client.is_connected = AsyncMock(return_value=True)
    for bad_spread in (
        {"spread_points": -1.0},
        {"spread_points": float("nan")},
        {"spread_points": float("inf")},
        {"spread_points": True},
        {"spread_points": "bad"},
        {"spread_points": 5.0, "bid": 1.1005, "ask": 1.1000},
        {"spread_points": 5.0, "bid": float("nan"), "ask": 1.1000},
    ):
        spread_client.get_spread = AsyncMock(return_value=bad_spread)
        gate = RiskGate(settings={"paper_trading": {"enabled": is_paper}}, mt5_client=spread_client)
        ok, _ = await gate._check_max_spread(MagicMock(), "EURUSD", is_paper=is_paper)
        assert ok is False, f"Expected corrupt spread {bad_spread!r} to fail closed (is_paper={is_paper})"


@pytest.mark.asyncio
async def test_check_max_spread_preserves_offline_paper_mode_without_feed() -> None:
    gate_no_client = RiskGate(settings={"paper_trading": {"enabled": True}}, mt5_client=None)
    ok_none, reason_none = await gate_no_client._check_max_spread(MagicMock(), "EURUSD", is_paper=True)
    assert ok_none is True
    assert reason_none == "no_client_spread_skipped"

    stub_empty = MagicMock()
    stub_empty.is_connected = AsyncMock(return_value=True)
    stub_empty.get_spread = AsyncMock(return_value={})
    gate_empty = RiskGate(settings={"paper_trading": {"enabled": True}}, mt5_client=stub_empty)
    ok_empty, reason_empty = await gate_empty._check_max_spread(MagicMock(), "EURUSD", is_paper=True)
    assert ok_empty is True
    assert reason_empty == "spread_data_unavailable_paper_skipped"


# ---------------------------------------------------------------------------
# 3. market_checks.py: Future VIX/Calendar Timestamp & NaN/<=0 VIX Rejects
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("is_paper", [False, True])
async def test_market_checks_reject_future_timestamps_and_corrupt_vix_both_modes(is_paper: bool) -> None:
    now = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
    gate = RiskGate(settings={"paper_trading": {"enabled": is_paper}})

    # Future VIX timestamp (>60s future skew)
    for bad_vix in (
        {"close": 18.0, "date": now + timedelta(days=2)},
        {"close": 18.0, "date": now + timedelta(seconds=120)},
        {"close": float("nan"), "date": now - timedelta(hours=1)},
        {"close": float("inf"), "date": now - timedelta(hours=1)},
        {"close": 0.0, "date": now - timedelta(hours=1)},
        {"close": -5.0, "date": now - timedelta(hours=1)},
        {"close": True, "date": now - timedelta(hours=1)},
        {"close": 18.0, "date": None},
    ):
        repo = AsyncMock()
        repo.get_latest_vix_record.return_value = bad_vix
        gate._data_provider = repo
        ok, _ = await gate._check_vix_threshold(MagicMock(), as_of=now)
        assert ok is False, f"Expected bad VIX {bad_vix!r} to fail closed (is_paper={is_paper})"

    # Future economic calendar fetch (>60s future skew)
    cal_repo = AsyncMock()
    cal_repo.get_economic_calendar_status.return_value = {
        "latest_calendar_fetch": now + timedelta(minutes=5),
        "total_events": 10,
        "has_future_coverage": True,
        "blacklisted_terms": [],
        "blacklist_events": [],
        "upcoming_high_impact": None,
    }
    gate._data_provider = cal_repo
    ok_cal, _ = await gate._check_news_window(MagicMock(), "EURUSD", as_of=now, is_paper=is_paper)
    assert ok_cal is False


@pytest.mark.asyncio
async def test_market_checks_allow_tiny_clock_jitter_and_paper_missing_vix() -> None:
    now = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
    gate_paper = RiskGate(settings={"paper_trading": {"enabled": True}})

    # Missing VIX row in paper mode uses defensive default (25 < 30 -> True)
    repo_none = AsyncMock()
    repo_none.get_latest_vix_record.return_value = None
    gate_paper._data_provider = repo_none
    ok_missing, reason_missing = await gate_paper._check_vix_threshold(MagicMock(), as_of=now)
    assert ok_missing is True
    assert "Defensive Fail-Safe" in reason_missing

    # Sub-60s clock jitter (e.g. +15s) still accepted when data is otherwise valid
    repo_jitter = AsyncMock()
    repo_jitter.get_latest_vix_record.return_value = {"close": 16.0, "date": now + timedelta(seconds=15)}
    repo_jitter.get_economic_calendar_status.return_value = {
        "latest_calendar_fetch": now + timedelta(seconds=15),
        "total_events": 10,
        "has_future_coverage": True,
        "blacklisted_terms": [],
        "blacklist_events": [],
        "upcoming_high_impact": None,
    }
    gate_paper._data_provider = repo_jitter
    assert (await gate_paper._check_vix_threshold(MagicMock(), as_of=now))[0] is True
    assert (await gate_paper._check_news_window(MagicMock(), "EURUSD", as_of=now, is_paper=True))[0] is True


# ---------------------------------------------------------------------------
# 4. portfolio_sizing_helpers.py: Bool, InvalidOperation, Missing Spec
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_portfolio_sizing_helpers_fail_closed_on_bool_invalid_decimal_and_missing_spec() -> None:
    async def _valid_spec(_sym: str) -> InstrumentSpec:
        return _eurusd_spec()

    async def _none_spec(_sym: str) -> None:
        return None

    async def _nan_spec(_sym: str) -> InstrumentSpec:
        return InstrumentSpec("EURUSD", float("nan"), 10.0, 100_000.0)

    # Bool entry / sl / volume must fail closed (never InvalidOperation)
    for bad_pos in (
        {"symbol": "EURUSD", "entry_price": True, "sl": 1.09, "volume": 0.1},
        {"symbol": "EURUSD", "entry_price": 1.10, "sl": True, "volume": 0.1},
        {"symbol": "EURUSD", "entry_price": 1.10, "sl": 1.09, "volume": True},
        {"symbol": "EURUSD", "entry_price": 1.10, "sl": "not-a-num", "volume": 0.1},
        {"symbol": "EURUSD", "entry_price": Decimal("sNaN"), "sl": 1.09, "volume": 0.1},
        {"symbol": "EURUSD", "entry_price": 1e308, "sl": 1.0, "volume": 1e100},
    ):
        ok, heat, _ = await compute_open_position_heat_usd(
            bad_pos, eff_equity=10000.0, default_risk_pct=1.5, spec_resolver=_valid_spec
        )
        assert ok is False, f"Expected fail-closed for {bad_pos!r}"
        assert heat == 0.0

    # Missing or corrupt spec must fail closed (NEVER return optimistic True with bogus estimated heat)
    valid_pos = {"symbol": "UNKNOWN_PAIR", "direction": "buy", "entry_price": 1.10, "sl": 1.05, "volume": 50.0}
    ok_none, heat_none, _ = await compute_open_position_heat_usd(
        valid_pos, eff_equity=10000.0, default_risk_pct=1.5, spec_resolver=_none_spec
    )
    assert ok_none is False
    assert heat_none == 0.0

    ok_nan, heat_nan, _ = await compute_open_position_heat_usd(
        valid_pos, eff_equity=10000.0, default_risk_pct=1.5, spec_resolver=_nan_spec
    )
    assert ok_nan is False
    assert heat_nan == 0.0

    # Bool & zero/NaN guards on helper functions
    assert resolve_effective_equity(True, False, 10000.0) == 0.0
    assert resolve_effective_equity(None, True, True) == 0.0
    assert finite_pos_float(True) is None
    assert finite_pos_float(Decimal("sNaN")) is None
    assert (
        compute_risk_unit_from_open_position(
            "EURUSD", {"risk_pct": 1.0}, base_risk_pct=0.0, max_lot=1.0, eff_eq=10000.0
        )
        is None
    )
    assert (
        compute_risk_unit_from_open_position(
            "EURUSD", {"risk_pct": True}, base_risk_pct=True, max_lot=1.0, eff_eq=10000.0
        )
        is None
    )


# ---------------------------------------------------------------------------
# 5. Hypothesis Fuzzing WITH allow_nan=True, allow_infinity=True & bools
# ---------------------------------------------------------------------------
_WILD_NUMS = st.one_of(
    st.floats(allow_nan=True, allow_infinity=True),
    st.booleans(),
    st.integers(min_value=-(10**9), max_value=10**9),
)


@h_settings(max_examples=120, deadline=None)
@given(
    equity=_WILD_NUMS,
    entry=_WILD_NUMS,
    sl=_WILD_NUMS,
    tp=st.one_of(st.none(), _WILD_NUMS),
    risk_pct=_WILD_NUMS,
    live_margin=_WILD_NUMS,
    mt5_margin=st.one_of(st.none(), _WILD_NUMS),
    min_margin_pct=_WILD_NUMS,
    is_paper=st.booleans(),
)
def test_hypothesis_sizing_core_nan_inf_bool_fail_closed(
    equity, entry, sl, tp, risk_pct, live_margin, mt5_margin, min_margin_pct, is_paper: bool
) -> None:
    sizer = PositionSizer(
        {
            "paper_trading": {"enabled": is_paper, "initial_balance": 10000.0},
            "trading": {
                "paper_trading": {"enabled": is_paper},
                "risk": {"risk_percent_per_trade": 1.0, "min_rr_ratio": 1.5, "min_margin_level_pct": min_margin_pct},
            },
        }
    )
    res = calculate_core_sizing(
        sizer,
        SizingResult,
        symbol="EURUSD",
        direction="buy",
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        account_equity=equity,
        risk_pct=risk_pct,
        spec=_eurusd_spec(),
        live_used_margin=live_margin,
        mt5_margin_usd=mt5_margin,
        emit_log=False,
    )

    def _bad_pos(v: object) -> bool:
        return isinstance(v, bool) or not math.isfinite(float(v)) or float(v) <= 0.0

    def _bad_nonneg(v: object) -> bool:
        return isinstance(v, bool) or not math.isfinite(float(v)) or float(v) < 0.0

    if (
        _bad_pos(equity)
        or _bad_pos(entry)
        or _bad_pos(sl)
        or _bad_pos(risk_pct)
        or (tp is not None and _bad_pos(tp))
        or _bad_nonneg(live_margin)
        or (mt5_margin is not None and _bad_nonneg(mt5_margin))
        or _bad_nonneg(min_margin_pct)
    ):
        assert res.is_valid is False
        assert res.recommended_lots == 0.0
    elif res.is_valid:
        assert math.isfinite(res.recommended_lots)
        assert res.recommended_lots >= 0.01


@h_settings(max_examples=80, deadline=None)
@given(
    bid=_WILD_NUMS,
    ask=_WILD_NUMS,
    spread_pts=_WILD_NUMS,
    is_paper=st.booleans(),
)
@pytest.mark.asyncio
async def test_hypothesis_spread_nan_inf_crossed_fail_closed(bid, ask, spread_pts, is_paper: bool) -> None:
    tick_client = MagicMock()
    tick_client.is_connected = AsyncMock(return_value=True)
    del tick_client.get_spread
    tick_client.get_tick = AsyncMock(return_value={"bid": bid, "ask": ask})
    gate_tick = RiskGate(settings={"paper_trading": {"enabled": is_paper}}, mt5_client=tick_client)
    ok_tick, _ = await gate_tick._check_max_spread(MagicMock(), "EURUSD", is_paper=is_paper)

    bad_bid = isinstance(bid, bool) or not math.isfinite(float(bid)) or float(bid) <= 0.0
    bad_ask = isinstance(ask, bool) or not math.isfinite(float(ask)) or float(ask) <= 0.0
    if bad_bid or bad_ask or float(ask) < float(bid):
        assert ok_tick is False

    sp_client = MagicMock()
    sp_client.is_connected = AsyncMock(return_value=True)
    sp_client.get_spread = AsyncMock(return_value={"spread_points": spread_pts})
    gate_sp = RiskGate(settings={"paper_trading": {"enabled": is_paper}}, mt5_client=sp_client)
    ok_sp, _ = await gate_sp._check_max_spread(MagicMock(), "EURUSD", is_paper=is_paper)
    if isinstance(spread_pts, bool) or not math.isfinite(float(spread_pts)) or float(spread_pts) < 0.0:
        assert ok_sp is False


@h_settings(max_examples=80, deadline=None)
@given(
    vix_close=_WILD_NUMS,
    vix_skew_secs=st.floats(min_value=-1_000_000.0, max_value=1_000_000.0, allow_nan=False, allow_infinity=False),
    cal_skew_secs=st.floats(min_value=-1_000_000.0, max_value=1_000_000.0, allow_nan=False, allow_infinity=False),
    is_paper=st.booleans(),
)
@pytest.mark.asyncio
async def test_hypothesis_market_checks_nan_inf_future_ts(
    vix_close, vix_skew_secs: float, cal_skew_secs: float, is_paper: bool
) -> None:
    now = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
    gate = RiskGate(settings={"paper_trading": {"enabled": is_paper}})
    repo = AsyncMock()
    repo.get_latest_vix_record.return_value = {
        "close": vix_close,
        "date": now + timedelta(seconds=vix_skew_secs),
    }
    repo.get_economic_calendar_status.return_value = {
        "latest_calendar_fetch": now + timedelta(seconds=cal_skew_secs),
        "total_events": 10,
        "has_future_coverage": True,
        "blacklisted_terms": [],
        "blacklist_events": [],
        "upcoming_high_impact": None,
    }
    gate._data_provider = repo

    ok_vix, _ = await gate._check_vix_threshold(MagicMock(), as_of=now)
    if isinstance(vix_close, bool) or not math.isfinite(float(vix_close)) or float(vix_close) <= 0.0:
        assert ok_vix is False
    elif vix_skew_secs > 60.0:
        assert ok_vix is False

    ok_cal, _ = await gate._check_news_window(MagicMock(), "EURUSD", as_of=now, is_paper=is_paper)
    if cal_skew_secs > 60.0:
        assert ok_cal is False


@h_settings(max_examples=80, deadline=None)
@given(
    entry=_WILD_NUMS,
    sl=_WILD_NUMS,
    vol=_WILD_NUMS,
    pip_size=_WILD_NUMS,
    pip_val=_WILD_NUMS,
    eff_eq=_WILD_NUMS,
)
@pytest.mark.asyncio
async def test_hypothesis_portfolio_heat_nan_inf_bool(entry, sl, vol, pip_size, pip_val, eff_eq) -> None:
    async def _spec(_sym: str) -> InstrumentSpec:
        return InstrumentSpec("EURUSD", pip_size, pip_val, 100_000.0)

    pos = {"symbol": "EURUSD", "direction": "buy", "entry_price": entry, "sl": sl, "volume": vol}
    ok, heat, _ = await compute_open_position_heat_usd(
        pos, eff_equity=eff_eq, default_risk_pct=1.5, spec_resolver=_spec
    )
    assert isinstance(ok, bool)
    assert math.isfinite(heat)
    if any(isinstance(v, bool) or not math.isfinite(float(v)) or float(v) <= 0.0 for v in (entry, sl, vol)):
        assert ok is False
        assert heat == 0.0
    elif not (float(sl) >= float(entry)) and any(
        isinstance(v, bool) or not math.isfinite(float(v)) or float(v) <= 0.0 for v in (pip_size, pip_val)
    ):
        assert ok is False
        assert heat == 0.0


from hypothesis.stateful import RuleBasedStateMachine, invariant, rule, run_state_machine_as_test


class PositionSizerAndRiskGateStateMachine(RuleBasedStateMachine):
    """Stateful property verification of PositionSizer & RiskGate invariants across mode/parameter transitions."""

    def __init__(self) -> None:
        super().__init__()
        self.is_paper: bool = True
        self.sizer = PositionSizer(
            {
                "trading": {
                    "paper_trading": {"enabled": True},
                    "risk": {"risk_percent_per_trade": 1.0, "min_rr_ratio": 1.5},
                }
            }
        )
        self.gate = RiskGate(self.sizer.settings)
        self.last_valid_res: SizingResult | None = None

    @rule(is_paper=st.booleans(), risk_pct=st.sampled_from([0.5, 1.0, 2.0]), min_rr=st.sampled_from([1.0, 1.5, 2.5]))
    def reconfigure_mode_and_bounds(self, is_paper: bool, risk_pct: float, min_rr: float) -> None:
        self.is_paper = is_paper
        cfg = {
            "trading": {
                "paper_trading": {"enabled": is_paper},
                "risk": {"risk_percent_per_trade": risk_pct, "min_rr_ratio": min_rr, "max_lot_size": 50.0},
            }
        }
        self.sizer.update_settings(cfg)
        self.gate.settings = cfg
        self.gate.update_parameters({"risk_percent_per_trade": risk_pct})

    @rule(
        entry=st.floats(min_value=1.05, max_value=1.25, allow_nan=False, allow_infinity=False),
        sl_offset=st.floats(min_value=0.001, max_value=0.02, allow_nan=False, allow_infinity=False),
        rr_mult=st.floats(min_value=0.2, max_value=4.0, allow_nan=False, allow_infinity=False),
        equity=st.floats(min_value=500.0, max_value=100_000.0, allow_nan=False, allow_infinity=False),
        direction=st.sampled_from(["buy", "sell"]),
    )
    def size_valid_or_low_rr_trade(
        self, entry: float, sl_offset: float, rr_mult: float, equity: float, direction: str
    ) -> None:
        sl = entry - sl_offset if direction == "buy" else entry + sl_offset
        tp = entry + sl_offset * rr_mult if direction == "buy" else entry - sl_offset * rr_mult
        res = self.sizer.calculate("EURUSD", direction, entry, sl, tp, equity)
        if res.is_valid:
            assert res.recommended_lots >= 0.01
            assert math.isfinite(res.recommended_lots)
            assert res.rr_ratio is not None and (res.rr_ratio + 1e-4) >= self.sizer.min_rr
            self.last_valid_res = res
        else:
            assert res.recommended_lots == 0.0

    @rule(
        bad_equity=st.one_of(
            st.just(float("nan")), st.just(float("inf")), st.just(-100.0), st.just(0.0), st.just(True)
        ),
        bad_entry=st.one_of(st.just(float("nan")), st.just(float("-inf")), st.just(0.0), st.just(True)),
    )
    def size_adversarial_inputs(self, bad_equity, bad_entry) -> None:
        res_eq = self.sizer.calculate("EURUSD", "buy", 1.1000, 1.0950, 1.1100, bad_equity)
        assert res_eq.is_valid is False
        assert res_eq.recommended_lots == 0.0
        res_ep = self.sizer.calculate("EURUSD", "buy", bad_entry, 1.0950, 1.1100, 10000.0)
        assert res_ep.is_valid is False
        assert res_ep.recommended_lots == 0.0

    @rule(
        close_lots=st.one_of(
            st.floats(min_value=-5.0, max_value=10.0, allow_nan=False, allow_infinity=False),
            st.just(float("nan")),
            st.just(float("inf")),
            st.just(float("-inf")),
            st.just(True),
        ),
        open_vol=st.floats(min_value=0.01, max_value=5.0, allow_nan=False, allow_infinity=False),
    )
    def verify_bounded_exit_gate(self, close_lots, open_vol: float) -> None:
        verdict = self.gate.evaluate_exit(
            "EURUSD", float("nan") if isinstance(close_lots, bool) else close_lots, open_vol
        )
        if isinstance(close_lots, bool) or not math.isfinite(float(close_lots)) or float(close_lots) <= 0.0:
            assert verdict.approved is False
        elif float(close_lots) > open_vol + 1e-8:
            assert verdict.approved is False
        else:
            assert verdict.approved is True

    @invariant()
    def gate_and_sizer_invariants_hold(self) -> None:
        assert math.isfinite(self.sizer.risk_percent) and self.sizer.risk_percent > 0.0
        assert self.gate._resolve_is_paper(None) is self.is_paper
        if self.last_valid_res is not None:
            assert self.last_valid_res.is_valid is True
            assert self.last_valid_res.recommended_lots > 0.0


def test_position_sizer_and_risk_gate_state_machine() -> None:
    assert issubclass(PositionSizerAndRiskGateStateMachine, RuleBasedStateMachine)
    run_state_machine_as_test(
        PositionSizerAndRiskGateStateMachine,
        settings=h_settings(max_examples=25, stateful_step_count=12, deadline=None),
    )
