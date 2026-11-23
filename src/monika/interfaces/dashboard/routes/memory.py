# ==============================================================================
# File: logging_observability/dashboard/routes/memory.py
# Description: Memory Browsing Endpoints (Reflections, Lessons, Playbooks, Search)
# ==============================================================================

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from monika.application.services.memory_query_service import MemoryQueryService
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    get_dashboard_dependency,
    resolve_container_dependency,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.schemas import (
    CandidateLessonItem,
    DecisionReflectionItem,
    MemorySearchResponse,
    PlaybookHistoryEntry,
    PlaybookRollbackResponse,
    PlaybookRuleItem,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Memory")

memory_router = APIRouter(
    prefix="/api/v1/memory",
    tags=["Memory"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)


class MemorySearchRequest(BaseModel):
    query: str = Field(
        ..., min_length=1, max_length=200, description="Keyword or phrase to search across reflections and lessons"
    )
    limit: int = Field(50, ge=1, le=200)
    symbol: Optional[str] = None


@memory_router.get("/reflections", response_model=List[DecisionReflectionItem])
async def get_reflections(
    symbol: Optional[str] = Query(None, description="Filter by asset symbol (e.g. XAUUSD)"),
    limit: int = Query(50, ge=1, le=200),
    profitable_only: Optional[bool] = Query(None, description="Filter by profitable trades"),
    whatif_only: Optional[bool] = Query(None, description="Filter by paper what-if reflections"),
    search: Optional[str] = Query(None, description="Keyword search in reflection/lesson text"),
):
    """Retrieve historical post-trade reflections, lessons learned, and what-if analyses."""
    try:
        return await MemoryQueryService.get_reflections(
            symbol=symbol,
            limit=limit,
            profitable_only=profitable_only,
            whatif_only=whatif_only,
            search=search,
        )
    except Exception as e:
        logger.error(f"Error fetching decision reflections: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch decision reflections.")


@memory_router.get("/lessons", response_model=List[CandidateLessonItem])
async def get_lessons(
    symbol: Optional[str] = Query(None, description="Filter by asset symbol"),
    status: Optional[str] = Query(None, description="Filter by status (shadow, promoted, rejected)"),
    limit: int = Query(50, ge=1, le=200),
):
    """Retrieve candidate and promoted empirical trading lessons."""
    try:
        return await MemoryQueryService.get_lessons(symbol=symbol, status=status, limit=limit)
    except Exception as e:
        logger.error(f"Error fetching candidate lessons: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Failed to fetch candidate lessons.")


@memory_router.get("/playbooks", response_model=List[PlaybookRuleItem])
async def get_playbooks(limit: int = Query(50, ge=1, le=200)):
    """Retrieve playbook rule attributions and performance evolutions."""
    try:
        return await MemoryQueryService.get_playbooks(limit=limit)
    except Exception as e:
        logger.warning(f"Error fetching playbook attributions: {e}")
        return []


@memory_router.post("/search", response_model=MemorySearchResponse)
async def search_memory(
    payload: MemorySearchRequest,
    container: ServiceContainer = _CONTAINER_DEP,
):
    """Unified search over reflections and lessons learned."""
    try:
        eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
        engine = resolve_container_dependency(eff_container, "session_search_engine", get_dashboard_dependency)
        return await MemoryQueryService.search_memory(
            query=payload.query,
            limit=payload.limit,
            symbol=payload.symbol,
            search_engine=engine,
        )
    except Exception as e:
        logger.error(f"Error during memory search: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail="Memory search failed.")


class PlaybookRollbackRequest(BaseModel):
    target_hash: Optional[str] = None
    reason: Optional[str] = "Manual operator rollback from dashboard"


@memory_router.get("/playbooks/{name}/history", response_model=List[PlaybookHistoryEntry])
async def get_playbook_history(name: str):
    """Retrieve version mutation history for a specific playbook."""
    return MemoryQueryService.get_playbook_history(name=name)


@memory_router.post("/playbooks/{name}/rollback", response_model=PlaybookRollbackResponse)
@require_role(Role.ADMIN)
async def rollback_playbook(name: str, request: Request, payload: Optional[PlaybookRollbackRequest] = None):
    """Roll back a playbook rule to an immediate prior or specified SHA-256 target blob."""
    target_hash = payload.target_hash if payload else None
    success = MemoryQueryService.rollback_playbook(name=name, target_hash=target_hash)
    if not success:
        raise HTTPException(status_code=400, detail=f"Rollback failed for '{name}'. Verify history exists.")
    return {"status": "success", "message": f"Playbook '{name}' rolled back successfully.", "target_hash": target_hash}
