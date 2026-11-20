# ==============================================================================
# File: execution/service/risk_evaluator.py
# ==============================================================================

import asyncio
import json
import logging
import math
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
import monika.infrastructure.database.db as _db_mod
from monika.domain.risk.position_sizing import PositionSizer, SizingResult
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter, MT5LiveAdapter
from monika.infrastructure.brokers.mt5_client import MT5Client
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    Order,
    OrderEvent,
    OrderLog,
    OrderStatus,
    PaperTradeRecord,
    Position,
    RiskState,
    SystemConfig,
)
from monika.infrastructure.database.safe_ops import safe_commit
from monika.infrastructure.notifications.telegram_notifier import AgentNotifier


def get_session():
    import sys

    es = sys.modules.get("monika.application.execution.execution_service")
    fn = getattr(es, "get_session", None) if es else None
    if fn is not None:
        return fn()
    from monika.infrastructure.database.db import get_session as _real_get_session

    return _real_get_session()


def transactional_advisory_lock(*args, **kwargs):
    import sys

    es = sys.modules.get("monika.application.execution.execution_service")
    fn = getattr(es, "transactional_advisory_lock", None) if es else None
    if fn is not None:
        return fn(*args, **kwargs)
    from monika.infrastructure.database.db import transactional_advisory_lock as _real_lock

    return _real_lock(*args, **kwargs)


from monika.application.execution.service.base import _ExecutionServiceMixinBase

logger = logging.getLogger("TradingAgent.ExecutionService.RiskEvaluator")


