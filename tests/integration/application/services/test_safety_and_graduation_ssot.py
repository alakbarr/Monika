# ==============================================================================
# File: tests/interfaces/test_wave0_safety_and_graduation_ssot.py
# Description: Wave 0 P0 Safety, Kill-Switch, Preview/Submit Parity & Graduation SSOT Tests
# ==============================================================================

from __future__ import annotations

import asyncio
import math
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from monika.application.agent.estop import disarm_estop, is_estop_active
from monika.application.services.config_management_service import (
    ConfigManagementService,
    PaperGraduationGateError,
)
from monika.application.services.risk_control_service import RiskControlService
from monika.core.config.settings import (
    DEFAULT_GRADUATION_MIN_TRADES,
    DEFAULT_GRADUATION_MIN_WIN_RATE_PCT,
    get_paper_graduation_thresholds,
)
from monika.core.security.http_auth import LocalAdminTokenManager, verify_owner_credential
from monika.interfaces.dashboard.api import _dependencies, app, set_dashboard_dependencies
from monika.interfaces.telegram.voice_safety_gate import VoiceSafetyGate
from tests.conftest import create_mock_async_session


@pytest.fixture(autouse=True)
def _cleanup_security_state(tmp_path: Path):
    _dependencies.clear()
    LocalAdminTokenManager.reset_for_tests()
    disarm_estop()
    yield
    _dependencies.clear()
    LocalAdminTokenManager.reset_for_tests()
    disarm_estop()


def test_graduation_ssot_honors_custom_settings_and_normalizes_units():
    # (a) Custom thresholds in trading.* are honored without upward clamping
    t1 = get_paper_graduation_thresholds(
        {"trading": {"min_paper_trades_before_live": 30, "min_paper_win_rate_pct": 60.0}}
    )
    assert t1.min_trades == 30
    assert t1.min_win_rate_pct == 60.0
    assert t1.min_win_rate_ratio == pytest.approx(0.60, abs=1e-6)

    # (b) Ratio (0.55) vs pct (55.0) aliases normalize identically
    t_ratio = get_paper_graduation_thresholds(
        {"paper_trading": {"min_trades_for_live": 50, "min_win_rate_for_live": 0.55}}
    )
    t_pct = get_paper_graduation_thresholds(
        {"trading": {"min_paper_trades_before_live": 50, "min_paper_win_rate_pct": 55.0}}
    )
    assert t_ratio == t_pct
    assert t_ratio.min_trades == 50
    assert t_ratio.min_win_rate_pct == 55.0
    assert t_ratio.min_win_rate_ratio == pytest.approx(0.55, abs=1e-6)

    # Precedence: trading.min_paper_* beats execution.*
    t_prec = get_paper_graduation_thresholds(
        {
            "trading": {"min_paper_trades_before_live": 75, "min_paper_win_rate_pct": 62.5},
            "execution": {"min_paper_trades_before_live": 10, "graduation_min_win_rate": 0.4},
        }
    )
    assert t_prec.min_trades == 75
    assert t_prec.min_win_rate_pct == 62.5


def test_graduation_ssot_fails_closed_on_invalid_values():
    for bad_val in (None, True, False, "bad", float("nan"), float("inf"), -5, -0.1):
        t = get_paper_graduation_thresholds(
            {"trading": {"min_paper_trades_before_live": bad_val, "min_paper_win_rate_pct": bad_val}}
        )
        assert t.min_trades == DEFAULT_GRADUATION_MIN_TRADES
        assert t.min_win_rate_pct == DEFAULT_GRADUATION_MIN_WIN_RATE_PCT

    t_over = get_paper_graduation_thresholds({"trading": {"min_paper_win_rate_pct": 150.0}})
    assert t_over.min_win_rate_pct == DEFAULT_GRADUATION_MIN_WIN_RATE_PCT


