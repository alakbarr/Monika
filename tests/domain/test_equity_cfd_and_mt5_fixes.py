# ==============================================================================
# File: tests/domain/test_equity_cfd_and_mt5_fixes.py
# ==============================================================================

from __future__ import annotations

import math
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hypothesis import given, settings as hyp_settings
from hypothesis import strategies as st

from monika.application.execution.service.self_healing_executor import MT5SelfHealingExecutor
from monika.application.validation.data_validator import (
    is_crypto_symbol,
    is_equity_market_closed,
    is_spread_acceptable,
)
from monika.domain.market.swap_estimator import estimate_swap_cost
from monika.domain.risk.position_sizing import PositionSizer, get_instrument_spec
from monika.infrastructure.brokers.broker_adapter import (
    MT5LiveAdapter,
    MT5RemoteGatewayAdapter,
    SimulatedBrokerAdapter,
)
from monika.infrastructure.brokers.mt5.constants import _BROKER_SYMBOL_CACHE, _resolve_broker_symbol
from monika.infrastructure.brokers.mt5.execution import MT5ExecutionMixin
from monika.infrastructure.brokers.mt5.order_ops import _close_position


def test_instrument_spec_no_substring_collisions_and_equity_defaults():
    """Ensure short/6-char US stock tickers never collide with Oil, FX, or Crypto."""
    for eq in ("#A", "#CL", "#CLX", "#ECL", "CCL", "RCL", "AMAZON", "GOOGLE", "NVIDIA", "#SOLV"):
        spec = get_instrument_spec(eq)
        assert spec.contract_size == 100.0
        assert spec.pip_size == 0.01
        assert spec.pip_value_per_lot == 1.0
        assert spec.digits == 2

    xag = get_instrument_spec("XAGUSD")
    assert xag.contract_size == 5000.0
    assert xag.pip_size == 0.01
    assert xag.pip_value_per_lot == 50.0

    us500 = get_instrument_spec("US500")
    assert us500.contract_size == 10.0
    assert us500.pip_size == 0.1
    assert us500.pip_value_per_lot == 1.0

    assert get_instrument_spec("XTIUSD").pip_value_per_lot == 10.0
    assert get_instrument_spec("BTCUSD").pip_value_per_lot == 1.0


def test_position_sizer_none_cap_and_slot_decay_sync():
    """Verify max_risk_amount_usd=None allows pure % compounding and slot_decay scales volume."""
    cfg = {
        "trading": {
            "risk": {
                "risk_percent_per_trade": 2.0,
                "max_risk_amount_usd": None,
                "min_rr_ratio": 1.5,
            }
        }
    }
    sizer = PositionSizer(settings=cfg)
    full = sizer.calculate(
        symbol="#AAPL",
        direction="buy",
        entry_price=200.0,
        stop_loss=196.0,  # $4 SL = 400 pips ($400/lot) -> 2% of $100k = $2000 -> 5.0 lots
        take_profit=206.0,
        account_equity=100_000.0,
        is_backtest=True,
    )
    assert full.is_valid is True
    assert full.risk_amount_usd > 1000.0
    assert full.recommended_lots == pytest.approx(5.0, rel=1e-3)

    decayed = sizer.calculate(
        symbol="#AAPL",
        direction="buy",
        entry_price=200.0,
        stop_loss=196.0,
        take_profit=206.0,
        account_equity=100_000.0,
        is_backtest=True,
        slot_decay_multiplier=0.5,
    )
    assert decayed.is_valid is True
    assert decayed.recommended_lots == pytest.approx(2.5, rel=1e-3)


@pytest.mark.asyncio
async def test_position_sizer_dynamic_tick_value_zero_fallback_and_margin_guard():
    """Off-hours tick_value=0 falls back deterministically, and >=200% margin buffer caps excess lots."""
    mt5_mock = MagicMock()
    mt5_mock.get_symbol_info = AsyncMock(
        return_value={
            "point": 0.01,
            "digits": 2,
            "trade_tick_size": 0.01,
            "trade_tick_value": 0.0,  # Simulated NYSE closed hour zero tick value
            "trade_contract_size": 100.0,
            "volume_min": 0.01,
            "volume_max": 500.0,
            "volume_step": 0.01,
            "trade_stops_level": 0,
            "ask": 200.0,
            "bid": 199.95,
        }
    )
    mt5_mock.get_account_info = AsyncMock(return_value={"equity": 10_000.0, "free_margin": 8_000.0, "margin": 2_000.0})
    mt5_mock.calc_margin = AsyncMock(return_value={"symbol": "#AAPL", "required_margin_usd": 4_000.0})

    cfg = {
        "trading": {
            "risk": {
                "risk_percent_per_trade": 2.0,
                "max_risk_amount_usd": None,
                "min_rr_ratio": 1.5,
                "min_margin_level_pct": 200.0,
            }
        }
    }
    sizer = PositionSizer(settings=cfg, mt5_client=mt5_mock)
    res = await sizer.calculate_with_session(
        session=MagicMock(),
        symbol="#AAPL",
        direction="buy",
        entry_price=200.0,
        stop_loss=198.0,  # $200 / (200 * 1) = 1.0 lot; $4000 margin > ($5000 budget - $2000 used = $3000)
        take_profit=203.05,
        account_equity=10_000.0,
        deterministic_quant=True,
    )
    assert res.is_valid is True
    assert 0.0 < res.recommended_lots <= 0.75


