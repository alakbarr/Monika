# ==============================================================================
# File: application/services/benchmark_query_service.py
# ==============================================================================

"""Application facade for LLM Benchmark suite queries, model matrices, and runs."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from typing import Any, Callable, Dict, List, Optional
import uuid

from sqlalchemy import desc, select

from monika.application.benchmark.report import build_report
from monika.application.benchmark.runner import run_benchmark
from monika.application.benchmark.task_specs import TASKS
from monika.core.config.settings import load_all_config
from monika.core.streaming.live_event_hub import broadcast_live_event

logger = logging.getLogger("TradingAgent.Application.BenchmarkQueryService")


def _safe_json(raw: Optional[str], default: Any = None) -> Any:
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default if default is not None else raw


def _default_session_getter() -> Any:
    from monika.infrastructure.database.db import get_session

    return get_session


class BenchmarkQueryService:
    """Consolidates Benchmark DB queries, model registry lookups, and async execution."""

    @staticmethod
    def list_tasks() -> Dict[str, Any]:
        task_list = [
            {
                "id": spec.task_id,
                "category": spec.category,
                "mode": spec.mode,
                "is_system_one": spec.mode == "system_one",
            }
            for spec in TASKS.values()
        ]
        return {
            "total": len(task_list),
            "tasks": task_list,
            "categories": sorted({t["category"] for t in task_list}),
        }

    @staticmethod
    def list_models() -> Dict[str, Any]:
        from monika.infrastructure.providers.runtime_model_registry import (
            get_candidate_models,
            get_router_matrix,
        )

        settings = load_all_config()
        bench_cfg = settings.get("benchmark", {})
        return {
            "candidates": get_candidate_models(settings),
            "tiers": bench_cfg.get("tiers", {}),
            "router_matrix": get_router_matrix(settings),
            "defaults": {
                "judge_model": bench_cfg.get("default_judge_model", "claude-sonnet-5"),
                "reference_model": bench_cfg.get("default_reference_model", "claude-sonnet-5"),
                "default_symbol": bench_cfg.get("default_symbol", "EURUSD"),
                "use_fixtures": bench_cfg.get("use_fixtures", False),
            },
        }

    @staticmethod
    def get_candidate_models_and_tiers() -> Dict[str, Any]:
        from monika.infrastructure.providers.runtime_model_registry import (
            CANDIDATE_MODELS,
            get_candidate_models,
            get_router_matrix,
            get_tier_models,
        )

        return {
            "CANDIDATE_MODELS": CANDIDATE_MODELS,
            "get_candidate_models": get_candidate_models,
            "get_router_matrix": get_router_matrix,
            "get_tier_models": get_tier_models,
        }

    @staticmethod
    async def list_runs(
        *,
        limit: int = 20,
        offset: int = 0,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.domain_models.benchmark import BenchmarkRun

        getter = session_getter or _default_session_getter()
        async with getter() as session:
            stmt = select(BenchmarkRun).order_by(desc(BenchmarkRun.started_at)).offset(offset).limit(limit)
            runs = (await session.execute(stmt)).scalars().all()
            results = []
            for r in runs:
                tasks = _safe_json(r.tasks_json, [])
                models = _safe_json(r.models_json, [])
                results.append(
                    {
                        "id": r.id,
                        "started_at": r.started_at.isoformat() if r.started_at else None,
                        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                        "judge_model": r.judge_model,
                        "reference_model": r.reference_model,
                        "tasks_count": len(tasks) if isinstance(tasks, list) else 0,
                        "models_count": len(models) if isinstance(models, list) else 0,
                        "is_running": r.finished_at is None,
                    }
                )
            return {"total": len(results), "runs": results}

    @staticmethod
    async def get_run_detail(
        *,
        run_id: int,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        from monika.infrastructure.database.domain_models.benchmark import BenchmarkResult, BenchmarkRun

        getter = session_getter or _default_session_getter()
        async with getter() as session:
            run = await session.get(BenchmarkRun, run_id)
            if not run:
                return None

            stmt = (
                select(BenchmarkResult)
                .where(BenchmarkResult.run_id == run_id)
                .order_by(BenchmarkResult.task_id.asc(), BenchmarkResult.model_name.asc())
            )
            items = (await session.execute(stmt)).scalars().all()
            report_md = await build_report(run_id)
            return {
                "run": {
                    "id": run.id,
                    "started_at": run.started_at.isoformat() if run.started_at else None,
                    "finished_at": run.finished_at.isoformat() if run.finished_at else None,
                    "judge_model": run.judge_model,
                    "reference_model": run.reference_model,
                    "tasks": _safe_json(run.tasks_json, []),
                    "models": _safe_json(run.models_json, []),
                },
                "total_results": len(items),
                "report_markdown": report_md,
                "results": [
                    {
                        "id": item.id,
                        "task_id": item.task_id,
                        "category": item.category,
                        "model_name": item.model_name,
                        "provider": item.provider,
                        "provider_route": getattr(item, "provider_route", "direct") or "direct",
                        "context_key": item.context_key,
                        "cost_usd": item.cost_usd,
                        "cost_usd_no_cache": getattr(item, "cost_usd_no_cache", item.cost_usd)
                        if getattr(item, "cost_usd_no_cache", None) is not None
                        else item.cost_usd,
                        "cost_usd_with_cache": getattr(item, "cost_usd_with_cache", item.cost_usd)
                        if getattr(item, "cost_usd_with_cache", None) is not None
                        else item.cost_usd,
                        "cached_tokens": getattr(item, "cached_tokens", 0) or 0,
                        "thinking_tokens": getattr(item, "thinking_tokens", 0) or 0,
                        "latency_s": item.latency_s,
                        "input_tokens": item.input_tokens,
                        "output_tokens": item.output_tokens,
                        "schema_valid": item.schema_valid,
                        "deterministic_score": item.deterministic_score,
                        "judge_overall": item.judge_overall,
                        "overall_score": item.overall_score,
                        "judge_scores": _safe_json(item.judge_scores_json, {}),
                        "error": item.error,
                    }
                    for item in items
                ],
            }

    @staticmethod
    async def compare_task(
        *,
        task_id: str,
        limit: int = 50,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.domain_models.benchmark import BenchmarkResult

        getter = session_getter or _default_session_getter()
        async with getter() as session:
            stmt = (
                select(BenchmarkResult)
                .where(BenchmarkResult.task_id == task_id)
                .order_by(desc(BenchmarkResult.overall_score), BenchmarkResult.latency_s.asc())
                .limit(limit)
            )
            items = (await session.execute(stmt)).scalars().all()
            comparisons = []
            for item in items:
                comparisons.append(
                    {
                        "id": item.id,
                        "run_id": item.run_id,
                        "task_id": item.task_id,
                        "category": item.category,
                        "model_name": item.model_name,
                        "provider": item.provider,
                        "provider_route": getattr(item, "provider_route", "direct") or "direct",
                        "score": round(item.overall_score, 3) if item.overall_score is not None else None,
                        "deterministic_score": item.deterministic_score,
                        "judge_overall": item.judge_overall,
                        "latency_s": item.latency_s or 0.0,
                        "cost_usd": item.cost_usd or 0.0,
                        "cost_usd_no_cache": getattr(item, "cost_usd_no_cache", item.cost_usd)
                        if getattr(item, "cost_usd_no_cache", None) is not None
                        else (item.cost_usd or 0.0),
                        "cost_usd_with_cache": getattr(item, "cost_usd_with_cache", item.cost_usd)
                        if getattr(item, "cost_usd_with_cache", None) is not None
                        else (item.cost_usd or 0.0),
                        "input_tokens": item.input_tokens or 0,
                        "output_tokens": item.output_tokens or 0,
                        "cached_tokens": getattr(item, "cached_tokens", 0) or 0,
                        "thinking_tokens": getattr(item, "thinking_tokens", 0) or 0,
                        "schema_valid": item.schema_valid,
                        "error": item.error,
                        "created_at": item.created_at.isoformat() if item.created_at else None,
                    }
                )
            return {
                "task_id": task_id,
                "total_evaluations": len(comparisons),
                "comparisons": comparisons,
            }

    @staticmethod
    async def get_quadrant(
        *,
        run_id: int,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.domain_models.benchmark import BenchmarkResult

        getter = session_getter or _default_session_getter()
        async with getter() as session:
            stmt = select(BenchmarkResult).where(BenchmarkResult.run_id == run_id)
            items = (await session.execute(stmt)).scalars().all()
            points = [
                {
                    "model_name": item.model_name,
                    "task_id": item.task_id,
                    "category": item.category,
                    "cost_usd": item.cost_usd or 0.0,
                    "latency_s": item.latency_s or 0.0,
                    "overall_score": item.overall_score or 0.0,
                    "total_tokens": (item.input_tokens or 0) + (item.output_tokens or 0),
                    "is_error": bool(item.error),
                }
                for item in items
                if not (item.error and not item.overall_score)
            ]
            return {"run_id": run_id, "points": points}

    @staticmethod
    async def get_leaderboard(
        *,
        run_id: Optional[int] = None,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.domain_models.benchmark import BenchmarkResult, BenchmarkRun

        getter = session_getter or _default_session_getter()
        async with getter() as session:
            if run_id:
                stmt = select(BenchmarkResult).where(BenchmarkResult.run_id == run_id)
            else:
                latest_run = (
                    await session.execute(select(BenchmarkRun).order_by(desc(BenchmarkRun.started_at)).limit(1))
                ).scalar_one_or_none()
                if not latest_run:
                    return {"leaderboard": [], "message": "No benchmark runs found."}
                run_id = latest_run.id
                stmt = select(BenchmarkResult).where(BenchmarkResult.run_id == run_id)

            rows = (await session.execute(stmt)).scalars().all()
            model_stats: Dict[str, Dict[str, Any]] = {}
            for r in rows:
                m = r.model_name
                if m not in model_stats:
                    model_stats[m] = {
                        "model_name": m,
                        "total_tasks": 0,
                        "passed_tasks": 0,
                        "total_score": 0.0,
                        "total_cost": 0.0,
                        "total_latency": 0.0,
                        "total_tokens": 0,
                        "errors": 0,
                    }
                st = model_stats[m]
                st["total_tasks"] += 1
                st["total_cost"] += r.cost_usd or 0.0
                st["total_latency"] += r.latency_s or 0.0
                st["total_tokens"] += (r.input_tokens or 0) + (r.output_tokens or 0)
                if r.error:
                    st["errors"] += 1
                else:
                    score = r.overall_score if r.overall_score is not None else 0.0
                    st["total_score"] += score
                    if score >= 0.70:
                        st["passed_tasks"] += 1

            leaderboard = []
            for m, st in model_stats.items():
                cnt = max(st["total_tasks"], 1)
                avg_score = st["total_score"] / cnt
                avg_latency = st["total_latency"] / cnt
                avg_cost = st["total_cost"] / cnt
                pass_rate = (st["passed_tasks"] / cnt) * 100.0
                cost_penalty = min(avg_cost * 100.0, 0.5)
                latency_penalty = min(avg_latency / 20.0, 0.5)
                composite_rank = max(0.0, avg_score - cost_penalty - latency_penalty)
                leaderboard.append(
                    {
                        "model_name": m,
                        "avg_score": round(avg_score, 3),
                        "pass_rate_pct": round(pass_rate, 1),
                        "avg_latency_s": round(avg_latency, 2),
                        "avg_cost_usd": round(avg_cost, 5),
                        "total_tokens": st["total_tokens"],
                        "total_tasks": st["total_tasks"],
                        "errors": st["errors"],
                        "composite_rank": round(composite_rank, 3),
                    }
                )
            leaderboard.sort(key=lambda x: x["composite_rank"], reverse=True)
            return {"run_id": run_id, "leaderboard": leaderboard}

    @staticmethod
    def prepare_run_params(
        *,
        tasks: Optional[List[str]],
        task_id: Optional[str],
        models: Optional[List[str]],
        provider_route: Optional[str],
        tier: Optional[str],
        compare_routers: Optional[bool],
        judge_model: Optional[str],
        reference_model: Optional[str],
        use_fixtures: Optional[bool],
    ) -> Dict[str, Any]:
        from monika.infrastructure.providers.runtime_model_registry import (
            get_candidate_models,
            get_router_matrix,
            get_tier_models,
        )

        settings = load_all_config()
        bench_cfg = settings.get("benchmark", {})
        eff_tasks = list(tasks) if tasks else ([task_id] if task_id else [])
        eff_models = list(models) if models else []

        if provider_route and provider_route != "direct" and eff_models:
            eff_models = [f"{provider_route}:{m}" if ":" not in m else m for m in eff_models]

        if compare_routers:
            router_mat = get_router_matrix(settings)
            flat: List[str] = []
            for group in router_mat.values():
                flat.extend(group)
            eff_models = list(dict.fromkeys(flat))
        elif tier:
            tier_cfg = bench_cfg.get("tiers", {}).get(tier, {})
            if not eff_models:
                eff_models = get_tier_models(tier, settings)
            if not eff_tasks and isinstance(tier_cfg, dict) and tier_cfg.get("target_tasks"):
                eff_tasks = list(tier_cfg["target_tasks"])

        if not eff_models:
            eff_models = get_candidate_models(settings)
        if not eff_tasks:
            eff_tasks = list(TASKS.keys())

        return {
            "tasks": eff_tasks,
            "models": eff_models,
            "judge_model": judge_model or bench_cfg.get("default_judge_model", "claude-sonnet-5"),
            "reference_model": reference_model or bench_cfg.get("default_reference_model", "claude-sonnet-5"),
            "use_fixtures": use_fixtures if use_fixtures is not None else bench_cfg.get("use_fixtures", False),
        }

    @staticmethod
    async def execute_benchmark(
        *,
        task_ids: List[str],
        model_names: List[str],
        symbols: Optional[List[str]],
        judge_model: str,
        reference_model: str,
        concurrency: int,
        judge_models: Optional[List[str]],
        use_fixtures: bool,
    ) -> None:
        try:
            await broadcast_live_event(
                "benchmark_started",
                {
                    "tasks_count": len(task_ids),
                    "models_count": len(model_names),
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
            run_id = await run_benchmark(
                task_ids=task_ids,
                model_names=model_names,
                symbols=symbols,
                judge_model=judge_model,
                reference_model=reference_model,
                concurrency=concurrency,
                judge_models=judge_models,
                use_fixtures=use_fixtures,
            )
            await broadcast_live_event(
                "benchmark_completed",
                {"run_id": run_id, "timestamp": datetime.now(timezone.utc).isoformat()},
            )
        except Exception as e:
            err_id = uuid.uuid4().hex[:8]
            logger.error("Background benchmark run failed [ErrorID: %s]: %s", err_id, e, exc_info=True)
            await broadcast_live_event(
                "benchmark_failed",
                {
                    "error": f"Benchmark execution failed (error_id={err_id})",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                },
            )
