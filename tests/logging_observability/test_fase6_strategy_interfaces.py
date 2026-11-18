"""Fase 6 Interface Tests: CLI strategy subcommand, Dashboard strategy-profile/toggle/override API, Setup sync, and Telegram /profile."""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from fastapi.testclient import TestClient

from monika.interfaces.cli.commands.parser import parse_args
from monika.interfaces.cli.subcommands.strategy import StrategySubcommand
from monika.interfaces.dashboard.api import app


def _write_temp_settings(path, *, paper_enabled: bool = True) -> None:
    payload = {
        "paper_trading": {"enabled": paper_enabled},
        "trading": {
            "strategy_profile": "ai_only",
            "decision_mode": "ai_only",
            "paper_trading": {"enabled": paper_enabled},
            "asset_universe": ["XAUUSD", "EURUSD"],
            "risk": {
                "risk_percent_per_trade": 1.25,
                "max_risk_amount_usd": 1000.0,
                "max_daily_drawdown_percent": 5.0,
                "max_weekly_drawdown_percent": 10.0,
                "max_concurrent_positions": 5,
                "max_portfolio_heat_pct": 10.0,
            },
        },
    }
    path.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")


@pytest.mark.asyncio
async def test_cli_strategy_subcommand_profile_and_toggle_preserves_paper_flag(tmp_path):
    cfg_file = tmp_path / "settings.yaml"
    _write_temp_settings(cfg_file, paper_enabled=True)

    sub = StrategySubcommand()
    args_list = parse_args(["strategy", "list", "--config", str(cfg_file)])
    assert args_list.command == "strategy"
    assert await sub.execute(args_list) == 0

    args_prof = parse_args(
        [
            "strategy",
            "profile",
            "b",
            "--decision-mode",
            "hybrid",
            "--max-risk-usd",
            "null",
            "--config",
            str(cfg_file),
        ]
    )
    assert await sub.execute(args_prof) == 0

    saved = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert saved["trading"]["strategy_profile"] == "profile_b_optimal"
    assert saved["trading"]["decision_mode"] == "hybrid"
    assert saved["trading"]["risk"]["max_risk_amount_usd"] is None
    assert saved["trading"]["paper_trading"]["enabled"] is True

    args_dis = parse_args(["strategy", "disable", "connors_rsi2_equity", "--config", str(cfg_file)])
    assert await sub.execute(args_dis) == 0
    saved2 = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert saved2["trading"]["edge_strategy"]["strategies"]["connors_rsi2_equity"]["enabled"] is False
    assert saved2["trading"]["paper_trading"]["enabled"] is True

    args_en = parse_args(["strategy", "enable", "connors_rsi2_equity", "--config", str(cfg_file)])
    assert await sub.execute(args_en) == 0
    saved3 = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert saved3["trading"]["edge_strategy"]["strategies"]["connors_rsi2_equity"]["enabled"] is True


def test_dashboard_strategy_profile_and_override_endpoints_and_rbac(tmp_path, db_session):
    cfg_file = tmp_path / "settings.yaml"
    _write_temp_settings(cfg_file, paper_enabled=True)

    @asynccontextmanager
    async def _db_ctx():
        yield db_session

    env = {"DASHBOARD_API_KEYS": "admin:adm_k,operator:ops_k,viewer:view_k", "DASHBOARD_API_KEY": ""}
    mock_gate = MagicMock()
    mock_gate.update_parameters = MagicMock()
    runtime_settings = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))

    with (
        patch.dict(os.environ, env),
        patch("monika.interfaces.dashboard.routes.config._resolve_settings_path", return_value=str(cfg_file)),
        patch("monika.interfaces.dashboard.api._get_settings_path", return_value=str(cfg_file)),
        patch("monika.interfaces.dashboard.routes.config.broadcast_live_event", AsyncMock()),
        patch("monika.interfaces.dashboard.routes.trading_endpoints.risk.broadcast_live_event", AsyncMock()),
        patch("monika.infrastructure.database.db.AsyncSessionLocal", _db_ctx),
        patch(
            "monika.interfaces.dashboard.routes.config.get_dashboard_dependency",
            side_effect=lambda k: {"risk_gate": mock_gate, "settings": runtime_settings}.get(k),
        ),
        patch(
            "monika.interfaces.dashboard.routes.trading_endpoints.risk.get_dashboard_dependency",
            side_effect=lambda k: {"risk_gate": mock_gate, "settings": runtime_settings}.get(k),
        ),
    ):
        client = TestClient(app)

        # Viewer can read profiles
        r_list = client.get("/api/v1/config/strategy-profiles", headers={"X-API-Key": "view_k"})
        assert r_list.status_code == 200
        body = r_list.json()
        assert len(body["profiles"]) == 5
        profile_map = {p["profile_id"]: p for p in body["profiles"]}
        assert "hybrid_optimal" in profile_map
        assert profile_map["hybrid_optimal"]["decision_mode"] == "hybrid"
        assert profile_map["hybrid_optimal"]["auto_execute_min_confluence"] == 10
        assert body["paper_trading_enabled"] is True

        # Operator forbidden from switching strategy profile (Admin only)
        r_forbid = client.post(
            "/api/v1/config/strategy-profile",
            headers={"X-API-Key": "ops_k"},
            json={"profile_id": "profile_b_optimal"},
        )
        assert r_forbid.status_code == 403

        # Admin applies Profil B in hybrid mode, clearing USD cap while preserving paper_trading
        r_ok = client.post(
            "/api/v1/config/strategy-profile",
            headers={"X-API-Key": "adm_k"},
            json={"profile_id": "profile_b_optimal", "decision_mode": "hybrid", "clear_max_risk_usd_cap": True},
        )
        assert r_ok.status_code == 200
        data_ok = r_ok.json()
        assert data_ok["strategy_profile"] == "profile_b_optimal"
        assert data_ok["decision_mode"] == "hybrid"
        assert data_ok["paper_trading_enabled"] is True
        mock_gate.update_parameters.assert_called()

        # Admin toggles single strategy
        r_tog = client.post(
            "/api/v1/config/strategy-toggle",
            headers={"X-API-Key": "adm_k"},
            json={"strategy_id": "asia_brk_metals", "enabled": False},
        )
        assert r_tog.status_code == 200
        assert r_tog.json()["enabled"] is False

        # Override risk clears USD cap & sets max_portfolio_heat_pct <= 25.0
        r_ovr = client.post(
            "/api/v1/actions/override-risk",
            headers={"X-API-Key": "adm_k"},
            json={"max_portfolio_heat_pct": 21.5, "clear_max_risk_usd_cap": True},
        )
        assert r_ovr.status_code == 200
        ovr_json = r_ovr.json()
        assert ovr_json["updated"]["max_portfolio_heat_pct"] == 21.5
        assert ovr_json["updated"]["max_risk_amount_usd"] is None


