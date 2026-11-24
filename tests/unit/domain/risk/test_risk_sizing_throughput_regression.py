"""Phase 7B throughput, latency, memory, and handle-leak regression tests for PositionSizer & RiskGate."""

from __future__ import annotations

import gc
import logging
import math
import random
import time

import psutil
import pytest
from hypothesis import given, settings as h_settings, strategies as st

from monika.domain.risk.position_sizing import PositionSizer
from monika.domain.risk.risk_gate import RiskGate

_THROUGHPUT_SETTINGS: dict = {
    "trading": {
        "risk": {
            "risk_percent_per_trade": 1.0,
            "max_lot_size": 10.0,
            "min_rr_ratio": 2.0,
            "vix_risk_adjustment": False,
        }
    }
}


@pytest.fixture(autouse=True, scope="module")
def _quiet_throughput_loggers():
    """Keep per-sample rejection logs silent during 100k stress sweeps."""
    names = ("TradingAgent.PositionSizing", "monika.domain", "monika.domain.risk")
    prev = [(logging.getLogger(n), logging.getLogger(n).level) for n in names]
    for lg, _ in prev:
        lg.setLevel(logging.CRITICAL)
    try:
        yield
    finally:
        for lg, level in prev:
            lg.setLevel(level)


def _count_open_handles() -> int:
    proc = psutil.Process()
    if hasattr(proc, "num_fds"):
        return int(proc.num_fds())
    return int(proc.num_handles())


@pytest.mark.asyncio
async def test_100k_position_sizer_and_risk_gate_throughput_and_resource_bounds() -> None:
    """Prove 100,000 PositionSizer + RiskGate property evaluations complete <15s with zero leaks."""
    sizer = PositionSizer(_THROUGHPUT_SETTINGS)
    gate = RiskGate(_THROUGHPUT_SETTINGS)
    rng = random.Random(20261125)

    steps = (0.001, 0.005, 0.01, 0.05, 0.1, 0.5, 1.0)
    symbols = ("XAUUSD", "EURUSD", "USDJPY", "BTCUSD")
    specials = (float("nan"), float("inf"), float("-inf"), 0.0, -1.0, -1e-9, 1e-12)

    gc.collect()
    proc = psutil.Process()
    handles_before = _count_open_handles()
    rss_before = int(proc.memory_info().rss)
    t0 = time.perf_counter()

    # 1. 90,000 deterministic PositionSizer._round_lots evaluations (valid + edge + adversarial)
    valid_rounded = 0
    for i in range(90_000):
        step = steps[i % len(steps)]
        if i % 15 == 0:
            raw = specials[i % len(specials)]
        else:
            raw = rng.uniform(0.0001, 500.0)
        rounded = sizer._round_lots(raw, step)
        assert math.isfinite(rounded)
        assert rounded >= 0.0
        if not math.isfinite(raw) or raw <= 0.0:
            assert rounded == 0.0
        else:
            # Never round UP above raw volume
            assert rounded <= raw + 1e-9
            valid_rounded += 1

    # 2. 10,000 full PositionSizer.calculate + RiskGate check evaluations (100,000 total)
    valid_orders = 0
    rejected_orders = 0
    for i in range(10_000):
        symbol = symbols[i % len(symbols)]
        direction = "buy" if (i & 1) == 0 else "sell"
        entry = (
            2500.0
            if symbol == "XAUUSD"
            else (1.10 if symbol == "EURUSD" else (150.0 if symbol == "USDJPY" else 65000.0))
        )
        sl_delta = entry * rng.uniform(0.001, 0.005)
        rr = rng.uniform(2.1, 5.0)
        equity = rng.uniform(5_000.0, 250_000.0)

        adversarial_mode = i % 10
        if adversarial_mode == 0:
            # Non-finite / non-positive equity must fail closed
            equity = specials[i % len(specials)]
            sl = entry - sl_delta if direction == "buy" else entry + sl_delta
            tp = entry + sl_delta * rr if direction == "buy" else entry - sl_delta * rr
        elif adversarial_mode == 1:
            # Inverted stop-loss geometry must fail closed
            sl = entry + sl_delta if direction == "buy" else entry - sl_delta
            tp = entry + sl_delta * rr if direction == "buy" else entry - sl_delta * rr
        elif adversarial_mode == 2:
            # Insufficient RR must fail closed
            sl = entry - sl_delta if direction == "buy" else entry + sl_delta
            tp = entry + sl_delta * 0.5 if direction == "buy" else entry - sl_delta * 0.5
        else:
            sl = entry - sl_delta if direction == "buy" else entry + sl_delta
            tp = entry + sl_delta * rr if direction == "buy" else entry - sl_delta * rr

        sizing = sizer.calculate(
            symbol=symbol,
            direction=direction,
            entry_price=entry,
            stop_loss=sl,
            take_profit=tp,
            account_equity=equity,
        )
        ok_valid, _ = await gate._check_sizing_valid(sizing)
        ok_lot, _ = await gate._check_lot_size(sizing)
        ok_rr, _ = await gate._check_min_rr_ratio(sizing)

        if adversarial_mode in (0, 1, 2):
            assert not (ok_valid and ok_lot and ok_rr)
            rejected_orders += 1
        elif sizing.is_valid:
            assert ok_valid and ok_lot and ok_rr
            assert 0.0 < sizing.recommended_lots <= 10.0
            assert sizing.risk_amount_usd <= equity + 1e-6
            valid_orders += 1
        else:
            assert not ok_valid
            rejected_orders += 1

    elapsed = time.perf_counter() - t0
    gc.collect()
    rss_after = int(proc.memory_info().rss)
    handles_after = _count_open_handles()
    rss_delta_bytes = max(0, rss_after - rss_before)

    assert valid_rounded > 80_000
    assert valid_orders > 2_000
    assert rejected_orders >= 3_000
    assert valid_orders + rejected_orders == 10_000
    assert elapsed < 15.0, f"100k risk/sizing sweep exceeded 15.0s budget: {elapsed:.2f}s"
    assert handles_after - handles_before <= 4, f"Handle/FD leak detected: {handles_before} -> {handles_after}"
    assert rss_delta_bytes < 32 * 1024 * 1024, f"RSS growth exceeded 32 MiB: {rss_delta_bytes} bytes"


