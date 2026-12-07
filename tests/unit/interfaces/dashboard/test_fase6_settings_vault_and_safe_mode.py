# ==============================================================================
# File: tests/unit/interfaces/dashboard/test_fase6_settings_vault_and_safe_mode.py
# Description: Comprehensive Fase 6 Backend, Security, Safe-Mode & Vault Coverage
# ==============================================================================

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient
import yaml

from monika.application.agent.estop import disarm_estop
from monika.application.services.brief_data_hub_service import inspect_twitter_session_health
from monika.application.services.cookie_vault_service import (
    CookieVaultService,
    as_int,
    as_str_list,
)
from monika.application.services.settings_vault_service import SettingsVaultService
from monika.core import paths as core_paths
from monika.core.config.env_file_manager import EnvFileManager
from monika.core.config.security import BLOCKED_ENV_VARS, MUTABLE_CREDENTIAL_ENV_KEYS, validate_env_mutation
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.core.security.http_auth import Role, SafeModeManager, get_ws_ticket_manager
from monika.domain.market.instrument_identity import filter_unrestricted_symbols, is_symbol_restricted
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.adapters.settings_runtime_adapter import InfrastructureSettingsRuntimeAdapter
from monika.interfaces.dashboard.api import set_dashboard_dependencies
from monika.interfaces.dashboard.routes import config as config_route_mod
from monika.interfaces.dashboard.routes.ws.agent_chat import downgrade_agent_chat_sessions_for_fingerprint
from monika.interfaces.dashboard.routes.ws.terminal_pty import (
    _active_pty_sockets,
    close_pty_sessions_for_fingerprint,
)
from monika.interfaces.runtime_wiring import assemble_unified_dashboard_app


@pytest.fixture(autouse=True)
def _isolated_fase6_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(core_paths, "DATA_DIR", tmp_path)
    monkeypatch.setattr("monika.application.services.cookie_vault_service.DATA_DIR", tmp_path)
    monkeypatch.setattr("monika.application.services.brief_data_hub_service.DATA_DIR", tmp_path)
    SafeModeManager.clear_for_tests()
    get_ws_ticket_manager().clear()
    _active_pty_sockets.clear()
    disarm_estop()
    yield
    SafeModeManager.clear_for_tests()
    get_ws_ticket_manager().clear()
    _active_pty_sockets.clear()
    disarm_estop()


def _write_minimal_settings(path: Path, extra: dict | None = None) -> Path:
    data: dict = {
        "paper_trading": {"enabled": True, "initial_balance": 10000.0},
        "trading": {
            "paper_trading": {"enabled": True, "initial_balance": 10000.0},
            "asset_universe": ["XAUUSD", "EURUSD"],
            "restricted_assets": [],
            "risk": {
                "risk_percent_per_trade": 1.0,
                "max_daily_drawdown_percent": 4.0,
                "max_weekly_drawdown_percent": 15.0,
                "max_concurrent_positions": 5,
                "max_portfolio_heat_pct": 10.0,
                "min_rr_ratio": 1.5,
            },
        },
        "llm": {
            "default_model": "gpt-test",
            "default_provider": "openai",
            "daily_token_budget": 100000,
            "cycle_budget": {"enforce": True, "max_cycle_cost_usd": 1.5, "max_cycle_tokens": 50000},
            "providers": {
                "gemini": {
                    "enabled": True,
                    "rate_limits": {
                        "hot_path_max_wait_seconds": 5.0,
                        "interactive_max_wait_seconds": 15.0,
                        "normal_max_wait_seconds": 30.0,
                        "max_concurrent_per_key": 2,
                        "tpm_safety_factor": 0.9,
                        "window_seconds": 60.0,
                        "rpd_alert_threshold_pct": 85.0,
                    },
                },
                "openai": {"enabled": True, "rate_limits": {"max_concurrent_per_key": 3}},
            },
            "model_catalog": {
                "gpt-test": {
                    "provider": "openai",
                    "model_name": "gpt-test",
                    "api_key_env": "CUSTOM_LLM_PRO_API_KEY",
                    "custom": True,
                }
            },
        },
        "cost_tracking": {
            "enforce": True,
            "daily_budget_usd": 5.0,
            "weekly_budget_usd": 20.0,
            "monthly_budget_usd": 75.0,
            "alert_threshold_pct": 80.0,
            "trading": {"enforce": True, "daily_budget_usd": 4.0},
            "general": {"enforce": True, "daily_budget_usd": 1.0},
        },
        "mcp": {
            "enabled": True,
            "client": {
                "timeout_seconds": 20,
                "servers": {
                    "existing_stdio": {
                        "enabled": True,
                        "transport": "stdio",
                        "command": "python",
                        "args": ["-m", "dummy_server"],
                        "env": {"API_SECRET_TOKEN": "supersecret_val", "PUBLIC_MODE": "fast"},
                        "auth_token": "tok_secret_value",
                        "description": "Existing test stdio MCP",
                    }
                },
            },
        },
    }
    if extra:
        data.update(extra)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 1. Restricted Assets & StrategyProfile Preservation
# ---------------------------------------------------------------------------


