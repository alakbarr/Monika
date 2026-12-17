"""
HITL-Gated Model Switching Tool Handler (`switch_agent_model`).

Routes role changes through the Model-to-Role Compatibility Guard (`model_role_compatibility.py`),
headroom validation, atomic YAML persistence, runtime hot-reload, and live WS broadcasts.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool
from monika.core.container import ensure_infra_ports_registered, invoke_runtime_hook
from monika.application.services.model_catalog_service import ModelCatalogService
import monika.core.config.atomic_writer as _atomic_writer_mod
from monika.core.config.atomic_writer import AtomicConfigWriter as AtomicConfigWriter
from monika.core.config.key_validator import canonicalize_config_key, validate_merged_config_update
from monika.core.config.model_role_compatibility import (
    resolve_effective_thinking,
    resolve_semantic_target_roles,
    validate_model_role_compatibility,
)
from monika.core.config.role_profiles import resolve_canonical_task_role
from monika.core.config.schemas import TradingAgentConfig
from monika.core.models.schema import ModelSpec
from monika.core.config.settings import load_settings
from monika.core.paths import get_config_dir, get_repo_root
from monika.core.streaming.live_event_hub import broadcast_live_event
from monika.domain.ports.runtime_ports import validate_role_token_headroom

logger = logging.getLogger("TradingAgent.ModelConfigTools")


def _resolve_config_management_service() -> Any:
    override = globals().get("ConfigManagementService")
    return override if override is not None else invoke_runtime_hook("get_config_management_service_cls")


def __getattr__(name: str) -> Any:
    if name == "ConfigManagementService":
        return invoke_runtime_hook("get_config_management_service_cls")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


_SAFE_THINKING_MIN_TOKENS: dict[str, int] = {
    "none": 1024,
    "minimal": 4096,
    "low": 4096,
    "medium": 8192,
    "high": 16384,
    "max": 40960,
}


def _ensure_dict(parent: Dict[str, Any], key: str) -> Dict[str, Any]:
    val = parent.get(key)
    if isinstance(val, dict):
        return val
    created: Dict[str, Any] = {}
    parent[key] = created
    return created


_ALLOWED_ROLE_SLOTS = frozenset({"primary", "fallback", *(f"fallback_{i}" for i in range(1, 9))})


def _extract_tier_models(settings: Dict[str, Any]) -> Dict[str, str]:
    llm_cfg = settings.get("llm", {})
    task_roles = llm_cfg.get("task_roles", {}) if isinstance(llm_cfg, dict) else {}
    if not isinstance(task_roles, dict):
        return {}
    return {
        "fast": str((task_roles.get("chat_fast") or {}).get("primary") or "gemini-3.5-flash-lite"),
        "medium": str((task_roles.get("chat_medium") or {}).get("primary") or "glm-5.3-flash"),
        "deep": str((task_roles.get("chat_deep") or {}).get("primary") or "deepseek-v4.1-flash-1017"),
        "deep_research": str((task_roles.get("deep_research") or {}).get("primary") or "gemini-4-argon"),
    }


def _resolve_target_roles_arg(raw_roles: Any) -> List[str]:
    if raw_roles is None:
        return ["chat_medium", "chat_deep"]
    items = raw_roles if isinstance(raw_roles, list) else [p.strip() for p in str(raw_roles).split(",") if p.strip()]
    resolved: List[str] = []
    for item in items:
        matches = resolve_semantic_target_roles(str(item))
        if not matches:
            return []
        for role in matches:
            if role not in resolved:
                resolved.append(role)
    return resolved


def _resolve_settings_yaml_path(executor: Optional[Any]) -> Path:
    explicit = getattr(executor, "settings_path", None) if executor is not None else None
    if explicit:
        p = Path(str(explicit))
        return p if p.is_absolute() else (get_repo_root() / p)
    return get_config_dir() / "settings.yaml"


def _read_yaml_dict_sync(path: Path) -> Dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return loaded if isinstance(loaded, dict) else {}


async def _sync_executor_and_runtime(
    executor: Optional[Any],
    settings_path: Path,
    *,
    reason: str,
    model_id: Optional[str] = None,
    updated_roles: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Reload settings, bump UDMC snapshot version, hot-reload runtime/executor, and broadcast event."""
    from monika.core.models.store import ModelCatalogStore

    updated_settings = await asyncio.to_thread(load_settings, str(settings_path))
    ModelCatalogStore.get_instance().bump_settings_version(
        task_roles=(updated_settings.get("llm") or {}).get("task_roles")
    )

    if executor is not None:
        if hasattr(executor, "settings") and isinstance(executor.settings, dict):
            executor.settings.clear()
            executor.settings.update(updated_settings)
        reload_fn = getattr(executor, "reload_llm_settings", None)
        if callable(reload_fn):
            reload_fn(copy.deepcopy(updated_settings))

    reloaded = _resolve_config_management_service().reload_runtime_components(updated_settings)
    tier_models = _extract_tier_models(updated_settings)
    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": reason,
            "updated_roles": list(updated_roles or []),
            "model_id": model_id,
            "tier_models": tier_models,
            "task_roles": updated_settings.get("llm", {}).get("task_roles", {}),
            "reloaded": reloaded,
        },
    )
    return {
        "updated_settings": updated_settings,
        "tier_models": tier_models,
        "reloaded": reloaded,
    }


