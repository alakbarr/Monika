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
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import yaml
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from monika.interfaces.dashboard.rbac import Role, require_role
from monika.interfaces.dashboard.routes.common import (
    _get_settings_path as default_get_settings_path,
)
from monika.interfaces.dashboard.routes.common import (
    broadcast_live_event,
    get_dashboard_dependency,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Config")

router = APIRouter(prefix="/api/v1/config", tags=["Config"])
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
    r"api_key|secret_key|secret|password|credential|passwd|"
    r"private_key|auth_token|token|passphrase|webhook_url|webhook|"
    r"database_url|db_url|conn_str|connection_string"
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


def _mask_sensitive_data(obj: Any) -> Any:
    """Recursively mask sensitive values in dicts, lists, or primitives with '********'."""
    if isinstance(obj, dict):
        masked = {}
        for k, v in obj.items():
            if isinstance(k, str) and k.lower() in NON_SENSITIVE_KEYS:
                masked[k] = _mask_sensitive_data(v)
            elif isinstance(v, (int, float, bool)):
                # Never mask numerical configuration parameters or booleans
                masked[k] = v
            elif isinstance(k, str) and SENSITIVE_KEY_PATTERN.search(k):
                if isinstance(v, str) and v.strip():
                    masked[k] = "********"
                elif isinstance(v, dict):
                    masked[k] = _mask_sensitive_data(v)
                else:
                    masked[k] = "********"
            else:
                masked[k] = _mask_sensitive_data(v)
        return masked
    elif isinstance(obj, list):
        return [_mask_sensitive_data(item) for item in obj]
    return obj


def _mask_yaml_text(text: str) -> str:
    """Mask sensitive values in raw YAML string representation."""
    if not text:
        return text

    pattern = re.compile(
        r"^(\s*([\w\.\-_]+)\s*:\s*)(['\"]?)(.+?)\3(\s*(?:#.*)?)$",
        re.MULTILINE,
    )

    def _repl(match: re.Match) -> str:
        prefix = match.group(1)
        key_name = match.group(2).lower()
        quote = match.group(3)
        val = match.group(4)
        comment = match.group(5)

        # Skip non-sensitive tokens like max_tokens, token_budget
        if key_name in NON_SENSITIVE_KEYS or any(
            nsk in key_name for nsk in ("max_tokens", "token_budget", "tokens_per_")
        ):
            return match.group(0)

        # Check if sensitive pattern matches key_name
        if SENSITIVE_KEY_PATTERN.search(key_name):
            if not val.strip():
                return match.group(0)
            return f"{prefix}{quote}********{quote}{comment}"

        return match.group(0)

    masked_text = pattern.sub(_repl, text)
    try:
        from monika.core.security.credential_vault import vault

        masked_text = vault.redact(masked_text)
    except Exception:
        pass
    return masked_text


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
        logger.error(f"Failed generating TradingAgentConfig JSON schema: {e}")
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})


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
    """Validate payload, create .bak backup, write settings.yaml, trigger hot-reload, and log."""
    from monika.core.config.settings import _deep_merge, validate_config
    from monika.infrastructure.database.db import AsyncSessionLocal
    from monika.infrastructure.database.models import ActivityLog

    settings_path = _resolve_settings_path()
    existing_settings: Dict[str, Any] = {}
    if os.path.exists(settings_path):
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                existing_settings = yaml.safe_load(f) or {}
        except Exception as e:
            logger.warning(f"Failed to read existing settings for merge: {e}")

    def _unmask_against_existing(incoming: Any, baseline: Any) -> Any:
        if isinstance(incoming, dict) and isinstance(baseline, dict):
            unmasked: Dict[str, Any] = {}
            for k, v in incoming.items():
                base_v = baseline.get(k)
                unmasked[k] = _unmask_against_existing(v, base_v)
            return unmasked
        elif isinstance(incoming, list) and isinstance(baseline, list):
            return [
                _unmask_against_existing(item, baseline[i] if i < len(baseline) else None)
                for i, item in enumerate(incoming)
            ]
        elif incoming == "********" and baseline is not None:
            return baseline
        return incoming

    clean_payload_settings = (
        _unmask_against_existing(payload.settings, existing_settings) if existing_settings else payload.settings
    )

    # Merge payload settings into existing settings to avoid wiping unmanaged sections
    merged_settings = (
        _deep_merge(existing_settings, clean_payload_settings) if existing_settings else clean_payload_settings
    )

    try:
        validate_config(merged_settings)
    except Exception as e:
        return JSONResponse(
            status_code=422,
            content={"status": "validation_error", "message": f"Validation failed: {str(e)}"},
        )

    ts_suffix = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    timestamped_bak = f"{settings_path}.{ts_suffix}.bak"
    bak_path = f"{settings_path}.bak"

    try:
        if os.path.exists(settings_path):
            shutil.copy2(settings_path, timestamped_bak)
            shutil.copy2(settings_path, bak_path)
    except Exception as e:
        logger.warning(f"Failed to create config backup: {e}")

    try:
        from monika.infrastructure.database.cost_tracker import CostTracker
        from monika.core.config.atomic_writer import AtomicConfigWriter

        AtomicConfigWriter.write(settings_path, merged_settings, create_backup=False)
        CostTracker.invalidate_cache()
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"status": "write_error", "message": f"Failed writing settings file: {str(e)}"},
        )

    reloaded = reload_runtime_components(merged_settings)

    try:
        async with AsyncSessionLocal() as session:
            session.add(
                ActivityLog(
                    category="system",
                    description=f"Configuration updated via Dashboard ({payload.reason})",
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
            "reason": payload.reason,
            "reloaded": reloaded,
        },
    )

    return {
        "status": "success",
        "message": "Configuration validated, persisted to settings.yaml, and reloaded.",
        "backup_path": bak_path,
        "timestamped_backup": timestamped_bak,
        "reloaded": reloaded,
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
