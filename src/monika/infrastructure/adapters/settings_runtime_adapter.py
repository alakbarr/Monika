# ==============================================================================
# File: infrastructure/adapters/settings_runtime_adapter.py
# Description: Concrete SettingsRuntimeOpsPort Implementation (LLM, MCP, Cookies, Budget)
# ==============================================================================

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import logging
import os
from pathlib import Path
import time
from typing import Optional

from monika.core.config.settings import reset_lkg_settings_cache
from monika.core.security.credential_vault import vault
from monika.core.security.http_auth import _restrict_file_permissions
from monika.core.security.log_redactor import redact_sensitive_text
from monika.core.serialization import fast_json
from monika.domain.ports.settings_vault_port import SettingsRuntimeOpsPort
from monika.infrastructure.browser.stealth_helpers import normalize_playwright_cookies
from monika.infrastructure.database.cost_tracker import CostTracker
from monika.infrastructure.database.db import get_session
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter
from monika.infrastructure.mcp.client import McpClientManager, McpServerProcess
from monika.infrastructure.providers.llm_factory import (
    EndpointBlackhole,
    ProviderCircuitBreaker,
    create_client,
)

logger = logging.getLogger("Monika.Infrastructure.SettingsRuntimeAdapter")


def _sanitize_error_text(exc: Exception) -> str:
    return vault.redact(redact_sensitive_text(str(exc)))


