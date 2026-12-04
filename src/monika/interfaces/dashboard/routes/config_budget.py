# ==============================================================================
# File: interfaces/dashboard/routes/config_budget.py
# Description: LLM Budget Limits, Provider Rate Limiters & Pause Reset Endpoints
# ==============================================================================

from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from monika.application.services.settings_vault_service import SettingsVaultService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    broadcast_live_event,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
    resolve_optional_container_port,
)
from monika.interfaces.dashboard.schemas import (
    ActionStatusResponse,
    BudgetAndLimitsResponse,
    BudgetAndLimitsUpdateRequest,
    BudgetClearPauseRequest,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.ConfigBudget")

router = APIRouter(
    prefix="/api/v1/config",
    tags=["Config"],
    dependencies=[Depends(require_role_dep(Role.ADMIN))],
)
config_budget_router = router


@router.get("/budget-and-limits", response_model=BudgetAndLimitsResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def get_budget_and_limits(
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> BudgetAndLimitsResponse:
    """Return configured USD/token budgets, per-provider rate limiters, and live spend telemetry."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    dep_settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    fallback_settings = dep_settings if isinstance(dep_settings, dict) else {}

    data = await SettingsVaultService.get_budget_and_limits(
        settings_path=config_mod._resolve_settings_path(),
        fallback_settings=fallback_settings,
        runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
    )
    return BudgetAndLimitsResponse(**data)


@router.put("/budget-and-limits", response_model=BudgetAndLimitsResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def update_budget_and_limits(
    payload: BudgetAndLimitsUpdateRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Persist budget ceilings and provider rate limiters with atomic reload & WS broadcast."""
    from monika.interfaces.dashboard.routes import config as config_mod

    patch_data = payload.model_dump(exclude_unset=True, exclude={"reason"})
    if not patch_data:
        return JSONResponse(
            status_code=400,
            content={"status": "error", "message": "At least one budget or rate limit field must be provided."},
        )

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    try:
        view, _updated, reloaded = await SettingsVaultService.update_budget_and_limits(
            patch=patch_data,
            settings_path=config_mod._resolve_settings_path(),
            on_reloaded=lambda upd: config_mod.reload_runtime_components(upd, container=eff_container),
            operator_store=resolve_optional_container_port(eff_container, "service_operator_store"),
            runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
        )
    except ValueError as exc:
        return JSONResponse(status_code=422, content={"status": "validation_error", "message": str(exc)})

    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": payload.reason or "Budget & rate limits updated via Dashboard",
            "section": "budget_and_limits",
            "reloaded": reloaded,
        },
    )
    return BudgetAndLimitsResponse(**view)


@router.post("/budget/clear-pause", response_model=ActionStatusResponse, tags=["Config"])
@require_role(Role.ADMIN)
async def clear_budget_pause(
    request: Request,
    payload: BudgetClearPauseRequest | None = None,
    container: ServiceContainer = _CONTAINER_DEP,
) -> ActionStatusResponse:
    """Clear active AI budget circuit breaker pause flags in DB and in-memory CostTracker cache."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    bucket = payload.bucket if payload is not None else None
    reason = (payload.reason if payload is not None else None) or "Budget pause cleared via Dashboard"
    await SettingsVaultService.clear_budget_pause(
        bucket=bucket,
        operator_store=resolve_optional_container_port(eff_container, "service_operator_store"),
        runtime_ops=resolve_optional_container_port(eff_container, "settings_runtime_ops"),
    )
    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": reason,
            "section": "budget_pause_cleared",
            "bucket": bucket or "all",
        },
    )
    scope = bucket or "all buckets"
    return ActionStatusResponse(
        status="success",
        message=f"Cleared budget pause for {scope}.",
        details={"bucket": bucket or "all"},
    )


__all__ = [
    "clear_budget_pause",
    "config_budget_router",
    "get_budget_and_limits",
    "router",
    "update_budget_and_limits",
]
