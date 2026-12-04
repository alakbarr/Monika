# ==============================================================================
# File: interfaces/dashboard/routes/trading_endpoints/risk.py
# Description: Risk dashboard, scorecards, correlation matrices, and override controls
# ==============================================================================

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from monika.application.services.config_management_service import ConfigManagementService
from monika.application.services.dashboard_trading_service import DashboardTradingService
from monika.application.services.onboarding_service import OnboardingService
from monika.application.services.risk_control_service import RiskControlService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.rbac import Role, require_role
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    OverrideRiskRequest,
    broadcast_live_event,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.schemas import (
    CorrelationMatrixResponse,
    RiskOverrideResponse,
    RiskScorecardResponse,
    RiskStateResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Trading.Risk")

risk_router = APIRouter()


@risk_router.get("/api/v1/risk", response_model=RiskStateResponse, tags=["Risk"])
async def get_risk(container: ServiceContainer = _CONTAINER_DEP):
    """State PnL hari ini, status auto-trading (paused/active), margin, dan parameter risiko."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await DashboardTradingService.get_risk(
        mt5_client=resolve_container_dependency(eff_container, "mt5_client", get_dashboard_dependency),
        settings=resolve_container_dependency(eff_container, "settings", get_dashboard_dependency),
    )


@risk_router.get("/api/v1/risk/scorecard", response_model=RiskScorecardResponse, tags=["Risk"])
@require_role(Role.VIEWER)
async def get_risk_scorecard(
    symbol: str | None = Query(
        default=None,
        description="Asset symbol to evaluate against risk gate (defaults to active trading universe)",
    ),
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Evaluate deterministic Risk Gate rules scorecard for live telemetry."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await DashboardTradingService.get_risk_scorecard(
        symbol=symbol,
        settings=resolve_container_dependency(eff_container, "settings", get_dashboard_dependency),
        risk_gate=resolve_container_dependency(eff_container, "risk_gate", get_dashboard_dependency),
    )


@risk_router.get("/api/v1/risk/correlation-matrix", response_model=CorrelationMatrixResponse, tags=["Risk"])
@require_role(Role.VIEWER)
async def get_risk_correlation_matrix(container: ServiceContainer = _CONTAINER_DEP):
    """Compute rolling cross-asset correlation matrix and aggregate portfolio heat score."""
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    return await DashboardTradingService.get_risk_correlation_matrix(
        settings=resolve_container_dependency(eff_container, "settings", get_dashboard_dependency),
    )


@risk_router.post("/api/v1/actions/override-risk", response_model=RiskOverrideResponse, tags=["Actions"])
@require_role(Role.ADMIN)
async def action_override_risk(
    payload: OverrideRiskRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Update dynamic risk parameters in SystemConfig and runtime settings with strict bounds."""
    payload_dict = payload.model_dump(exclude_none=True, exclude={"reason"})
    if not payload.clear_max_risk_usd_cap:
        payload_dict.pop("clear_max_risk_usd_cap", None)

    if not payload_dict:
        return JSONResponse(
            status_code=400, content={"status": "error", "message": "No risk fields provided to override."}
        )

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    settings = resolve_container_dependency(eff_container, "settings", get_dashboard_dependency)
    reload_deps = {
        "risk_parameter_reloader": resolve_container_dependency(
            eff_container, "risk_parameter_reloader", get_dashboard_dependency
        ),
        "risk_gate": resolve_container_dependency(eff_container, "risk_gate", get_dashboard_dependency),
        "runtime_settings": settings,
    }
    try:
        session_factory = OnboardingService.get_async_session_factory()
        async with session_factory() as session:
            result = await RiskControlService.apply_risk_override(
                session=session,
                payload_dict=payload_dict,
                actor="dashboard",
                reason=payload.reason,
                settings=settings if isinstance(settings, dict) else None,
                reload_fn=lambda updated: ConfigManagementService.reload_runtime_components(updated, **reload_deps),
            )
    except Exception as val_err:
        return JSONResponse(
            status_code=422,
            content={"status": "validation_error", "message": str(val_err)},
        )

    await broadcast_live_event(
        "risk_override_updated",
        {
            "updated_fields": result["updated"],
            "current_overrides": result["current_overrides"],
            "reason": payload.reason,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )

    return {
        "status": "success",
        "message": result["message"],
        "updated": result["updated"],
        "current_overrides": result["current_overrides"],
        "effective_config": result["current_overrides"],
    }
