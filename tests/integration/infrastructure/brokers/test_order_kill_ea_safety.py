"""Regression tests for Phase P0b: Order Safety, Rust C-ABI Fail-Closed, /kill Latch-First, and EA Arming."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from monika.application.agent.estop import disarm_estop, is_estop_active
from monika.application.execution.service.self_healing_executor import MT5SelfHealingExecutor
from monika.core.native import rust_bridge
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import HeartbeatManager
from monika.infrastructure.brokers.idempotency_guard import IdempotencyGuard


@pytest.fixture(autouse=True)
def _reset_estop():
    disarm_estop()
    yield
    disarm_estop()


@pytest.mark.asyncio
async def test_self_healing_refuses_retry_on_timeout_and_disconnect():
    adapter = MagicMock()
    adapter.get_positions = AsyncMock(return_value=[])
    adapter.submit_order = AsyncMock(return_value={"success": True, "ticket": 999})
    healer = MT5SelfHealingExecutor(broker_adapter=adapter)

    order = SimpleNamespace(symbol="EURUSD", requested_volume=0.1, order_type="buy", client_order_id="cid_1")
    res = await healer.heal_and_reexecute(
        order=order,
        mt5_result={"success": False, "retcode": 10011, "error": "Request timeout waiting for broker"},
        sl=1.0800,
        tp=1.0950,
        comment="monika_test_order_long_comment_exceeding",
    )
    assert res["success"] is False
    adapter.get_positions.assert_awaited_once()
    adapter.submit_order.assert_not_awaited()


@pytest.mark.asyncio
async def test_self_healing_routes_repair_through_gates_and_bounds_comment():
    adapter = MagicMock()
    adapter.get_positions = AsyncMock(return_value=[])
    adapter.submit_order = AsyncMock(return_value={"success": True, "ticket": 12345})

    effect_gate = MagicMock()
    effect_gate.check_and_record = AsyncMock(return_value=(True, "ok"))

    risk_gate = MagicMock()
    risk_gate.evaluate_proposal = AsyncMock(return_value=SimpleNamespace(approved=True, rejection_reasons=[]))

    healer = MT5SelfHealingExecutor(broker_adapter=adapter, risk_gate=risk_gate, effect_gate=effect_gate)

    order = SimpleNamespace(
        symbol="EURUSD",
        requested_volume=0.1,
        planned_entry_price=1.0850,
        order_type="buy",
        idempotency_key="base_key_1",
    )
    res = await healer.heal_and_reexecute(
        order=order,
        mt5_result={"success": False, "retcode": 10016, "error": "Invalid stops"},
        sl=1.0849,
        tp=1.0950,
        comment="very_long_monika_comment_string_12345",
    )
    assert res["success"] is False
    assert res["retcode"] == 10016
    assert order.idempotency_key == "base_key_1"
    adapter.get_positions.assert_awaited_once()
    adapter.submit_order.assert_not_awaited()


def test_self_healing_snap_volume_fails_closed_below_min_lot():
    snapped = MT5SelfHealingExecutor._snap_volume_down(0.004, 0.01, 100.0, 0.01)
    assert snapped is None


def test_rust_bridge_fails_closed_without_python_fallback_on_c_error():
    from monika.core.native import _ffi_loader

    fake_lib = MagicMock()
    fake_lib.monika_risk_calculate_lots_f64 = MagicMock(return_value=-1)
    fake_lib.monika_risk_validate_sl_tp_f64 = MagicMock(return_value=-2)

    prev_init = _ffi_loader._LIB_INITIALIZED
    prev_inst = _ffi_loader._LIB_INSTANCE
    try:
        _ffi_loader._LIB_INITIALIZED = True
        _ffi_loader._LIB_INSTANCE = fake_lib
        lots = rust_bridge.risk_calculate_lots_f64(10000.0, 1.0, 20.0, 10.0, 0.01, 0.01, 5.0)
        sl_tp = rust_bridge.risk_validate_sl_tp_f64(1, 1.1000, 1.0950, 1.1100, 0.0001)
    finally:
        _ffi_loader._LIB_INITIALIZED = prev_init
        _ffi_loader._LIB_INSTANCE = prev_inst

    assert lots is None
    assert sl_tp is None


@pytest.mark.asyncio
async def test_kill_endpoint_latches_estop_and_flag_before_broker_timeout(
    tmp_path: Path, db_session, monkeypatch: pytest.MonkeyPatch
):
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as database_db
    from monika.infrastructure.database.models import SystemConfig
    from monika.interfaces.dashboard.rbac import Role
    from monika.interfaces.dashboard.routes.trading_endpoints.actions import actions_router

    app = FastAPI()

    @app.middleware("http")
    async def inject_admin(request, call_next):
        request.state.role = Role.ADMIN
        return await call_next(request)

    app.include_router(actions_router)

    # 1. Unbound executor -> 503, but ESTOP and kill_switch.flag are STILL latched!
    deps: dict[str, object] = {"execution_service": None, "position_guardian": None}

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)

    # Warm SQLAlchemy query compilation and port resolution prior to the 40ms emergency DB budget
    await db_session.execute(select(SystemConfig).limit(1))
    await db_session.rollback()

    with (
        patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.actions.get_dashboard_dependency",
            side_effect=lambda name: deps.get(name),
        ),
        patch("monika.core.paths.DATA_DIR", tmp_path),
        patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.actions.broadcast_live_event",
            new_callable=AsyncMock,
        ),
    ):
        transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            resp = await client.post("/api/v1/kill")
            assert resp.status_code == 503
            assert is_estop_active() is True
            assert (tmp_path / "kill_switch.flag").exists()
            row = (
                await db_session.execute(select(SystemConfig).where(SystemConfig.key == "kill_switch"))
            ).scalar_one_or_none()
            assert row is not None and row.value == "true"

            # 2. Slow/hanging broker timeout -> 504 with ESTOP + flag already latched
            disarm_estop()
            (tmp_path / "kill_switch.flag").unlink()

            async def _hang(_reason: str):
                await asyncio.Event().wait()
                return {}

            deps["execution_service"] = SimpleNamespace(kill_switch=_hang)
            with patch(
                "monika.interfaces.dashboard.routes.trading_endpoints.actions.asyncio.timeout",
                side_effect=asyncio.TimeoutError,
            ):
                resp2 = await client.post("/api/v1/kill")
                assert resp2.status_code == 504
                assert is_estop_active() is True
                assert (tmp_path / "kill_switch.flag").exists()


def test_ea_startup_arming_and_heartbeat_writer_halt(tmp_path: Path):
    ea_path = Path("D:/monika/src/monika/infrastructure/brokers/ea_bridge/AIAgent_EA.mq5")
    ea_text = ea_path.read_text(encoding="utf-8")
    assert "datetime eaInitTime" in ea_text
    assert "eaInitTime = TimeGMT();" in ea_text
    assert "(lastHeartbeatTime > 0) ? lastHeartbeatTime : eaInitTime" in ea_text

    hb = HeartbeatManager(mt5_common_path=str(tmp_path))
    hb._running = True
    with patch(
        "monika.infrastructure.brokers.ea_bridge.heartbeat_writer.atomic_write_text",
        side_effect=PermissionError("locked"),
    ):
        for _ in range(3):
            hb._write_heartbeat()
    assert is_estop_active() is True
    assert hb._running is False


@pytest.mark.asyncio
async def test_idempotency_guard_memory_and_key_generation(db_session, monkeypatch: pytest.MonkeyPatch):
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as database_db

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)

    IdempotencyGuard.reset()
    guard = IdempotencyGuard.get_instance()
    key = IdempotencyGuard.generate_key("EURUSD", "BUY", 1.0850, proposal_id="p_123")
    ok, err = await guard.acquire_lock(key, "EURUSD", "BUY")
    assert ok is True
    assert err is None

    ok2, err2 = await guard.acquire_lock(key, "EURUSD", "BUY")
    assert ok2 is False
    assert err2 is not None and "IN_FLIGHT" in err2
    await guard.mark_completed(key, ticket=55555)
    ok3, err3 = await guard.acquire_lock(key, "EURUSD", "BUY")
    assert ok3 is False
    assert err3 is not None and "55555" in err3
    IdempotencyGuard.reset()
