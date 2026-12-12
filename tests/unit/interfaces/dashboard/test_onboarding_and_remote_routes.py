"""Integration tests exercising all 20 S1-C Onboarding & Remote Devices FastAPI endpoints."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from monika.application.services.node_coordination_service import NodeCoordinationService
from monika.application.services.onboarding_wizard_service import OnboardingWizardService
from monika.application.services.remote_device_service import RemoteDeviceService
from monika.core.security.device_tokens import get_or_create_node_identity, get_pairing_ip_limiter
from monika.interfaces.dashboard.api import app


@pytest.mark.asyncio
async def test_all_20_onboarding_and_remote_routes_auth_and_contracts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_routes"))
    monkeypatch.setenv("DASHBOARD_API_KEY", "owner_route_secret_123")
    local_node = get_or_create_node_identity(label="RouteTest", deployment_mode="local")
    get_pairing_ip_limiter().clear()

    owner_headers = {
        "X-API-Key": "owner_route_secret_123",
        "X-Monika-Target-Node-Id": local_node.node_id,
    }

    monkeypatch.setattr(
        OnboardingWizardService,
        "get_status",
        AsyncMock(
            return_value={
                "standby_mode": True,
                "ai_ready": False,
                "active_providers": [],
                "mt5_terminals": [],
                "mt5_connected": False,
                "algo_trading_enabled": False,
                "ea_installed": False,
                "ea_heartbeat_alive": False,
                "ea_magic_match": False,
                "paired_devices_count": 0,
                "telegram_ready": False,
                "trader_profile_ready": False,
                "installation_tier": "trial",
                "deployment_mode": "local",
                "paper_trading_enabled": True,
                "tour_completed": False,
            }
        ),
    )
    monkeypatch.setattr(
        OnboardingWizardService,
        "probe_llm",
        AsyncMock(
            return_value={"ok": True, "latency_ms": 42.0, "message": "ok", "reconciled_disabled_providers": ["gemini"]}
        ),
    )
    monkeypatch.setattr(
        OnboardingWizardService,
        "list_mt5_terminals",
        AsyncMock(
            return_value=[
                {
                    "data_dir": "C:/MT5/D1",
                    "install_dir": "C:/MT5",
                    "terminal_exe": "",
                    "experts_dir": "",
                    "ea_installed": True,
                    "ea_sha256_match": True,
                }
            ]
        ),
    )
    monkeypatch.setattr(
        OnboardingWizardService,
        "probe_mt5",
        AsyncMock(
            return_value={
                "ok": True,
                "account_name": "FBS Demo",
                "balance": 5000.0,
                "currency": "USD",
                "algo_trading_enabled": True,
                "ea_installed": True,
                "message": "ok",
            }
        ),
    )
    monkeypatch.setattr(
        OnboardingWizardService,
        "install_ea",
        AsyncMock(
            return_value={
                "installed": True,
                "target_path": "C:/MT5/EA.ex5",
                "sha256": "abc",
                "ea_heartbeat_alive": False,
                "ea_magic_match": False,
                "message": "installed",
            }
        ),
    )
    monkeypatch.setattr(
        OnboardingWizardService,
        "probe_telegram",
        AsyncMock(
            return_value={"ok": True, "latency_ms": 25.0, "message": "@monika ok", "reconciled_disabled_providers": []}
        ),
    )
    monkeypatch.setattr(
        OnboardingWizardService,
        "save_trader_profile",
        AsyncMock(return_value={"status": "ok", "message": "saved", "details": None}),
    )
    monkeypatch.setattr(
        OnboardingWizardService,
        "complete_onboarding",
        AsyncMock(return_value={"promoted": True, "standby_mode": False, "startup_warnings": []}),
    )
    monkeypatch.setattr(
        OnboardingWizardService,
        "upgrade_trial_to_full",
        AsyncMock(
            return_value={
                "upgraded": True,
                "backup_path": "b.db",
                "backup_sha256": "h",
                "tables_migrated": 91,
                "rows_migrated": 10,
                "sequences_reset": 74,
                "tsvectors_recomputed": 3,
                "warnings": [],
            }
        ),
    )

    monkeypatch.setattr(
        RemoteDeviceService,
        "get_node_identity",
        staticmethod(
            lambda **_kw: {
                "node_id": local_node.node_id,
                "node_tag": local_node.node_tag,
                "label": local_node.label,
                "deployment_mode": "local",
                "installation_tier": "trial",
                "os_name": "windows",
                "app_version": "1.0.0",
                "standby_mode": False,
                "paper_trading_enabled": True,
            }
        ),
    )
    monkeypatch.setattr(
        NodeCoordinationService,
        "get_execution_lease_status",
        AsyncMock(
            return_value={
                "account_key": "mt5:demo:1",
                "holding_live_lease": True,
                "holder_node_id": local_node.node_id,
                "holder_node_tag": local_node.node_tag,
                "expires_at": "2026-12-09T00:00:00+00:00",
            }
        ),
    )
    monkeypatch.setattr(
        RemoteDeviceService,
        "create_pair_challenge",
        AsyncMock(
            return_value={
                "challenge_id": "chg_1",
                "otp_code": "ABCD-2345",
                "qr_uri": "monika://pair?c=ABCD-2345&p=PIN",
                "expires_at": "2026-12-09T00:02:00+00:00",
                "endpoints": ["https://127.0.0.1:8000"],
                "cert_pin_sha256": "A" * 43,
            }
        ),
    )
    monkeypatch.setattr(
        RemoteDeviceService,
        "exchange_pair_challenge",
        AsyncMock(
            return_value={
                "device_id": "dev_1",
                "device_token": "mkd_tok_1234567890",
                "node_identity": RemoteDeviceService.get_node_identity(),
            }
        ),
    )
    monkeypatch.setattr(
        RemoteDeviceService,
        "list_devices",
        AsyncMock(
            return_value=[
                {
                    "id": "dev_1",
                    "device_name": "Pixel",
                    "platform": "android",
                    "last_seen_at": None,
                    "last_ip": "100.64.0.2",
                    "active_ws_count": 0,
                    "created_at": "2026-12-09T00:00:00+00:00",
                }
            ]
        ),
    )
    monkeypatch.setattr(
        RemoteDeviceService,
        "revoke_device",
        AsyncMock(return_value={"status": "ok", "message": "revoked", "details": {"closed_ws_channels": 0}}),
    )
    monkeypatch.setattr(
        RemoteDeviceService,
        "register_push_token",
        AsyncMock(return_value={"status": "ok", "message": "updated", "details": None}),
    )
    tun_payload = {
        "lan_enabled": False,
        "lan_url": None,
        "lan_cert_pin": "A" * 43,
        "lan_network_profile": "private",
        "tailscale_installed": False,
        "tailscale_connected": False,
        "tailscale_ip": None,
        "tailscale_https_url": None,
        "cloudflare_enabled": False,
        "cloudflare_url": None,
    }
    monkeypatch.setattr(RemoteDeviceService, "get_tunnel_status", AsyncMock(return_value=tun_payload))
    monkeypatch.setattr(RemoteDeviceService, "configure_tunnel", AsyncMock(return_value=tun_payload))
    sync_bundle = {
        "source_node_id": local_node.node_id,
        "source_label": local_node.label,
        "exported_at": "2026-12-09T00:00:00+00:00",
        "settings_patch": {"trading": {"asset_universe": ["XAUUSD"]}},
        "markdown_files": {"config/TRADING_SOUL.md": "# Soul\n"},
    }
    monkeypatch.setattr(NodeCoordinationService, "export_sync_bundle", AsyncMock(return_value=sync_bundle))
    monkeypatch.setattr(
        NodeCoordinationService,
        "apply_sync_bundle",
        AsyncMock(
            return_value={
                "applied": True,
                "dry_run": False,
                "changed_keys": ["trading.asset_universe"],
                "rejected_keys": [],
                "backup_path": "b.yaml",
            }
        ),
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as client:
        # Unauthenticated remote requests fail closed on owner routes
        unauth = await client.get("/api/v1/onboarding/status", headers={"X-Forwarded-For": "100.64.0.5"})
        assert unauth.status_code in (401, 403)

        # Public /api/v1/remote/pair/exchange succeeds without Owner API key when OTP valid (incl X-Forwarded-For & default port)
        pub_ex = await client.post(
            "/api/v1/remote/pair/exchange",
            headers={"X-Forwarded-For": "100.64.0.99"},
            json={"otp_code": "ABCD-2345", "device_name": "Pixel 9", "platform": "android"},
        )
        assert pub_ex.status_code == 200 and pub_ex.json()["device_token"].startswith("mkd_")
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as noport_client:
            assert (await noport_client.get("/api/v1/remote/tunnel/status", headers=owner_headers)).status_code == 200

        # Wrong target node header blocked with 409 Conflict on mutation
        wrong_node = await client.post(
            "/api/v1/onboarding/probe-llm",
            headers={**owner_headers, "X-Monika-Target-Node-Id": "nd_wrong999999"},
            json={"provider": "gemini", "api_key": "k"},
        )
        assert wrong_node.status_code == 409

        # Exercise all 9 onboarding endpoints + all remaining 10 remote endpoints
        assert (await client.get("/api/v1/onboarding/status", headers=owner_headers)).status_code == 200
        assert (
            await client.post(
                "/api/v1/onboarding/probe-llm", headers=owner_headers, json={"provider": "gemini", "api_key": "k"}
            )
        ).status_code == 200
        assert (await client.get("/api/v1/onboarding/mt5-terminals", headers=owner_headers)).status_code == 200
        assert (
            await client.post(
                "/api/v1/onboarding/probe-mt5", headers=owner_headers, json={"login": 1, "password": "p", "server": "s"}
            )
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/onboarding/install-ea", headers=owner_headers, json={"terminal_data_dir": "C:/MT5/D1"}
            )
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/onboarding/probe-telegram",
                headers=owner_headers,
                json={"bot_token": "1:A", "admin_chat_id": "2"},
            )
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/onboarding/trader-profile",
                headers=owner_headers,
                json={"risk_preset": "balanced", "risk_per_trade_pct": 1.0, "trading_style": "swing"},
            )
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/onboarding/complete",
                headers=owner_headers,
                json={"mark_tour_completed": True, "promote_engine": True},
            )
        ).status_code == 200
        assert (
            await client.post(
                "/api/v1/onboarding/upgrade-tier",
                headers=owner_headers,
                json={"target_database_url": "postgresql+asyncpg://u:p@localhost/db", "dry_run": True},
            )
        ).status_code == 200

        assert (await client.get("/api/v1/remote/node/identity", headers=owner_headers)).status_code == 200
        assert (await client.get("/api/v1/remote/node/execution-lease", headers=owner_headers)).status_code == 200
        assert (await client.post("/api/v1/remote/pair/challenge", headers=owner_headers)).status_code == 200
        assert (await client.get("/api/v1/remote/devices", headers=owner_headers)).status_code == 200
        assert (await client.delete("/api/v1/remote/devices/dev_1", headers=owner_headers)).status_code == 200
        assert (
            await client.post("/api/v1/remote/devices/push-token", headers=owner_headers, json={"push_token": "fcm_x"})
        ).status_code == 200
        assert (await client.get("/api/v1/remote/tunnel/status", headers=owner_headers)).status_code == 200
        assert (
            await client.post("/api/v1/remote/tunnel/configure", headers=owner_headers, json={"enable_lan_tls": False})
        ).status_code == 200
        assert (await client.post("/api/v1/remote/config/export-sync", headers=owner_headers)).status_code == 200
        assert (
            await client.post(
                "/api/v1/remote/config/apply-sync",
                headers=owner_headers,
                json={"bundle": sync_bundle, "dry_run": False},
            )
        ).status_code == 200

        # Error-mapping branches on HTTP routes
        monkeypatch.setattr(
            OnboardingWizardService, "save_trader_profile", AsyncMock(side_effect=ValueError("bad risk"))
        )
        assert (
            await client.post(
                "/api/v1/onboarding/trader-profile",
                headers=owner_headers,
                json={"risk_preset": "balanced", "risk_per_trade_pct": 1.0, "trading_style": "swing"},
            )
        ).status_code == 422

        monkeypatch.setattr(
            OnboardingWizardService, "upgrade_trial_to_full", AsyncMock(side_effect=ValueError("bad url"))
        )
        assert (await client.post("/api/v1/onboarding/upgrade-tier", headers=owner_headers, json={})).status_code == 422
        monkeypatch.setattr(
            OnboardingWizardService, "upgrade_trial_to_full", AsyncMock(side_effect=RuntimeError("parity err"))
        )
        assert (await client.post("/api/v1/onboarding/upgrade-tier", headers=owner_headers, json={})).status_code == 500

        monkeypatch.setattr(RemoteDeviceService, "revoke_device", AsyncMock(side_effect=LookupError("not found")))
        assert (await client.delete("/api/v1/remote/devices/missing", headers=owner_headers)).status_code == 404
        monkeypatch.setattr(RemoteDeviceService, "revoke_device", AsyncMock(side_effect=ValueError("bad id")))
        assert (await client.delete("/api/v1/remote/devices/bad", headers=owner_headers)).status_code == 422

        monkeypatch.setattr(
            RemoteDeviceService, "register_push_token", AsyncMock(side_effect=PermissionError("no dev"))
        )
        assert (
            await client.post("/api/v1/remote/devices/push-token", headers=owner_headers, json={"push_token": "x"})
        ).status_code == 403
        monkeypatch.setattr(RemoteDeviceService, "register_push_token", AsyncMock(side_effect=ValueError("empty")))
        assert (
            await client.post("/api/v1/remote/devices/push-token", headers=owner_headers, json={"push_token": "x"})
        ).status_code == 422
        monkeypatch.setattr(RemoteDeviceService, "register_push_token", AsyncMock(side_effect=LookupError("missing")))
        assert (
            await client.post("/api/v1/remote/devices/push-token", headers=owner_headers, json={"push_token": "x"})
        ).status_code == 404

        monkeypatch.setattr(RemoteDeviceService, "configure_tunnel", AsyncMock(side_effect=ValueError("public")))
        assert (await client.post("/api/v1/remote/tunnel/configure", headers=owner_headers, json={})).status_code == 422
        monkeypatch.setattr(RemoteDeviceService, "configure_tunnel", AsyncMock(side_effect=RuntimeError("ts fail")))
        assert (await client.post("/api/v1/remote/tunnel/configure", headers=owner_headers, json={})).status_code == 502

        monkeypatch.setattr(
            RemoteDeviceService, "exchange_pair_challenge", AsyncMock(side_effect=ValueError("bad dev"))
        )
        assert (
            await client.post(
                "/api/v1/remote/pair/exchange",
                json={"otp_code": "1234-5678", "device_name": "P", "platform": "android"},
            )
        ).status_code == 422
        monkeypatch.setattr(
            RemoteDeviceService, "exchange_pair_challenge", AsyncMock(side_effect=PermissionError("invalid"))
        )
        assert (
            await client.post(
                "/api/v1/remote/pair/exchange",
                json={"otp_code": "1234-5678", "device_name": "P", "platform": "android"},
            )
        ).status_code == 401
        monkeypatch.setattr(
            RemoteDeviceService, "exchange_pair_challenge", AsyncMock(side_effect=PermissionError("temporarily locked"))
        )
        assert (
            await client.post(
                "/api/v1/remote/pair/exchange",
                json={"otp_code": "1234-5678", "device_name": "P", "platform": "android"},
            )
        ).status_code == 429


def test_onboarding_and_remote_routes_hard_denied_for_ai_tool() -> None:
    """All /api/v1/onboarding/* and /api/v1/remote/* endpoints must be HARD_DENIED for monika_api."""
    from monika.core.security.api_route_policy import API_CLASS_HARD_DENIED, classify_api_route
    from monika.interfaces.dashboard.routes.onboarding import router as onboarding_router
    from monika.interfaces.dashboard.routes.remote_devices import router as remote_devices_router

    for rtr in (onboarding_router, remote_devices_router):
        for route in rtr.routes:
            path = str(getattr(route, "path", ""))
            for method in sorted(getattr(route, "methods", ()) or ()):
                if method in ("HEAD", "OPTIONS"):
                    continue
                decision = classify_api_route(method, path)
                assert decision.policy_class == API_CLASS_HARD_DENIED
                assert decision.allowed is False


@pytest.mark.asyncio
async def test_node_identity_and_onboarding_complete_resolve_live_agent_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Routes must resolve runtime `'agent'` registered by runtime_wiring so standby_mode reaches Desktop UI."""
    from types import SimpleNamespace

    from monika.core.container import ServiceContainer
    from monika.interfaces.dashboard.routes.common import set_dashboard_dependencies

    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "mhome_agent_key"))
    monkeypatch.setenv("DASHBOARD_API_KEY", "owner_agent_key_456")
    local_node = get_or_create_node_identity(label="LiveAgentKeyTest", deployment_mode="local")
    owner_headers = {
        "X-API-Key": "owner_agent_key_456",
        "X-Monika-Target-Node-Id": local_node.node_id,
    }

    standby_agent = SimpleNamespace(standby_mode=True)

    async def _promote() -> tuple[bool, list[str]]:
        standby_agent.standby_mode = False
        return True, []

    standby_agent.promote_from_onboarding = _promote
    monkeypatch.setattr(
        "monika.application.services.onboarding_wizard_service._safe_pairing_store",
        lambda: None,
    )

    test_container = ServiceContainer()
    set_dashboard_dependencies(
        container=test_container,
        settings={"installation_tier": "full", "paper_trading": {"enabled": True}},
        agent=standby_agent,
    )
    prev_container = getattr(app.state, "container", None)
    app.state.container = test_container
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            ident_resp = await client.get("/api/v1/remote/node/identity", headers=owner_headers)
            assert ident_resp.status_code == 200
            assert ident_resp.json()["standby_mode"] is True

            status_resp = await client.get("/api/v1/onboarding/status", headers=owner_headers)
            assert status_resp.status_code == 200
            assert status_resp.json()["standby_mode"] is True

            complete_resp = await client.post(
                "/api/v1/onboarding/complete",
                headers=owner_headers,
                json={"mark_tour_completed": False, "promote_engine": True},
            )
            assert complete_resp.status_code == 200
            assert complete_resp.json()["promoted"] is True
            assert complete_resp.json()["standby_mode"] is False

            ident_after = await client.get("/api/v1/remote/node/identity", headers=owner_headers)
            assert ident_after.status_code == 200
            assert ident_after.json()["standby_mode"] is False

            # Legacy 'trading_agent' container registration fallback remains supported
            legacy_container = ServiceContainer()
            legacy_agent = SimpleNamespace(standby_mode=True)
            legacy_container.register("settings", {"installation_tier": "trial", "paper_trading": {"enabled": True}})
            legacy_container.register("trading_agent", legacy_agent)
            app.state.container = legacy_container
            legacy_ident = await client.get("/api/v1/remote/node/identity", headers=owner_headers)
            assert legacy_ident.status_code == 200
            assert legacy_ident.json()["standby_mode"] is True
    finally:
        app.state.container = prev_container
