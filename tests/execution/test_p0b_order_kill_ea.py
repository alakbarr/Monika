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
    healer._heal_stops = AsyncMock(return_value=(1.0790, 1.0960))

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
    assert res["success"] is True
    assert order.idempotency_key == "base_key_1:h1"
    effect_gate.check_and_record.assert_awaited_once()
    risk_gate.evaluate_proposal.assert_awaited_once()
    submitted_comment = adapter.submit_order.call_args.kwargs["comment"]
    assert len(submitted_comment) <= 31


@pytest.mark.asyncio
async def test_self_healing_snap_volume_fails_closed_below_min_lot():
    adapter = MagicMock()
    healer = MT5SelfHealingExecutor(broker_adapter=adapter)
    fake_info = SimpleNamespace(volume_min=0.01, volume_max=100.0, volume_step=0.01)

    with patch("MetaTrader5.symbol_info", return_value=fake_info):
        snapped = await healer._snap_volume("EURUSD", 0.004)
    assert snapped is None


def test_rust_bridge_fails_closed_without_python_fallback_on_c_error():
    fake_lib = MagicMock()
    fake_lib.monika_risk_calculate_lots_f64 = MagicMock(return_value=-1)
    fake_lib.monika_risk_validate_sl_tp_f64 = MagicMock(return_value=-2)

    with patch.object(rust_bridge, "_load_library", return_value=fake_lib):
        lots = rust_bridge.risk_calculate_lots_f64(10000.0, 1.0, 20.0, 10.0, 0.01, 0.01, 5.0)
        sl_tp = rust_bridge.risk_validate_sl_tp_f64(1, 1.1000, 1.0950, 1.1100, 0.0001)

    assert lots is None
    assert sl_tp is None


def test_kill_endpoint_latches_estop_and_flag_before_broker_timeout(tmp_path: Path):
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

    mock_session = MagicMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    mock_session.commit = AsyncMock()

    mock_cfg_repo = MagicMock()
    mock_cfg_repo.set_kill_switch = AsyncMock()
    mock_act_repo = MagicMock()
    mock_act_repo.log_activity = AsyncMock()

    with (
        patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.actions.get_dashboard_dependency",
            side_effect=lambda name: deps.get(name),
        ),
        patch("monika.core.paths.DATA_DIR", tmp_path),
        patch("monika.infrastructure.database.db.AsyncSessionLocal", return_value=mock_session),
        patch(
            "monika.infrastructure.database.repositories.SystemConfigRepository",
            return_value=mock_cfg_repo,
        ),
        patch(
            "monika.infrastructure.database.repositories.ActivityLogRepository",
            return_value=mock_act_repo,
        ),
        patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.actions.broadcast_live_event",
            new_callable=AsyncMock,
        ),
    ):
        client = TestClient(app)
        resp = client.post("/api/v1/kill")
        assert resp.status_code == 503
        assert is_estop_active() is True
        assert (tmp_path / "kill_switch.flag").exists()
        mock_cfg_repo.set_kill_switch.assert_awaited_once_with(True)

        # 2. Slow/hanging broker timeout -> 504 with ESTOP + flag already latched
        disarm_estop()
        (tmp_path / "kill_switch.flag").unlink()

        async def _hang(_reason: str):
            await asyncio.sleep(0.05)
            return {}

        deps["execution_service"] = SimpleNamespace(kill_switch=_hang)
        with patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.actions.asyncio.timeout",
            side_effect=asyncio.TimeoutError,
        ):
            resp2 = client.post("/api/v1/kill")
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
    with patch.object(hb, "_write_heartbeat_sync", side_effect=PermissionError("locked")):
        for _ in range(3):
            hb._write_heartbeat()
    assert is_estop_active() is True
    assert hb._running is False


@pytest.mark.asyncio
async def test_idempotency_guard_memory_and_key_generation():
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
