# ==============================================================================
# File: scheduler/trigger_checker.py
# ==============================================================================

"""
Trigger Checker: Pemantauan presisi tinggi (interval pendek).

Fungsi:
Mengecek kondisi 'pending' triggers (price level, indikator, time) dengan
pencocokan angka murni, TANPA memanggil model AI. Jika terpenuhi, trigger 'fired'
dan barulah re-analisis (Stage 2) dipicu untuk aset tersebut.
"""

import asyncio
import json
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

import monika.core.primitives.clock as clock
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    PriceOHLCV,
    TechnicalIndicator,
    TradeTrigger,
)
from monika.infrastructure.database.safe_ops import safe_commit

logger = logging.getLogger("TradingAgent.TriggerChecker")


class TriggerChecker:
    """
    Mengevaluasi triggers. Jika terpenuhi -> fired -> re-analisis aset.
    """

    def __init__(
        self, settings: dict, per_asset_stage=None, execution_service=None, cycle_scheduler=None, recovery_event=None
    ):
        """
        Args:
            settings:         Dictionary konfigurasi lengkap.
            per_asset_stage:  Instance PerAssetStage. Jika diberikan, trigger yang 'fired'
                              akan memicu ulang analisis AI untuk simbol tersebut.
            execution_service: Instance ExecutionService untuk mengeksekusi keputusan trading.
            cycle_scheduler:   Instance GraphCycleScheduler opsional untuk delegasi eksekusi graf.
            recovery_event:    Optional[asyncio.Event] untuk sinkronisasi post-restart recovery.
        """
        sched_cfg = settings.get("trading", {}).get("schedule", {})
        trigger_cfg = settings.get("trading", {}).get("trigger_checker", {})
        self.interval_minutes: float = sched_cfg.get("trigger_check_minutes", 2)
        self.max_age_hours: float = float(trigger_cfg.get("max_trigger_age_hours", 18.0))
        self.settings = settings
        self._per_asset = per_asset_stage
        self._execution_service = execution_service
        self._cycle_scheduler = cycle_scheduler
        self._recovery_event = recovery_event
        self._running = False
        self._background_tasks: set[asyncio.Task] = set()
        self._reanalyzing_symbols: set[str] = set()
        self._stop_event = asyncio.Event()

    @property
    def _mt5(self):
        if self._cycle_scheduler and hasattr(self._cycle_scheduler, "_mt5") and self._cycle_scheduler._mt5:
            return self._cycle_scheduler._mt5
        if self._execution_service:
            return getattr(self._execution_service, "mt5_client", None) or getattr(self._execution_service, "mt5", None)
        return None

    @property
    def execution_service(self):
        return self._execution_service

    @property
    def dry_run(self) -> bool:
        if self._cycle_scheduler and hasattr(self._cycle_scheduler, "dry_run"):
            return self._cycle_scheduler.dry_run
        if self._execution_service and hasattr(self._execution_service, "dry_run"):
            return self._execution_service.dry_run
        return False

    @property
    def asset_universe(self) -> list:
        if self._cycle_scheduler and hasattr(self._cycle_scheduler, "asset_universe"):
            return self._cycle_scheduler.asset_universe
        return self.settings.get("trading", {}).get("asset_universe") or self.settings.get("trading", {}).get(
            "symbols", []
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def run_once(self) -> dict:
        """
        Satu iterasi: cek semua pending trigger & evaluasi.

        Returns:
            Dict hasil cek (jumlah fired, aset direanalisis, dll).
        """
        async with get_session() as session:
            await self._expire_stale_triggers(session)
            pending = await self._get_pending_triggers(session)

        if not pending:
            logger.debug("No pending triggers found")
            return {"checked": 0, "fired": 0, "symbols_reanalyzed": []}

        logger.info(f"Checking {len(pending)} pending triggers...")
        fired_count = 0
        reanalyzed = []

        for trigger in pending:
            try:
                eval_result = await self._evaluate_trigger(trigger)
                if eval_result == "invalid":
                    async with get_session() as session:
                        await session.execute(
                            update(TradeTrigger).where(TradeTrigger.id == trigger.id).values(status="invalid")
                        )
                        await safe_commit(session, label="trigger_invalid")
                    continue
                elif eval_result == "expired":
                    async with get_session() as session:
                        await session.execute(
                            update(TradeTrigger).where(TradeTrigger.id == trigger.id).values(status="expired")
                        )
                        await safe_commit(session, label="trigger_expired")
                    continue
                elif eval_result is True:
                    # Exit / cancellation triggers must never be blocked or slowed by Jev LLM calls.
                    is_exit_or_cancel_trigger = trigger.trigger_type in (
                        "force_close",
                        "cancel_pending",
                        "order_ttl",
                        "cancel_pending_order",
                    )
                    if not is_exit_or_cancel_trigger:
                        # Validate trigger freshness & validity via Jev System One before firing
                        try:
                            resolved_sym = getattr(getattr(trigger, "analysis", None), "symbol", None) or getattr(
                                trigger, "symbol", None
                            )
                            cur_px = None
                            if resolved_sym:
                                try:
                                    from monika.application.services.market_snapshot_service import (
                                        MarketSnapshotService,
                                    )

                                    snap = MarketSnapshotService.get_instance().get_snapshot(
                                        resolved_sym, "M15"
                                    ) or MarketSnapshotService.get_instance().get_snapshot(resolved_sym, "H1")
                                    snap_close = getattr(snap, "close", None) if snap else None
                                    if snap_close is not None:
                                        cur_px = float(snap_close)
                                except Exception:
                                    logging.getLogger("monika.suppressed").debug("suppressed")
                                if cur_px is None:
                                    try:
                                        from monika.domain.market.candle_ring_buffer import RingBufferHub

                                        hub = RingBufferHub.get_instance()
                                        candles = hub.get_latest_candles(
                                            resolved_sym, "M15", 1
                                        ) or hub.get_latest_candles(resolved_sym, "H1", 1)
                                        if candles and "close" in candles[-1]:
                                            cur_px = float(candles[-1]["close"])
                                    except Exception:
                                        logging.getLogger("monika.suppressed").debug("suppressed")
                                if cur_px is None:
                                    try:
                                        async with get_session() as s_px:
                                            lb = (
                                                await s_px.execute(
                                                    select(PriceOHLCV)
                                                    .where(PriceOHLCV.symbol == resolved_sym)
                                                    .order_by(PriceOHLCV.timestamp.desc())
                                                    .limit(1)
                                                )
                                            ).scalar_one_or_none()
                                            if lb and getattr(lb, "close", None) is not None:
                                                cur_px = float(lb.close)
                                    except Exception:
                                        logging.getLogger("monika.suppressed").debug("suppressed")
                            macro_ctx = getattr(getattr(trigger, "analysis", None), "rationale", None) or ""
                            jev_val = await self.validate_trigger_with_jev(
                                trigger, symbol=resolved_sym, current_price=cur_px, macro_context=macro_ctx
                            )
                            if (
                                jev_val
                                and jev_val.get("is_still_valid") is False
                                and jev_val.get("invalidation_risk", 0) >= 3
                            ):
                                logger.info(
                                    f"Trigger {trigger.id} price condition met, but invalidated by Jev System One check (risk={jev_val.get('invalidation_risk')})"
                                )
                                async with get_session() as session:
                                    await session.execute(
                                        update(TradeTrigger)
                                        .where(TradeTrigger.id == trigger.id)
                                        .values(status="invalid")
                                    )
                                    await safe_commit(session, label="trigger_jev_invalidated")
                                continue
                        except Exception as jev_err:
                            logger.debug(f"Trigger Jev pre-fire validation bypassed: {jev_err}")

                    if trigger.trigger_type == "force_close":
                        # Execute close first; keep trigger pending until both broker & PaperTradeRecord succeed
                        closed_ok = await self._handle_force_close(trigger)
                        if not closed_ok:
                            continue
                        async with get_session() as session:
                            symbol = await self._fire_trigger(session, trigger)
                        fired_count += 1
                    else:
                        if trigger.trigger_type in ("cancel_pending", "order_ttl", "cancel_pending_order"):
                            cancel_ok = await self._handle_cancel_pending_order(trigger)
                            if not cancel_ok:
                                logger.warning(
                                    f"[TriggerChecker] Cancel pending order failed for trigger {trigger.id}; will retry."
                                )
                                continue
                        async with get_session() as session:
                            symbol = await self._fire_trigger(session, trigger)
                        fired_count += 1

                    # SUB-SECOND DETERMINISTIC EXECUTION (Zero-LLM latency path)
                    trigger_cond = trigger.condition_json if isinstance(trigger.condition_json, dict) else {}
                    if isinstance(trigger.condition_json, str):
                        try:
                            trigger_cond = json.loads(trigger.condition_json)
                        except Exception:
                            trigger_cond = {}

                    # User-level price alert notification dispatch
                    if trigger_cond.get("is_user_alert"):
                        try:
                            from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                            p_level = trigger_cond.get("price") or trigger_cond.get("target_price")
                            cond_dir = trigger_cond.get("direction") or trigger_cond.get("condition", "")
                            note_text = trigger_cond.get("note", "")
                            alert_msg = f" <b>Price Alert Triggered!</b>\n\n<b>Symbol:</b> {symbol}\n<b>Condition:</b> Price reached {cond_dir} {p_level}"
                            if note_text:
                                alert_msg += f"\n<b>Note:</b> {note_text}"
                            await AgentNotifier().send_message(alert_msg)
                            logger.info(f"User price alert notification sent for trigger #{trigger.id} ({symbol})")
                        except Exception as alert_notify_err:
                            logger.error(f"Failed to send user alert notification: {alert_notify_err}")

                        if trigger_cond.get("trigger_reanalysis") and symbol and self._per_asset:
                            logger.info(f"User alert #{trigger.id} requested background re-analysis for {symbol}")
                            self._spawn_background_reanalysis(symbol)

                    preplanned_order = trigger_cond.get("preplanned_order") if isinstance(trigger_cond, dict) else None

                    if preplanned_order and self._execution_service:
                        logger.info(
                            f"Trigger {trigger.id} fired -> Executing preplanned order deterministically for {symbol}"
                        )
                        try:
                            async with get_session() as session:
                                exec_res = await self._execution_service.execute_preplanned_order(
                                    session=session,
                                    symbol=symbol,
                                    order_plan=preplanned_order,
                                    trigger_id=trigger.id,
                                    analysis_id=trigger.asset_analysis_id,
                                )
                                logger.info(
                                    f"Preplanned order result for {symbol}: {exec_res.summary() if hasattr(exec_res, 'summary') else exec_res}"
                                )
                                try:
                                    from monika.infrastructure.database.event_store import TradingEventStore

                                    await TradingEventStore.emit(
                                        session=session,
                                        event_type="trigger.price_level",
                                        payload={"symbol": symbol, "trigger_id": trigger.id, "preplanned": True},
                                        correlation_id=f"trigger_{trigger.id}",
                                        actor="trigger_checker",
                                    )
                                except Exception:
                                    logging.getLogger("monika.suppressed").debug("suppressed")
                        except Exception as exec_err:
                            logger.error(f"Execution of preplanned order failed for {symbol}: {exec_err}")
                        reanalyzed.append(symbol)
                        # Decouple full LLM re-analysis from critical price execution path with deduplication
                        if symbol and self._per_asset:
                            self._spawn_background_reanalysis(symbol)
                    # Picu re-analisis Stage 2 jika per_asset_stage tersedia (fallback tanpa preplanned order)
                    elif symbol and self._per_asset:
                        per_asset = self._per_asset
                        logger.info(f"Trigger {trigger.id} fired -> triggering re-analysis for {symbol}")
                        cycle_lock = (
                            getattr(self._cycle_scheduler, "_cycle_lock", None) if self._cycle_scheduler else None
                        )

                        async def _execute_trigger_reanalysis():
                            async with get_session() as session:
                                analysis_res = await per_asset.run_one(
                                    session, symbol, bypass_prescreen=True, skip_cooldown=True
                                )
                                reanalyzed.append(symbol)

                                dec = analysis_res.get("decision", "").lower() if isinstance(analysis_res, dict) else ""
                                if dec in ("buy", "sell") and analysis_res.get("analysis_id"):
                                    auto_exec = bool(
                                        (self.settings or {}).get("trading", {}).get("auto_execute", False)
                                    )
                                    if auto_exec:
                                        try:
                                            from monika.application.graph.reactive_graph import get_reactive_graph

                                            reactive_graph = get_reactive_graph()
                                            curr_price = analysis_res.get("current_price") or analysis_res.get(
                                                "entry_price"
                                            )
                                            reactive_state = {
                                                "symbols": [symbol],
                                                "event_type": "price_trigger",
                                                "event_data": {
                                                    "trigger_id": trigger.id,
                                                    "analysis_id": analysis_res.get("analysis_id"),
                                                    "symbol": symbol,
                                                    "current_price": curr_price,
                                                },
                                                "actionable_trades": [(symbol, analysis_res)],
                                                "market_regime": "normal",
                                                "summary": {},
                                                "errors": [],
                                                "should_pause": False,
                                            }
                                            config = {"configurable": {"scheduler": self._cycle_scheduler or self}}
                                            logger.info(
                                                f"Routing trigger re-analysis for {symbol} through LangGraph ReactiveStateGraph..."
                                            )
                                            await reactive_graph.ainvoke(reactive_state, config=config)
                                        except Exception as e:
                                            logger.error(
                                                f"LangGraph reactive trigger execution failed for {symbol}: {e}",
                                                exc_info=True,
                                            )
                                    else:
                                        logger.info(
                                            f"auto_execute=false — sending trade proposal for {symbol} (analysis #{analysis_res.get('analysis_id')}) from trigger re-analysis"
                                        )
                                    try:
                                        from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                                        notifier = AgentNotifier()
                                        ana_id = analysis_res.get("analysis_id")
                                        dec = analysis_res.get("decision", "").upper()
                                        conf = analysis_res.get("confidence", 0.0)
                                        sl = analysis_res.get("stop_loss", "N/A")
                                        tp = analysis_res.get("take_profit", "N/A")

                                        keyboard = None
                                        try:
                                            keyboard = AgentNotifier.build_trade_proposal_keyboard(str(ana_id))
                                        except Exception as kb_err:
                                            logger.debug(
                                                f"Could not build inline keyboard for trade proposal: {kb_err}"
                                            )

                                        await notifier.send_proposal(
                                            f"[TARGET] <b>Trade Proposal from Trigger</b>\n\n"
                                            f"<b>Symbol:</b> {symbol}\n"
                                            f"<b>Action:</b> {dec}\n"
                                            f"<b>Confidence:</b> {conf:.2f}\n"
                                            f"<b>SL:</b> {sl} | <b>TP:</b> {tp}\n\n"
                                            f"Gunakan tombol di bawah untuk memutuskan.",
                                            reply_markup=keyboard,
                                        )
                                    except Exception as notify_err:
                                        logger.error(
                                            f"Failed to send trade proposal notification for trigger {symbol}: {notify_err}"
                                        )

                        if cycle_lock:
                            async with cycle_lock:
                                await _execute_trigger_reanalysis()
                        else:
                            await _execute_trigger_reanalysis()

            except Exception as e:
                logger.error(f"Error evaluating trigger id={trigger.id}: {e}")

        if fired_count:
            logger.info(f"Trigger check complete: {fired_count}/{len(pending)} fired | re-analyzed: {reanalyzed}")

        invalidation_alerts = await self.check_invalidation_conditions()

        return {
            "checked": len(pending),
            "fired": fired_count,
            "symbols_reanalyzed": reanalyzed,
            "invalidation_alerts": invalidation_alerts,
        }

    async def check_invalidation_conditions(self) -> list[dict]:
        from sqlalchemy import select as _select

        from monika.infrastructure.database.models import AssetAnalysis, Position, PriceOHLCV, SystemConfig

        alerts = []

        async with get_session() as session:
            open_positions = (
                (
                    await session.execute(
                        _select(Position)
                        .where(Position.status == "open")
                        .where(Position.is_paper.is_(bool(self.dry_run)))
                    )
                )
                .scalars()
                .all()
            )

            for pos in open_positions:
                analysis = (
                    await session.execute(
                        _select(AssetAnalysis)
                        .where(AssetAnalysis.symbol == pos.symbol)
                        .where(AssetAnalysis.generated_at <= pos.opened_at)
                        .where(AssetAnalysis.decision.in_(["buy", "sell"]))
                        .order_by(AssetAnalysis.generated_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()

                if not analysis:
                    continue

                # Get current price (prefer live MT5 tick for freshest price, fallback to DB with freshness validation)
                current_price = None
                mt5_inst = getattr(self._execution_service, "mt5", getattr(self._execution_service, "_mt5", None))
                if mt5_inst:
                    try:
                        tick = await asyncio.wait_for(mt5_inst.get_tick(pos.symbol), timeout=5.0)
                        if tick:
                            px_key = "ask" if (getattr(pos, "direction", "") or "").lower() == "sell" else "bid"
                            raw_px = tick.get(px_key) or tick.get("bid")
                            if raw_px:
                                current_price = float(raw_px)
                    except Exception as tick_err:
                        logger.debug(f"Failed to fetch live tick for {pos.symbol}: {tick_err}")

                if current_price is None:
                    last_bar = (
                        await session.execute(
                            _select(PriceOHLCV)
                            .where(PriceOHLCV.symbol == pos.symbol)
                            .where(PriceOHLCV.timeframe.in_(["H1", "H4", "M15"]))
                            .order_by(PriceOHLCV.timestamp.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()

                    if not last_bar:
                        continue

                    bar_time = (
                        last_bar.timestamp.replace(tzinfo=timezone.utc)
                        if last_bar.timestamp.tzinfo is None
                        else last_bar.timestamp
                    )
                    if (clock.now() - bar_time).total_seconds() > 86400:
                        logger.warning(
                            f"[TriggerChecker] Stale price data for {pos.symbol} ({last_bar.timestamp}). Skipping invalidation check."
                        )
                        continue
                    current_price = last_bar.close
                    if not current_price or not math.isfinite(float(current_price)) or float(current_price) <= 0.0:
                        continue

                invalidation_triggered = False
                trigger_desc = ""

                # Priority 1: Use structured invalidation fields (reliable)
                if analysis.invalidation_price is not None and analysis.invalidation_direction:
                    inv_price = float(analysis.invalidation_price)
                    if not math.isfinite(inv_price) or inv_price <= 0.0:
                        continue
                    inv_dir = analysis.invalidation_direction

                    if inv_dir == "above" and current_price > inv_price:
                        invalidation_triggered = True
                        trigger_desc = (
                            f"Price ({current_price:.5f}) is ABOVE invalidation level {inv_price:.5f} "
                            f"[structured field detection]"
                        )
                    elif inv_dir == "below" and current_price < inv_price:
                        invalidation_triggered = True
                        trigger_desc = (
                            f"Price ({current_price:.5f}) is BELOW invalidation level {inv_price:.5f} "
                            f"[structured field detection]"
                        )

                # Priority 2: Fallback to text parsing if no structured fields
                elif analysis.invalidation and not analysis.invalidation_price:
                    invalidation_text = analysis.invalidation.lower()
                    import re

                    above_match = re.search(r"(?:close[s]?\s+)?above\s+([\d,]+(?:\.\d+)?)", invalidation_text)
                    below_match = re.search(r"(?:close[s]?\s+)?below\s+([\d,]+(?:\.\d+)?)", invalidation_text)

                    matched_price = None
                    matched_dir = None

                    # For BUY positions, invalidation is a drop BELOW a support level
                    if pos.direction == "buy" and below_match:
                        try:
                            level = float(below_match.group(1).replace(",", ""))
                            if abs(level - current_price) / current_price < 0.20:
                                matched_price = level
                                matched_dir = "below"
                        except ValueError:
                            logging.getLogger("monika.suppressed").debug("suppressed")
                    # For SELL positions, invalidation is a rise ABOVE a resistance level
                    elif pos.direction == "sell" and above_match:
                        try:
                            level = float(above_match.group(1).replace(",", ""))
                            if abs(level - current_price) / current_price < 0.20:
                                matched_price = level
                                matched_dir = "above"
                        except ValueError:
                            logging.getLogger("monika.suppressed").debug("suppressed")

                    if matched_price and matched_dir:
                        if matched_dir == "above" and current_price > matched_price:
                            invalidation_triggered = True
                            trigger_desc = (
                                f"Price ({current_price:.5f}) above text-parsed level {matched_price} [text fallback]"
                            )
                        elif matched_dir == "below" and current_price < matched_price:
                            invalidation_triggered = True
                            trigger_desc = (
                                f"Price ({current_price:.5f}) below text-parsed level {matched_price} [text fallback]"
                            )
                    else:
                        logger.debug(
                            f"[InvalidationMonitor] Cannot parse invalidation for {pos.symbol}: "
                            f"no structured fields or direction mismatch in text parsing."
                        )

                if not invalidation_triggered:
                    continue

                # Dedup alert (max once per 4h)
                alert_key = f"invalidation_alerted_{pos.id}"
                last_alert = (
                    await session.execute(_select(SystemConfig).where(SystemConfig.key == alert_key))
                ).scalar_one_or_none()
                now_str = datetime.now(timezone.utc).isoformat()

                should_alert = True
                if last_alert and last_alert.value:
                    try:
                        last_time = datetime.fromisoformat(last_alert.value)
                        if last_time.tzinfo is None:
                            last_time = last_time.replace(tzinfo=timezone.utc)
                        if (datetime.now(timezone.utc) - last_time).total_seconds() < 14400:  # 4h
                            should_alert = False
                    except Exception as dt_err:
                        logger.debug(f"Failed to parse last_alert timestamp: {dt_err}")

                if should_alert:
                    alert_msg = (
                        f"[PERINGATAN] <b>Invalidation Alert — {pos.symbol}</b>\n\n"
                        f"Position: {pos.direction.upper()} {pos.volume}L @ {pos.entry_price} | ticket={pos.mt5_ticket}\n\n"
                        f"Condition Triggered: {trigger_desc}\n"
                        f"Original invalidation: <i>{(analysis.invalidation or 'N/A')[:150]}</i>\n\n"
                        f"Consider closing position manually."
                    )
                    # Persist alert timestamp FIRST to prevent spam loop
                    if last_alert:
                        last_alert.value = now_str
                    else:
                        session.add(SystemConfig(key=alert_key, value=now_str))
                    await session.commit()

                    # Send notification (non-blocking, failure won't cause resend)
                    try:
                        from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

                        await AgentNotifier().send_warning(alert_msg)
                        logger.warning(f"Invalidation alert sent for {pos.symbol} position {pos.id}")
                    except Exception as e:
                        logger.error(f"Failed to send invalidation alert (state saved, no resend): {e}")

                # Auto-close only if explicitly enabled in configuration
                auto_close_enabled = self.settings.get("trading", {}).get("position_review", {}).get(
                    "auto_close_on_invalidation", False
                ) or self.settings.get("trading", {}).get("trigger_checker", {}).get(
                    "auto_close_on_invalidation", False
                )
                if self._execution_service and auto_close_enabled:
                    logger.warning(
                        f"Auto-closing position {pos.mt5_ticket} due to invalidation (auto_close_on_invalidation=True)."
                    )
                    try:
                        await self._execution_service.close_position_by_ticket(
                            ticket=pos.mt5_ticket,
                            requested_by="TriggerChecker",
                            reason=f"Invalidation hit: {trigger_desc}",
                        )
                    except Exception as close_err:
                        logger.error(f"Failed to auto-close {pos.symbol} ticket {pos.mt5_ticket}: {close_err}")
                elif not auto_close_enabled:
                    logger.info(
                        f"Position {pos.mt5_ticket} invalidation triggered but auto-close is disabled in settings. Notification sent."
                    )

                alerts.append(
                    {
                        "symbol": pos.symbol,
                        "ticket": pos.mt5_ticket,
                        "trigger_desc": trigger_desc,
                        "invalidation_text": analysis.invalidation,
                    }
                )

        return alerts

    async def start(self) -> None:
        """Looping trigger check (continuous)."""
        self._running = True
        logger.info(f"Trigger checker starting (interval: {self.interval_minutes}m)")

        if self._recovery_event:
            logger.info("[TriggerChecker] Waiting for recovery event before first check pass...")
            try:
                await asyncio.wait_for(self._recovery_event.wait(), timeout=180.0)
                logger.info("[TriggerChecker] Recovery complete, starting trigger check loop.")
            except asyncio.TimeoutError:
                logger.warning("[TriggerChecker] Recovery event wait timed out (180s). Proceeding anyway.")

        while self._running:
            try:
                result = await self.run_once()
                if result["fired"] > 0:
                    logger.info(f"Fired {result['fired']} triggers this pass")
            except Exception as e:
                logger.error(f"Trigger check loop error: {e}")

            sleep_duration = self.interval_minutes * 60
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_duration)
                break
            except asyncio.TimeoutError:
                logging.getLogger("monika.suppressed").debug("suppressed")

    # Backwards compatibility alias
    check_once = run_once

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()
        for task in list(self._background_tasks):
            if not task.done():
                task.cancel()
        logger.info("Trigger checker stop requested.")

    # ------------------------------------------------------------------
    # DB helpers
    # ------------------------------------------------------------------

    async def _handle_force_close(self, trigger: TradeTrigger) -> bool:
        """Execute time-based force close and return True only when broker and paper state are closed."""
        from monika.domain.market.instrument_identity import symbol_query_aliases
        from monika.domain.risk.position_math import validated_stop_distance
        from monika.infrastructure.database.models import PaperTradeRecord, Position

        now_utc = clock.now()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)

        async with get_session() as session:
            open_positions = list(
                (
                    await session.execute(
                        select(Position)
                        .where(Position.analysis_id == trigger.asset_analysis_id)
                        .where(Position.status == "open")
                    )
                )
                .scalars()
                .all()
            )
            open_papers = list(
                (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.analysis_id == trigger.asset_analysis_id)
                        .where(PaperTradeRecord.status == "open")
                    )
                )
                .scalars()
                .all()
            )

            if not open_positions and not open_papers:
                return True

            closed_paper_analysis_ids: set[int] = set()
            for pos in open_positions:
                is_paper_pos = bool(getattr(pos, "is_paper", False))
                if pos.mt5_ticket:
                    if not self._execution_service:
                        if not is_paper_pos:
                            return False
                    else:
                        try:
                            close_res = await self._execution_service.close_position_by_ticket(
                                pos.mt5_ticket,
                                requested_by="edge_time_exit",
                                reason="max_hold_minutes reached",
                            )
                            if isinstance(close_res, dict) and close_res.get("success") is False:
                                logger.warning(
                                    f"[TriggerChecker] force_close unsuccessful for {pos.symbol} "
                                    f"ticket={pos.mt5_ticket}: {close_res.get('error')}"
                                )
                                return False
                            ana_id = getattr(pos, "analysis_id", None)
                            if is_paper_pos and isinstance(ana_id, int) and not isinstance(ana_id, bool):
                                closed_paper_analysis_ids.add(int(ana_id))
                            logger.info(
                                f"[TriggerChecker] Force-closed {pos.symbol} ticket={pos.mt5_ticket} (edge max-hold)"
                            )
                        except Exception as e:
                            logger.error(f"[TriggerChecker] force_close failed for ticket {pos.mt5_ticket}: {e}")
                            return False
                elif not is_paper_pos and not self._execution_service:
                    return False

                if is_paper_pos:
                    pos.status = "closed"
                    pos.closed_at = now_utc

            for pt in open_papers:
                if pt.analysis_id is not None and int(pt.analysis_id) in closed_paper_analysis_ids:
                    continue
                exit_px = None
                sym_aliases = symbol_query_aliases(pt.symbol)
                for tf in ("M15", "H1", "H4", "D1"):
                    bar = (
                        await session.execute(
                            select(PriceOHLCV)
                            .where(PriceOHLCV.symbol.in_(sym_aliases))
                            .where(PriceOHLCV.timeframe == tf)
                            .where(PriceOHLCV.timestamp <= now_utc)
                            .order_by(PriceOHLCV.timestamp.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if bar and getattr(bar, "close", None):
                        exit_px = float(bar.close)
                        break

                init_sl = pt.initial_stop_loss if pt.initial_stop_loss is not None else pt.stop_loss
                sl_dist = validated_stop_distance(pt.direction, pt.entry_price, init_sl)
                risk_pct = pt.initial_risk_pct if pt.initial_risk_pct is not None else pt.risk_pct
                if exit_px is not None and sl_dist and risk_pct and float(risk_pct) > 0:
                    move = exit_px - float(pt.entry_price) if pt.direction == "buy" else float(pt.entry_price) - exit_px
                    pt.pnl_pct = round((move / sl_dist) * float(risk_pct), 4)
                    pt.accounting_status = "ok"
                else:
                    pt.pnl_pct = None
                    pt.accounting_status = "invalid_exit_price" if exit_px is None else "invalid_initial_stop"
                pt.status = "closed"
                pt.closed_at = now_utc
                pt.exit_price = exit_px
                pt.exit_reason = "edge_max_hold"
                logger.info(f"[TriggerChecker] Force-closed PaperTradeRecord #{pt.id} ({pt.symbol})")

            await safe_commit(session, label="force_close_positions")
            return True

    async def _handle_cancel_pending_order(self, trigger: TradeTrigger) -> bool:
        """Batalkan pending live order atau pending paper trade yang telah melewati TTL."""
        from monika.infrastructure.database.models import PaperTradeRecord, Position

        all_cancelled = True
        async with get_session() as session:
            # 1. Batalkan pending live order
            pending_pos = (
                (
                    await session.execute(
                        select(Position)
                        .where(Position.analysis_id == trigger.asset_analysis_id)
                        .where(Position.status == "pending")
                    )
                )
                .scalars()
                .all()
            )
            for p in pending_pos:
                broker_cancelled = True
                if p.mt5_ticket and not getattr(p, "is_paper", False):
                    broker_cancelled = False
                    if self._execution_service:
                        try:
                            adapter = (
                                getattr(self._execution_service, "broker_adapter", None)
                                or getattr(self._execution_service, "_broker", None)
                                or getattr(self._execution_service, "broker", None)
                            )
                            if adapter and hasattr(adapter, "cancel_order"):
                                res = await adapter.cancel_order(p.mt5_ticket)
                                broker_cancelled = bool(res.get("success", False) if isinstance(res, dict) else res)
                        except Exception as e:
                            logger.error(f"[TriggerChecker] Failed to cancel broker order {p.mt5_ticket}: {e}")
                            broker_cancelled = False
                if broker_cancelled:
                    p.status = "cancelled"
                    p.closed_at = clock.now()
                else:
                    all_cancelled = False

            # 2. Batalkan pending paper trade
            pending_paper = (
                (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.analysis_id == trigger.asset_analysis_id)
                        .where(PaperTradeRecord.status == "pending")
                    )
                )
                .scalars()
                .all()
            )
            for pt in pending_paper:
                pt.status = "cancelled"
                pt.exit_reason = "Cancelled: TTL expired"
                pt.closed_at = clock.now()

            await safe_commit(session, label="cancel_pending_ttl")
            if all_cancelled:
                logger.info(
                    f"[TriggerChecker] Cancelled pending orders for analysis_id={trigger.asset_analysis_id} (TTL expired)"
                )
            else:
                logger.warning(
                    f"[TriggerChecker] Some pending orders could not be cancelled for analysis_id={trigger.asset_analysis_id}"
                )
            return all_cancelled

    def _spawn_background_reanalysis(self, symbol: str) -> None:
        """Spawn background reanalysis task with reference retention and deduplication."""
        if symbol in self._reanalyzing_symbols:
            logger.info(f"Background re-analysis for {symbol} already running, skipping duplicate.")
            return
        self._reanalyzing_symbols.add(symbol)
        task = asyncio.create_task(self._background_reanalysis(symbol))
        self._background_tasks.add(task)
        task.add_done_callback(lambda t: (self._background_tasks.discard(t), self._reanalyzing_symbols.discard(symbol)))

    async def _background_reanalysis(self, symbol: str) -> None:
        """Run Stage 2 re-analysis in background without blocking execution path."""
        if not self._per_asset:
            return
        try:
            cycle_lock = getattr(self._cycle_scheduler, "_cycle_lock", None) if self._cycle_scheduler else None
            if cycle_lock:
                async with cycle_lock:
                    async with get_session() as session:
                        await self._per_asset.run_one(session, symbol, bypass_prescreen=True, skip_cooldown=True)
            else:
                async with get_session() as session:
                    await self._per_asset.run_one(session, symbol, bypass_prescreen=True, skip_cooldown=True)
        except Exception as e:
            logger.error(f"Background re-analysis failed for {symbol}: {e}")
        finally:
            self._reanalyzing_symbols.discard(symbol)

    async def _expire_stale_triggers(self, session: AsyncSession) -> int:
        """Batch auto-expire stale triggers that exceeded max_age_hours."""
        cutoff_time = datetime.now(timezone.utc) - timedelta(hours=self.max_age_hours)
        result = await session.execute(
            update(TradeTrigger)
            .where(TradeTrigger.status == "pending")
            .where(TradeTrigger.trigger_type.in_(["price_level", "indicator", "news"]))
            .where(TradeTrigger.created_at < cutoff_time)
            .values(status="expired")
        )
        expired_count = int(getattr(result, "rowcount", 0) or 0)
        if expired_count > 0:
            await session.commit()
            logger.info(f"Auto-expired {expired_count} stale pending triggers (age > {self.max_age_hours}h)")
        return expired_count

    async def _get_pending_triggers(self, session: AsyncSession) -> list[TradeTrigger]:
        """Ambil pending triggers with eagerly loaded analysis relationship."""
        result = await session.execute(
            select(TradeTrigger).options(selectinload(TradeTrigger.analysis)).where(TradeTrigger.status == "pending")
        )
        return list(result.scalars().all())

    async def _fire_trigger(self, session: AsyncSession, trigger: TradeTrigger) -> Optional[str]:
        """Update status menjadi 'fired' & log ke activity_log."""
        now = datetime.now(timezone.utc)

        # Mark fired
        await session.execute(
            update(TradeTrigger).where(TradeTrigger.id == trigger.id).values(status="fired", fired_at=now)
        )

        # Get the symbol from the linked AssetAnalysis or condition_json
        analysis = await session.get(AssetAnalysis, trigger.asset_analysis_id) if trigger.asset_analysis_id else None
        symbol = analysis.symbol if analysis else None
        if not symbol:
            try:
                cond_dict = json.loads(trigger.condition_json) if trigger.condition_json else {}
                symbol = cond_dict.get("symbol")
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        # Log activity
        condition = {}
        try:
            condition = json.loads(trigger.condition_json) if trigger.condition_json else {}
        except Exception as json_err:
            logger.debug(f"Failed to parse trigger {trigger.id} condition_json for activity log: {json_err}")

        session.add(
            ActivityLog(
                category="trading",
                description=(
                    f"Trigger FIRED: id={trigger.id} type={trigger.trigger_type} "
                    f"symbol={symbol} condition={json.dumps(condition)[:200]}"
                ),
                related_id=trigger.id,
                actor="trigger_checker",
            )
        )
        await safe_commit(session, label="fire_trigger")
        logger.info(f"Trigger {trigger.id} fired: {trigger.trigger_type} for {symbol}")
        return symbol

    # ------------------------------------------------------------------
    # Condition evaluators (pure logic, no LLM call)
    # ------------------------------------------------------------------

    async def _evaluate_trigger(self, trigger: TradeTrigger) -> "bool | str":
        """Evaluasi apakah kondisi terpenuhi (True), belum (False), kedaluwarsa ('expired'), atau cacat ('invalid')."""
        trigger_type = trigger.trigger_type
        if trigger_type and trigger_type.startswith("price_") and trigger_type not in ("price_level", "price"):
            trigger_type = "price_level"

        try:
            condition = json.loads(trigger.condition_json) if trigger.condition_json else {}
        except Exception:
            logger.warning(f"Trigger {trigger.id} has invalid condition_json")
            return "invalid"

        # Check TTL expiration for non-time triggers
        if trigger_type in ("price_level", "price", "indicator", "news"):
            if self._trigger_age_exceeded(trigger, max_hours=self.max_age_hours):
                return "expired"

        if trigger_type in ("price_level", "price"):
            return await self._check_price_level(trigger, condition)
        elif trigger_type == "indicator":
            return await self._check_indicator(trigger, condition)
        elif trigger_type in ("time", "force_close", "cancel_pending", "order_ttl", "cancel_pending_order"):
            return self._check_time(trigger, condition)
        elif trigger_type in ("macro_event", "macro", "post_news"):
            return self._check_macro_event(trigger, condition)
        elif trigger_type == "news":
            # News triggers are processed via NewsWatcher or expired by TTL
            return False
        else:
            logger.debug(f"Unknown trigger type: {trigger_type}")
            return "invalid"

    def _check_macro_event(self, trigger: TradeTrigger, condition: dict) -> "bool | str":
        """
        Evaluates macro_event triggers (e.g. post-NFP/CPI settlement).
        Fires only after the post-event settlement window (default 15 minutes) has elapsed.
        """
        raw_time = condition.get("event_time") or condition.get("time") or condition.get("release_time")
        if not raw_time:
            return False

        try:
            if isinstance(raw_time, (int, float)):
                event_dt = datetime.fromtimestamp(raw_time, tz=timezone.utc)
            else:
                import dateutil.parser as dparser

                event_dt = dparser.parse(str(raw_time))
                if event_dt.tzinfo is None:
                    event_dt = event_dt.replace(tzinfo=timezone.utc)

            settlement_mins = float(condition.get("settlement_minutes", 15.0))
            fire_dt = event_dt + timedelta(minutes=settlement_mins)
            now_dt = clock.now()

            if now_dt >= fire_dt:
                if (now_dt - fire_dt).total_seconds() > 7200:
                    return "expired"
                return True
            return False
        except Exception as e:
            logger.debug(f"Error checking macro_event trigger {trigger.id}: {e}")
            return False

    async def _check_price_level(self, trigger: TradeTrigger, condition: dict) -> "bool | str":
        """Evaluasi harga crossing level (above/below)."""
        raw_price = condition.get("price") if condition.get("price") is not None else condition.get("target_price")
        direction = condition.get("direction") or condition.get("condition")  # "above" or "below"
        symbol = condition.get("symbol")
        if not symbol:
            try:
                if hasattr(trigger, "analysis") and trigger.analysis:
                    symbol = getattr(trigger.analysis, "symbol", None)
            except Exception:
                symbol = None
            if not symbol and getattr(trigger, "asset_analysis_id", None):
                try:
                    async with get_session() as s:
                        row = await s.get(AssetAnalysis, trigger.asset_analysis_id)
                        if row:
                            symbol = row.symbol
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

        if (raw_price is None or not direction) and condition.get("detail"):
            import re

            text = condition.get("detail", "").lower()
            above_m = re.search(r"(?:above|break[s]?\s+above|over|reache[s]?|hit[s]?)\s+([\d,]+(?:\.\d+)?)", text)
            below_m = re.search(r"(?:below|break[s]?\s+below|under|drop[s]?\s+to)\s+([\d,]+(?:\.\d+)?)", text)
            if above_m and raw_price is None:
                try:
                    raw_price = float(above_m.group(1).replace(",", ""))
                    direction = "above"
                except ValueError:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            elif below_m and raw_price is None:
                try:
                    raw_price = float(below_m.group(1).replace(",", ""))
                    direction = "below"
                except ValueError:
                    logging.getLogger("monika.suppressed").debug("suppressed")

        if raw_price is None or not direction or not symbol:
            # Pastikan trigger tidak menyebabkan infinite loop jika malformed
            return "invalid"

        try:
            price = float(raw_price)
        except ValueError, TypeError:
            logger.warning(f"Invalid price value '{raw_price}' in trigger {trigger.id}")
            return "invalid"

        async with get_session() as session:
            from monika.domain.market.instrument_identity import symbol_query_aliases
            from monika.infrastructure.database.models import PriceOHLCV

            sym_aliases = symbol_query_aliases(symbol)
            tf = condition.get("timeframe")
            stmt = select(PriceOHLCV).where(PriceOHLCV.symbol.in_(sym_aliases))
            if tf:
                stmt = stmt.where(PriceOHLCV.timeframe == str(tf).strip().upper())
            stmt = stmt.order_by(PriceOHLCV.timestamp.desc()).limit(1)

            last_bar = (await session.execute(stmt)).scalar_one_or_none()

            if last_bar is None:
                return False

            bar_ts = getattr(last_bar, "timestamp", None)
            if isinstance(bar_ts, datetime):
                now = clock.now()
                if bar_ts.tzinfo is None:
                    bar_ts = bar_ts.replace(tzinfo=timezone.utc)
                if (now - bar_ts).total_seconds() > 7200:
                    logger.debug(
                        f"TriggerChecker: bar data for {symbol} is older than 2h ({last_bar.timestamp}), skipping price level trigger."
                    )
                    return False

            try:
                current_price = float(last_bar.close)
            except ValueError, TypeError:
                return False

            # If sell invalidation/stop condition (below), check real-time ask price if available
            if direction == "below" and self._mt5 and hasattr(self._mt5, "get_current_price"):
                try:
                    q = await self._mt5.get_current_price(symbol)
                    if q and isinstance(q, dict) and q.get("ask"):
                        current_price = float(q["ask"])
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

            is_met = False
            if direction == "above":
                is_met = current_price >= price
            elif direction == "below":
                is_met = current_price <= price

            if not is_met:
                return False

            min_vol = condition.get("min_volume")
            if min_vol is not None:
                try:
                    vol = float(getattr(last_bar, "volume", 0.0) or 0.0)
                    if vol < float(min_vol):
                        return False
                except ValueError, TypeError:
                    logging.getLogger("monika.suppressed").debug("suppressed")

            return True

        return False

    async def _check_indicator(self, trigger: TradeTrigger, condition: dict) -> "bool | str":
        """Evaluasi nilai indikator crossing threshold."""
        indicator_name = condition.get("indicator")
        symbol = condition.get("symbol")
        if not symbol:
            try:
                if hasattr(trigger, "analysis") and trigger.analysis:
                    symbol = getattr(trigger.analysis, "symbol", None)
            except Exception:
                symbol = None
            if not symbol and getattr(trigger, "asset_analysis_id", None):
                try:
                    async with get_session() as s:
                        row = await s.get(AssetAnalysis, trigger.asset_analysis_id)
                        if row:
                            symbol = row.symbol
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

        timeframe = condition.get("timeframe", "H4")
        raw_threshold = condition.get("threshold")
        direction = condition.get("direction")  # "above" or "below"

        if not indicator_name or not symbol or not direction or raw_threshold is None:
            return "invalid"

        try:
            threshold = float(raw_threshold)
        except ValueError, TypeError:
            logger.warning(f"Invalid threshold value '{raw_threshold}' in trigger {trigger.id}")
            return "invalid"

        async with get_session() as session:
            from monika.domain.market.instrument_identity import symbol_query_aliases

            sym_aliases = symbol_query_aliases(symbol)
            row = (
                await session.execute(
                    select(TechnicalIndicator)
                    .where(TechnicalIndicator.symbol.in_(sym_aliases))
                    .where(TechnicalIndicator.timeframe == timeframe)
                    .where(TechnicalIndicator.indicator_name == indicator_name)
                    .order_by(TechnicalIndicator.timestamp.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            if row is None:
                return False

            row_ts = getattr(row, "timestamp", None)
            if isinstance(row_ts, datetime):
                now = clock.now()
                if row_ts.tzinfo is None:
                    row_ts = row_ts.replace(tzinfo=timezone.utc)
                if (now - row_ts).total_seconds() > 86400:
                    logger.debug(
                        f"TriggerChecker: indicator data for {symbol} {indicator_name} is older than 24h, skipping."
                    )
                    return False

            try:
                value = json.loads(row.value_json)
                # Untuk nilai numerik sederhana (RSI, SMA, dll.)
                if isinstance(value, (int, float)):
                    numeric = float(value)
                # Untuk struktur dict (MACD, BBANDS, STOCH)
                elif isinstance(value, dict):
                    requested_key = condition.get("field") or condition.get("key") or condition.get("sub_key")
                    if requested_key and requested_key in value and value[requested_key] is not None:
                        numeric = float(value[requested_key])
                    else:
                        ind_upper = indicator_name.upper() if indicator_name else ""
                        if "BBAND" in ind_upper or "BOLLINGER" in ind_upper:
                            target_k = "lower" if direction == "above" else "upper"
                            if target_k in value and value[target_k] is not None:
                                numeric = float(value[target_k])
                            elif "middle" in value and value["middle"] is not None:
                                numeric = float(value["middle"])
                            else:
                                numeric = float(next(v for v in value.values() if v is not None))
                        elif "MACD" in ind_upper:
                            target_k = condition.get("field", "macd")
                            if target_k in value and value[target_k] is not None:
                                numeric = float(value[target_k])
                            elif "macd" in value and value["macd"] is not None:
                                numeric = float(value["macd"])
                            elif "hist" in value and value["hist"] is not None:
                                numeric = float(value["hist"])
                            else:
                                numeric = float(next(v for v in value.values() if v is not None))
                        elif "STOCH" in ind_upper:
                            if "k" in value and value["k"] is not None:
                                numeric = float(value["k"])
                            elif "slowk" in value and value["slowk"] is not None:
                                numeric = float(value["slowk"])
                            else:
                                numeric = float(next(v for v in value.values() if v is not None))
                        else:
                            numeric = float(next(v for v in value.values() if v is not None))
                else:
                    return False

                if direction == "above":
                    return numeric >= float(threshold)
                elif direction == "below":
                    return numeric <= float(threshold)
            except TypeError, ValueError, StopIteration:
                logging.getLogger("monika.suppressed").debug("suppressed")

        return False

    @staticmethod
    def _check_time(trigger: TradeTrigger, condition: dict) -> "bool | str":
        """Evaluasi waktu tercapai (time-based)."""
        fire_at_str = condition.get("fire_at")
        if fire_at_str:
            try:
                fire_at = datetime.fromisoformat(fire_at_str)
                if fire_at.tzinfo is None:
                    fire_at = fire_at.replace(tzinfo=timezone.utc)
                return datetime.now(timezone.utc) >= fire_at
            except ValueError:
                return "invalid"

        return TriggerChecker._trigger_age_exceeded(trigger, max_hours=6)

    @staticmethod
    def _trigger_age_exceeded(trigger: TradeTrigger, max_hours: float) -> bool:
        """Safety net: True jika usia trigger melebihi `max_hours`."""
        if trigger.created_at is None:
            return False
        created = trigger.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - created
        return age > timedelta(hours=max_hours)

    async def validate_trigger_with_jev(
        self,
        trigger: TradeTrigger,
        current_price: Optional[float] = None,
        symbol: Optional[str] = None,
        macro_context: Optional[str] = None,
    ) -> dict:
        """
        Evaluates whether a pending trade trigger remains valid given market price and macro context
        using TypeSafe Jev System One decision primitives.
        """
        try:
            from typesafe_sdk import Noul, Score

            from monika.infrastructure.providers.llm_factory import get_client_for_task

            client = get_client_for_task("jev_trigger_validator", self.settings)

            created = trigger.created_at
            if created and created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            age_hours = (datetime.now(timezone.utc) - created).total_seconds() / 3600 if created else 0.0

            resolved_symbol = (
                symbol
                or getattr(getattr(trigger, "analysis", None), "symbol", None)
                or getattr(trigger, "symbol", "UNKNOWN")
            )

            state = {
                "symbol": resolved_symbol,
                "trigger_type": trigger.trigger_type,
                "trigger_condition": trigger.condition_json,
                "current_price": current_price,
                "age_hours": round(age_hours, 1),
                "macro_context": (macro_context or "")[:500],
            }

            questions = {
                "is_still_valid": Noul(
                    instructions="Is this trade trigger still structurally valid and actionable given current price action and elapsed time?"
                ),
                "invalidation_risk": Score(
                    instructions="Rate the risk that this trigger has been invalidated by market regime change",
                    criteria=[
                        "No risk — setup intact",
                        "Low risk — minor deviation",
                        "Moderate risk — requires fresh check",
                        "High risk — conditions severely invalidated",
                    ],
                ),
            }

            res = await client.classify_json(prompt="", state=state, jev_questions=questions)
            return res or {}
        except Exception as e:
            logger.debug(f"Trigger Jev validation bypassed: {e}")
            return {}
