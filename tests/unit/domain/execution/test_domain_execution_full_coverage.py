"""
Comprehensive unit tests driving 100% statement and branch coverage across
src/monika/domain/execution/ plus Hypothesis RuleBasedStateMachine for OrderStateMachine.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
import math
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from hypothesis import settings as h_settings, strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule
import pytest

from monika.core.contracts.plugin import PluginCategory, PluginMetadata
from monika.core.primitives.event_bus import EventBus, TickPriceEvent
from monika.domain.entities.order import OrderEntity
from monika.domain.entities.order_status import InvalidOrderStateTransitionError, OrderStatus
from monika.domain.execution.bracket_optimizer import BracketOptimizer, get_symbol_decimals
from monika.domain.execution.broker_plugin import BrokerInstrumentSpec, BrokerPlugin, normalize_order_request
from monika.domain.execution.market_friction import (
    CryptoFriction,
    CryptoMarketRules,
    EquityFriction,
    EquityMarketRules,
    FuturesFriction,
    MarketFrictionModel,
    default_friction_for_symbol,
)
from monika.domain.execution.order_creator import OrderCreator, get_order_class
from monika.domain.execution.order_emulator import ClientOrderEmulator, TrackedPosition, evaluate_pending_order
from monika.domain.execution.sizing_calculator import SizingCalculator
from monika.domain.execution.state_machine import OrderStateMachine
from monika.domain.execution.verification_engine import EvidenceFirstVerifier


# ---------------------------------------------------------------------------
# 1. OrderStateMachine: 100% branch coverage + Hypothesis RuleBasedStateMachine
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_order_state_machine_full_branches() -> None:
    assert OrderStateMachine.can_transition("pending_submit", OrderStatus.SUBMITTED) is True
    assert OrderStateMachine.can_transition(OrderStatus.FILLED, OrderStatus.SUBMITTED) is False

    # Object WITH transition_to (OrderEntity)
    ent = OrderEntity(
        symbol="EURUSD",
        order_type="MARKET",
        direction="BUY",
        requested_price=1.1000,
        requested_volume=1.0,
    )
    ev_ent = OrderStateMachine.transition(ent, OrderStatus.SUBMITTED, reason="sent")
    assert ev_ent["to_status"] == "submitted"

    # Plain object WITHOUT transition_to (covers both hasattr=True and hasattr=False)
    plain_full = SimpleNamespace(
        id="ord-1",
        status="pending_submit",
        requested_volume=1.0,
        executed_price=None,
        ticket=None,
        slippage_pips=0.0,
        filled_volume=0.0,
    )
    ev_plain = OrderStateMachine.transition(
        plain_full,
        OrderStatus.SUBMITTED,
        reason="ok",
        executed_price=1.1001,
        ticket=42,
        slippage_pips=0.5,
        filled_volume=0.4,
    )
    assert plain_full.executed_price == 1.1001
    assert plain_full.ticket == 42
    assert plain_full.slippage_pips == 0.5
    assert plain_full.filled_volume == 0.4
    assert ev_plain["to_status"] == "submitted"

    plain_minimal = SimpleNamespace(status=OrderStatus.SUBMITTED)
    OrderStateMachine.transition(
        plain_minimal,
        OrderStatus.ACCEPTED,
        executed_price=1.1,
        ticket=9,
        slippage_pips=0.1,
        filled_volume=0.1,
    )
    assert plain_minimal.status == OrderStatus.ACCEPTED

    # Same-state rejection, illegal transition, terminal immutability
    with pytest.raises(InvalidOrderStateTransitionError):
        OrderStateMachine.transition(plain_minimal, OrderStatus.ACCEPTED, allow_same_state=False)
    with pytest.raises(InvalidOrderStateTransitionError):
        OrderStateMachine.transition(plain_minimal, OrderStatus.PENDING_SUBMIT)
    OrderStateMachine.transition(plain_minimal, OrderStatus.FILLED)
    with pytest.raises(InvalidOrderStateTransitionError):
        OrderStateMachine.transition(plain_minimal, OrderStatus.CANCELLED)

    # Filled volume fail-closed checks (negative, NaN, Inf, bool, over-fill) + missing/nan requested_volume branches
    for bad_fill in (-0.01, float("nan"), float("inf"), True, "bad", 1.5):
        with pytest.raises(InvalidOrderStateTransitionError):
            OrderStateMachine.transition(ent, OrderStatus.PARTIALLY_FILLED, filled_volume=bad_fill)
    OrderStateMachine.transition(
        SimpleNamespace(status=OrderStatus.SUBMITTED, requested_volume=None),
        OrderStatus.PARTIALLY_FILLED,
        filled_volume=0.2,
    )
    OrderStateMachine.transition(
        SimpleNamespace(status=OrderStatus.SUBMITTED, requested_volume=float("nan")),
        OrderStatus.PARTIALLY_FILLED,
        filled_volume=0.2,
    )

    # transition_order_state with and without lifecycle handler
    prev_handler = OrderStateMachine._lifecycle_handler
    try:
        OrderStateMachine.set_lifecycle_handler(None)
        ev_mem = await OrderStateMachine.transition_order_state(
            None, ent, OrderStatus.PARTIALLY_FILLED, filled_volume=0.5
        )
        assert ev_mem["to_status"] == "partially_filled"

        called: list[dict] = []

        async def _fake_handler(**kw):
            called.append(kw)
            return kw

        OrderStateMachine.set_lifecycle_handler(_fake_handler)
        ev_hdl = await OrderStateMachine.transition_order_state(
            "sess", ent, OrderStatus.FILLED, reason="done", details={"k": 1}, filled_volume=1.0
        )
        assert ev_hdl["new_status"] == OrderStatus.FILLED
        assert len(called) == 1
    finally:
        OrderStateMachine.set_lifecycle_handler(prev_handler)


class OrderLifecycleStateMachine(RuleBasedStateMachine):
    """Stateful Hypothesis machine verifying multi-step partial fills, over-fill rejection,
    negative/NaN filled_volume rejection, terminal immutability, and idempotency."""

    @initialize()
    def init_order(self) -> None:
        self.req_vol = 1.0
        self.order = OrderEntity(
            symbol="EURUSD",
            order_type="MARKET",
            direction="BUY",
            requested_price=1.1000,
            requested_volume=self.req_vol,
        )

    @rule()
    def submit(self) -> None:
        if self.order.status in (OrderStatus.PENDING_SUBMIT, OrderStatus.INTENT_COMMITTED):
            OrderStateMachine.transition(self.order, OrderStatus.SUBMITTED)
        else:
            with pytest.raises(InvalidOrderStateTransitionError):
                OrderStateMachine.transition(self.order, OrderStatus.SUBMITTED, allow_same_state=False)

    @rule()
    def accept(self) -> None:
        if self.order.status == OrderStatus.SUBMITTED:
            OrderStateMachine.transition(self.order, OrderStatus.ACCEPTED)
        elif self.order.status == OrderStatus.ACCEPTED:
            ev = OrderStateMachine.transition(self.order, OrderStatus.ACCEPTED, allow_same_state=True)
            assert ev["to_status"] == "accepted"

    @rule(delta=st.floats(min_value=0.05, max_value=0.45, allow_nan=False, allow_infinity=False))
    def partial_fill(self, delta: float) -> None:
        if self.order.status in (OrderStatus.SUBMITTED, OrderStatus.ACCEPTED, OrderStatus.PARTIALLY_FILLED):
            new_filled = min(self.req_vol, round(self.order.filled_volume + delta, 6))
            if new_filled < self.req_vol:
                OrderStateMachine.transition(self.order, OrderStatus.PARTIALLY_FILLED, filled_volume=new_filled)
            else:
                OrderStateMachine.transition(self.order, OrderStatus.FILLED, filled_volume=self.req_vol)
        else:
            with pytest.raises(InvalidOrderStateTransitionError):
                OrderStateMachine.transition(self.order, OrderStatus.PARTIALLY_FILLED, filled_volume=0.1)

    @rule(over=st.floats(min_value=1.01, max_value=10.0, allow_nan=False, allow_infinity=False))
    def reject_overfill(self, over: float) -> None:
        prev_status = self.order.status
        prev_filled = self.order.filled_volume
        with pytest.raises(InvalidOrderStateTransitionError):
            OrderStateMachine.transition(self.order, OrderStatus.FILLED, filled_volume=over)
        assert self.order.status == prev_status
        assert self.order.filled_volume == prev_filled

    @rule(bad=st.sampled_from([-0.5, -1e-6, float("nan"), float("inf"), float("-inf"), True]))
    def reject_bad_filled_volume(self, bad) -> None:
        prev_status = self.order.status
        prev_filled = self.order.filled_volume
        with pytest.raises(InvalidOrderStateTransitionError):
            OrderStateMachine.transition(self.order, OrderStatus.PARTIALLY_FILLED, filled_volume=bad)
        assert self.order.status == prev_status
        assert self.order.filled_volume == prev_filled

    @rule(terminal=st.sampled_from([OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED]))
    def finish_or_check_terminal(self, terminal: OrderStatus) -> None:
        if self.order.is_terminal:
            with pytest.raises(InvalidOrderStateTransitionError):
                OrderStateMachine.transition(self.order, OrderStatus.CANCELLED)
            with pytest.raises(InvalidOrderStateTransitionError):
                OrderStateMachine.transition(self.order, terminal, allow_same_state=True)
        elif OrderStateMachine.can_transition(self.order.status, terminal):
            fv = self.req_vol if terminal == OrderStatus.FILLED else None
            OrderStateMachine.transition(self.order, terminal, filled_volume=fv)

    @invariant()
    def volume_and_status_invariants(self) -> None:
        assert math.isfinite(self.order.filled_volume)
        assert 0.0 <= self.order.filled_volume <= self.order.requested_volume + 1e-12
        if self.order.is_terminal:
            assert self.order.status in (
                OrderStatus.FILLED,
                OrderStatus.REJECTED,
                OrderStatus.EXPIRED,
                OrderStatus.CANCELLED,
                OrderStatus.INTERRUPTED,
            )


TestOrderLifecycleMachine = OrderLifecycleStateMachine.TestCase
TestOrderLifecycleMachine.settings = h_settings(max_examples=40, stateful_step_count=15, deadline=None)


# ---------------------------------------------------------------------------
# 2. SizingCalculator, OrderCreator, BrokerPlugin, BracketOptimizer
# ---------------------------------------------------------------------------
def test_sizing_calculator_all_branches() -> None:
    assert SizingCalculator.validate_price_drift(True, 1.1, 1.0) == (False, float("inf"))
    assert SizingCalculator.validate_price_drift(float("nan"), 1.1, 1.0) == (False, float("inf"))
    assert SizingCalculator.validate_price_drift("bad", 1.1, 1.0) == (False, float("inf"))
    assert SizingCalculator.validate_price_drift(0.0, 1.1, 1.0) == (False, float("inf"))
    assert SizingCalculator.validate_price_drift(1.1, 1.1, -0.1) == (False, float("inf"))
    ok, pct = SizingCalculator.validate_price_drift(Decimal("1.105"), Decimal("1.100"), 1.0)
    assert ok is True and pct > 0.0

    with pytest.raises(ValueError):
        SizingCalculator.compute_slippage_pips(float("nan"), 1.1, pip_size=0.0001)
    with pytest.raises(ValueError):
        SizingCalculator.compute_slippage_pips(0.0, 1.1, pip_size=0.0001)
    with pytest.raises(ValueError):
        SizingCalculator.compute_slippage_pips(1.1, 1.1002, pip_size=None, point_size=None, symbol=None)
    assert (
        SizingCalculator.compute_slippage_pips(1.1000, 1.1002, pip_size=None, point_size=0.0001, symbol="UNKNOWN_XYZ")
        == 2.0
    )


def test_order_creator_and_broker_plugin_branches() -> None:
    ord_live = OrderCreator.create_order(
        symbol="EURUSD",
        order_type="LIMIT",
        direction="BUY",
        requested_price=1.1000,
        requested_volume=0.1,
        is_paper=False,
        source_strategy_id="strat_a",
        decision_source="quant",
    )
    assert ord_live.is_paper is False
    assert ord_live.source_strategy_id == "strat_a"
    assert ord_live.decision_source == "quant"
    prev_order_cls = OrderCreator._order_class
    try:
        OrderCreator.reset()
        assert get_order_class() is OrderEntity
    finally:
        OrderCreator.set_order_class(prev_order_cls)
    assert OrderCreator.validate_order_parameters("EURUSD", "BUY", 1.10, None, None) == (True, None)

    # BrokerPlugin BrokerInstrumentSpec branches + concrete BrokerPlugin init
    spec_empty = BrokerInstrumentSpec(symbol="")
    assert spec_empty.symbol == ""
    spec_unknown = BrokerInstrumentSpec(symbol="COMPLETELY_UNKNOWN_ASSET")
    assert spec_unknown.pip_size == 0.0001
    with patch("monika.domain.risk.instruments.instruments.get_instrument_spec", side_effect=RuntimeError("boom")):
        spec_err = BrokerInstrumentSpec(symbol="EURUSD")
        assert spec_err.pip_size == 0.0001

    class _DummyBroker(BrokerPlugin):
        metadata = PluginMetadata(
            id="dummy", name="dummy", version="1.0", category=PluginCategory.BROKER, description="d"
        )

        async def initialize(self, config):
            return True

        async def shutdown(self):
            return None

        async def connect(self):
            return True

        async def disconnect(self):
            return None

        async def is_connected(self):
            return True

        async def ensure_connected(self):
            return True

        async def get_tick(self, symbol):
            return None

        async def get_symbol_spec(self, symbol):
            return BrokerInstrumentSpec(symbol=symbol)

        async def get_open_positions(self, symbol=None):
            return []

        async def get_account_info(self):
            raise NotImplementedError

        async def submit_order(self, order, **kwargs):
            return {}

        async def cancel_order(self, client_order_id, ticket=None):
            return True

        async def modify_position(self, ticket, sl=None, tp=None):
            return True

        async def close_position(self, ticket, lots=None):
            return {}

        async def close_all_positions(self, comment="KillSwitch"):
            return {}

    dummy = _DummyBroker()
    assert dummy.metadata.category == PluginCategory.BROKER

    # Fresh subclass without metadata attr exercises hasattr(self, "metadata") == False
    class _MetaLessBroker(BrokerPlugin):
        async def initialize(self, config):
            return True

        async def shutdown(self):
            return None

        async def connect(self):
            return True

        async def disconnect(self):
            return None

        async def is_connected(self):
            return True

        async def ensure_connected(self):
            return True

        async def get_tick(self, symbol):
            return None

        async def get_symbol_spec(self, symbol):
            return BrokerInstrumentSpec(symbol=symbol)

        async def get_open_positions(self, symbol=None):
            return []

        async def get_account_info(self):
            raise NotImplementedError

        async def submit_order(self, order, **kwargs):
            return {}

        async def cancel_order(self, client_order_id, ticket=None):
            return True

        async def modify_position(self, ticket, sl=None, tp=None):
            return True

        async def close_position(self, ticket, lots=None):
            return {}

        async def close_all_positions(self, comment="KillSwitch"):
            return {}

    ml = _MetaLessBroker()
    assert not hasattr(ml, "metadata")
    assert normalize_order_request(SimpleNamespace(symbol="EURUSD", direction="buy", volume=0.1)).symbol == "EURUSD"


def test_bracket_optimizer_remaining_branches() -> None:
    assert get_symbol_decimals("BTCUSD") == 2
    opt = BracketOptimizer(default_min_rr=1.5)

    # cur_tp <= 0 branch (127)
    rej_tp = opt.optimize("EURUSD", "buy", entry_price=1.1000, stop_loss=1.0950, take_profit=0.0)
    assert rej_tp.valid is False

    # target_sl_dist <= 0 via adr_ctx ceiling = 0.0 and atr = 0.0 (197)
    rej_sl = opt.optimize(
        "EURUSD",
        "buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        atr=0.0,
        adr_ctx={"target_sl_max_distance": 0.0},
    )
    assert rej_sl.valid is False

    # ADR TP band: within band (228->235) and max < required_min_tp_dist (229->235)
    ok_in_band = opt.optimize(
        "EURUSD",
        "buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1100,
        atr=0.0,
        adr_ctx={"target_tp_min_distance": 0.0050, "target_tp_max_distance": 0.0200},
    )
    assert ok_in_band.valid is True
    ok_max_below_min_rr = opt.optimize(
        "EURUSD",
        "buy",
        entry_price=1.1000,
        stop_loss=1.0950,
        take_profit=1.1200,
        atr=0.0,
        adr_ctx={"target_tp_min_distance": 0.0020, "target_tp_max_distance": 0.0030},
    )
    assert ok_max_below_min_rr.valid is True

    # validate_bracket_coherence remaining branches
    assert opt.validate_bracket_coherence("buy", entry=0.0, sl=1.0, tp=1.2)[0] is False
    assert opt.validate_bracket_coherence("buy", entry=1.10, sl=1.11, tp=1.12)[0] is False
    assert opt.validate_bracket_coherence("buy", entry=1.10, sl=1.09, tp=1.105, min_rr=1.0)[0] is False
    assert opt.validate_bracket_coherence("sell", entry=1.10, sl=1.11, tp=1.08, min_rr=1.0, max_rr=5.0)[0] is True
    assert opt.validate_bracket_coherence("sell", entry=1.10, sl=1.09, tp=1.08)[0] is False
    assert opt.validate_bracket_coherence("hold", entry=1.10, sl=1.09, tp=1.12)[0] is False
    assert opt.validate_bracket_coherence("buy", entry=1.10, sl=1.10 - 1e-9, tp=1.12)[0] is False
    assert opt.validate_bracket_coherence("buy", entry=1.10, sl=1.0999, tp=1.20, min_rr=1.0, max_rr=2.0)[0] is False


# ---------------------------------------------------------------------------
# 3. MarketFrictionModel, CryptoFriction, EquityFriction, FuturesFriction
# ---------------------------------------------------------------------------
def test_market_friction_all_branches() -> None:
    assert default_friction_for_symbol("EURUSD")["spread_pips"] == 1.2
    assert default_friction_for_symbol("#NVDA")["spread_pips"] == 2.0
    assert default_friction_for_symbol("EXOTICXYZ")["spread_pips"] == 1.5
    assert (
        default_friction_for_symbol("CUSTOM", {"CUSTOM": {"spread_pips": 3.0, "slippage_pips": 1.0}})["spread_pips"]
        == 3.0
    )

    assert MarketFrictionModel.session_spread_multiplier(datetime(2026, 5, 6, 20, 56, tzinfo=UTC)) == 3.5
    assert MarketFrictionModel.session_spread_multiplier(datetime(2026, 5, 6, 2, 0, tzinfo=UTC)) == 1.8
    assert MarketFrictionModel.session_spread_multiplier(datetime(2026, 5, 6, 14, 0, tzinfo=UTC)) == 1.0
    assert MarketFrictionModel.session_spread_multiplier(datetime(2026, 5, 6, 9, 0, tzinfo=UTC)) == 1.2

    assert MarketFrictionModel.volatility_spread_multiplier(1.10, 1.09, 0.0) == 1.0
    assert MarketFrictionModel.volatility_spread_multiplier(1.1100, 1.1000, 0.0001) > 1.0
    assert MarketFrictionModel.volatility_spread_multiplier(1.1010, 1.1000, 0.0001) == 1.0

    assert MarketFrictionModel.volatility_slippage_pips(1.11, 1.10, 0.5, 0.0) == 0.5
    assert MarketFrictionModel.volatility_slippage_pips(1.1100, 1.1000, 0.5, 0.0001, atr_pips=25.0) == 2.0

    assert MarketFrictionModel.symmetric_exit_friction_pips("sell", "sl_hit", 1.2, 0.4, 0.1) == pytest.approx(0.5)
    assert MarketFrictionModel.symmetric_exit_friction_pips("buy", "sl_hit", 1.2, 0.4, 0.1) == pytest.approx(1.1)

    assert MarketFrictionModel.pip_value_per_lot("USDJPY", 0.01, 100_000, 150.0) == pytest.approx(1000.0 / 150.0)
    assert MarketFrictionModel.pip_value_per_lot("USDCAD", 0.0001, 100_000, 1.35) == pytest.approx(10.0 / 1.35)
    assert MarketFrictionModel.pip_value_per_lot("EURUSD", 0.0001, 100_000, 1.10) == pytest.approx(10.0)
    assert MarketFrictionModel.pip_value_per_lot("EURGBP", 0.0001, 100_000, 0.85, spec_pip_value=12.5) == 12.5
    assert MarketFrictionModel.pip_value_per_lot("EURGBP", 0.0001, 100_000, 0.85) == 10.0
    assert MarketFrictionModel.pip_value_per_lot("EURGBP", 0.0001, 100_000, 0.0) == 10.0

    bd = MarketFrictionModel.compute_pnl_breakdown(100.0, 1.10, 0.1, 100_000, entry_equity=10_000.0)
    assert bd["pnl_usd"] == 100.0 and bd["pnl_equity_pct"] == 1.0
    assert MarketFrictionModel.compute_pnl_breakdown(10.0, 0.0, 0.0, 100_000)["pnl_notional_pct"] == 0.0
    with pytest.raises(ValueError):
        MarketFrictionModel.compute_pnl_breakdown(10.0, 1.1, 0.1, 100_000, entry_equity=0.0)

    c_rules = CryptoMarketRules()
    assert CryptoFriction.calculate_commission(10000.0, is_taker=False, rules=c_rules) == pytest.approx(2.0)
    assert CryptoFriction.calculate_funding_payment(10000.0, "buy") < 0
    assert CryptoFriction.calculate_funding_payment(10000.0, "sell", funding_rate=0.0002) > 0
    with pytest.raises(ValueError):
        CryptoFriction.check_liquidation(0.0, 100.0, "buy")
    assert CryptoFriction.check_liquidation(100.0, 95.0, "buy", leverage=20.0) is True
    assert CryptoFriction.check_liquidation(100.0, 105.0, "sell", leverage=20.0) is True

    e_rules = EquityMarketRules()
    assert EquityFriction.quantize_shares(0.0) == 0
    assert EquityFriction.quantize_shares(125.9, allow_odd_lots=True) == 125
    assert EquityFriction.quantize_shares(250.0, allow_odd_lots=False, rules=e_rules) == 200
    d1, d2 = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)
    assert EquityFriction.can_liquidate_under_t1(d1, d1, allow_day_trading=True) is True
    assert EquityFriction.can_liquidate_under_t1(d1, d2, allow_day_trading=False) is True
    assert EquityFriction.calculate_regulatory_fees(10000.0, 100, is_sell=False) == 0.0
    assert EquityFriction.calculate_regulatory_fees(10000.0, 100, is_sell=True) > 0.0
    assert EquityFriction.calculate_short_borrow_cost(10000.0, 10.0, annual_borrow_rate=0.05) > 0.0

    with pytest.raises(KeyError):
        FuturesFriction.get_spec("UNKNOWN")
    assert FuturesFriction.calculate_dollar_pnl("ES", 5000.0, 5010.0, 1.0, "buy") == pytest.approx(495.5)
    assert FuturesFriction.calculate_dollar_pnl("ES", 5010.0, 5000.0, 1.0, "sell") == pytest.approx(495.5)


# ---------------------------------------------------------------------------
# 4. ClientOrderEmulator & EvidenceVerifier remaining branches
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_order_emulator_remaining_branches() -> None:
    assert (
        evaluate_pending_order({"type": "buy_stop", "price": 1.10}, {"open": 1.08, "high": 1.09, "low": 1.07}) is None
    )
    assert (
        evaluate_pending_order({"type": "sell_stop", "price": 1.08}, {"open": 1.10, "high": 1.11, "low": 1.09}) is None
    )
    assert (
        evaluate_pending_order({"type": "sell_limit", "price": 1.12}, {"open": 1.10, "high": 1.11, "low": 1.09}) is None
    )
    assert evaluate_pending_order({"type": "unknown", "price": 1.10}, {"open": 1.10, "high": 1.11, "low": 1.09}) is None

    bus = EventBus()
    emu = ClientOrderEmulator(event_bus=bus)
    emu.subscribe(bus)  # already subscribed branch
    emu.unsubscribe(bus)
    emu.unsubscribe(bus)  # not subscribed branch

    # get_symbol_digits branches when get_instrument_spec returns None
    with patch("monika.domain.risk.instruments.instruments.get_instrument_spec", return_value=None):
        assert emu.get_symbol_digits("CUSTOMGOLD") == 2
        assert emu.get_symbol_digits("#NVDA") == 2

    # register_position SL change + SELL watermark (above and below entry) + non-finite on_tick + unregister missing ticket
    await emu.register_position(1, "EURUSD", "buy", 1.1000, 1.0950, 0.0010)
    await emu.register_position(1, "EURUSD", "buy", 1.1000, 1.0960, 0.0010)
    await emu.register_position(20, "EURUSD", "sell", 1.1000, 1.1050, 0.0010)
    await emu.register_position(21, "EURUSD", "sell", 1.1000, 1.0950, 0.0010)
    await emu.on_tick(SimpleNamespace(symbol="EURUSD", bid=float("nan"), ask=1.1, last=1.1))
    assert await emu.unregister_position(99999) is None

    # sync_positions: is_modifying skip, trailing_override_json, existing initial_sl, sl<=0, no meta_updates
    p_mod = emu.get_tracked_position(1)
    assert p_mod is not None
    p_mod.is_modifying = True
    await emu.register_position(2, "EURUSD", "buy", 1.1000, 1.0950, 0.0010, metadata={"initial_sl": 1.0940})
    await emu.sync_positions(
        [
            SimpleNamespace(mt5_ticket=1, symbol="EURUSD", direction="buy", entry_price=1.10, sl=1.096),
            SimpleNamespace(
                mt5_ticket=2,
                symbol="EURUSD",
                direction="buy",
                entry_price=1.10,
                sl=1.095,
                trailing_override_json={"mode": "disabled"},
            ),
            SimpleNamespace(mt5_ticket=3, symbol="EURUSD", direction="buy", entry_price=1.10, sl=0.0),
        ]
    )

    # on_tick unparseable string
    assert await emu.on_tick(SimpleNamespace(symbol="EURUSD", bid="bad", ask=1.1, last=1.1)) == []

    # _evaluate_tick_for_position edge cases
    pos_plain = TrackedPosition(
        ticket=10, symbol="EURUSD", direction="buy", entry_price=1.1000, current_sl=1.0950, atr=0.0010
    )
    assert await emu._evaluate_tick_for_position(pos_plain, float("nan"), 1.1, 1.1) is None

    pos_disabled = TrackedPosition(
        ticket=11,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        current_sl=1.09,
        atr=0.001,
        metadata={"trailing_override": {"disabled": True}},
    )
    assert await emu._evaluate_tick_for_position(pos_disabled, 1.11, 1.11, 1.11) is None

    pos_sma = TrackedPosition(
        ticket=12,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.10,
        current_sl=1.09,
        atr=0.001,
        metadata={"trailing_override": {"mode": "equity_sma5_d1"}},
    )
    assert await emu._evaluate_tick_for_position(pos_sma, 1.11, 1.11, 1.11) is None

    # R_TRAILING_MODES (none returned then valid cand_sl returned)
    pos_r = TrackedPosition(
        ticket=13,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        current_sl=1.0950,
        atr=0.0010,
        metadata={"initial_sl": 1.0950, "trailing_override": {"mode": "ai_r_ratchet"}},
    )
    with patch("monika.domain.execution.order_emulator.compute_r_ratchet_stop", return_value=(None, "")):
        assert await emu._evaluate_tick_for_position(pos_r, 1.1010, 1.1011, 1.1010) is None
    emu.on_sl_adjustment = AsyncMock(return_value={"success": True})
    with patch("monika.domain.execution.order_emulator.compute_r_ratchet_stop", return_value=(1.1020, "r_ratchet_2r")):
        res_r = await emu._evaluate_tick_for_position(pos_r, 1.1150, 1.1151, 1.1150)
        assert res_r is not None and res_r["success"] is True

    # BUY near-TP lock (disable BE/trail with high ATR multiples) + explicit digits
    emu_buy_lock = ClientOrderEmulator(
        settings={"trailing_stop": {"breakeven_atr_multiple": 20.0, "trailing_activation_atr_multiple": 20.0}},
        on_sl_adjustment=AsyncMock(return_value={"success": True}),
    )
    pos_buy_tp = SimpleNamespace(
        ticket=14,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        current_sl=1.0950,
        current_tp=1.1100,
        atr=0.0010,
        high_watermark=1.1000,
        low_watermark=1.1000,
        breakeven_activated=False,
        trailing_activated=False,
        is_modifying=False,
        last_sl_update=0.0,
        analysis_id=None,
        digits=5,
        metadata={},
    )
    res_buy_tp = await emu_buy_lock._evaluate_tick_for_position(pos_buy_tp, 1.1095, 1.1096, 1.1095)
    assert res_buy_tp is not None and "near_tp_lock" in res_buy_tp["reason"]

    # BUY near-TP skipped because current_sl is already tighter than lock_sl (478->509)
    pos_buy_tp_tight = SimpleNamespace(
        ticket=19,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        current_sl=1.1060,
        current_tp=1.1100,
        atr=0.0010,
        high_watermark=1.1095,
        low_watermark=1.1000,
        breakeven_activated=True,
        trailing_activated=True,
        is_modifying=False,
        last_sl_update=0.0,
        analysis_id=None,
        digits=5,
        metadata={},
    )
    assert await emu_buy_lock._evaluate_tick_for_position(pos_buy_tp_tight, 1.1095, 1.1096, 1.1095) is None

    # SELL: profit < BE threshold, and trailing improvement < min_step
    pos_sell_no_be = SimpleNamespace(
        ticket=15,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1000,
        current_sl=1.1050,
        current_tp=1.0800,
        atr=0.0010,
        high_watermark=1.1000,
        low_watermark=1.0999,
        breakeven_activated=False,
        trailing_activated=False,
        is_modifying=False,
        last_sl_update=0.0,
        analysis_id=None,
        digits=5,
        metadata={},
    )
    assert await emu._evaluate_tick_for_position(pos_sell_no_be, 1.0999, 1.1000, 1.0999) is None

    pos_sell_no_step = SimpleNamespace(
        ticket=16,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1000,
        current_sl=1.0950,
        current_tp=1.0800,
        atr=0.0010,
        high_watermark=1.1000,
        low_watermark=1.09319,
        breakeven_activated=True,
        trailing_activated=True,
        is_modifying=False,
        last_sl_update=0.0,
        analysis_id=None,
        digits=5,
        metadata={},
    )
    assert await emu._evaluate_tick_for_position(pos_sell_no_step, 1.09319, 1.09329, 1.09319) is None

    # BUY trailing active where trail_sl - current_sl < min_step -> skips trailing, TP check skipped
    pos_buy_no_step = TrackedPosition(
        ticket=15,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.1000,
        current_sl=1.1020,
        atr=0.0010,
        high_watermark=1.1038,
    )
    assert await emu._evaluate_tick_for_position(pos_buy_no_step, 1.1038, 1.1039, 1.1038) is None

    # SELL BE skipped (be_sl >= current_sl), trailing skipped, near_tp lock (both update and skipped), direction='other'
    emu_sell_lock = ClientOrderEmulator(
        settings={"trailing_stop": {"breakeven_atr_multiple": 20.0, "trailing_activation_atr_multiple": 20.0}},
        on_sl_adjustment=AsyncMock(return_value={"success": True}),
    )
    pos_sell = TrackedPosition(
        ticket=16,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1000,
        current_sl=1.1050,
        current_tp=1.0900,
        atr=0.0010,
        low_watermark=1.0905,
    )
    res_sell = await emu_sell_lock._evaluate_tick_for_position(pos_sell, 1.0904, 1.0905, 1.0905)
    assert res_sell is not None and "near_tp_lock" in res_sell["reason"]

    pos_sell_tight = TrackedPosition(
        ticket=17,
        symbol="EURUSD",
        direction="sell",
        entry_price=1.1000,
        current_sl=1.0930,
        current_tp=1.0900,
        atr=0.0010,
        low_watermark=1.0905,
    )
    assert await emu_sell_lock._evaluate_tick_for_position(pos_sell_tight, 1.0904, 1.0905, 1.0905) is None

    pos_other = TrackedPosition(
        ticket=18, symbol="EURUSD", direction="flat", entry_price=1.10, current_sl=1.09, atr=0.001
    )
    assert await emu._evaluate_tick_for_position(pos_other, 1.10, 1.10, 1.10) is None


@pytest.mark.asyncio
async def test_verification_engine_remaining_branches() -> None:
    verifier = EvidenceFirstVerifier({"trading": {"auto_execute_min_confidence": 0.6, "risk": {"min_rr_ratio": 1.5}}})

    # Pre-trade assertions: bad confidence, valid volume, inverted TP, sl_dist=0, derived risk_pct & errors, rationale fallback, bad quote age
    ok, v1 = await verifier.pre_trade_assertions(
        {
            "symbol": "EURUSD",
            "decision": "HOLD",
            "entry_price": 1.1000,
            "stop_loss": 1.1000,
            "take_profit": 1.1100,
            "volume": 0.1,
            "confidence": "bad",
            "risk_amount_usd": 100.0,
            "account_equity": 0.0,
            "rationale": "Only one point here",
            "quote_age_seconds": "bad",
        }
    )
    assert ok is False and len(v1) >= 4

    ok2, v2 = await verifier.pre_trade_assertions(
        {
            "symbol": "EURUSD",
            "decision": "BUY",
            "entry_price": 1.1000,
            "stop_loss": 1.0950,
            "take_profit": 1.0990,
            "confidence": 0.8,
            "risk_pct": "bad",
            "invalidation": "Break below 1.0950 daily support",
            "rationale": "First evidence point is strong. Second evidence point confirms.",
        }
    )
    assert ok2 is False and any("BUY Take Profit" in x for x in v2)

    ok3, v3 = await verifier.pre_trade_assertions(
        {
            "symbol": "EURUSD",
            "decision": "SELL",
            "entry_price": 1.1000,
            "stop_loss": 1.1050,
            "take_profit": 1.1060,
            "confidence": 0.8,
            "risk_amount_usd": 100.0,
            "account_equity": 10000.0,
            "invalidation": "Break above 1.1050 daily resistance",
            "key_evidence": ["Point 1 valid", "Point 2 valid"],
        }
    )
    assert ok3 is False and any("SELL Take Profit" in x for x in v3)

    ok_bad_ra, v_bad_ra = await verifier.pre_trade_assertions(
        {
            "symbol": "EURUSD",
            "decision": "BUY",
            "entry_price": 1.1000,
            "stop_loss": 1.0950,
            "take_profit": 1.1100,
            "confidence": 0.8,
            "risk_amount_usd": "bad",
            "account_equity": 10000.0,
            "invalidation": "Break below 1.0950 daily support",
            "key_evidence": ["Point 1 valid", "Point 2 valid"],
        }
    )
    assert ok_bad_ra is False and any("ASSERT_RISK" in x for x in v_bad_ra)

    ok_neg_rp, v_neg = await verifier.pre_trade_assertions(
        {
            "symbol": "EURUSD",
            "decision": "BUY",
            "entry_price": 1.1000,
            "stop_loss": 1.0950,
            "take_profit": 1.1100,
            "confidence": 0.8,
            "risk_pct": -1.0,
            "invalidation": "Break below 1.0950 daily support",
            "key_evidence": ["Point 1 valid", "Point 2 valid"],
        }
    )
    assert ok_neg_rp is False and any("non-positive" in x.lower() or "risk_pct" in x for x in v_neg)

    ok_high_rp, v_high = await verifier.pre_trade_assertions(
        {
            "symbol": "EURUSD",
            "decision": "BUY",
            "entry_price": 1.1000,
            "stop_loss": 1.0950,
            "take_profit": 1.1100,
            "confidence": 0.8,
            "risk_pct": 5.0,
            "invalidation": "Break below 1.0950 daily support",
            "key_evidence": ["Point 1 valid", "Point 2 valid"],
        }
    )
    assert ok_high_rp is False and any("5.00%" in x for x in v_high)

    # post_execution_reconciliation: get_open_positions list, dict with positions, single object, unknown symbol, paper unparseable sl, missing ticket paths
    mt5_open = MagicMock(spec=["get_open_positions"])
    mt5_open.get_open_positions = AsyncMock(
        return_value=[SimpleNamespace(ticket=55, sl=1.095, price_open=1.10, symbol="")]
    )
    rep1 = await verifier.post_execution_reconciliation({"ticket": 55, "requested_price": 1.10}, mt5_client=mt5_open)
    assert rep1["verified"] is True

    mt5_open_miss = MagicMock(spec=["get_open_positions"])
    mt5_open_miss.get_open_positions = AsyncMock(return_value=[SimpleNamespace(ticket=999)])
    rep_miss1 = await verifier.post_execution_reconciliation(
        {"ticket": 55, "requested_price": 1.10}, mt5_client=mt5_open_miss
    )
    assert rep_miss1["verified"] is False

    mt5_dict_pos = MagicMock(spec=["get_position"])
    mt5_dict_pos.get_position = MagicMock(
        return_value={
            "positions": [{"ticket": 99}, {"ticket": 56, "sl": 1.095, "price_open": 1.10, "symbol": "BADSYM"}]
        }
    )
    with patch("monika.domain.market.instrument_identity.resolve_instrument_identity", side_effect=KeyError("bad")):
        rep2 = await verifier.post_execution_reconciliation(
            {"ticket": 56, "requested_price": 1.10}, mt5_client=mt5_dict_pos
        )
        assert rep2["verified"] is True

    mt5_dict_empty = MagicMock(spec=["get_position"])
    mt5_dict_empty.get_position = MagicMock(return_value={})
    rep_empty = await verifier.post_execution_reconciliation(
        {"ticket": 56, "requested_price": 1.10}, mt5_client=mt5_dict_empty
    )
    assert rep_empty["verified"] is False

    mt5_dict_miss = MagicMock(spec=["get_position"])
    mt5_dict_miss.get_position = MagicMock(return_value={"positions": [{"ticket": 999}]})
    rep_dict_miss = await verifier.post_execution_reconciliation(
        {"ticket": 56, "requested_price": 1.10}, mt5_client=mt5_dict_miss
    )
    assert rep_dict_miss["verified"] is False

    mt5_obj = MagicMock(spec=["get_position"])
    mt5_obj.get_position = AsyncMock(return_value=SimpleNamespace(ticket=57, sl=1.095, price_open=0.0, symbol="EURUSD"))
    rep3 = await verifier.post_execution_reconciliation({"ticket": 57, "requested_price": 1.10}, mt5_client=mt5_obj)
    assert rep3["verified"] is True

    mt5_obj_miss = MagicMock(spec=["get_position"])
    mt5_obj_miss.get_position = AsyncMock(return_value=SimpleNamespace(ticket=999))
    rep_obj_miss = await verifier.post_execution_reconciliation(
        {"ticket": 57, "requested_price": 1.10}, mt5_client=mt5_obj_miss
    )
    assert rep_obj_miss["verified"] is False

    mt5_bare = MagicMock(spec=[])
    rep_bare = await verifier.post_execution_reconciliation(
        {"ticket": 57, "requested_price": 1.10}, mt5_client=mt5_bare
    )
    assert rep_bare["verified"] is False

    rep_paper = await verifier.post_execution_reconciliation(
        {"ticket": 58, "sl": "bad", "requested_price": 1.10, "price_open": 1.1001}, mt5_client=None
    )
    assert rep_paper["verified"] is False
