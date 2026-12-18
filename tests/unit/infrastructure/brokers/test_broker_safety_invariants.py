# ==============================================================================
# File: tests/execution/test_broker_safety_invariants.py
# Description: Wave 5A behavioral & Hypothesis property invariants for broker safety
# ==============================================================================

from __future__ import annotations

import time
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from hypothesis import given, settings as hyp_settings
from hypothesis import strategies as st

from monika.domain.risk.position_math import (
    compute_risk_anchored_pnl_pct,
    quantize_price,
    quantize_volume_down,
)
from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter
from monika.infrastructure.brokers.mt5_remote_gateway_adapter import MT5RemoteGatewayAdapter
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
from monika.infrastructure.brokers.idempotency_guard import (
    IdempotencyGuard,
    IdempotencyRecord,
    IdempotencyState,
)
from monika.infrastructure.brokers.mt5.primitives import _calculate_dom_vwap
from monika.infrastructure.brokers.mt5_compat import MT5BridgeProxy


@given(
    raw=st.floats(min_value=0.25, max_value=50.0, allow_nan=False, allow_infinity=False),
    step=st.sampled_from([0.01, 0.05, 0.1, 0.25]),
)
@hyp_settings(max_examples=80, deadline=None)
def test_property_quantize_volume_down_never_rounds_up_and_aligns_to_step(raw: float, step: float):
    """Property: quantized lot volume never exceeds raw input, is bounded, and is an exact multiple of step."""
    min_vol = step
    max_vol = 20.0
    q = quantize_volume_down(raw=raw, min_vol=min_vol, max_vol=max_vol, step=step)

    assert q <= raw + 1e-12
    assert min_vol <= q <= max_vol
    ratio = Decimal(str(q)) / Decimal(str(step))
    assert ratio == ratio.to_integral_value()


@given(
    price=st.floats(min_value=0.5, max_value=5000.0, allow_nan=False, allow_infinity=False),
    tick_size=st.sampled_from([0.00001, 0.0001, 0.01, 0.05]),
)
@hyp_settings(max_examples=80, deadline=None)
def test_property_quantize_price_snaps_to_tick_and_fails_closed(price: float, tick_size: float):
    """Property: quantize_price produces finite positive values aligned to tick_size."""
    digits = len(f"{tick_size:.8f}".rstrip("0").split(".")[-1])
    snapped = quantize_price(price, tick_size=tick_size, digits=digits)
    assert snapped > 0.0
    ratio = Decimal(str(snapped)) / Decimal(str(tick_size))
    assert ratio == ratio.to_integral_value()


def test_quantize_and_risk_anchored_pnl_fail_closed():
    """Verify fail-closed guards for non-finite/negative prices, min volume, and wrong-side stops."""
    with pytest.raises(ValueError, match="below minimum volume"):
        quantize_volume_down(0.005, min_vol=0.01, max_vol=10.0, step=0.01)

    for bad_price in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            quantize_price(bad_price, tick_size=0.01, digits=2)

    assert compute_risk_anchored_pnl_pct("buy", 100.0, 102.0, None, 1.0) is None
    assert compute_risk_anchored_pnl_pct("buy", 100.0, 102.0, 101.0, 1.0) is None
    assert compute_risk_anchored_pnl_pct("buy", 100.0, 102.0, 99.0, 1.0) == 2.0
    assert compute_risk_anchored_pnl_pct("sell", 100.0, 98.0, 101.0, 1.0) == 2.0


def test_mt5_compat_rpc_host_loopback_validation(monkeypatch: pytest.MonkeyPatch):
    """Non-loopback RPyC host must fail closed unless MT5_RPYC_ALLOW_REMOTE=true."""
    monkeypatch.delenv("MT5_RPYC_ALLOW_REMOTE", raising=False)
    MT5BridgeProxy._validate_rpc_host("127.0.0.1")
    MT5BridgeProxy._validate_rpc_host("localhost")
    MT5BridgeProxy._validate_rpc_host("::1")

    with pytest.raises(ConnectionError, match="Refusing insecure non-loopback"):
        MT5BridgeProxy._validate_rpc_host("192.168.1.50")

    monkeypatch.setenv("MT5_RPYC_ALLOW_REMOTE", "true")
    MT5BridgeProxy._validate_rpc_host("192.168.1.50")


@pytest.mark.asyncio
async def test_mt5_live_adapter_cancel_order_and_simulated_reset():
    """MT5LiveAdapter.cancel_order fails closed when unsupported; SimulatedBrokerAdapter.reset resets ticket counter."""
    live = MT5LiveAdapter(mt5_client=SimpleNamespace())
    assert await live.cancel_order("12345") is False

    sim = SimulatedBrokerAdapter(initial_balance=10_000.0)
    sim._next_ticket = 999999
    sim.reset(balance=5_000.0)
    assert sim._next_ticket == 100001
    assert sim.balance == 5_000.0


