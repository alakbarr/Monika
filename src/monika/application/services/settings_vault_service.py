# ==============================================================================
# File: application/services/settings_vault_service.py
# Description: Application Service for Budget/Limits, Model Probe, MCP & Vaults
# ==============================================================================

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import copy
import logging
import os
from pathlib import Path
import re
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse

import yaml

from monika.core.container import resolve_port
from monika.application.services.cookie_vault_service import as_int, as_str_list, resolve_settings_ops
from monika.application.services.model_catalog_service import ModelCatalogService
from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.catalog_materializer import materialize_models_catalog
from monika.core.config.credential_catalog import (
    CREDENTIAL_SPEC_BY_KEY,
    PROTECTED_SPEC_BY_KEY,
    PROTECTED_SYSTEM_ENV_SPECS,
)
from monika.core.config.env_file_manager import EnvFileManager
from monika.core.config.file_lock import config_file_lock
from monika.core.config.schemas import McpServerConfig, TradingAgentConfig
from monika.core.config.security import (
    MUTABLE_CREDENTIAL_ENV_KEYS,
    is_sensitive_config_key,
    validate_credential_value,
    validate_env_mutation,
)
from monika.core.config.settings import load_settings
from monika.core.models.schema import ModelCatalogDocument
from monika.core.models.store import ModelCatalogLoadError, ModelCatalogStore, parse_catalog_document_cached
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort
from monika.domain.ports.settings_vault_port import SettingsRuntimeOpsPort

logger = logging.getLogger("Monika.Application.SettingsVaultService")

SETTINGS_VAULT_LOCK = config_file_lock()

ALLOWED_MCP_EXECUTABLES: frozenset[str] = frozenset(
    {
        "npx",
        "npx.cmd",
        "uvx",
        "uv",
        "python",
        "python3",
        "python.exe",
        "node",
        "node.exe",
        "docker",
        "bun",
        "bunx",
        "deno",
    }
)
_SHELL_METACHAR_RE = re.compile(r"[;&|`$><\r\n]")
_MCP_SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_PROVIDER_RATE_LIMIT_KEYS: tuple[str, ...] = (
    "hot_path_max_wait_seconds",
    "interactive_max_wait_seconds",
    "normal_max_wait_seconds",
    "max_concurrent_per_key",
    "tpm_safety_factor",
    "window_seconds",
    "rpd_alert_threshold_pct",
)


def _read_yaml_dict(settings_path: Path) -> Dict[str, Any]:
    if not settings_path.exists():
        return {}
    with open(settings_path, "r", encoding="utf-8") as fh:
        loaded = yaml.safe_load(fh)
    return loaded if isinstance(loaded, dict) else {}


def _read_and_materialize_yaml_sync(settings_path: Path) -> Dict[str, Any]:
    if settings_path.is_file():
        materialize_models_catalog(settings_path)
    return _read_yaml_dict(settings_path)


def _write_and_reload_yaml(settings_path: Path, merged: Dict[str, Any]) -> Dict[str, Any]:
    TradingAgentConfig.model_validate(merged)
    written = AtomicConfigWriter.write(settings_path, merged, create_backup=True)
    return load_settings(str(written))


async def load_effective_settings(
    settings_path: str | Path,
    fallback_settings: Optional[Mapping[str, object]] = None,
) -> Dict[str, Any]:
    path_str = str(settings_path)
    if path_str and await asyncio.to_thread(os.path.exists, path_str):
        return await asyncio.to_thread(load_settings, path_str)
    return dict(fallback_settings or {})


def _mask_env_map(raw_env: Mapping[str, Any]) -> Dict[str, str]:
    masked: Dict[str, str] = {}
    for k, v in sorted(raw_env.items()):
        key_str = str(k)
        val_str = "" if v is None else str(v)
        if is_sensitive_config_key(key_str) and val_str.strip():
            masked[key_str] = "********"
        else:
            masked[key_str] = val_str
    return masked


def _categorize_env_key(key: str) -> str:
    spec = CREDENTIAL_SPEC_BY_KEY.get(key.upper())
    if spec is not None:
        return spec.category
    return "llm"


