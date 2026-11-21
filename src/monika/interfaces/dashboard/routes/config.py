# ==============================================================================
# File: logging_observability/dashboard/routes/config.py
# Description: Configuration Management Endpoints (View, Schema, Hot-Update)
# ==============================================================================

import logging
import os
import re
import shutil
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import yaml
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import (
    _get_settings_path as default_get_settings_path,
)
from monika.interfaces.dashboard.routes.common import (
    broadcast_live_event,
    get_dashboard_dependency,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Config")

router = APIRouter(
    prefix="/api/v1/config",
    tags=["Config"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)
config_router = router


def _resolve_settings_path() -> str:
    """Resolve settings path, preferring patched api._get_settings_path if available."""
    api_mod = sys.modules.get("monika.interfaces.dashboard.api")
    if api_mod is not None and hasattr(api_mod, "_get_settings_path"):
        try:
            return api_mod._get_settings_path()
        except Exception:
            pass
    return default_get_settings_path()


class ConfigUpdateRequest(BaseModel):
    settings: Dict[str, Any] = Field(description="Full settings dictionary to validate and persist")
    reason: Optional[str] = Field(default="Config updated via Dashboard", description="Reason for activity audit log")
    force_graduation_override: bool = Field(
        default=False,
        description="Explicit audited Admin override to bypass FR-5.3 Paper Graduation Gate",
    )
    override_reason: Optional[str] = Field(
        default=None,
        description="Mandatory audit justification when force_graduation_override=True",
    )


class StrategyProfileSelectRequest(BaseModel):
    profile_id: str = Field(
        description="Profile ID or alias (profile_a_conservative, profile_b_optimal, profile_c_low_dd, ai_only)"
    )
    decision_mode: Optional[str] = Field(
        default=None, description="Optional decision mode override (quant_profile, hybrid, ai_only)"
    )
    max_risk_amount_usd: Optional[float] = Field(
        default=None, ge=0.0, le=50000.0, description="Optional USD risk cap (0 or clear_max_risk_usd_cap removes cap)"
    )
    clear_max_risk_usd_cap: bool = Field(
        default=False, description="Remove fixed USD risk cap (max_risk_amount_usd=None)"
    )
    reason: Optional[str] = Field(default="Strategy profile switched via Dashboard", description="Audit log reason")


class StrategyToggleRequest(BaseModel):
    strategy_id: str = Field(
        description="Strategy identifier (e.g. connors_rsi2_equity, asia_brk_metals, metals_donchian_trend)"
    )
    enabled: bool = Field(description="Whether the strategy is enabled")
    reason: Optional[str] = Field(default="Strategy toggled via Dashboard", description="Audit log reason")


def reload_runtime_components(merged_settings: Dict[str, Any]) -> bool:
    """Shared hot-reload helper syncing RiskGate, reloader, ConfigManager, and dashboard runtime settings."""
    reloaded = False
    reloader = get_dashboard_dependency("risk_parameter_reloader")
    if reloader and hasattr(reloader, "check_and_reload"):
        try:
            reloaded = bool(reloader.check_and_reload())
        except Exception as e:
            logger.warning(f"Reloader trigger failed: {e}")

    risk_gate = get_dashboard_dependency("risk_gate")
    if risk_gate and hasattr(risk_gate, "update_parameters"):
        try:
            risk_gate.update_parameters(merged_settings)
            reloaded = True
        except Exception as e:
            logger.warning(f"Risk gate parameter update failed: {e}")

    runtime_settings = get_dashboard_dependency("settings")
    if runtime_settings is not None and isinstance(runtime_settings, dict):
        if runtime_settings is not merged_settings:
            runtime_settings.clear()
            runtime_settings.update(merged_settings)
        reloaded = True

    try:
        from monika.core.config.config_manager import ConfigManager

        ConfigManager.get_instance().check_for_updates()
        reloaded = True
    except Exception as e:
        logger.debug(f"ConfigManager check_for_updates failed: {e}")

    try:
        from monika.application.analysis.strategies.registry import StrategyRegistry

        StrategyRegistry.invalidate_tier_cache()
    except Exception:
        pass

    return reloaded


SENSITIVE_KEY_PATTERN = re.compile(
    r"(^|_)("
    r"api_keys?|secret_keys?|secrets?|passwords?|credentials?|passwds?|"
    r"private_keys?|auth_tokens?|access_tokens?|refresh_tokens?|bearer_tokens?|tokens?|"
    r"passphrases?|webhook_urls?|webhooks?|signing_keys?|encryption_keys?|"
    r"database_urls?|db_urls?|conn_strs?|connection_strings?|bot_tokens?|chat_ids?"
    r")($|_)",
    re.IGNORECASE,
)

NON_SENSITIVE_KEYS = {
    "max_tokens",
    "token_limit",
    "max_output_tokens",
    "token_budget",
    "tokens",
    "prompt_tokens",
    "completion_tokens",
    "reasoning_tokens",
    "total_tokens",
    "tokens_per_second",
    "tps",
    "token_coalescing_ms",
    "max_token_budget",
}


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if lowered in NON_SENSITIVE_KEYS or any(nsk in lowered for nsk in ("max_tokens", "token_budget", "tokens_per_")):
        return False
    return bool(SENSITIVE_KEY_PATTERN.search(key))


def _redact_string_secrets(text: str) -> str:
    try:
        from monika.core.security.log_redactor import redact_sensitive_text

        text = redact_sensitive_text(text)
    except Exception:
        pass
    try:
        from monika.core.security.credential_vault import vault

        text = vault.redact(text)
    except Exception:
        pass
    return text


def _mask_sensitive_data(obj: Any, parent_key: Optional[str] = None) -> Any:
    """Recursively mask sensitive values (including plural keys and lists) with '********'."""
    if isinstance(obj, dict):
        masked: Dict[Any, Any] = {}
        for k, v in obj.items():
            key_str = k if isinstance(k, str) else None
            if key_str and not _is_sensitive_key(key_str):
                masked[k] = _mask_sensitive_data(v, parent_key=key_str)
            elif isinstance(v, (int, float, bool)):
                masked[k] = v
            elif key_str and _is_sensitive_key(key_str):
                if isinstance(v, dict):
                    masked[k] = _mask_sensitive_data(v, parent_key=key_str)
                elif isinstance(v, list):
                    masked[k] = _mask_sensitive_data(v, parent_key=key_str)
                elif v is None or (isinstance(v, str) and not v.strip()):
                    masked[k] = v
                else:
                    masked[k] = "********"
            else:
                masked[k] = _mask_sensitive_data(v, parent_key=key_str)
        return masked
    if isinstance(obj, list):
        parent_sensitive = bool(parent_key and _is_sensitive_key(parent_key))
        out_list = []
        for item in obj:
            if isinstance(item, (dict, list)):
                out_list.append(_mask_sensitive_data(item, parent_key=parent_key))
            elif parent_sensitive and item is not None and not isinstance(item, bool):
                if isinstance(item, str) and not item.strip():
                    out_list.append(item)
                else:
                    out_list.append("********")
            elif isinstance(item, str):
                out_list.append(_redact_string_secrets(item))
            else:
                out_list.append(item)
        return out_list
    if isinstance(obj, str):
        if parent_key and _is_sensitive_key(parent_key) and obj.strip():
            return "********"
        return _redact_string_secrets(obj)
    return obj


def _mask_yaml_text(text: str) -> str:
    """Mask sensitive key/value pairs and YAML list entries in raw YAML text."""
    if not text:
        return text

    kv_pattern = re.compile(r"^(\s*([\w\.\-_]+)\s*:\s*)(['\"]?)(.+?)\3(\s*(?:#.*)?)$")
    list_item_pattern = re.compile(r"^(\s*-\s*)(['\"]?)(.+?)\2(\s*(?:#.*)?)$")

    out_lines: list[str] = []
    sensitive_block_indent: Optional[int] = None
    for line in text.splitlines(keepends=True):
        line_ending = "\n" if line.endswith("\n") else ""
        stripped_line = line.rstrip("\r\n")
        raw_content = stripped_line.strip()
        indent = len(stripped_line) - len(stripped_line.lstrip(" "))

        if raw_content and not raw_content.startswith("#"):
            if (
                sensitive_block_indent is not None
                and indent <= sensitive_block_indent
                and not raw_content.startswith("-")
            ):
                sensitive_block_indent = None

        kv_match = kv_pattern.match(stripped_line)
        if kv_match:
            prefix, key_name, quote, val, comment = kv_match.groups()
            val_stripped = val.strip()
            if _is_sensitive_key(key_name):
                if val_stripped:
                    if val_stripped.startswith("[") and val_stripped.endswith("]"):
                        out_lines.append(f"{prefix}[********]{comment}{line_ending}")
                    else:
                        out_lines.append(f"{prefix}{quote}********{quote}{comment}{line_ending}")
                    continue
                sensitive_block_indent = indent
                out_lines.append(line)
                continue
            out_lines.append(line)
            continue

        if sensitive_block_indent is not None and indent > sensitive_block_indent:
            list_match = list_item_pattern.match(stripped_line)
            if list_match:
                l_prefix, l_quote, l_val, l_comment = list_match.groups()
                if l_val.strip():
                    out_lines.append(f"{l_prefix}{l_quote}********{l_quote}{l_comment}{line_ending}")
                    continue

        # Also handle empty `sensitive_keys:` block headers that didn't match kv_pattern with non-empty val
        header_match = re.match(r"^(\s*([\w\.\-_]+)\s*:\s*(?:#.*)?)$", stripped_line)
        if header_match:
            key_name = header_match.group(2)
            sensitive_block_indent = indent if _is_sensitive_key(key_name) else None

        out_lines.append(line)

    return _redact_string_secrets("".join(out_lines))


@router.get("/settings", tags=["Config"])
@require_role(Role.VIEWER)
async def get_config_settings(request: Request):
    """Return full settings.yaml as structured JSON along with raw YAML text with secrets masked."""
    from monika.core.config.settings import load_settings

    settings_path = _resolve_settings_path()
    settings = load_settings(settings_path)
    raw_yaml = ""
    if os.path.exists(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                raw_yaml = f.read()
        except Exception as e:
            logger.warning(f"Failed reading raw settings yaml from {settings_path}: {e}")

    masked_settings = _mask_sensitive_data(settings)
    masked_yaml = _mask_yaml_text(raw_yaml)

    return {
        "status": "success",
        "settings": masked_settings,
        "raw_yaml": masked_yaml,
        "file_path": settings_path,
    }


@router.get("/schema", tags=["Config"])
@require_role(Role.VIEWER)
async def get_config_schema(request: Request):
    """Return Pydantic TradingAgentConfig as JSON Schema for form rendering."""
    try:
        from monika.core.config.schemas import TradingAgentConfig

        return TradingAgentConfig.model_json_schema()
    except Exception as e:
        err_id = uuid.uuid4().hex[:8]
        logger.error(f"Failed generating TradingAgentConfig JSON schema [ErrorID: {err_id}]: {e}")
        return JSONResponse(
            status_code=500, content={"status": "error", "message": "Failed to generate schema", "error_id": err_id}
        )


@router.get("/plugins/schemas", tags=["Config"])
@require_role(Role.VIEWER)
async def get_all_plugin_config_schemas(request: Request):
    """Return dictionary of plugin_id -> JSON Schema for registered plugins."""
    from monika.application.plugins.engine.engine import get_plugin_engine

    engine = get_plugin_engine()
    schemas = {}
    if engine:
        for pid, plugin in engine.plugins.items():
            cfg_model = getattr(plugin, "config_model", None)
            if cfg_model is not None:
                try:
                    schemas[pid] = cfg_model.model_json_schema()
                    continue
                except Exception:
                    pass
            schemas[pid] = {
                "$schema": "http://json-schema.org/draft-07/schema#",
                "title": f"{pid.capitalize()}Config",
                "type": "object",
                "properties": {
                    "enabled": {"type": "boolean", "default": True},
                },
                "additionalProperties": True,
            }
    return schemas


@router.get("/plugins/{plugin_id}/schema", tags=["Config"])
@require_role(Role.VIEWER)
async def get_plugin_config_schema(plugin_id: str, request: Request):
    """Return JSON Schema for a specific plugin configuration if available."""
    from monika.application.plugins.engine.engine import get_plugin_engine

    engine = get_plugin_engine()
    if engine and plugin_id in engine.plugins:
        plugin = engine.plugins[plugin_id]
        cfg_model = getattr(plugin, "config_model", None)
        if cfg_model is not None:
            try:
                return cfg_model.model_json_schema()
            except Exception:
                pass

    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "title": f"{plugin_id.capitalize()}Config",
        "type": "object",
        "properties": {
            "enabled": {"type": "boolean", "default": True},
        },
        "additionalProperties": True,
    }


@router.put("/settings", tags=["Config"])
@require_role(Role.ADMIN)
async def update_config_settings(payload: ConfigUpdateRequest, request: Request):
    """Validate payload, enforce FR-5.3 Paper Graduation Gate, rotate backups, write settings.yaml, and reload."""
    from monika.application.services.config_management_service import (
        ConfigManagementService,
        PaperGraduationGateError,
    )
    from monika.infrastructure.database.db import AsyncSessionLocal

    settings_path = _resolve_settings_path()
    reload_deps = {
        "risk_parameter_reloader": get_dashboard_dependency("risk_parameter_reloader"),
        "risk_gate": get_dashboard_dependency("risk_gate"),
        "settings": get_dashboard_dependency("settings"),
    }

    try:
        res = await ConfigManagementService.update_settings(
            settings_path=settings_path,
            incoming_settings=payload.settings,
            reason=payload.reason or "Config updated via Dashboard",
            actor="dashboard_admin",
            force_graduation_override=bool(payload.force_graduation_override),
            override_reason=payload.override_reason,
            session_factory=AsyncSessionLocal,
            reload_deps=reload_deps,
        )
    except PaperGraduationGateError as grad_err:
        return JSONResponse(
            status_code=403,
            content={
                "status": "graduation_blocked",
                "message": str(grad_err),
                "closed_trades": grad_err.closed_trades,
                "win_rate_pct": grad_err.win_rate_pct,
            },
        )
    except Exception as e:
        err_id = uuid.uuid4().hex[:8]
        logger.warning(f"[ConfigUpdate] Validation failed [ErrorID: {err_id}]: {e}")
        return JSONResponse(
            status_code=422,
            content={"status": "validation_error", "message": "Configuration validation failed", "error_id": err_id},
        )

    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": payload.reason,
            "reloaded": res["reloaded"],
            "paper_trading_enabled": res["paper_trading_enabled"],
        },
    )

    return {
        "status": "success",
        "message": res["message"],
        "backup_path": res["backup_path"],
        "timestamped_backup": res["timestamped_backup"],
        "reloaded": res["reloaded"],
        "paper_trading_enabled": res["paper_trading_enabled"],
    }


