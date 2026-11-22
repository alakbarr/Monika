# ==============================================================================
# File: execution/service/position_synchronizer.py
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
from monika.application.execution.service.order_lifecycle_service import OrderLifecycleService
from monika.domain.risk.position_math import quantize_price
from monika.domain.risk.position_sizing import PositionSizer, SizingResult, get_instrument_spec
from monika.domain.risk.risk_gate import RiskGate
from monika.infrastructure.brokers.broker_adapter import BrokerAdapter, MT5LiveAdapter
from monika.infrastructure.brokers.mt5.client import MT5Client

# Standard MetaTrader 5 deal reason codes (avoids direct C-ABI module import in application layer)
DEAL_REASON_SL = 4
DEAL_REASON_TP = 5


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

logger = logging.getLogger("TradingAgent.ExecutionService.PositionSynchronizer")


class PositionSynchronizerMixin(_ExecutionServiceMixinBase):
    """Mixin untuk rekonsiliasi posisi MT5 dengan database lokal dan modifikasi SL/TP."""

    async def sync_positions_from_mt5(self, session: Optional[AsyncSession] = None) -> dict:
        """Sinkronisasi posisi dari MT5 ke DB lokal dengan dukungan partial close."""
        if session is not None:
            return await self.mt5.sync_positions_from_mt5(session)
        return await self.sync_positions()

    async def sync_positions(self) -> dict:
        """Sinkronisasi posisi terbuka antara MT5 dan DB lokal."""
        async with get_session() as session:
            result = await self.mt5.sync_positions_from_mt5(session)

            # Reconcile partial close volume / lots
            try:
                from monika.infrastructure.database.repositories.position_repository import PositionRepository

                pos_repo = PositionRepository(session)
                open_positions = await self.mt5.get_open_positions() if hasattr(self.mt5, "get_open_positions") else []
                mt5_by_ticket = {p.get("ticket"): p for p in open_positions if isinstance(p, dict) and "ticket" in p}
                db_open = await pos_repo.get_open_positions(is_paper=False)
                for db_pos in db_open:
                    if db_pos.mt5_ticket and db_pos.mt5_ticket in mt5_by_ticket:
                        raw_p = mt5_by_ticket[db_pos.mt5_ticket]
                        mt5_vol = float(
                            raw_p.get("volume", 0.0) if isinstance(raw_p, dict) else getattr(raw_p, "volume", 0.0)
                        )
                        current_vol = float(getattr(db_pos, "volume", 0.0) or 0.0)
                        if mt5_vol != current_vol:
                            new_status = "closed" if mt5_vol == 0 else None
                            await pos_repo.update_volume(ticket=db_pos.mt5_ticket, volume=mt5_vol, status=new_status)
                await session.commit()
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

                    # Update risk state for ALL natural closures (SL/TP/other)
                    if pos.pnl is not None:
                        try:
                            equity = None
                            try:
                                acct = await self.mt5.get_account_info()
                                equity = acct.get("equity") if acct else None
                            except Exception:
                                logging.getLogger("monika.suppressed").debug("suppressed")
                            if hasattr(self, "gate") and self.gate:
                                await self.gate.update_risk_state(session, pnl_delta=pos.pnl, equity=equity)
                        except Exception as e:
                            logger.error(f"Failed to update risk state after natural close {pos.mt5_ticket}: {e}")

                    try:
                        holding_duration: Optional[float] = None
                        o_dt = pos.opened_at
                        c_dt = pos.closed_at
                        if o_dt is not None and c_dt is not None:
                            holding_duration = max(0.0, (c_dt - o_dt).total_seconds() / 3600.0)

                        from monika.infrastructure.database.models import AssetAnalysis, TradeOutcome

                        related_analysis = (
                            await session.execute(
                                select(AssetAnalysis)
                                .where(AssetAnalysis.symbol == pos.symbol)
                                .where(AssetAnalysis.generated_at <= pos.opened_at)
                                .where(AssetAnalysis.decision.in_(["buy", "sell"]))
                                .order_by(AssetAnalysis.generated_at.desc())
                                .limit(1)
                            )
                        ).scalar_one_or_none()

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
                        elif "breakeven" in pos_comment or "be" in pos_comment:
                            exit_reason_mapped = "breakeven_sl"
                        elif "partial" in pos_comment:
                            exit_reason_mapped = "partial_tp"
                        else:
                            exit_reason_mapped = "other"

                        outcome = TradeOutcome(
                            analysis_id=related_analysis.id if related_analysis else None,
                            position_id=pos.id,
                            symbol=pos.symbol,
                            direction=pos.direction,
                            entry_price=pos.entry_price,
                            exit_price=exit_price,
                            stop_loss=pos.sl,
                            take_profit=pos.tp,
                            pnl_usd=pos.pnl,
                            confluence_score=related_analysis.confluence_score if related_analysis else None,
                            priced_in_score=related_analysis.priced_in_score if related_analysis else None,
                            analysis_confidence=related_analysis.confidence if related_analysis else None,
                            opened_at=pos.opened_at,
                            closed_at=pos.closed_at,
                            holding_hours=holding_duration,
                            was_profitable=(pos.pnl or 0) > 0,
                            exit_reason=exit_reason_mapped,
                            was_debate_modified=bool(getattr(related_analysis, "was_debate_modified", False))
                            if related_analysis
                            else False,
                            decision_source=getattr(related_analysis, "decision_source", None)
                            if related_analysis
                            else None,
                        )
                        session.add(outcome)
                        await session.commit()

                        if related_analysis and related_analysis.id:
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
                                    related_analysis.id,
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
                                if not t.cancelled() and t.exception() is not None:
                                    logger.error("Background OutcomeLinker task failed: %s", t.exception())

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
                # Check if EA might have closed positions (heartbeat stale)
                try:
                    from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import HeartbeatManager

                    mt5_common = self.settings.get("execution", {}).get("mt5_common_dir")
                    hb_mgr = HeartbeatManager(mt5_common_path=mt5_common)
                    ea_alive, stale_seconds = hb_mgr.check_ea_alive()
                    if not ea_alive and stale_seconds > 0 and closed_in_db > 0:
                        logger.critical(
                            f"EA heartbeat is stale ({stale_seconds}s)! "
                            f"{closed_in_db} positions closed outside system — EA dead-man switch may have triggered!"
                        )
                        try:
                            from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                            await AgentNotifier().send_critical(
                                f"[DARURAT] <b>EA Dead-Man Switch Suspected</b>\n"
                                f"{closed_in_db} position(s) closed outside system control.\n"
                                f"EA heartbeat stale: {stale_seconds}s\n"
                                f"Manual verification required immediately!"
                            )
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
                except Exception as e:
                    logger.debug(f"EA heartbeat check in sync failed (non-fatal): {e}")

            return result

    async def _handle_stop_loss_hit(self, session: AsyncSession, position: Position):
        logger.warning(f"SL Hit detected for {position.symbol}. Ticket: {position.mt5_ticket}")

        # Hanya set per-symbol cooldown, TIDAK pause global
        cooldown_hours = self.settings.get("trading", {}).get("risk", {}).get("post_sl_cooldown_hours", 6)

        # Cek berapa SL hits hari ini (live + paper)
        today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0)
        from sqlalchemy import func, select

        from monika.infrastructure.database.models import PaperTradeRecord, TradeOutcome

        paper_sl_hits = (
            await session.execute(
                select(func.count(PaperTradeRecord.id))
                .where(PaperTradeRecord.closed_at >= today_start)
                .where(PaperTradeRecord.exit_reason == "sl_hit")
            )
        ).scalar_one_or_none() or 0
        live_sl_hits = (
            await session.execute(
                select(func.count(TradeOutcome.id))
                .where(TradeOutcome.closed_at >= today_start)
                .where(TradeOutcome.exit_reason == "sl_hit")
            )
        ).scalar_one_or_none() or 0
        today_sl_hits = paper_sl_hits + live_sl_hits

        # Pause global jika ada 3+ SL hits dalam sehari
        max_daily_sl = self.settings.get("trading", {}).get("risk", {}).get("max_daily_sl_hits", 3)
        paper_cfg = self.settings.get("trading", {}).get("paper_trading", {})
        pause_on_limit = paper_cfg.get("pause_system_on_daily_sl_limit", False)
        is_auto_execute = self.settings.get("trading", {}).get("auto_execute", False)

        if today_sl_hits >= max_daily_sl:
            if is_auto_execute or pause_on_limit:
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
            from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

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

        ticket_lock = self.get_ticket_lock(ticket) if hasattr(self, "get_ticket_lock") else None
        async with ticket_lock if ticket_lock is not None else asyncio.Lock():
            if hasattr(self, "_closing_tickets") and ticket in self._closing_tickets:
                logger.warning(f"Position {ticket} modification rejected: close in progress")
                return {"success": False, "error": f"Position {ticket} is currently closing"}

            async with get_session() as session:
                db_pos = (
                    await session.execute(select(Position).where(Position.mt5_ticket == ticket))
                ).scalar_one_or_none()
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
                    await session.commit()
                    return {"success": True, "paper": True}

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
            if adapter is not None and hasattr(adapter, "modify_position"):
                result = await adapter.modify_position(ticket, sl=sl, tp=tp)
            else:
                result = await self.mt5.modify_position(ticket, sl=sl, tp=tp)
        async with get_session() as session:
            pos_symbol = "UNKNOWN"
            if result.get("success"):
                db_pos = (
                    await session.execute(select(Position).where(Position.mt5_ticket == ticket))
                ).scalar_one_or_none()
                if db_pos:
                    pos_symbol = db_pos.symbol or "UNKNOWN"
                    if sl is not None:
                        db_pos.sl = sl
                    if tp is not None:
                        db_pos.tp = tp
            else:
                db_pos = (
                    await session.execute(select(Position).where(Position.mt5_ticket == ticket))
                ).scalar_one_or_none()
                if db_pos and db_pos.symbol:
                    pos_symbol = db_pos.symbol

            session.add(
                OrderLog(
                    action="modify",
                    symbol=pos_symbol,
                    params_json=json.dumps({"ticket": ticket, "sl": sl, "tp": tp}),
                    requested_by=requested_by,
                    approved_by="execution_service" if result.get("success") else "REJECTED",
                    result=json.dumps(result),
                )
            )
            await session.commit()
        return result

    async def apply_immediate_breakeven(
        self,
        only_profit: bool = True,
        symbol: Optional[str] = None,
        requested_by: str = "user_chat",
        ticket: Optional[int] = None,
    ) -> dict:
        """
        Moves Stop Loss to entry price (Breakeven) on open positions.
        Used for 'secure positions' / 'amankan posisi' / 'tarik SL ke BE'.
        """
        async with get_session() as session:
            stmt = select(Position).where(Position.status == "open")
            if symbol:
                stmt = stmt.where(Position.symbol == symbol.strip().upper())
            if ticket is not None:
                stmt = stmt.where((Position.mt5_ticket == ticket) | (Position.id == ticket))
            positions = (await session.execute(stmt)).scalars().all()

            if not positions:
                return {"success": True, "updated_count": 0, "message": "No open positions found to secure."}

            updated = []
            skipped = []

            for pos in positions:
                entry = float(pos.entry_price or 0.0)
                current_sl = float(pos.sl or 0.0) if pos.sl is not None else None
                direction = (pos.direction or "").lower()

                # Get current market quote/price if available
                quote = None
                if hasattr(self.mt5, "get_current_price"):
                    try:
                        quote = await self.mt5.get_current_price(pos.symbol)
                    except Exception:
                        quote = None
                current_price = (
                    float(quote.get("bid" if direction == "buy" else "ask", entry))
                    if quote and isinstance(quote, dict)
                    else entry
                )

                is_in_profit = False
                if direction == "buy":
                    is_in_profit = current_price > entry
                elif direction == "sell":
                    is_in_profit = current_price < entry

                if only_profit and not is_in_profit:
                    skipped.append(
                        {"ticket": pos.mt5_ticket or pos.id, "symbol": pos.symbol, "reason": "Not in profit"}
                    )
                    continue

                # Already at or better than BE?
                if current_sl is not None:
                    if direction == "buy" and current_sl >= entry:
                        skipped.append(
                            {
                                "ticket": pos.mt5_ticket or pos.id,
                                "symbol": pos.symbol,
                                "reason": "SL already at/above BE",
                            }
                        )
                        continue
                    elif direction == "sell" and current_sl <= entry:
                        skipped.append(
                            {
                                "ticket": pos.mt5_ticket or pos.id,
                                "symbol": pos.symbol,
                                "reason": "SL already at/below BE",
                            }
                        )
                        continue

                # Modify position under canonical ticket lock & adapter/PaperTracker sync
                ticket_id = pos.mt5_ticket or pos.id
                spec = get_instrument_spec(pos.symbol)
                raw_tick = float(getattr(spec, "tick_size", 0.0) or 0.0) if spec is not None else 0.0
                eff_digits = int(spec.digits) if spec is not None and spec.digits >= 0 else 5
                eff_be_price = (
                    quantize_price(
                        entry,
                        tick_size=raw_tick if raw_tick > 0 else 0.0,
                        digits=eff_digits,
                    )
                    if entry > 0
                    else entry
                )
                ticket_lock = self.get_ticket_lock(ticket_id) if hasattr(self, "get_ticket_lock") else asyncio.Lock()
                async with ticket_lock:
                    if hasattr(self, "_closing_tickets") and ticket_id in self._closing_tickets:
                        skipped.append(
                            {"ticket": ticket_id, "symbol": pos.symbol, "reason": "Position close in progress"}
                        )
                        continue

                    if getattr(pos, "is_paper", False):
                        pos.sl = eff_be_price
                        ana_id = getattr(pos, "analysis_id", None)
                        if isinstance(ana_id, int) and not isinstance(ana_id, bool):
                            from monika.application.analytics.paper_tracker import PaperTracker

                            await PaperTracker(self.settings).update_paper_trade_sl(session, ana_id, eff_be_price)
                        be_entry = {"ticket": ticket_id, "symbol": pos.symbol, "new_sl": eff_be_price, "mode": "paper"}
                        updated.append(be_entry)
                        session.add(
                            OrderLog(
                                action="breakeven",
                                symbol=pos.symbol,
                                params_json=json.dumps(
                                    {"ticket": ticket_id, "sl": eff_be_price, "tp": pos.tp, "mode": "paper"}
                                ),
                                requested_by=requested_by,
                                approved_by="execution_service",
                                result=json.dumps({"success": True, **be_entry}),
                            )
                        )
                    else:
                        throttler = getattr(self, "rate_throttler", None)
                        if throttler is not None:
                            throttle_verdict = await throttler.acquire()
                            if not throttle_verdict.allowed:
                                err_res = {
                                    "ticket": pos.mt5_ticket,
                                    "symbol": pos.symbol,
                                    "reason": f"Rate throttled: {throttle_verdict.reason}",
                                }
                                skipped.append(err_res)
                                session.add(
                                    OrderLog(
                                        action="breakeven",
                                        symbol=pos.symbol,
                                        params_json=json.dumps(
                                            {"ticket": pos.mt5_ticket, "sl": eff_be_price, "tp": pos.tp, "mode": "live"}
                                        ),
                                        requested_by=requested_by,
                                        approved_by="REJECTED",
                                        result=json.dumps({"success": False, **err_res}),
                                    )
                                )
                                continue
                        adapter = getattr(self, "broker_adapter", None)
                        if adapter is not None and hasattr(adapter, "modify_position"):
                            res = await asyncio.wait_for(
                                adapter.modify_position(pos.mt5_ticket, sl=eff_be_price, tp=pos.tp),
                                timeout=10.0,
                            )
                        else:
                            res = await asyncio.wait_for(
                                self.mt5.modify_position(pos.mt5_ticket, sl=eff_be_price, tp=pos.tp),
                                timeout=10.0,
                            )
                        if isinstance(res, dict) and res.get("success"):
                            pos.sl = eff_be_price
                            updated.append(
                                {"ticket": pos.mt5_ticket, "symbol": pos.symbol, "new_sl": eff_be_price, "mode": "live"}
                            )
                        else:
                            err_txt = (
                                res.get("error", "MT5 modify failed") if isinstance(res, dict) else "MT5 modify failed"
                            )
                            skipped.append(
                                {
                                    "ticket": pos.mt5_ticket,
                                    "symbol": pos.symbol,
                                    "reason": err_txt,
                                }
                            )
                        session.add(
                            OrderLog(
                                action="breakeven",
                                symbol=pos.symbol,
                                params_json=json.dumps(
                                    {"ticket": pos.mt5_ticket, "sl": eff_be_price, "tp": pos.tp, "mode": "live"}
                                ),
                                requested_by=requested_by,
                                approved_by="execution_service"
                                if (isinstance(res, dict) and res.get("success"))
                                else "REJECTED",
                                result=json.dumps(res if isinstance(res, dict) else {"success": bool(res)}),
                            )
                        )

            await session.commit()

            return {
                "success": True,
                "updated_count": len(updated),
                "skipped_count": len(skipped),
                "updated": updated,
                "skipped": skipped,
                "message": f"Secured {len(updated)} position(s) to Breakeven.",
            }

    async def reconcile_inflight_orders(self) -> dict:
        """
        Reconcile in-flight orders stuck in INTENT_COMMITTED or SUBMITTED state (C-4).
        replay_policy='never' guarantees we NEVER blindly re-execute on restart.

        Algorithm:
        1. Query DB for orders in (INTENT_COMMITTED, SUBMITTED).
        2. Match against broker open positions (by symbol, direction, volume).
        3. If matched at broker -> settle as FILLED, record settlement timestamp.
        4. If not found at broker -> mark as INTERRUPTED (terminal state).
        5. Log critical notification.
        """
        logger.info("[Recovery] Scanning for in-flight orders (INTENT_COMMITTED, SUBMITTED)...")
        reconciled_count = 0
        interrupted_count = 0

        async with get_session() as session:
            inflight_orders = (
                (
                    await session.execute(
                        select(Order).where(Order.status.in_([OrderStatus.INTENT_COMMITTED, OrderStatus.SUBMITTED]))
                    )
                )
                .scalars()
                .all()
            )

            if not inflight_orders:
                logger.info("[Recovery] No in-flight orders found. Clean state.")
                return {"reconciled": 0, "interrupted": 0, "total": 0}

            logger.warning(f"[Recovery] Found {len(inflight_orders)} in-flight order(s) pending reconciliation.")

            # Get open positions and pending orders from broker
            broker_positions = []
            broker_orders = []
            broker_fetch_ok = False
            try:
                if hasattr(self, "broker_adapter") and self.broker_adapter:
                    broker_positions = await self.broker_adapter.get_positions()
                    if hasattr(self.broker_adapter, "get_orders"):
                        broker_orders = await self.broker_adapter.get_orders()
                    broker_fetch_ok = True
                elif hasattr(self, "mt5") and self.mt5:
                    broker_positions = await self.mt5.get_open_positions()
                    if hasattr(self.mt5, "get_orders"):
                        broker_orders = await self.mt5.get_orders()
                    broker_fetch_ok = True
            except Exception as e:
                logger.error(f"[Recovery] Failed to fetch broker positions/orders for in-flight reconciliation: {e}")

            if not broker_fetch_ok:
                logger.critical(
                    "[Recovery] Aborting in-flight order termination: Broker position query failed! Preserving in-flight state."
                )
                return {
                    "reconciled": 0,
                    "interrupted": 0,
                    "total": len(inflight_orders),
                    "error": "broker_query_failed",
                }

            for order in inflight_orders:
                matched_pos = None
                order_dir = (order.direction or "").lower()
                order_vol = float(order.requested_volume or 0.0)

                order_cid = str(getattr(order, "client_order_id", "") or "").strip()
                # Prefer deterministic client_order_id / comment nonce match before fuzzy (symbol, dir, vol)
                if order_cid:
                    for bp in broker_positions:
                        bp_cid = str(bp.get("client_order_id") or "").strip()
                        bp_comment = str(bp.get("comment") or "")
                        if bp_cid == order_cid or order_cid in bp_comment:
                            matched_pos = bp
                            break

                if matched_pos is None:
                    for bp in broker_positions:
                        bp_sym = bp.get("symbol", "")
                        raw_type = bp.get("type")
                        bp_type = str(
                            bp.get("direction")
                            or ("buy" if raw_type == 0 else "sell" if raw_type == 1 else raw_type or "")
                        ).lower()
                        bp_vol = float(bp.get("volume", 0.0))

                        if bp_sym == order.symbol and bp_type == order_dir and abs(bp_vol - order_vol) < 0.001:
                            matched_pos = bp
                            break

                if matched_pos:
                    ticket = matched_pos.get("ticket")
                    fill_price = float(
                        matched_pos.get("price_open") or matched_pos.get("open_price") or order.requested_price or 0.0
                    )
                    logger.critical(
                        f"[Recovery] In-flight order {order.client_order_id} ({order.symbol}) "
                        f"MATCHED broker position ticket={ticket} price={fill_price}. Settling as FILLED."
                    )
                    await OrderLifecycleService.transition_order_state(
                        session=session,
                        order=order,
                        new_status=OrderStatus.FILLED,
                        reason="Reconciled on restart: Found matching open position at broker",
                        details={"reconciled": True, "ticket": ticket, "price": fill_price},
                        executed_price=fill_price,
                        ticket=ticket,
                        filled_volume=order_vol,
                    )
                    # Persist corresponding Position in database if not already existing
                    existing_pos = None
                    try:
                        pos_res = await session.execute(select(Position).where(Position.mt5_ticket == ticket))
                        existing_pos = pos_res.scalar_one_or_none() if hasattr(pos_res, "scalar_one_or_none") else None
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")

                    if not existing_pos:
                        order_sl = getattr(order, "stop_loss_price", None) or getattr(order, "sl", None)
                        order_tp = getattr(order, "take_profit_price", None) or getattr(order, "tp", None)
                        raw_params = getattr(order, "params_json", None)
                        if (order_sl is None or order_tp is None) and raw_params:
                            try:
                                import json

                                params = json.loads(raw_params) if isinstance(raw_params, str) else raw_params
                                if isinstance(params, dict):
                                    order_sl = order_sl or params.get("sl") or params.get("stop_loss")
                                    order_tp = order_tp or params.get("tp") or params.get("take_profit")
                            except Exception:
                                logging.getLogger("monika.suppressed").debug("suppressed")

                        pos = Position(
                            order_id=order.id,
                            analysis_id=order.analysis_id,
                            mt5_ticket=ticket,
                            symbol=order.symbol,
                            direction=order_dir,
                            volume=order_vol,
                            entry_price=fill_price,
                            sl=order_sl,
                            tp=order_tp,
                            opened_at=datetime.now(timezone.utc),
                            status="open",
                            is_paper=bool(getattr(order, "is_paper", False)),
                            source_strategy_id=getattr(order, "source_strategy_id", None),
                            decision_source=getattr(order, "decision_source", None),
                        )
                        session.add(pos)
                        try:
                            await session.flush()
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
                        logger.info(
                            f"[Recovery] Created and persisted Position record for ticket={ticket}, order={order.client_order_id}"
                        )

                    reconciled_count += 1
                    try:
                        notifier = AgentNotifier()
                        await notifier.send_critical(
                            f"[PERINGATAN] <b>IN-FLIGHT ORDER RECONCILED</b>\n"
                            f"Order <code>{order.client_order_id}</code> ({order.symbol} {order_dir.upper()} {order_vol} lots)\n"
                            f"terbukti sudah dieksekusi di broker (Ticket: <code>{ticket}</code> @ {fill_price}).\n"
                            f"Status order disinkronkan ke FILLED."
                        )
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
                else:
                    # Check if found as pending order at broker (e.g. LIMIT/STOP order)
                    matched_pending = None
                    for bo in broker_orders:
                        bo_sym = bo.get("symbol", "")
                        bo_vol = float(bo.get("volume", 0.0) or bo.get("volume_initial", 0.0))
                        if bo_sym == order.symbol and abs(bo_vol - order_vol) < 0.001:
                            matched_pending = bo
                            break

                    if matched_pending:
                        pending_ticket = matched_pending.get("ticket")
                        logger.info(
                            f"[Recovery] In-flight order {order.client_order_id} ({order.symbol}) "
                            f"FOUND as pending order at broker (ticket={pending_ticket}). Retaining SUBMITTED status."
                        )
                        if pending_ticket and not getattr(order, "mt5_ticket", None):
                            order.mt5_ticket = pending_ticket
                        reconciled_count += 1
                    else:
                        logger.warning(
                            f"[Recovery] In-flight order {order.client_order_id} ({order.symbol}) "
                            f"NOT found at broker. Marking as INTERRUPTED (replay_policy='never')."
                        )
                        await OrderLifecycleService.transition_order_state(
                            session=session,
                            order=order,
                            new_status=OrderStatus.INTERRUPTED,
                            reason=(
                                "Process crashed or restarted while order was in-flight. "
                                "Replay policy is 'never'. Order was NOT found at broker. Safely terminated."
                            ),
                            details={"reconciled": False, "replay_policy": order.replay_policy},
                        )
                        interrupted_count += 1
                        try:
                            notifier = AgentNotifier()
                            await notifier.send_critical(
                                f" <b>IN-FLIGHT ORDER INTERRUPTED</b>\n"
                                f"Order <code>{order.client_order_id}</code> ({order.symbol} {order_dir.upper()})\n"
                                f"berada dalam status in-flight saat crash/restart.\n"
                                f"Tidak ditemukan di broker. Diberi status INTERRUPTED (tidak di-re-execute)."
                            )
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")

            await session.commit()

        logger.info(
            f"[Recovery] In-flight reconciliation finished: "
            f"{reconciled_count} reconciled as filled, {interrupted_count} marked interrupted."
        )
        return {"reconciled": reconciled_count, "interrupted": interrupted_count, "total": len(inflight_orders)}
