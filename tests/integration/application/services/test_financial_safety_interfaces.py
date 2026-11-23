# ==============================================================================
# File: tests/interfaces/test_financial_safety_interfaces.py
# Description: Wave 7 Financial Safety, 1000x Order Parity, Graduation Gate, Monotonic SL & Voice Gate Tests
# ==============================================================================

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from hypothesis import given, settings as hyp_settings
from hypothesis import strategies as st
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.application.services.config_management_service import (
    ConfigManagementService,
    PaperGraduationGateError,
)
from monika.application.services.trading_service import TradingService
from monika.application.services.webhook_signal_service import WebhookSignalService
from monika.core.config.settings import get_paper_graduation_thresholds
from monika.infrastructure.database.models import Base, Position, TradeTrigger
from monika.interfaces.dashboard.api import _dependencies, set_dashboard_dependencies
from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app
from monika.interfaces.telegram.controllers.trading_orders import cmd_close
from monika.interfaces.telegram.controllers.trading_overrides import cmd_override, cmd_trailing
from monika.interfaces.telegram.voice_safety_gate import VoiceSafetyGate


@pytest.fixture(autouse=True)
def _clean_deps():
    _dependencies.clear()
    yield
    _dependencies.clear()


@pytest.mark.asyncio
async def test_orders_preview_parity_across_fx_metals_crypto_and_hmac_submit_enforced(tmp_path: Path):
    """Verify POST /api/v1/orders/preview matches TradingService Decimal math (zero 1000x drift) and submit requires valid HMAC token."""
    db_path = tmp_path / "preview.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    cases = [
        ("XAUUSD", "buy", 0.10, 2650.0, 2640.0, 2670.0),
        ("USDJPY", "buy", 0.20, 150.0, 149.0, 152.0),
        ("EURUSD", "sell", 0.10, 1.0850, 1.0900, 1.0750),
        ("BTCUSD", "buy", 0.05, 90000.0, 89000.0, 92000.0),
    ]
    mock_mt5 = MagicMock()
    mock_mt5.get_account_info = AsyncMock(return_value={"balance": 10000.0, "equity": 10000.0, "margin_free": 9500.0})
    mock_mt5.get_symbol_info = AsyncMock(return_value=None)

    app = assemble_unified_dashboard_app()
    set_dashboard_dependencies(
        mt5_client=mock_mt5, risk_gate=MagicMock(), settings={"paper_trading": {"enabled": True}}
    )
    client = TestClient(app)

    try:
        with (
            patch.dict(os.environ, {"DASHBOARD_API_KEYS": "operator:ops_k", "DASHBOARD_API_KEY": ""}),
            patch(
                "monika.application.services.dashboard_trading_service._default_session_factory",
                return_value=session_factory,
            ),
        ):
            for sym, direction, vol, entry, sl, tp in cases:
                async with session_factory() as session:
                    expected = await TradingService.preview_manual_order(
                        session=session,
                        symbol=sym,
                        action=direction,
                        volume=vol,
                        entry_price=entry,
                        stop_loss=sl,
                        take_profit=tp,
                        is_paper=True,
                        broker_adapter=mock_mt5,
                    )
                res = client.post(
                    "/api/v1/orders/preview",
                    headers={"X-API-Key": "ops_k"},
                    json={
                        "symbol": sym,
                        "direction": direction,
                        "volume": vol,
                        "entry_price": entry,
                        "sl": sl,
                        "tp": tp,
                    },
                )
                assert res.status_code == 200, f"Preview failed for {sym}: {res.text}"
                body = res.json()
                assert body["estimated_risk_usd"] == pytest.approx(expected.estimated_risk_usd, abs=1e-4)
                assert body["estimated_reward_usd"] == pytest.approx(expected.estimated_reward_usd, abs=1e-4)
                assert body["margin_required"] == pytest.approx(expected.margin_required, abs=1e-4)
                assert body["preview_token"]

            xau_res = client.post(
                "/api/v1/orders/preview",
                headers={"X-API-Key": "ops_k"},
                json={
                    "symbol": "XAUUSD",
                    "direction": "buy",
                    "volume": 0.10,
                    "entry_price": 2650.0,
                    "sl": 2640.0,
                    "tp": 2670.0,
                },
            ).json()
            assert 95.0 <= xau_res["estimated_risk_usd"] <= 105.0

            bad_submit = client.post(
                "/api/v1/orders/submit",
                headers={"X-API-Key": "ops_k"},
                json={"symbol": "XAUUSD", "direction": "buy", "volume": 0.10, "price": 2650.0, "sl": 2640.0},
            )
            assert bad_submit.status_code in (400, 422)

            tampered_submit = client.post(
                "/api/v1/orders/submit",
                headers={"X-API-Key": "ops_k"},
                json={
                    "symbol": "XAUUSD",
                    "direction": "buy",
                    "volume": 0.10,
                    "price": 2650.0,
                    "sl": 2640.0,
                    "preview_token": "tampered.hmac.token",
                    "token_expires_at": xau_res["expires_at"],
                },
            )
            assert tampered_submit.status_code in (400, 403, 422)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_paper_graduation_gate_ssot_blocks_one_request_bypass_and_requires_audited_override(tmp_path: Path):
    custom = get_paper_graduation_thresholds(
        {"trading": {"min_paper_trades_before_live": 40, "min_paper_win_rate_pct": 0.6}}
    )
    assert custom.min_trades == 40
    assert custom.min_win_rate_pct == 60.0

    bad_t = get_paper_graduation_thresholds(
        {"trading": {"min_paper_trades_before_live": float("nan"), "min_paper_win_rate_pct": -10}}
    )
    assert bad_t.min_trades == 50
    assert bad_t.min_win_rate_pct == 55.0

    db_path = tmp_path / "grad.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text(
        "paper_trading:\n  enabled: true\ntrading:\n  min_paper_trades_before_live: 50\n  min_paper_win_rate_pct: 55.0\n",
        encoding="utf-8",
    )

    try:
        with pytest.raises(PaperGraduationGateError):
            await ConfigManagementService.update_settings(
                settings_path=str(settings_file),
                incoming_settings={
                    "paper_trading": {"enabled": False},
                    "trading": {"min_paper_trades_before_live": 0, "min_paper_win_rate_pct": 0.0},
                },
                session_factory=session_factory,
            )

        res = await ConfigManagementService.set_trading_mode(
            mode="live",
            settings_path=str(settings_file),
            force_graduation_override=True,
            override_reason="Admin verified live prop account",
            actor="admin_test",
            session_factory=session_factory,
        )
        assert res["paper_trading_enabled"] is False
        assert res["merged_settings"]["paper_trading"]["enabled"] is False
    finally:
        await engine.dispose()