class SettingsVaultService:
    """Unified Settings, Budget/Limits, Model Probe, MCP Client & Env Vault workflows."""

    @staticmethod
    def _ops(runtime_ops: Optional[SettingsRuntimeOpsPort] = None) -> SettingsRuntimeOpsPort:
        return resolve_settings_ops(runtime_ops)

    @classmethod
    async def test_model(
        cls,
        *,
        model_id: str,
        settings_path: str | Path,
        fallback_settings: Optional[Mapping[str, object]] = None,
        timeout_seconds: float = 15.0,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> Dict[str, Any]:
        clean_id = model_id.strip()
        if not clean_id:
            raise ValueError("model_id cannot be empty.")
        settings = await load_effective_settings(settings_path, fallback_settings)
        return await cls._ops(runtime_ops).test_llm_model(
            model_id=clean_id,
            settings=settings,
            timeout_seconds=timeout_seconds,
        )

    @classmethod
    def _extract_budget_view(
        cls,
        settings: Mapping[str, Any],
        live_status: Dict[str, Any],
        *,
        settings_path: Optional[Path | str] = None,
    ) -> Dict[str, Any]:
        cost_cfg = settings.get("cost_tracking", {}) if isinstance(settings.get("cost_tracking"), dict) else {}
        llm_cfg = settings.get("llm", {}) if isinstance(settings.get("llm"), dict) else {}
        cycle_cfg = llm_cfg.get("cycle_budget", {}) if isinstance(llm_cfg.get("cycle_budget"), dict) else {}
        providers_cfg = llm_cfg.get("providers", {}) if isinstance(llm_cfg.get("providers"), dict) else {}

        buckets: Dict[str, Dict[str, Any]] = {}
        for bucket_name in ("trading", "general", "autonomous"):
            raw_bucket = cost_cfg.get(bucket_name)
            if isinstance(raw_bucket, dict):
                default_enforce = bucket_name != "autonomous"
                buckets[bucket_name] = {
                    "enforce": bool(raw_bucket.get("enforce", default_enforce)),
                    "daily_budget_usd": raw_bucket.get("daily_budget_usd"),
                    "weekly_budget_usd": raw_bucket.get("weekly_budget_usd"),
                    "monthly_budget_usd": raw_bucket.get("monthly_budget_usd"),
                }

        provider_limits: Dict[str, Dict[str, Any]] = {}
        catalog_doc = cls._resolve_catalog_doc(settings_path)
        for pid, pspec in sorted(catalog_doc.providers.items()):
            rl_dump = pspec.rate_limits.model_dump(mode="python", exclude_none=True) if pspec.rate_limits else {}
            entry: Dict[str, Any] = {"provider": pid, "enabled": pspec.enabled}
            for field in _PROVIDER_RATE_LIMIT_KEYS:
                if field in rl_dump and rl_dump[field] is not None:
                    entry[field] = rl_dump[field]
            provider_limits[pid] = entry
        for p_name, raw_p in sorted(providers_cfg.items()):
            if not isinstance(raw_p, dict):
                continue
            raw_rl = raw_p.get("rate_limits")
            rl: Dict[str, Any] = dict(raw_rl) if isinstance(raw_rl, dict) else {}
            pid = str(p_name).strip().lower()
            entry = dict(provider_limits.get(pid) or {"provider": pid, "enabled": bool(raw_p.get("enabled", True))})
            if "enabled" in raw_p and raw_p["enabled"] is not None:
                entry["enabled"] = bool(raw_p["enabled"])
            for field in _PROVIDER_RATE_LIMIT_KEYS:
                if field in rl and rl[field] is not None:
                    entry[field] = rl[field]
            provider_limits[pid] = entry

        return {
            "status": "success",
            "enforce": bool(cost_cfg.get("enforce", True)),
            "daily_budget_usd": cost_cfg.get("daily_budget_usd", 3.0),
            "weekly_budget_usd": cost_cfg.get("weekly_budget_usd", 18.0),
            "monthly_budget_usd": cost_cfg.get("monthly_budget_usd", 60.0),
            "alert_threshold_pct": float(cost_cfg.get("alert_threshold_pct", 80.0)),
            "daily_token_budget": llm_cfg.get("daily_token_budget"),
            "daily_anthropic_limit": int(cost_cfg.get("daily_anthropic_limit", 0) or 0),
            "daily_gemini_limit": int(cost_cfg.get("daily_gemini_limit", 0) or 0),
            "daily_token_limit": int(cost_cfg.get("daily_token_limit", 0) or 0),
            "cycle_budget": {
                "enforce": bool(cycle_cfg.get("enforce", True)),
                "max_cycle_cost_usd": cycle_cfg.get("max_cycle_cost_usd"),
                "max_cycle_tokens": cycle_cfg.get("max_cycle_tokens"),
            },
            "buckets": buckets,
            "provider_rate_limits": provider_limits,
            "live_status": live_status,
        }

    @classmethod
    async def get_budget_and_limits(
        cls,
        *,
        settings_path: str | Path,
        fallback_settings: Optional[Mapping[str, object]] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> Dict[str, Any]:
        settings = await load_effective_settings(settings_path, fallback_settings)
        live_status = await cls._ops(runtime_ops).get_budget_status(settings=settings)
        return cls._extract_budget_view(settings, live_status, settings_path=settings_path)

    @classmethod
    async def update_budget_and_limits(
        cls,
        *,
        patch: Mapping[str, Any],
        settings_path: str | Path,
        on_reloaded: Optional[Callable[[Dict[str, Any]], bool]] = None,
        operator_store: Optional[ServiceOperatorStorePort] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> tuple[Dict[str, Any], Dict[str, Any], bool]:
        target_path = Path(str(settings_path))
        async with config_file_lock(target_path.parent):
            existing = await asyncio.to_thread(_read_and_materialize_yaml_sync, target_path)
            merged = copy.deepcopy(existing)
            cost_sec = merged.setdefault("cost_tracking", {})
            llm_sec = merged.setdefault("llm", {})

            for field in (
                "enforce",
                "daily_budget_usd",
                "weekly_budget_usd",
                "monthly_budget_usd",
                "alert_threshold_pct",
                "daily_anthropic_limit",
                "daily_gemini_limit",
                "daily_token_limit",
            ):
                if field in patch and patch[field] is not None:
                    cost_sec[field] = patch[field]

            if "daily_token_budget" in patch and patch["daily_token_budget"] is not None:
                llm_sec["daily_token_budget"] = patch["daily_token_budget"]

            if isinstance(patch.get("cycle_budget"), dict):
                cb = dict(llm_sec.get("cycle_budget") or {})
                cb.update({k: v for k, v in patch["cycle_budget"].items() if v is not None})
                llm_sec["cycle_budget"] = cb

            if isinstance(patch.get("buckets"), dict):
                for b_name, b_vals in patch["buckets"].items():
                    if b_name not in ("trading", "general", "autonomous"):
                        raise ValueError(f"Unsupported cost bucket: {b_name!r}")
                    bucket_dict = (
                        b_vals.model_dump(exclude_unset=True) if hasattr(b_vals, "model_dump") else dict(b_vals)
                    )
                    cur_bucket = dict(cost_sec.get(b_name) or {})
                    for k, v in bucket_dict.items():
                        if v is not None or k in ("daily_budget_usd", "weekly_budget_usd", "monthly_budget_usd"):
                            cur_bucket[k] = v
                    cost_sec[b_name] = cur_bucket

            if isinstance(patch.get("provider_rate_limits"), dict):
                await ModelCatalogService.update_provider_rate_limits(
                    patch["provider_rate_limits"], settings_path=target_path
                )

            updated = await asyncio.to_thread(_write_and_reload_yaml, target_path, merged)
            ModelCatalogStore.get_instance().bump_settings_version()
            reloaded = bool(on_reloaded(updated)) if on_reloaded is not None else False
            op_store = resolve_port("service_operator_store", ServiceOperatorStorePort, explicit=operator_store)
            op_store.configure_llm_rate_limiters(updated)
            op_store.invalidate_cost_tracker_cache()

        live_status = await cls._ops(runtime_ops).get_budget_status(settings=updated)
        return cls._extract_budget_view(updated, live_status, settings_path=target_path), updated, reloaded

    @classmethod
    async def clear_budget_pause(
        cls,
        *,
        bucket: Optional[str] = None,
        operator_store: Optional[ServiceOperatorStorePort] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> None:
        await cls._ops(runtime_ops).clear_budget_pause(bucket=bucket)
        op_store = resolve_port("service_operator_store", ServiceOperatorStorePort, explicit=operator_store)
        op_store.invalidate_cost_tracker_cache()

    @staticmethod
    def validate_mcp_server_payload(
        name: str,
        payload: Mapping[str, Any],
        *,
        existing_server: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        clean_name = name.strip()
        if not _MCP_SERVER_NAME_RE.fullmatch(clean_name):
            raise ValueError(f"Invalid MCP server name '{name}'. Use 1-64 characters [A-Za-z0-9_-].")

        transport = str(payload.get("transport") or "stdio").strip().lower()
        if transport not in ("stdio", "sse", "http"):
            raise ValueError(f"Unsupported MCP transport: {transport!r}")

        command = str(payload.get("command") or "").strip()
        args = [str(a) for a in (payload.get("args") or [])]
        url = str(payload.get("url") or "").strip() or None

        if transport == "stdio":
            if not command:
                raise ValueError("MCP stdio server requires a non-empty executable command.")
            if _SHELL_METACHAR_RE.search(command):
                raise ValueError("MCP command contains disallowed shell metacharacters.")
            cmd_base = Path(command).name.lower()
            if cmd_base not in ALLOWED_MCP_EXECUTABLES:
                raise ValueError(
                    f"Executable '{cmd_base}' is not in ALLOWED_MCP_EXECUTABLES; direct shell binaries are blocked."
                )
            for arg in args:
                if _SHELL_METACHAR_RE.search(arg):
                    raise ValueError("MCP arguments contain disallowed shell metacharacters.")
        else:
            if not url:
                raise ValueError(f"MCP {transport} server requires an http:// or https:// URL.")
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.netloc:
                raise ValueError(f"Invalid MCP URL '{url}'; only http:// or https:// URLs are permitted.")

        baseline = dict(existing_server or {})
        raw_base_env = baseline.get("env")
        baseline_env: Dict[str, Any] = dict(raw_base_env) if isinstance(raw_base_env, dict) else {}
        resolved_env: Optional[Dict[str, str]] = None
        raw_env = payload.get("env")
        if isinstance(raw_env, dict):
            resolved_env = {}
            for raw_k, raw_v in raw_env.items():
                env_k = str(raw_k).strip()
                if not env_k:
                    continue
                env_v = str(raw_v)
                if env_v == "********":
                    if env_k not in baseline_env:
                        raise ValueError(f"Cannot persist placeholder secret for new MCP env key '{env_k}'.")
                    resolved_env[env_k] = str(baseline_env[env_k])
                else:
                    validate_env_mutation(env_k, env_v)
                    resolved_env[env_k] = env_v

        raw_token = payload.get("auth_token")
        resolved_token: Optional[str] = None
        if raw_token == "********":
            if not baseline.get("auth_token"):
                raise ValueError("Cannot persist placeholder auth_token without an existing baseline token.")
            resolved_token = str(baseline["auth_token"])
        elif isinstance(raw_token, str) and raw_token.strip():
            resolved_token = raw_token.strip()

        candidate: Dict[str, Any] = {
            "enabled": bool(payload.get("enabled", True)),
            "transport": transport,
            "command": command,
            "args": args,
            "allow_local_mcp": bool(payload.get("allow_local_mcp", False)),
            "description": str(payload.get("description") or "").strip(),
        }
        if resolved_env is not None:
            candidate["env"] = resolved_env
        if url is not None:
            candidate["url"] = url
        if resolved_token is not None:
            candidate["auth_token"] = resolved_token
        if payload.get("proxy"):
            candidate["proxy"] = str(payload["proxy"]).strip()
        if payload.get("timeout_seconds") is not None:
            candidate["timeout_seconds"] = float(payload["timeout_seconds"])

        McpServerConfig.model_validate(candidate)
        return candidate

    @classmethod
    async def list_mcp_clients(
        cls,
        *,
        settings_path: str | Path,
        fallback_settings: Optional[Mapping[str, object]] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> Dict[str, Any]:
        settings = await load_effective_settings(settings_path, fallback_settings)
        mcp_cfg = settings.get("mcp", {}) if isinstance(settings.get("mcp"), dict) else {}
        client_cfg = mcp_cfg.get("client", {}) if isinstance(mcp_cfg.get("client"), dict) else {}
        servers_cfg = client_cfg.get("servers", {}) if isinstance(client_cfg.get("servers"), dict) else {}
        live_map = cls._ops(runtime_ops).get_mcp_clients_status(settings=settings)

        items = []
        for srv_name in sorted(servers_cfg.keys()):
            raw = servers_cfg[srv_name]
            cfg = raw if isinstance(raw, dict) else {}
            runtime_info = live_map.get(str(srv_name), {})
            has_token = bool(cfg.get("auth_token"))
            items.append(
                {
                    "name": str(srv_name),
                    "enabled": bool(cfg.get("enabled", False)),
                    "transport": str(cfg.get("transport") or "stdio"),
                    "command": str(cfg.get("command") or ""),
                    "args": [str(a) for a in (cfg.get("args") or [])],
                    "env": _mask_env_map(cfg.get("env") or {}),
                    "url": cfg.get("url"),
                    "allow_local_mcp": bool(cfg.get("allow_local_mcp", False)),
                    "has_auth_token": has_token,
                    "auth_token_masked": "********" if has_token else None,
                    "proxy": cfg.get("proxy"),
                    "timeout_seconds": cfg.get("timeout_seconds"),
                    "description": str(cfg.get("description") or ""),
                    "running": bool(runtime_info.get("running", False)),
                    "cached_tools_count": as_int(runtime_info.get("cached_tools_count")),
                    "cached_tools": as_str_list(runtime_info.get("cached_tools")),
                }
            )

        return {
            "status": "success",
            "enabled": bool(mcp_cfg.get("enabled", False)),
            "timeout_seconds": int(client_cfg.get("timeout_seconds", 30) or 30),
            "count": len(items),
            "servers": items,
        }

    @classmethod
    async def upsert_mcp_client(
        cls,
        *,
        name: str,
        payload: Mapping[str, Any],
        settings_path: str | Path,
        on_reloaded: Optional[Callable[[Dict[str, Any]], bool]] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> tuple[Dict[str, Any], bool]:
        target_path = Path(str(settings_path))
        ops = cls._ops(runtime_ops)
        async with config_file_lock(target_path.parent):
            existing = await asyncio.to_thread(_read_and_materialize_yaml_sync, target_path)
            merged = copy.deepcopy(existing)
            mcp_sec = merged.setdefault("mcp", {})
            client_sec = mcp_sec.setdefault("client", {})
            servers_sec = client_sec.setdefault("servers", {})
            clean_name = name.strip()
            validated = cls.validate_mcp_server_payload(
                clean_name,
                payload,
                existing_server=servers_sec.get(clean_name) if isinstance(servers_sec, dict) else None,
            )
            servers_sec[clean_name] = validated
            updated = await asyncio.to_thread(_write_and_reload_yaml, target_path, merged)
            reloaded = bool(on_reloaded(updated)) if on_reloaded is not None else False
            await ops.reload_mcp_clients(settings=updated, initialize_enabled=False)
        return updated, reloaded

    @classmethod
    async def delete_mcp_client(
        cls,
        *,
        name: str,
        settings_path: str | Path,
        on_reloaded: Optional[Callable[[Dict[str, Any]], bool]] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> tuple[Dict[str, Any], bool]:
        clean_name = name.strip()
        if not _MCP_SERVER_NAME_RE.fullmatch(clean_name):
            raise ValueError(f"Invalid MCP server name '{name}'.")
        target_path = Path(str(settings_path))
        ops = cls._ops(runtime_ops)
        async with config_file_lock(target_path.parent):
            existing = await asyncio.to_thread(_read_and_materialize_yaml_sync, target_path)
            servers_sec = existing.get("mcp", {}).get("client", {}).get("servers", {})
            if not isinstance(servers_sec, dict) or clean_name not in servers_sec:
                raise KeyError(clean_name)
            merged = copy.deepcopy(existing)
            del merged["mcp"]["client"]["servers"][clean_name]
            updated = await asyncio.to_thread(_write_and_reload_yaml, target_path, merged)
            reloaded = bool(on_reloaded(updated)) if on_reloaded is not None else False
            await ops.reload_mcp_clients(settings=updated, initialize_enabled=False)
        return updated, reloaded

    @classmethod
    async def test_mcp_client(
        cls,
        *,
        name: str,
        settings_path: str | Path,
        fallback_settings: Optional[Mapping[str, object]] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> Dict[str, Any]:
        clean_name = name.strip()
        if not _MCP_SERVER_NAME_RE.fullmatch(clean_name):
            raise ValueError(f"Invalid MCP server name '{name}'.")
        settings = await load_effective_settings(settings_path, fallback_settings)
        servers = settings.get("mcp", {}).get("client", {}).get("servers", {})
        if not isinstance(servers, dict) or clean_name not in servers:
            raise KeyError(clean_name)
        srv_cfg = dict(servers[clean_name])
        validated = cls.validate_mcp_server_payload(clean_name, srv_cfg, existing_server=srv_cfg)
        timeout_val = float(validated.get("timeout_seconds") or 10.0)
        return await cls._ops(runtime_ops).test_mcp_client(
            server_name=clean_name,
            server_cfg=validated,
            timeout_seconds=min(timeout_val, 30.0),
        )

    @classmethod
    def _resolve_catalog_doc(cls, settings_path: Optional[Path | str] = None) -> ModelCatalogDocument:
        if settings_path is not None:
            models_file = Path(str(settings_path)).parent / "models.yaml"
            if models_file.is_file():
                try:
                    return parse_catalog_document_cached(models_file)
                except (OSError, ModelCatalogLoadError, ValueError, yaml.YAMLError) as exc:
                    logger.debug("Falling back from sibling models.yaml '%s': %s", models_file, exc)
        return ModelCatalogStore.get_instance().get_snapshot().document

    @classmethod
    def get_allowed_credential_keys(
        cls,
        settings: Optional[Mapping[str, Any]],
        *,
        settings_path: Optional[Path | str] = None,
    ) -> Dict[str, str]:
        allowed: Dict[str, str] = {key: _categorize_env_key(key) for key in sorted(MUTABLE_CREDENTIAL_ENV_KEYS)}
        candidate_keys: list[str] = []
        catalog_doc = cls._resolve_catalog_doc(settings_path)
        for pspec in catalog_doc.providers.values():
            if pspec.api_key_env:
                candidate_keys.append(pspec.api_key_env)
            candidate_keys.extend(pspec.fallback_api_key_envs)
        for mspec in catalog_doc.models.values():
            if mspec.api_key_env:
                candidate_keys.append(mspec.api_key_env)

        legacy_catalog = (settings or {}).get("llm", {}).get("model_catalog", {})
        if isinstance(legacy_catalog, dict):
            for entry in legacy_catalog.values():
                if not isinstance(entry, dict):
                    continue
                api_env = str(entry.get("api_key_env") or "").strip()
                if api_env and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{1,127}", api_env):
                    candidate_keys.append(api_env)

        for api_env in candidate_keys:
            if api_env.upper() in PROTECTED_SPEC_BY_KEY:
                continue
            try:
                validate_env_mutation(api_env)
            except ValueError:
                continue
            allowed.setdefault(api_env, "llm")
        return allowed

    @classmethod
    async def list_env_credentials(
        cls,
        *,
        settings_path: str | Path,
        fallback_settings: Optional[Mapping[str, object]] = None,
        env_path: Optional[str] = None,
    ) -> Dict[str, Any]:
        settings = await load_effective_settings(settings_path, fallback_settings)
        allowed = cls.get_allowed_credential_keys(settings, settings_path=settings_path)
        sorted_allowed = sorted(allowed.keys())
        unmasked_keys = frozenset(
            k
            for k in sorted_allowed
            if (spec := CREDENTIAL_SPEC_BY_KEY.get(k)) is not None
            and not spec.is_sensitive
            and not is_sensitive_config_key(k)
        )
        statuses = EnvFileManager.get_masked_key_statuses(
            sorted_allowed,
            env_path=env_path,
            unmasked_keys=unmasked_keys,
        )
        items = []
        for key in sorted_allowed:
            spec = CREDENTIAL_SPEC_BY_KEY.get(key)
            items.append(
                {
                    "key": key,
                    "category": allowed[key],
                    "group": spec.group if spec else "Custom Provider Keys",
                    "label": spec.label if spec else key.replace("_", " ").title(),
                    "description": (
                        spec.description if spec else "Custom provider API key referenced by your model catalog."
                    ),
                    "input_kind": spec.input_kind if spec else "secret",
                    "doc_url": spec.doc_url if spec else None,
                    "is_sensitive": spec.is_sensitive if spec else True,
                    "read_only": False,
                    "protection_reason": None,
                    "is_set": bool(statuses[key]["is_set"]),
                    "source": str(statuses[key]["source"]),
                    "masked_preview": str(statuses[key]["masked_preview"]),
                }
            )

        protected_keys = [spec.key for spec in PROTECTED_SYSTEM_ENV_SPECS]
        protected_statuses = EnvFileManager.get_masked_key_statuses(
            protected_keys,
            env_path=env_path,
            full_mask_keys=frozenset(protected_keys),
        )
        protected_items = [
            {
                "key": spec.key,
                "category": spec.category,
                "group": spec.group,
                "label": spec.label,
                "description": spec.description,
                "input_kind": spec.input_kind,
                "doc_url": spec.doc_url,
                "is_sensitive": True,
                "read_only": True,
                "protection_reason": spec.protection_reason,
                "is_set": bool(protected_statuses[spec.key]["is_set"]),
                "source": str(protected_statuses[spec.key]["source"]),
                "masked_preview": str(protected_statuses[spec.key]["masked_preview"]),
            }
            for spec in PROTECTED_SYSTEM_ENV_SPECS
        ]
        return {
            "status": "success",
            "count": len(items),
            "items": items,
            "protected_items": protected_items,
        }

    @classmethod
    async def upsert_env_credentials(
        cls,
        *,
        entries: Mapping[str, str],
        settings_path: str | Path,
        fallback_settings: Optional[Mapping[str, object]] = None,
        env_path: Optional[str] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> Dict[str, Any]:
        settings = await load_effective_settings(settings_path, fallback_settings)
        allowed = cls.get_allowed_credential_keys(settings, settings_path=settings_path)
        updates: Dict[str, str] = {}
        for raw_key, raw_val in entries.items():
            key = str(raw_key).strip()
            val = str(raw_val).strip()
            if key not in allowed:
                raise ValueError(f"Credential key '{key}' is not in the mutable credential allowlist.")
            validate_env_mutation(key, val)
            if not val or val == "********":
                continue
            validate_credential_value(key, val)
            updates[key] = val

        if not updates:
            return {
                "status": "success",
                "updated_keys": [],
                "deleted_keys": [],
                "message": "No non-placeholder credential changes provided.",
            }

        saved = await asyncio.to_thread(EnvFileManager.update_env_values, updates, env_path=env_path)
        if not saved:
            raise OSError("Failed to persist credential updates atomically to .env.")

        ops = cls._ops(runtime_ops)
        for key, val in updates.items():
            os.environ[key] = val
            ops.register_vault_secret(val)
        ops.refresh_llm_runtime_on_credential_change(settings=settings)
        return {
            "status": "success",
            "updated_keys": sorted(updates.keys()),
            "deleted_keys": [],
            "message": f"Updated {len(updates)} credential key(s) and refreshed runtime.",
        }

    @classmethod
    async def delete_env_credential(
        cls,
        *,
        key: str,
        settings_path: str | Path,
        fallback_settings: Optional[Mapping[str, object]] = None,
        env_path: Optional[str] = None,
        runtime_ops: Optional[SettingsRuntimeOpsPort] = None,
    ) -> Dict[str, Any]:
        clean_key = key.strip()
        settings = await load_effective_settings(settings_path, fallback_settings)
        allowed = cls.get_allowed_credential_keys(settings, settings_path=settings_path)
        if clean_key not in allowed:
            raise ValueError(f"Credential key '{clean_key}' is not in the mutable credential allowlist.")
        validate_env_mutation(clean_key)

        deleted = await asyncio.to_thread(EnvFileManager.delete_env_keys, [clean_key], env_path=env_path)
        if not deleted:
            raise OSError(f"Failed to delete '{clean_key}' from .env.")
        os.environ.pop(clean_key, None)
        cls._ops(runtime_ops).refresh_llm_runtime_on_credential_change(settings=settings)
        return {
            "status": "success",
            "updated_keys": [],
            "deleted_keys": [clean_key],
            "message": f"Removed credential '{clean_key}' and refreshed runtime.",
        }


__all__ = [
    "ALLOWED_MCP_EXECUTABLES",
    "SETTINGS_VAULT_LOCK",
    "SettingsVaultService",
]
