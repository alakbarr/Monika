# ==============================================================================
# File: execution/service/position_synchronizer.py
# ==============================================================================

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import math
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple
import uuid

from monika.application.analysis.memory._outbox_enqueue_helper import enqueue_position_close_safe
from monika.core.container import resolve_port
from monika.application.execution.service._position_breakeven_reconciler import (
    apply_immediate_breakeven as _apply_immediate_breakeven_helper,
    reconcile_inflight_orders as _reconcile_inflight_orders_helper,
)
from monika.application.execution.service.base import _ExecutionServiceBase
from monika.application.execution.service.order_lifecycle_service import OrderLifecycleService
import monika.core.primitives.clock as clock
from monika.domain.entities.order_status import OrderStatus
from monika.domain.entities.payload_contracts import BreakevenActionResult
from monika.domain.ports.broker_gateway_port import BrokerGatewayPort
from monika.domain.ports.execution_store_port import (
    ExecutionOrderStorePort,
    ExecutionSyncStorePort,
    PositionRecordView,
)
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.risk.position_math import quantize_price
from monika.domain.risk.position_sizing import PositionSizer, SizingResult, get_instrument_spec
from monika.domain.risk.risk_gate import RiskGate

# Standard MetaTrader 5 deal reason codes (avoids direct C-ABI module import in application layer)
DEAL_REASON_SL = 4
DEAL_REASON_TP = 5

logger = logging.getLogger("TradingAgent.ExecutionService.PositionSynchronizer")
_EXPORTED_SEAMS = (
    dataclass,
    sys,
    time,
    uuid,
    Dict,
    List,
    Tuple,
    OrderLifecycleService,
    clock,
    OrderStatus,
    quantize_price,
    PositionSizer,
    SizingResult,
    get_instrument_spec,
    RiskGate,
)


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


