"""SQLAlchemy implementation of BenchmarkRepositoryPort."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.domain.ports.benchmark_repository import BenchmarkRepositoryPort
from monika.infrastructure.database.domain_models.benchmark import BenchmarkResult, BenchmarkRun


def _run_to_dict(run: BenchmarkRun) -> Dict[str, Any]:
    return {
        "id": run.id,
        "started_at": run.started_at,
        "finished_at": run.finished_at,
        "judge_model": run.judge_model,
        "reference_model": run.reference_model,
        "tasks_json": run.tasks_json,
        "models_json": run.models_json,
    }


def _result_to_dict(res: BenchmarkResult) -> Dict[str, Any]:
    return {
        "id": res.id,
        "run_id": res.run_id,
        "task_id": res.task_id,
        "task_role": getattr(res, "task_role", None),
        "model_name": res.model_name,
        "provider_route": getattr(res, "provider_route", None),
        "raw_output": getattr(res, "raw_output", None),
        "overall_score": getattr(res, "overall_score", None),
        "deterministic_score": getattr(res, "deterministic_score", None),
        "schema_valid": getattr(res, "schema_valid", None),
        "passed": getattr(res, "passed", None),
        "latency_ms": getattr(res, "latency_ms", None),
        "latency_s": getattr(res, "latency_s", None),
        "input_tokens": getattr(res, "input_tokens", None),
        "output_tokens": getattr(res, "output_tokens", None),
        "cached_tokens": getattr(res, "cached_tokens", None),
        "thinking_tokens": getattr(res, "thinking_tokens", None),
        "cost_usd": getattr(res, "cost_usd", None),
        "cost_usd_no_cache": getattr(res, "cost_usd_no_cache", None),
        "cost_usd_with_cache": getattr(res, "cost_usd_with_cache", None),
        "error": getattr(res, "error", None),
    }


class SqlAlchemyBenchmarkRepository(BenchmarkRepositoryPort):
    """Concrete SQLAlchemy repository for LLM benchmark runs and results."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_benchmark_run(self, payload: Dict[str, Any]) -> str:
        run = BenchmarkRun(
            judge_model=str(payload.get("judge_model", "")),
            reference_model=str(payload.get("reference_model", "")),
            tasks_json=payload.get("tasks_json"),
            models_json=payload.get("models_json"),
        )
        self._session.add(run)
        await self._session.flush()
        return str(run.id)

    async def update_benchmark_run(self, run_id: str, updates: Dict[str, Any]) -> None:
        run = (
            await self._session.execute(select(BenchmarkRun).where(BenchmarkRun.id == int(run_id)))
        ).scalar_one_or_none()
        if run is None:
            return
        for key, value in updates.items():
            if hasattr(run, key):
                setattr(run, key, value)
        await self._session.flush()

    async def get_benchmark_run(self, run_id: str, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        stmt = select(BenchmarkRun).where(BenchmarkRun.id == int(run_id))
        if as_of is not None:
            stmt = stmt.where(BenchmarkRun.started_at <= as_of)
        run = (await self._session.execute(stmt)).scalar_one_or_none()
        return _run_to_dict(run) if run is not None else None

    async def list_benchmark_runs(self, limit: int = 20, as_of: Optional[datetime] = None) -> List[Dict[str, Any]]:
        stmt = select(BenchmarkRun)
        if as_of is not None:
            stmt = stmt.where(BenchmarkRun.started_at <= as_of)
        rows = (await self._session.execute(stmt.order_by(desc(BenchmarkRun.started_at)).limit(limit))).scalars().all()
        return [_run_to_dict(r) for r in rows]

    async def save_benchmark_result(self, payload: Dict[str, Any]) -> None:
        allowed = {c.name for c in BenchmarkResult.__table__.columns if c.name != "id"}
        filtered = {k: v for k, v in payload.items() if k in allowed}
        row = BenchmarkResult(**filtered)
        self._session.add(row)
        await self._session.flush()

    async def get_benchmark_results(self, run_id: str, as_of: Optional[datetime] = None) -> List[Dict[str, Any]]:
        stmt = select(BenchmarkResult).where(BenchmarkResult.run_id == int(run_id))
        rows = (await self._session.execute(stmt)).scalars().all()
        return [_result_to_dict(r) for r in rows]
