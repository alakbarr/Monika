# ==============================================================================
# File: interfaces/dashboard/routes/benchmark_actions.py
# Description: Benchmark Winner Assignment Action (Admin-Protected)
# ==============================================================================

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from monika.core.config.role_profiles import ALL_TASK_ROLES, resolve_canonical_task_role
from monika.core.container import ServiceContainer
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import _CONTAINER_DEP, resolve_dashboard_container
from monika.interfaces.dashboard.routes.config_models import patch_task_role_config
from monika.interfaces.dashboard.schemas import (
    BenchmarkApplyWinnerRequest,
    TaskRolePatchRequest,
    TaskRoleUpdateResponse,
)

benchmark_actions_router = APIRouter(
    prefix="/api/v1/benchmark",
    tags=["Benchmark"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)


@benchmark_actions_router.post("/apply-winner", response_model=TaskRoleUpdateResponse)
@require_role(Role.ADMIN)
async def apply_benchmark_winner(
    req: BenchmarkApplyWinnerRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Promote a winning benchmark model to an active Monika task role atomically with live reload."""
    canon_role = resolve_canonical_task_role(req.task_role.strip().lower(), warn=False)
    if canon_role not in ALL_TASK_ROLES:
        raise HTTPException(status_code=400, detail=f"Unknown task role '{req.task_role}'")
    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    patch_req = TaskRolePatchRequest(
        primary=req.model_id.strip(),
        reason=req.reason or f"Promoted benchmark winner {req.model_id.strip()}",
    )
    return await patch_task_role_config(
        role=canon_role,
        payload=patch_req,
        request=request,
        container=eff_container,
    )


__all__ = ["benchmark_actions_router"]