def test_restricted_asset_helpers_profile_and_execution_check(tmp_path: Path):
    assert is_symbol_restricted("XAUUSD.m", ["xauusd"]) is True
    assert is_symbol_restricted("GOLD", ["xauusd"]) is True
    assert is_symbol_restricted("EURUSD", ["XAUUSD"]) is False
    assert is_symbol_restricted("", ["XAUUSD"]) is True
    assert filter_unrestricted_symbols(["XAUUSD.m", "EURUSD", "GBPUSD"], ["XAUUSD"]) == ["EURUSD", "GBPUSD"]

    cfg_path = _write_minimal_settings(
        tmp_path / "profile_restricted.yaml",
        extra={
            "trading": {
                "paper_trading": {"enabled": True, "initial_balance": 10000.0},
                "asset_universe": ["EURUSD", "XAUUSD"],
                "symbols": ["EURUSD", "XAUUSD"],
                "restricted_assets": ["xauusd", "BTCUSD"],
                "risk": {
                    "risk_percent_per_trade": 1.0,
                    "max_daily_drawdown_percent": 4.0,
                    "max_weekly_drawdown_percent": 15.0,
                    "max_concurrent_positions": 5,
                    "max_portfolio_heat_pct": 10.0,
                    "min_rr_ratio": 1.5,
                },
            }
        },
    )
    StrategyProfileService.apply_profile("profile_b_optimal", target_path=cfg_path, publish_reload=False)
    applied = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    assert applied["trading"]["restricted_assets"] == ["XAUUSD", "BTCUSD"]
    assert "XAUUSD" not in applied["trading"]["asset_universe"]
    assert "BTCUSD" not in applied["trading"]["symbols"]

    gate = RiskGate(settings=applied)
    ok_empty, msg_empty = asyncio.run(gate.execution_checks.check_restricted_asset(""))
    assert ok_empty is False and "empty symbol" in msg_empty
    ok_blocked, msg_blocked = asyncio.run(gate.execution_checks.check_restricted_asset("XAUUSD.m"))
    assert ok_blocked is False and "restricted" in msg_blocked.lower()
    ok_pass, _ = asyncio.run(gate.execution_checks.check_restricted_asset("EURUSD"))
    assert ok_pass is True


# ---------------------------------------------------------------------------
# 2. EnvFileManager & Blocked Env Security
# ---------------------------------------------------------------------------


def test_env_security_blocks_and_env_file_manager_crud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    for key in (
        "MONIKA_RUST_LIB_PATH",
        "PAPER_TRADING_MODE",
        "MONIKA_ENABLE_WEB_PTY",
        "DASHBOARD_API_KEY",
        "DASHBOARD_API_KEYS",
        "DASHBOARD_ELEVATE_PIN",
        "SETTINGS_PATH",
    ):
        assert key in BLOCKED_ENV_VARS
        with pytest.raises(ValueError):
            validate_env_mutation(key, "evil")

    for pattern_key in ("CLAUDE_CLI_PATH", "MONIKA_RUNTIME_DIR"):
        with pytest.raises(ValueError):
            validate_env_mutation(pattern_key, "/tmp/bad")

    env_file = tmp_path / ".env"
    env_file.write_text(
        '# comment line\nBADLINE\nGEMINI_API_KEY="secret_gemini_key_1234"\nEMPTY_VAL=\nSHORT_KEY=abc\n',
        encoding="utf-8",
    )

    monkeypatch.setenv("OPENAI_API_KEY", "sk-live-secret-9876")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    statuses = EnvFileManager.get_masked_key_statuses(
        ["GEMINI_API_KEY", "OPENAI_API_KEY", "GROQ_API_KEY", "SHORT_KEY", " "],
        env_path=str(env_file),
    )
    assert statuses["GEMINI_API_KEY"] == {"is_set": True, "source": "dotenv", "masked_preview": "****1234"}
    assert statuses["OPENAI_API_KEY"] == {"is_set": True, "source": "env", "masked_preview": "****9876"}
    assert statuses["GROQ_API_KEY"] == {"is_set": False, "source": "unset", "masked_preview": ""}
    assert statuses["SHORT_KEY"]["masked_preview"] == "********"

    monkeypatch.setenv("GEMINI_API_KEY", "sk-override-abcd")
    statuses_both = EnvFileManager.get_masked_key_statuses(["GEMINI_API_KEY"], env_path=str(env_file))
    assert statuses_both["GEMINI_API_KEY"]["source"] == "both"

    assert EnvFileManager.delete_env_keys(["  "], env_path=str(env_file)) is True
    assert EnvFileManager.delete_env_keys(["GEMINI_API_KEY"], env_path=str(tmp_path / "missing.env")) is True
    assert EnvFileManager.delete_env_keys(["GEMINI_API_KEY"], env_path=str(env_file)) is True
    assert "GEMINI_API_KEY=" not in env_file.read_text(encoding="utf-8")

    with patch("builtins.open", side_effect=OSError("perm denied")):
        err_status = EnvFileManager.get_masked_key_statuses(["GEMINI_API_KEY"], env_path=str(env_file))
        assert err_status["GEMINI_API_KEY"]["is_set"] is True  # still sees os.environ fallback


