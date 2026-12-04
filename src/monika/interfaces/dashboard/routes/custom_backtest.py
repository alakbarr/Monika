# ==============================================================================
# File: interfaces/dashboard/routes/custom_backtest.py
# Description: Strategy Backtest Lab CRUD, AST Validator, AI Draft & Analytics API
# ==============================================================================

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from monika.application.services.custom_strategy_service import CustomStrategyService
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.schemas import (
    CustomBacktestAnalyticsResponse,
    CustomStrategiesListResponse,
    CustomStrategyDeleteResponse,
    CustomStrategyItem,
    CustomStrategyMutationResponse,
    CustomStrategyUpsertRequest,
    IndicatorCatalogResponse,
    StrategyAiDraftRequest,
    StrategyAiDraftResponse,
    StrategyValidateRequest,
    StrategyValidateResponse,
)

custom_backtest_router = APIRouter(
    prefix="/api/v1/backtest",
    tags=["Backtest"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)


@custom_backtest_router.get("/indicators", response_model=IndicatorCatalogResponse)
async def list_backtest_indicators(request: Request) -> Any:
    """List supported indicators, oscillators, and SMC detectors for Visual Strategy Builder."""
    return {"indicators": CustomStrategyService.list_indicators()}


@custom_backtest_router.get("/strategies", response_model=CustomStrategiesListResponse)
async def list_custom_strategies(request: Request, active_only: bool = False) -> Any:
    """List persisted user custom strategies."""
    strategies = await CustomStrategyService.list_strategies(active_only=active_only)
    return {"strategies": strategies}


@custom_backtest_router.get("/strategies/{strategy_id}", response_model=CustomStrategyItem)
async def get_custom_strategy(strategy_id: str, request: Request) -> Any:
    """Fetch a single saved custom strategy."""
    item = await CustomStrategyService.get_strategy(strategy_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Custom strategy '{strategy_id}' not found")
    return item


@custom_backtest_router.post("/strategies", response_model=CustomStrategyMutationResponse)
@require_role(Role.OPERATOR)
async def create_custom_strategy(req: CustomStrategyUpsertRequest, request: Request) -> Any:
    """Create and validate a visual or sandboxed Python strategy."""
    created = await CustomStrategyService.create_strategy(req.model_dump())
    return {"status": "success", "strategy": created}


@custom_backtest_router.put("/strategies/{strategy_id}", response_model=CustomStrategyMutationResponse)
@require_role(Role.OPERATOR)
async def update_custom_strategy(strategy_id: str, req: CustomStrategyUpsertRequest, request: Request) -> Any:
    """Update and re-validate a custom strategy."""
    updated = await CustomStrategyService.update_strategy(strategy_id, req.model_dump())
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Custom strategy '{strategy_id}' not found")
    return {"status": "success", "strategy": updated}


@custom_backtest_router.delete("/strategies/{strategy_id}", response_model=CustomStrategyDeleteResponse)
@require_role(Role.OPERATOR)
async def delete_custom_strategy(strategy_id: str, request: Request) -> Any:
    """Delete a custom strategy."""
    deleted = await CustomStrategyService.delete_strategy(strategy_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Custom strategy '{strategy_id}' not found")
    return {"status": "deleted", "strategy_id": strategy_id}


@custom_backtest_router.post("/strategies/validate", response_model=StrategyValidateResponse)
async def validate_custom_strategy(req: StrategyValidateRequest, request: Request) -> Any:
    """Validate visual rules or custom Python AST against strict sandbox security policy."""
    ok, err, compiled = CustomStrategyService.validate_strategy_spec(
        mode=req.mode,
        visual_rules=req.visual_rules,
        python_code=req.python_code,
    )
    if req.strategy_id:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.service_market_store_port import ServiceBenchmarkStorePort

        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        await store.update_custom_strategy_validation(
            req.strategy_id,
            status="valid" if ok else "invalid",
            error=err,
            compiled_code=compiled,
        )
    return {"valid": ok, "error": err, "compiled_code": compiled}


@custom_backtest_router.post("/strategies/ai-draft", response_model=StrategyAiDraftResponse)
@require_role(Role.OPERATOR)
async def ai_draft_custom_strategy(req: StrategyAiDraftRequest, request: Request) -> Any:
    """Generate an AST-validated strategy draft via strategy_discovery or deterministic template."""
    return await CustomStrategyService.draft_with_ai(
        prompt=req.prompt,
        symbol=req.symbol,
        timeframe=req.timeframe,
        mode=req.mode,
    )


@custom_backtest_router.post("/strategies/{strategy_id}/export-python", response_model=StrategyValidateResponse)
@require_role(Role.OPERATOR)
async def export_visual_strategy_to_python(strategy_id: str, request: Request) -> Any:
    """Compile a saved visual strategy into editable sandboxed Python code."""
    item = await CustomStrategyService.get_strategy(strategy_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Custom strategy '{strategy_id}' not found")
    ok, err, compiled = CustomStrategyService.validate_strategy_spec(
        mode="visual",
        visual_rules=item.get("visual_rules") if isinstance(item.get("visual_rules"), dict) else None,
    )
    return {"valid": ok, "error": err, "compiled_code": compiled}


@custom_backtest_router.get("/runs/{run_id}/analytics", response_model=CustomBacktestAnalyticsResponse)
async def get_backtest_run_analytics(run_id: int, request: Request) -> Any:
    """Return institutional equity curve, Monte Carlo drawdown quantiles, CSCV PBO, and Quant Tearsheet."""
    analytics = await CustomStrategyService.get_run_analytics(run_id)
    if analytics is None:
        raise HTTPException(status_code=404, detail=f"Backtest run {run_id} not found")
    return analytics


__all__ = ["custom_backtest_router"]
