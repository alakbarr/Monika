# ==============================================================================
# File: logging_observability/dashboard/routes/tokens.py
# Description: Token Audit and Observability API Endpoints
# ==============================================================================

import logging

from fastapi import APIRouter, Depends, Query

from monika.interfaces.dashboard.rbac import Role, require_role_dep
from monika.interfaces.dashboard.schemas import (
    ContextTrackerResponse,
    TokenCyclesResponse,
    TokenPerTurnCostResponse,
    TokenRecentResponse,
    TokenRolesResponse,
    TokenSubsystemsResponse,
    TokenSummaryResponse,
    TokenSymbolsResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Tokens")

router = APIRouter(dependencies=[Depends(require_role_dep(Role.VIEWER))])
tokens_router = router


@router.get("/api/v1/tokens/summary", response_model=TokenSummaryResponse, tags=["Token Audit"])
async def get_tokens_summary(hours: int = Query(24, ge=1, le=720, description="Time window in hours")):
    """Get global summary of token consumption, prompt cache savings, and estimated USD cost."""
    from monika.application.analytics.token_auditor import TokenAuditor
    from monika.application.services.observability_query_service import ObservabilityQueryService

    res = await TokenAuditor.get_summary(hours=hours)
    ctx_summary = ObservabilityQueryService.get_context_tracker_summary()
    res["context_tracker"] = ctx_summary
    return res


@router.get("/api/v1/tokens/context-tracker", response_model=ContextTrackerResponse, tags=["Token Audit"])
async def get_context_tracker_metrics():
    """Get active cycle and session context window utilization metrics (Q5)."""
    from monika.application.services.observability_query_service import ObservabilityQueryService

    return ObservabilityQueryService.get_context_tracker_summary()


@router.get("/api/v1/tokens/roles", response_model=TokenRolesResponse, tags=["Token Audit"])
async def get_tokens_by_role(hours: int = Query(24, ge=1, le=720, description="Time window in hours")):
    """Get breakdown of token consumption by 32 AI task roles."""
    from monika.application.analytics.token_auditor import TokenAuditor

    roles = await TokenAuditor.get_role_breakdown(hours=hours)
    return {"total_roles": len(roles), "items": roles}


@router.get("/api/v1/tokens/subsystems", response_model=TokenSubsystemsResponse, tags=["Token Audit"])
async def get_tokens_by_subsystem(hours: int = Query(24, ge=1, le=720, description="Time window in hours")):
    """Get breakdown of token consumption by subsystem (stage1, stage2, debate, news, etc.)."""
    from monika.application.analytics.token_auditor import TokenAuditor

    subsystems = await TokenAuditor.get_subsystem_breakdown(hours=hours)
    return {"total_subsystems": len(subsystems), "items": subsystems}


@router.get("/api/v1/tokens/symbols", response_model=TokenSymbolsResponse, tags=["Token Audit"])
async def get_tokens_by_symbol(hours: int = Query(24, ge=1, le=720, description="Time window in hours")):
    """Get breakdown of token consumption per currency symbol."""
    from monika.application.analytics.token_auditor import TokenAuditor

    symbols = await TokenAuditor.get_symbol_breakdown(hours=hours)
    return {"total_symbols": len(symbols), "items": symbols}


@router.get("/api/v1/tokens/recent", response_model=TokenRecentResponse, tags=["Token Audit"])
async def get_tokens_recent(limit: int = Query(default=50, ge=1, le=200, description="Max records to return")):
    """Get recent token log records with full audit metadata."""
    from monika.application.analytics.token_auditor import TokenAuditor

    logs = await TokenAuditor.get_recent_logs(limit=limit)
    return {"total": len(logs), "items": logs}


@router.get("/api/v1/tokens/cycles", response_model=TokenCyclesResponse, tags=["Token Audit"])
async def get_tokens_by_cycle(
    cycle_id: str = Query(None, description="Filter by specific cycle_id"),
    hours: int = Query(24, ge=1, le=720, description="Time window in hours"),
):
    """Get per-turn cost tracking and cost accumulator per cycle per model per role (PR-21)."""
    from monika.application.analytics.token_auditor import TokenAuditor

    return await TokenAuditor.get_cycle_cost_breakdown(cycle_id=cycle_id, hours=hours)


@router.get("/api/v1/tokens/per-turn-cost", response_model=TokenPerTurnCostResponse, tags=["Token Audit"])
async def get_per_turn_cost_metrics(hours: int = Query(24, ge=1, le=720, description="Time window in hours")):
    """Get average and aggregated turn cost metrics across AI models and roles (PR-21)."""
    from monika.application.analytics.token_auditor import TokenAuditor

    data = await TokenAuditor.get_cycle_cost_breakdown(hours=hours)
    return {
        "time_window_hours": hours,
        "total_turns": data["total_turns"],
        "total_cost_usd": data["total_cost_usd"],
        "avg_cost_per_turn_usd": data["avg_cost_per_turn_usd"],
        "cycle_count": data["total_cycles"],
    }