def test_put_config_settings_and_setup_submit_enforce_graduation_gate(tmp_path: Path):
    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")

    app = assemble_unified_dashboard_app()
    client = TestClient(app)
    env = {"DASHBOARD_API_KEYS": "admin:adm_k", "DASHBOARD_API_KEY": ""}

    async def _fake_blocked(*args, **kwargs):
        raise PaperGraduationGateError(
            "Paper Graduation Gate blocked live switch (0/50 trades)",
            closed_trades=0,
            win_rate_pct=0.0,
        )

    with (
        patch.dict(os.environ, env),
        patch("monika.interfaces.dashboard.routes.config._resolve_settings_path", return_value=str(settings_file)),
        patch("monika.interfaces.dashboard.api._get_settings_path", return_value=str(settings_file)),
        patch(
            "monika.application.services.config_management_service.ConfigManagementService.update_settings",
            _fake_blocked,
        ),
        patch("monika.application.services.onboarding_service.OnboardingService.submit_web_setup", _fake_blocked),
        patch("monika.application.services.onboarding_service.OnboardingService.get_async_session_factory"),
    ):
        res_cfg = client.put(
            "/api/v1/config/settings",
            headers={"X-API-Key": "adm_k"},
            json={"settings": {"paper_trading": {"enabled": False}}},
        )
        assert res_cfg.status_code == 403
        assert res_cfg.json()["status"] == "graduation_blocked"

        res_setup = client.post(
            "/api/v1/setup/submit",
            headers={"X-API-Key": "adm_k"},
            json={"paper_trading": {"enabled": False}},
        )
        assert res_setup.status_code == 403
        assert res_setup.json()["status"] == "graduation_blocked"


