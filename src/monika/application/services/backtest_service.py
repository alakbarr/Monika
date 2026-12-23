# ==============================================================================
# File: application/services/backtest_service.py
# ==============================================================================

"""Application facade for Backtest management, historical queries, and execution."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Callable, Dict, Optional

from monika.core.container import resolve_port
from monika.domain.ports.service_market_store_port import ServiceBenchmarkStorePort

logger = logging.getLogger("TradingAgent.Application.BacktestService")


class BacktestService:
    """Encapsulates BacktestRun/BacktestTrade queries and background engine runs."""

    @staticmethod
    async def list_runs(
        *,
        limit: int = 20,
        offset: int = 0,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        return dict(await store.list_backtest_runs(limit=limit, offset=offset, tx_opener=session_getter))

    @staticmethod
    async def get_run_details(
        *,
        run_id: int,
        limit: Optional[int] = None,
        offset: int = 0,
        session_getter: Optional[Callable[[], Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        store = resolve_port("service_benchmark_store", ServiceBenchmarkStorePort)
        res = await store.get_backtest_run_details(
            run_id=run_id,
            limit=limit,
            offset=offset,
            tx_opener=session_getter,
        )
        return dict(res) if res is not None else None

    @staticmethod
    async def execute_backtest(
        *,
        days: int,
        mode: str,
        initial_equity: float,
        step_hours: int,
        strategy_profile: Optional[str] = None,
        decision_mode: Optional[str] = None,
        custom_strategy_id: Optional[str] = None,
        symbol: Optional[str] = None,
        timeframe: Optional[str] = None,
    ) -> Optional[int]:
        if custom_strategy_id:
            from monika.application.backtest.custom_strategy_backtester import CustomStrategyBacktestRunner

            return await CustomStrategyBacktestRunner.run(
                strategy_id=custom_strategy_id,
                days=days,
                initial_equity=initial_equity,
                symbol_override=symbol,
                timeframe_override=timeframe,
            )

        from monika.application.backtest.point_in_time_engine import BacktestMode, PointInTimeBacktestEngine
        from monika.core.config.settings import load_all_config
        from monika.core.config.strategy_profiles import DecisionMode, StrategyProfileService

        settings = load_all_config()
        if strategy_profile:
            from monika.core.config._profile_mode_preserve import (
                normalize_decision_mode,
                record_previous_decision_mode,
                resolve_preserved_decision_mode,
            )

            dm_override: Optional[DecisionMode] = resolve_preserved_decision_mode(
                settings,
                explicit_mode=decision_mode,
            )
            patch = StrategyProfileService.build_settings_patch(
                strategy_profile,
                decision_mode_override=dm_override,
            )
            record_previous_decision_mode(
                settings,
                patch["trading"],
                new_mode=normalize_decision_mode(patch["trading"].get("decision_mode")),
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
