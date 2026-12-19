"""Comprehensive 100% statement & branch coverage tests for non-MT5/non-EA broker modules."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from monika.core.exceptions import BrokerQueryError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

import monika.core.risk.trailing_math as trailing_math
from monika.domain.risk.position_sizing import SizingResult
import monika.infrastructure.brokers.audit_logger as audit_mod
from monika.infrastructure.brokers.audit_logger import TradeAuditLogger
import monika.infrastructure.brokers.broker_adapter as ba_mod
from monika.infrastructure.brokers.broker_adapter import (
    BrokerAdapter,
    _get_contract_size,
    _get_pip_size,
)
from monika.infrastructure.brokers.broker_factory import create_broker_adapter_from_settings
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import HeartbeatManager
from monika.infrastructure.brokers.ibkr_adapter import IBKRBrokerAdapter
from monika.infrastructure.brokers.idempotency_guard import (
    IdempotencyGuard,
    IdempotencyRecord,
    IdempotencyState,
    get_idempotency_guard,
)
from monika.infrastructure.brokers.mt5_live_adapter import MT5LiveAdapter
from monika.infrastructure.brokers.mt5_order_flow_adapter import Mt5OrderFlowAdapter
from monika.infrastructure.brokers.mt5_remote_gateway_adapter import MT5RemoteGatewayAdapter
from monika.infrastructure.brokers.rate_throttler import RateThrottler, ThrottleVerdict
from monika.infrastructure.brokers.simulated_broker_adapter import SimulatedBrokerAdapter
import monika.infrastructure.database.db as db_mod
from monika.infrastructure.database.domain_models.system import IdempotencyInFlight
from monika.infrastructure.database.models import ActivityLog, AssetAnalysis, OrderStatus, Position
import monika.infrastructure.network.http_client_factory as http_factory_mod


def _make_sizing(**overrides: Any) -> SizingResult:
    defaults: dict[str, Any] = {
        "symbol": "EURUSD",
        "direction": "buy",
        "entry_price": 1.1000,
        "stop_loss": 1.0950,
        "take_profit": 1.1100,
        "account_equity": 10000.0,
        "risk_percent": 0.5,
        "risk_amount_usd": 50.0,
        "sl_distance_price": 0.0050,
        "sl_distance_pips": 50.0,
        "pip_value_per_lot": 10.0,
        "raw_lots": 0.10,
        "recommended_lots": 0.10,
        "rr_ratio": 2.0,
        "is_valid": True,
    }
    defaults.update(overrides)
    return SizingResult(**defaults)


def _bind_real_db_session(
    monkeypatch: pytest.MonkeyPatch, db_session: AsyncSession
) -> async_sessionmaker[AsyncSession]:
    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "AsyncSessionLocal", factory)
    return factory


# ---------------------------------------------------------------------------
# 1. TradeAuditLogger (real SQLite db_session)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audit_logger_save_position_and_log_result_real_sqlite(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    analysis = AssetAnalysis(
        symbol="EURUSD",
        decision="buy",
        confidence=0.85,
        stop_loss=1.0950,
        take_profit=1.1100,
        source_strategy_id="strat_a",
        decision_source="llm",
    )
    db_session.add(analysis)
    await db_session.flush()

    sizing = _make_sizing(recommended_lots=0.10, entry_price=1.1000)

    # 1. Partial fill + trailing override without initial_sl + auto_commit=True
    pos_id_1 = await TradeAuditLogger.save_position(
        db_session,
        analysis,
        sizing,
        {"ticket": 7001, "volume": 0.05, "price": 1.1003},
        dry_run=False,
        auto_commit=True,
        trailing_override_json='{"mode":"ai_r_ratchet"}',
    )
    assert pos_id_1 is not None
    saved_pos = (await db_session.execute(select(Position).where(Position.id == pos_id_1))).scalar_one()
    assert saved_pos.partially_filled is True
    assert saved_pos.slippage_pips == 3.0
    assert json.loads(saved_pos.trailing_override_json or "{}")["initial_sl"] == 1.0950

    # 2. Unknown symbol pip fallback + trailing override WITH initial_sl + auto_commit=False
    analysis_unk = AssetAnalysis(
        symbol="UNKSYM",
        decision="sell",
        confidence=0.7,
        stop_loss=10.5,
        take_profit=9.5,
    )
    db_session.add(analysis_unk)
    await db_session.flush()
    pos_id_2 = await TradeAuditLogger.save_position(
        db_session,
        analysis_unk,
        _make_sizing(recommended_lots=0.05, entry_price=10.0),
        {"ticket": 7002, "price": 10.0005},
        dry_run=True,
        auto_commit=False,
        trailing_override_json='{"mode":"ai_r_ratchet","initial_sl":10.5}',
    )
    assert pos_id_2 is not None

    # 3. Exception inside parse_trailing_override is caught cleanly (lines 73-74), using distinct open symbol
    def _boom_parse(_raw: object) -> dict[str, object]:
        raise RuntimeError("corrupt override")

    monkeypatch.setattr(trailing_math, "parse_trailing_override", _boom_parse)
    analysis_jpy = AssetAnalysis(
        symbol="USDJPY",
        decision="buy",
        confidence=0.80,
        stop_loss=149.0,
        take_profit=152.0,
    )
    db_session.add(analysis_jpy)
    await db_session.flush()
    pos_id_3 = await TradeAuditLogger.save_position(
        db_session,
        analysis_jpy,
        _make_sizing(symbol="USDJPY", recommended_lots=0.10, entry_price=150.0),
        {"ticket": 7003, "volume": 0.10, "price": 150.00},
        auto_commit=True,
        trailing_override_json='{"mode":"ai_r_ratchet"}',
    )
    assert pos_id_3 is not None

    # 4. IntegrityError collision on duplicate mt5_ticket + non-IntegrityError + log_result on expire_on_commit=False SQLite session
    analysis_id_saved = analysis.id
    await db_session.commit()
    factory = _bind_real_db_session(monkeypatch, db_session)
    detached_analysis: Any = SimpleNamespace(
        id=analysis_id_saved,
        symbol="EURUSD",
        decision="buy",
        stop_loss=1.0950,
        take_profit=1.1100,
        source_strategy_id="strat_a",
        decision_source="llm",
    )

    async with factory() as clean_sess:
        dup_res = await TradeAuditLogger.save_position(
            clean_sess,
            detached_analysis,
            sizing,
            {"ticket": 7001, "volume": 0.10, "price": 1.1000},
            auto_commit=True,
        )
        assert dup_res is None

        with pytest.raises(IntegrityError):
            await TradeAuditLogger.save_position(
                clean_sess,
                detached_analysis,
                sizing,
                {"ticket": 7001, "volume": 0.10, "price": 1.1000},
                auto_commit=False,
            )

        # 5. Non-IntegrityError exception (auto_commit=False raises, auto_commit=True + rollback failure returns None)
        bad_sizing: Any = SimpleNamespace(recommended_lots="not-a-float", entry_price=1.0)
        with pytest.raises(ValueError):
            await TradeAuditLogger.save_position(
                clean_sess,
                detached_analysis,
                bad_sizing,
                {"ticket": 7004},
                auto_commit=False,
            )

        async def _broken_rollback() -> None:
            raise RuntimeError("rollback boom")

        with monkeypatch.context() as mp_rb:
            mp_rb.setattr(clean_sess, "rollback", _broken_rollback)
            err_res = await TradeAuditLogger.save_position(
                clean_sess,
                detached_analysis,
                bad_sizing,
                {"ticket": 7004},
                auto_commit=True,
            )
            assert err_res is None

        # 6. log_result success + failure branch (lines 159-170)
        await TradeAuditLogger.log_result(clean_sess, "trade ok", analysis_id_saved)
        logs = (await clean_sess.execute(select(ActivityLog))).scalars().all()
        assert any(item.description == "trade ok" for item in logs)

        async def _broken_commit() -> None:
            raise RuntimeError("commit boom")

        monkeypatch.setattr(clean_sess, "commit", _broken_commit)
        await TradeAuditLogger.log_result(clean_sess, "ignored fail", analysis_id_saved)
    assert isinstance(audit_mod.logger.name, str)


# ---------------------------------------------------------------------------
# 2. BrokerAdapter & helpers
# ---------------------------------------------------------------------------


class _DummyBroker(BrokerAdapter):
    def __init__(self, tick_map: dict[str, dict], positions: list[dict], close_map: dict[int, dict]):
        self.tick_map = tick_map
        self.positions = positions
        self.close_map = close_map

    async def get_tick(self, symbol: str) -> dict:
        return self.tick_map.get(symbol, {})

    async def submit_order(self, order: object, **kwargs: object) -> dict:
        return {"success": True}

    async def cancel_order(self, client_order_id: str) -> bool:
        return True

    async def get_orders(self, symbol: str | None = None) -> list[dict]:
        return []

    async def get_positions(self) -> list[dict]:
        return list(self.positions)

    async def get_account_info(self) -> dict:
        return {"balance": 1000.0}

    async def close_position(self, ticket: int, lots: float | None = None) -> dict:
        return self.close_map.get(ticket, {"success": False})


@pytest.mark.asyncio
async def test_broker_adapter_helpers_base_methods_and_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _get_pip_size("EURUSD", SimpleNamespace(point=0.00001, digits=5)) == pytest.approx(0.0001)
    assert _get_pip_size("EURUSD", SimpleNamespace(point=0.0001, digits=4)) == pytest.approx(0.0001)
    assert _get_pip_size("EURUSD", SimpleNamespace(point=True, digits=5)) == pytest.approx(0.0001)
    with pytest.raises(ValueError, match="Unknown instrument spec"):
        _get_pip_size("TOTALLY_UNKNOWN_XYZ")

    assert _get_contract_size("EURUSD", SimpleNamespace(trade_contract_size=50000)) == 50000.0
    assert _get_contract_size("EURUSD", SimpleNamespace(trade_contract_size=False)) == 100000.0
    with pytest.raises(ValueError, match="Unknown instrument spec"):
        _get_contract_size("TOTALLY_UNKNOWN_XYZ")

    broker = _DummyBroker(
        tick_map={
            "EURUSD": {"bid": 1.1000, "ask": 1.1002},
            "ERR": {"error": "down"},
        },
        positions=[{"ticket": 1, "symbol": "EURUSD"}, {"ticket": 2, "symbol": "GBPUSD"}, {"symbol": "USDJPY"}],
        close_map={1: {"success": True}, 2: {"success": False, "error": "rejected"}},
    )
    sp_err = await broker.get_spread("ERR")
    assert sp_err["spread_points"] == 0.0
    sp_empty = await broker.get_spread("NONE")
    assert sp_empty["bid"] == 0.0
    sp_ok = await broker.get_spread("EURUSD")
    assert sp_ok["spread_points"] == 2.0

    assert await broker.get_quote("EURUSD") == {"bid": 1.1000, "ask": 1.1002}
    assert await broker.get_quote("NONE") is None
    assert await broker.get_bars("EURUSD") == []
    assert await broker.get_order_book("EURUSD") == {}

    closed_res = await broker.close_all_positions()
    assert closed_res == {"closed": 1, "failed": 1, "total": 3, "errors": ["rejected"]}

    assert len(await broker.get_open_positions()) == 3
    assert len(await broker.get_open_positions("eurusd")) == 1
    assert await broker.get_current_price("EURUSD") == {"bid": 1.1000, "ask": 1.1002}
    assert await broker.ensure_connected() is True
    assert await broker.is_connected() is True

    assert create_broker_adapter_from_settings(None) is None
    assert create_broker_adapter_from_settings({"execution": {"adapter_type": "live"}}) is None
    gw = create_broker_adapter_from_settings({"execution": {"adapter_type": "remote_gateway"}})
    assert isinstance(gw, MT5RemoteGatewayAdapter)

    monkeypatch.setenv("IBKR_PORT", "4002")
    monkeypatch.setenv("IBKR_CLIENT_ID", "9")
    ibkr = create_broker_adapter_from_settings({"execution": {"adapter_type": "ibkr", "ibkr": "bad-type"}})
    assert isinstance(ibkr, IBKRBrokerAdapter)
    assert ibkr.port == 4002
    assert ibkr.client_id == 9
    ibkr_dict = create_broker_adapter_from_settings(
        {"execution": {"adapter_type": "ibkr", "ibkr": {"host": "127.0.0.1"}}}
    )
    assert isinstance(ibkr_dict, IBKRBrokerAdapter)

    monkeypatch.setenv("EXECUTION_ADAPTER", "remote_gateway")
    gw_env = create_broker_adapter_from_settings({"execution": {"adapter_type": "live"}})
    assert isinstance(gw_env, MT5RemoteGatewayAdapter)
    monkeypatch.setenv("EXECUTION_ADAPTER", "invalid_adapter")
    with pytest.raises(ValueError, match="Invalid EXECUTION_ADAPTER"):
        create_broker_adapter_from_settings({})
    monkeypatch.delenv("EXECUTION_ADAPTER", raising=False)

    from monika.infrastructure.brokers.mt5.connection import MT5ConnectionComponent

    monkeypatch.delenv("MT5_ACCOUNT", raising=False)
    monkeypatch.setenv("MT5_LOGIN", "998877")
    mt5_conn = MT5ConnectionComponent(settings={})
    assert mt5_conn.account == 998877

    assert isinstance(ba_mod.logger.name, str)


# ---------------------------------------------------------------------------
# 3. RateThrottler
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rate_throttler_full_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    assert bool(ThrottleVerdict(allowed=True, retry_after=0.0, reason="ok")) is True
    assert bool(ThrottleVerdict(allowed=False, retry_after=1.0, reason="no")) is False

    rt = RateThrottler(settings={"execution": {"rate_limiter": {"max_per_second": 1, "max_per_minute": 2}}})
    assert (await rt.check(category="emergency")).allowed is True
    assert (await rt.acquire(category="emergency")).allowed is True
    assert (await rt.check(now=100.0, category="orders")).allowed is True

    assert (await rt.acquire(now=100.0, category="orders")).allowed is True
    sec_block = await rt.check(now=100.1, category="orders")
    assert sec_block.allowed is False
    assert "Second rate limit" in sec_block.reason
    assert (await rt.acquire(now=100.1, category="orders")).allowed is False

    assert (await rt.acquire(now=102.0, category="orders")).allowed is True
    min_block = await rt.check(now=103.5, category="orders")
    assert min_block.allowed is False
    assert "Minute rate limit" in min_block.reason
    assert (await rt.acquire(now=103.5, category="orders")).allowed is False
    assert (await rt.acquire(now=103.5, category="modifications")).allowed is True

    # Advance > 60s so min_win.popleft() executes on line 86
    after_min = await rt.check(now=170.0, category="orders")
    assert after_min.allowed is True

    # Test wait_and_acquire: timeout <= 0 (allowed & blocked), immediate allowed with timeout > 0, retry then succeed, sleep_time <= 0
    await rt.reset()
    rt_fast = RateThrottler(max_per_second=1, max_per_minute=10)
    assert (await rt_fast.wait_and_acquire(timeout=5.0)).allowed is True
    await rt_fast.reset()
    assert (await rt_fast.acquire(now=10.0)).allowed is True
    with monkeypatch.context() as mp_zero:
        mp_zero.setattr(time, "monotonic", lambda: 10.0)
        assert (await rt_fast.wait_and_acquire(timeout=0.0)).allowed is False

    # Past deadline immediately on `while time.monotonic() < deadline:`
    past_vals = iter([100.0, 200.0])
    monkeypatch.setattr(time, "monotonic", lambda: next(past_vals, 200.0))
    monkeypatch.setattr(rt_fast, "acquire", AsyncMock(return_value=ThrottleVerdict(False, 0.5, "busy")))
    assert (await rt_fast.wait_and_acquire(timeout=1.0)).allowed is False

    clock_vals = iter([10.0, 10.0, 10.0, 10.2, 10.2, 12.0])
    monkeypatch.setattr(time, "monotonic", lambda: next(clock_vals, 12.0))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    acquire_calls = 0

    async def _fake_acquire(now: float | None = None, category: str = "orders") -> ThrottleVerdict:
        nonlocal acquire_calls
        acquire_calls += 1
        if acquire_calls == 1:
            return ThrottleVerdict(allowed=False, retry_after=0.1, reason="wait1")
        if acquire_calls == 2:
            return ThrottleVerdict(allowed=False, retry_after=0.1, reason="wait2")
        return ThrottleVerdict(allowed=True, retry_after=0.0, reason="ok")

    monkeypatch.setattr(rt_fast, "acquire", _fake_acquire)
    ok_wait = await rt_fast.wait_and_acquire(timeout=5.0)
    assert ok_wait.allowed is True
    assert acquire_calls == 3

    # Timeout path via sleep_time <= 0 break (line 181-182 -> 188)
    seq_vals = iter([20.0, 21.0, 22.0])  # deadline=21.5; while 21.0 < 21.5 -> sleep_time=21.5-22.0 <= 0 -> break
    monkeypatch.setattr(time, "monotonic", lambda: next(seq_vals, 25.0))
    monkeypatch.setattr(rt_fast, "acquire", AsyncMock(return_value=ThrottleVerdict(False, 0.5, "busy")))
    timed_out = await rt_fast.wait_and_acquire(timeout=1.5)
    assert timed_out.allowed is False
    assert "Timed out waiting" in timed_out.reason


# ---------------------------------------------------------------------------
# 4. Mt5OrderFlowAdapter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mt5_order_flow_adapter_full_coverage() -> None:
    none_adapter = Mt5OrderFlowAdapter(mt5_client=None, timeout_seconds=1.0)
    assert await none_adapter.check_dom_support("EURUSD") is False
    assert await none_adapter.check_dom_support("EURUSD") is False
    assert await none_adapter.fetch_dom_books("EURUSD") is None

    ok_client = SimpleNamespace(
        market_book_add=AsyncMock(return_value=True),
        market_book_get=AsyncMock(return_value=[{"price": 1.1}]),
    )
    ok_adapter = Mt5OrderFlowAdapter(mt5_client=ok_client, timeout_seconds=1.0)
    assert await ok_adapter.fetch_dom_books("EURUSD") == [{"price": 1.1}]

    ok_client.market_book_get = AsyncMock(return_value=[])
    assert await ok_adapter.fetch_dom_books("EURUSD") is None

    ok_client.market_book_get = AsyncMock(side_effect=RuntimeError("dom read err"))
    assert await ok_adapter.fetch_dom_books("EURUSD") is None

    err_client = SimpleNamespace(
        market_book_add=AsyncMock(side_effect=RuntimeError("dom sub err")),
        market_book_get=AsyncMock(),
    )
    err_adapter = Mt5OrderFlowAdapter(mt5_client=err_client)
    assert await err_adapter.check_dom_support("GBPUSD") is False

    false_client = SimpleNamespace(
        market_book_add=AsyncMock(return_value=False),
        market_book_get=AsyncMock(),
    )
    false_adapter = Mt5OrderFlowAdapter(mt5_client=false_client)
    assert await false_adapter.fetch_dom_books("USDJPY") is None


# ---------------------------------------------------------------------------
# 5. MT5RemoteGatewayAdapter
# ---------------------------------------------------------------------------


class _GwResp:
    def __init__(self, status: int, payload: object = None, text_val: str = "err") -> None:
        self.status = status
        self._payload = payload
        self._text = text_val

    async def json(self) -> object:
        return self._payload

    async def text(self) -> str:
        return self._text

    async def __aenter__(self) -> _GwResp:
        return self

    async def __aexit__(self, *_args: object) -> bool:
        return False


@pytest.mark.asyncio
async def test_mt5_remote_gateway_adapter_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    secret_obj = SimpleNamespace(get_secret_value=lambda: "secret-tok")
    gw = MT5RemoteGatewayAdapter(gateway_url="http://127.0.0.1:8080/", api_token=secret_obj, timeout=2.0)
    assert gw.api_token == "secret-tok"

    mode = {"fail": False, "status": 200}

    class _Sess:
        def _resp(self, payload: object) -> _GwResp:
            if mode["fail"]:
                raise RuntimeError("network down")
            return _GwResp(int(mode["status"]), payload, "gateway boom")

        def get(self, url: str, **_kw: object) -> _GwResp:
            if url.endswith("/health"):
                return self._resp({"ok": True})
            if "/tick/" in url:
                return self._resp(["not-a-dict"] if mode["status"] == 201 else {"bid": 1.1, "ask": 1.1002})
            if url.endswith("/orders"):
                return self._resp([{"ticket": 11}])
            if url.endswith("/positions"):
                return self._resp([{"ticket": 22, "symbol": "EURUSD"}, {"ticket": 23, "symbol": "GBPUSD"}])
            if url.endswith("/account"):
                return self._resp({"balance": 5000.0})
            return self._resp({})

        def post(self, _url: str, **_kw: object) -> _GwResp:
            return self._resp({"success": True, "ticket": 99})

        def delete(self, _url: str, **_kw: object) -> _GwResp:
            return self._resp({})

    fake_factory = SimpleNamespace(get_session=AsyncMock(return_value=_Sess()))
    monkeypatch.setattr(http_factory_mod.HttpClientFactory, "get_instance", lambda: fake_factory)

    # Happy 200 paths
    assert await gw.ensure_connected() is True
    assert (await gw.get_current_price("EURUSD"))["bid"] == 1.1
    assert (await gw.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1, "price": 1.1}))[
        "ticket"
    ] == 99
    assert await gw.cancel_order("cid_ok") is True
    assert (await gw.close_position(22, lots=0.05))["success"] is True
    assert await gw.get_orders(symbol="EURUSD") == [{"ticket": 11}]
    assert len(await gw.get_open_positions(symbol="eurusd")) == 1
    assert len(await gw.get_open_positions()) == 2
    assert (await gw.get_account_info())["balance"] == 5000.0

    # Non-200 paths (also non-dict tick payload)
    mode["status"] = 500
    assert await gw.ensure_connected() is False
    assert "error" in await gw.get_tick("EURUSD")
    assert (await gw.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1, "price": 1.1}))[
        "success"
    ] is False
    assert (await gw.close_position(22))["success"] is False
    assert await gw.get_orders() == []
    assert await gw.get_positions() == []
    assert "error" in await gw.get_account_info()

    # Non-dict JSON when status==200 branch (lines 73->77):
    mode["status"] = 200
    with monkeypatch.context() as mp_sess:
        mp_sess.setattr(
            _Sess,
            "get",
            lambda self, url, **_kw: _GwResp(200, ["not-a-dict"]),
        )
        assert "error" in await gw.get_tick("EURUSD")

    # Exception paths across all methods
    mode["fail"] = True
    assert await gw.ensure_connected() is False
    assert "error" in await gw.get_tick("EURUSD")
    assert (await gw.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.1}))["success"] is False
    assert await gw.cancel_order("cid_err") is False
    assert (await gw.close_position(22))["success"] is False
    assert await gw.get_orders() == []
    assert await gw.get_positions() == []
    assert "error" in await gw.get_account_info()


# ---------------------------------------------------------------------------
# 6. MT5LiveAdapter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mt5_live_adapter_full_coverage() -> None:
    svc = SimpleNamespace(dry_run=True, mt5=SimpleNamespace(marker="svc_mt5"))
    adapter_svc = MT5LiveAdapter(service=svc, settings={"execution": {"max_spread_multiplier": {"EURUSD": 5.0}}})
    assert adapter_svc.dry_run is True
    assert adapter_svc.mt5.marker == "svc_mt5"
    adapter_svc.dry_run = False
    adapter_svc.mt5 = SimpleNamespace(marker="override")

    lazy_adapter = MT5LiveAdapter(settings={})
    assert lazy_adapter.mt5 is not None

    # Dry-run paths (pending, market, cancel, orders, ensure_connected, close, close_all)
    dry_adapter = MT5LiveAdapter(dry_run=True)
    dry_pending = await dry_adapter.submit_order(
        {"symbol": "EURUSD", "direction": "buy", "order_type": "BUY_LIMIT", "volume": 0.1, "price": 1.08}
    )
    assert dry_pending["status"] == "accepted"
    assert dry_pending["executed_volume"] == 0.0

    dry_mkt = await dry_adapter.submit_order(
        {"symbol": "EURUSD", "direction": "buy", "order_type": "MARKET", "volume": 0.1, "price": 1.09}
    )
    assert dry_mkt["status"] == "filled"
    assert await dry_adapter.cancel_order("cid1") is True
    assert await dry_adapter.get_orders() == []
    assert await dry_adapter.ensure_connected() is True
    assert (await dry_adapter.close_position(123))["success"] is True
    assert (await dry_adapter.close_all_positions())["total"] == 0

    # Live adapter paths
    fake_mt5 = SimpleNamespace(
        is_connected=AsyncMock(return_value=True),
        get_current_price=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002}),
        get_spread=AsyncMock(return_value={"bid": 1.1000, "ask": 1.1003, "spread_points": 0.0, "spread": 0.0}),
        get_rates=AsyncMock(return_value=[{"close": 1.1}]),
        place_order=AsyncMock(return_value={"success": True, "ticket": 55, "price": 1.1001, "volume": 0.1}),
        get_orders=AsyncMock(
            return_value=[
                {"ticket": 101, "client_order_id": "cid-a", "comment": "ORD#1"},
            ]
        ),
        cancel_order=AsyncMock(return_value={"success": True}),
        get_open_positions=AsyncMock(return_value=[{"ticket": 77, "symbol": "EURUSD"}]),
        ensure_connected=AsyncMock(return_value=True),
        get_account_info=AsyncMock(return_value={"balance": 2000.0}),
        close_position=AsyncMock(return_value={"success": True, "price": 1.101, "profit": 10.0, "retcode": 10009}),
        close_all_positions=AsyncMock(return_value={"closed": 1, "failed": 0, "total": 1}),
    )
    live = MT5LiveAdapter(mt5_client=fake_mt5, dry_run=False)
    assert await live.is_connected() is True
    assert (await live.get_tick("EURUSD"))["bid"] == 1.1000
    assert (await live.get_spread("EURUSD"))["spread_points"] == 3.0
    assert await live.get_bars("EURUSD") == [{"close": 1.1}]

    # get_tick fallback to get_spread, then error dict
    fake_mt5.get_current_price = AsyncMock(return_value=None)
    tick_fb = await live.get_tick("EURUSD")
    assert tick_fb["bid"] == 1.1000
    assert tick_fb["spread"] == pytest.approx(0.0003)
    fake_mt5.get_current_price = AsyncMock(side_effect=RuntimeError("tick err"))
    assert (await live.get_tick("EURUSD"))["bid"] == 1.1000
    fake_mt5.get_spread = AsyncMock(side_effect=RuntimeError("spread err"))
    assert "error" in await live.get_tick("EURUSD")

    # get_spread with positive spread_points, then fallback to super().get_spread() when mt5.get_spread fails/missing
    fake_mt5.get_current_price = AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002})
    fake_mt5.get_spread = AsyncMock(return_value={"bid": 1.1000, "ask": 1.1002, "spread_points": 2.0})
    assert (await live.get_spread("EURUSD"))["spread_points"] == 2.0
    fake_mt5.get_spread = AsyncMock(return_value={"error": "no spread"})
    assert (await live.get_spread("EURUSD"))["spread_points"] == 2.0
    fake_mt5.get_spread = AsyncMock(side_effect=RuntimeError("sp fail"))
    assert (await live.get_spread("EURUSD"))["spread_points"] == 2.0

    # submit_order: pending accepted, partial fill (retcode 10010), rejected, no executed price
    res_pend = await live.submit_order(
        {"symbol": "EURUSD", "direction": "buy", "order_type": "LIMIT", "volume": 0.1, "price": 1.09},
        max_spread_multiplier=4.0,
    )
    assert res_pend["status"] == "accepted"

    fake_mt5.place_order = AsyncMock(
        return_value={"success": True, "ticket": 56, "price": 0.0, "volume": 0.05, "retcode": 10010}
    )
    res_part = await live.submit_order(
        {"symbol": "EURUSD", "direction": "buy", "order_type": "MARKET", "volume": 0.1, "price": 0.0}
    )
    assert res_part["status"] == "partially_filled"

    fake_mt5.place_order = AsyncMock(return_value={"success": False, "error": "no money"})
    res_rej = await live.submit_order(
        {"symbol": "EURUSD", "direction": "buy", "order_type": "MARKET", "volume": 0.1, "price": 1.1}
    )
    assert res_rej["status"] == "rejected"

    # cancel_order: matched cid, numeric fallback, unparseable returning False, bool return, exception
    assert await live.cancel_order("cid-a") is True
    assert await live.cancel_order("999") is True
    assert await live.cancel_order("not-an-int") is False
    fake_mt5.cancel_order = AsyncMock(return_value=True)
    assert await live.cancel_order("101") is True
    fake_mt5.cancel_order = AsyncMock(side_effect=RuntimeError("cancel err"))
    assert await live.cancel_order("101") is False

    # close_position with pnl vs profit and exception
    assert (await live.close_position(77))["pnl"] == 10.0
    fake_mt5.close_position = AsyncMock(side_effect=RuntimeError("close err"))
    assert (await live.close_position(77))["success"] is False

    # close_all_positions delegation + super() fallback
    assert (await live.close_all_positions())["closed"] == 1
    assert await live.get_orders() == [{"ticket": 101, "client_order_id": "cid-a", "comment": "ORD#1"}]
    assert len(await live.get_open_positions("EURUSD")) == 1
    assert len(await live.get_positions()) == 1
    assert await live.ensure_connected() is True
    assert await live.get_account_info() == {"balance": 2000.0}

    # Missing methods + exception fallbacks on minimal client
    minimal = SimpleNamespace(
        is_connected=AsyncMock(side_effect=RuntimeError("down")),
        get_current_price=AsyncMock(return_value={"bid": 1.1, "ask": 1.1002}),
        get_rates=AsyncMock(side_effect=RuntimeError("bars err")),
        get_open_positions=AsyncMock(side_effect=RuntimeError("pos err")),
        get_account_info=AsyncMock(side_effect=RuntimeError("acc err")),
    )
    min_live = MT5LiveAdapter(mt5_client=minimal, dry_run=False)
    assert await min_live.is_connected() is False
    assert (await min_live.get_spread("EURUSD"))["spread_points"] == 2.0
    assert await min_live.cancel_order("123") is False
    assert await min_live.get_bars("EURUSD") == []
    assert await min_live.get_orders() == []
    with pytest.raises(BrokerQueryError):
        await min_live.get_open_positions()
    with pytest.raises(BrokerQueryError):
        await min_live.get_positions()
    assert await min_live.ensure_connected() is True
    with pytest.raises(BrokerQueryError):
        await min_live.get_account_info()
    with pytest.raises(BrokerQueryError):
        await min_live.close_all_positions()

    failing_conn = SimpleNamespace(
        ensure_connected=AsyncMock(side_effect=RuntimeError("conn err")),
        get_orders=AsyncMock(side_effect=RuntimeError("orders err")),
    )
    fc_live = MT5LiveAdapter(mt5_client=failing_conn, dry_run=False)
    assert await fc_live.ensure_connected() is False
    with pytest.raises(BrokerQueryError):
        await fc_live.get_orders()


# ---------------------------------------------------------------------------
# 7. SimulatedBrokerAdapter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_simulated_broker_adapter_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = SimulatedBrokerAdapter(
        initial_balance=10000.0,
        leverage=100.0,
        atr_slippage_pips=0.5,
        fill_latency_ms=1.0,
    )
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    sim.reset(balance=10000.0)
    sim.reset()
    assert sim.balance == 10000.0

    # Default get_tick + non-default mid symbol (AUDUSD -> mid 1.0000)
    aud_tick = await sim.get_tick("AUDUSD")
    assert aud_tick["bid"] < aud_tick["ask"]

    # Invalid direction & volume
    bad_dir = await sim.submit_order({"symbol": "EURUSD", "direction": "hold", "volume": 0.1})
    assert bad_dir["success"] is False
    bad_vol = await sim.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.0})
    assert bad_vol["success"] is False

    # Sell order + partial_fill_ratio where raw_partial < min_vol (line 206) + equity CFD leverage (5.0)
    sell_res = await sim.submit_order(
        {"symbol": "EURUSD", "direction": "sell", "volume": 0.01, "price": 1.0850},
        partial_fill_ratio=0.1,
    )
    assert sell_res["success"] is True

    # Buy order with pre-existing mt5_ticket (224->227) & position on symbol not in current_prices for _compute_account_info_sync
    order_with_ticket = SimpleNamespace(
        symbol="GBPUSD",
        direction="buy",
        order_type="MARKET",
        requested_volume=0.10,
        requested_price=1.2700,
        client_order_id="cid_pre",
        mt5_ticket=555001,
    )
    buy_res = await sim.submit_order(order_with_ticket)
    assert buy_res["ticket"] == 555001
    sim.positions[555002] = {"ticket": 555002, "symbol": "USDJPY", "type": "buy", "volume": 0.01, "open_price": 155.0}
    sim.current_prices.pop("USDJPY", None)
    sync_acc = sim._compute_account_info_sync()
    assert sync_acc["balance"] == 10000.0
    del sim.positions[555002]

    # Margin call rejection (order with & without status attr)
    sim_poor = SimulatedBrokerAdapter(initial_balance=1.0, leverage=1.0)
    plain_order: Any = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        order_type="MARKET",
        requested_volume=1.0,
        requested_price=1.0850,
        client_order_id="cid_poor",
    )
    rej_plain = sim_poor._fill_order_internal(plain_order, {"bid": 1.0850, "ask": 1.0852})
    assert rej_plain["success"] is False

    status_order: Any = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        order_type="MARKET",
        requested_volume=1.0,
        requested_price=1.0850,
        client_order_id="cid_poor2",
        status=OrderStatus.SUBMITTED,
    )
    rej_status = sim_poor._fill_order_internal(status_order, {"bid": 1.0850, "ask": 1.0852})
    assert rej_status["success"] is False
    assert status_order.status == OrderStatus.REJECTED

    # Equity CFD effective leverage + account info / positions
    assert sim._effective_leverage("AAPL.US") == 5.0
    pos_list = await sim.get_positions()
    assert len(pos_list) == 2
    acc_info = await sim.get_account_info()
    assert acc_info["margin"] > 0.0

    # Pending orders: LIMIT buy/sell, STOP buy/sell + check_pending_orders branches
    sim.set_tick("EURUSD", bid=1.0850, ask=1.0852)
    await sim.submit_order(
        {
            "symbol": "EURUSD",
            "direction": "sell",
            "order_type": "LIMIT",
            "volume": 0.1,
            "price": 1.0900,
            "client_order_id": "p_sl",
        }
    )
    await sim.submit_order(
        {
            "symbol": "EURUSD",
            "direction": "buy",
            "order_type": "STOP",
            "volume": 0.1,
            "price": 1.0900,
            "client_order_id": "p_bs",
        }
    )
    await sim.submit_order(
        {
            "symbol": "EURUSD",
            "direction": "sell",
            "order_type": "STOP",
            "volume": 0.1,
            "price": 1.0800,
            "client_order_id": "p_ss",
        }
    )
    await sim.submit_order(
        {
            "symbol": "GBPUSD",
            "direction": "buy",
            "order_type": "LIMIT",
            "volume": 0.1,
            "price": 1.2500,
            "client_order_id": "p_bl",
        }
    )

    assert len(await sim.get_orders(symbol="EURUSD")) == 3
    # Symbol filter skip & missing tick skip
    del sim.current_prices["GBPUSD"]
    assert sim.check_pending_orders(symbol="GBPUSD") == []
    # Cancel by key & by mt5_ticket mismatch & not found
    assert await sim.cancel_order("p_bl") is True
    p_sl_ticket = sim.pending_orders["p_sl"].mt5_ticket
    sim.pending_orders["custom_k"] = sim.pending_orders.pop("p_sl")
    assert await sim.cancel_order(p_sl_ticket) is True
    assert await sim.cancel_order("nonexistent") is False

    # Partial fill pending then full fill pending, plus margin failure on pending
    sim.set_tick("EURUSD", bid=1.0910, ask=1.0912)  # triggers p_bs (STOP buy @ 1.0900)
    assert "p_bs" not in sim.pending_orders

    sim.pending_orders["p_part"] = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        order_type="LIMIT",
        requested_volume=0.20,
        filled_volume=0.0,
        requested_price=1.0950,
        client_order_id="p_part",
        status=OrderStatus.SUBMITTED,
    )
    sim.pending_order_kwargs["p_part"] = {"partial_fill_ratio": 0.5}
    sim.set_tick("EURUSD", bid=1.0940, ask=1.0942)  # partial 0.10 -> remains in pending_orders
    assert "p_part" in sim.pending_orders
    sim.set_tick("EURUSD", bid=1.0940, ask=1.0942)  # second 0.10 -> filled >= 0.20 -> removed
    assert "p_part" not in sim.pending_orders

    # Sell limit trigger + margin fail on pending
    sim.pending_orders["p_sell_lim"] = SimpleNamespace(
        symbol="EURUSD",
        direction="sell",
        order_type="LIMIT",
        requested_volume=0.05,
        filled_volume=0.0,
        requested_price=1.0930,
        client_order_id="p_sell_lim",
        status=OrderStatus.SUBMITTED,
    )
    sim.set_tick("EURUSD", bid=1.0935, ask=1.0937)
    assert "p_sell_lim" not in sim.pending_orders

    sim.pending_orders["p_fail"] = SimpleNamespace(
        symbol="EURUSD",
        direction="sell",
        order_type="STOP",
        requested_volume=500.0,
        filled_volume=0.0,
        requested_price=1.0950,
        client_order_id="p_fail",
        status=OrderStatus.SUBMITTED,
    )
    sim.set_tick("EURUSD", bid=1.0940, ask=1.0942)
    assert "p_fail" not in sim.pending_orders

    # Unfilled LIMIT sell (287->295 False), unknown pending order_type (289->295 False),
    # immediately marketable LIMIT sell & STOP sell (355->363, 360->363), and fill_latency_ms == 0 (321->324)
    sim.pending_orders["p_sl_wait"] = SimpleNamespace(
        symbol="EURUSD",
        direction="sell",
        order_type="LIMIT",
        requested_volume=0.01,
        filled_volume=0.0,
        requested_price=1.2000,
        client_order_id="p_sl_wait",
        status=OrderStatus.SUBMITTED,
    )
    sim.pending_orders["p_other"] = SimpleNamespace(
        symbol="EURUSD",
        direction="buy",
        order_type="OTHER",
        requested_volume=0.01,
        filled_volume=0.0,
        requested_price=1.0900,
        client_order_id="p_other",
        status=OrderStatus.SUBMITTED,
    )
    assert sim.check_pending_orders(symbol="EURUSD") == []
    sim.pending_orders.pop("p_sl_wait", None)
    sim.pending_orders.pop("p_other", None)

    assert (
        await sim.submit_order(
            {"symbol": "EURUSD", "direction": "sell", "order_type": "LIMIT", "volume": 0.01, "price": 1.0500}
        )
    )["status"] == "filled"
    assert (
        await sim.submit_order(
            {"symbol": "EURUSD", "direction": "sell", "order_type": "STOP", "volume": 0.01, "price": 1.1500}
        )
    )["status"] == "filled"

    sim_no_delay = SimulatedBrokerAdapter(initial_balance=10000.0, fill_latency_ms=0.0)
    assert (await sim_no_delay.submit_order({"symbol": "EURUSD", "direction": "buy", "volume": 0.01, "price": 1.1000}))[
        "success"
    ] is True

    # close_position error branches & partial closes
    assert (await sim.close_position(999999))["success"] is False
    t_open = next(iter(sim.positions.keys()))
    assert (await sim.close_position(t_open, lots=-1.0))["success"] is False
    bad_lots: Any = "bad"
    assert (await sim.close_position(t_open, lots=bad_lots))["success"] is False

    # Partial close leaving >= min_vol (0.10 -> close 0.05 -> remains 0.05)
    t_01 = next(k for k, v in sim.positions.items() if v["volume"] >= 0.10)
    part_close = await sim.close_position(t_01, lots=0.05)
    assert part_close["success"] is True
    # Partial close leaving < min_vol (0.05 -> close 0.045 -> rem 0.005 < 0.01 -> deleted via ValueError branch)
    tiny_close = await sim.close_position(t_01, lots=0.045)
    assert tiny_close["success"] is True
    assert t_01 not in sim.positions

    # close_all_positions including failure branch
    orig_close = sim.close_position
    tickets_now = list(sim.positions.keys())
    fail_target = tickets_now[0]

    async def _flaky_close(ticket: int, lots: float | None = None) -> dict:
        if ticket == fail_target:
            return {"success": False, "error": "sim fail"}
        return await orig_close(ticket, lots=lots)

    monkeypatch.setattr(sim, "close_position", _flaky_close)
    close_all_res = await sim.close_all_positions()
    assert close_all_res["failed"] == 1


# ---------------------------------------------------------------------------
# 8. IdempotencyGuard (real SQLite db_session)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_idempotency_guard_full_coverage_real_sqlite(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    IdempotencyGuard.reset()
    factory = _bind_real_db_session(monkeypatch, db_session)

    # Key generation modes
    k_prop = IdempotencyGuard.generate_key("eurusd", "buy", 1.1, proposal_id="p1")
    k_aid = IdempotencyGuard.generate_key("eurusd", "buy", 1.1, analysis_id=42)
    k_quant = IdempotencyGuard.generate_key("eurusd", "buy", 1.1)
    assert len({k_prop, k_aid, k_quant}) == 3

    guard = IdempotencyGuard.get_instance()

    # Memory expired cleanup + FAILED memory record can be re-acquired
    guard._records["expired_k"] = IdempotencyRecord(
        key="expired_k",
        symbol="EURUSD",
        direction="BUY",
        state=IdempotencyState.IN_FLIGHT,
        expires_at=time.time() - 10.0,
    )
    guard._records["failed_k"] = IdempotencyRecord(
        key="failed_k",
        symbol="EURUSD",
        direction="BUY",
        state=IdempotencyState.FAILED,
        expires_at=time.time() + 60.0,
    )
    ok_fail_cooldown, reason_fail_cd = await guard.acquire_lock("failed_k", "EURUSD", "BUY")
    assert ok_fail_cooldown is False
    assert "FAILED cooldown" in (reason_fail_cd or "")
    assert "expired_k" not in guard._records

    # Once FAILED cooldown expires, re-acquisition succeeds
    guard._records["failed_k"].expires_at = time.time() - 1.0
    ok_fail_reacq, _ = await guard.acquire_lock("failed_k", "EURUSD", "BUY", metadata={"nonce": "abcd1234ef"})
    assert ok_fail_reacq is True

    # In-memory IN_FLIGHT and COMPLETED blocks
    ok_dup, reason_dup = await guard.acquire_lock("failed_k", "EURUSD", "BUY")
    assert ok_dup is False
    assert "IN_FLIGHT" in (reason_dup or "")

    await guard.mark_completed("failed_k", ticket=8888, metadata={"extra": 1})
    ok_comp, reason_comp = await guard.acquire_lock("failed_k", "EURUSD", "BUY")
    assert ok_comp is False
    assert "COMPLETED" in (reason_comp or "")

    # DB-level IN_FLIGHT & COMPLETED hydration (also tests SQLite naive datetime normalization!)
    guard._records.clear()
    ok_db_comp, reason_db_comp = await guard.acquire_lock("failed_k", "EURUSD", "BUY")
    assert ok_db_comp is False
    assert "already COMPLETED" in (reason_db_comp or "")

    now_dt = datetime.now(timezone.utc)
    async with factory() as s:
        s.add(
            IdempotencyInFlight(
                idempotency_key="db_inflight",
                symbol="GBPUSD",
                action="SELL",
                status=IdempotencyState.IN_FLIGHT.value,
                ticket=None,
                nonce="nonce1234",
                payload_hash="h1",
                created_at=now_dt,
                expires_at=now_dt + timedelta(seconds=120),
            )
        )
        s.add(
            IdempotencyInFlight(
                idempotency_key="db_expired",
                symbol="GBPUSD",
                action="SELL",
                status=IdempotencyState.IN_FLIGHT.value,
                ticket=None,
                nonce=None,
                payload_hash="h2",
                created_at=now_dt - timedelta(seconds=120),
                expires_at=now_dt - timedelta(seconds=10),
            )
        )
        await s.commit()

    ok_db_inf, reason_db_inf = await guard.acquire_lock("db_inflight", "GBPUSD", "SELL")
    assert ok_db_inf is False
    assert "IN_FLIGHT in database" in (reason_db_inf or "")

    # Overwriting expired DB row (lines 184-192)
    ok_db_exp, _ = await guard.acquire_lock("db_expired", "GBPUSD", "SELL", metadata={"nonce": "new_nonce1"})
    assert ok_db_exp is True

    # mark_completed on unknown key (creates memory + DB row)
    await guard.mark_completed("brand_new_k", ticket=9001, metadata={"src": "test"})
    assert guard._records["brand_new_k"].ticket == 9001

    # mark_failed on existing & nonexistent key, then release_lock on existing & nonexistent key
    await guard.mark_failed("db_expired", "timeout")
    await guard.mark_failed("missing_key", "err")
    await guard.release_lock("db_expired")
    await guard.release_lock("missing_key")

    # reconcile_with_broker: DB hydration (new & already-in-memory), COMPLETED skip, ticket & nonce matching,
    # falsy ticket nonce match (413->409), and DB row missing (435->433)
    guard._records.clear()
    guard._records["completed_skip"] = IdempotencyRecord(
        key="completed_skip", symbol="EURUSD", direction="BUY", state=IdempotencyState.COMPLETED, ticket=1
    )
    guard._records["mem_ticket"] = IdempotencyRecord(
        key="mem_ticket", symbol="EURUSD", direction="BUY", state=IdempotencyState.IN_FLIGHT, ticket=3333
    )
    guard._records["mem_nonce"] = IdempotencyRecord(
        key="mem_nonce", symbol="EURUSD", direction="BUY", state=IdempotencyState.IN_FLIGHT, nonce="abcd9999"
    )
    # Put db_inflight in memory too so `if row.idempotency_key not in self._records` takes False branch
    guard._records["db_inflight"] = IdempotencyRecord(
        key="db_inflight",
        symbol="GBPUSD",
        direction="SELL",
        state=IdempotencyState.IN_FLIGHT,
        nonce="nonce1234",
    )
    async with factory() as s:
        s.add(
            IdempotencyInFlight(
                idempotency_key="db_only_hydrate",
                symbol="XAUUSD",
                action="BUY",
                status=IdempotencyState.IN_FLIGHT.value,
                ticket=4444,
                nonce=None,
                payload_hash="h3",
                created_at=now_dt,
                expires_at=now_dt + timedelta(seconds=60),
            )
        )
        await s.commit()

    rec_count = await guard.reconcile_with_broker(
        open_positions=[
            {"ticket": 4444, "symbol": "XAUUSD"},
            {"ticket": 0, "comment": "m:abcd9999"},
            {"ticket": 5555, "comment": "m:abcd9999"},
        ],
        pending_orders=[{"ticket": 3333, "symbol": "EURUSD"}, {"symbol": "NO_TICKET"}],
    )
    assert rec_count == 3

    # IntegrityError conflict branch (lines 209-211)
    class _ConflictSess:
        async def connection(self, **_kw: object) -> None:
            return None

        async def execute(self, *_a: object, **_kw: object) -> object:
            return SimpleNamespace(scalar_one_or_none=lambda: None)

        def add(self, _obj: object) -> None:
            return None

        async def commit(self) -> None:
            raise IntegrityError("stmt", {}, RuntimeError("unique"))

        async def rollback(self) -> None:
            return None

        async def __aenter__(self) -> _ConflictSess:
            return self

        async def __aexit__(self, *_a: object) -> bool:
            return False

    monkeypatch.setattr(db_mod, "AsyncSessionLocal", lambda: _ConflictSess())
    ok_int, reason_int = await guard.acquire_lock("int_err", "EURUSD", "BUY")
    assert ok_int is False
    assert "conflict" in (reason_int or "")

    # DB unavailable branches across acquire_lock, mark_completed, mark_failed, release_lock, reconcile_with_broker
    class _BrokenSessionMaker:
        def __call__(self) -> object:
            raise RuntimeError("db offline")

    monkeypatch.setattr(db_mod, "AsyncSessionLocal", _BrokenSessionMaker())
    ok_req_dur, reason_dur = await guard.acquire_lock("dur_fail", "EURUSD", "BUY", require_durable=True)
    assert ok_req_dur is False
    assert "DB_UNAVAILABLE" in (reason_dur or "")

    ok_opt_dur, _ = await guard.acquire_lock("opt_fail", "EURUSD", "BUY", require_durable=False)
    assert ok_opt_dur is True

    await guard.mark_completed("opt_fail", ticket=7777)
    assert guard._records["opt_fail"].metadata.get("needs_reconcile") is True
    await guard.mark_failed("opt_fail", "err")
    await guard.release_lock("opt_fail")

    guard._records["rec_persist_fail"] = IdempotencyRecord(
        key="rec_persist_fail", symbol="EURUSD", direction="BUY", state=IdempotencyState.IN_FLIGHT, ticket=9999
    )
    assert await guard.reconcile_with_broker([{"ticket": 9999}]) == 1
    assert guard._records["rec_persist_fail"].metadata.get("needs_reconcile") is True

    # Reconcile with IN_FLIGHT record whose nonce is < 8 chars and no matching ticket -> skips & unmatched_records (407->418, 426->445)
    guard._records.clear()
    guard._records["short_nonce"] = IdempotencyRecord(
        key="short_nonce", symbol="EURUSD", direction="BUY", state=IdempotencyState.IN_FLIGHT, nonce="abc"
    )
    assert await guard.reconcile_with_broker([], []) == 0

    # PostgreSQL dialect mock: .with_for_update() (line 152), tz-aware DB timestamps (157->159, 168->170), and row without nonce attr (188->190)
    aware_now = datetime.now(timezone.utc)
    pg_bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    pg_row_no_nonce = SimpleNamespace(
        idempotency_key="pg_no_nonce",
        symbol="EURUSD",
        action="BUY",
        status=IdempotencyState.FAILED.value,
        ticket=None,
        payload_hash="h",
        created_at=aware_now,
        expires_at=aware_now - timedelta(seconds=10),
    )
    pg_row_aware_active = SimpleNamespace(
        idempotency_key="pg_active",
        symbol="EURUSD",
        action="BUY",
        status=IdempotencyState.IN_FLIGHT.value,
        ticket=None,
        nonce="pg_nonce_1234",
        payload_hash="h",
        created_at=aware_now,
        expires_at=aware_now + timedelta(seconds=60),
    )

    class _PgSession:
        def __init__(self, row: object) -> None:
            self.bind = pg_bind
            self._row = row

        async def connection(self, **_kw: object) -> None:
            return None

        async def execute(self, *_a: object, **_kw: object) -> object:
            return SimpleNamespace(scalar_one_or_none=lambda: self._row)

        async def commit(self) -> None:
            return None

        async def __aenter__(self) -> _PgSession:
            return self

        async def __aexit__(self, *_a: object) -> bool:
            return False

    monkeypatch.setattr(db_mod, "AsyncSessionLocal", lambda: _PgSession(pg_row_no_nonce))
    ok_pg1, _ = await guard.acquire_lock("pg_no_nonce", "EURUSD", "BUY")
    assert ok_pg1 is True

    monkeypatch.setattr(db_mod, "AsyncSessionLocal", lambda: _PgSession(pg_row_aware_active))
    ok_pg2, reason_pg2 = await guard.acquire_lock("pg_active", "EURUSD", "BUY")
    assert ok_pg2 is False
    assert "IN_FLIGHT" in (reason_pg2 or "")

    assert get_idempotency_guard() is guard
    IdempotencyGuard.reset()


# ---------------------------------------------------------------------------
# 9. HeartbeatManager future clock-skew fail-closed branch (lines 208-211)
# ---------------------------------------------------------------------------


def test_heartbeat_writer_future_clock_skew_fails_closed(tmp_path) -> None:
    mgr = HeartbeatManager(mt5_common_path=str(tmp_path))
    future_ts = int(time.time()) + 300
    mgr.ea_heartbeat_file.write_text(f"{future_ts}|magic=20250101", encoding="utf-8")
    alive, stale = mgr.check_ea_alive()
    assert alive is False
    assert stale < -30
    assert "clock skewed into future" in (mgr.last_failure_reason or "")