def test_dashboard_setup_submit_syncs_both_paper_trading_keys(tmp_path):
    cfg_file = tmp_path / "settings.yaml"
    _write_temp_settings(cfg_file, paper_enabled=True)

    env = {"DASHBOARD_API_KEYS": "admin:adm_k", "DASHBOARD_API_KEY": ""}
    with (
        patch.dict(os.environ, env),
        patch("monika.interfaces.dashboard.api._get_settings_path", return_value=str(cfg_file)),
        patch("monika.core.config.env_file_manager.EnvFileManager.update_env_values"),
        patch("monika.core.config.profile_applicator.ProfileApplicator.detect_available_providers", return_value={}),
        patch("monika.core.config.profile_applicator.ProfileApplicator.apply_profile_to_settings"),
        patch("monika.infrastructure.database.db.init_db", AsyncMock()),
    ):
        client = TestClient(app)
        res = client.post(
            "/api/v1/setup/submit",
            headers={"X-API-Key": "adm_k"},
            json={"trade_mode": "paper"},
        )
        assert res.status_code == 200

    saved = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert saved["paper_trading"]["enabled"] is True
    assert saved["trading"]["paper_trading"]["enabled"] is True


@pytest.mark.asyncio
async def test_telegram_profile_command_lists_and_switches_with_nonce(tmp_path, db_session):
    from monika.interfaces.telegram.handlers.admin_commands import TelegramAdminCommandsMixin
    from monika.interfaces.telegram.handlers.callback_handler import TelegramCallbackHandlerMixin

    cfg_file = tmp_path / "settings.yaml"
    _write_temp_settings(cfg_file, paper_enabled=True)

    class _DummyBot(TelegramAdminCommandsMixin, TelegramCallbackHandlerMixin):
        def __init__(self):
            self.settings = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
            self._active_nonces = {}

        def _is_authorized(self, update):
            return True

        def _is_admin(self, update):
            return True

        async def _reject_unauthorized(self, update):
            pass

        async def _reject_non_admin(self, update):
            pass

    @asynccontextmanager
    async def _db_ctx():
        yield db_session

    bot = _DummyBot()
    msg = MagicMock()
    msg.reply_text = AsyncMock()
    update = SimpleNamespace(message=msg, callback_query=None, effective_user=SimpleNamespace(id=1, first_name="Owner"))

    # 1. Zero-arg /profile lists selectable profiles
    await bot._cmd_profile(update, SimpleNamespace(args=[]))
    assert "profile_b_optimal" in msg.reply_text.call_args[0][0]

    # 2. /profile b hybrid generates confirmation nonce keyboard
    await bot._cmd_profile(update, SimpleNamespace(args=["b", "hybrid"]))
    assert len(bot._active_nonces) == 1
    nonce = next(iter(bot._active_nonces))

    # 3. Inline confirmation callback applies profile cleanly
    query = MagicMock()
    query.data = f"profile:confirm:{nonce}"
    query.answer = AsyncMock()
    query.edit_message_text = AsyncMock()
    cb_update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=1))

    with (
        patch("monika.core.config.settings.resolve_config_path", return_value=str(cfg_file)),
        patch("monika.infrastructure.database.db.get_session", _db_ctx),
    ):
        await bot._handle_callback(cb_update, SimpleNamespace())

    saved = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
    assert saved["trading"]["strategy_profile"] == "profile_b_optimal"
    assert saved["trading"]["decision_mode"] == "hybrid"
    assert saved["trading"]["paper_trading"]["enabled"] is True
    assert "BERHASIL" in query.edit_message_text.call_args[0][0]
