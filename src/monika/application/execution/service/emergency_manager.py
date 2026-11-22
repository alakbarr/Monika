# ==============================================================================
# File: execution/service/emergency_manager.py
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
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional, Tuple

from sqlalchemy import desc, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.domain.risk.position_math import quantize_volume_down
from monika.domain.risk.position_sizing import PositionSizer, SizingResult, get_instrument_spec
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter, MT5LiveAdapter
from monika.infrastructure.brokers.mt5_client import MT5Client


from monika.infrastructure.database.db import get_session, transactional_advisory_lock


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


from monika.application.execution.service.base import _ExecutionServiceMixinBase

logger = logging.getLogger("TradingAgent.ExecutionService.EmergencyManager")


class _ReentrantAsyncLock(asyncio.Lock):
    """An asyncio Lock that allows re-entrant acquisition by the same asyncio.Task."""

    def __init__(self):
        super().__init__()
        self._owner: Optional[asyncio.Task] = None
        self._count: int = 0

    async def acquire(self) -> Literal[True]:
        current = asyncio.current_task()
        if self._owner is current:
            self._count += 1
            return True
        await super().acquire()
        self._owner = current
        self._count = 1
        return True

    def release(self) -> None:
        current = asyncio.current_task()
        if self._owner is not current:
            raise RuntimeError("Cannot release an un-acquired lock or lock owned by another task")
        self._count -= 1
        if self._count == 0:
            self._owner = None
            super().release()

    def locked(self) -> bool:
        return super().locked()


def _compute_holding_hours(closed_at: Optional[datetime], opened_at: Optional[datetime]) -> float:
    """Compute non-negative holding hours cleanly across tz-aware and SQLite tz-naive datetimes."""
    if closed_at is None or opened_at is None:
        return 0.0
    c_utc = closed_at if closed_at.tzinfo is not None else closed_at.replace(tzinfo=timezone.utc)
    o_utc = opened_at if opened_at.tzinfo is not None else opened_at.replace(tzinfo=timezone.utc)
    return max(0.0, (c_utc - o_utc).total_seconds() / 3600.0)


