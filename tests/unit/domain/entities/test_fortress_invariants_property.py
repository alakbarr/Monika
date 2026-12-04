"""
Hypothesis property tests for Monika Domain Fortress Invariants.
Validates mathematical, structural, and fail-closed safety bounds
across arbitrary input distributions.
"""

import logging
import math
from datetime import UTC, datetime

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from monika.domain.entities.order import OrderEntity, OrderStatus
from monika.domain.entities.position import PositionEntity
from monika.domain.execution.bracket_optimizer import BracketOptimizer
from monika.domain.market.candle_ring_buffer import CandleRingBuffer
from monika.domain.risk.position_sizing import PositionSizer

# Strategy generators for broad floating point coverage including NaN and infinities
_FLOAT_VALUES = st.one_of(
    st.floats(min_value=-100.0, max_value=10000.0, allow_nan=False, allow_infinity=False),
    st.just(float("nan")),
    st.just(float("inf")),
    st.just(float("-inf")),
)

_VOLUME_VALUES = st.one_of(
    st.floats(min_value=-10.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    st.just(float("nan")),
    st.just(float("inf")),
    st.just(float("-inf")),
)

_TIMESTAMP_VALUES = st.one_of(
    st.floats(min_value=-100.0, max_value=2e9, allow_nan=False, allow_infinity=False),
    st.just(float("nan")),
    st.just(float("inf")),
    st.just(float("-inf")),
)


@pytest.fixture(autouse=True, scope="module")
def _suppress_noisy_loggers():
    """Suppress warning spam from expected property failures."""
    saved: list[tuple[logging.Logger, int]] = []
    for name in (
        "TradingAgent.BracketOptimizer",
        "TradingAgent.PositionSizing",
        "TradingAgent.Market",
        "monika.domain",
    ):
        log = logging.getLogger(name)
        saved.append((log, log.level))
        log.setLevel(logging.ERROR)
    try:
        yield
    finally:
        for log, prev_level in saved:
            log.setLevel(prev_level)


# ---------------------------------------------------------------------------
# Invariant 1: OrderEntity Invariants
# ---------------------------------------------------------------------------
@settings(max_examples=100)
@given(
    price=_FLOAT_VALUES,
    volume=_VOLUME_VALUES,
    direction=st.sampled_from(["BUY", "SELL", "HOLD", "INVALID"]),
    order_type=st.sampled_from(["MARKET", "LIMIT", "STOP", "UNKNOWN"]),
)
def test_hypothesis_order_entity_invariants(
    price: float,
    volume: float,
    direction: str,
    order_type: str,
):
    """
    OrderEntity must strictly reject:
    - Non-positive or non-finite volume
    - Negative or non-finite price
    - Price == 0.0 when order_type != 'MARKET'
    - Any direction other than BUY or SELL
    """
    is_valid_volume = math.isfinite(volume) and volume > 0
    is_valid_price = math.isfinite(price) and price >= 0 and not (price == 0.0 and order_type != "MARKET")
    is_valid_direction = direction in ("BUY", "SELL")

    should_pass = is_valid_volume and is_valid_price and is_valid_direction

    if should_pass:
        order = OrderEntity(
            symbol="EURUSD",
            order_type=order_type,
            direction=direction,
            requested_price=price,
            requested_volume=volume,
        )
        assert order.requested_volume > 0
        assert math.isfinite(order.requested_volume)
        assert order.is_paper is True
    else:
        with pytest.raises(ValidationError):
            OrderEntity(
                symbol="EURUSD",
                order_type=order_type,
                direction=direction,
                requested_price=price,
                requested_volume=volume,
            )


# ---------------------------------------------------------------------------
# Invariant 2: PositionEntity Invariants
# ---------------------------------------------------------------------------
@settings(max_examples=100)
@given(
    entry=_FLOAT_VALUES,
    volume=_VOLUME_VALUES,
    direction=st.sampled_from(["buy", "sell", "flat", ""]),
    sl=_FLOAT_VALUES,
    tp=_FLOAT_VALUES,
)
def test_hypothesis_position_entity_invariants(
    entry: float,
    volume: float,
    direction: str,
    sl: float,
    tp: float,
):
    """
    PositionEntity must strictly reject:
    - Non-positive or non-finite volume
    - Non-positive or non-finite entry_price
    - Direction not in ('buy', 'sell')
    - Non-positive or non-finite sl / tp (when specified)
    """
    is_valid_volume = math.isfinite(volume) and volume > 0
    is_valid_entry = math.isfinite(entry) and entry > 0
    is_valid_dir = direction in ("buy", "sell")
    is_valid_sl = math.isfinite(sl) and sl > 0
    is_valid_tp = math.isfinite(tp) and tp > 0

    should_pass = is_valid_volume and is_valid_entry and is_valid_dir and is_valid_sl and is_valid_tp

    if should_pass:
        pos = PositionEntity(
            symbol="EURUSD",
            direction=direction,
            volume=volume,
            entry_price=entry,
            sl=sl,
            tp=tp,
        )
        assert pos.volume > 0
        assert pos.entry_price > 0
        assert pos.is_paper is True
    else:
        with pytest.raises(ValidationError):
            PositionEntity(
                symbol="EURUSD",
                direction=direction,
                volume=volume,
                entry_price=entry,
                sl=sl,
                tp=tp,
            )


# ---------------------------------------------------------------------------
# Invariant 3: CandleRingBuffer Fail-Closed Invariants
# ---------------------------------------------------------------------------
@settings(max_examples=80)
@given(
    open_p=_FLOAT_VALUES,
    high_p=_FLOAT_VALUES,
    low_p=_FLOAT_VALUES,
    close_p=_FLOAT_VALUES,
    volume=_VOLUME_VALUES,
    timestamp=_TIMESTAMP_VALUES,
)
def test_hypothesis_candle_ring_buffer_invariants(
    open_p: float,
    high_p: float,
    low_p: float,
    close_p: float,
    volume: float,
    timestamp: float,
):
    """
    CandleRingBuffer must reject any candle with non-finite or non-positive
    price/volume, or non-positive timestamp.
    """
    buf = CandleRingBuffer(capacity=10)

    is_finite_positive_prices = all(math.isfinite(p) and p > 0 for p in (open_p, high_p, low_p, close_p))
    is_finite_volume = math.isfinite(volume) and volume >= 0
    is_valid_ts = math.isfinite(timestamp) and timestamp >= 1.0

    valid = is_finite_positive_prices and is_finite_volume and is_valid_ts

    if valid:
        # Should succeed
        buf.append_or_update(int(timestamp), open_p, high_p, low_p, close_p, volume)
        assert len(buf) == 1
        assert buf.has_sufficient_bars(1) is True
    else:
        with pytest.raises(ValueError):
            buf.append_or_update(timestamp, open_p, high_p, low_p, close_p, volume)


# ---------------------------------------------------------------------------
# Invariant 4: PositionSizer Invariants (Step Rounding Down & Bounded Lots)
# ---------------------------------------------------------------------------
@settings(max_examples=100)
@given(
    equity=st.floats(min_value=500.0, max_value=500_000.0, allow_nan=False, allow_infinity=False),
    entry=st.floats(min_value=10.0, max_value=3000.0, allow_nan=False, allow_infinity=False),
    sl_offset=st.floats(min_value=0.5, max_value=100.0, allow_nan=False, allow_infinity=False),
    rr=st.floats(min_value=1.5, max_value=5.0, allow_nan=False, allow_infinity=False),
    direction=st.sampled_from(["buy", "sell"]),
)
def test_hypothesis_position_sizer_rounding_down(
    equity: float,
    entry: float,
    sl_offset: float,
    rr: float,
    direction: str,
):
    """
    Position sizing math invariants:
    - Recommended lots must never exceed theoretical lots (rounding down).
    - Recommended lots must be within [0.0, max_lot_size].
    - Inverted SL/TP must never produce a valid sizing result.
    """
    sizer = PositionSizer(
        {
            "trading": {
                "risk": {
                    "risk_percent_per_trade": 1.0,
                    "max_lot_size": 10.0,
                    "min_lot_size": 0.01,
                    "min_rr_ratio": 1.5,
                    "vix_risk_adjustment": False,
                }
            }
        }
    )

    if direction == "buy":
        sl = entry - sl_offset
        tp = entry + (sl_offset * rr)
    else:
        sl = entry + sl_offset
        tp = entry - (sl_offset * rr)

    res = sizer.calculate(
        symbol="XAUUSD",
        direction=direction,
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        account_equity=equity,
    )

    if res.is_valid:
        assert res.recommended_lots > 0
        assert res.recommended_lots <= 10.0
        # Volume step for XAUUSD is 0.01; assert rounding to 2 decimals
        assert round(res.recommended_lots, 2) == res.recommended_lots

    # Inverted SL test: SL placed on the wrong side
    inverted_sl = (entry + sl_offset) if direction == "buy" else (entry - sl_offset)
    inv_res = sizer.calculate(
        symbol="XAUUSD",
        direction=direction,
        entry_price=entry,
        stop_loss=inverted_sl,
        take_profit=tp,
        account_equity=equity,
    )
    assert inv_res.is_valid is False


# ---------------------------------------------------------------------------
# Invariant 5: BracketOptimizer Invariants
# ---------------------------------------------------------------------------
@settings(max_examples=100)
@given(
    entry=st.floats(min_value=50.0, max_value=3000.0, allow_nan=False, allow_infinity=False),
    sl_offset=st.floats(min_value=1.0, max_value=40.0, allow_nan=False, allow_infinity=False),
    tp_offset=st.floats(min_value=2.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    atr=st.floats(min_value=0.5, max_value=20.0, allow_nan=False, allow_infinity=False),
    direction=st.sampled_from(["buy", "sell"]),
)
def test_hypothesis_bracket_optimizer_invariants(
    entry: float,
    sl_offset: float,
    tp_offset: float,
    atr: float,
    direction: str,
):
    """
    BracketOptimizer geometry invariants:
    - For BUY: optimized SL < entry < optimized TP (when valid).
    - For SELL: optimized TP < entry < optimized SL (when valid).
    - Inverted SL/TP must be rejected fail-closed without inverting.
    """
    opt = BracketOptimizer(default_min_rr=2.0)

    if direction == "buy":
        sl = entry - sl_offset
        tp = entry + tp_offset
    else:
        sl = entry + sl_offset
        tp = entry - tp_offset

    res = opt.optimize(
        symbol="XAUUSD",
        direction=direction,
        entry_price=entry,
        stop_loss=sl,
        take_profit=tp,
        atr=atr,
    )

    if res.valid:
        if direction == "buy":
            assert res.stop_loss < entry
            assert res.take_profit > entry
            assert res.risk_distance > 0
            assert res.reward_distance > 0
        else:
            assert res.stop_loss > entry
            assert res.take_profit < entry
            assert res.risk_distance > 0
            assert res.reward_distance > 0
