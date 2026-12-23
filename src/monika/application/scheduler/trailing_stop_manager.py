# ==============================================================================
# File: scheduler/trailing_stop_manager.py
# ==============================================================================

"""
Trailing Stop Manager: Manajemen trailing stop berbasis ATR.

Strategi:
- Jika profit mencapai X * ATR -> geser Stop Loss ke Breakeven (BE).
- Jika profit mencapai 2X * ATR -> aktifkan Trailing Stop dengan jarak Y * ATR.
(Hanya berjalan jika `trailing_stop.enabled` = true di settings).
"""

import asyncio
from datetime import datetime, timezone
import json
import logging
import math
from typing import Any, AsyncContextManager, Dict, List, Optional

from monika.application.analysis.memory._outbox_enqueue_helper import (
    enqueue_position_close_safe,
    enqueue_trade_close_outbox_safe,
)
from monika.application.scheduler._trailing_stop_evaluators import (
    check_position,
    evaluate_custom_exit_mode,
)
import monika.core.primitives.clock as clock
from monika.core.risk.trailing_math import (
    LONDON_GOLD_INTRADAY_MODE,
    R_TRAILING_MODES,
    compute_r_ratchet_stop,
)
from monika.domain.ports.runtime_ports import get_pip_size as _get_pip_size
from monika.domain.ports.scheduler_trade_store_port import SchedulerTradeStorePort

logger = logging.getLogger("TradingAgent.TrailingStop")
_EXPORTED_SEAMS = (
    datetime,
    json,
    LONDON_GOLD_INTRADAY_MODE,
    R_TRAILING_MODES,
    compute_r_ratchet_stop,
    _get_pip_size,
)


def _trade_store() -> SchedulerTradeStorePort:
    from monika.core.container import resolve_port

    return resolve_port("scheduler_trade_store", SchedulerTradeStorePort)


def get_session(*, read_only: bool = True) -> AsyncContextManager[Any]:
    """Open a managed persistence transaction via SchedulerTradeStorePort (read-only by default)."""
    return _trade_store().open_tx(read_only=read_only)