@pytest.mark.asyncio
async def test_remote_gateway_account_info_no_fake_leverage_and_safe_cancel_encoding():
    """MT5RemoteGatewayAdapter omits fake 100.0 leverage when gateway payload omits it and URL-encodes IDs."""
    called_urls: list[str] = []

    class _FakeResp:
        def __init__(self, status: int, data: dict):
            self.status = status
            self._data = data

        async def json(self):
            return self._data

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class _FakeSess:
        def __init__(self):
            self.closed = False

        def get(self, url, **_):
            called_urls.append(url)
            return _FakeResp(503, {})

        def delete(self, url, **_):
            called_urls.append(url)
            return _FakeResp(200, {})

    adapter = MT5RemoteGatewayAdapter(gateway_url="http://127.0.0.1:8080")
    factory = MagicMock()
    factory.get_session = AsyncMock(return_value=_FakeSess())
    with patch(
        "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance", return_value=factory
    ):
        acc = await adapter.get_account_info()
        cancelled = await adapter.cancel_order("ord/12#abc")

    assert acc["leverage"] == 0.0
    assert cancelled is True
    assert called_urls[-1].endswith("/orders/ord%2F12%23abc")


def test_calculate_dom_vwap_walks_asks_for_buy_and_bids_for_sell():
    """L2 DOM VWAP must walk BOOK_TYPE_SELL (asks=1) for BUY and BOOK_TYPE_BUY (bids=2) for SELL."""
    book = [
        SimpleNamespace(type=1, price=1.1005, volume_dbl=1.0),  # ASK level 1
        SimpleNamespace(type=1, price=1.1010, volume_dbl=1.0),  # ASK level 2
        SimpleNamespace(type=2, price=1.1000, volume_dbl=1.0),  # BID level 1
        SimpleNamespace(type=2, price=1.0990, volume_dbl=1.0),  # BID level 2
    ]
    with (
        patch("MetaTrader5.market_book_get", return_value=book, create=True),
        patch("MetaTrader5.symbol_info", return_value=SimpleNamespace(point=0.00001, digits=5), create=True),
    ):
        buy_vwap = _calculate_dom_vwap("EURUSD", "buy", 2.0)
        sell_vwap = _calculate_dom_vwap("EURUSD", "sell", 2.0)

    assert buy_vwap["has_dom"] is True
    assert buy_vwap["vwap"] == pytest.approx(1.10075)
    assert sell_vwap["has_dom"] is True
    assert sell_vwap["vwap"] == pytest.approx(1.0995)


@pytest.mark.asyncio
async def test_idempotency_guard_require_durable_and_strict_reconcile():
    """IdempotencyGuard rejects stale/timeless matches during reconcile_with_broker and recovers exact nonce matches."""
    guard = IdempotencyGuard()
    now = time.time()
    guard._records["k_nonce"] = IdempotencyRecord(
        key="k_nonce",
        symbol="EURUSD",
        direction="BUY",
        state=IdempotencyState.IN_FLIGHT,
        nonce="abc123def4567890",
        created_at=now - 5.0,
        expires_at=now + 300.0,
    )
    guard._records["k_bad_ts"] = IdempotencyRecord(
        key="k_bad_ts",
        symbol="GBPUSD",
        direction="SELL",
        state=IdempotencyState.IN_FLIGHT,
        nonce="ff00112233445566",
        created_at=now - 5.0,
        expires_at=now + 300.0,
    )

    positions = [
        {"ticket": 5001, "symbol": "EURUSD", "type": "BUY", "comment": "m:abc123def4567890", "time": 0},
        {"ticket": 5002, "symbol": "GBPUSD", "type": "SELL", "comment": "other", "time": 0},
    ]

    class _NoSessionCtx:
        async def __aenter__(self):
            raise RuntimeError("DB down for unit test")

        async def __aexit__(self, *_):
            return False

    with patch("monika.infrastructure.database.db.get_session", return_value=_NoSessionCtx()):
        count = await guard.reconcile_with_broker(open_positions=positions)
        assert count == 1
        assert guard._records["k_nonce"].state == IdempotencyState.COMPLETED
        assert guard._records["k_nonce"].ticket == 5001
        assert guard._records["k_bad_ts"].state == IdempotencyState.IN_FLIGHT

        acquired, reason = await guard.acquire_lock("k_new", "EURUSD", "BUY", require_durable=True)
        assert acquired is False
        assert reason is not None and reason.startswith("DB_UNAVAILABLE:")


@pytest.mark.asyncio
async def test_simulated_broker_partial_close_preserves_exact_decimal_runner() -> None:
    broker = SimulatedBrokerAdapter(initial_balance=10000.0)
    broker.set_tick("XAUUSD", bid=2650.0, ask=2650.2)
    broker.positions[42] = {
        "ticket": 42,
        "symbol": "XAUUSD",
        "type": "buy",
        "volume": 0.47,
        "open_price": 2640.0,
        "sl": 2630.0,
        "tp": 2670.0,
        "margin": 1240.0,
    }
    res = await broker.close_position(42, lots=0.28)
    assert res["success"] is True
    assert res["closed_volume"] == pytest.approx(0.28)
    # 0.47 - 0.28 must equal 0.19 exactly (not IEEE-754 truncated down to 0.18)
    assert broker.positions[42]["volume"] == pytest.approx(0.19, abs=1e-6)