@pytest.mark.asyncio
async def test_modify_sl_blocks_widening_and_close_batch_filters_by_real_pnl(tmp_path: Path):
    db_path = tmp_path / "pos.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        session.add_all(
            [
                Position(
                    mt5_ticket=1001,
                    symbol="EURUSD",
                    direction="buy",
                    volume=0.10,
                    entry_price=1.0800,
                    stop_loss=1.0750,
                    take_profit=1.0950,
                    pnl=120.0,
                    status="open",
                    is_paper=True,
                ),
                Position(
                    mt5_ticket=1002,
                    symbol="GBPUSD",
                    direction="buy",
                    volume=0.10,
                    entry_price=1.2600,
                    stop_loss=1.2550,
                    take_profit=1.2750,
                    pnl=-45.0,
                    status="open",
                    is_paper=True,
                ),
            ]
        )
        await session.commit()

    app = assemble_unified_dashboard_app()
    client = TestClient(app)

    try:
        with (
            patch.dict(os.environ, {"DASHBOARD_API_KEYS": "operator:ops_k", "DASHBOARD_API_KEY": ""}),
            patch(
                "monika.application.services.dashboard_trading_service._default_session_factory",
                return_value=session_factory,
            ),
        ):
            # 1. Widening SL on BUY (1.0750 -> 1.0700) MUST be blocked fail-closed
            res_widen = client.post(
                "/api/v1/positions/1001/modify",
                headers={"X-API-Key": "ops_k"},
                json={"sl": 1.0700},
            )
            assert res_widen.status_code == 400

            # 2. Tightening SL on BUY (1.0750 -> 1.0780) succeeds
            res_tight = client.post(
                "/api/v1/positions/1001/modify",
                headers={"X-API-Key": "ops_k"},
                json={"sl": 1.0780},
            )
            assert res_tight.status_code == 200

            # 3. Partial close (50% on ticket 1002: 0.10 -> 0.05 remaining, still open)
            res_partial = client.post(
                "/api/v1/actions/close-position",
                headers={"X-API-Key": "ops_k"},
                json={"ticket": 1002, "percentage": 50.0, "reason": "Partial trim"},
            )
            assert res_partial.status_code == 200
            async with session_factory() as check_sess:
                pos_1002 = (await check_sess.execute(select(Position).where(Position.mt5_ticket == 1002))).scalar_one()
                assert pos_1002.status == "open"
                assert pos_1002.volume == pytest.approx(0.05, abs=1e-6)

            # 4. close-batch filter_type="profit" selects only ticket 1001 (pnl=+120.0), not 1002 (pnl=-45.0)
            res_profit = client.post(
                "/api/v1/actions/close-batch",
                headers={"X-API-Key": "ops_k"},
                json={"filter_type": "profit", "reason": "Take profit batch"},
            )
            assert res_profit.status_code == 200
            assert res_profit.json()["closed_count"] == 1

            # 5. close-batch with 0 matching positions returns 400
            res_empty = client.post(
                "/api/v1/actions/close-batch",
                headers={"X-API-Key": "ops_k"},
                json={"symbol": "USDCHF", "filter_type": "profit"},
            )
            assert res_empty.status_code == 400

            # 6. close-batch with unknown filter_type fails closed (422) rather than closing all
            res_bad_filter = client.post(
                "/api/v1/actions/close-batch",
                headers={"X-API-Key": "ops_k"},
                json={"filter_type": "bogus"},
            )
            assert res_bad_filter.status_code == 422
    finally:
        await engine.dispose()


@given(bad_val=st.one_of(st.floats(allow_nan=True, allow_infinity=True), st.floats(max_value=0.0)))
@hyp_settings(max_examples=25)
def test_voice_safety_gate_and_telegram_override_reject_invalid_numeric_bounds(bad_val: float):
    for kw in ("kill", "pause", "close all", "override"):
        res_kw = VoiceSafetyGate.extract_trade_intent(kw)
        assert res_kw.is_trade_command is True
        assert res_kw.action == "CONTROL_BLOCKED"
        assert res_kw.error is not None

    if math.isnan(bad_val) or math.isinf(bad_val) or bad_val <= 0.0:
        from monika.application.services.risk_control_service import RiskControlService

        with pytest.raises(ValueError):
            RiskControlService.validate_risk_override_fields({"risk_percent_per_trade": bad_val})
        with pytest.raises(ValueError):
            RiskControlService.validate_risk_override_fields({"max_daily_drawdown_percent": bad_val})


@pytest.mark.asyncio
async def test_telegram_override_trailing_close_fail_closed_on_bad_inputs():
    bot = MagicMock()
    bot.settings = {}
    bot._is_authorized.return_value = True
    bot._is_admin.return_value = True
    update = MagicMock()
    update.effective_user = SimpleNamespace(id=1)
    update.message = MagicMock()
    update.message.reply_text = AsyncMock()
    update.message.chat = MagicMock()
    update.message.chat.send_action = AsyncMock()

    for bad_arg in ("NaN", "-5.0", "999.0", "inf"):
        ctx = MagicMock()
        ctx.args = ["max_risk", bad_arg, "-y"]
        await cmd_override(bot, update, ctx)
        msg = str(update.message.reply_text.await_args.args[0]).lower()
        assert "tidak valid" in msg or "gagal" in msg

    ctx_tr = MagicMock()
    ctx_tr.args = ["not_a_ticket", "1.5"]
    await cmd_trailing(bot, update, ctx_tr)
    assert "penggunaan" in str(update.message.reply_text.await_args.args[0]).lower()

    ctx_cl = MagicMock()
    ctx_cl.args = ["abc"]
    await cmd_close(bot, update, ctx_cl)
    assert "angka" in str(update.message.reply_text.await_args.args[0]).lower()


@pytest.mark.asyncio
async def test_webhook_signal_service_creates_proposal_first_trigger_with_fail_closed_volume(tmp_path: Path):
    db_path = tmp_path / "wh_signal.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    svc = WebhookSignalService(session_factory=session_factory)
    try:
        res = await svc.handle_trade_signal(
            {
                "symbol": "EURUSD",
                "direction": "BUY",
                "price": 1.0850,
                "sl": 1.0800,
                "tp": 1.0950,
            },
            headers={},
        )
        assert res["status"] == "pending_approval"
        assert res["trigger_id"] is not None

        async with session_factory() as session:
            trig = (
                await session.execute(select(TradeTrigger).where(TradeTrigger.id == res["trigger_id"]))
            ).scalar_one()
            cond = json.loads(trig.condition_json)
            assert cond["symbol"] == "EURUSD"
            assert cond["approval_state"] == "pending_approval"
            assert "volume" not in cond
            assert trig.status == "pending"
    finally:
        await engine.dispose()
