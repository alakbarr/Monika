# File: execution/service/emergency_manager.py

import asyncio
from contextlib import nullcontext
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

import monika.core.primitives.clock as clock
from monika.application.bootstrap import resolve_port
from monika.application.execution.service._emergency_kill_helpers import (
    cleanup_orphaned_paper_trades_on_kill,
    is_db_lock_or_timeout as _is_db_lock_or_timeout,
    is_kill_switch_db_locked_hint,
    sync_kill_switch_db_audit,
)
from monika.application.execution.service._emergency_paper_close import (
    apply_live_ticket_close_accounting,
    apply_paper_close_accounting,
    compute_paper_record_close_metrics,
)
from monika.application.execution.service.base import _ExecutionServiceBase
from monika.core.config.settings import get_paper_trading_config, resolve_mt5_magic
from monika.domain.ports.execution_store_port import (
    ExecutionOrderStorePort,
    ExecutionSyncStorePort,
    PositionRecordView,
)
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.risk.position_math import (
    compute_paper_position_pnl_usd,
    quantize_volume_down,
    summarize_mt5_close_deals,
)
from monika.domain.risk.position_sizing import PositionSizer, SizingResult, get_instrument_spec
from monika.domain.risk.risk_gate import RiskGate

logger = logging.getLogger("TradingAgent.ExecutionService.EmergencyManager")


def get_session() -> Any:
    """Open an async persistence transaction via ExecutionOrderStorePort."""
    return resolve_port("execution_order_store", ExecutionOrderStorePort).open_transaction()


def transactional_advisory_lock(session: object, lock_key: str) -> Any:
    """Acquire a named transactional advisory lock via ExecutionOrderStorePort."""
    return resolve_port("execution_order_store", ExecutionOrderStorePort).acquire_advisory_lock(lock_key, tx=session)


async def safe_commit(session: object, label: str = "tx") -> None:
    """Commit transaction via ExecutionOrderStorePort with label semantics."""
    await resolve_port("execution_order_store", ExecutionOrderStorePort).commit_tx(tx=session, label=label)


def AgentNotifier() -> NotificationPort:
    """Resolve NotificationPort via ServiceContainer (preserves test patch seam)."""
    return resolve_port("notification_port", NotificationPort)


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