@pytest.mark.asyncio
async def test_config_management_anti_bypass_evaluates_existing_settings(tmp_path: Path):
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        "paper_trading:\n  enabled: true\ntrading:\n  min_paper_trades_before_live: 50\n  min_paper_win_rate_pct: 55.0\n  paper_trading:\n    enabled: true\n",
        encoding="utf-8",
    )

    mock_session = create_mock_async_session()
    mock_exec = MagicMock()
    # Only 10 closed paper trades exist (insufficient vs persisted 50)
    mock_exec.scalars.return_value.all.return_value = [SimpleNamespace(pnl_usd=25.0, pnl_pct=1.0) for _ in range(10)]
    mock_session.execute = AsyncMock(return_value=mock_exec)

    class _SessCtx:
        async def __aenter__(self):
            return mock_session

        async def __aexit__(self, *args):
            return False

    # Bundling min_paper_trades_before_live=0 + paper_trading.enabled=false in one payload MUST be blocked!
    with pytest.raises(PaperGraduationGateError) as exc_info:
        await ConfigManagementService.update_settings(
            settings_path=settings_path,
            incoming_settings={
                "paper_trading": {"enabled": False},
                "trading": {"min_paper_trades_before_live": 0, "paper_trading": {"enabled": False}},
            },
            session_factory=lambda: _SessCtx(),
        )
    assert exc_info.value.closed_trades == 10

    # Explicit audited admin override succeeds and writes SECURITY ActivityLog
    res = await ConfigManagementService.update_settings(
        settings_path=settings_path,
        incoming_settings={
            "paper_trading": {"enabled": False},
            "trading": {"paper_trading": {"enabled": False}},
        },
        force_graduation_override=True,
        override_reason="Owner audited live graduation override test",
        actor="admin_test",
        session_factory=lambda: _SessCtx(),
    )
    assert res["status"] == "success"
    assert res["paper_trading_enabled"] is False
    assert mock_session.add.call_count >= 2


@pytest.mark.asyncio
async def test_config_management_honors_custom_lower_persisted_threshold(tmp_path: Path):
    """If settings.yaml explicitly configures 10 trades / 50% WR, ConfigManagementService honors it."""
    settings_path = tmp_path / "settings.yaml"
    settings_path.write_text(
        "paper_trading:\n  enabled: true\ntrading:\n  min_paper_trades_before_live: 10\n  min_paper_win_rate_pct: 50.0\n  paper_trading:\n    enabled: true\n",
        encoding="utf-8",
    )

    mock_session = create_mock_async_session()
    mock_exec = MagicMock()
    mock_exec.scalars.return_value.all.return_value = [
        SimpleNamespace(pnl_usd=25.0 if i < 6 else -10.0, pnl_pct=1.0 if i < 6 else -0.5) for i in range(10)
    ]
    mock_session.execute = AsyncMock(return_value=mock_exec)

    class _SessCtx:
        async def __aenter__(self):
            return mock_session

        async def __aexit__(self, *args):
            return False

    res = await ConfigManagementService.update_settings(
        settings_path=settings_path,
        incoming_settings={"paper_trading": {"enabled": False}},
        session_factory=lambda: _SessCtx(),
    )
    assert res["status"] == "success"
    assert res["paper_trading_enabled"] is False


def test_localhost_per_boot_admin_token_kill_switch_and_db_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import monika.infrastructure.database.db as database_db

    mock_exec_svc = MagicMock()
    mock_exec_svc.kill_switch = AsyncMock(return_value={"closed": 0, "total": 0})
    set_dashboard_dependencies(execution_service=mock_exec_svc)

    async def _slow_db_commit():
        await asyncio.Event().wait()

    mock_session = create_mock_async_session()
    mock_session.commit = AsyncMock(side_effect=_slow_db_commit)

    monkeypatch.setattr(database_db, "AsyncSessionLocal", lambda: mock_session)
    with (
        patch.dict(os.environ, {"DASHBOARD_API_KEY": ""}),
        patch("monika.core.paths.DATA_DIR", tmp_path),
        patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.actions.broadcast_live_event",
            new_callable=AsyncMock,
        ),
    ):
        client = TestClient(app)
        # Unauthenticated localhost fails closed -> 401 on kill
        r_unauth = client.post("/api/v1/kill")
        assert r_unauth.status_code == 401

        # Localhost acquires HttpOnly; SameSite=Strict session cookie -> 200 on kill!
        r_sess = client.post("/api/v1/auth/local-session")
        assert r_sess.status_code == 200
        assert (tmp_path / "runtime_admin_token").exists()

        # Verify remote connection is blocked even with runtime_admin_token
        token_val = (tmp_path / "runtime_admin_token").read_text(encoding="utf-8").strip()
        assert verify_owner_credential(token_val, is_localhost=True, configured_api_key=None).authenticated is True
        assert verify_owner_credential(token_val, is_localhost=False, configured_api_key=None).authenticated is False

        # With local session cookie + DB locked/slow, kill must still disarm/latch within timeout and liquidate
        r_kill = client.post("/api/v1/kill")
        assert r_kill.status_code == 200
        assert is_estop_active() is True
        assert (tmp_path / "kill_switch.flag").exists()
        mock_exec_svc.kill_switch.assert_awaited_once()


