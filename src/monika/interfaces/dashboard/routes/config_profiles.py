"""
Async Strategy Profile & Strategy Toggle Implementation Helpers for Config Routes.
"""

from __future__ import annotations

import asyncio
import copy
from datetime import datetime, timezone
import os
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
import yaml

from monika.core.config.file_lock import config_file_lock
from monika.core.config.strategy_profiles import DEFAULT_AI_ENGINE
from monika.core.config.trading_mode import resolve_trading_mode
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.routes.common import (
    broadcast_live_event,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)


class StrategyProfileSelectRequest(BaseModel):
    profile_id: str = Field(
        description="Profile ID or alias (penta_multi_asset, default, penta, multi_asset, core, recommended)"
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


def _read_text_sync(path: str) -> str:
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _toggle_strategy_write_sync(settings_path: Path, sid: str, enabled: bool) -> Dict[str, Any]:
    from monika.core.config.atomic_writer import AtomicConfigWriter
    from monika.core.config.schemas import TradingAgentConfig
    from monika.core.config.settings import load_settings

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
    cur["enabled"] = bool(enabled)
    strats[sid] = cur

    TradingAgentConfig.model_validate(merged)
    written = AtomicConfigWriter.update_in_place(
        settings_path,
        {"trading": {"edge_strategy": {"strategies": {sid: {"enabled": bool(enabled)}}}}},
    )
    return load_settings(str(written))


async def list_strategy_profiles_impl(
    settings_path: str,
    *,
    container: Optional[ServiceContainer] = None,
) -> Dict[str, Any]:
    from monika.core.config.custom_strategy_profiles import load_custom_profiles
    from monika.core.config.settings import load_settings
    from monika.core.config.strategy_profiles import StrategyProfileService

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    try:
        settings = (
            await asyncio.to_thread(load_settings, settings_path)
            if await asyncio.to_thread(os.path.exists, settings_path)
            else (resolve_container_dependency(eff_container, "settings", get_dashboard_dependency) or {})
        )
    except Exception:
        settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency) or {}

    trading_cfg = settings.get("trading", {}) if isinstance(settings, dict) else {}
    risk_cfg = trading_cfg.get("risk", {}) if isinstance(trading_cfg, dict) else {}
    edge_cfg = trading_cfg.get("edge_strategy", {}) if isinstance(trading_cfg, dict) else {}
    strats_cfg = edge_cfg.get("strategies", {}) if isinstance(edge_cfg, dict) else {}
    custom_sids_cfg = list(edge_cfg.get("custom_strategy_ids") or []) if isinstance(edge_cfg, dict) else []
    is_paper = resolve_trading_mode(settings).is_paper
    custom_map = load_custom_profiles()

    profile_items = []
    for p in StrategyProfileService.list_profiles():
        is_custom = bool(getattr(p, "is_custom", False))
        custom_spec = custom_map.get(p.profile_id) if is_custom else None
        profile_items.append(
            {
                "profile_id": p.profile_id,
                "label": p.label,
                "short_name": p.short_name,
                "description": p.description,
                "decision_mode": p.decision_mode,
                "ai_engine": getattr(p, "ai_engine", DEFAULT_AI_ENGINE),
                "expected_trades_per_year": p.expected_trades_per_year,
                "expected_win_rate_pct": p.expected_win_rate_pct,
                "expected_cagr_pct": p.expected_cagr_pct,
                "expected_max_dd_pct": p.expected_max_dd_pct,
                "risk": p.risk,
                "asset_universe": p.asset_universe,
                "strategies": p.strategies,
                "aliases": list(p.aliases),
                "auto_execute_min_confluence": p.auto_execute_min_confluence,
                "is_custom": is_custom,
                "custom_strategy_ids": list(getattr(p, "custom_strategy_ids", ()) or ()),
                "statistical_certification": (
                    custom_spec.statistical_certification.model_dump(mode="json") if custom_spec is not None else None
                ),
            }
        )

    return {
        "status": "success",
        "active_profile": trading_cfg.get("strategy_profile", "penta_multi_asset"),
        "previous_strategy_profile": trading_cfg.get("previous_strategy_profile"),
        "decision_mode": trading_cfg.get("decision_mode", "hybrid"),
        "ai_engine": trading_cfg.get("ai_engine", DEFAULT_AI_ENGINE),
        "paper_trading_enabled": is_paper,
        "risk_percent_per_trade": risk_cfg.get("risk_percent_per_trade", 1.25),
        "max_risk_amount_usd": risk_cfg.get("max_risk_amount_usd"),
        "max_portfolio_heat_pct": risk_cfg.get("max_portfolio_heat_pct", 20.0),
        "custom_strategy_ids": custom_sids_cfg,
        "strategies": strats_cfg if isinstance(strats_cfg, dict) else {},
        "profiles": profile_items,
    }


