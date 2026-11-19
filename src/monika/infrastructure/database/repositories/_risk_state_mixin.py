"""Daily RiskState, pause/kill config, and drawdown snapshot mixin for SqlAlchemyRiskRepository."""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.core.risk.quant_scorecard import AI_DISCRETIONARY_SLOT
from monika.domain.market.session_info import get_trading_day_start
from monika.infrastructure.database.models import (
    AssetAnalysis,
    EquityDrawdownSnapshot,
    Order,
    OrderLog,
    PaperTradeRecord,
    Position,
    PriceOHLCV,
    RiskState,
    SystemConfig,
    TradeOutcome,
    UserPreference,
)
from monika.infrastructure.database.repositories._risk_base import (
    _RiskRepositoryBase,
)


class _RiskStateMixin(_RiskRepositoryBase):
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
            trading_cfg = self.settings.get("trading", {}) if isinstance(self.settings, dict) else {}
            paper_cfg = (
                trading_cfg.get("paper_trading", {})
                or (self.settings.get("paper_trading", {}) if isinstance(self.settings, dict) else {})
                or {}
            )
            paper_initial = float(paper_cfg.get("initial_balance", 10000.0))
            stmt = select(func.sum(PaperTradeRecord.pnl_pct)).where(PaperTradeRecord.status == "closed")
            res = await session.execute(stmt)
            total_pnl_pct = float(res.scalar() or 0.0)
            balance = paper_initial * (1.0 + total_pnl_pct / 100.0)
            return balance, balance

        stmt = select(EquityDrawdownSnapshot).order_by(desc(EquityDrawdownSnapshot.timestamp)).limit(1)
        res = await session.execute(stmt)
        acc = res.scalar_one_or_none()
        if acc:
            return float(acc.equity or 0.0), float(acc.balance or 0.0)

        return 0.0, 0.0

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
                select(func.count(Order.id)).where(Order.created_at >= today_start).where(Order.created_at < today_end)
            )
            if hasattr(Order, "is_paper"):
                stmt = stmt.where(Order.is_paper.is_(False))
            if symbol:
                stmt = stmt.where(Order.symbol == symbol.upper().strip())

        res = await session.execute(stmt)
        return int(res.scalar() or 0)

    async def count_daily_positions_and_paper_trades(
        self,
        today_start: datetime,
        today_end: datetime,
        session: Optional[Any] = None,
    ) -> Tuple[int, int]:
        """Return (live_positions_today, filled_paper_trades_today) for trading day window."""
        return await self._run_read(
            session,
            lambda s: self._query_daily_positions_and_paper(s, today_start, today_end),
        )

    async def _query_daily_positions_and_paper(
        self,
        session: AsyncSession,
        today_start: datetime,
        today_end: datetime,
    ) -> Tuple[int, int]:
        live_today = (
            await session.execute(
                select(func.count(Position.id))
                .where(Position.opened_at >= today_start)
                .where(Position.opened_at < today_end)
                .where(Position.is_paper.is_(False))
            )
        ).scalar_one_or_none() or 0
        paper_today = (
            await session.execute(
                select(func.count(PaperTradeRecord.id))
                .where(PaperTradeRecord.opened_at >= today_start)
                .where(PaperTradeRecord.opened_at < today_end)
                .where(PaperTradeRecord.is_pending_fill.is_(False))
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
        """Retrieve latest recorded RiskState row as a dictionary."""
        return await self._run_read(session, self._query_risk_state)

    async def _query_risk_state(self, session: AsyncSession) -> Optional[Dict[str, Any]]:
        stmt = select(RiskState).order_by(desc(RiskState.date)).limit(1)
        res = await session.execute(stmt)
        st = res.scalar_one_or_none()
        if not st:
            return None
        return {
            "id": getattr(st, "id", None),
            "date": getattr(st, "date", None),
            "daily_pnl": float(getattr(st, "daily_pnl", 0.0) or 0.0),
            "current_drawdown": float(getattr(st, "current_drawdown", 0.0) or 0.0),
            "starting_equity": getattr(st, "starting_equity", None),
            "trading_paused": getattr(st, "trading_paused", False),
            "daily_drawdown_pct": getattr(st, "daily_drawdown_pct", None),
            "reason": getattr(st, "reason", None),
            "unpause_at": getattr(st, "unpause_at", None),
        }

    async def record_risk_state(
        self,
        payload: Dict[str, Any],
        session: Optional[Any] = None,
    ) -> None:
        """Persist or update current daily RiskState metrics."""
        await self._run_write(session, lambda s: self._insert_or_update_risk_state(s, payload))

    async def _insert_or_update_risk_state(
        self,
        session: AsyncSession,
        payload: Dict[str, Any],
    ) -> None:
        now_date = payload.get("date") or clock.now()
        stmt = select(RiskState).order_by(desc(RiskState.date)).limit(1)
        res = await session.execute(stmt)
        existing = res.scalar_one_or_none()
        if existing:
            for k, v in payload.items():
                if hasattr(existing, k) and k != "id":
                    setattr(existing, k, v)
        else:
            state = RiskState(
                date=now_date,
                **{k: v for k, v in payload.items() if hasattr(RiskState, k) and k not in ("id", "date")},
            )
            session.add(state)
        await session.flush()

    async def set_system_config_value(
        self,
        key: str,
        value: Any,
        session: Optional[Any] = None,
    ) -> None:
        """Update or insert a dynamic configuration value."""
        await self._run_write(session, lambda s: self._set_sys_config(s, key, value))

    async def _set_sys_config(self, session: AsyncSession, key: str, value: Any) -> None:
        await SystemConfig.upsert(
            session,
            key=key,
            value=str(value) if value is not None else None,
        )
        await session.flush()

    async def get_pause_and_kill_status(
        self,
        today_start: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return SystemConfig pause/kill flags and latest RiskState row since today_start."""
        return await self._run_read(session, lambda s: self._query_pause_and_kill_status(s, today_start))

    async def _query_pause_and_kill_status(self, session: AsyncSession, today_start: datetime) -> Dict[str, Any]:
        cfgs = (
            (
                await session.execute(
                    select(SystemConfig).where(
                        SystemConfig.key.in_(
                            ["manual_trading_paused", "system_paused", "kill_switch", "system_kill_switch"]
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        pause_configs = [{"key": c.key, "value": c.value} for c in cfgs if c is not None]
        state = (
            await session.execute(
                select(RiskState).where(RiskState.date >= today_start).order_by(desc(RiskState.date)).limit(1)
            )
        ).scalar_one_or_none()
        state_dict = None
        if state is not None:
            state_dict = {
                "id": getattr(state, "id", None),
                "trading_paused": bool(getattr(state, "trading_paused", False)),
                "unpause_at": getattr(state, "unpause_at", None),
                "reason": getattr(state, "reason", None),
            }
        return {"pause_configs": pause_configs, "risk_state": state_dict}

    async def record_auto_unpause(
        self,
        risk_state_id: Optional[int] = None,
        clear_manual_pause_cfg: bool = False,
        clear_trading_paused_cfg: bool = False,
        session: Optional[Any] = None,
    ) -> None:
        """Persist expiration cleanup for timed trading pauses outside RiskGate.evaluate()."""
        await self._run_write(
            session,
            lambda s: self._write_auto_unpause(
                s,
                risk_state_id=risk_state_id,
                clear_manual_pause_cfg=clear_manual_pause_cfg,
                clear_trading_paused_cfg=clear_trading_paused_cfg,
            ),
        )

    async def _write_auto_unpause(
        self,
        session: AsyncSession,
        risk_state_id: Optional[int],
        clear_manual_pause_cfg: bool,
        clear_trading_paused_cfg: bool,
    ) -> None:
        if risk_state_id is not None:
            state = (await session.execute(select(RiskState).where(RiskState.id == risk_state_id))).scalar_one_or_none()
            if state is not None:
                state.trading_paused = False
                state.unpause_at = None
                state.reason = None
        keys_to_clear: List[str] = []
        if clear_manual_pause_cfg:
            keys_to_clear.append("manual_trading_paused")
        if clear_trading_paused_cfg:
            keys_to_clear.append("trading_paused")
        if keys_to_clear:
            cfgs = (
                (await session.execute(select(SystemConfig).where(SystemConfig.key.in_(keys_to_clear)))).scalars().all()
            )
            for cfg in cfgs:
                cfg.value = "false"
        await session.flush()

    async def set_trading_paused(
        self,
        paused: bool,
        reason: Optional[str] = None,
        duration_hours: Optional[float] = None,
        today_start: Optional[datetime] = None,
        clear_keys: tuple[str, ...] = (),
        session: Optional[Any] = None,
    ) -> None:
        """Persist manual pause or resume state across RiskState and SystemConfig."""
        await self._run_write(
            session,
            lambda s: self._write_trading_paused(
                s,
                paused=paused,
                reason=reason,
                duration_hours=duration_hours,
                today_start=today_start,
                clear_keys=clear_keys,
            ),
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
        eff_today = today_start or get_trading_day_start(self.settings)
        state = (
            await session.execute(select(RiskState).where(RiskState.date >= eff_today).limit(1))
        ).scalar_one_or_none()
        now = clock.now()
        if paused:
            unpause_at = (now + timedelta(hours=duration_hours)) if duration_hours and duration_hours > 0 else None
            if state is None:
                state = RiskState(date=now, daily_pnl=0, current_drawdown=0)
                session.add(state)
            state.trading_paused = True
            state.reason = reason
            state.unpause_at = unpause_at
            cfg_val = f"true:{reason or ''}"
            if unpause_at is not None:
                cfg_val += f"|unpause_at:{unpause_at.isoformat()}"
            await self._set_sys_config(session, "manual_trading_paused", cfg_val)
        else:
            if state is not None:
                state.trading_paused = False
                state.reason = None
                state.unpause_at = None
            target_keys = clear_keys or ("manual_trading_paused", "trading_paused", "system_paused")
            cfgs = (
                (await session.execute(select(SystemConfig).where(SystemConfig.key.in_(target_keys)))).scalars().all()
            )
            for cfg in cfgs:
                if cfg and cfg.value:
                    cfg.value = "false"
        await session.flush()

    async def get_paper_drawdown_snapshot(
        self,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return closed weekly/daily paper trade records and open paper positions with latest prices/anchors."""
        return await self._run_read(
            session,
            lambda s: self._query_paper_drawdown_snapshot(s, week_start, today_start, now),
        )

    async def _query_paper_drawdown_snapshot(
        self,
        session: AsyncSession,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
    ) -> Dict[str, Any]:
        weekly_closed_rows = (
            (
                await session.execute(
                    select(PaperTradeRecord).where(
                        PaperTradeRecord.closed_at >= week_start,
                        PaperTradeRecord.closed_at <= now,
                        PaperTradeRecord.status == "closed",
                    )
                )
            )
            .scalars()
            .all()
        )
        today_closed_rows = (
            (
                await session.execute(
                    select(PaperTradeRecord).where(
                        PaperTradeRecord.status == "closed",
                        PaperTradeRecord.closed_at >= today_start,
                        PaperTradeRecord.closed_at <= now,
                    )
                )
            )
            .scalars()
            .all()
        )
        open_papers = (
            (
                await session.execute(
                    select(PaperTradeRecord)
                    .where(PaperTradeRecord.status == "open")
                    .where(PaperTradeRecord.is_pending_fill.is_(False))
                    .where(PaperTradeRecord.opened_at <= now)
                )
            )
            .scalars()
            .all()
        )

        def _serialize_closed(t: PaperTradeRecord) -> Dict[str, Any]:
            return {
                "id": t.id,
                "symbol": t.symbol,
                "pnl_pct": t.pnl_pct,
                "accounting_status": t.accounting_status,
            }

        open_symbols = {p.symbol for p in open_papers if getattr(p, "symbol", None)}
        latest_prices_by_sym: Dict[str, float] = {}
        if open_symbols:
            latest_ts_subq = (
                select(
                    PriceOHLCV.symbol.label("sym"),
                    PriceOHLCV.timeframe.label("tf"),
                    func.max(PriceOHLCV.timestamp).label("max_ts"),
                )
                .where(
                    PriceOHLCV.symbol.in_(open_symbols),
                    PriceOHLCV.timeframe.in_(("M15", "H1", "H4", "D1")),
                    PriceOHLCV.timestamp <= now,
                )
                .group_by(PriceOHLCV.symbol, PriceOHLCV.timeframe)
                .subquery()
            )
            price_rows = (
                await session.execute(
                    select(PriceOHLCV.symbol, PriceOHLCV.timeframe, PriceOHLCV.close).join(
                        latest_ts_subq,
                        (PriceOHLCV.symbol == latest_ts_subq.c.sym)
                        & (PriceOHLCV.timeframe == latest_ts_subq.c.tf)
                        & (PriceOHLCV.timestamp == latest_ts_subq.c.max_ts),
                    )
                )
            ).all()
            sym_tf_map: Dict[Tuple[str, str], float] = {}
            for row in price_rows:
                try:
                    sym, tf, close_val = row
                except TypeError, ValueError:
                    continue
                if isinstance(sym, str) and isinstance(tf, str) and close_val is not None:
                    sym_tf_map[(sym, tf)] = float(close_val)
            for sym in open_symbols:
                for tf_cand in ("M15", "H1", "H4", "D1"):
                    if (sym, tf_cand) in sym_tf_map:
                        latest_prices_by_sym[sym] = sym_tf_map[(sym, tf_cand)]
                        break

        missing_aids = {
            int(p.analysis_id) for p in open_papers if p.initial_stop_loss is None and p.analysis_id is not None
        }
        analysis_sl_by_id: Dict[int, float] = {}
        if missing_aids:
            sl_rows = (
                await session.execute(
                    select(AssetAnalysis.id, AssetAnalysis.stop_loss).where(AssetAnalysis.id.in_(missing_aids))
                )
            ).all()
            for row in sl_rows:
                try:
                    aid, sl_val = row
                except TypeError, ValueError:
                    continue
                if isinstance(aid, int) and sl_val is not None:
                    analysis_sl_by_id[aid] = float(sl_val)

        open_serialized: List[Dict[str, Any]] = []
        for paper in open_papers:
            last_price = latest_prices_by_sym.get(paper.symbol)
            anchor = paper.initial_stop_loss
            if anchor is None and paper.analysis_id is not None:
                anchor = analysis_sl_by_id.get(int(paper.analysis_id))

            open_serialized.append(
                {
                    "id": paper.id,
                    "symbol": paper.symbol,
                    "direction": paper.direction,
                    "entry_price": paper.entry_price,
                    "initial_stop_loss": anchor,
                    "initial_risk_pct": paper.initial_risk_pct,
                    "risk_pct": paper.risk_pct,
                    "last_db_price": last_price,
                }
            )

        return {
            "weekly_closed": [_serialize_closed(t) for t in weekly_closed_rows],
            "today_closed": [_serialize_closed(t) for t in today_closed_rows],
            "open_papers": open_serialized,
        }

    async def get_live_drawdown_snapshot(
        self,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return closed weekly live TradeOutcomes and current trading-day RiskState."""
        return await self._run_read(
            session,
            lambda s: self._query_live_drawdown_snapshot(s, week_start, today_start, now),
        )

    async def _query_live_drawdown_snapshot(
        self,
        session: AsyncSession,
        week_start: datetime,
        today_start: datetime,
        now: datetime,
    ) -> Dict[str, Any]:
        outcomes = (
            (
                await session.execute(
                    select(TradeOutcome).where(TradeOutcome.closed_at >= week_start, TradeOutcome.closed_at <= now)
                )
            )
            .scalars()
            .all()
        )
        state = (
            await session.execute(
                select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
            )
        ).scalar_one_or_none()
        return {
            "weekly_live_pnl_usd": [float(o.pnl_usd or 0.0) for o in outcomes],
            "today_realized_pnl": float(state.daily_pnl) if state is not None else 0.0,
        }

    async def get_risk_gate_read_snapshot(
        self,
        today_start: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return latest RiskState and open position count for status queries."""
        return await self._run_read(session, lambda s: self._query_risk_gate_read_snapshot(s, today_start))

    async def _query_risk_gate_read_snapshot(self, session: AsyncSession, today_start: datetime) -> Dict[str, Any]:
        state = (
            await session.execute(
                select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if state is None:
            state = (
                await session.execute(select(RiskState).order_by(RiskState.date.desc()).limit(1))
            ).scalar_one_or_none()

        pos_count = int(
            (await session.execute(select(func.count(Position.id)).where(Position.status == "open"))).scalar() or 0
        )
        state_payload = None
        if state is not None:
            state_payload = {
                "date": getattr(state, "date", None),
                "daily_pnl": float(getattr(state, "daily_pnl", 0.0) or 0.0),
                "current_drawdown": float(getattr(state, "current_drawdown", 0.0) or 0.0),
                "trading_paused": bool(getattr(state, "trading_paused", False)),
                "reason": getattr(state, "reason", None),
            }
        return {"state": state_payload, "open_positions_count": pos_count}

    async def record_risk_verdict_log(
        self,
        order_log_payload: Dict[str, Any],
        session: Optional[Any] = None,
    ) -> None:
        """Persist a RiskGate decision audit entry to OrderLog."""
        await self._run_write(session, lambda s: self._write_risk_verdict_log(s, order_log_payload))

    async def _write_risk_verdict_log(self, session: AsyncSession, payload: Dict[str, Any]) -> None:
        record = OrderLog(**payload)
        session.add(record)
        await session.flush()

    async def apply_risk_state_pnl_delta(
        self,
        pnl_delta: float,
        equity: Optional[float],
        max_daily_drawdown_pct: float,
        today_start: datetime,
        session: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Update daily RiskState PnL/drawdown and return updated metrics plus auto-pause status."""
        return await self._run_write(
            session,
            lambda s: self._write_risk_state_pnl_delta(s, pnl_delta, equity, max_daily_drawdown_pct, today_start),
        )

    async def _write_risk_state_pnl_delta(
        self,
        session: AsyncSession,
        pnl_delta: float,
        equity: Optional[float],
        max_daily_drawdown_pct: float,
        today_start: datetime,
    ) -> Dict[str, Any]:
        state = (
            await session.execute(
                select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if state is None:
            state = RiskState(
                date=clock.now(),
                daily_pnl=0.0,
                current_drawdown=0.0,
                trading_paused=False,
            )
            session.add(state)

        state.daily_pnl = float(state.daily_pnl or 0.0) + pnl_delta
        if state.daily_pnl < float(state.current_drawdown or 0.0):
            state.current_drawdown = state.daily_pnl

        newly_paused = False
        drawdown_pct: Optional[float]
        if equity is None or not math.isfinite(equity) or equity <= 0:
            drawdown_pct = None
            if not state.trading_paused:
                state.trading_paused = True
                state.reason = "Auto-paused: missing/non-positive equity (fail-closed)"
                newly_paused = True
        else:
            if getattr(state, "starting_equity", None) is None:
                state.starting_equity = float(equity)
            drawdown_pct = (
                (abs(float(state.current_drawdown)) / float(equity) * 100.0) if state.current_drawdown < 0 else 0.0
            )
            if drawdown_pct >= max_daily_drawdown_pct and not state.trading_paused:
                state.trading_paused = True
                state.reason = f"Auto-paused: daily drawdown {drawdown_pct:.2f}% >= limit {max_daily_drawdown_pct}%"
                newly_paused = True

        await session.flush()
        return {
            "daily_pnl": float(state.daily_pnl),
            "current_drawdown": float(state.current_drawdown),
            "drawdown_pct": drawdown_pct,
            "newly_paused": newly_paused,
            "reason": state.reason,
        }

    async def get_and_clear_risk_override(
        self,
        session: Optional[Any] = None,
    ) -> Optional[Dict[str, Any]]:
        """Consume and delete one-shot risk_override from SystemConfig if present."""
        return await self._run_write(session, self._write_consume_risk_override)

    async def _write_consume_risk_override(self, session: AsyncSession) -> Optional[Dict[str, Any]]:
        cfg = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == "risk_override"))
        ).scalar_one_or_none()
        if not cfg or not cfg.value:
            return None
        try:
            payload = json.loads(cfg.value)
        except ValueError:
            payload = None
        await session.delete(cfg)
        await session.flush()
        return payload if isinstance(payload, dict) else None