# ---------------------------------------------------------------------------
# 3. SettingsRuntimeOpsAdapter Unit Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_settings_runtime_adapter_operations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    adapter = InfrastructureSettingsRuntimeAdapter()
    adapter.register_vault_secret("very_secret_api_key_999")
    adapter.refresh_llm_runtime_on_credential_change(settings={"llm": {"providers": {}}})

    fake_client = MagicMock()
    fake_client.provider_name = "openai"
    fake_client.generate = AsyncMock(side_effect=["OK", "", RuntimeError("boom very_secret_api_key_999")])
    with patch("monika.infrastructure.adapters.settings_runtime_adapter.create_client", return_value=fake_client):
        res_ok = await adapter.test_llm_model(
            model_id="gpt-test",
            settings={"llm": {"model_catalog": {"gpt-test": {"provider": "openai"}}}},
        )
        assert res_ok["ok"] is True and res_ok["preview"] == "OK" and res_ok["provider"] == "openai"

        res_empty = await adapter.test_llm_model(model_id="gpt-test", settings={"llm": {}})
        assert res_empty["ok"] is False and "empty" in str(res_empty["error"]).lower()

        res_err = await adapter.test_llm_model(model_id="gpt-test", settings={})
        assert res_err["ok"] is False
        assert "very_secret_api_key_999" not in str(res_err["error"])

    fake_proc_ok = MagicMock(is_running=True)
    fake_proc_ok.ensure_started = AsyncMock(return_value=True)
    fake_proc_ok.list_tools = AsyncMock(return_value=[{"name": "query_sql"}])
    fake_proc_ok.stop = AsyncMock()

    fake_proc_fail = MagicMock(is_running=False)
    fake_proc_fail.ensure_started = AsyncMock(return_value=False)
    fake_proc_fail.stop = AsyncMock()

    fake_proc_exc = MagicMock(is_running=False)
    fake_proc_exc.ensure_started = AsyncMock(side_effect=RuntimeError("conn err very_secret_api_key_999"))
    fake_proc_exc.stop = AsyncMock()

    with patch(
        "monika.infrastructure.adapters.settings_runtime_adapter.McpServerProcess",
        side_effect=[fake_proc_ok, fake_proc_fail, fake_proc_exc],
    ):
        ok_probe = await adapter.test_mcp_client(
            server_name="sql", server_cfg={"transport": "stdio", "command": "python"}
        )
        assert ok_probe["ok"] is True and ok_probe["tools"] == ["query_sql"]

        fail_probe = await adapter.test_mcp_client(
            server_name="sql", server_cfg={"transport": "stdio", "command": "python"}
        )
        assert fail_probe["ok"] is False

        exc_probe = await adapter.test_mcp_client(
            server_name="sql", server_cfg={"transport": "stdio", "command": "python"}
        )
        assert exc_probe["ok"] is False and "very_secret_api_key_999" not in str(exc_probe["error"])

    fake_mgr = MagicMock()
    fake_mgr.servers = {"s1": MagicMock(is_running=True)}
    fake_mgr.schema_cache.get_cached_tools = MagicMock(return_value=[{"name": "tool_a"}])
    fake_mgr.initialize_servers = AsyncMock(return_value=1)
    with (
        patch(
            "monika.infrastructure.adapters.settings_runtime_adapter.McpClientManager.get_instance",
            return_value=fake_mgr,
        ),
        patch("monika.infrastructure.adapters.settings_runtime_adapter.McpClientManager.reset_instance"),
    ):
        assert adapter.get_mcp_clients_status(settings={"mcp": "invalid"}) == {}
        status_map = adapter.get_mcp_clients_status(
            settings={"mcp": {"client": {"servers": {"s1": {"transport": "stdio"}}}}}
        )
        assert status_map["s1"]["running"] is True and status_map["s1"]["cached_tools"] == ["tool_a"]
        assert await adapter.reload_mcp_clients(settings={}, initialize_enabled=False) == 0
        assert await adapter.reload_mcp_clients(settings={}, initialize_enabled=True) == 1

    cookie_target = tmp_path / "sessions" / "twitter_session_alpha.json"
    info_missing = adapter.inspect_cookie_file(target_path=cookie_target)
    assert info_missing["exists"] is False

    written_info = adapter.normalize_and_write_cookies(
        target_path=cookie_target,
        raw_cookies=json.dumps({"cookies": [{"name": "auth_token", "value": "secret_tok"}]}),
        default_domain=".x.com",
    )
    assert written_info["cookie_count"] == 1
    inspected = adapter.inspect_cookie_file(target_path=cookie_target)
    assert inspected["exists"] is True and inspected["cookie_count"] == 1

    with pytest.raises(ValueError):
        adapter.normalize_and_write_cookies(target_path=cookie_target, raw_cookies=[], default_domain=".x.com")

    class _FakeSessionCtx:
        async def __aenter__(self):
            return MagicMock()

        async def __aexit__(self, *args):
            return None

    with (
        patch("monika.infrastructure.adapters.settings_runtime_adapter.get_session", return_value=_FakeSessionCtx()),
        patch(
            "monika.infrastructure.adapters.settings_runtime_adapter.CostTracker.check_and_update_budget_status",
            new=AsyncMock(return_value={"is_paused": False, "daily_cost": 0.1}),
        ),
        patch(
            "monika.infrastructure.adapters.settings_runtime_adapter.CostTracker.get_rolling_7day_cost",
            new=AsyncMock(return_value={"total_cost": 1.2}),
        ),
        patch(
            "monika.infrastructure.adapters.settings_runtime_adapter.CostTracker.clear_budget_pause",
            new=AsyncMock(),
        ) as mock_clear,
    ):
        b_status = await adapter.get_budget_status(settings={})
        assert b_status["rolling_7d"] == {"total_cost": 1.2}
        await adapter.clear_budget_pause(bucket="trading")
        mock_clear.assert_awaited_once()


# ---------------------------------------------------------------------------
# 4. CookieVaultService, Coercers & Quarantine Healing
# ---------------------------------------------------------------------------


