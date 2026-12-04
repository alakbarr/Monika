# ==============================================================================
# File: infrastructure/database/repositories/service_benchmark_store_repository.py
# ==============================================================================

"""Concrete SQLAlchemy implementation of `ServiceBenchmarkStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

from datetime import datetime, timezone
from contextlib import asynccontextmanager
import json
from typing import Any, AsyncIterator, Mapping, Optional, Sequence
import uuid

from sqlalchemy import desc, select

from monika.domain.ports.service_market_store_port import ServiceBenchmarkStorePort
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.domain_models.benchmark import BenchmarkResult, BenchmarkRun
from monika.infrastructure.database.domain_models.custom_strategies import CustomStrategy
from monika.infrastructure.database.models import BacktestRun, BacktestTrade
from monika.infrastructure.providers.runtime_model_registry import (
    CANDIDATE_MODELS,
    get_candidate_models,
    get_router_matrix,
    get_tier_models,
)


def _safe_json(raw: Optional[str], default: Any = None) -> Any:
    if raw is None:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default if default is not None else raw


def _to_float(val: object) -> float:
    return float(str(val))


def _serialize_custom_strategy(row: CustomStrategy) -> dict[str, object]:
    return {
        "id": row.id,
        "name": row.name,
        "description": row.description,
        "mode": row.mode,
        "symbol": row.symbol,
        "timeframe": row.timeframe,
        "visual_rules": _safe_json(row.visual_rules_json, None),
        "python_code": row.python_code,
        "compiled_code": row.compiled_code,
        "last_validation_status": row.last_validation_status,
        "last_validation_error": row.last_validation_error,
        "last_backtest_run_id": row.last_backtest_run_id,
        "created_by": row.created_by,
        "is_active": bool(row.is_active),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _snapshot_meta(snapshot: Optional[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(snapshot, dict):
        return {}
    return {
        "custom_strategy_id": snapshot.get("custom_strategy_id"),
        "custom_strategy_name": snapshot.get("custom_strategy_name"),
        "symbol": snapshot.get("symbol"),
        "timeframe": snapshot.get("timeframe"),
        "equity_curve": snapshot.get("equity_curve"),
        "monte_carlo": snapshot.get("monte_carlo"),
        "cscv_pbo": snapshot.get("cscv_pbo"),
        "tearsheet": snapshot.get("tearsheet"),
    }


@asynccontextmanager
async def _open_tx(tx_opener: Optional[object] = None) -> AsyncIterator[Any]:
    opener: Any = tx_opener if callable(tx_opener) else db_mod.get_session
    async with opener() as owned:
        yield owned


class SqlAlchemyServiceBenchmarkStoreRepository(ServiceBenchmarkStorePort):
    """Concrete SQLAlchemy store backing BacktestService and BenchmarkQueryService."""

    async def list_backtest_runs(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx_opener) as session:
            stmt = select(BacktestRun).order_by(desc(BacktestRun.created_at)).offset(offset).limit(limit)
            runs = (await session.execute(stmt)).scalars().all()
            return {
                "total": len(runs),
                "runs": [
                    {
                        "id": r.id,
                        "mode": r.mode,
                        "start_date": r.start_date.isoformat() if r.start_date else None,
                        "end_date": r.end_date.isoformat() if r.end_date else None,
                        "initial_equity": r.initial_equity,
                        "final_equity": r.final_equity,
                        "total_trades": r.total_trades,
                        "win_rate": r.win_rate,
                        "win_rate_pct": r.win_rate,
                        "profit_factor": r.profit_factor,
                        "sharpe_ratio": r.sharpe_ratio,
                        "max_drawdown_pct": r.max_drawdown_pct,
                        "created_at": r.created_at.isoformat() if r.created_at else None,
                        "custom_strategy_id": (r.settings_snapshot or {}).get("custom_strategy_id")
                        if isinstance(r.settings_snapshot, dict)
                        else None,
                        "custom_strategy_name": (r.settings_snapshot or {}).get("custom_strategy_name")
                        if isinstance(r.settings_snapshot, dict)
                        else None,
                        "symbol": (r.settings_snapshot or {}).get("symbol")
                        if isinstance(r.settings_snapshot, dict)
                        else None,
                        "timeframe": (r.settings_snapshot or {}).get("timeframe")
                        if isinstance(r.settings_snapshot, dict)
                        else None,
                    }
                    for r in runs
                ],
            }

    async def get_backtest_run_details(
        self,
        *,
        run_id: int,
        limit: Optional[int] = None,
        offset: int = 0,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            run = await session.get(BacktestRun, run_id)
            if not run:
                return None
            stmt = select(BacktestTrade).where(BacktestTrade.run_id == run_id).order_by(BacktestTrade.entry_time.asc())
            if offset:
                stmt = stmt.offset(offset)
            if limit is not None:
                stmt = stmt.limit(limit)
            trades = (await session.execute(stmt)).scalars().all()
            return {
                "run": {
                    "id": run.id,
                    "mode": run.mode,
                    "start_date": run.start_date.isoformat() if run.start_date else None,
                    "end_date": run.end_date.isoformat() if run.end_date else None,
                    "step_hours": run.step_hours,
                    "initial_equity": run.initial_equity,
                    "final_equity": run.final_equity,
                    "total_trades": run.total_trades,
                    "win_rate": run.win_rate,
                    "win_rate_pct": run.win_rate,
                    "profit_factor": run.profit_factor,
                    "sharpe_ratio": run.sharpe_ratio,
                    "max_drawdown_pct": run.max_drawdown_pct,
                    "created_at": run.created_at.isoformat() if run.created_at else None,
                    **_snapshot_meta(run.settings_snapshot),
                },
                "trades_count": len(trades),
                "total_trades": run.total_trades if run.total_trades is not None else len(trades),
                "offset": offset,
                "limit": limit,
                "trades": [
                    {
                        "id": t.id,
                        "symbol": t.symbol,
                        "direction": t.direction,
                        "entry_time": t.entry_time.isoformat() if t.entry_time else None,
                        "entry_price": t.entry_price,
                        "exit_time": t.exit_time.isoformat() if t.exit_time else None,
                        "exit_price": t.exit_price,
                        "exit_reason": t.exit_reason,
                        "pnl_pips": t.pnl_pips,
                        "pnl_pct": t.pnl_pct,
                        "executed_lots": t.executed_lots,
                        "confidence": t.confidence,
                        "rationale": t.rationale,
                        "source_strategy_id": getattr(t, "source_strategy_id", None),
                        "decision_source": getattr(t, "decision_source", None),
                    }
                    for t in trades
                ],
            }

    def get_runtime_model_registry_bundle(self) -> dict[str, object]:
        return {
            "CANDIDATE_MODELS": CANDIDATE_MODELS,
            "get_candidate_models": get_candidate_models,
            "get_router_matrix": get_router_matrix,
            "get_tier_models": get_tier_models,
        }

    def list_candidate_models_and_router_matrix(
        self, settings: Mapping[str, object]
    ) -> tuple[list[str], dict[str, list[str]]]:
        cfg = dict(settings)
        return (list(get_candidate_models(cfg)), dict(get_router_matrix(cfg)))

    def get_tier_models(self, tier: str, settings: Mapping[str, object]) -> list[str]:
        return list(get_tier_models(tier, dict(settings)))

    async def list_benchmark_runs(
        self,
        *,
        limit: int = 20,
        offset: int = 0,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx_opener) as session:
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

    async def get_benchmark_run_detail_rows(
        self,
        *,
        run_id: int,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            run = await session.get(BenchmarkRun, run_id)
            if not run:
                return None
            stmt = (
                select(BenchmarkResult)
                .where(BenchmarkResult.run_id == run_id)
                .order_by(BenchmarkResult.task_id.asc(), BenchmarkResult.model_name.asc())
            )
            items = (await session.execute(stmt)).scalars().all()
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

    async def compare_benchmark_task(
        self,
        *,
        task_id: str,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        from monika.core.config.role_profiles import LEGACY_ROLE_ALIASES, resolve_canonical_task_role

        canonical_task_id = resolve_canonical_task_role(task_id, warn=False)
        matching_ids = {task_id, canonical_task_id}
        for legacy_k, target_v in LEGACY_ROLE_ALIASES.items():
            if target_v == canonical_task_id:
                matching_ids.add(legacy_k)

        async with _open_tx(tx_opener) as session:
            stmt = (
                select(BenchmarkResult)
                .where(BenchmarkResult.task_id.in_(sorted(matching_ids)))
                .order_by(desc(BenchmarkResult.overall_score), BenchmarkResult.latency_s.asc())
                .limit(limit)
            )
            items = (await session.execute(stmt)).scalars().all()
            comparisons = [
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
                for item in items
            ]
            return {
                "task_id": task_id,
                "total_evaluations": len(comparisons),
                "comparisons": comparisons,
            }

    async def get_benchmark_quadrant(
        self,
        *,
        run_id: int,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx_opener) as session:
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

    async def get_benchmark_leaderboard(
        self,
        *,
        run_id: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        async with _open_tx(tx_opener) as session:
            eff_run_id = run_id
            if eff_run_id:
                stmt = select(BenchmarkResult).where(BenchmarkResult.run_id == eff_run_id)
            else:
                latest_run = (
                    await session.execute(select(BenchmarkRun).order_by(desc(BenchmarkRun.started_at)).limit(1))
                ).scalar_one_or_none()
                if not latest_run:
                    return {"leaderboard": [], "message": "No benchmark runs found."}
                eff_run_id = latest_run.id
                stmt = select(BenchmarkResult).where(BenchmarkResult.run_id == eff_run_id)

            rows = (await session.execute(stmt)).scalars().all()
            model_stats: dict[str, dict[str, Any]] = {}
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
            return {"run_id": eff_run_id, "leaderboard": leaderboard}

    async def list_custom_strategies(
        self,
        *,
        active_only: bool = False,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            stmt = select(CustomStrategy).order_by(desc(CustomStrategy.updated_at))
            if active_only:
                stmt = stmt.where(CustomStrategy.is_active.is_(True))
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_custom_strategy(r) for r in rows]

    async def get_custom_strategy(
        self,
        strategy_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            row = await session.get(CustomStrategy, strategy_id)
            return _serialize_custom_strategy(row) if row else None

    async def create_custom_strategy(
        self,
        payload: Mapping[str, object],
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        now = datetime.now(timezone.utc)
        strategy_id = str(payload.get("id") or f"strat_{uuid.uuid4().hex[:12]}")
        visual_rules = payload.get("visual_rules")
        visual_json = json.dumps(visual_rules) if visual_rules is not None else None
        last_bt_raw = payload.get("last_backtest_run_id")
        async with _open_tx(tx_opener) as session:
            row = CustomStrategy(
                id=strategy_id,
                name=str(payload["name"]),
                description=str(payload["description"]) if payload.get("description") is not None else None,
                mode=str(payload.get("mode") or "visual"),
                symbol=str(payload.get("symbol") or "XAUUSD"),
                timeframe=str(payload.get("timeframe") or "H1"),
                visual_rules_json=visual_json,
                python_code=str(payload["python_code"]) if payload.get("python_code") is not None else None,
                compiled_code=str(payload["compiled_code"]) if payload.get("compiled_code") is not None else None,
                last_validation_status=str(payload.get("last_validation_status") or "unvalidated"),
                last_validation_error=str(payload["last_validation_error"])
                if payload.get("last_validation_error") is not None
                else None,
                last_backtest_run_id=last_bt_raw if isinstance(last_bt_raw, int) else None,
                created_by=str(payload.get("created_by") or "user"),
                is_active=bool(payload.get("is_active", True)),
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _serialize_custom_strategy(row)

    async def update_custom_strategy(
        self,
        strategy_id: str,
        payload: Mapping[str, object],
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            row = await session.get(CustomStrategy, strategy_id)
            if row is None:
                return None
            if "name" in payload and payload["name"] is not None:
                row.name = str(payload["name"])
            if "description" in payload:
                row.description = str(payload["description"]) if payload["description"] is not None else None
            if "mode" in payload and payload["mode"] is not None:
                row.mode = str(payload["mode"])
            if "symbol" in payload and payload["symbol"] is not None:
                row.symbol = str(payload["symbol"])
            if "timeframe" in payload and payload["timeframe"] is not None:
                row.timeframe = str(payload["timeframe"])
            if "visual_rules" in payload:
                vr = payload["visual_rules"]
                row.visual_rules_json = json.dumps(vr) if vr is not None else None
            if "python_code" in payload:
                row.python_code = str(payload["python_code"]) if payload["python_code"] is not None else None
            if "compiled_code" in payload:
                row.compiled_code = str(payload["compiled_code"]) if payload["compiled_code"] is not None else None
            if "last_validation_status" in payload and payload["last_validation_status"] is not None:
                row.last_validation_status = str(payload["last_validation_status"])
            if "last_validation_error" in payload:
                row.last_validation_error = (
                    str(payload["last_validation_error"]) if payload["last_validation_error"] is not None else None
                )
            if "is_active" in payload and payload["is_active"] is not None:
                row.is_active = bool(payload["is_active"])
            row.updated_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(row)
            return _serialize_custom_strategy(row)

    async def delete_custom_strategy(
        self,
        strategy_id: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> bool:
        async with _open_tx(tx_opener) as session:
            row = await session.get(CustomStrategy, strategy_id)
            if row is None:
                return False
            await session.delete(row)
            await session.commit()
            return True

    async def update_custom_strategy_validation(
        self,
        strategy_id: str,
        *,
        status: str,
        error: Optional[str] = None,
        compiled_code: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            row = await session.get(CustomStrategy, strategy_id)
            if row is None:
                return None
            row.last_validation_status = status
            row.last_validation_error = error
            if compiled_code is not None:
                row.compiled_code = compiled_code
            row.updated_at = datetime.now(timezone.utc)
            await session.commit()
            await session.refresh(row)
            return _serialize_custom_strategy(row)

    async def save_custom_backtest_result(
        self,
        *,
        strategy_id: str,
        start_date: datetime,
        end_date: datetime,
        step_hours: int,
        initial_equity: float,
        final_equity: float,
        total_trades: int,
        win_rate: float,
        profit_factor: float,
        sharpe_ratio: float,
        max_drawdown_pct: float,
        settings_snapshot: Mapping[str, object],
        trades: Sequence[Mapping[str, object]],
        tx_opener: Optional[object] = None,
    ) -> int:
        async with _open_tx(tx_opener) as session:
            orm_run = BacktestRun(
                mode="custom",
                start_date=start_date,
                end_date=end_date,
                step_hours=step_hours,
                initial_equity=initial_equity,
                final_equity=final_equity,
                total_trades=total_trades,
                win_rate=win_rate,
                profit_factor=profit_factor,
                sharpe_ratio=sharpe_ratio,
                max_drawdown_pct=max_drawdown_pct,
                settings_snapshot=dict(settings_snapshot),
            )
            session.add(orm_run)
            await session.flush()
            run_id = int(orm_run.id)

            for item in trades:
                session.add(
                    BacktestTrade(
                        run_id=run_id,
                        symbol=str(item["symbol"]),
                        direction=str(item["direction"]),
                        entry_time=item["entry_time"],
                        entry_price=_to_float(item["entry_price"]),
                        stop_loss=_to_float(item["stop_loss"]),
                        take_profit=_to_float(item["take_profit"]),
                        confidence=_to_float(item["confidence"]) if item.get("confidence") is not None else None,
                        confluence_score=int(str(item["confluence_score"]))
                        if item.get("confluence_score") is not None
                        else None,
                        rationale=str(item["rationale"]) if item.get("rationale") is not None else None,
                        exit_time=item.get("exit_time"),
                        exit_price=_to_float(item["exit_price"]) if item.get("exit_price") is not None else None,
                        exit_reason=str(item["exit_reason"]) if item.get("exit_reason") is not None else None,
                        pnl_pips=_to_float(item["pnl_pips"]) if item.get("pnl_pips") is not None else None,
                        pnl_pct=_to_float(item["pnl_pct"]) if item.get("pnl_pct") is not None else None,
                        executed_lots=_to_float(item["executed_lots"])
                        if item.get("executed_lots") is not None
                        else None,
                        model_used=str(item["model_used"]) if item.get("model_used") is not None else None,
                        source_strategy_id=strategy_id,
                        decision_source=str(item.get("decision_source") or "custom_strategy_lab"),
                    )
                )

            strat = await session.get(CustomStrategy, strategy_id)
            if strat is not None:
                strat.last_backtest_run_id = run_id
                strat.updated_at = datetime.now(timezone.utc)

            await session.commit()
            return run_id


__all__ = ["SqlAlchemyServiceBenchmarkStoreRepository"]
