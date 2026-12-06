# ==============================================================================
# File: interfaces/dashboard/routes/custom_indicators.py
# Description: Custom Indicator Quantitative Fortress CRUD, Validation & MQL5 Export API
# ==============================================================================

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from monika.application.services.custom_indicator_service import (
    CustomIndicatorService,
    generate_mql5_indicator_source,
    normalize_indicator_slug,
)
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.schemas import (
    CustomIndicatorDeleteResponse,
    CustomIndicatorExportMql5Response,
    CustomIndicatorItem,
    CustomIndicatorListResponse,
    CustomIndicatorMutationResponse,
    CustomIndicatorUpsertRequest,
    CustomIndicatorValidateRequest,
    CustomIndicatorValidateResponse,
)

custom_indicators_router = APIRouter(
    prefix="/api/v1/market/custom-indicators",
    tags=["Market Data"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)


@custom_indicators_router.get("", response_model=CustomIndicatorListResponse)
async def list_custom_indicators(request: Request, active_only: bool = False) -> Any:
    """List persisted user/agent custom quantitative indicators."""
    indicators = await CustomIndicatorService.list_indicators(active_only=active_only)
    return {"indicators": indicators}


@custom_indicators_router.post("/validate", response_model=CustomIndicatorValidateResponse)
@require_role(Role.OPERATOR)
async def validate_custom_indicator_code(req: CustomIndicatorValidateRequest, request: Request) -> Any:
    """Run AST sandbox, Win32-Job confined check, Dual Invariance & statistical Fortress scoring."""
    report = await CustomIndicatorService.validate_indicator(
        python_code=req.python_code,
        render_mode=req.render_mode,
        symbol=req.symbol,
        timeframe=req.timeframe,
        horizon_bars=req.horizon_bars,
        target_accuracy=req.target_accuracy,
        min_signals=req.min_signals,
        ohlcv_rows=req.ohlcv_rows,
    )
    return report.to_dict()


@custom_indicators_router.post("", response_model=CustomIndicatorMutationResponse)
@require_role(Role.OPERATOR)
async def create_custom_indicator(req: CustomIndicatorUpsertRequest, request: Request) -> Any:
    """Create and persist a validated custom quantitative indicator."""
    try:
        created = await CustomIndicatorService.create_indicator(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "success", "indicator": created}


@custom_indicators_router.get("/{indicator_id}", response_model=CustomIndicatorItem)
async def get_custom_indicator(indicator_id: str, request: Request) -> Any:
    """Fetch a single persisted custom indicator by ID or slug."""
    item = await CustomIndicatorService.get_indicator(indicator_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Custom indicator '{indicator_id}' not found")
    return item


@custom_indicators_router.put("/{indicator_id}", response_model=CustomIndicatorMutationResponse)
@require_role(Role.OPERATOR)
async def update_custom_indicator(indicator_id: str, req: CustomIndicatorUpsertRequest, request: Request) -> Any:
    """Update and re-validate an existing custom indicator."""
    try:
        updated = await CustomIndicatorService.update_indicator(indicator_id, req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Custom indicator '{indicator_id}' not found")
    return {"status": "success", "indicator": updated}


@custom_indicators_router.delete("/{indicator_id}", response_model=CustomIndicatorDeleteResponse)
@require_role(Role.OPERATOR)
async def delete_custom_indicator(indicator_id: str, request: Request) -> Any:
    """Delete a custom indicator by ID."""
    deleted = await CustomIndicatorService.delete_indicator(indicator_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Custom indicator '{indicator_id}' not found")
    return {"status": "deleted", "indicator_id": indicator_id}


@custom_indicators_router.get("/{indicator_id}/export-mql5", response_model=CustomIndicatorExportMql5Response)
async def export_custom_indicator_mql5(indicator_id: str, request: Request) -> Any:
    """Export deterministic MQL5 (.mq5) indicator scaffold documenting the Quantitative Fortress scorecard."""
    item = await CustomIndicatorService.get_indicator(indicator_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Custom indicator '{indicator_id}' not found")
    slug = normalize_indicator_slug(str(item.get("slug") or item.get("name") or "custom_ind"))
    mql5_code = str(item.get("mql5_code") or generate_mql5_indicator_source(item))
    return {
        "indicator_id": str(item.get("id") or indicator_id),
        "slug": slug,
        "filename": f"{slug}.mq5",
        "mql5_code": mql5_code,
    }


__all__ = ["custom_indicators_router"]