class InfrastructureSettingsRuntimeAdapter(SettingsRuntimeOpsPort):
    """Infrastructure adapter servicing Settings, Credentials, MCP Client & Cookie Vault ops."""

    def refresh_llm_runtime_on_credential_change(self, *, settings: Mapping[str, object]) -> None:
        reset_lkg_settings_cache()
        ProviderCircuitBreaker.reset()
        EndpointBlackhole.reset()
        GeminiRateLimiter.configure_from_settings(dict(settings))

    def register_vault_secret(self, value: str) -> None:
        vault.register_secret(value)

    async def test_llm_model(
        self,
        *,
        model_id: str,
        settings: Mapping[str, object],
        timeout_seconds: float = 15.0,
    ) -> dict[str, object]:
        settings_dict = dict(settings)
        catalog = settings_dict.get("llm", {})
        catalog_entry = catalog.get("model_catalog", {}).get(model_id, {}) if isinstance(catalog, dict) else {}
        provider = str(catalog_entry.get("provider") or "") if isinstance(catalog_entry, dict) else ""
        if not provider:
            from monika.core.models.resolver import resolve_model_entry
            from monika.core.models.store import ModelCatalogStore

            _, spec = resolve_model_entry(model_id, ModelCatalogStore.get_instance().get_snapshot())
            if spec is not None:
                provider = spec.provider

        started = time.perf_counter()
        try:
            client = create_client(model_id, settings_dict)
            if not provider:
                provider = str(getattr(client, "provider_name", getattr(client, "provider", "")) or "")
            async with asyncio.timeout(timeout_seconds):
                reply = await client.generate("Reply with OK.", max_tokens=16)
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            preview = redact_sensitive_text((reply or "").strip()[:120]) if reply else ""
            if not preview:
                return {
                    "ok": False,
                    "model_id": model_id,
                    "provider": provider,
                    "latency_ms": latency_ms,
                    "preview": None,
                    "error": "Model returned an empty response.",
                }
            return {
                "ok": True,
                "model_id": model_id,
                "provider": provider,
                "latency_ms": latency_ms,
                "preview": preview,
                "error": None,
            }
        except Exception as exc:
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            return {
                "ok": False,
                "model_id": model_id,
                "provider": provider,
                "latency_ms": latency_ms,
                "preview": None,
                "error": _sanitize_error_text(exc),
            }

    def get_mcp_clients_status(self, *, settings: Mapping[str, object]) -> dict[str, dict[str, object]]:
        settings_dict = dict(settings)
        mgr = McpClientManager.get_instance(settings_dict)
        mcp_cfg = settings_dict.get("mcp", {})
        client_cfg = mcp_cfg.get("client", {}) if isinstance(mcp_cfg, dict) else {}
        servers_cfg = client_cfg.get("servers", {}) if isinstance(client_cfg, dict) else {}

        statuses: dict[str, dict[str, object]] = {}
        if not isinstance(servers_cfg, dict):
            return statuses

        for srv_name, raw_cfg in servers_cfg.items():
            cfg_dict = dict(raw_cfg) if isinstance(raw_cfg, dict) else {}
            proc = mgr.servers.get(str(srv_name))
            cached_tools = mgr.schema_cache.get_cached_tools(str(srv_name), cfg_dict) or []
            tool_names = [str(item.get("name")) for item in cached_tools if isinstance(item, dict) and item.get("name")]
            statuses[str(srv_name)] = {
                "running": bool(proc.is_running) if proc is not None else False,
                "cached_tools_count": len(tool_names),
                "cached_tools": tool_names,
            }
        return statuses

    async def reload_mcp_clients(
        self,
        *,
        settings: Mapping[str, object],
        initialize_enabled: bool = False,
    ) -> int:
        settings_dict = dict(settings)
        McpClientManager.reset_instance()
        mgr = McpClientManager.get_instance(settings_dict)
        if not initialize_enabled:
            return 0
        return int(await mgr.initialize_servers())

    async def test_mcp_client(
        self,
        *,
        server_name: str,
        server_cfg: Mapping[str, object],
        timeout_seconds: float = 10.0,
    ) -> dict[str, object]:
        started = time.perf_counter()
        proc = McpServerProcess(server_name, dict(server_cfg))
        try:
            async with asyncio.timeout(timeout_seconds):
                is_started = await proc.ensure_started()
                if not is_started:
                    return {
                        "ok": False,
                        "name": server_name,
                        "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                        "tools_count": 0,
                        "tools": [],
                        "error": f"Failed to start MCP server '{server_name}'.",
                    }
                raw_tools = await proc.list_tools()
                tool_names = [
                    str(item.get("name")) for item in raw_tools if isinstance(item, dict) and item.get("name")
                ]
                return {
                    "ok": True,
                    "name": server_name,
                    "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                    "tools_count": len(tool_names),
                    "tools": tool_names[:50],
                    "error": None,
                }
        except Exception as exc:
            return {
                "ok": False,
                "name": server_name,
                "latency_ms": round((time.perf_counter() - started) * 1000.0, 2),
                "tools_count": 0,
                "tools": [],
                "error": _sanitize_error_text(exc),
            }
        finally:
            await proc.stop()

    def normalize_and_write_cookies(
        self,
        *,
        target_path: Path,
        raw_cookies: object,
        default_domain: str,
    ) -> dict[str, object]:
        cookie_input: object = raw_cookies
        if isinstance(raw_cookies, str):
            cookie_input = fast_json.loads(raw_cookies.encode("utf-8"))
        if isinstance(cookie_input, dict) and isinstance(cookie_input.get("cookies"), list):
            cookie_input = cookie_input["cookies"]

        normalized = normalize_playwright_cookies(cookie_input, default_domain=default_domain)
        if not normalized:
            raise ValueError("Cookie payload contained no valid entries after normalization.")

        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_suffix(".tmp")
        payload_bytes = fast_json.dumps_bytes(normalized)
        try:
            fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(payload_bytes)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, target_path)
            _restrict_file_permissions(target_path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    logger.debug("Temporary cookie upload file cleanup skipped for %s", tmp_path)

        domains = sorted({str(c.get("domain") or default_domain) for c in normalized})
        return {
            "cookie_count": len(normalized),
            "domains": domains,
        }

    def inspect_cookie_file(self, *, target_path: Path) -> dict[str, object]:
        if not target_path.exists() or not target_path.is_file():
            return {
                "exists": False,
                "cookie_count": 0,
                "domains": [],
                "cookie_names": [],
                "size_bytes": 0,
                "updated_at": None,
            }

        stat = target_path.stat()
        raw_data = fast_json.loads(target_path.read_bytes())
        normalized = normalize_playwright_cookies(raw_data)
        domains = sorted({str(c.get("domain") or "") for c in normalized if c.get("domain")})
        cookie_names = sorted({str(c.get("name") or "") for c in normalized if c.get("name")})
        from datetime import datetime, timezone

        updated_at = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat()
        return {
            "exists": True,
            "cookie_count": len(normalized),
            "domains": domains,
            "cookie_names": cookie_names,
            "size_bytes": int(stat.st_size),
            "updated_at": updated_at,
        }

    async def get_budget_status(self, *, settings: Mapping[str, object]) -> dict[str, object]:
        settings_dict = dict(settings)
        async with get_session() as session:
            trading_status = await CostTracker.check_and_update_budget_status(
                session,
                settings_dict,
                bucket="trading",
                notify=False,
            )
            general_status = await CostTracker.check_and_update_budget_status(
                session,
                settings_dict,
                bucket="general",
                notify=False,
            )
            autonomous_status = await CostTracker.check_and_update_budget_status(
                session,
                settings_dict,
                bucket="autonomous",
                notify=False,
            )
            rolling_7d = await CostTracker.get_rolling_7day_cost(session)
        return {
            "trading": {str(k): v for k, v in trading_status.items()},
            "general": {str(k): v for k, v in general_status.items()},
            "autonomous": {str(k): v for k, v in autonomous_status.items()},
            "rolling_7d": {str(k): v for k, v in rolling_7d.items()},
        }

    async def clear_budget_pause(self, *, bucket: Optional[str] = None) -> None:
        async with get_session() as session:
            await CostTracker.clear_budget_pause(session, bucket=bucket)


__all__ = ["InfrastructureSettingsRuntimeAdapter"]