def test_cookie_vault_and_coercers(tmp_path: Path):
    assert as_int(True, 7) == 7
    assert as_int(12.9) == 12
    assert as_int("42") == 42
    assert as_int("bad", 3) == 3
    assert as_int(object(), 5) == 5
    assert as_str_list(["a", 1]) == ["a", "1"]
    assert as_str_list("nope") == []

    sessions_dir = tmp_path / "sessions"
    res_tv = CookieVaultService.upload_cookie_session(
        name="anything",
        platform="tradingview",
        cookies_json={"sessionid": "tv_secret_123"},
        session_dir=sessions_dir,
    )
    assert res_tv["name"] == "tv_session.json" and res_tv["cookie_count"] == 1

    res_tw = CookieVaultService.upload_cookie_session(
        name="twitter_session_desk1.json",
        platform="twitter",
        cookies_json=[{"name": "auth_token", "value": "tw_secret"}],
        session_dir=sessions_dir,
    )
    assert res_tw["name"] == "twitter_session_desk1.json"

    q_path = sessions_dir / "twitter_quarantined.json"
    tw_file = sessions_dir / "twitter_session_desk1.json"
    q_path.write_text(
        json.dumps({str(tw_file): (datetime.now(UTC) - timedelta(minutes=5)).isoformat()}), encoding="utf-8"
    )

    assert inspect_twitter_session_health(session_dir=sessions_dir)["status"] == "degraded"
    listed = CookieVaultService.list_cookie_sessions(session_dir=sessions_dir)
    assert listed["count"] == 2
    assert any(s["quarantined"] is True for s in listed["sessions"])

    t_bad = CookieVaultService.test_cookie_session(name="twitter_session_desk1.json", session_dir=sessions_dir)
    assert t_bad["ok"] is False and t_bad["quarantined"] is True

    CookieVaultService.clear_twitter_quarantine(name="desk1", session_dir=sessions_dir)
    assert inspect_twitter_session_health(session_dir=sessions_dir)["status"] == "healthy"
    assert CookieVaultService.test_cookie_session(name="desk1", session_dir=sessions_dir)["ok"] is True

    with pytest.raises(ValueError):
        CookieVaultService.resolve_cookie_target(sessions_dir=sessions_dir, platform="twitter", name="../evil")
    with pytest.raises(ValueError):
        CookieVaultService.resolve_cookie_target(sessions_dir=sessions_dir, platform="twitter", name="Bad Slug!")
    with pytest.raises(ValueError):
        CookieVaultService.resolve_cookie_target(sessions_dir=sessions_dir, platform="unknown", name="x")

    assert CookieVaultService.test_cookie_session(name="missing_tw", session_dir=sessions_dir)["ok"] is False
    CookieVaultService.delete_cookie_session(name="tv_session.json", session_dir=sessions_dir)
    with pytest.raises(FileNotFoundError):
        CookieVaultService.delete_cookie_session(name="tv_session.json", session_dir=sessions_dir)


