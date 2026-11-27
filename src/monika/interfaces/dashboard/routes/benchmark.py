# ==============================================================================
# File: logging_observability/dashboard/routes/benchmark.py
# Description: REST API endpoints for LLM Benchmark suite management & analytics
# ==============================================================================

import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from monika.application.services.benchmark_query_service import BenchmarkQueryService
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.schemas import (
    BenchmarkCompareResponse,
    BenchmarkLeaderboardResponse,
    BenchmarkModelsResponse,
    BenchmarkQuadrantResponse,
    BenchmarkRunDetailResponse,
    BenchmarkRunsResponse,
    BenchmarkTasksResponse,
    BenchmarkTriggerResponse,
)

logger = logging.getLogger("TradingAgent.Dashboard.Benchmark")

benchmark_router = APIRouter(
    prefix="/api/v1/benchmark",
    tags=["Benchmark"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)


class BenchmarkRunRequest(BaseModel):
    tasks: Optional[List[str]] = Field(default=None, description="Subset task IDs to evaluate")
    task_id: Optional[str] = Field(default=None, description="Single task role ID to evaluate")
    models: Optional[List[str]] = Field(default=None, description="Subset model names/IDs to evaluate")
    provider_route: Optional[str] = Field(
        default=None, description="Provider router/prefix: direct, openrouter, 9router, groq, gemini, etc."
    )
    tier: Optional[str] = Field(
        default=None,
        description="Tier filter: small_free_local, decision_model, cheap_efficient, cheap_smart, high_intelligence",
    )
    symbols: Optional[List[str]] = Field(default=None, description="Asset symbols for per-asset analysis")
    judge_model: Optional[str] = Field(default=None, description="Judge model name")
    judge_models: Optional[List[str]] = Field(default=None, description="Judge ensemble model names")
    reference_model: Optional[str] = Field(default=None, description="Upstream reference model")
    concurrency: Optional[int] = Field(default=4, ge=1, le=16, description="Async job concurrency")
    use_fixtures: Optional[bool] = Field(default=False, description="Use synthetic September 2026 market fixtures")
    compare_routers: Optional[bool] = Field(
        default=False, description="Test router matrix (direct vs OpenRouter vs 9router)"
    )


@benchmark_router.get("/tasks", response_model=BenchmarkTasksResponse)
@require_role(Role.VIEWER)
async def list_benchmark_tasks(request: Request):
    """List all available benchmark evaluation tasks."""
    return BenchmarkQueryService.list_tasks()


@benchmark_router.get("/models", response_model=BenchmarkModelsResponse)
@require_role(Role.VIEWER)
async def list_benchmark_models(request: Request):
    """List model registry candidates, tiers, and router matrices."""
    return BenchmarkQueryService.list_models()


@benchmark_router.get("/runs", response_model=BenchmarkRunsResponse)
@require_role(Role.VIEWER)
async def list_benchmark_runs(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
):
    """List past benchmark runs."""
    try:
        eff_limit = limit if isinstance(limit, int) else getattr(limit, "default", 20)
        eff_offset = offset if isinstance(offset, int) else getattr(offset, "default", 0)
        if not isinstance(eff_limit, int):
            eff_limit = 20
        if not isinstance(eff_offset, int):
            eff_offset = 0
        return await BenchmarkQueryService.list_runs(limit=eff_limit, offset=eff_offset)
    except Exception as e:
        logger.warning(f"Error querying benchmark runs (table may not exist yet): {e}")
        return {"total": 0, "runs": []}


@benchmark_router.get("/runs/{run_id}", response_model=BenchmarkRunDetailResponse)
@require_role(Role.VIEWER)
async def get_benchmark_run_detail(
    run_id: int,
    request: Request,
):
    """Get full details and individual results for a benchmark run."""
    detail = await BenchmarkQueryService.get_run_detail(run_id=run_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"Benchmark run {run_id} not found")
    return detail


@benchmark_router.get("/compare", response_model=BenchmarkCompareResponse)
@require_role(Role.VIEWER)
async def compare_task_benchmarks(
    request: Request,
    task_id: str = Query(..., description="Target task role ID to compare"),
    limit: int = Query(default=50, ge=1, le=200),
):
    """Compare all models evaluated on a specific task_role across benchmark runs."""
    try:
        eff_limit = limit if isinstance(limit, int) else getattr(limit, "default", 50)
        if not isinstance(eff_limit, int):
            eff_limit = 50
        return await BenchmarkQueryService.compare_task(task_id=task_id, limit=eff_limit)
    except Exception as e:
        logger.warning(f"Error comparing task benchmarks: {e}")
        return {"task_id": task_id, "total_evaluations": 0, "comparisons": []}


@benchmark_router.get("/quadrant/{run_id}", response_model=BenchmarkQuadrantResponse)
@require_role(Role.VIEWER)
async def get_benchmark_quadrant_chart_data(
    run_id: int,
    request: Request,
):
    """Get quadrant matrix data (Cost / Latency vs Quality Score) for bubble chart visualization."""
    return await BenchmarkQueryService.get_quadrant(run_id=run_id)


@benchmark_router.get("/leaderboard", response_model=BenchmarkLeaderboardResponse)
@require_role(Role.VIEWER)
async def get_benchmark_leaderboard(
    request: Request,
    run_id: Optional[int] = Query(None, description="Specific run ID (defaults to latest run)"),
):
    """Aggregate leaderboard metrics per model for a benchmark run."""
    try:
        return await BenchmarkQueryService.get_leaderboard(run_id=run_id)
    except Exception as e:
        logger.warning(f"Error querying benchmark leaderboard (table may not exist yet): {e}")
        return {"run_id": None, "leaderboard": []}


async def _execute_background_benchmark(
    task_ids: List[str],
    model_names: List[str],
    symbols: Optional[List[str]],
    judge_model: str,
    reference_model: str,
    concurrency: int,
    judge_models: Optional[List[str]],
    use_fixtures: bool,
) -> None:
    """Run benchmark asynchronously in background task and broadcast updates."""
    await BenchmarkQueryService.execute_benchmark(
        task_ids=task_ids,
        model_names=model_names,
        symbols=symbols,
        judge_model=judge_model,
        reference_model=reference_model,
        concurrency=concurrency,
        judge_models=judge_models,
        use_fixtures=use_fixtures,
    )


@benchmark_router.post("/run", response_model=BenchmarkTriggerResponse)
@require_role(Role.OPERATOR)
async def trigger_benchmark_run(
    req: BenchmarkRunRequest,
    background_tasks: BackgroundTasks,
    request: Request,
):
    """Trigger a new asynchronous benchmark execution."""
    params = BenchmarkQueryService.prepare_run_params(
        tasks=req.tasks,
        task_id=req.task_id,
        models=req.models,
        provider_route=req.provider_route,
        tier=req.tier,
        compare_routers=req.compare_routers,
        judge_model=req.judge_model,
        reference_model=req.reference_model,
        use_fixtures=req.use_fixtures,
    )
    background_tasks.add_task(
        _execute_background_benchmark,
        task_ids=params["tasks"],
        model_names=params["models"],
        symbols=req.symbols,
        judge_model=params["judge_model"],
        reference_model=params["reference_model"],
        concurrency=req.concurrency or 4,
        judge_models=req.judge_models,
        use_fixtures=params["use_fixtures"],
    )

    return {
        "status": "queued",
        "message": (
            f"Benchmark queued: {len(params['tasks'])} tasks evaluated against {len(params['models'])} models."
        ),
        "tasks_count": len(params["tasks"]),
        "models_count": len(params["models"]),
        "tier": req.tier or "Custom",
        "use_fixtures": params["use_fixtures"],
    }