@hyp_settings(max_examples=40, deadline=None)
@given(
    equity=st.floats(min_value=1_000.0, max_value=500_000.0, allow_nan=False, allow_infinity=False),
    entry=st.floats(min_value=25.0, max_value=800.0, allow_nan=False, allow_infinity=False),
    sl_pct=st.floats(min_value=0.015, max_value=0.08, allow_nan=False, allow_infinity=False),
    risk_pct=st.floats(min_value=0.5, max_value=2.5, allow_nan=False, allow_infinity=False),
)
def test_property_equity_sizing_risk_bounded_and_step_aligned(
    equity: float, entry: float, sl_pct: float, risk_pct: float
):
    """Property check: volume is integer multiple of step and worst-case risk stays within budget."""
    sizer = PositionSizer(
        settings={
            "trading": {
                "risk": {
                    "risk_percent_per_trade": risk_pct,
                    "max_risk_amount_usd": None,
                    "min_rr_ratio": 1.5,
                }
            }
        }
    )
    sl = round(entry * (1.0 - sl_pct), 2)
    tp = round(entry + (entry - sl) * 1.6 + 0.01, 2)
    res = sizer.calculate(
        symbol="#AAPL",
        direction="buy",
        entry_price=round(entry, 2),
        stop_loss=sl,
        take_profit=tp,
        account_equity=equity,
        is_backtest=True,
    )
    if res.is_valid:
        assert res.recommended_lots >= 0.01
        steps = round(res.recommended_lots / 0.01)
        assert math.isclose(res.recommended_lots, steps * 0.01, abs_tol=1e-9)
        max_budget = equity * (risk_pct / 100.0)
        assert res.risk_amount_usd <= max_budget + 1e-4


@pytest.mark.asyncio
async def test_swap_estimator_annualized_pct_and_xag_us500():
    """Verify swap_mode=6 annualized % calculation and XAGUSD/US500 fallback entries."""
    mt5_mock = MagicMock()
    mt5_mock.get_symbol_info = AsyncMock(
        return_value={
            "swap_long": -6.85,
            "swap_short": -3.50,
            "swap_mode": 6,
            "trade_contract_size": 100.0,
            "ask": 200.0,
        }
    )
    start = datetime(2026, 11, 2, 14, 0, tzinfo=timezone.utc)  # Monday
    # 24h holding -> 1 rollover (Monday 21:00 UTC)
    swap = await estimate_swap_cost(
        "#AAPL", "buy", lots=1.0, holding_hours=24.0, start_time=start, mt5_client=mt5_mock, entry_price=200.0
    )
    expected = round(((100.0 * 200.0) * (-6.85 / 100.0)) / 360.0, 2)
    assert swap == pytest.approx(expected, abs=0.01)

    fallback_us500 = await estimate_swap_cost("US500", "buy", lots=1.0, holding_hours=24.0)
    assert fallback_us500 == -3.5


def test_resolve_broker_symbol_short_ticker_and_aliases(monkeypatch):
    """Ensure 'A' never matches 'AUDUSD' via prefix wildcard, and 'US500' maps cleanly."""
    _BROKER_SYMBOL_CACHE.clear()
    mt5_mock = MagicMock()
    sym_table = {
        "AUDUSD": SimpleNamespace(name="AUDUSD", visible=True),
        "#A": SimpleNamespace(name="#A", visible=False),
        "US500.cash": SimpleNamespace(name="US500.cash", visible=True),
        "AA": SimpleNamespace(name="AA", visible=True),
    }

    def fake_symbol_info(name):
        return sym_table.get(name)

    def fake_symbols_get(group="*"):
        return [v for k, v in sym_table.items() if group.strip("*") in k.upper()]

    mt5_mock.symbol_info.side_effect = fake_symbol_info
    mt5_mock.symbols_get.side_effect = fake_symbols_get
    monkeypatch.setitem(__import__("sys").modules, "MetaTrader5", mt5_mock)

    with patch("monika.infrastructure.brokers.mt5_compat.ensure_mt5_module"):
        assert _resolve_broker_symbol("#A") == "#A"
        mt5_mock.symbol_select.assert_called_with("#A", True)
        assert _resolve_broker_symbol("US500") == "US500.cash"

        # Without #A in broker table, 'A' must not accidentally match 'AUDUSD' or 'AA'
        del sym_table["#A"]
        _BROKER_SYMBOL_CACHE.clear()
        assert _resolve_broker_symbol("A") == "A"