# ---------------------------------------------------------------------------
# 5. SafeMode RBAC, Kill Bypass, Elevate & Settings/Vault/MCP API Routes
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_safe_mode_and_settings_vault_routes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    settings_path = _write_minimal_settings(tmp_path / "settings.yaml")
    env_file = tmp_path / ".env"
    env_file.write_text("GEMINI_API_KEY=AIzaOriginal123456\n", encoding="utf-8")

    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_key_99,operator:ops_key_55,viewer:view_key_11")
    monkeypatch.setenv("DASHBOARD_ELEVATE_PIN", "9988")
    monkeypatch.setattr(config_route_mod, "_resolve_settings_path", lambda: str(settings_path))
    monkeypatch.setattr(EnvFileManager, "get_default_env_path", staticmethod(lambda: str(env_file)))

    app = assemble_unified_dashboard_app()
    fake_exec = MagicMock()
    fake_exec.kill_switch = AsyncMock(return_value={"status": "killed", "closed_positions": 0})
    set_dashboard_dependencies(execution_service=fake_exec)

    # Track PTY and WS downgrade hooks for Safe Mode
    fake_pty_ws = MagicMock()
    fake_pty_ws.close = AsyncMock()
    admin_fp = SafeModeManager.principal_fingerprint("adm_key_99")
    _active_pty_sockets[fake_pty_ws] = admin_fp

    fake_ops = MagicMock()
    fake_ops.refresh_llm_runtime_on_credential_change = MagicMock()
    fake_ops.register_vault_secret = MagicMock()
    fake_ops.test_llm_model = AsyncMock(
        return_value={
            "ok": True,
            "model_id": "gpt-test",
            "provider": "openai",
            "latency_ms": 12.5,
            "preview": "OK",
            "error": None,
        }
    )
    fake_ops.get_mcp_clients_status = MagicMock(return_value={})
    fake_ops.reload_mcp_clients = AsyncMock(return_value=0)
    fake_ops.test_mcp_client = AsyncMock(
        return_value={
            "ok": True,
            "name": "existing_stdio",
            "latency_ms": 8.0,
            "tools_count": 1,
            "tools": ["ping"],
            "error": None,
        }
    )
    fake_ops.normalize_and_write_cookies = InfrastructureSettingsRuntimeAdapter().normalize_and_write_cookies
    fake_ops.inspect_cookie_file = InfrastructureSettingsRuntimeAdapter().inspect_cookie_file
    fake_ops.get_budget_status = AsyncMock(
        return_value={"trading": {"is_paused": False}, "general": {"is_paused": False}}
    )
    fake_ops.clear_budget_pause = AsyncMock()

    fake_op_store = MagicMock()
    fake_op_store.configure_llm_rate_limiters = MagicMock()
    fake_op_store.invalidate_cost_tracker_cache = MagicMock()

    container = app.state.container
    container.register("settings_runtime_ops", fake_ops)
    container.register("service_operator_store", fake_op_store)

    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # Viewer cannot access admin settings/vault endpoints
        r_view = await client.get("/api/v1/credentials/env", headers={"X-API-Key": "view_key_11"})
        assert r_view.status_code == 403

        # Viewer cannot escalate above authenticated role
        r_view_sm = await client.post(
            "/api/v1/auth/safe-mode",
            headers={"X-API-Key": "view_key_11"},
            json={"target_role": "operator"},
        )
        assert r_view_sm.status_code == 403

        # Admin enters Safe Mode -> viewer
        r_sm = await client.post(
            "/api/v1/auth/safe-mode",
            headers={"X-API-Key": "adm_key_99"},
            json={"target_role": "viewer"},
        )
        assert r_sm.status_code == 200
        assert r_sm.json()["role"] == "viewer"
        assert r_sm.json()["authenticated_role"] == "admin"
        assert r_sm.json()["safe_mode"] is True
        fake_pty_ws.close.assert_awaited_once()

        # In Safe Mode, /credentials/env is blocked (403)
        assert (await client.get("/api/v1/credentials/env", headers={"X-API-Key": "adm_key_99"})).status_code == 403

        # Yet emergency /kill MUST remain reachable during Safe Mode
        r_kill = await client.post("/api/v1/kill", headers={"X-API-Key": "adm_key_99"})
        assert r_kill.status_code == 200
        assert fake_exec.kill_switch.await_count == 1
        disarm_estop()

        # Elevate fails with bad PIN, succeeds with valid PIN
        assert (
            await client.post("/api/v1/auth/elevate", headers={"X-API-Key": "adm_key_99"}, json={"pin": "0000"})
        ).status_code == 403
        r_elev = await client.post(
            "/api/v1/auth/elevate",
            headers={"X-API-Key": "adm_key_99"},
            json={"pin": "9988"},
        )
        assert r_elev.status_code == 200 and r_elev.json()["safe_mode"] is False

        # Test Model Probe
        r_mtest = await client.post(
            "/api/v1/config/models/test",
            headers={"X-API-Key": "adm_key_99"},
            json={"model_id": "gpt-test"},
        )
        assert r_mtest.status_code == 200 and r_mtest.json()["ok"] is True

        # Budget & Rate Limiters CRUD + clear-pause
        r_bget = await client.get("/api/v1/config/budget-and-limits", headers={"X-API-Key": "adm_key_99"})
        assert r_bget.status_code == 200 and r_bget.json()["daily_budget_usd"] == 5.0

        r_bput = await client.put(
            "/api/v1/config/budget-and-limits",
            headers={"X-API-Key": "adm_key_99"},
            json={
                "daily_budget_usd": 9.5,
                "daily_token_budget": 200000,
                "buckets": {"trading": {"enforce": True, "daily_budget_usd": 8.0}},
                "provider_rate_limits": {"gemini": {"enabled": True, "max_concurrent_per_key": 4}},
            },
        )
        assert r_bput.status_code == 200 and r_bput.json()["daily_budget_usd"] == 9.5

        r_bclear = await client.post(
            "/api/v1/config/budget/clear-pause",
            headers={"X-API-Key": "adm_key_99"},
            json={"bucket": "trading"},
        )
        assert r_bclear.status_code == 200 and "trading" in r_bclear.json()["message"]

        # MCP Clients GET (masked secrets) + executable allowlist enforcement + CRUD + test
        r_mget = await client.get("/api/v1/mcp/clients", headers={"X-API-Key": "adm_key_99"})
        assert r_mget.status_code == 200
        srv = r_mget.json()["servers"][0]
        assert srv["auth_token_masked"] == "********"
        assert srv["env"]["API_SECRET_TOKEN"] == "********"
        assert srv["env"]["PUBLIC_MODE"] == "fast"

        # Disallow bash/powershell executable
        r_mbad = await client.post(
            "/api/v1/mcp/clients",
            headers={"X-API-Key": "adm_key_99"},
            json={"name": "bad_shell", "enabled": True, "transport": "stdio", "command": "bash", "args": ["-c", "id"]},
        )
        assert r_mbad.status_code == 422

        # Preserve masked auth_token/env on upsert + create HTTP MCP + test + delete
        r_mput = await client.put(
            "/api/v1/mcp/clients/existing_stdio",
            headers={"X-API-Key": "adm_key_99"},
            json={
                "name": "existing_stdio",
                "enabled": True,
                "transport": "stdio",
                "command": "python",
                "args": ["-m", "dummy_server"],
                "env": {"API_SECRET_TOKEN": "********", "PUBLIC_MODE": "strict"},
                "auth_token": "********",
            },
        )
        assert r_mput.status_code == 200
        r_mprobe = await client.post("/api/v1/mcp/clients/existing_stdio/test", headers={"X-API-Key": "adm_key_99"})
        assert r_mprobe.status_code == 200 and r_mprobe.json()["tools"] == ["ping"]

        assert (
            await client.delete("/api/v1/mcp/clients/existing_stdio", headers={"X-API-Key": "adm_key_99"})
        ).status_code == 200
        assert (
            await client.delete("/api/v1/mcp/clients/existing_stdio", headers={"X-API-Key": "adm_key_99"})
        ).status_code == 404

        # Env Credential Vault CRUD & Allowlist
        r_cget = await client.get("/api/v1/credentials/env", headers={"X-API-Key": "adm_key_99"})
        assert r_cget.status_code == 200
        keys_returned = {item["key"]: item for item in r_cget.json()["items"]}
        assert "CUSTOM_LLM_PRO_API_KEY" in keys_returned
        assert keys_returned["GEMINI_API_KEY"]["masked_preview"] == "****3456"

        # Reject blocked/disallowed env key
        r_cbad = await client.put(
            "/api/v1/credentials/env",
            headers={"X-API-Key": "adm_key_99"},
            json={"entries": {"DASHBOARD_API_KEY": "hijack"}},
        )
        assert r_cbad.status_code == 422

        # Skip placeholder '********' and update CUSTOM_LLM_PRO_API_KEY + delete
        r_cput = await client.put(
            "/api/v1/credentials/env",
            headers={"X-API-Key": "adm_key_99"},
            json={"entries": {"GEMINI_API_KEY": "********", "CUSTOM_LLM_PRO_API_KEY": "cust-key-xyz99"}},
        )
        assert r_cput.status_code == 200 and r_cput.json()["updated_keys"] == ["CUSTOM_LLM_PRO_API_KEY"]
        assert (
            await client.delete("/api/v1/credentials/env/CUSTOM_LLM_PRO_API_KEY", headers={"X-API-Key": "adm_key_99"})
        ).status_code == 200

        # Cookie Sessions HTTP endpoints
        r_sadd = await client.post(
            "/api/v1/credentials/sessions",
            headers={"X-API-Key": "adm_key_99"},
            json={"name": "acct1", "platform": "twitter", "cookies_json": [{"name": "auth_token", "value": "sec_1"}]},
        )
        assert r_sadd.status_code == 200 and r_sadd.json()["name"] == "twitter_session_acct1.json"
        assert (
            await client.get("/api/v1/credentials/sessions", headers={"X-API-Key": "adm_key_99"})
        ).status_code == 200
        r_stest = await client.post(
            "/api/v1/credentials/sessions/twitter_session_acct1.json/test",
            headers={"X-API-Key": "adm_key_99"},
        )
        assert r_stest.status_code == 200 and r_stest.json()["ok"] is True
        r_sq = await client.post(
            "/api/v1/credentials/sessions/clear-quarantine",
            headers={"X-API-Key": "adm_key_99"},
        )
        assert r_sq.status_code == 200
        assert (
            await client.delete(
                "/api/v1/credentials/sessions/twitter_session_acct1.json",
                headers={"X-API-Key": "adm_key_99"},
            )
        ).status_code == 200

    await close_pty_sessions_for_fingerprint("nonexistent_fp")
    await downgrade_agent_chat_sessions_for_fingerprint("nonexistent_fp", Role.VIEWER)
    assert "OPENAI_API_KEY" in MUTABLE_CREDENTIAL_ENV_KEYS