async def handle_switch_agent_model(
    args: dict,
    session: Optional[Any] = None,
    executor: Optional[Any] = None,
    **kwargs: Any,
) -> dict:
    """Safely switch LLM model for target task role(s) with fail-closed compatibility guard."""
    if executor is not None and getattr(executor, "is_admin", True) is False:
        return {
            "status": "REJECTED",
            "error": "Akses Ditolak: Hanya Admin yang berwenang mengubah model agen.",
        }

    raw_model = str(args.get("model_id") or args.get("model") or "").strip()
    if not raw_model:
        return {"status": "ERROR", "error": "Parameter 'model_id' wajib diisi."}

    raw_target = args.get("target_roles") if args.get("target_roles") is not None else args.get("target")
    target_roles = _resolve_target_roles_arg(raw_target)
    if not target_roles:
        return {
            "status": "REJECTED",
            "reason_code": "unknown_role",
            "error": f"Role target '{raw_target}' tidak dikenali sebagai task role kanonis.",
        }

    requested_thinking = args.get("thinking")
    if requested_thinking is not None and not isinstance(requested_thinking, str):
        return {"status": "REJECTED", "error": "Parameter 'thinking' harus berupa string."}

    slot = str(args.get("slot") or "primary").strip().lower()
    if slot not in _ALLOWED_ROLE_SLOTS:
        return {
            "status": "REJECTED",
            "reason_code": "invalid_slot",
            "error": f"Slot role '{slot}' tidak valid. Gunakan 'primary', 'fallback', atau 'fallback_1'..'fallback_8'.",
        }

    explicit_max_tokens = args.get("max_tokens")
    provider_override = str(args.get("provider") or "").strip().lower()
    auto_catalog = bool(args.get("auto_catalog", False))
    reason = str(args.get("reason") or f"Model switched to {raw_model} via switch_agent_model")

    settings_path = _resolve_settings_yaml_path(executor)
    disk_settings = await asyncio.to_thread(_read_yaml_dict_sync, settings_path)
    base_settings = (
        copy.deepcopy(disk_settings)
        if disk_settings
        else copy.deepcopy(
            getattr(executor, "settings", {}) if isinstance(getattr(executor, "settings", None), dict) else {}
        )
    )
    llm_sec = _ensure_dict(base_settings, "llm")
    task_roles = _ensure_dict(llm_sec, "task_roles")

    compat_results = []
    for canonical_role in (resolve_canonical_task_role(r, warn=False) for r in target_roles):
        compat = validate_model_role_compatibility(
            raw_model,
            canonical_role,
            slot=slot,
            settings=base_settings,
            allow_uncataloged=auto_catalog,
        )
        if not compat.ok:
            return {
                "status": "REJECTED",
                "reason_code": compat.reason_code,
                "error": compat.error,
                "model_id": raw_model,
                "role": canonical_role,
            }
        compat_results.append((canonical_role, compat))

    if auto_catalog:
        from monika.core.models.resolver import resolve_model_entry
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        _, existing_spec = resolve_model_entry(raw_model, snap)
        if existing_spec is None:
            eff_provider = provider_override or compat_results[0][1].provider
            if not eff_provider:
                return {
                    "status": "REJECTED",
                    "reason_code": "missing_provider",
                    "error": f"auto_catalog=True untuk model baru '{raw_model}' memerlukan parameter 'provider'.",
                }
            spec = ModelSpec(id=raw_model, provider=eff_provider, wire_model=raw_model, source="user")
            await ModelCatalogService.upsert_model(
                spec,
                caller_is_llm=True,
                settings_path=settings_path,
            )

    applied: Dict[str, Dict[str, Any]] = {}
    for canonical_role, compat in compat_results:
        existing_role_cfg = dict(task_roles.get(canonical_role) or {})
        existing_role_cfg[slot] = raw_model
        if slot == "primary":
            if provider_override or compat.provider:
                existing_role_cfg["provider"] = provider_override or compat.provider
            eff_thinking = resolve_effective_thinking(
                canonical_role,
                requested_thinking=requested_thinking,
                existing_role_cfg=existing_role_cfg,
            )
            existing_role_cfg["thinking"] = eff_thinking
            if explicit_max_tokens is not None:
                existing_role_cfg["max_tokens"] = explicit_max_tokens
            elif requested_thinking and isinstance(eff_thinking, str):
                needed = _SAFE_THINKING_MIN_TOKENS.get(eff_thinking, 8192)
                curr_mt = existing_role_cfg.get("max_tokens")
                if isinstance(curr_mt, int) and curr_mt < needed:
                    existing_role_cfg["max_tokens"] = needed
        elif requested_thinking is not None:
            eff_thinking = resolve_effective_thinking(
                canonical_role,
                requested_thinking=requested_thinking,
                existing_role_cfg=existing_role_cfg,
            )
            existing_role_cfg["thinking"] = eff_thinking
        task_roles[canonical_role] = existing_role_cfg
        applied[canonical_role] = dict(existing_role_cfg)

    try:
        TradingAgentConfig.model_validate(base_settings)
    except Exception as exc:
        return {"status": "REJECTED", "reason_code": "schema_validation_error", "error": str(exc)}

    ensure_infra_ports_registered()
    headroom = validate_role_token_headroom(base_settings)
    role_conflicts = [c for c in headroom.get("conflicts", []) if c.get("role") in applied]
    if not headroom.get("ok", True) or role_conflicts:
        return {
            "status": "REJECTED",
            "reason_code": "headroom_error",
            "error": "; ".join(headroom.get("errors", [])) or "Token headroom invariant violated.",
            "conflicts": role_conflicts,
        }

    await asyncio.to_thread(
        _atomic_writer_mod.AtomicConfigWriter.write, settings_path, base_settings, create_backup=True
    )
    sync_res = await _sync_executor_and_runtime(
        executor,
        settings_path,
        reason=reason,
        model_id=raw_model,
        updated_roles=list(applied.keys()),
    )

    return {
        "status": "SUCCESS",
        "model_id": raw_model,
        "slot": slot,
        "updated_roles": list(applied.keys()),
        "role_configs": applied,
        "tier_models": sync_res["tier_models"],
        "reloaded": sync_res["reloaded"],
        "message": f"Model '{raw_model}' berhasil diaktifkan pada slot '{slot}' untuk role: {', '.join(applied.keys())}.",
    }


