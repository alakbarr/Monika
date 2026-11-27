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

from monika.application.bootstrap import resolve_port
from monika.core.config.settings import load_all_config
from monika.core.streaming.live_event_hub import broadcast_live_event
from monika.domain.ports.service_market_store_port import ServiceBenchmarkStorePort

logger = logging.getLogger("TradingAgent.Application.BenchmarkQueryService")

build_report: Any = None
run_benchmark: Any = None


def _get_build_report() -> Any:
    if build_report is not None:
        return build_report
    from monika.application.benchmark.report import build_report as _impl

    return _impl


def _get_run_benchmark() -> Any:
    if run_benchmark is not None:
        return run_benchmark
    from monika.application.benchmark.runner import run_benchmark as _impl

    return _impl


def _safe_json(raw: Optional[str], default: Any = None) -> Any:
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default if default is not None else raw


class BenchmarkQueryService:
    """Consolidates Benchmark DB queries, model registry lookups, and async execution."""

    @staticmethod
    def list_tasks() -> Dict[str, Any]:
        from monika.application.benchmark.task_specs import TASKS

        task_list = [
            {
                "id": spec.task_id,
                "category": spec.category,
                "mode": spec.mode,
                "is_decision_model": spec.mode == "decision_model",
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
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        settings = load_all_config()
        bench_cfg = settings.get("benchmark", {})
        candidates, router_matrix = store.list_candidate_models_and_router_matrix(settings)
        return {
            "candidates": candidates,
            "tiers": bench_cfg.get("tiers", {}),
            "router_matrix": router_matrix,
            "defaults": {
                "judge_model": bench_cfg.get("default_judge_model", "claude-sonnet-5"),
                "reference_model": bench_cfg.get("default_reference_model", "claude-sonnet-5"),
                "default_symbol": bench_cfg.get("default_symbol", "EURUSD"),
                "use_fixtures": bench_cfg.get("use_fixtures", False),
            },
        }

    @staticmethod
    def get_candidate_models_and_tiers() -> Dict[str, Any]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        return dict(store.get_runtime_model_registry_bundle())

    @staticmethod
    async def list_runs(
        *,
        limit: int = 20,
        offset: int = 0,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        return dict(await store.list_benchmark_runs(limit=limit, offset=offset, tx_opener=session_getter))

    @staticmethod
    async def get_run_detail(
        *,
        run_id: int,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        detail = await store.get_benchmark_run_detail_rows(run_id=run_id, tx_opener=session_getter)
        if detail is None:
            return None
        report_md = await _get_build_report()(run_id)
        return {
            **dict(detail),
            "report_markdown": report_md,
        }

    @staticmethod
    async def compare_task(
        *,
        task_id: str,
        limit: int = 50,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        return dict(await store.compare_benchmark_task(task_id=task_id, limit=limit, tx_opener=session_getter))

    @staticmethod
    async def get_quadrant(
        *,
        run_id: int,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        return dict(await store.get_benchmark_quadrant(run_id=run_id, tx_opener=session_getter))

    @staticmethod
    async def get_leaderboard(
        *,
        run_id: Optional[int] = None,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        return dict(await store.get_benchmark_leaderboard(run_id=run_id, tx_opener=session_getter))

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
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        settings = load_all_config()
        bench_cfg = settings.get("benchmark", {})
        candidates, router_mat = store.list_candidate_models_and_router_matrix(settings)
        eff_tasks = list(tasks) if tasks else ([task_id] if task_id else [])
        eff_models = list(models) if models else []

        if provider_route and provider_route != "direct" and eff_models:
            eff_models = [f"{provider_route}:{m}" if ":" not in m else m for m in eff_models]

        if compare_routers:
            flat: List[str] = []
            for group in router_mat.values():
                flat.extend(group)
            eff_models = list(dict.fromkeys(flat))
        elif tier:
            from monika.core.config.role_profiles import (
                resolve_benchmark_tier_name,
                resolve_canonical_task_role,
            )

            canonical_tier = resolve_benchmark_tier_name(tier) or tier
            tiers_dict = bench_cfg.get("tiers", {})
            tier_cfg = tiers_dict.get(canonical_tier) or tiers_dict.get(tier) or {}
            if not eff_models:
                eff_models = store.get_tier_models(tier, settings)
            if not eff_tasks and isinstance(tier_cfg, dict) and tier_cfg.get("target_tasks"):
                eff_tasks = [resolve_canonical_task_role(t, warn=False) for t in tier_cfg["target_tasks"]]

        if not eff_models:
            eff_models = candidates
        if not eff_tasks:
            from monika.application.benchmark.task_specs import TASKS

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
            run_id = await _get_run_benchmark()(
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