@pytest.mark.asyncio
async def test_fase6_edge_and_error_branches_for_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from monika.application.services.cookie_vault_service import _parse_iso_utc
    from monika.application.services.settings_vault_service import _read_yaml_dict, load_effective_settings

    # 1. Helper edge branches & adapter cleanup/failure branches
    assert _read_yaml_dict(tmp_path / "missing.yaml") == {}
    assert await load_effective_settings(tmp_path / "missing.yaml", {"a": 1}) == {"a": 1}
    naive_dt = _parse_iso_utc("2026-01-01T12:00:00")
    assert naive_dt is not None and naive_dt.tzinfo == UTC
    assert _parse_iso_utc("not-a-date") is None

    adapter = InfrastructureSettingsRuntimeAdapter()
    assert adapter.get_mcp_clients_status(settings={"mcp": {"client": {"servers": "invalid"}}}) == {}

    cookie_tmp_test = tmp_path / "sessions" / "twitter_session_lock.json"
    with (
        patch("monika.infrastructure.adapters.settings_runtime_adapter.os.replace", side_effect=OSError("locked")),
        patch("pathlib.Path.unlink", side_effect=OSError("busy")),
    ):
        with pytest.raises(OSError):
            adapter.normalize_and_write_cookies(
                target_path=cookie_tmp_test,
                raw_cookies=[{"name": "auth_token", "value": "x"}],
                default_domain=".x.com",
            )

    # 2. CookieVaultService edge cases: empty dir, poisoned/non-file, non-dict quarantine, partial quarantine clear, TV test, traversal check
    sdir = tmp_path / "edge_sessions"
    empty_list = CookieVaultService.list_cookie_sessions(session_dir=sdir)
    assert empty_list["count"] == 0
    assert CookieVaultService.clear_twitter_quarantine(name="d1", session_dir=sdir)["cookie_count"] == 0

    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / "twitter_session_poisoned.json").write_text("[]", encoding="utf-8")
    (sdir / "twitter_session_dir.json").mkdir()
    CookieVaultService.upload_cookie_session(
        name="tv",
        platform="tradingview",
        cookies_json=[{"name": "sessionid", "value": "tv_val"}],
        session_dir=sdir,
    )
    assert CookieVaultService.test_cookie_session(name="tv_session.json", session_dir=sdir)["has_auth_cookies"] is True

    legacy_file = sdir / "twitter_session.json"
    legacy_file.write_text(json.dumps([{"name": "auth_token", "value": "legacy"}]), encoding="utf-8")
    CookieVaultService.upload_cookie_session(
        name="d2",
        platform="twitter",
        cookies_json=[{"name": "auth_token", "value": "d2_val"}],
        session_dir=sdir,
    )
    q_file = sdir / "twitter_quarantined.json"
    q_file.write_text("[]", encoding="utf-8")
    assert CookieVaultService._load_active_quarantine_keys(sdir) == set()

    fresh_ts = (datetime.now(UTC) - timedelta(minutes=2)).isoformat()
    old_ts = (datetime.now(UTC) - timedelta(hours=10)).isoformat()
    q_file.write_text(
        json.dumps(
            {"twitter_session.json": fresh_ts, "twitter_session_d2.json": fresh_ts, "expired": old_ts, "bad": 123}
        ),
        encoding="utf-8",
    )
    partial = CookieVaultService.clear_twitter_quarantine(name="twitter_session.json", session_dir=sdir)
    assert partial["cookie_count"] == 3  # remaining keys persisted back atomically
    listed = CookieVaultService.list_cookie_sessions(session_dir=sdir)
    assert any(item["name"] == "twitter_session.json" for item in listed["sessions"])
    cleared_all = CookieVaultService.clear_twitter_quarantine(name=None, session_dir=sdir)
    assert cleared_all["cookie_count"] == 0 and not q_file.exists()

    with patch.object(Path, "is_relative_to", return_value=False):
        with pytest.raises(ValueError, match="Path traversal blocked"):
            CookieVaultService.resolve_cookie_target(sessions_dir=sdir, platform="twitter", name="ok_slug")

    # 3. SettingsVaultService validation error branches & HTTP route edge paths
    with pytest.raises(ValueError):
        await SettingsVaultService.test_model(model_id="   ", settings_path=tmp_path / "missing.yaml")

    view_minimal = SettingsVaultService._extract_budget_view(
        {
            "llm": {
                "providers": {
                    "broken": "not_dict",
                    "openai": {"enabled": True, "rate_limits": {"tpm_safety_factor": None}},
                    "gemini": {"enabled": None, "rate_limits": {"max_concurrent_per_key": 3}},
                }
            }
        },
        {},
    )
    assert (
        view_minimal["buckets"] == {} and view_minimal["provider_rate_limits"]["gemini"]["max_concurrent_per_key"] == 3
    )

    # _resolve_catalog_doc edge fallbacks: missing sibling, non-dict YAML, invalid YAML
    edge_dir = tmp_path / "sib_edges"
    edge_dir.mkdir(parents=True, exist_ok=True)
    assert SettingsVaultService._resolve_catalog_doc(edge_dir / "settings.yaml") is not None
    (edge_dir / "models.yaml").write_text("- not-a-dict\n", encoding="utf-8")
    assert SettingsVaultService._resolve_catalog_doc(edge_dir / "settings.yaml") is not None
    (edge_dir / "models.yaml").write_text("bad: [\n", encoding="utf-8")
    assert SettingsVaultService._resolve_catalog_doc(edge_dir / "settings.yaml") is not None

    for bad_name, bad_payload, base in [
        ("bad name!", {"transport": "stdio", "command": "python"}, None),
        ("ok_name", {"transport": "grpc", "command": "python"}, None),
        ("ok_name", {"transport": "stdio", "command": ""}, None),
        ("ok_name", {"transport": "stdio", "command": "python;id"}, None),
        ("ok_name", {"transport": "stdio", "command": "python", "args": ["ok", "a|b"]}, None),
        ("ok_name", {"transport": "http", "url": ""}, None),
        ("ok_name", {"transport": "sse", "url": "ftp://bad"}, None),
        ("ok_name", {"transport": "stdio", "command": "python", "env": {"NO_BASE": "********"}}, None),
        ("ok_name", {"transport": "stdio", "command": "python", "auth_token": "********"}, None),
    ]:
        with pytest.raises(ValueError):
            SettingsVaultService.validate_mcp_server_payload(bad_name, bad_payload, existing_server=base)

    http_valid = SettingsVaultService.validate_mcp_server_payload(
        "remote_mcp",
        {
            "transport": "http",
            "url": "https://mcp.example.com/sse",
            "env": {"  ": "skip", "OK_KEY": "val"},
            "auth_token": "tok_abc",
            "proxy": "http://127.0.0.1:8888",
            "timeout_seconds": 12.0,
        },
    )
    assert http_valid["proxy"] == "http://127.0.0.1:8888" and http_valid["timeout_seconds"] == 12.0

    # No env & whitespace auth_token branch in validate_mcp_server_payload
    minimal_stdio = SettingsVaultService.validate_mcp_server_payload(
        "min_stdio",
        {"transport": "stdio", "command": "python", "env": None, "auth_token": "   "},
    )
    assert "env" not in minimal_stdio and "auth_token" not in minimal_stdio

    # Allowed credential keys ignores non-dict, malformed env names, blocked env vars, and None model_catalog
    assert "GEMINI_API_KEY" in SettingsVaultService.get_allowed_credential_keys({"llm": {"model_catalog": None}})
    allowed_creds = SettingsVaultService.get_allowed_credential_keys(
        {
            "llm": {
                "model_catalog": {
                    "m_bad": "not_a_dict",
                    "m_empty": {"api_key_env": "1BAD-NAME"},
                    "m_blocked": {"api_key_env": "DASHBOARD_API_KEY"},
                }
            }
        }
    )
    assert "DASHBOARD_API_KEY" not in allowed_creds

    settings_path = _write_minimal_settings(tmp_path / "edge_settings.yaml")
    env_file = tmp_path / ".edge_env"
    env_file.write_text("GEMINI_API_KEY=AIzaOriginal123456\n", encoding="utf-8")

    monkeypatch.setenv("DASHBOARD_API_KEYS", "admin:adm_key_99")
    monkeypatch.setattr(config_route_mod, "_resolve_settings_path", lambda: str(settings_path))
    monkeypatch.setattr(EnvFileManager, "get_default_env_path", staticmethod(lambda: str(env_file)))

    app = assemble_unified_dashboard_app()
    fake_ops = MagicMock()
    fake_ops.refresh_llm_runtime_on_credential_change = MagicMock()
    fake_ops.register_vault_secret = MagicMock()
    fake_ops.get_mcp_clients_status = MagicMock(return_value={})
    fake_ops.reload_mcp_clients = AsyncMock(return_value=0)
    fake_ops.test_mcp_client = AsyncMock(return_value={"ok": False, "name": "missing", "error": "down"})
    fake_ops.get_budget_status = AsyncMock(return_value={})
    fake_ops.clear_budget_pause = AsyncMock()
    app.state.container.register("settings_runtime_ops", fake_ops)

    fake_op_store = MagicMock()
    fake_op_store.configure_llm_rate_limiters = MagicMock()
    fake_op_store.invalidate_cost_tracker_cache = MagicMock()
    app.state.container.register("service_operator_store", fake_op_store)

    transport = ASGITransport(app=app, client=("127.0.0.1", 50000))
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # Model test blank -> 400
        assert (
            await client.post(
                "/api/v1/config/models/test", headers={"X-API-Key": "adm_key_99"}, json={"model_id": "  "}
            )
        ).status_code == 400

        # Budget routes: empty PUT -> 400, bad bucket -> 422, full update + non-dict provider skipped + null clear-pause
        assert (
            await client.put("/api/v1/config/budget-and-limits", headers={"X-API-Key": "adm_key_99"}, json={})
        ).status_code == 400

        assert (
            await client.put(
                "/api/v1/config/budget-and-limits",
                headers={"X-API-Key": "adm_key_99"},
                json={
                    "cycle_budget": {"enforce": True, "max_cycle_cost_usd": 2.5},
                    "provider_rate_limits": {"openai": {"enabled": False}},
                },
            )
        ).status_code == 200

        await SettingsVaultService.update_budget_and_limits(
            patch={
                "provider_rate_limits": {
                    "ignored": "not_dict",
                    "openai": {"tpm_safety_factor": 0.8},
                    "anthropic": {"enabled": True},
                }
            },
            settings_path=settings_path,
            runtime_ops=fake_ops,
            operator_store=fake_op_store,
        )
        await SettingsVaultService.update_budget_and_limits(
            patch={"daily_budget_usd": 12.0},
            settings_path=settings_path,
            runtime_ops=fake_ops,
            operator_store=fake_op_store,
        )
        await SettingsVaultService.update_budget_and_limits(
            patch={"daily_budget_usd": 11.0},
            settings_path=tmp_path / "new_sub" / "fresh_settings.yaml",
            runtime_ops=fake_ops,
            operator_store=fake_op_store,
        )

        with pytest.raises(ValueError, match="Unsupported cost bucket"):
            await SettingsVaultService.update_budget_and_limits(
                patch={"buckets": {"invalid_bucket": {"enforce": True}}},
                settings_path=settings_path,
                runtime_ops=fake_ops,
                operator_store=fake_op_store,
            )

        assert (
            await client.put(
                "/api/v1/config/budget-and-limits",
                headers={"X-API-Key": "adm_key_99"},
                json={"buckets": {"unknown_b": {"enforce": True}}},
            )
        ).status_code == 422
        assert (
            await client.post("/api/v1/config/budget/clear-pause", headers={"X-API-Key": "adm_key_99"})
        ).status_code == 200

        # MCP routes error paths: invalid delete/test (422) and missing test (404)
        assert (
            await client.delete("/api/v1/mcp/clients/bad name!", headers={"X-API-Key": "adm_key_99"})
        ).status_code == 422
        assert (
            await client.post("/api/v1/mcp/clients/bad name!/test", headers={"X-API-Key": "adm_key_99"})
        ).status_code == 422
        assert (
            await client.post("/api/v1/mcp/clients/not_configured/test", headers={"X-API-Key": "adm_key_99"})
        ).status_code == 404

        # Env vault placeholders-only (no-op), OSError persistence, disallowed delete (422), OSError delete (500)
        r_noop = await client.put(
            "/api/v1/credentials/env",
            headers={"X-API-Key": "adm_key_99"},
            json={"entries": {"GEMINI_API_KEY": "********"}},
        )
        assert r_noop.status_code == 200 and r_noop.json()["updated_keys"] == []

        with patch.object(EnvFileManager, "update_env_values", return_value=False):
            r_err_put = await client.put(
                "/api/v1/credentials/env",
                headers={"X-API-Key": "adm_key_99"},
                json={"entries": {"GEMINI_API_KEY": "AIzaNewValue999"}},
            )
            assert r_err_put.status_code == 500

        assert (
            await client.delete("/api/v1/credentials/env/DASHBOARD_API_KEY", headers={"X-API-Key": "adm_key_99"})
        ).status_code == 422
        with patch.object(EnvFileManager, "delete_env_keys", return_value=False):
            assert (
                await client.delete("/api/v1/credentials/env/GEMINI_API_KEY", headers={"X-API-Key": "adm_key_99"})
            ).status_code == 500

        # Cookie routes error paths
        assert (
            await client.post(
                "/api/v1/credentials/sessions",
                headers={"X-API-Key": "adm_key_99"},
                json={"name": "Invalid Slug!", "platform": "twitter", "cookies_json": []},
            )
        ).status_code == 422
        assert (
            await client.delete("/api/v1/credentials/sessions/bad!name", headers={"X-API-Key": "adm_key_99"})
        ).status_code == 422
        assert (
            await client.delete(
                "/api/v1/credentials/sessions/twitter_session_missing.json",
                headers={"X-API-Key": "adm_key_99"},
            )
        ).status_code == 404
        (tmp_path / "sessions" / "twitter_quarantined.json").parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "sessions" / "twitter_quarantined.json").write_text("{}", encoding="utf-8")
        assert (
            await client.post(
                "/api/v1/credentials/sessions/clear-quarantine?name=bad!name", headers={"X-API-Key": "adm_key_99"}
            )
        ).status_code == 422
        assert (
            await client.post("/api/v1/credentials/sessions/bad!name/test", headers={"X-API-Key": "adm_key_99"})
        ).status_code == 422