class TrailingStopManager:
    """
    Mengelola trailing stop otomatis untuk setiap posisi terbuka.
    Periode pemantauan (default 10 menit) diatur di konfigurasi.
    """

    def __init__(self, settings: dict, execution_service=None, recovery_event=None, state_cache=None):
        self.settings = settings
        self.execution_service = execution_service
        self._recovery_event = recovery_event
        from monika.application.scheduler.position_state_cache import get_position_state_cache

        self.state_cache = state_cache or get_position_state_cache()
        trail_cfg = settings.get("trading", {}).get("trailing_stop") or settings.get("trailing_stop", {})
        self.enabled = trail_cfg.get("enabled", True)
        self.sleeve_exit_engine_enabled = bool(trail_cfg.get("sleeve_exit_engine_enabled", True))
        self.breakeven_atr_multiple = float(trail_cfg.get("breakeven_atr_multiple", 1.8))
        self.trail_atr_multiple = float(trail_cfg.get("trail_atr_multiple", 1.8))
        self.check_timeframe = trail_cfg.get("timeframe", "H1")
        self.interval_minutes = float(trail_cfg.get("check_interval_minutes", 10))
        self.partial_tp_enabled = bool(trail_cfg.get("partial_tp_enabled", True))
        self.partial_tp1_fraction = float(trail_cfg.get("partial_tp1_fraction", 0.60))
        self.partial_tp1_atr_multiple = float(trail_cfg.get("partial_tp1_atr_multiple", 1.00))
        self.partial_tp1_be_buffer_atr = float(trail_cfg.get("partial_tp1_be_buffer_atr", 0.05))
        self.runner_tp2_atr_multiple = float(trail_cfg.get("runner_tp2_atr_multiple", 2.25))
        self._partial_tp1_done_tickets: set[int] = set()
        self._running = False
        self._is_forex_blocked = False
        self._defer_db_writes = False
        self._deferred_override_updates: list[tuple[int, str]] = []
        self._deferred_close_syncs: list[dict[str, Any]] = []
        self._deferred_paper_sl_syncs: list[tuple[int, float]] = []
        self._stop_event = asyncio.Event()
        from monika.domain.execution.order_emulator import ClientOrderEmulator

        self.order_emulator = ClientOrderEmulator(
            execution_service=self.execution_service,
            settings=self.settings,
        )

    async def run_once(
        self,
        prefetched_positions: Optional[List[Any]] = None,
        prefetched_account: Optional[Any] = None,
        prefetched_mt5_positions: Optional[List[Dict[str, Any]]] = None,
    ) -> dict:
        """Cek semua posisi terbuka, update stop loss (BE/Trailing) bila memenuhi syarat."""
        from monika.core.risk.trailing_math import FIXED_HORIZON_MODE, parse_trailing_override

        ai_engine = str(self.settings.get("trading", {}).get("ai_engine") or "").strip().lower()
        sleeve_only = (not self.enabled) and self.sleeve_exit_engine_enabled
        fixed_horizon_only = (not self.enabled) and (not sleeve_only) and ai_engine == "macro_regime_council"
        if (not self.enabled and not sleeve_only and not fixed_horizon_only) or not self.execution_service:
            return {"skipped": True, "reason": "disabled_or_no_execution_service"}
        _sleeve_exit_modes = frozenset(
            {
                FIXED_HORIZON_MODE,
                "equity_sma5_d1",
                "equity_intraday_eod",
                "d1_atr_trail",
                "metals_m15_be65",
                "metals_h4_ema20_trail",
                "crypto_donchian_h4",
                LONDON_GOLD_INTRADAY_MODE,
                "ai_r_ratchet",
            }
        )

        now = clock.now()
        weekday = now.weekday()
        hour = now.hour
        # Market close window for forex (crypto 24/7 is exempt)
        is_friday_close = weekday == 4 and 20 <= hour <= 21
        is_sunday_open = weekday == 6 and 20 <= hour <= 21
        is_saturday = weekday == 5  # Tetap block sabtu untuk forex
        self._is_forex_blocked = is_friday_close or is_sunday_open or is_saturday

        store = _trade_store()
        self._defer_db_writes = True
        self._deferred_override_updates = []
        self._deferred_close_syncs = []
        self._deferred_paper_sl_syncs = []
        try:
            async with get_session() as session:
                # PRD NFR-4: Trailing stop & capital protection remain active during trading_paused/system_paused;
                # only skip when emergency kill_switch is actively liquidating everything.
                kill_vals = await store.list_kill_switch_values(tx=session)
                for kill_val in kill_vals:
                    if kill_val and str(kill_val).lower().startswith("true"):
                        logger.debug("TrailingStopManager: Skipped check because kill_switch is active")
                        return {"skipped": True, "reason": "kill_switch_active"}

                from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

                eff_dry = bool(getattr(self.execution_service, "dry_run", False)) if self.execution_service else False
                eff_is_paper = resolve_paper_trading_enabled(self.settings, dry_run=eff_dry)
                gen_before = getattr(self.state_cache, "generation", None)
                if prefetched_positions is not None:
                    open_positions = [
                        p for p in prefetched_positions if bool(getattr(p, "is_paper", False)) == eff_is_paper
                    ]
                else:
                    open_positions = list(
                        await store.list_positions_by_status(
                            statuses=["open"],
                            is_paper=bool(eff_is_paper),
                            tx=session,
                        )
                    )

                # Update in-memory state cache with fresh open symbols
                from monika.domain.market.instrument_identity import canonical_tick_symbol

                open_symbols = {canonical_tick_symbol(p.symbol) for p in open_positions if getattr(p, "symbol", None)}
                if gen_before is not None:
                    self.state_cache.update_snapshot(open_symbols=open_symbols, expected_generation=gen_before)
                else:
                    self.state_cache.update_snapshot(open_symbols=open_symbols)

                if not open_positions:
                    await self.order_emulator.sync_positions([])
                    return {"positions_checked": 0}

                # Sync open positions with in-memory order emulator for sub-second tick tracking
                atr_map = {}
                for p in open_positions:
                    if p.symbol not in atr_map:
                        atr_val = await store.get_latest_atr_indicator(
                            symbols=[p.symbol],
                            timeframes=[self.check_timeframe],
                            tx=session,
                        )
                        if atr_val is not None:
                            atr_map[p.symbol] = atr_val
                await self.order_emulator.sync_positions(open_positions, atr_lookup=atr_map)

                # Reuse prefetched MT5 dicts or fetch open positions once per pass (preserves ORM boundary on open_positions)
                mt5_price_map: Dict[int, float] = {}
                raw_mt5 = prefetched_mt5_positions
                if raw_mt5 is None and self.execution_service and getattr(self.execution_service, "mt5", None):
                    try:
                        async with asyncio.timeout(5.0):
                            raw_mt5 = await self.execution_service.mt5.get_open_positions()
                    except Exception as mt5_err:
                        logger.debug(f"TrailingStopManager: Could not prefetch MT5 open positions: {mt5_err}")
                for item in raw_mt5 or ():
                    if isinstance(item, dict) and item.get("ticket") and item.get("price_current"):
                        mt5_price_map[int(item["ticket"])] = float(item["price_current"])

                adjustments = []
                for pos in open_positions:
                    if sleeve_only:
                        pos_ov = parse_trailing_override(getattr(pos, "trailing_override_json", None))
                        if str(pos_ov.get("mode") or "").strip().lower() not in _sleeve_exit_modes:
                            continue
                    elif fixed_horizon_only:
                        pos_ov = parse_trailing_override(getattr(pos, "trailing_override_json", None))
                        if pos_ov.get("mode") != FIXED_HORIZON_MODE:
                            continue
                    if pos.pair_group_id and not pos.pair_group_id.startswith("tranche_"):
                        continue
                    from monika.application.validation.data_validator import is_crypto_symbol
                    from monika.core.risk.trailing_math import (
                        is_exempt_friday_management,
                        is_mandatory_friday_cutoff_mode,
                    )

                    if (
                        self._is_forex_blocked
                        and not is_crypto_symbol(pos.symbol)
                        and not is_exempt_friday_management(
                            getattr(pos, "trailing_override_json", None),
                            source_strategy_id=getattr(pos, "source_strategy_id", None),
                            decision_source=getattr(pos, "decision_source", None),
                        )
                        and not is_mandatory_friday_cutoff_mode(getattr(pos, "trailing_override_json", None))
                    ):
                        continue
                    ticket = getattr(pos, "mt5_ticket", None)
                    price_override = mt5_price_map.get(int(ticket)) if ticket else None
                    result = await self._check_position(session, pos, current_price_override=price_override)
                    if result:
                        adjustments.append(result)
        finally:
            self._defer_db_writes = False

        await self._flush_deferred_writes(store)
        return {"positions_checked": len(open_positions), "adjustments": adjustments}

    async def _flush_deferred_writes(self, store: SchedulerTradeStorePort) -> None:
        """Persist queued trailing overrides, close syncs, and paper SL updates in one writable tx."""
        ov_updates = list(self._deferred_override_updates)
        close_syncs = list(self._deferred_close_syncs)
        sl_syncs = list(self._deferred_paper_sl_syncs)
        self._deferred_override_updates = []
        self._deferred_close_syncs = []
        self._deferred_paper_sl_syncs = []
        if not (ov_updates or close_syncs or sl_syncs):
            return
        async with get_session(read_only=False) as w_sess:
            for pos_id, ov_json in ov_updates:
                await store.update_position_trailing_override(
                    position_id=pos_id, trailing_override_json=ov_json, tx=w_sess
                )
            for item in close_syncs:
                await self._apply_paper_close_to_tx(w_sess, store, **item)
            if sl_syncs:
                from monika.application.analytics.paper_tracker import PaperTracker

                tracker = PaperTracker(self.settings)
                for analysis_id, new_sl in sl_syncs:
                    try:
                        await tracker.update_paper_trade_sl(w_sess, analysis_id, new_sl)
                    except Exception as sl_err:
                        logger.debug(f"Paper trade SL sync failed (non-fatal): {sl_err}")
            await w_sess.commit()

    async def _apply_paper_close_to_tx(
        self,
        tx: Any,
        store: SchedulerTradeStorePort,
        *,
        pos: Any,
        exit_price: float,
        reason: str,
        now_utc: datetime,
    ) -> None:
        """Persist paper position & linked PaperTradeRecord close fields on a writable session."""
        from monika.core.config.settings import get_paper_trading_config
        from monika.domain.risk.position_math import (
            compute_paper_position_pnl_usd,
            validated_stop_distance,
        )
        from monika.domain.risk.position_sizing import get_instrument_spec

        target_pos: Any = pos
        if type(tx).__module__.startswith("sqlalchemy.") and getattr(pos, "id", None) is not None:
            merged = await tx.merge(pos)
            target_pos = merged
        target_pos.status = "closed"
        target_pos.closed_at = now_utc
        if hasattr(target_pos, "exit_price"):
            target_pos.exit_price = float(exit_price)
        if hasattr(target_pos, "exit_reason"):
            target_pos.exit_reason = reason[:50]
        computed_pnl_pct: Optional[float] = None
        pt: Any = None
        if getattr(target_pos, "analysis_id", None):
            pt = await store.get_open_paper_trade_by_analysis(
                analysis_id=int(target_pos.analysis_id),
                tx=tx,
            )
            if pt:
                init_sl = pt.initial_stop_loss if pt.initial_stop_loss is not None else pt.stop_loss
                sl_dist = validated_stop_distance(pt.direction, pt.entry_price, init_sl)
                risk_pct = pt.initial_risk_pct if pt.initial_risk_pct is not None else pt.risk_pct
                if sl_dist and risk_pct and float(risk_pct) > 0:
                    move = (
                        float(exit_price) - float(pt.entry_price)
                        if pt.direction == "buy"
                        else float(pt.entry_price) - float(exit_price)
                    )
                    computed_pnl_pct = round((move / sl_dist) * float(risk_pct), 4)
                    pt.pnl_pct = computed_pnl_pct
                    pt.accounting_status = "ok"
                else:
                    pt.pnl_pct = None
                    pt.accounting_status = "invalid_initial_stop"
                pt.status = "closed"
                pt.closed_at = now_utc
                pt.exit_price = float(exit_price)
                pt.exit_reason = reason[:100]
        pt_cfg = get_paper_trading_config(getattr(self, "settings", None) or {})
        init_bal = float(pt_cfg.get("initial_balance", 10000.0))
        spec = get_instrument_spec(target_pos.symbol)
        usd_pnl = compute_paper_position_pnl_usd(
            direction=getattr(target_pos, "direction", "buy"),
            entry_price=getattr(target_pos, "entry_price", None),
            exit_price=float(exit_price),
            volume=getattr(target_pos, "volume", None),
            pip_size=spec.pip_size if spec else None,
            pip_value_per_lot=spec.pip_value_per_lot if spec else None,
            pnl_pct=computed_pnl_pct,
            initial_balance=init_bal,
        )
        if usd_pnl is not None:
            target_pos.pnl = usd_pnl
            if hasattr(target_pos, "accounting_status"):
                target_pos.accounting_status = "ok"
        elif hasattr(target_pos, "accounting_status"):
            target_pos.accounting_status = "unreconciled_missing_deal"
        paper_pt_id: Optional[int] = (
            getattr(pt, "id", None) if getattr(target_pos, "analysis_id", None) and pt else None
        )
        if computed_pnl_pct is not None or usd_pnl is not None:
            await enqueue_trade_close_outbox_safe(
                is_paper=True,
                entity_id=paper_pt_id if paper_pt_id is not None else getattr(target_pos, "id", None),
                symbol=getattr(target_pos, "symbol", None),
                close_path="trailing_stop_manager_paper",
                exit_reason=reason[:100],
                direction=getattr(target_pos, "direction", None),
                entry_price=getattr(target_pos, "entry_price", None),
                exit_price=float(exit_price),
                pnl_usd=usd_pnl,
                pnl_pct=computed_pnl_pct,
                source_strategy_id=getattr(target_pos, "source_strategy_id", None),
                decision_source=getattr(target_pos, "decision_source", None),
                analysis_id=getattr(target_pos, "analysis_id", None),
                position_id=getattr(target_pos, "id", None),
                paper_trade_id=paper_pt_id,
                broker_ticket=getattr(target_pos, "mt5_ticket", None),
                closed_at=now_utc,
                tx=tx,
            )

    async def _check_position(self, session: Any, pos: Any, current_price_override: Optional[float] = None) -> dict:
        """Evaluasi logika Breakeven & Trailing per posisi."""
        return await check_position(self, session, pos, current_price_override=current_price_override)

    async def _close_position_with_paper_sync(
        self,
        session: Any,
        pos: Any,
        *,
        requested_by: str,
        reason: str,
        exit_price: float,
    ) -> bool:
        """Close MT5/broker position cleanly and mirror exit to linked PaperTradeRecord."""
        close_ok = False
        if self.execution_service and pos.mt5_ticket:
            try:
                res = await self.execution_service.close_position_by_ticket(
                    pos.mt5_ticket,
                    requested_by=requested_by,
                    reason=reason,
                )
                close_ok = bool(isinstance(res, dict) and res.get("success"))
            except Exception as close_err:
                logger.error(
                    f"[TrailingStopManager] Close failed for {pos.symbol} ticket={pos.mt5_ticket}: {close_err}"
                )
                close_ok = False
        elif getattr(pos, "is_paper", False):
            close_ok = True

        if close_ok and getattr(pos, "is_paper", False):
            now_utc = clock.now()
            if now_utc.tzinfo is None:
                now_utc = now_utc.replace(tzinfo=timezone.utc)
            if self._defer_db_writes and type(session).__module__.startswith("sqlalchemy."):
                pos.status = "closed"
                pos.closed_at = now_utc
                self._deferred_close_syncs.append(
                    {"pos": pos, "exit_price": float(exit_price), "reason": reason, "now_utc": now_utc}
                )
            else:
                await self._apply_paper_close_to_tx(
                    session, _trade_store(), pos=pos, exit_price=float(exit_price), reason=reason, now_utc=now_utc
                )
                await session.commit()
        elif close_ok and not (self._defer_db_writes and type(session).__module__.startswith("sqlalchemy.")):
            await enqueue_position_close_safe(pos, "trailing_stop_manager", reason, exit_price=exit_price, tx=session)
            await session.commit()
        return close_ok

    async def _evaluate_custom_exit_mode(
        self,
        *,
        session: Any,
        pos: Any,
        override_cfg: Dict[str, Any],
        current_price: float,
        entry: float,
        current_sl: Optional[float],
        atr: float,
    ) -> tuple[bool, Optional[float], str, Optional[dict[str, Any]]]:
        """Handle deterministic exit modes (equity_sma5_d1, metals_m15_be65, metals_h4_ema20_trail)."""
        return await evaluate_custom_exit_mode(
            self,
            session=session,
            pos=pos,
            override_cfg=override_cfg,
            current_price=current_price,
            entry=entry,
            current_sl=current_sl,
            atr=atr,
        )

    async def start(self) -> None:
        """Looping pemantauan trailing stop (continuous)."""
        self._running = True
        if not self.enabled:
            logger.info("TrailingStopManager: disabled in settings (idling)")
            while self._running:
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=3600)
                    break
                except asyncio.TimeoutError:
                    logger.debug("TrailingStopManager market-closed 1h sleep elapsed.")
                except asyncio.CancelledError:
                    break
            return

        logger.info(f"TrailingStopManager started (interval: {self.interval_minutes}min)")

        if self._recovery_event:
            logger.info("[TrailingStopManager] Waiting for recovery event before first check pass...")
            try:
                await asyncio.wait_for(self._recovery_event.wait(), timeout=180.0)
                logger.info("[TrailingStopManager] Recovery complete, starting trailing stop loop.")
            except asyncio.TimeoutError:
                logger.warning("[TrailingStopManager] Recovery wait timed out (180s). Proceeding anyway.")

        while self._running:
            try:
                result = await self.run_once()
                if result.get("adjustments"):
                    logger.info(f"Trailing stop adjustments: {result['adjustments']}")
            except Exception as e:
                logger.error(f"TrailingStopManager error: {e}")

            sleep_duration = self.interval_minutes * 60
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_duration)
                break
            except asyncio.TimeoutError:
                logger.debug("TrailingStopManager %ss sleep elapsed.", sleep_duration)

    # Backwards compatibility alias
    check_once = run_once

    def stop(self) -> None:
        self._running = False
        self._stop_event.set()

    async def on_tick(self, event: Any) -> None:
        """
        EventBus subscriber handler for TickPriceEvent.
        First delegates to ClientOrderEmulator for fast in-memory trailing/BE evaluation.
        Falls back to DB check only if not yet tracked in emulator.
        """
        if not self.enabled:
            return

        # Fast path 1: in-memory emulator tick evaluation
        if self.order_emulator:
            adjustments = await self.order_emulator.on_tick(event)
            if adjustments:
                logger.info(f"[TrailingStopManager][Emulator] Adjustments: {adjustments}")
                return

        symbol = getattr(event, "symbol", "")
        if not symbol:
            return

        from monika.domain.market.instrument_identity import canonical_tick_symbol, symbol_query_aliases

        sym_clean = canonical_tick_symbol(symbol)

        # If emulator is already tracking this symbol in memory and returned no adjustments,
        # the tick was fully evaluated in RAM -> return immediately (0 DB sessions).
        if self.order_emulator:
            tracked = self.order_emulator.get_all_tracked()
            if any(getattr(p, "symbol", "") == sym_clean for p in tracked.values()):
                return

        # Fast path 2: state cache check (0 DB sessions when flat or symbol has no open position)
        if self.state_cache.is_fresh() and not self.state_cache.has_open_position(sym_clean):
            return

        # Throttle DB checks per symbol to at most once per second to prevent DB pool thrashing
        if not hasattr(self, "_last_tick_check"):
            self._last_tick_check = {}
        evt_time = getattr(event, "timestamp", None) or clock.now()
        now_ts = evt_time.timestamp()
        if now_ts - self._last_tick_check.get(sym_clean, 0) < 1.0:
            return
        self._last_tick_check[sym_clean] = now_ts

        from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

        eff_dry = bool(getattr(self.execution_service, "dry_run", False)) if self.execution_service else False
        eff_is_paper = resolve_paper_trading_enabled(self.settings, dry_run=eff_dry)
        if not (self.state_cache.is_fresh() and self.state_cache.is_kill_fresh()):
            await self.state_cache.ensure_fresh(session_factory=get_session, is_paper=eff_is_paper)
            if (
                self.state_cache.is_fresh()
                and self.state_cache.is_kill_fresh()
                and not self.state_cache.has_open_position(sym_clean)
            ):
                return

        if len(self._last_tick_check) > 512:
            for old_sym in list(self._last_tick_check.keys())[:256]:
                self._last_tick_check.pop(old_sym, None)

        store = _trade_store()
        try:
            async with get_session() as session:
                gen_before = getattr(self.state_cache, "generation", None)
                positions: list[Any] = await store.list_positions_by_status(
                    statuses=["open"],
                    is_paper=bool(eff_is_paper),
                    symbols=symbol_query_aliases(symbol),
                    tx=session,
                )

                if not positions:
                    if gen_before is not None:
                        self.state_cache.mark_symbol_closed(sym_clean, expected_generation=gen_before)
                    else:
                        self.state_cache.mark_symbol_closed(sym_clean)
                    return

                self.state_cache.mark_symbol_open(sym_clean)

                for pos in positions:
                    if pos.pair_group_id and not pos.pair_group_id.startswith("tranche_"):
                        continue
                    from monika.application.validation.data_validator import is_crypto_symbol

                    if self._is_forex_blocked and not is_crypto_symbol(pos.symbol):
                        continue

                    bid = getattr(event, "bid", 0.0)
                    ask = getattr(event, "ask", 0.0)
                    tick_price = getattr(event, "last", 0.0)
                    if not tick_price or not math.isfinite(float(tick_price)) or float(tick_price) <= 0:
                        direction = (pos.direction or "").upper()
                        tick_price = bid if direction == "BUY" else (ask or bid)
                    if not tick_price or not math.isfinite(float(tick_price)) or float(tick_price) <= 0:
                        continue

                    adj = await self._check_position(session, pos, current_price_override=tick_price)
                    if adj:
                        logger.info(
                            f"[TrailingStopManager][on_tick] Position {pos.symbol} ticket={pos.mt5_ticket} adjusted: {adj}"
                        )

                    # Register newly resolved position into emulator for future in-memory tick speed
                    if pos.mt5_ticket and pos.entry_price and pos.sl:
                        try:
                            pos_atr_opt = await store.get_latest_atr_indicator(
                                symbols=symbol_query_aliases(pos.symbol),
                                timeframes=[self.check_timeframe, "H4", "D1", "H1", "M15"],
                                tx=session,
                            )
                            pos_atr = float(pos_atr_opt or 0.0)

                            from monika.application.scheduler._trailing_stop_helpers import is_partial_tp1_persisted
                            from monika.domain.risk.instruments.instruments import get_instrument_spec

                            pos_spec = get_instrument_spec(pos.symbol)
                            emu_meta: dict[str, Any] = {
                                "initial_sl": float(pos.sl),
                                "volume": float(getattr(pos, "volume", 0.0) or 0.0),
                                "volume_min": float(pos_spec.min_lot) if pos_spec is not None else 0.01,
                                "volume_step": float(pos_spec.lot_step) if pos_spec is not None else 0.01,
                                "partial_tp1_executed": is_partial_tp1_persisted(pos)
                                or (int(pos.mt5_ticket) in self._partial_tp1_done_tickets),
                            }
                            raw_tick_ov = getattr(pos, "trailing_override_json", None)
                            if isinstance(raw_tick_ov, str) and raw_tick_ov:
                                emu_meta["trailing_override_json"] = raw_tick_ov

                            await self.order_emulator.register_position(
                                ticket=int(pos.mt5_ticket),
                                symbol=pos.symbol,
                                direction=pos.direction,
                                entry_price=float(pos.entry_price),
                                current_sl=float(pos.sl),
                                atr=pos_atr,
                                current_tp=float(pos.tp) if pos.tp else None,
                                analysis_id=pos.analysis_id,
                                pair_group_id=pos.pair_group_id,
                                metadata=emu_meta,
                            )
                        except Exception as exc:
                            logger.debug("TrailingStopManager emulated SL audit skipped: %s", exc)
        except Exception as e:
            logger.debug(f"[TrailingStopManager] on_tick failed for {sym_clean}: {e}")