class RiskEvaluatorMixin(_ExecutionServiceMixinBase):
    """Mixin untuk evaluasi risiko, perhitungan equity/margin, dan kuota open positions."""

    async def _count_open_positions(
        self, session, symbol: Optional[str] = None, is_paper: Optional[bool] = None
    ) -> int:
        """Count currently open positions in database (isolated by is_paper when known)."""
        from sqlalchemy import func, select

        from monika.infrastructure.database.models import Position

        try:
            stmt = select(func.count(Position.id)).where(Position.status == "open")
            eff_is_paper = is_paper if is_paper is not None else getattr(self, "dry_run", None)
            if eff_is_paper is not None:
                stmt = stmt.where(Position.is_paper == bool(eff_is_paper))
            if symbol:
                stmt = stmt.where(Position.symbol == symbol)
            result = await session.execute(stmt)
            count = (
                result.scalar_one_or_none()
                if hasattr(result, "scalar_one_or_none")
                else getattr(result, "scalar", lambda: 0)()
            )
            if asyncio.iscoroutine(count):
                count = await count
            return int(count or 0)
        except Exception as e:
            logger.error(f"Count open positions error (fail-closed): {e}")
            raise

    async def _get_dynamic_risk_percent(self, session: AsyncSession, symbol: str, base_risk_pct: float) -> float:
        """
        Sesuaikan persentase risiko secara dinamis berdasarkan performa terakhir simbol.
        Menggunakan kriteria half-Kelly sebagai batas atas.
        """
        try:
            risk_cfg = self.settings.get("trading", {}).get("risk", {})
            if not risk_cfg.get("dynamic_risk_scaling", False):
                return base_risk_pct

            from monika.application.analytics.paper_tracker import PaperTracker

            tracker = PaperTracker(self.settings)
            stats = await tracker.get_statistics(session)

            by_symbol = stats.get("by_symbol", {})
            min_pct = risk_cfg.get("dynamic_risk_min_pct", 0.5)
            max_pct = risk_cfg.get("dynamic_risk_max_pct", 2.0)
            min_trades = risk_cfg.get("dynamic_risk_lookback_trades", 10)

            sym_stats = by_symbol.get(symbol, {})
            trades = sym_stats.get("trades", 0)

            if trades < min_trades:
                return base_risk_pct

            win_rate = sym_stats.get("win_rate", 50) / 100
            realized_payoff = sym_stats.get("payoff_ratio")
            if realized_payoff and realized_payoff > 0:
                rr_ratio = float(realized_payoff)
            else:
                rr_ratio = float(risk_cfg.get("min_rr_ratio", 1.5))
            kelly = win_rate - (1 - win_rate) / rr_ratio

            if kelly <= 0:
                logger.warning(
                    f"[Negative Expectancy] Dynamic risk scaling for {symbol} returned 0.0% "
                    f"due to non-positive Kelly Criterion (WR={win_rate:.0%}, RR={rr_ratio}, Kelly={kelly:.2f})"
                )
                return 0.0

            half_kelly_pct = kelly * 50
            scaled = max(min_pct, min(max_pct, half_kelly_pct))

            if abs(scaled - base_risk_pct) > 0.2:
                logger.info(
                    f"Dynamic risk scaling for {symbol}: "
                    f"{base_risk_pct}% → {scaled:.2f}% "
                    f"(WR={win_rate:.0%}, Kelly={kelly:.2f}, trades={trades})"
                )

            return round(scaled, 2)
        except Exception as e:
            risk_cfg = self.settings.get("trading", {}).get("risk", {}) if isinstance(self.settings, dict) else {}
            min_pct = float(risk_cfg.get("dynamic_risk_min_pct", 0.5))
            safe_pct = min(float(base_risk_pct), min_pct)
            logger.error("Dynamic risk scaling failed (failing closed to %s%%): %s", safe_pct, e)
            return safe_pct

    async def _get_current_price(self, symbol: str, direction: str = "buy") -> tuple[float, bool, float]:
        """
        Get current ask (for buy) or bid (for sell) from MT5.
        Returns (price, is_stale, age_seconds).
        is_stale=True means the price came from DB fallback and may be outdated.
        """
        try:
            if hasattr(self, "broker_adapter") and self.broker_adapter is not None:
                tick = await self.broker_adapter.get_tick(symbol)
            else:
                tick = await self.mt5.get_current_price(symbol)
            if tick:
                dir_clean = (direction or "").lower().strip()
                price = tick["ask"] if dir_clean == "buy" else tick["bid"]

                now = clock.now()
                fetched_at = tick.get("fetched_at")
                if fetched_at is not None and not clock.is_simulated():
                    age_seconds = abs(time.time() - fetched_at)
                    if age_seconds > 120:
                        return price, True, age_seconds
                    return price, False, 0.0

                tick_time = tick.get("time")
                if tick_time:
                    if tick_time.tzinfo is None:
                        tick_time = tick_time.replace(tzinfo=timezone.utc)
                    age_seconds = abs((now - tick_time).total_seconds())
                    if age_seconds > 120:
                        return price, True, age_seconds

                return price, False, 0.0
        except Exception as e:
            logger.warning(f"Cannot get live price for {symbol}: {e}")

        # In live trading, never fall back to stale DB close (fail closed AGENTS.md §1)
        if not getattr(self, "dry_run", True):
            logger.error(
                f"[RiskEvaluator] Rejecting live price estimate for {symbol}: broker tick unavailable (fail-closed)"
            )
            return 0.0, True, float("inf")

        # Fallback for paper/simulation: use last known close from DB
        async with get_session() as session:
            from monika.infrastructure.database.models import PriceOHLCV

            bar = (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == symbol)
                    .where(PriceOHLCV.timeframe == "M15")
                    .where(PriceOHLCV.timestamp <= clock.now())
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if bar:
                now = clock.now()
                bar_ts = bar.timestamp
                if bar_ts.tzinfo is None:
                    bar_ts = bar_ts.replace(tzinfo=timezone.utc)
                age_seconds = abs((now - bar_ts).total_seconds())
                return bar.close, True, age_seconds

        return 0.0, True, float("inf")

    async def _get_equity(self) -> Optional[float]:
        """Get current account equity from broker adapter or MT5."""
        try:
            if hasattr(self, "broker_adapter") and self.broker_adapter is not None:
                info = await self.broker_adapter.get_account_info()
            else:
                info = await self.mt5.get_account_info()
            if asyncio.iscoroutine(info):
                info = await info
            if info and isinstance(info, dict):
                eq = info.get("equity")
                if asyncio.iscoroutine(eq):
                    eq = await eq
                try:
                    return float(eq) if eq is not None else None
                except TypeError, ValueError:
                    return None
        except Exception as e:
            logger.warning(f"Cannot get account equity: {e}")
        return None