class EmergencyManagerComponent(_ExecutionServiceBase):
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
                sync_store = resolve_port("execution_sync_store", ExecutionSyncStorePort)
                order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
                async with get_session() as session:
                    db_pos = await sync_store.get_position_by_ticket(ticket, tx=session)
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
                    db_pos = await sync_store.get_position_by_ticket(ticket, tx=session)

                    if db_pos and result.get("success"):
                        is_partial = await apply_live_ticket_close_accounting(
                            db_pos=db_pos,
                            ticket=ticket,
                            result=result,
                            close_lots=close_lots,
                            reason=reason,
                            mt5_client=getattr(self, "mt5", None),
                            spec=get_instrument_spec(db_pos.symbol),
                            summarize_deals_fn=summarize_mt5_close_deals,
                            logger=logger,
                        )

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
                                        get_paper_trading_config(self.settings).get("initial_balance", 10000.0)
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
                    sync_store.add_order_log(
                        action="close"
                        if not (close_lots and db_pos and db_pos.status != "closed")
                        else "partial_close",
                        symbol=db_pos.symbol if db_pos else "UNKNOWN",
                        params_json=json.dumps({"ticket": ticket, "reason": reason, "volume": close_lots}),
                        requested_by=requested_by,
                        approved_by="execution_service",
                        result_json=json.dumps(result),
                        tx=session,
                    )

                    # Log to activity_log
                    sync_store.add_activity_log(
                        category="trading",
                        description=(
                            f"Position {ticket} closed: profit={result.get('profit')} "
                            f"| reason={reason} | requested_by={requested_by} | volume={close_lots}"
                        ),
                        related_id=ticket,
                        actor="execution_service",
                        tx=session,
                    )
                    await order_store.commit_tx(tx=session)

                if result.get("success"):
                    logger.info(f"Position {ticket} closed: profit={result.get('profit')} volume={close_lots}")
                else:
                    logger.error(f"Close position {ticket} failed: {result.get('error')}")

                return result
        finally:
            self._closing_tickets.discard(ticket)

    async def close_paper_position(
        self,
        session: object,
        db_pos: PositionRecordView,
        requested_by: str,
        reason: str,
        volume: Optional[float] = None,
    ) -> dict:
        """Public entrypoint to synthetically close a paper position."""
        return await self._close_paper_position(session, db_pos, requested_by, reason, volume=volume)

    async def _close_paper_position(
        self,
        session: object,
        db_pos: PositionRecordView,
        requested_by: str,
        reason: str,
        volume: Optional[float] = None,
    ) -> dict:
        """Paper positions have no real MT5 counterpart — close synthetically.
        Repairs PositionGuardian / TrailingStopManager / PositionExitReviewer
        which previously silently no-op'd against fake tickets. (P1-1)
        """
        sync_store = resolve_port("execution_sync_store", ExecutionSyncStorePort)
        order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)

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
            last_close = await sync_store.get_latest_price_close(
                db_pos.symbol,
                timeframe="M15",
                as_of=clock.now(),
                tx=session,
            )
            exit_price = last_close if last_close is not None else db_pos.entry_price
        now = clock.now()
        init_bal = float(
            (self.settings or {}).get("trading", {}).get("paper_trading", {}).get("initial_balance", 0.0)
            or (self.settings or {}).get("paper_trading", {}).get("initial_balance", 10000.0)
        )
        spec = get_instrument_spec(db_pos.symbol)
        is_partial, computed_profit_usd = apply_paper_close_accounting(
            db_pos=db_pos,
            exit_price=exit_price,
            requested_by=requested_by,
            closed_at=now,
            volume=volume,
            spec=spec,
        )

        closed_paper_id: Optional[int] = None
        if db_pos.analysis_id and not is_partial:
            paper = await sync_store.get_open_paper_trade_by_analysis(int(db_pos.analysis_id), tx=session)
            if paper:
                closed_paper_id = getattr(paper, "id", None)
                holding_hrs = _compute_holding_hours(now, paper.opened_at)
                computed_profit_usd = compute_paper_record_close_metrics(
                    paper=paper,
                    db_pos=db_pos,
                    exit_price=exit_price,
                    requested_by=requested_by,
                    closed_at=now,
                    holding_hours=holding_hrs,
                    spec=spec,
                    initial_balance=init_bal,
                )
                try:
                    from monika.application.analysis.memory.outcome_linker import OutcomeLinker

                    await OutcomeLinker(self.settings).process_closed_position(
                        session,
                        analysis_id=int(paper.analysis_id or db_pos.analysis_id),
                        pnl=paper.pnl_pct or 0.0,
                        holding_hours=paper.holding_hours or 0.0,
                        exit_reason=paper.exit_reason or "unknown",
                        defer_reflection=True,
                    )
                except Exception as e:
                    logger.debug(f"OutcomeLinker failed for paper manual-close: {e}")

        if not is_partial:
            if computed_profit_usd is None:
                computed_profit_usd = compute_paper_position_pnl_usd(
                    direction=db_pos.direction or "buy",
                    entry_price=db_pos.entry_price,
                    exit_price=exit_price,
                    volume=db_pos.volume,
                    pip_size=spec.pip_size if spec else None,
                    pip_value_per_lot=spec.pip_value_per_lot if spec else None,
                )
            if computed_profit_usd is not None:
                db_pos.pnl = (db_pos.pnl or 0.0) + computed_profit_usd
                if hasattr(db_pos, "accounting_status"):
                    db_pos.accounting_status = "ok"
            elif hasattr(db_pos, "accounting_status"):
                db_pos.accounting_status = "unreconciled_missing_deal"

        await order_store.commit_tx(tx=session)
        logger.info(f"[PAPER] Position {db_pos.id} ({db_pos.symbol}) closed via {requested_by}: {reason}")
        return {
            "success": True,
            "price": exit_price,
            "profit": computed_profit_usd,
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
        sync_store = resolve_port("execution_sync_store", ExecutionSyncStorePort)
        order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
        async with get_session() as session:
            await self.gate.pause_trading(session, f"CIRCUIT BREAKER: {reason}")
            sync_store.add_activity_log(
                category="trading",
                description=f"CIRCUIT BREAKER: {reason} (cooldown: {cooldown_seconds}s)",
                actor="execution_service",
                tx=session,
            )
            await order_store.commit_tx(tx=session)

        try:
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
            sync_store = resolve_port("execution_sync_store", ExecutionSyncStorePort)
            order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
            lock_scope_fn = getattr(order_store, "emergency_lock_scope", None)
            if hasattr(self, "effect_gate") and self.effect_gate is not None:
                self.effect_gate.request_abort(f"Kill switch activated: {reason}")

            max_retries = 3
            result: Dict[str, Any] = {"closed": 0, "failed": 0, "total": 0, "errors": []}
            adapter = getattr(self, "broker_adapter", None)
            paper_closed_count = 0
            live_closed_count = 0
            closed_paper_record_ids: set[int] = set()
            closed_paper_analysis_ids: set[int] = set()
            db_locked = is_kill_switch_db_locked_hint()
            db_paused = False

            def _lock_ctx() -> Any:
                return lock_scope_fn(1) if callable(lock_scope_fn) else nullcontext()

            # 0. CANCEL-BEFORE-FLATTEN INVARIANT (runs BEFORE any DB write lock):
            # Quiesce the orderbook by canceling all pending/resting orders FIRST.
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

                # Pause trading in DB after immediate broker liquidation (fail-fast under SQLite write lock)
                if not db_paused and not db_locked:
                    try:
                        with _lock_ctx():
                            async with get_session() as session:
                                if type(session).__module__.startswith("sqlalchemy."):
                                    await order_store.upsert_config_value("kill_switch", "true", tx=session)
                                await self.gate.pause_trading(session, f"KILL SWITCH: {reason}")
                                sync_store.add_activity_log(
                                    category="trading",
                                    description=f"KILL SWITCH: {reason}",
                                    actor="execution_service",
                                    tx=session,
                                )
                                await order_store.commit_tx(tx=session)
                        db_paused = True
                    except Exception as pause_err:
                        if not _is_db_lock_or_timeout(pause_err):
                            raise
                        db_locked = True
                        logger.error(
                            "Kill switch DB pause skipped due to write lock/timeout (broker liquidation unaffected): %s",
                            pause_err,
                        )

                # 2. Sync broker state to DB & liquidate synthetic/paper positions
                active_live_db: List[Any] = []
                if not db_locked:
                    try:
                        with _lock_ctx():
                            async with get_session() as temp_session:
                                if hasattr(self, "mt5") and hasattr(self.mt5, "sync_positions_from_mt5"):
                                    await self.mt5.sync_positions_from_mt5(temp_session)

                                if hasattr(sync_store, "cancel_pending_orders_on_kill"):
                                    await sync_store.cancel_pending_orders_on_kill(
                                        reason=reason,
                                        is_paper=True if getattr(self, "dry_run", False) else None,
                                        tx=temp_session,
                                    )

                                # Close all open paper/dry-run positions in DB
                                open_db_positions = await sync_store.list_open_positions(tx=temp_session)

                                for pos in open_db_positions:
                                    is_paper_pos = getattr(pos, "is_paper", False) or getattr(self, "dry_run", False)
                                    if is_paper_pos or not pos.mt5_ticket:
                                        close_res = await self._close_paper_position(
                                            temp_session, pos, requested_by="kill_switch", reason=reason
                                        )
                                        paper_closed_count += 1
                                        rec_id = close_res.get("paper_record_id")
                                        if rec_id is not None:
                                            closed_paper_record_ids.add(int(rec_id))
                                        ana_id = close_res.get("analysis_id") or getattr(pos, "analysis_id", None)
                                        if ana_id is not None:
                                            closed_paper_analysis_ids.add(int(ana_id))

                                await order_store.commit_tx(tx=temp_session)

                                # Check remaining live broker positions in DB
                                active_live_db = await sync_store.list_open_positions(is_paper=False, tx=temp_session)
                    except Exception as sync_err:
                        if not _is_db_lock_or_timeout(sync_err):
                            raise
                        db_locked = True
                        active_live_db = []
                        logger.error(
                            "Kill switch DB position sync skipped due to write lock/timeout: %s",
                            sync_err,
                        )

                if result.get("failed", 0) == 0 and not active_live_db:
                    break
                logger.warning(
                    f"Kill switch attempt {attempt + 1} failed or DB still has open positions. Retrying in 1s..."
                )
                await asyncio.sleep(1.0)

            # 3. Clean up any remaining orphaned PaperTradeRecord rows
            if not db_locked:
                paper_closed_count, paper_db_locked = await cleanup_orphaned_paper_trades_on_kill(
                    get_session_fn=get_session,
                    lock_ctx_fn=_lock_ctx,
                    sync_store=sync_store,
                    order_store=order_store,
                    settings=self.settings,
                    closed_paper_record_ids=closed_paper_record_ids,
                    closed_paper_analysis_ids=closed_paper_analysis_ids,
                    paper_closed_count=paper_closed_count,
                    compute_holding_hours_fn=_compute_holding_hours,
                    logger=logger,
                )
                db_locked = db_locked or paper_db_locked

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
            if not db_locked:
                await sync_kill_switch_db_audit(
                    get_session_fn=get_session,
                    safe_commit_fn=safe_commit,
                    lock_ctx_fn=_lock_ctx,
                    sync_store=sync_store,
                    order_store=order_store,
                    reason=reason,
                    result=result,
                    total_closed=total_closed,
                    live_closed_count=live_closed_count,
                    paper_closed_count=paper_closed_count,
                    failed_cnt=failed_cnt,
                    total_cnt=total_cnt,
                    logger=logger,
                )

            # 6. Final verification - alert if any live agent positions remain on broker
            if result.get("failed", 0) > 0:
                await asyncio.sleep(2)
            if result.get("total", 0) > 0 or result.get("failed", 0) > 0:
                if adapter and hasattr(adapter, "get_open_positions"):
                    remaining_positions = await adapter.get_open_positions()
                elif hasattr(self, "mt5") and hasattr(self.mt5, "get_open_positions"):
                    remaining_positions = await self.mt5.get_open_positions()
                else:
                    remaining_positions = []
                configured_magic = int(resolve_mt5_magic(self.settings) or 20250101)
                agent_positions = [p for p in remaining_positions if p.get("magic") == configured_magic]
                if agent_positions:
                    logger.critical(
                        f"Kill switch: {len(agent_positions)} positions STILL OPEN after {max_retries} retries!"
                    )
                    try:
                        await AgentNotifier().send_critical(
                            f"[DARURAT] KILL SWITCH INCOMPLETE\n"
                            f"{len(agent_positions)} posisi masih terbuka!\n"
                            f"Tutup manual segera: {[p['ticket'] for p in agent_positions]}"
                        )
                    except Exception as notif_err:
                        logger.error(f"Failed to send kill switch incomplete alert: {notif_err}")

            logger.critical(f"Kill switch complete: {total_closed}/{total_cnt} positions closed")

            try:
                notifier = AgentNotifier()
                await notifier.send_critical(
                    f"[STOP] <b>KILL SWITCH COMPLETE</b>\n"
                    f"Closed: {total_closed}/{total_cnt} (live={live_closed_count}, paper={paper_closed_count})\n"
                    f"Reason: {reason}"
                )
            except Exception as e:
                logger.error(f"Failed to notify kill switch completion: {e}")

            return result

    async def resume_trading(self, session: Optional[object] = None, requested_by: str = "operator") -> dict:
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

        sync_store = resolve_port("execution_sync_store", ExecutionSyncStorePort)

        async def _do_resume(sess: object):
            if hasattr(self, "gate") and self.gate is not None:
                await self.gate.resume_trading(sess, allow_clear_emergency=True, clear_disk_flag=True)

            # Ensure all flags are cleared in SystemConfig
            await sync_store.clear_pause_and_kill_configs(
                ("kill_switch", "manual_trading_paused", "trading_paused", "system_paused"),
                tx=sess,
            )

            sync_store.add_activity_log(
                category="trading",
                description=f"Trading resumed by {requested_by}: all pause & kill flags cleared, EffectGate reset.",
                actor=requested_by,
                tx=sess,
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
        sync_store = resolve_port("execution_sync_store", ExecutionSyncStorePort)
        async with get_session() as session:
            db_positions = await sync_store.list_open_positions(symbol=symbol, tx=session)
            for db_pos in db_positions:
                if getattr(db_pos, "is_paper", False):
                    pnl = float(db_pos.pnl or 0.0)
                    if filter_type == "profit_only" and pnl <= 0:
                        continue
                    if filter_type == "loss_only" and pnl >= 0:
                        continue
                    await self._close_paper_position(session, db_pos, requested_by=requested_by, reason=reason)
                    closed_tickets.append(f"paper_{db_pos.id}")

        return {
            "success": len(failed_tickets) == 0,
            "filter": filter_type,
            "closed_count": len(closed_tickets),
            "failed_count": len(failed_tickets),
            "closed_tickets": closed_tickets,
            "failed_tickets": failed_tickets,
            "errors": errors,
        }


EmergencyManagerMixin = EmergencyManagerComponent