class PositionSynchronizerComponent(_ExecutionServiceBase):
    """Mixin untuk rekonsiliasi posisi MT5 dengan database lokal dan modifikasi SL/TP."""

    async def sync_positions_from_mt5(self, session: Optional[object] = None) -> dict:
        """Sinkronisasi posisi dari MT5 ke DB lokal dengan dukungan partial close."""
        if session is not None:
            return await self.mt5.sync_positions_from_mt5(session)
        return await self.sync_positions()

    async def sync_positions(self) -> dict:
        """Sinkronisasi posisi terbuka antara MT5 dan DB lokal."""
        sync_store = resolve_port("execution_sync_store", ExecutionSyncStorePort)
        order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
        broker_gateway = resolve_port("broker_gateway_port", BrokerGatewayPort)
        async with get_session() as session:
            result = await self.mt5.sync_positions_from_mt5(session)

            # Reconcile partial close volume / lots
            try:
                open_positions = await self.mt5.get_open_positions() if hasattr(self.mt5, "get_open_positions") else []
                mt5_by_ticket = {p.get("ticket"): p for p in open_positions if isinstance(p, dict) and "ticket" in p}
                db_open = await sync_store.list_open_positions(is_paper=False, tx=session)
                for db_pos in db_open:
                    if db_pos.mt5_ticket and db_pos.mt5_ticket in mt5_by_ticket:
                        raw_p = mt5_by_ticket[db_pos.mt5_ticket]
                        mt5_vol = float(
                            raw_p.get("volume", 0.0) if isinstance(raw_p, dict) else getattr(raw_p, "volume", 0.0)
                        )
                        current_vol = float(getattr(db_pos, "volume", 0.0) or 0.0)
                        if mt5_vol != current_vol:
                            new_status = "closed" if mt5_vol == 0 else None
                            await sync_store.update_position_volume_by_ticket(
                                int(db_pos.mt5_ticket),
                                volume=mt5_vol,
                                status=new_status,
                                tx=session,
                            )
                await order_store.commit_tx(tx=session)
            except Exception as e:
                logger.warning(f"Error checking partial close volumes: {e}")

            if result.get("closed_positions"):
                for pos in result["closed_positions"]:
                    reason = getattr(pos, "_mt5_close_reason", None)
                    if reason == DEAL_REASON_SL:
                        logger.warning(f"STOP LOSS HIT for ticket {pos.mt5_ticket}. PnL: {pos.pnl}")
                        await self._handle_stop_loss_hit(session, pos)
                    elif reason == DEAL_REASON_TP:
                        logger.info(f"TAKE PROFIT HIT for ticket {pos.mt5_ticket}. PnL: {pos.pnl}")

                    # RC-32: Claim open->closed atomically before updating daily RiskState or TradeOutcome
                    claimed_close = True
                    if getattr(pos, "id", None) is not None:
                        claim_fn = getattr(sync_store, "claim_position_closed", None)
                        if callable(claim_fn):
                            try:
                                import inspect as _inspect

                                claim_res = claim_fn(
                                    int(pos.id),
                                    closed_at=pos.closed_at or clock.now(),
                                    exit_price=getattr(pos, "exit_price", None),
                                    exit_reason=getattr(pos, "exit_reason", None),
                                    pnl=getattr(pos, "pnl", None),
                                    accounting_status=getattr(pos, "accounting_status", None),
                                    tx=session,
                                )
                                claimed_close = bool(await claim_res if _inspect.isawaitable(claim_res) else claim_res)
                            except Exception as claim_err:
                                logger.error(
                                    "[Sync] Failed atomic close claim for position id=%s ticket=%s (failing closed): %s",
                                    getattr(pos, "id", None),
                                    pos.mt5_ticket,
                                    claim_err,
                                )
                                claimed_close = False
                    if not claimed_close:
                        logger.info(
                            "[Sync] Skipping duplicate close accounting for position id=%s ticket=%s (already claimed)",
                            getattr(pos, "id", None),
                            pos.mt5_ticket,
                        )
                        continue

                    # Update risk state for ALL natural closures (SL/TP/other)
                    if pos.pnl is not None:
                        try:
                            equity = None
                            try:
                                acct = await self.mt5.get_account_info()
                                equity = acct.get("equity") if acct else None
                            except Exception as exc:
                                logger.debug(
                                    "Account equity lookup failed after natural close %s: %s", pos.mt5_ticket, exc
                                )
                            if hasattr(self, "gate") and self.gate:
                                from monika.domain.market.session_info import get_trading_day_start

                                now_utc = clock.now()
                                if now_utc.tzinfo is None:
                                    now_utc = now_utc.replace(tzinfo=timezone.utc)
                                today_start = get_trading_day_start(getattr(self, "settings", None), now=now_utc)
                                closed_ref = pos.closed_at
                                if closed_ref is not None and closed_ref.tzinfo is None:
                                    closed_ref = closed_ref.replace(tzinfo=timezone.utc)
                                eff_delta = pos.pnl if (closed_ref is None or closed_ref >= today_start) else 0.0
                                await self.gate.update_risk_state(session, pnl_delta=eff_delta, equity=equity)
                        except Exception as e:
                            logger.error(f"Failed to update risk state after natural close {pos.mt5_ticket}: {e}")

                    try:
                        holding_duration: Optional[float] = None
                        o_dt = pos.opened_at
                        c_dt = pos.closed_at
                        if o_dt is not None and c_dt is not None:
                            o_utc = o_dt if o_dt.tzinfo is not None else o_dt.replace(tzinfo=timezone.utc)
                            c_utc = c_dt if c_dt.tzinfo is not None else c_dt.replace(tzinfo=timezone.utc)
                            holding_duration = max(0.0, (c_utc - o_utc).total_seconds() / 3600.0)

                        related_analysis = (
                            await sync_store.find_latest_related_analysis(
                                pos.symbol,
                                opened_at=pos.opened_at,
                                tx=session,
                            )
                            if pos.opened_at is not None
                            else None
                        )

                        exit_price = getattr(pos, "_mt5_exit_price", None)
                        if not exit_price:
                            spec = self.sizer._get_instrument_spec(pos.symbol)
                            contract_size = getattr(spec, "contract_size", 100000.0) if spec else 100000.0
                            vol = pos.volume or 0.1
                            dir_sign = 1.0 if (pos.direction or "").lower() == "buy" else -1.0
                            price_delta = (
                                ((pos.pnl or 0.0) / (vol * contract_size)) * dir_sign
                                if (vol * contract_size) > 0
                                else 0.0
                            )
                            exit_price = pos.entry_price + price_delta

                        pos_comment = (getattr(pos, "comment", None) or "").lower()
                        if reason == DEAL_REASON_SL:
                            exit_reason_mapped = "sl_hit"
                        elif reason == DEAL_REASON_TP:
                            exit_reason_mapped = "tp_hit"
                        elif "trailing" in pos_comment or "trail" in pos_comment:
                            exit_reason_mapped = "trailing_sl"
                        elif "breakeven" in pos_comment or re.search(r"(?:^|[^a-z])be(?:$|[^a-z])", pos_comment):
                            exit_reason_mapped = "breakeven_sl"
                        elif "partial" in pos_comment:
                            exit_reason_mapped = "partial_tp"
                        else:
                            exit_reason_mapped = "other"

                        sync_store.add_trade_outcome(
                            {
                                "analysis_id": related_analysis.analysis_id if related_analysis else None,
                                "position_id": pos.id,
                                "symbol": pos.symbol,
                                "direction": pos.direction,
                                "entry_price": pos.entry_price,
                                "exit_price": exit_price,
                                "stop_loss": pos.sl,
                                "take_profit": pos.tp,
                                "pnl_usd": pos.pnl,
                                "confluence_score": related_analysis.confluence_score if related_analysis else None,
                                "priced_in_score": related_analysis.priced_in_score if related_analysis else None,
                                "analysis_confidence": related_analysis.confidence if related_analysis else None,
                                "opened_at": pos.opened_at,
                                "closed_at": pos.closed_at,
                                "holding_hours": holding_duration,
                                "was_profitable": (pos.pnl or 0) > 0,
                                "exit_reason": exit_reason_mapped,
                                "was_debate_modified": related_analysis.was_debate_modified
                                if related_analysis
                                else False,
                                "decision_source": related_analysis.decision_source if related_analysis else None,
                            },
                            tx=session,
                        )
                        is_partial_sync = exit_reason_mapped == "partial_tp"
                        await enqueue_position_close_safe(
                            pos,
                            "position_synchronizer",
                            exit_reason_mapped,
                            partial=is_partial_sync,
                            exit_price=exit_price,
                            tx=session,
                        )
                        await order_store.commit_tx(tx=session)

                        if related_analysis and related_analysis.analysis_id:
                            # Non-blocking async background task to decouple reflection latency from position sync hot-path
                            async def _bg_link_outcome(an_id: int, pnl_val: float, h_hours: float, ex_reason: str):
                                try:
                                    async with get_session() as bg_sess:
                                        from monika.application.analysis.memory.outcome_linker import OutcomeLinker

                                        await OutcomeLinker().process_closed_position(
                                            bg_sess,
                                            analysis_id=an_id,
                                            pnl=pnl_val,
                                            holding_hours=h_hours,
                                            exit_reason=ex_reason,
                                        )
                                except Exception as linker_err:
                                    logger.debug(f"Background OutcomeLinker failed for analysis {an_id}: {linker_err}")

                            bg_task = asyncio.create_task(
                                _bg_link_outcome(
                                    related_analysis.analysis_id,
                                    pos.pnl or 0.0,
                                    holding_duration or 0.0,
                                    "sl_hit"
                                    if reason == DEAL_REASON_SL
                                    else ("tp_hit" if reason == DEAL_REASON_TP else "other"),
                                )
                            )
                            if not hasattr(self, "_bg_tasks"):
                                self._bg_tasks = set()
                            self._bg_tasks.add(bg_task)

                            def _on_bg_done(t: asyncio.Task[Any]) -> None:
                                self._bg_tasks.discard(t)

                            bg_task.add_done_callback(_on_bg_done)

                        # Update trade trajectory outcome for learning loop
                        try:
                            from monika.application.benchmark.trade_trajectory_logger import TradeTrajectoryLogger

                            TradeTrajectoryLogger().update_trajectory_outcome(
                                ticket=pos.mt5_ticket,
                                symbol=pos.symbol,
                                pnl_usd=pos.pnl,
                                reflection_tags=[exit_reason_mapped],
                            )
                        except Exception as traj_err:
                            logger.debug(f"Trajectory outcome update non-fatal: {traj_err}")
                    except Exception as e:
                        logger.debug(f"Failed to log trade outcome (non-fatal): {e}")

                closed_in_db = len(result["closed_positions"])
                await self._check_ea_stale_after_closes(broker_gateway, closed_in_db)

            await self._sync_cppi_after_closes(result.get("closed_positions") or [])
            return result

    async def _check_ea_stale_after_closes(self, broker_gateway: Any, closed_in_db: int) -> None:
        try:
            mt5_common = self.settings.get("execution", {}).get("mt5_common_dir")
            ea_alive, stale_seconds = broker_gateway.health.check_watchdog_alive_for_path(mt5_common)
            if not ea_alive and stale_seconds > 0 and closed_in_db > 0:
                logger.critical(
                    f"EA heartbeat is stale ({stale_seconds}s)! "
                    f"{closed_in_db} positions closed outside system — EA dead-man switch may have triggered!"
                )
                try:
                    await AgentNotifier().send_critical(
                        f"[DARURAT] <b>EA Dead-Man Switch Suspected</b>\n"
                        f"{closed_in_db} position(s) closed outside system control.\n"
                        f"EA heartbeat stale: {stale_seconds}s\n"
                        f"Manual verification required immediately!"
                    )
                except Exception as exc:
                    logger.debug("EA dead-man switch critical alert failed: %s", exc)
        except Exception as e:
            logger.debug(f"EA heartbeat check in sync failed (non-fatal): {e}")

    async def _sync_cppi_after_closes(self, closed_positions: list[Any]) -> None:
        if not closed_positions:
            return
        try:
            from monika.application.scheduler.cppi_nav_sync import refresh_cppi_nav_state

            await refresh_cppi_nav_state(is_paper=False, mt5_client=self.mt5)
        except Exception as cppi_sync_err:
            logger.debug(f"Post-fill CPPI NAV refresh skipped (non-fatal): {cppi_sync_err}")

    async def _handle_stop_loss_hit(self, session: object, position: PositionRecordView):
        logger.warning(f"SL Hit detected for {position.symbol}. Ticket: {position.mt5_ticket}")

        # Hanya set per-symbol cooldown, TIDAK pause global
        cooldown_hours = self.settings.get("trading", {}).get("risk", {}).get("post_sl_cooldown_hours", 6)

        # Cek berapa SL hits hari ini (live + paper)
        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0)
        sync_store = resolve_port("execution_sync_store", ExecutionSyncStorePort)
        today_sl_hits = await sync_store.count_today_sl_hits(today_start=today_start, tx=session)

        # Pause global jika ada 3+ SL hits dalam sehari (isolate Council SL hits from Quant in hybrid mode)
        from monika.core.risk.quant_scorecard import is_macro_council_source

        from monika.core.config.trading_mode import resolve_trading_mode

        max_daily_sl = self.settings.get("trading", {}).get("risk", {}).get("max_daily_sl_hits", 3)
        pause_on_limit = resolve_trading_mode(self.settings).pause_system_on_daily_sl_limit
        is_auto_execute = self.settings.get("trading", {}).get("auto_execute", False)
        decision_mode = str(self.settings.get("trading", {}).get("decision_mode") or "").strip().lower()
        is_council_pos = is_macro_council_source(
            getattr(position, "source_strategy_id", None),
            getattr(position, "decision_source", None),
        )

        if today_sl_hits >= max_daily_sl:
            if decision_mode == "hybrid" and is_council_pos:
                logger.warning(
                    f"[MacroCouncil] Daily SL hit count {today_sl_hits}/{max_daily_sl} isolated from global hybrid pause "
                    f"(Quant CORE-2 unaffected; RiskGate per-symbol cooldown & DD caps govern)."
                )
            elif is_auto_execute or pause_on_limit:
                await self.gate.pause_trading(
                    session=session, reason=f"Auto-paused: {today_sl_hits} SL hits today (limit: {max_daily_sl})"
                )
                logger.critical(f"Global trading pause: {today_sl_hits} SL hits today")
            else:
                logger.warning(
                    f"[PaperTrading] Daily SL hit threshold reached: {today_sl_hits}/{max_daily_sl}. "
                    f"System pause bypassed due to paper_trading.pause_system_on_daily_sl_limit=false."
                )

        # Notify tanpa pause global
        try:
            await AgentNotifier().send_warning(
                f"[PERINGATAN] <b>STOP LOSS HIT</b>\nSymbol: {position.symbol}\nTicket: {position.mt5_ticket}\nPnL: {position.pnl}\n"
                f"Per-symbol cooldown: {cooldown_hours}h (risk gate will handle)"
            )
        except Exception as e:
            logger.error(f"Failed to notify SL hit: {e}")

    async def modify_position_sl_tp(
        self,
        ticket: int,
        sl: Optional[float] = None,
        tp: Optional[float] = None,
        requested_by: str = "system",
        allow_sl_widen: bool = False,
    ) -> dict:
        """Modifikasi SL/TP pada posisi yang terbuka (dengan penjaga SL monotonik fail-closed)."""
        if sl is not None and (not math.isfinite(float(sl)) or float(sl) <= 0.0):
            return {"success": False, "error": f"Invalid non-finite/non-positive SL={sl} (fail-closed)"}
        if tp is not None and (not math.isfinite(float(tp)) or float(tp) <= 0.0):
            return {"success": False, "error": f"Invalid non-finite/non-positive TP={tp} (fail-closed)"}

        if hasattr(self, "_closing_tickets") and ticket in self._closing_tickets:
            logger.warning(f"Position {ticket} modification rejected: close in progress")
            return {"success": False, "error": f"Position {ticket} is currently closing"}

        from monika.application.execution.service._ticket_lock_bridge import acquire_ticket_lock

        async with acquire_ticket_lock(self, int(ticket), is_paper=bool(getattr(self, "dry_run", False))):
            if hasattr(self, "_closing_tickets") and ticket in self._closing_tickets:
                logger.warning(f"Position {ticket} modification rejected: close in progress")
                return {"success": False, "error": f"Position {ticket} is currently closing"}

            sync_store = resolve_port("execution_sync_store", ExecutionSyncStorePort)
            order_store = resolve_port("execution_order_store", ExecutionOrderStorePort)
            async with get_session() as session:
                db_pos = await sync_store.get_position_by_ticket(ticket, tx=session)
                if db_pos and db_pos.status == "closed":
                    return {"success": False, "error": f"Position {ticket} already closed"}

                if db_pos and sl is not None and not allow_sl_widen and db_pos.sl is not None:
                    cur_sl = float(db_pos.sl)
                    if math.isfinite(cur_sl) and cur_sl > 0.0:
                        pos_dir = str(getattr(db_pos, "direction", "") or "").lower()
                        if pos_dir == "buy" and float(sl) < (cur_sl - 1e-9):
                            logger.warning(
                                "[MonotonicSL] Rejected BUY SL downgrade on ticket=%s: %s -> %s",
                                ticket,
                                cur_sl,
                                sl,
                            )
                            return {
                                "success": False,
                                "error": f"Monotonic SL guard rejected BUY SL downgrade ({cur_sl} -> {sl})",
                            }
                        if pos_dir == "sell" and float(sl) > (cur_sl + 1e-9):
                            logger.warning(
                                "[MonotonicSL] Rejected SELL SL downgrade on ticket=%s: %s -> %s",
                                ticket,
                                cur_sl,
                                sl,
                            )
                            return {
                                "success": False,
                                "error": f"Monotonic SL guard rejected SELL SL downgrade ({cur_sl} -> {sl})",
                            }

                if db_pos and getattr(db_pos, "is_paper", False):
                    if sl is not None:
                        db_pos.sl = sl
                    if tp is not None:
                        db_pos.tp = tp
                    if db_pos.analysis_id and sl is not None:
                        from monika.application.analytics.paper_tracker import PaperTracker

                        await PaperTracker(self.settings).update_paper_trade_sl(session, db_pos.analysis_id, sl)
                    await order_store.commit_tx(tx=session)
                    return {"success": True, "paper": True}

            effect_gate = getattr(self, "effect_gate", None)
            if effect_gate is not None and getattr(effect_gate, "is_aborted", False):
                return {"success": False, "error": f"EffectGate aborted modification for ticket {ticket}"}

            throttler = getattr(self, "rate_throttler", None)
            if throttler is not None:
                throttle_verdict = await throttler.acquire()
                if not throttle_verdict.allowed:
                    logger.warning(
                        f"[RateThrottler] Position modification throttled for ticket {ticket}: {throttle_verdict.reason}"
                    )
                    return {
                        "success": False,
                        "error": f"Position modification rate throttled: {throttle_verdict.reason}",
                        "retcode": 10027,
                        "retry_after": throttle_verdict.retry_after,
                    }

            adapter = getattr(self, "broker_adapter", None)
            try:
                async with asyncio.timeout(10.0):
                    if adapter is not None and hasattr(adapter, "modify_position"):
                        result = await adapter.modify_position(ticket, sl=sl, tp=tp)
                    else:
                        result = await self.mt5.modify_position(ticket, sl=sl, tp=tp)
            except TimeoutError:
                return {"success": False, "error": f"Position modification timed out after 10.0s for ticket {ticket}"}

            # RC-18: Persist SL/TP & OrderLog INSIDE ticket_lock to preserve Monotonic SL Guard
            async with get_session() as session:
                pos_symbol = "UNKNOWN"
                db_pos = await sync_store.get_position_by_ticket(ticket, tx=session)
                if result.get("success"):
                    if db_pos:
                        pos_symbol = db_pos.symbol or "UNKNOWN"
                        if sl is not None:
                            db_pos.sl = sl
                        if tp is not None:
                            db_pos.tp = tp
                elif db_pos and db_pos.symbol:
                    pos_symbol = db_pos.symbol

                sync_store.add_order_log(
                    action="modify",
                    symbol=pos_symbol,
                    params_json=json.dumps({"ticket": ticket, "sl": sl, "tp": tp}),
                    requested_by=requested_by,
                    approved_by="execution_service" if result.get("success") else "REJECTED",
                    result_json=json.dumps(result),
                    tx=session,
                )
                await order_store.commit_tx(tx=session)
            return result

    async def apply_immediate_breakeven(
        self,
        only_profit: bool = True,
        symbol: Optional[str] = None,
        requested_by: str = "user_chat",
        ticket: Optional[int] = None,
    ) -> BreakevenActionResult:
        return await _apply_immediate_breakeven_helper(
            self, only_profit=only_profit, symbol=symbol, requested_by=requested_by, ticket=ticket
        )

    async def reconcile_inflight_orders(
        self,
        *,
        cold_boot: bool = False,
        inflight_grace_seconds: float = 30.0,
    ) -> dict:
        return await _reconcile_inflight_orders_helper(
            self,
            cold_boot=cold_boot,
            inflight_grace_seconds=inflight_grace_seconds,
        )


PositionSynchronizerMixin = PositionSynchronizerComponent