class EmergencyManagerMixin(_ExecutionServiceMixinBase):
    """Mixin untuk penutupan posisi darurat dan kill-switch proteksi modal."""

    def get_ticket_lock(self, ticket: int) -> asyncio.Lock:
        """Get or create canonical per-ticket mutex lock to synchronize order actions."""
        if not hasattr(self, "_ticket_locks"):
            self._ticket_locks = {}
        if len(self._ticket_locks) >= 500:
            unlocked = [t for t, lk in self._ticket_locks.items() if not lk.locked()]
            for t in unlocked[:250]:
                self._ticket_locks.pop(t, None)
        return self._ticket_locks.setdefault(ticket, _ReentrantAsyncLock())

    async def close_position_by_ticket(
        self,
        ticket: int,
        requested_by: str = "system",
        reason: str = "",
        volume: Optional[float] = None,
        lots: Optional[float] = None,
    ) -> dict:
        """Menutup posisi spesifik berdasarkan tiket MT5 (penuh atau sebagian)."""
        close_lots = volume if volume is not None else lots
        ticket_lock = self.get_ticket_lock(ticket)

        if not hasattr(self, "_closing_tickets"):
            self._closing_tickets = set()

        if ticket_lock.locked():
            logger.warning(f"Position {ticket} lock already held, skipping duplicate close request from {requested_by}")
            return {"success": False, "error": f"Close already in progress for ticket {ticket}"}

        try:
            async with ticket_lock:
                if ticket in self._closing_tickets:
                    logger.warning(
                        f"Position {ticket} close already in progress, skipping duplicate request from {requested_by}"
                    )
                    return {"success": False, "error": f"Close already in progress for ticket {ticket}"}
                self._closing_tickets.add(ticket)

                # Check DB state first — prevent redundant close if already closed
                async with get_session() as session:
                    db_pos = (
                        await session.execute(select(Position).where(Position.mt5_ticket == ticket))
                    ).scalar_one_or_none()
                    if db_pos and db_pos.status == "closed":
                        logger.info(f"Position {ticket} is already marked closed in DB.")
                        return {"success": True, "already_closed": True, "ticket": ticket}
                    if db_pos and getattr(db_pos, "is_paper", False):
                        return await self._close_paper_position(
                            session, db_pos, requested_by, reason, volume=close_lots
                        )

                logger.info(
                    f"Closing position {ticket} (requested_by={requested_by}, reason={reason}, volume={close_lots})"
                )
                try:
                    if hasattr(self, "broker_adapter") and self.broker_adapter:
                        result = await asyncio.wait_for(
                            self.broker_adapter.close_position(ticket=ticket, lots=close_lots),
                            timeout=15.0,
                        )
                        if result.get("profit") is None and result.get("pnl") is not None:
                            result["profit"] = result["pnl"]
                    else:
                        result = await asyncio.wait_for(
                            self.mt5.close_position(
                                ticket=ticket,
                                volume=close_lots,
                                lots=close_lots,
                                comment=f"Close:{requested_by}"[:31],
                            ),
                            timeout=15.0,
                        )
                except TimeoutError, asyncio.TimeoutError:
                    logger.critical(f"Liquidation timed out after 15.0s for ticket {ticket}")
                    result = {"success": False, "error": f"Liquidation timed out after 15.0s for ticket {ticket}"}

                async with get_session() as session:
                    # Update DB position record
                    db_pos = (
                        await session.execute(select(Position).where(Position.mt5_ticket == ticket))
                    ).scalar_one_or_none()

                    if db_pos and result.get("success"):
                        is_partial = False
                        if close_lots is not None and db_pos.volume and db_pos.volume > (float(close_lots) + 1e-4):
                            is_partial = True
                            rem_raw = float(Decimal(str(db_pos.volume)) - Decimal(str(close_lots)))
                            spec = get_instrument_spec(db_pos.symbol)
                            step = spec.lot_step if spec and spec.lot_step > 0 else 0.01
                            min_v = spec.min_lot if spec and spec.min_lot > 0 else step
                            max_v = max(min_v, float(db_pos.volume))
                            db_pos.volume = (
                                quantize_volume_down(rem_raw, step=step, min_vol=min_v, max_vol=max_v)
                                if rem_raw >= min_v
                                else 0.0
                            )
                            db_pos.pnl = (db_pos.pnl or 0.0) + (result.get("profit") or 0.0)
                        else:
                            db_pos.status = "closed"
                            db_pos.closed_at = datetime.now(timezone.utc)
                            db_pos.pnl = (db_pos.pnl or 0.0) + (result.get("profit") or 0.0)

                        # Update risk state
                        if result.get("profit") is not None:
                            equity = await self._get_equity()
                            if asyncio.iscoroutine(equity):
                                equity = await equity
                            try:
                                equity = float(equity) if equity is not None else None
                            except TypeError, ValueError:
                                equity = None
                            if not equity or equity <= 0:
                                if self.dry_run:
                                    equity = float(
                                        self.settings.get("paper_trading", {}).get("initial_balance", 10000.0)
                                    )
                                else:
                                    equity = None
                            await self.gate.update_risk_state(
                                session=session,
                                pnl_delta=result["profit"],
                                equity=equity,
                            )

                        if db_pos.analysis_id and not is_partial:
                            try:
                                from monika.application.analysis.memory.outcome_linker import OutcomeLinker

                                holding_hours = _compute_holding_hours(db_pos.closed_at, db_pos.opened_at)
                                await OutcomeLinker().process_closed_position(
                                    session,
                                    analysis_id=int(db_pos.analysis_id),
                                    pnl=db_pos.pnl or 0.0,
                                    holding_hours=holding_hours,
                                    exit_reason=reason or "unknown",
                                    defer_reflection=True,
                                )
                            except Exception as e:
                                logger.debug(f"OutcomeLinker failed for real trade (non-fatal): {e}")

                    # Log to orders_log
                    session.add(
                        OrderLog(
                            action="close"
                            if not (close_lots and db_pos and db_pos.status != "closed")
                            else "partial_close",
                            symbol=db_pos.symbol if db_pos else "UNKNOWN",
                            params_json=json.dumps({"ticket": ticket, "reason": reason, "volume": close_lots}),
                            requested_by=requested_by,
                            approved_by="execution_service",
                            result=json.dumps(result),
                        )
                    )

                    # Log to activity_log
                    session.add(
                        ActivityLog(
                            category="trading",
                            description=(
                                f"Position {ticket} closed: profit={result.get('profit')} "
                                f"| reason={reason} | requested_by={requested_by} | volume={close_lots}"
                            ),
                            related_id=ticket,
                            actor="execution_service",
                        )
                    )
                    await session.commit()

                if result.get("success"):
                    logger.info(f"Position {ticket} closed: profit={result.get('profit')} volume={close_lots}")
                else:
                    logger.error(f"Close position {ticket} failed: {result.get('error')}")

                return result
        finally:
            self._closing_tickets.discard(ticket)

    async def close_paper_position(
        self,
        session: AsyncSession,
        db_pos: Position,
        requested_by: str,
        reason: str,
        volume: Optional[float] = None,
    ) -> dict:
        """Public entrypoint to synthetically close a paper position."""
        return await self._close_paper_position(session, db_pos, requested_by, reason, volume=volume)

    async def _close_paper_position(
        self,
        session: AsyncSession,
        db_pos: Position,
        requested_by: str,
        reason: str,
        volume: Optional[float] = None,
    ) -> dict:
        """Paper positions have no real MT5 counterpart — close synthetically.
        Repairs PositionGuardian / TrailingStopManager / PositionExitReviewer
        which previously silently no-op'd against fake tickets. (P1-1)
        """
        from monika.infrastructure.database.models import PaperTradeRecord, PriceOHLCV

        exit_price = None
        try:
            if hasattr(self, "_get_current_price"):
                p_raw, is_stale, _ = await self._get_current_price(db_pos.symbol, db_pos.direction or "buy")
                if p_raw and p_raw > 0 and not is_stale:
                    exit_price = p_raw
            elif hasattr(self, "mt5") and self.mt5 and hasattr(self.mt5, "get_current_price"):
                tick = await self.mt5.get_current_price(db_pos.symbol)
                if tick:
                    if isinstance(tick, dict):
                        exit_price = tick.get("bid") if db_pos.direction == "buy" else tick.get("ask")
                    else:
                        exit_price = (
                            getattr(tick, "bid", None) if db_pos.direction == "buy" else getattr(tick, "ask", None)
                        )
        except Exception as p_err:
            logger.debug(f"[EmergencyManager] Live price fetch failed for paper close: {p_err}")

        if not exit_price or exit_price <= 0:
            last_bar = (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == db_pos.symbol)
                    .where(PriceOHLCV.timeframe == "M15")
                    .where(PriceOHLCV.timestamp <= clock.now())
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            exit_price = last_bar.close if last_bar else db_pos.entry_price
        now = clock.now()
        is_partial = False
        if volume is not None and db_pos.volume and db_pos.volume > (float(volume) + 1e-4):
            is_partial = True
            rem_raw = float(Decimal(str(db_pos.volume)) - Decimal(str(volume)))
            spec = get_instrument_spec(db_pos.symbol)
            step = spec.lot_step if spec and spec.lot_step > 0 else 0.01
            min_v = spec.min_lot if spec and spec.min_lot > 0 else step
            max_v = max(min_v, float(db_pos.volume))
            db_pos.volume = (
                quantize_volume_down(rem_raw, step=step, min_vol=min_v, max_vol=max_v) if rem_raw >= min_v else 0.0
            )
        else:
            db_pos.status = "closed"
            db_pos.closed_at = now

        closed_paper_id: Optional[int] = None
        if db_pos.analysis_id and not is_partial:
            paper = (
                await session.execute(
                    select(PaperTradeRecord)
                    .where(PaperTradeRecord.analysis_id == db_pos.analysis_id)
                    .where(PaperTradeRecord.status == "open")
                )
            ).scalar_one_or_none()
            if paper:
                closed_paper_id = getattr(paper, "id", None)
                move = (exit_price - paper.entry_price) if paper.entry_price else 0
                if paper.direction == "sell":
                    move = -move
                init_sl = paper.initial_stop_loss or paper.stop_loss
                eff_risk_pct = paper.initial_risk_pct or paper.risk_pct or 0.75
                sl_dist = abs(paper.entry_price - init_sl) if (paper.entry_price and init_sl) else None
                paper.pnl_pct = round(move / sl_dist * eff_risk_pct, 4) if sl_dist else 0.0
                paper.status = "closed"
                paper.closed_at = now
                paper.exit_price = exit_price
                paper.accounting_status = "ok" if sl_dist else "invalid_initial_stop"
                paper.exit_reason = f"manual_{requested_by}"[:100]
                paper.holding_hours = _compute_holding_hours(now, paper.opened_at)
                try:
                    from monika.application.analysis.memory.outcome_linker import OutcomeLinker

                    if paper.analysis_id is not None:
                        await OutcomeLinker(self.settings).process_closed_position(
                            session,
                            analysis_id=int(paper.analysis_id),
                            pnl=paper.pnl_pct or 0.0,
                            holding_hours=paper.holding_hours or 0.0,
                            exit_reason=paper.exit_reason or "unknown",
                            defer_reflection=True,
                        )
                except Exception as e:
                    logger.debug(f"OutcomeLinker failed for paper manual-close: {e}")

        await session.commit()
        logger.info(f"[PAPER] Position {db_pos.id} ({db_pos.symbol}) closed via {requested_by}: {reason}")
        return {
            "success": True,
            "price": exit_price,
            "profit": None,
            "error": None,
            "paper_record_id": closed_paper_id,
            "analysis_id": db_pos.analysis_id,
        }

    async def trigger_circuit_breaker(
        self, reason: str = "Circuit breaker triggered", cooldown_seconds: int = 300
    ) -> dict:
        """
        Mengaktifkan karantina trading otomatis saat circuit breaker (mis. FlashCrash) terpicu.
        Mempause trading baru tanpa menutup paksa posisi yang sudah memiliki SL/breakeven.
        """
        logger.critical(f"CIRCUIT BREAKER TRIGGERED: {reason} (cooldown: {cooldown_seconds}s)")
        async with get_session() as session:
            await self.gate.pause_trading(session, f"CIRCUIT BREAKER: {reason}")
            session.add(
                ActivityLog(
                    category="trading",
                    description=f"CIRCUIT BREAKER: {reason} (cooldown: {cooldown_seconds}s)",
                    actor="execution_service",
                )
            )
            await session.commit()

        try:
            from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

            await AgentNotifier().send_critical(
                f" <b>CIRCUIT BREAKER ACTIVATED</b>\n"
                f"<b>Reason:</b> {reason}\n"
                f"<b>Cooldown:</b> {cooldown_seconds}s\n"
                f"Trading proposals paused."
            )
        except Exception as notif_err:
            logger.debug(f"Circuit breaker notification failed: {notif_err}")

        return {"success": True, "action": "paused", "reason": reason, "cooldown": cooldown_seconds}

    async def kill_switch(self, reason: str = "Manual kill switch activated") -> dict:
        """
        DARURAT: Tutup SEMUA posisi terbuka segera (baik MT5 live maupun DB paper/synthetic).
        Beroperasi independen dari pipeline analisis.
        """
        import asyncio

        if not hasattr(self, "_kill_lock"):
            self._kill_lock = asyncio.Lock()

        async with self._kill_lock:
            logger.critical(f"KILL SWITCH ACTIVATED: {reason}")
            if hasattr(self, "effect_gate") and self.effect_gate is not None:
                self.effect_gate.request_abort(f"Kill switch activated: {reason}")

            # First, pause all new trading
            async with get_session() as session:
                await self.gate.pause_trading(session, f"KILL SWITCH: {reason}")
                session.add(
                    ActivityLog(
                        category="trading",
                        description=f"KILL SWITCH: {reason}",
                        actor="execution_service",
                    )
                )
                await session.commit()

            from sqlalchemy import select

            from monika.infrastructure.database.models import PaperTradeRecord, Position

            max_retries = 3
            result: Dict[str, Any] = {"closed": 0, "failed": 0, "total": 0, "errors": []}
            adapter = getattr(self, "broker_adapter", None)
            paper_closed_count = 0
            live_closed_count = 0
            closed_paper_record_ids: set[int] = set()
            closed_paper_analysis_ids: set[int] = set()

            # 0. CANCEL-BEFORE-FLATTEN INVARIANT:
            # Quiesce the orderbook by canceling all pending/resting orders FIRST.
            # Prevents resting limit/stop orders from getting filled post-liquidation.
            logger.info("Executing Cancel-Before-Flatten: canceling all resting pending orders...")
            if adapter and hasattr(adapter, "get_orders") and hasattr(adapter, "cancel_order"):
                try:
                    pending = await adapter.get_orders()
                    for p_ord in pending or []:
                        cid = p_ord.get("client_order_id") or p_ord.get("ticket")
                        if cid is not None:
                            await adapter.cancel_order(str(cid))
                except Exception as ace:
                    logger.error(f"Error canceling pending orders via broker_adapter during kill switch: {ace}")
            if hasattr(self, "mt5") and hasattr(self.mt5, "cancel_all_pending_orders"):
                try:
                    cancel_res = await self.mt5.cancel_all_pending_orders()
                    logger.info(f"Cancel-Before-Flatten result: {cancel_res}")
                except Exception as ce:
                    logger.error(f"Error canceling pending orders during kill switch: {ce}")

            for attempt in range(max_retries):
                try:
                    if adapter and hasattr(adapter, "close_all_positions"):
                        result = await asyncio.wait_for(adapter.close_all_positions(comment="KillSwitch"), timeout=15.0)
                    elif hasattr(self, "mt5") and hasattr(self.mt5, "close_all_positions"):
                        result = await asyncio.wait_for(
                            self.mt5.close_all_positions(comment="KillSwitch"), timeout=15.0
                        )
                    else:
                        result = {"closed": 0, "failed": 0, "total": 0, "errors": []}
                except TimeoutError, asyncio.TimeoutError:
                    logger.critical("Broker terminal liquidation timed out after 15.0s!")
                    result = {"closed": 0, "failed": 1, "total": 1, "errors": ["Liquidation timed out after 15.0s"]}

                broker_closed = result.get("closed", 0)
                live_closed_count = max(live_closed_count, broker_closed)

                # 2. Sync broker state to DB & liquidate synthetic/paper positions
                async with get_session() as temp_session:
                    if hasattr(self, "mt5") and hasattr(self.mt5, "sync_positions_from_mt5"):
                        await self.mt5.sync_positions_from_mt5(temp_session)

                    # Close all open paper/dry-run positions in DB
                    open_db_positions = (
                        (await temp_session.execute(select(Position).where(Position.status == "open"))).scalars().all()
                    )

                    for pos in open_db_positions:
                        is_paper_pos = getattr(pos, "is_paper", False) or getattr(self, "dry_run", False)
                        if is_paper_pos or not pos.mt5_ticket:
                            close_res = await self._close_paper_position(
                                temp_session, pos, requested_by="kill_switch", reason=reason
                            )
                            if close_res and close_res.get("success"):
                                paper_closed_count += 1
                                rec_id = close_res.get("paper_record_id")
                                if rec_id is not None:
                                    closed_paper_record_ids.add(int(rec_id))
                                ana_id = close_res.get("analysis_id") or getattr(pos, "analysis_id", None)
                                if ana_id is not None:
                                    closed_paper_analysis_ids.add(int(ana_id))

                    await temp_session.commit()

                    # Check remaining live broker positions in DB
                    active_live_db = (
                        (
                            await temp_session.execute(
                                select(Position).where(Position.status == "open", Position.is_paper == False)
                            )
                        )
                        .scalars()
                        .all()
                    )

                if result.get("failed", 0) == 0 and not active_live_db:
                    break
                logger.warning(
                    f"Kill switch attempt {attempt + 1} failed or DB still has open positions. Retrying in 1s..."
                )
                await asyncio.sleep(1.0)

            # 3. Clean up any remaining orphaned PaperTradeRecord rows
            try:
                async with get_session() as paper_session:
                    from monika.infrastructure.database.models import PriceOHLCV

                    open_papers = (
                        (await paper_session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open")))
                        .scalars()
                        .all()
                    )

                    now = clock.now()
                    for paper_rec in open_papers:
                        if paper_rec.id in closed_paper_record_ids or (
                            paper_rec.analysis_id is not None and paper_rec.analysis_id in closed_paper_analysis_ids
                        ):
                            continue
                        last_bar = (
                            await paper_session.execute(
                                select(PriceOHLCV)
                                .where(PriceOHLCV.symbol == paper_rec.symbol)
                                .order_by(PriceOHLCV.timestamp.desc())
                                .limit(1)
                            )
                        ).scalar_one_or_none()

                        exit_price = last_bar.close if last_bar else paper_rec.entry_price
                        if paper_rec.entry_price and exit_price and paper_rec.entry_price > 0:
                            move = exit_price - paper_rec.entry_price
                            if paper_rec.direction == "sell":
                                move = -move
                            if (
                                paper_rec.stop_loss
                                and paper_rec.stop_loss > 0
                                and paper_rec.stop_loss != paper_rec.entry_price
                            ):
                                sl_dist = abs(paper_rec.entry_price - paper_rec.stop_loss)
                                pnl_pct = (move / sl_dist) * (paper_rec.risk_pct or 0.75) if sl_dist > 0 else 0.0
                            else:
                                vol = float(paper_rec.lot_size or paper_rec.volume or 0.01)
                                from monika.domain.risk.position_sizing import get_instrument_spec

                                spec = get_instrument_spec(paper_rec.symbol)
                                c_size = spec.contract_size if spec else 100_000
                                pnl_usd = move * vol * c_size
                                eff_eq = float(self.settings.get("paper_trading", {}).get("initial_balance", 10000.0))
                                pnl_pct = (pnl_usd / eff_eq) * 100.0 if eff_eq > 0 else 0.0
                        else:
                            pnl_pct = 0.0
                            exit_price = paper_rec.entry_price

                        paper_rec.status = "closed"
                        paper_rec.closed_at = now
                        paper_rec.exit_price = exit_price
                        paper_rec.exit_reason = "kill_switch"
                        paper_rec.pnl_pct = round(pnl_pct, 4)
                        paper_rec.holding_hours = _compute_holding_hours(now, paper_rec.opened_at)
                        paper_closed_count += 1

                    await paper_session.commit()
                    logger.info(f"Kill switch: closed {paper_closed_count} paper trades")
            except Exception as e:
                logger.error(f"Failed to close paper trades during kill switch (non-fatal): {e}")

            # 4. Aggregate metrics (live + paper)
            total_closed = live_closed_count + paper_closed_count
            failed_cnt = result.get("failed", 0)
            total_cnt = max(result.get("total", 0) + paper_closed_count, total_closed + failed_cnt)
            result["closed"] = total_closed
            result["failed"] = failed_cnt
            result["total"] = total_cnt
            result["paper_closed"] = paper_closed_count
            result["live_closed"] = live_closed_count

            # 5. Sync DB to reflect closures and de-arm kill_switch trigger flag
            async with get_session() as session:
                session.add(
                    ActivityLog(
                        category="trading",
                        description=(
                            f"Kill switch complete: closed={total_closed} (live={live_closed_count}, "
                            f"paper={paper_closed_count}), failed={failed_cnt}, total={total_cnt}"
                        ),
                        actor="execution_service",
                    )
                )

                session.add(
                    OrderLog(
                        action="kill_switch",
                        symbol="ALL",
                        params_json=json.dumps({"reason": reason}),
                        requested_by="system_or_user",
                        approved_by="execution_service",
                        result=json.dumps(result),
                    )
                )

                # De-arm SystemConfig kill_switch so restarted agent does not loop-trigger
                cfg_kill = (
                    await session.execute(select(SystemConfig).where(SystemConfig.key == "kill_switch"))
                ).scalar_one_or_none()
                if cfg_kill:
                    cfg_kill.value = "false"
                else:
                    session.add(SystemConfig(key="kill_switch", value="false"))

                # Lockout is maintained safely via manual_trading_paused
                cfg_pause = (
                    await session.execute(select(SystemConfig).where(SystemConfig.key == "manual_trading_paused"))
                ).scalar_one_or_none()
                pause_val = f"true:KILL SWITCH: {reason}"
                if cfg_pause:
                    cfg_pause.value = pause_val
                else:
                    session.add(SystemConfig(key="manual_trading_paused", value=pause_val))

                await safe_commit(session, label="kill_switch")

            # 6. Final verification - alert if any live agent positions remain on broker
            if result.get("total", 0) > 0 or result.get("failed", 0) > 0:
                await asyncio.sleep(2)
                if adapter and hasattr(adapter, "get_open_positions"):
                    remaining_positions = await adapter.get_open_positions()
                elif hasattr(self, "mt5") and hasattr(self.mt5, "get_open_positions"):
                    remaining_positions = await self.mt5.get_open_positions()
                else:
                    remaining_positions = []
                configured_magic = int(self.settings.get("trading", {}).get("mt5", {}).get("magic", 20250101))
                agent_positions = [p for p in remaining_positions if p.get("magic") == configured_magic]
                if agent_positions:
                    logger.critical(
                        f"Kill switch: {len(agent_positions)} positions STILL OPEN after {max_retries} retries!"
                    )
                    try:
                        from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                        await AgentNotifier().send_critical(
                            f"[DARURAT] KILL SWITCH INCOMPLETE\n"
                            f"{len(agent_positions)} posisi masih terbuka!\n"
                            f"Tutup manual segera: {[p['ticket'] for p in agent_positions]}"
                        )
                    except Exception as notif_err:
                        logger.error(f"Failed to send kill switch incomplete alert: {notif_err}")

            logger.critical(f"Kill switch complete: {total_closed}/{total_cnt} positions closed")

            try:
                from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                notifier = AgentNotifier()
                await notifier.send_critical(
                    f"[STOP] <b>KILL SWITCH COMPLETE</b>\n"
                    f"Closed: {total_closed}/{total_cnt} (live={live_closed_count}, paper={paper_closed_count})\n"
                    f"Reason: {reason}"
                )
            except Exception as e:
                logger.error(f"Failed to notify kill switch completion: {e}")

            return result

    async def resume_trading(self, session: Optional[AsyncSession] = None, requested_by: str = "operator") -> dict:
        """
        Universal resume handler:
        - Resets EffectGate to ACTIVE
        - Unpauses RiskGate (trading_paused = False)
        - Clears SystemConfig pause & kill_switch flags
        - Clears suspended symbols in PaperTracker
        - Logs audit trail
        """
        effect_gate = getattr(self, "effect_gate", None)
        if effect_gate is not None:
            reconcile_fn = getattr(self, "reconcile_inflight_orders", None)
            if getattr(effect_gate, "needs_reconciliation", False) and callable(reconcile_fn):
                import inspect

                rec_call = reconcile_fn()
                rec_res = await rec_call if inspect.isawaitable(rec_call) else rec_call
                if isinstance(rec_res, dict) and rec_res.get("error"):
                    return {
                        "success": False,
                        "message": f"Cannot resume trading: broker reconciliation failed ({rec_res['error']})",
                    }
                if hasattr(effect_gate, "mark_reconciled"):
                    effect_gate.mark_reconciled()
            effect_gate.reset(clear_reconciliation=True)

        from monika.application.agent.estop import disarm_estop
        from monika.core.paths import get_data_dir

        disarm_estop()
        disk_flag = get_data_dir() / "kill_switch.flag"
        if disk_flag.exists():
            try:
                disk_flag.unlink(missing_ok=True)
                logger.info(f"[ExecutionService] Removed disk kill switch flag: {disk_flag}")
            except Exception as flag_err:
                logger.error(f"[ExecutionService] Failed removing disk kill flag: {flag_err}")

        async def _do_resume(sess: AsyncSession):
            if hasattr(self, "gate") and self.gate is not None:
                await self.gate.resume_trading(sess, allow_clear_emergency=True, clear_disk_flag=True)

            # Ensure all flags are cleared in SystemConfig
            for key in ("kill_switch", "manual_trading_paused", "trading_paused", "system_paused"):
                cfg = (await sess.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
                if cfg:
                    cfg.value = "false"

            sess.add(
                ActivityLog(
                    category="trading",
                    description=f"Trading resumed by {requested_by}: all pause & kill flags cleared, EffectGate reset.",
                    actor=requested_by,
                )
            )
            await safe_commit(sess, label="universal_resume_trading")

        if session is not None:
            await _do_resume(session)
        else:
            async with get_session() as new_session:
                await _do_resume(new_session)

        logger.info(f"[ExecutionService] Trading successfully resumed by {requested_by}.")
        return {"success": True, "message": f"Trading resumed by {requested_by}."}

    async def close_positions_batch(
        self,
        filter_type: str = "all",
        requested_by: str = "user_chat",
        reason: str = "Batch close positions",
        symbol: Optional[str] = None,
    ) -> dict:
        """
        Menutup posisi secara batch dengan filter ('all', 'profit_only', 'loss_only')
        dan opsi filter simbol spesifik.
        Berbeda dari kill_switch: TIDAK mem-pause trading daemon dan TIDAK memicu emergency lockout.
        """
        closed_tickets = []
        failed_tickets = []
        errors = []

        # 1. Ambil posisi live broker jika ada
        live_positions = []
        adapter = getattr(self, "broker_adapter", None)
        if adapter and hasattr(adapter, "get_open_positions"):
            live_positions = await adapter.get_open_positions()
        elif hasattr(self, "mt5") and hasattr(self.mt5, "get_open_positions"):
            live_positions = await self.mt5.get_open_positions()

        for pos in live_positions:
            raw_ticket = pos.get("ticket")
            if raw_ticket is None:
                continue
            ticket = int(raw_ticket)
            sym = pos.get("symbol")
            if symbol and sym and sym.strip().upper() != symbol.strip().upper():
                continue
            profit = float(pos.get("profit", 0.0) or 0.0)
            if filter_type == "profit_only" and profit <= 0:
                continue
            if filter_type == "loss_only" and profit >= 0:
                continue
            res = await self.close_position_by_ticket(ticket=ticket, requested_by=requested_by, reason=reason)
            if res.get("success"):
                closed_tickets.append(ticket)
            else:
                failed_tickets.append(ticket)
                if res.get("error"):
                    errors.append(f"Ticket {ticket}: {res['error']}")

        # 2. Ambil posisi paper DB jika ada
        async with get_session() as session:
            paper_query = select(Position).where(Position.status == "open")
            if symbol:
                paper_query = paper_query.where(Position.symbol == symbol.strip().upper())
            db_positions = (await session.execute(paper_query)).scalars().all()
            for db_pos in db_positions:
                if getattr(db_pos, "is_paper", False):
                    pnl = float(db_pos.pnl or 0.0)
                    if filter_type == "profit_only" and pnl <= 0:
                        continue
                    if filter_type == "loss_only" and pnl >= 0:
                        continue
                    res = await self._close_paper_position(session, db_pos, requested_by=requested_by, reason=reason)
                    if res.get("success"):
                        closed_tickets.append(f"paper_{db_pos.id}")
                    else:
                        failed_tickets.append(f"paper_{db_pos.id}")

        return {
            "success": len(failed_tickets) == 0,
            "filter": filter_type,
            "closed_count": len(closed_tickets),
            "failed_count": len(failed_tickets),
            "closed_tickets": closed_tickets,
            "failed_tickets": failed_tickets,
            "errors": errors,
        }