@router.get("/strategy-profiles", tags=["Config"])
@require_role(Role.VIEWER)
async def list_strategy_profiles(request: Request):
    """List selectable strategy profiles, active profile/mode, paper guard status, and strategy flags."""
    from monika.core.config.settings import load_settings
    from monika.core.config.strategy_profiles import StrategyProfileService

    settings_path = _resolve_settings_path()
    try:
        settings = (
            load_settings(settings_path)
            if os.path.exists(settings_path)
            else (get_dashboard_dependency("settings") or {})
        )
    except Exception:
        settings = get_dashboard_dependency("settings") or {}

    trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
    risk_cfg = trading_cfg.get("risk", {}) if isinstance(trading_cfg, dict) else {}
    strats_cfg = trading_cfg.get("edge_strategy", {}).get("strategies", {})
    pt_cfg = (trading_cfg.get("paper_trading") if isinstance(trading_cfg, dict) else None) or (
        settings.get("paper_trading") if isinstance(settings, dict) else {}
    )
    is_paper = bool(pt_cfg.get("enabled", True)) if isinstance(pt_cfg, dict) else True

    return {
        "status": "success",
        "active_profile": trading_cfg.get("strategy_profile", "ai_only"),
        "decision_mode": trading_cfg.get("decision_mode", "ai_only"),
        "paper_trading_enabled": is_paper,
        "risk_percent_per_trade": risk_cfg.get("risk_percent_per_trade", 1.25),
        "max_risk_amount_usd": risk_cfg.get("max_risk_amount_usd"),
        "max_portfolio_heat_pct": risk_cfg.get("max_portfolio_heat_pct", 20.0),
        "strategies": strats_cfg if isinstance(strats_cfg, dict) else {},
        "profiles": [
            {
                "profile_id": p.profile_id,
                "label": p.label,
                "short_name": p.short_name,
                "description": p.description,
                "decision_mode": p.decision_mode,
                "expected_trades_per_year": p.expected_trades_per_year,
                "expected_win_rate_pct": p.expected_win_rate_pct,
                "expected_cagr_pct": p.expected_cagr_pct,
                "expected_max_dd_pct": p.expected_max_dd_pct,
                "risk": p.risk,
                "asset_universe": p.asset_universe,
                "strategies": p.strategies,
                "aliases": list(p.aliases),
                "auto_execute_min_confluence": p.auto_execute_min_confluence,
            }
            for p in StrategyProfileService.list_profiles()
        ],
    }


