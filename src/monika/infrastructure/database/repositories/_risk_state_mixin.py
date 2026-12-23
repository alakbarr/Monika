"""Daily RiskState, pause/kill config, and drawdown snapshot mixin for SqlAlchemyRiskRepository."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT
from monika.domain.market.session_info import get_trading_day_start
from monika.infrastructure.database.models import (
    EquityDrawdownSnapshot,
    Order,
    PaperTradeRecord,
    Position,
    SystemConfig,
    TradeOutcome,
    UserPreference,
)
from monika.infrastructure.database.repositories import _risk_trade_queries
from monika.infrastructure.database.repositories._paper_graduation_predicates import track_predicate
from monika.infrastructure.database.repositories._risk_base import (
    _RiskRepositoryBase,
)


class _RiskStateComponent(_RiskRepositoryBase):
    async def get_account_equity_and_balance(
        self,
        is_paper: bool = False,
        session: Optional[Any] = None,
    ) -> Tuple[float, float]:
        """Return (equity, balance) in USD."""
        return await self._run_read(session, lambda s: self._query_account_equity_and_balance(s, is_paper))

    async def _query_account_equity_and_balance(
        self,
        session: AsyncSession,
        is_paper: bool,
    ) -> Tuple[float, float]:
        if is_paper:
            from decimal import Decimal

            from monika.core.config.trading_mode import resolve_trading_mode
            from monika.core.risk.paper_equity import compute_compounded_paper_equity

            paper_initial = Decimal(str(resolve_trading_mode(getattr(self, "settings", None)).initial_balance))
            stmt = (
                select(PaperTradeRecord.pnl_pct)
                .where(PaperTradeRecord.status == "closed")
                .order_by(PaperTradeRecord.closed_at.asc(), PaperTradeRecord.id.asc())
            )
            res = await session.execute(stmt)
            pnl_pcts = list(res.scalars().all())
            balance = float(compute_compounded_paper_equity(paper_initial, pnl_pcts))
            return balance, balance

        stmt = select(EquityDrawdownSnapshot).order_by(desc(EquityDrawdownSnapshot.timestamp)).limit(1)
        res = await session.execute(stmt)
        acc = res.scalar_one_or_none()
        if acc:
            return float(acc.equity or 0.0), float(acc.balance or 0.0)

        return 0.0, 0.0

    async def get_daily_new_entry_heat_pct(
        self,
        is_paper: bool,
        today_start: datetime,
        session: Optional[Any] = None,
        track: Optional[str] = None,
    ) -> Optional[float]:
        """Return correlated total new-entry risk % opened since `today_start` (optionally one track), or None."""
        from monika.infrastructure.database.repositories._risk_daily_heat_query import (
            query_daily_new_entry_heat_pct,
        )

        return await self._run_read(
            session,
            lambda s: query_daily_new_entry_heat_pct(self, s, is_paper=is_paper, today_start=today_start, track=track),
        )

    async def get_daily_trades_count(
        self,
        symbol: Optional[str] = None,
        is_paper: bool = False,
        session: Optional[Any] = None,
        as_of: Optional[datetime] = None,
    ) -> int:
        """Return count of filled/executed trades within the current NY trading day."""
        return await self._run_read(
            session,
            lambda s: self._query_daily_trades_count(s, symbol, is_paper, as_of=as_of),
        )

    async def _query_daily_trades_count(
        self,
        session: AsyncSession,
        symbol: Optional[str],
        is_paper: bool,
        as_of: Optional[datetime] = None,
    ) -> int:
        now = as_of or clock.now()
        today_start = get_trading_day_start(self.settings, now)
        today_end = today_start + timedelta(days=1)

        if is_paper:
            stmt = (
                select(func.count(PaperTradeRecord.id))
                .where(PaperTradeRecord.opened_at >= today_start)
                .where(PaperTradeRecord.opened_at < today_end)
                .where(PaperTradeRecord.is_pending_fill.is_(False))
            )
            if symbol:
                stmt = stmt.where(PaperTradeRecord.symbol == symbol.upper().strip())
        else:
            stmt = (
                select(func.count(Order.id))
                .where(Order.created_at >= today_start)
                .where(Order.created_at < today_end)
                .where(Order.is_paper.is_(False))
            )
            if symbol:
                stmt = stmt.where(Order.symbol == symbol.upper().strip())

        res = await session.execute(stmt)
        return int(res.scalar() or 0)

    async def count_daily_positions_and_paper_trades(
        self,
        today_start: datetime,
        today_end: datetime,
        session: Optional[Any] = None,
        track: Optional[str] = None,
    ) -> Tuple[int, int]:
        """Return (live_positions_today, filled_paper_trades_today) for trading day window (optionally one track)."""
        return await self._run_read(
            session,
            lambda s: self._query_daily_positions_and_paper(s, today_start, today_end, track=track),
        )

    async def _query_daily_positions_and_paper(
        self,
        session: AsyncSession,
        today_start: datetime,
        today_end: datetime,
        track: Optional[str] = None,
    ) -> Tuple[int, int]:
        pos_track = (track_predicate(track, Position.source_strategy_id, Position.decision_source),) if track else ()
        paper_track = (
            (track_predicate(track, PaperTradeRecord.source_strategy_id, PaperTradeRecord.decision_source),)
            if track
            else ()
        )
        live_today = (
            await session.execute(
                select(func.count(Position.id))
                .where(Position.opened_at >= today_start)
                .where(Position.opened_at < today_end)
                .where(Position.is_paper.is_(False))
                .where(*pos_track)
            )
        ).scalar_one_or_none() or 0
        paper_today = (
            await session.execute(
                select(func.count(PaperTradeRecord.id))
                .where(PaperTradeRecord.opened_at >= today_start)
                .where(PaperTradeRecord.opened_at < today_end)
                .where(PaperTradeRecord.is_pending_fill.is_(False))
                .where(*paper_track)
            )
        ).scalar_one_or_none() or 0
        return int(live_today), int(paper_today)

    async def get_recent_drawdown(
        self,
        is_paper: bool = False,
        session: Optional[Any] = None,
    ) -> float:
        """Calculate intraday drawdown percentage relative to peak equity."""
        equity, balance = await self.get_account_equity_and_balance(is_paper=is_paper, session=session)
        if balance <= 0.0:
            return 0.0
        if equity >= balance:
            return 0.0
        return (balance - equity) / balance

    async def get_system_config_value(
        self,
        key: str,
        default: Any = None,
        session: Optional[Any] = None,
    ) -> Any:
        """Retrieve configuration parameter from SystemConfig."""
        return await self._run_read(session, lambda s: self._query_sys_config(s, key, default))

    async def _query_sys_config(self, session: AsyncSession, key: str, default: Any) -> Any:
        stmt = select(SystemConfig).where(SystemConfig.key == key)
        res = await session.execute(stmt)
        cfg = res.scalar_one_or_none()
        if cfg and cfg.value is not None:
            return cfg.value
        return default

    async def get_user_preference(
        self,
        key: str,
        default: Any = None,
        session: Optional[Any] = None,
    ) -> Any:
        """Retrieve user preference from UserPreference table."""
        return await self._run_read(session, lambda s: self._query_user_preference(s, key, default))

    async def _query_user_preference(self, session: AsyncSession, key: str, default: Any) -> Any:
        stmt = select(UserPreference).where(UserPreference.key == key)
        res = await session.execute(stmt)
        pref = res.scalar_one_or_none()
        if pref and pref.value_json is not None:
            return pref.value_json
        return default

    async def list_user_preferences_by_prefix(
        self, prefix: str, *, user_id: str = "default", tx: Any = None
    ) -> list[dict[str, Any]]:
        """List active user preferences whose key starts with prefix."""
        return await self._run_read(tx, lambda s: self._query_user_preferences_by_prefix(s, prefix, user_id))

    async def _query_user_preferences_by_prefix(
        self, session: AsyncSession, prefix: str, user_id: str
    ) -> list[dict[str, Any]]:
        stmt = select(UserPreference).where(
            UserPreference.user_id == user_id,
            UserPreference.key.startswith(prefix),
            UserPreference.is_active.is_(True),
        )
        res = await session.execute(stmt)
        return [{"key": row.key, "value": row.value_json} for row in res.scalars().all()]

    async def get_loss_streak(
        self,
        is_paper: bool = False,
        session: Optional[Any] = None,
        as_of: Optional[datetime] = None,
        symbol: Optional[str] = None,
        source_strategy_id: Optional[str] = None,
    ) -> int:
        """Calculate consecutive realized loss streak respecting as_of, symbol, and strategy slot."""
        return await self._run_read(
            session,
            lambda s: self._query_loss_streak(
                s,
                is_paper=is_paper,
                as_of=as_of,
                symbol=symbol,
                source_strategy_id=source_strategy_id,
            ),
        )

    async def _query_loss_streak(
        self,
        session: AsyncSession,
        is_paper: bool,
        as_of: Optional[datetime] = None,
        symbol: Optional[str] = None,
        source_strategy_id: Optional[str] = None,
    ) -> int:
        if is_paper:
            stmt = select(PaperTradeRecord.pnl_pct, PaperTradeRecord.exit_reason).where(
                PaperTradeRecord.status == "closed"
            )
            if symbol:
                stmt = stmt.where(PaperTradeRecord.symbol == symbol.upper().strip())
            if as_of is not None:
                stmt = stmt.where(PaperTradeRecord.closed_at <= as_of)
            if source_strategy_id and hasattr(PaperTradeRecord, "source_strategy_id"):
                if source_strategy_id == AI_DISCRETIONARY_SLOT:
                    stmt = stmt.where(
                        or_(
                            PaperTradeRecord.source_strategy_id == AI_DISCRETIONARY_SLOT,
                            PaperTradeRecord.source_strategy_id.is_(None),
                        )
                    )
                else:
                    stmt = stmt.where(PaperTradeRecord.source_strategy_id == source_strategy_id)
            stmt = stmt.order_by(desc(PaperTradeRecord.closed_at)).limit(20)
            rows = (await session.execute(stmt)).all()
            streak = 0
            for pnl, exit_reason in rows:
                if (pnl is not None and float(pnl) < 0.0) or exit_reason == "sl_hit":
                    streak += 1
                else:
                    break
            return streak

        stmt = select(TradeOutcome.pnl_usd, TradeOutcome.exit_reason)
        if symbol:
            stmt = stmt.where(TradeOutcome.symbol == symbol.upper().strip())
        if as_of is not None:
            stmt = stmt.where(TradeOutcome.closed_at <= as_of)
        if source_strategy_id and hasattr(TradeOutcome, "source_strategy_id"):
            stmt = stmt.where(TradeOutcome.source_strategy_id == source_strategy_id)
        stmt = stmt.order_by(desc(TradeOutcome.closed_at)).limit(20)
        rows = (await session.execute(stmt)).all()
        streak = 0
        for pnl, exit_reason in rows:
            if (pnl is not None and float(pnl) < 0.0) or exit_reason == "sl_hit":
                streak += 1
            else:
                break
        return streak

    async def count_recent_closed_losses(
        self,
        symbol: str,
        cutoff: datetime,
        max_consecutive: int,
        source_strategy_id: Optional[str] = None,
        as_of: Optional[datetime] = None,
        session: Optional[Any] = None,
    ) -> int:
        """Count leading consecutive realized losses or sl_hit outcomes since cutoff."""
        return await self._run_read(
            session,
            lambda s: self._query_recent_closed_losses(
                s,
                symbol=symbol,
                cutoff=cutoff,
                max_consecutive=max_consecutive,
                source_strategy_id=source_strategy_id,
                as_of=as_of,
            ),
        )

    async def _query_recent_closed_losses(
        self,
        session: AsyncSession,
        symbol: str,
        cutoff: datetime,
        max_consecutive: int,
        source_strategy_id: Optional[str] = None,
        as_of: Optional[datetime] = None,
    ) -> int:
        stmt = (
            select(PaperTradeRecord)
            .where(PaperTradeRecord.symbol == symbol)
            .where(PaperTradeRecord.status == "closed")
            .where(PaperTradeRecord.closed_at >= cutoff)
        )
        if as_of is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at <= as_of)
        if source_strategy_id and hasattr(PaperTradeRecord, "source_strategy_id"):
            if source_strategy_id == AI_DISCRETIONARY_SLOT:
                stmt = stmt.where(
                    or_(
                        PaperTradeRecord.source_strategy_id == AI_DISCRETIONARY_SLOT,
                        PaperTradeRecord.source_strategy_id.is_(None),
                    )
                )
            else:
                stmt = stmt.where(PaperTradeRecord.source_strategy_id == source_strategy_id)
        recent = (
            (await session.execute(stmt.order_by(PaperTradeRecord.closed_at.desc()).limit(max_consecutive + 1)))
            .scalars()
            .all()
        )
        consecutive = 0
        for trade in recent:
            if (trade.pnl_pct is not None and trade.pnl_pct < 0) or trade.exit_reason == "sl_hit":
                consecutive += 1
            else:
                break
        return consecutive

    async def get_latest_risk_state(
        self,
        session: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        return await _risk_trade_queries.get_latest_risk_state(self, session)

    async def _query_risk_state(self, session: AsyncSession) -> Optional[Dict[str, Any]]:
        return await _risk_trade_queries._query_risk_state(self, session)

    async def record_risk_state(
        self,
        payload: Dict[str, Any],
        session: Optional[Any] = None,
    ) -> None:
        return await _risk_trade_queries.record_risk_state(self, payload, session)

    async def _insert_or_update_risk_state(
        self,
        session: AsyncSession,
        payload: Dict[str, Any],
    ) -> None:
        return await _risk_trade_queries._insert_or_update_risk_state(self, session, payload)

    async def set_system_config_value(
        self,
        key: str,
        value: Any,
        session: Optional[Any] = None,
    ) -> None:
        return await _risk_trade_queries.set_system_config_value(self, key, value, session)

    async def _set_sys_config(self, session: AsyncSession, key: str, value: Any) -> None:
        return await _risk_trade_queries._set_sys_config(self, session, key, value)

    async def get_pause_and_kill_status(
        self,
        today_start: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        return await _risk_trade_queries.get_pause_and_kill_status(self, today_start, session)

    async def _query_pause_and_kill_status(self, session: AsyncSession, today_start: datetime) -> Dict[str, Any]:
        return await _risk_trade_queries._query_pause_and_kill_status(self, session, today_start)

    async def record_auto_unpause(
        self,
        risk_state_id: Optional[int] = None,
        clear_manual_pause_cfg: bool = False,
        clear_trading_paused_cfg: bool = False,
        session: Optional[Any] = None,
    ) -> None:
        return await _risk_trade_queries.record_auto_unpause(
            self, risk_state_id, clear_manual_pause_cfg, clear_trading_paused_cfg, session
        )

    async def _write_auto_unpause(
        self,
        session: AsyncSession,
        risk_state_id: Optional[int],
        clear_manual_pause_cfg: bool,
        clear_trading_paused_cfg: bool,
    ) -> None:
        return await _risk_trade_queries._write_auto_unpause(
            self, session, risk_state_id, clear_manual_pause_cfg, clear_trading_paused_cfg
        )

    async def set_trading_paused(
        self,
        paused: bool,
        reason: Optional[str] = None,
        duration_hours: Optional[float] = None,
        today_start: Optional[datetime] = None,
        clear_keys: tuple[str, ...] = (),
        session: Optional[Any] = None,
    ) -> None:
        return await _risk_trade_queries.set_trading_paused(
            self, paused, reason, duration_hours, today_start, clear_keys, session
        )

    async def _write_trading_paused(
        self,
        session: AsyncSession,
        paused: bool,
        reason: Optional[str],
        duration_hours: Optional[float],
        today_start: Optional[datetime],
        clear_keys: tuple[str, ...],
    ) -> None:
        return await _risk_trade_queries._write_trading_paused(
            self, session, paused, reason, duration_hours, today_start, clear_keys
        )

    async def get_paper_drawdown_snapshot(
        self,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        return await _risk_trade_queries.get_paper_drawdown_snapshot(self, week_start, today_start, now, session)

    async def _query_paper_drawdown_snapshot(
        self,
        session: AsyncSession,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
    ) -> Dict[str, Any]:
        return await _risk_trade_queries._query_paper_drawdown_snapshot(self, session, week_start, today_start, now)

    async def get_live_drawdown_snapshot(
        self,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        return await _risk_trade_queries.get_live_drawdown_snapshot(self, week_start, today_start, now, session)

    async def _query_live_drawdown_snapshot(
        self,
        session: AsyncSession,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
    ) -> Dict[str, Any]:
        return await _risk_trade_queries._query_live_drawdown_snapshot(self, session, week_start, today_start, now)

    async def get_risk_gate_read_snapshot(
        self,
        today_start: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        return await _risk_trade_queries.get_risk_gate_read_snapshot(self, today_start, session)

    async def _query_risk_gate_read_snapshot(self, session: AsyncSession, today_start: datetime) -> Dict[str, Any]:
        return await _risk_trade_queries._query_risk_gate_read_snapshot(self, session, today_start)

    async def record_risk_verdict_log(
        self,
        order_log_payload: Dict[str, Any],
        session: Optional[Any] = None,
    ) -> None:
        return await _risk_trade_queries.record_risk_verdict_log(self, order_log_payload, session)

    async def _write_risk_verdict_log(self, session: AsyncSession, payload: Dict[str, Any]) -> None:
        return await _risk_trade_queries._write_risk_verdict_log(self, session, payload)

    async def apply_risk_state_pnl_delta(
        self,
        pnl_delta: float,
        equity: Optional[float],
        max_daily_drawdown_pct: float,
        today_start: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        return await _risk_trade_queries.apply_risk_state_pnl_delta(
            self, pnl_delta, equity, max_daily_drawdown_pct, today_start, session
        )

    async def _write_risk_state_pnl_delta(
        self,
        session: AsyncSession,
        pnl_delta: float,
        equity: Optional[float],
        max_daily_drawdown_pct: float,
        today_start: datetime,
    ) -> Dict[str, Any]:
        return await _risk_trade_queries._write_risk_state_pnl_delta(
            self, session, pnl_delta, equity, max_daily_drawdown_pct, today_start
        )

    async def get_and_clear_risk_override(
        self,
        session: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        return await _risk_trade_queries.get_and_clear_risk_override(self, session)

    async def _write_consume_risk_override(self, session: AsyncSession) -> Optional[Dict[str, Any]]:
        return await _risk_trade_queries._write_consume_risk_override(self, session)


_RiskStateMixin = _RiskStateComponent