def test_close_position_partial_volume_snap_and_min_remainder(monkeypatch):
    """Partial close snaps cleanly to step and rejects if remainder violates volume_min."""
    mt5_mock = MagicMock()
    mt5_mock.TRADE_ACTION_DEAL = 1
    mt5_mock.ORDER_TYPE_BUY = 0
    mt5_mock.ORDER_TYPE_SELL = 1
    mt5_mock.POSITION_TYPE_BUY = 0
    mt5_mock.ORDER_TIME_GTC = 0
    mt5_mock.ORDER_FILLING_IOC = 1
    mt5_mock.TRADE_RETCODE_DONE = 10009
    mt5_mock.positions_get.return_value = [SimpleNamespace(ticket=555, symbol="#AAPL", type=0, volume=0.05)]
    mt5_mock.symbol_info_tick.return_value = SimpleNamespace(bid=200.0, ask=200.05)
    mt5_mock.symbol_info.return_value = SimpleNamespace(volume_step=0.02, volume_min=0.02, filling_mode=2)
    monkeypatch.setitem(__import__("sys").modules, "MetaTrader5", mt5_mock)

    # 0.04 snapped leaves 0.01 < volume_min 0.02 -> must block safely without 10014 order_send
    res = _close_position(ticket=555, comment="partial", volume=0.04)
    assert res["success"] is False
    assert res["retcode"] == -1
    mt5_mock.order_send.assert_not_called()


@pytest.mark.asyncio
async def test_execution_mixin_timezone_offset_timeout_reconciliation():
    """Verify broker UTC offset prevents stale UTC+3 positions from falsely reconciling on timeout."""

    class DummyExec(MT5ExecutionMixin):
        def __init__(self):
            self.settings = {}

        async def ensure_connected(self):
            return True

        async def get_broker_utc_offset_seconds(self):
            return 10800  # UTC+3

        async def _run(self, fn, *args, **kwargs):
            return {"success": False, "error": "timeout waiting order_send", "retcode": -1}

    ex = DummyExec()
    stale_pos_time = datetime.now(timezone.utc).timestamp() - 600.0  # 10 min ago in UTC
    with (
        patch.object(
            ex,
            "get_open_positions",
            AsyncMock(
                return_value=[
                    {
                        "ticket": 9001,
                        "direction": "buy",
                        "volume": 0.10,
                        "price_open": 200.0,
                        "sl": 196.0,
                        "tp": 206.0,
                        "time": stale_pos_time,
                    }
                ]
            ),
        ),
        patch.object(ex, "get_orders", AsyncMock(return_value=[])),
    ):
        res = await ex.place_order("#AAPL", "buy", 0.10, price=200.0, sl=196.0, tp=206.0)
        assert res["success"] is False