@router.post("/strategy-profile", tags=["Config"])
@require_role(Role.ADMIN)
async def select_strategy_profile(payload: StrategyProfileSelectRequest, request: Request):
    """Switch active strategy profile atomically while strictly preserving paper_trading.enabled."""
    from pathlib import Path

    from monika.core.config.settings import load_settings
    from monika.core.config.strategy_profiles import DecisionMode, StrategyProfileService
    from monika.infrastructure.database.db import AsyncSessionLocal
    from monika.infrastructure.database.models import ActivityLog

    dm_override: DecisionMode | None = None
    if payload.decision_mode is not None:
        raw_dm = payload.decision_mode.strip().lower()
        if raw_dm == "quant_profile":
            dm_override = "quant_profile"
        elif raw_dm == "hybrid":
            dm_override = "hybrid"
        elif raw_dm == "ai_only":
            dm_override = "ai_only"
        else:
            return JSONResponse(
                status_code=422,
                content={"status": "validation_error", "message": f"Invalid decision_mode: {payload.decision_mode}"},
            )

    settings_path = _resolve_settings_path()
    try:
        spec = StrategyProfileService.get_profile(payload.profile_id)
    except ValueError as err:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(err)})

    kwargs: Dict[str, Any] = {
        "decision_mode_override": dm_override,
        "preserve_paper_trading": True,
        "target_path": Path(settings_path),
        "publish_reload": True,
    }
    if payload.clear_max_risk_usd_cap or payload.max_risk_amount_usd == 0.0:
        kwargs["max_risk_amount_usd_override"] = None
    elif payload.max_risk_amount_usd is not None:
        if payload.max_risk_amount_usd < 10.0:
            return JSONResponse(
                status_code=422,
                content={"status": "validation_error", "message": "max_risk_amount_usd must be >= 10.0 or 0/clear cap"},
            )
        kwargs["max_risk_amount_usd_override"] = float(payload.max_risk_amount_usd)

    try:
        written = StrategyProfileService.apply_profile(spec.profile_id, **kwargs)
        updated_settings = load_settings(str(written))
    except Exception as e:
        return JSONResponse(status_code=422, content={"status": "error", "message": f"Failed applying profile: {e}"})

    reloaded = reload_runtime_components(updated_settings)

    try:
        async with AsyncSessionLocal() as session:
            session.add(
                ActivityLog(
                    category="system",
                    description=f"Strategy profile switched to {spec.profile_id} ({payload.reason})",
                    actor="dashboard_admin",
                )
            )
            await session.commit()
    except Exception as e:
        logger.debug(f"Failed writing activity log: {e}")

    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "strategy_profile": spec.profile_id,
            "decision_mode": dm_override or spec.decision_mode,
            "reason": payload.reason,
            "reloaded": reloaded,
        },
    )

    pt_cfg = updated_settings.get("trading", {}).get("paper_trading") or updated_settings.get("paper_trading") or {}
    return {
        "status": "success",
        "strategy_profile": spec.profile_id,
        "decision_mode": dm_override or spec.decision_mode,
        "paper_trading_enabled": bool(pt_cfg.get("enabled", True)) if isinstance(pt_cfg, dict) else True,
        "reloaded": reloaded,
        "message": f"Profile '{spec.profile_id}' applied and hot-reloaded.",
    }


