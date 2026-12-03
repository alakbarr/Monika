"""Property-based Hypothesis and throughput invariant tests for reconciliation position math."""

from __future__ import annotations

import math
import time
from types import SimpleNamespace

from hypothesis import given, settings, strategies as st

from monika.domain.risk.position_math import (
    compute_paper_position_pnl_usd,
    map_mt5_deal_reason,
    summarize_mt5_close_deals,
)


_EXTREME_FLOATS = st.one_of(
    st.none(),
    st.booleans(),
    st.text(max_size=6),
    st.floats(allow_nan=True, allow_infinity=True),
    st.floats(min_value=-1e9, max_value=1e9, allow_nan=False, allow_infinity=False),
)


@given(code=st.one_of(st.none(), st.booleans(), st.integers(min_value=-10, max_value=20), st.text(max_size=12)))
@settings(max_examples=80, deadline=None)
def test_map_mt5_deal_reason_never_raises_and_maps_canonically(code: object) -> None:
    res = map_mt5_deal_reason(code)
    assert isinstance(res, str)
    assert res
    if code == 4 and not isinstance(code, bool):
        assert res == "sl_hit"
    elif code == 5 and not isinstance(code, bool):
        assert res == "tp_hit"
    elif code == 3 and not isinstance(code, bool):
        assert res == "ea_close"


@given(
    profits=st.lists(_EXTREME_FLOATS, max_size=5),
    prices=st.lists(_EXTREME_FLOATS, max_size=5),
    reasons=st.lists(st.one_of(st.none(), st.integers(min_value=0, max_value=10)), max_size=5),
)
@settings(max_examples=100, deadline=None)
def test_summarize_mt5_close_deals_fail_closed_on_extremes(
    profits: list[object],
    prices: list[object],
    reasons: list[object],
) -> None:
    deals = [
        SimpleNamespace(profit=p, price=px, reason=rsn) for p, px, rsn in zip(profits, prices, reasons, strict=False)
    ]
    total_profit, exit_px, reason_code = summarize_mt5_close_deals(deals)
    if total_profit is not None:
        assert math.isfinite(total_profit)
    if exit_px is not None:
        assert math.isfinite(exit_px) and exit_px > 0.0
    assert reason_code is None or isinstance(reason_code, int)


@given(
    direction=st.sampled_from(["buy", "sell", "invalid", ""]),
    entry=_EXTREME_FLOATS,
    exit_px=_EXTREME_FLOATS,
    volume=_EXTREME_FLOATS,
    pip_size=_EXTREME_FLOATS,
    pip_val=_EXTREME_FLOATS,
    pnl_pct=_EXTREME_FLOATS,
    init_bal=_EXTREME_FLOATS,
)
@settings(max_examples=150, deadline=None)
def test_compute_paper_position_pnl_usd_fail_closed_on_nan_inf_and_invalid(
    direction: str,
    entry: object,
    exit_px: object,
    volume: object,
    pip_size: object,
    pip_val: object,
    pnl_pct: object,
    init_bal: object,
) -> None:
    res = compute_paper_position_pnl_usd(
        direction=direction,
        entry_price=entry,
        exit_price=exit_px,
        volume=volume,
        pip_size=pip_size,
        pip_value_per_lot=pip_val,
        pnl_pct=pnl_pct,
        initial_balance=init_bal,
    )
    if res is not None:
        assert math.isfinite(res)


def test_position_math_reconciliation_specifics_and_throughput() -> None:
    buy_pnl = compute_paper_position_pnl_usd(
        direction="BUY",
        entry_price=1.1000,
        exit_price=1.1050,
        volume=0.20,
        pip_size=0.0001,
        pip_value_per_lot=10.0,
    )
    assert buy_pnl == 100.0
    sell_pnl = compute_paper_position_pnl_usd(
        direction="SELL",
        entry_price=1.2050,
        exit_price=1.2000,
        volume=0.10,
        pip_size=0.0001,
        pip_value_per_lot=10.0,
    )
    assert sell_pnl == 50.0
    pct_pnl = compute_paper_position_pnl_usd(
        direction="BUY",
        entry_price=100.0,
        exit_price=101.0,
        volume=1.0,
        pip_size=None,
        pip_value_per_lot=None,
        pnl_pct=1.25,
        initial_balance=10000.0,
    )
    assert pct_pnl == 125.0
    assert (
        compute_paper_position_pnl_usd(
            direction="HOLD",
            entry_price=1.1,
            exit_price=1.2,
            volume=0.1,
            pip_size=0.0001,
            pip_value_per_lot=10.0,
        )
        is None
    )
    assert (
        compute_paper_position_pnl_usd(
            direction="BUY",
            entry_price=0.0,
            exit_price=1.2,
            volume=0.1,
            pip_size=0.0001,
            pip_value_per_lot=10.0,
        )
        is None
    )
    assert map_mt5_deal_reason("tp_hit") == "tp_hit"
    assert map_mt5_deal_reason("") == "broker_close"
    assert summarize_mt5_close_deals([]) == (None, None, None)

    t0 = time.perf_counter()
    for _ in range(100_000):
        compute_paper_position_pnl_usd(
            direction="BUY",
            entry_price=1.1000,
            exit_price=1.1020,
            volume=0.10,
            pip_size=0.0001,
            pip_value_per_lot=10.0,
        )
    elapsed = time.perf_counter() - t0
    assert elapsed < 15.0, f"Throughput regression: {elapsed:.2f}s for 100k evals"