async def execute_validated_config_update(
    args: dict,
    *,
    executor: Optional[Any] = None,
) -> dict:
    """Validate, canonicalize, persist, hot-reload, and broadcast a config parameter update."""
    import math

    if executor is not None and getattr(executor, "is_admin", True) is False:
        return {
            "status": "REJECTED",
            "error": "Akses Ditolak: Hanya Admin yang berwenang memodifikasi konfigurasi sistem.",
        }
    key = args.get("key") or args.get("parameter") or args.get("dot_key")
    val = args.get("value")
    reason = args.get("reason", "Updated via chat tool")
    if not key:
        return {"status": "ERROR", "error": "Parameter 'key' is required (e.g. 'trading.risk.risk_percent_per_trade')."}
    if val is None:
        return {"status": "ERROR", "error": "Parameter 'value' is required."}

    raw_key = str(key).strip()
    canonical_key = canonicalize_config_key(raw_key)
    normalized_key = canonical_key.lower()

    forbidden_exact = frozenset(
        {
            "paper_trading.enabled",
            "trading.paper_trading.enabled",
            "trading.force_live_override",
            "execution.force_live_override",
            "execution.ibkr.allow_live_ports",
        }
    )
    if (
        normalized_key in forbidden_exact
        or raw_key.lower() in forbidden_exact
        or normalized_key.startswith("security.")
    ):
        return {"status": "REJECTED", "error": f"Parameter keselamatan '{key}' ditolak (fail-closed).", "key": key}

    safe_limits = {
        "risk_percent_per_trade": (0.1, 3.0),
        "risk_per_trade_pct": (0.1, 3.0),
        "ai_council_risk_percent_per_trade": (0.1, 3.0),
        "dynamic_risk_max_pct": (0.1, 3.0),
        "max_daily_drawdown_percent": (1.0, 10.0),
        "daily_drawdown_limit": (1.0, 10.0),
        "max_weekly_drawdown_percent": (1.0, 20.0),
        "max_concurrent_positions": (1, 25),
        "max_portfolio_heat_pct": (1.0, 20.0),
        "max_lot_per_symbol": (0.01, 100.0),
    }
    for limit_k, (min_v, max_v) in safe_limits.items():
        if limit_k in normalized_key:
            if isinstance(val, bool):
                return {"status": "REJECTED", "error": f"Boolean '{val}' tidak valid untuk '{key}'.", "key": key}
            try:
                num_v = float(val)
            except ValueError, TypeError:
                return {"status": "REJECTED", "error": f"Nilai '{val}' bukan angka valid untuk '{key}'.", "key": key}
            if not math.isfinite(num_v):
                return {"status": "REJECTED", "error": f"Nilai non-finite '{val}' ditolak untuk '{key}'.", "key": key}
            if num_v > max_v:
                return {
                    "status": "REJECTED",
                    "error": f"Nilai {val} > maksimum aman ({max_v}) untuk '{key}'.",
                    "key": key,
                    "ceiling": max_v,
                }
            if num_v < min_v:
                return {
                    "status": "REJECTED",
                    "error": f"Nilai {val} < minimum aman ({min_v}) untuk '{key}'.",
                    "key": key,
                    "floor": min_v,
                }

    base_settings: Dict[str, Any] = {}
    if executor is not None and isinstance(getattr(executor, "settings", None), dict):
        base_settings = executor.settings
    else:
        settings_path = _resolve_settings_yaml_path(executor)
        base_settings = await asyncio.to_thread(_read_yaml_dict_sync, settings_path)

    validation = validate_merged_config_update(canonical_key, val, base_settings=base_settings)
    if not validation["ok"]:
        return {"status": "REJECTED", "error": validation["error"], "key": canonical_key, "requested_key": raw_key}

    coerced_val = validation["value"]
    coupling = validation.get("coupling") or {}

    try:
        writer_path = getattr(executor, "settings_path", None) if executor is not None else None
        writer_cls = _atomic_writer_mod.AtomicConfigWriter
        writer = writer_cls(str(writer_path)) if writer_path else writer_cls()
        success = writer.update_setting(canonical_key, val)
        if not success:
            return {"status": "FAILED", "error": "AtomicConfigWriter failed to update setting."}

        if executor is not None and hasattr(executor, "settings") and isinstance(executor.settings, dict):
            parts = canonical_key.split(".")
            curr: Dict[str, Any] = executor.settings
            for p in parts[:-1]:
                curr = _ensure_dict(curr, p)
            curr[parts[-1]] = coerced_val

        reload_target = (
            executor.settings
            if executor is not None and isinstance(getattr(executor, "settings", None), dict)
            else base_settings
        )
        reloaded = _resolve_config_management_service().reload_runtime_components(reload_target)
        await broadcast_live_event(
            "config_updated",
            {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "reason": reason,
                "updated_key": canonical_key,
                "value": coerced_val,
                "tier_models": _extract_tier_models(reload_target),
                "reloaded": reloaded,
            },
        )
        return {
            "status": "SUCCESS",
            "key": canonical_key,
            "requested_key": raw_key,
            "value": coerced_val,
            "reason": reason,
            "hitl_warning": coupling.get("hitl_warning"),
            "coupled_risk_constraints": coupling.get("warnings", []),
            "reloaded": reloaded,
            "message": f"Successfully updated config '{canonical_key}' to '{coerced_val}' with atomic write to settings.yaml.",
        }
    except Exception as exc:
        logger.error("Failed to update config parameter %s: %s", canonical_key, exc, exc_info=True)
        return {"status": "ERROR", "error": str(exc)}


@register_tool(
    "switch_agent_model",
    aliases=["change_model", "set_agent_model"],
    category="SYSTEM",
    parallel_safe=False,
)
class SwitchAgentModelHandler(ToolHandler):
    """Handler wrapper for HITL-gated switch_agent_model tool."""

    name = "switch_agent_model"
    category = "SYSTEM"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs: Any) -> Any:
        return await handle_switch_agent_model(args, session=session, executor=executor, **kwargs)


__all__ = ["SwitchAgentModelHandler", "execute_validated_config_update", "handle_switch_agent_model"]