@pytest.mark.asyncio
async def test_xauusd_preview_no_1000x_drift_and_submit_requires_token_and_paper_guard(
    db_session, monkeypatch: pytest.MonkeyPatch
):
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as database_db

    mock_verdict = MagicMock()
    mock_verdict.approved = True
    mock_risk_gate = MagicMock()
    mock_risk_gate.evaluate_proposal = AsyncMock(return_value=mock_verdict)
    set_dashboard_dependencies(risk_gate=mock_risk_gate, settings={"paper_trading": {"enabled": True}})

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)

    with patch.dict(os.environ, {"DASHBOARD_API_KEY": "adm_test"}):
        transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with AsyncClient(
            transport=transport, base_url="http://test", headers={"X-API-Key": "adm_test"}
        ) as client:
            prev = await client.post(
                "/api/v1/orders/preview",
                json={
                    "symbol": "XAUUSD",
                    "direction": "buy",
                    "volume": 0.1,
                    "price": 2650.0,
                    "sl": 2630.0,
                    "tp": 2690.0,
                },
            )
            assert prev.status_code == 200
            pdata = prev.json()
            # $20 SL on 0.1 lot XAUUSD (100 oz * $20 * 0.1) = $200.00 (NOT $200,000!)
            assert pdata["estimated_risk_usd"] == pytest.approx(200.0, abs=0.01)
            assert pdata["sl_distance_pips"] == pytest.approx(2000.0, abs=0.1)
            assert pdata["risk_gate_allowed"] is True
            assert pdata["preview_token"]

            # Submit without token -> rejected 422
            no_tok = await client.post(
                "/api/v1/orders/submit",
                json={
                    "symbol": "XAUUSD",
                    "direction": "buy",
                    "volume": 0.1,
                    "price": 2650.0,
                    "sl": 2630.0,
                    "is_paper": True,
                },
            )
            assert no_tok.status_code == 422

            # Submit with is_paper=False while paper_trading.enabled=True -> blocked 403
            live_blocked = await client.post(
                "/api/v1/orders/submit",
                json={
                    "symbol": "XAUUSD",
                    "direction": "buy",
                    "volume": 0.1,
                    "price": 2650.0,
                    "sl": 2630.0,
                    "is_paper": False,
                    "preview_token": pdata["preview_token"],
                    "token_expires_at": pdata["expires_at"],
                },
            )
            assert live_blocked.status_code == 403


@pytest.mark.asyncio
async def test_close_batch_filters_by_real_pnl_and_rejects_empty(db_session, monkeypatch: pytest.MonkeyPatch):
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import delete
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    import monika.infrastructure.database.db as database_db
    from monika.infrastructure.database.models import Position

    db_session.add_all(
        [
            Position(
                mt5_ticket=101,
                symbol="EURUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.1,
                status="open",
                pnl=45.0,
            ),
            Position(
                mt5_ticket=102,
                symbol="GBPUSD",
                direction="buy",
                volume=0.1,
                entry_price=1.1,
                status="open",
                pnl=-30.0,
            ),
        ]
    )
    await db_session.commit()

    mock_emergency = MagicMock()
    mock_emergency.close_positions_batch = AsyncMock(return_value={"closed_count": 1, "failed_count": 0})
    set_dashboard_dependencies(emergency_manager=mock_emergency)

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)

    with patch.dict(os.environ, {"DASHBOARD_API_KEY": "adm_test"}):
        transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with AsyncClient(
            transport=transport, base_url="http://test", headers={"X-API-Key": "adm_test"}
        ) as client:
            resp = await client.post("/api/v1/actions/close-batch", json={"filter_type": "profit_only"})
            assert resp.status_code == 200
            mock_emergency.close_positions_batch.assert_awaited_once_with(
                tickets=[101],
                requested_by="dashboard_batch_close",
                reason="Batch close from Dashboard",
            )

            # Empty match -> fail-closed 400
            await db_session.execute(delete(Position))
            await db_session.commit()
            resp_empty = await client.post("/api/v1/actions/close-batch", json={"filter_type": "loss_only"})
            assert resp_empty.status_code == 400


def test_voice_safety_gate_blocks_control_keywords_and_risk_bounds_reject_nan():
    for phrase in (
        "kill trading now",
        "emergency halt",
        "pause trading",
        "close all positions",
        "override max risk to 50",
        "trailing stop 2.0",
    ):
        prop = VoiceSafetyGate.extract_trade_intent(phrase)
        assert prop.is_trade_command is True
        assert prop.action == "CONTROL_BLOCKED"
        assert prop.error

    from pydantic import ValidationError

    with pytest.raises((ValueError, ValidationError)):
        RiskControlService.validate_risk_override_fields({"risk_percent_per_trade": -5.0})
    with pytest.raises((ValueError, ValidationError)):
        RiskControlService.validate_risk_override_fields({"risk_percent_per_trade": float("nan")})
    with pytest.raises((ValueError, ValidationError)):
        RiskControlService.validate_risk_override_fields({"custom_overrides": {"hack": 1}})