@h_settings(max_examples=300, deadline=None)
@given(
    direction=st.sampled_from(["buy", "sell", "invalid"]),
    equity=st.floats(allow_nan=True, allow_infinity=True),
    entry=st.floats(allow_nan=True, allow_infinity=True),
    sl=st.floats(allow_nan=True, allow_infinity=True),
    tp=st.floats(allow_nan=True, allow_infinity=True),
)
def test_hypothesis_adversarial_sizing_never_crashes_and_fails_closed(
    direction: str,
    equity: float,
    entry: float,
    sl: float,
    tp: float,
) -> None:
    """Arbitrary floats (including NaN/Inf/subnormals/extremes) never bypass fail-closed bounds."""
    sizer = PositionSizer(_THROUGHPUT_SETTINGS)
    res = sizer.calculate(
        symbol="XAUUSD",
        direction=direction,
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        account_equity=equity,
    )
    bad_inputs = (
        direction not in ("buy", "sell")
        or not all(math.isfinite(x) for x in (equity, entry, sl, tp))
        or equity <= 0.0
        or entry <= 0.0
        or sl <= 0.0
        or tp <= 0.0
        or (direction == "buy" and (sl >= entry or tp <= entry))
        or (direction == "sell" and (sl <= entry or tp >= entry))
    )
    if bad_inputs:
        assert not res.is_valid
        assert res.recommended_lots == 0.0
    elif res.is_valid:
        assert math.isfinite(res.recommended_lots)
        assert 0.0 < res.recommended_lots <= 10.0
        assert res.rr_ratio is not None and res.rr_ratio >= 2.0 - 1e-4
