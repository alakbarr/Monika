# ==============================================================================
# File: application/services/backtest_service.py
# ==============================================================================

"""Application facade for Backtest management, historical queries, and execution."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Callable, Dict, Optional

from sqlalchemy import desc, select

logger = logging.getLogger("TradingAgent.Application.BacktestService")


def _default_session_getter() -> Any:
    from monika.infrastructure.database.db import get_session

    return get_session


class BacktestService:
    """Encapsulates BacktestRun/BacktestTrade queries and background engine runs."""

    @staticmethod
    async def list_runs(
        *,
        limit: int = 20,
        offset: int = 0,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.models import BacktestRun

        getter = session_getter or _default_session_getter()
        async with getter() as session:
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
                    }
                    for r in runs
                ],
            }

    @staticmethod
    async def get_run_details(
        *,
        run_id: int,
        limit: Optional[int] = None,
        offset: int = 0,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        from monika.infrastructure.database.models import BacktestRun, BacktestTrade

        getter = session_getter or _default_session_getter()
        async with getter() as session:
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

    @staticmethod
    async def execute_backtest(
        *,
        days: int,
        mode: str,
        initial_equity: float,
        step_hours: int,
        strategy_profile: Optional[str] = None,
        decision_mode: Optional[str] = None,
    ) -> Optional[int]:
        from monika.application.backtest.point_in_time_engine import BacktestMode, PointInTimeBacktestEngine
        from monika.core.config.settings import load_all_config
        from monika.core.config.strategy_profiles import DecisionMode, StrategyProfileService

        settings = load_all_config()
        if strategy_profile:
            dm_override: Optional[DecisionMode] = None
            if decision_mode in ("quant_profile", "hybrid", "ai_only"):
                dm_override = (
                    "quant_profile"
                    if decision_mode == "quant_profile"
                    else ("hybrid" if decision_mode == "hybrid" else "ai_only")
                )
            patch = StrategyProfileService.build_settings_patch(
                strategy_profile,
                decision_mode_override=dm_override,
            )
            settings.setdefault("trading", {}).update(patch["trading"])
        end_date = datetime.now(timezone.utc)
        start_date = end_date - timedelta(days=days)
        engine_mode: BacktestMode = (
            "full"
            if mode == "full"
            else "langgraph_parity"
            if mode == "langgraph_parity"
            else "graph"
            if mode == "graph"
            else "replay"
        )
        engine = PointInTimeBacktestEngine(
            start_date=start_date,
            end_date=end_date,
            settings=settings,
            mode=engine_mode,
            step_hours=step_hours,
            initial_equity=initial_equity,
        )
        await engine.run()
        return getattr(engine.run_record, "id", None) if engine.run_record else None