async def select_strategy_profile_impl(
    payload: StrategyProfileSelectRequest,
    settings_path: str,
    reload_fn: Callable[[Dict[str, Any]], bool],
) -> Any:
    from monika.application.services.dashboard_query_service import DashboardQueryService
    from monika.core.config._profile_mode_preserve import (
        normalize_decision_mode,
        resolve_preserved_decision_mode,
    )
    from monika.core.config.settings import load_settings, load_yaml_dict_fast
    from monika.core.config.strategy_profiles import DecisionMode, StrategyProfileService

    explicit_dm: DecisionMode | None = None
    if payload.decision_mode is not None:
        explicit_dm = normalize_decision_mode(payload.decision_mode)
        if explicit_dm is None:
            return JSONResponse(
                status_code=422,
                content={"status": "validation_error", "message": f"Invalid decision_mode: {payload.decision_mode}"},
            )

    try:
        spec = StrategyProfileService.get_profile(payload.profile_id)
    except ValueError as err:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(err)})

    settings_file = Path(settings_path)
    kwargs: Dict[str, Any] = {
        "preserve_paper_trading": True,
        "target_path": settings_file,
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

    def _apply_and_load_sync() -> tuple[DecisionMode | None, Dict[str, Any]]:
        existing_settings: Dict[str, Any] = load_yaml_dict_fast(str(settings_file)) if settings_file.exists() else {}
        dm_override: DecisionMode | None = resolve_preserved_decision_mode(
            existing_settings,
            explicit_mode=explicit_dm,
        )
        written = StrategyProfileService.apply_profile(
            spec.profile_id,
            decision_mode_override=dm_override,
            **kwargs,
        )
        return dm_override, load_settings(str(written))

    try:
        async with config_file_lock(settings_file.parent):
            dm_override, updated_settings = await asyncio.to_thread(_apply_and_load_sync)
    except Exception as e:
        return JSONResponse(status_code=422, content={"status": "error", "message": f"Failed applying profile: {e}"})

    updated_trading = updated_settings.get("trading", {}) if isinstance(updated_settings, dict) else {}
    eff_dm = updated_trading.get("decision_mode") or dm_override or spec.decision_mode
    prev_dm = updated_trading.get("previous_decision_mode")

    reloaded = reload_fn(updated_settings)
    await DashboardQueryService.record_activity(
        category="system",
        description=f"Strategy profile switched to {spec.profile_id} ({payload.reason})",
        actor="dashboard_admin",
    )
    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "strategy_profile": spec.profile_id,
            "decision_mode": eff_dm,
            "previous_decision_mode": prev_dm,
            "reason": payload.reason,
            "reloaded": reloaded,
        },
    )
    return {
        "status": "success",
        "strategy_profile": spec.profile_id,
        "decision_mode": eff_dm,
        "previous_decision_mode": prev_dm,
        "ai_engine": getattr(spec, "ai_engine", DEFAULT_AI_ENGINE),
        "paper_trading_enabled": resolve_trading_mode(updated_settings).is_paper,
        "reloaded": reloaded,
        "message": f"Profile '{spec.profile_id}' applied and hot-reloaded.",
    }