@router.post("/strategy-toggle", tags=["Config"])
@require_role(Role.ADMIN)
async def toggle_strategy_state(payload: StrategyToggleRequest, request: Request):
    """Enable or disable a single strategy in settings.yaml while preserving paper_trading.enabled."""
    import copy
    from pathlib import Path

    from monika.core.config.atomic_writer import AtomicConfigWriter
    from monika.core.config.schemas import TradingAgentConfig
    from monika.core.config.settings import load_settings
    from monika.infrastructure.database.db import AsyncSessionLocal
    from monika.infrastructure.database.models import ActivityLog

    sid = (payload.strategy_id or "").strip()
    if not sid:
        return JSONResponse(
            status_code=422, content={"status": "validation_error", "message": "strategy_id is required"}
        )

    settings_path = Path(_resolve_settings_path())
    existing: Dict[str, Any] = {}
    if settings_path.exists():
        with open(settings_path, "r", encoding="utf-8") as fh:
            loaded = yaml.safe_load(fh)
            if isinstance(loaded, dict):
                existing = loaded

    merged = copy.deepcopy(existing)
    trading = merged.setdefault("trading", {})
    edge = trading.setdefault("edge_strategy", {})
    strats = edge.setdefault("strategies", {})
    cur = dict(strats.get(sid) or {})
    cur["enabled"] = bool(payload.enabled)
    strats[sid] = cur

    try:
        TradingAgentConfig.model_validate(merged)
        written = AtomicConfigWriter.update_in_place(
            settings_path,
            {"trading": {"edge_strategy": {"strategies": {sid: {"enabled": bool(payload.enabled)}}}}},
        )
        updated_settings = load_settings(str(written))
    except Exception as e:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": f"Toggle failed: {e}"})

    reloaded = reload_runtime_components(updated_settings)

    try:
        async with AsyncSessionLocal() as session:
            session.add(
                ActivityLog(
                    category="system",
                    description=f"Strategy '{sid}' {'enabled' if payload.enabled else 'disabled'} ({payload.reason})",
                    actor="dashboard_admin",
                )
            )
            await session.commit()
    except Exception as e:
        logger.debug(f"Failed writing activity log: {e}")

    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "strategy_id": sid,
            "enabled": bool(payload.enabled),
            "reloaded": reloaded,
        },
    )

    return {
        "status": "success",
        "strategy_id": sid,
        "enabled": bool(payload.enabled),
        "reloaded": reloaded,
        "message": f"Strategy '{sid}' {'enabled' if payload.enabled else 'disabled'}.",
    }