@pytest.mark.asyncio
async def test_broker_adapters_url_quote_partial_fill_and_equity_leverage():
    """Verify #ABBV URL encoding, retcode 10010 volume propagation, and 1:5 equity margin in SimulatedBrokerAdapter."""
    # 1. Remote Gateway URL quoting for '#'
    called_urls: list[str] = []

    class FakeResp:
        status = 200

        async def json(self):
            return {"symbol": "#ABBV", "bid": 180.0, "ask": 180.05}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class FakeSess:
        def get(self, url, **_):
            called_urls.append(url)
            return FakeResp()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    adapter = MT5RemoteGatewayAdapter(gateway_url="http://127.0.0.1:8080")
    fake_factory = MagicMock()
    fake_factory.get_session = AsyncMock(return_value=FakeSess())
    with patch(
        "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
        return_value=fake_factory,
    ):
        tick = await adapter.get_tick("#ABBV")
        assert tick["bid"] == 180.0
    assert called_urls == ["http://127.0.0.1:8080/tick/%23ABBV"]

    # 2. MT5LiveAdapter partial fill (10010) propagates filled volume
    mt5_cli = MagicMock()
    mt5_cli.place_order = AsyncMock(
        return_value={
            "success": True,
            "retcode": 10010,
            "ticket": 777,
            "price": 200.0,
            "volume": 0.15,
        }
    )
    live = MT5LiveAdapter(mt5_client=mt5_cli)
    ord_obj = SimpleNamespace(
        symbol="#AAPL", direction="buy", requested_volume=0.25, requested_price=200.0, order_type="market"
    )
    res_10010 = await live.submit_order(ord_obj, sl=196.0, tp=206.0)
    assert res_10010["executed_volume"] == 0.15

    # 3. SimulatedBrokerAdapter enforces 1:5 leverage cap on EQUITY_CFD even with 1:100 account leverage
    sim = SimulatedBrokerAdapter(initial_balance=10_000.0, leverage=100.0)
    sim.set_tick("#AAPL", bid=200.0, ask=200.05)
    assert sim._effective_leverage("#AAPL") == 5.0
    assert sim._effective_leverage("EURUSD") == 100.0
    eq_order = SimpleNamespace(
        symbol="#AAPL",
        direction="buy",
        requested_volume=1.0,
        requested_price=200.05,
        order_type="market",
        client_order_id="c1",
    )
    fill = await sim.submit_order(eq_order, sl=195.0, tp=208.0)
    assert fill["success"] is True
    pos = sim.positions[fill["ticket"]]
    # 1.0 lot * 100 * ~200.05 / 5 = ~$4001 margin
    assert pos["margin"] > 3900.0


@pytest.mark.asyncio
async def test_self_healing_executor_forwards_context_and_tick_snaps():
    """Verify heal_and_reexecute propagates session, account_equity, source_strategy_id, is_paper and tick-snaps stops."""
    adapter = MagicMock()
    adapter.get_positions = AsyncMock(return_value=[])
    adapter.submit_order = AsyncMock(return_value={"success": True, "ticket": 999})
    risk_gate = MagicMock()
    risk_gate.evaluate_proposal = AsyncMock(return_value=SimpleNamespace(approved=True, rejection_reasons=[]))

    healer = MT5SelfHealingExecutor(broker_adapter=adapter, risk_gate=risk_gate)
    snapped = healer._snap_price_to_tick(200.127, 0.05, 2)
    assert snapped == pytest.approx(200.15, abs=1e-6)

    order = SimpleNamespace(symbol="#AAPL", requested_volume=0.2, planned_entry_price=200.0, order_type="buy")
    healer._heal_stops = AsyncMock(return_value=(195.0, 208.0))
    dummy_session = object()
    res = await healer.heal_and_reexecute(
        order=order,
        mt5_result={"success": False, "retcode": 10016, "error": "invalid stops"},
        sl=199.99,
        tp=208.0,
        comment="SIG",
        session=dummy_session,
        account_equity=25_000.0,
        source_strategy_id="connors_rsi2_equity",
        is_paper=True,
    )
    assert res["success"] is True
    call_kw = risk_gate.evaluate_proposal.call_args
    assert call_kw.args[0] is dummy_session
    assert call_kw.args[1].metadata.get("source_strategy_id") == "connors_rsi2_equity"
    assert call_kw.kwargs["account_equity"] == 25_000.0
    assert call_kw.kwargs["is_paper"] is True


def test_data_validator_equity_hours_crypto_isolation_and_spreads():
    """Verify equity tickers avoid crypto 24/7 classification, respect ET hours, and allow equity CFD spreads."""
    assert is_crypto_symbol("#SOLV") is False
    assert is_crypto_symbol("CCL") is False
    assert is_crypto_symbol("BTCUSD") is True

    # Open session: 2026-11-03 Tue 10:00 ET = 15:00 UTC (EST = UTC-5 after Nov 1 DST)
    assert is_equity_market_closed(datetime(2026, 11, 3, 15, 0, tzinfo=timezone.utc)) is False
    # Overnight closed: 2026-11-04 Wed 02:00 ET = 07:00 UTC
    assert is_equity_market_closed(datetime(2026, 11, 4, 7, 0, tzinfo=timezone.utc)) is True
    # Thanksgiving holiday (4th Thu Nov 2026 = Nov 26) at 11:00 ET = 16:00 UTC -> closed
    assert is_equity_market_closed(datetime(2026, 11, 26, 16, 0, tzinfo=timezone.utc)) is True

    assert is_spread_acceptable("#AAPL", 200.00, 200.12) is True  # 0.06% <= 0.25%
    assert is_spread_acceptable("#AAPL", 200.00, 201.50) is False  # 0.75% > 0.25%
    assert is_spread_acceptable("XAGUSD", 30.00, 30.06) is True
    assert is_spread_acceptable("US500", 5800.0, 5801.0) is True