async def toggle_strategy_state_impl(
    payload: StrategyToggleRequest,
    settings_path: Path,
    reload_fn: Callable[[Dict[str, Any]], bool],
) -> Any:
    from monika.application.services.dashboard_query_service import DashboardQueryService

    sid = (payload.strategy_id or "").strip()
    if not sid:
        return JSONResponse(
            status_code=422, content={"status": "validation_error", "message": "strategy_id is required"}
        )

    try:
        async with config_file_lock(settings_path.parent):
            updated_settings = await asyncio.to_thread(_toggle_strategy_write_sync, settings_path, sid, payload.enabled)
    except Exception as e:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": f"Toggle failed: {e}"})

    reloaded = reload_fn(updated_settings)
    await DashboardQueryService.record_activity(
        category="system",
        description=f"Strategy '{sid}' {'enabled' if payload.enabled else 'disabled'} ({payload.reason})",
        actor="dashboard_admin",
    )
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


async def rollback_strategy_profile_impl(
    settings_path: str,
    reload_fn: Callable[[Dict[str, Any]], bool],
) -> Any:
    from monika.application.services.dashboard_query_service import DashboardQueryService
    from monika.core.config._custom_profile_bridge import read_previous_decision_mode_for_rollback
    from monika.core.config._profile_mode_preserve import normalize_decision_mode
    from monika.core.config.atomic_writer import AtomicConfigWriter
    from monika.core.config.settings import load_settings
    from monika.core.config.strategy_profiles import StrategyProfileService

    settings_file = Path(settings_path)

    def _rollback_and_load_sync() -> tuple[str, Dict[str, Any]]:
        pre_restore_dm = read_previous_decision_mode_for_rollback(settings_file)
        prev_pid, written = StrategyProfileService.rollback_previous_profile(
            target_path=settings_file,
            publish_reload=True,
        )
        loaded = load_settings(str(written))
        if pre_restore_dm is not None and written.exists():
            post_trading = loaded.get("trading", {}) if isinstance(loaded, dict) else {}
            post_dm = (
                normalize_decision_mode(post_trading.get("decision_mode")) if isinstance(post_trading, dict) else None
            )
            if post_dm != pre_restore_dm:
                restore_patch: Dict[str, Any] = {"decision_mode": pre_restore_dm}
                if post_dm is not None:
                    restore_patch["previous_decision_mode"] = post_dm
                AtomicConfigWriter.update_in_place(written, {"trading": restore_patch})
                loaded = load_settings(str(written))
        return prev_pid, loaded

    try:
        async with config_file_lock(settings_file.parent):
            prev_pid, updated_settings = await asyncio.to_thread(_rollback_and_load_sync)
    except Exception as e:
        return JSONResponse(status_code=422, content={"status": "error", "message": f"Rollback failed: {e}"})

    reloaded = reload_fn(updated_settings)
    trading_cfg = updated_settings.get("trading", {}) if isinstance(updated_settings, dict) else {}
    previous_profile = trading_cfg.get("previous_strategy_profile") if isinstance(trading_cfg, dict) else None
    active_dm = trading_cfg.get("decision_mode") if isinstance(trading_cfg, dict) else None
    is_paper = resolve_trading_mode(updated_settings).is_paper

    await DashboardQueryService.record_activity(
        category="system",
        description=f"Strategy profile rolled back to {prev_pid}",
        actor="dashboard_admin",
    )
    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "strategy_profile": prev_pid,
            "previous_profile": previous_profile,
            "decision_mode": active_dm,
            "reloaded": reloaded,
            "rollback": True,
        },
    )
    return {
        "status": "success",
        "rolled_back_to": prev_pid,
        "previous_profile": previous_profile,
        "decision_mode": active_dm,
        "paper_trading_enabled": is_paper,
        "reloaded": reloaded,
        "message": f"Rolled back strategy profile to '{prev_pid}'.",
    }
