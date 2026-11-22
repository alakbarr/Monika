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
import json
import logging
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.core.risk.trailing_math import R_TRAILING_MODES, compute_r_ratchet_stop
from monika.infrastructure.database.db import get_session
from monika.infrastructure.database.models import Position, PriceOHLCV, TechnicalIndicator

logger = logging.getLogger("TradingAgent.TrailingStop")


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
        self.breakeven_atr_multiple = float(trail_cfg.get("breakeven_atr_multiple", 1.8))
        self.trail_atr_multiple = float(trail_cfg.get("trail_atr_multiple", 1.8))
        self.check_timeframe = trail_cfg.get("timeframe", "H1")
        self.interval_minutes = float(trail_cfg.get("check_interval_minutes", 10))
        self._running = False
        self._is_forex_blocked = False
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
    ) -> dict:
        """Cek semua posisi terbuka, update stop loss (BE/Trailing) bila memenuhi syarat."""
        if not self.enabled or not self.execution_service:
            return {"skipped": True, "reason": "disabled_or_no_execution_service"}

        now = clock.now()
        weekday = now.weekday()
        hour = now.hour
        # Market close window for forex (crypto 24/7 is exempt)
        is_friday_close = weekday == 4 and 20 <= hour <= 21
        is_sunday_open = weekday == 6 and 20 <= hour <= 21
        is_saturday = weekday == 5  # Tetap block sabtu untuk forex
        self._is_forex_blocked = is_friday_close or is_sunday_open or is_saturday

        async with get_session() as session:
            # PRD NFR-4: Trailing stop & capital protection remain active during trading_paused/system_paused;
            # only skip when emergency kill_switch is actively liquidating everything.
            from monika.infrastructure.database.models import SystemConfig

            kill_cfgs = (
                (await session.execute(select(SystemConfig).where(SystemConfig.key == "kill_switch"))).scalars().all()
            )
            for kill_cfg in kill_cfgs:
                if kill_cfg and kill_cfg.value and str(kill_cfg.value).lower().startswith("true"):
                    logger.debug("TrailingStopManager: Skipped check because kill_switch is active")
                    return {"skipped": True, "reason": "kill_switch_active"}

            from monika.domain.risk.mode_resolver import resolve_paper_trading_enabled

            eff_dry = bool(getattr(self.execution_service, "dry_run", False)) if self.execution_service else False
            eff_is_paper = resolve_paper_trading_enabled(self.settings, dry_run=eff_dry)
            if prefetched_positions is not None:
                open_positions = [
                    p for p in prefetched_positions if bool(getattr(p, "is_paper", False)) == eff_is_paper
                ]
            else:
                open_positions = list(
                    (
                        await session.execute(
                            select(Position).where(
                                Position.status == "open",
                                Position.is_paper.is_(bool(eff_is_paper)),
                            )
                        )
                    )
                    .scalars()
                    .all()
                )

            # Update in-memory state cache with fresh open symbols
            from monika.domain.market.instrument_identity import canonical_tick_symbol

            open_symbols = {canonical_tick_symbol(p.symbol) for p in open_positions if getattr(p, "symbol", None)}
            self.state_cache.update_snapshot(open_symbols=open_symbols)

            if not open_positions:
                await self.order_emulator.sync_positions([])
                return {"positions_checked": 0}

            # Sync open positions with in-memory order emulator for sub-second tick tracking
            atr_map = {}
            for p in open_positions:
                if p.symbol not in atr_map:
                    atr_row = (
                        await session.execute(
                            select(TechnicalIndicator)
                            .where(TechnicalIndicator.symbol == p.symbol)
                            .where(TechnicalIndicator.timeframe == self.check_timeframe)
                            .where(TechnicalIndicator.indicator_name == "ATR_14")
                            .order_by(TechnicalIndicator.timestamp.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if atr_row:
                        import json

                        try:
                            atr_map[p.symbol] = float(json.loads(atr_row.value_json))
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
            await self.order_emulator.sync_positions(open_positions, atr_lookup=atr_map)

            adjustments = []
            for pos in open_positions:
                if pos.pair_group_id and not pos.pair_group_id.startswith("tranche_"):
                    continue
                from monika.application.validation.data_validator import is_crypto_symbol

                if self._is_forex_blocked and not is_crypto_symbol(pos.symbol):
                    continue
                result = await self._check_position(session, pos)
                if result:
                    adjustments.append(result)

        return {"positions_checked": len(open_positions), "adjustments": adjustments}

    async def _check_position(
        self, session: AsyncSession, pos: Position, current_price_override: Optional[float] = None
    ) -> dict:
        """Evaluasi logika Breakeven & Trailing per posisi."""
        if not pos.sl or not pos.entry_price or not pos.mt5_ticket:
            return {}

        # Per-position news window check
        from datetime import timedelta

        from monika.domain.market.currency_utils import get_symbol_currencies
        from monika.infrastructure.database.models import EconomicCalendar

        news_window_minutes = self.settings.get("trading", {}).get("risk", {}).get("news_window_minutes", 30)
        window = timedelta(minutes=news_window_minutes)
        now = clock.now()

        # Minimum hold time check: 15 minutes hold required before auto-breakeven/trailing stop
        opened_at_val = getattr(pos, "opened_at", None)
        if isinstance(opened_at_val, datetime):
            pos_open = opened_at_val if opened_at_val.tzinfo else opened_at_val.replace(tzinfo=timezone.utc)
            if (now - pos_open).total_seconds() < 900:  # 15 min minimum hold
                logger.debug(
                    f"[TrailingStopManager] Position {pos.symbol} (ticket {pos.mt5_ticket}) "
                    f"held < 15m ({(now - pos_open).total_seconds():.0f}s), skipping adjustment."
                )
                return {}

        try:
            pos_currencies = get_symbol_currencies(pos.symbol)
            upcoming_pos_news = (
                await session.execute(
                    select(EconomicCalendar)
                    .where(EconomicCalendar.impact.in_(["high", "High", "HIGH"]))
                    .where(EconomicCalendar.currency.in_(list(pos_currencies)))
                    .where(EconomicCalendar.event_time >= now)
                    .where(EconomicCalendar.event_time <= now + window)
                    .limit(1)
                )
            ).scalar_one_or_none()
            if upcoming_pos_news:
                event_time_str = (
                    upcoming_pos_news.event_time.strftime("%H:%M UTC") if upcoming_pos_news.event_time else "?"
                )
                logger.info(
                    f"TrailingStop: pausing for {pos.symbol} during news window ({upcoming_pos_news.event_name} at {event_time_str})"
                )
                return {}
        except Exception as e:
            logger.debug(f"TrailingStop news check failed for {pos.symbol}: {e}")

        # Get current price from override, MT5, or fallback to last DB bar
        current_price = current_price_override
        if (
            current_price is None
            and self.execution_service
            and hasattr(self.execution_service, "mt5")
            and self.execution_service.mt5
        ):
            try:
                open_mt5 = await self.execution_service.mt5.get_open_positions()
                for p in open_mt5:
                    if p.get("ticket") == pos.mt5_ticket and p.get("price_current"):
                        current_price = float(p.get("price_current"))
                        break
            except Exception as e:
                logger.debug(f"TrailingStopManager: Could not get MT5 live price for ticket {pos.mt5_ticket}: {e}")

        import json
        from monika.domain.market.instrument_identity import symbol_query_aliases

        override_cfg: Dict[str, Any] = {}
        raw_ov_early = getattr(pos, "trailing_override_json", None)
        if isinstance(raw_ov_early, dict):
            override_cfg = raw_ov_early
        elif isinstance(raw_ov_early, str) and raw_ov_early:
            try:
                parsed_ov = json.loads(raw_ov_early)
                if isinstance(parsed_ov, dict):
                    override_cfg = parsed_ov
            except Exception:
                override_cfg = {}

        if override_cfg.get("disabled", False) or override_cfg.get("enabled") is False:
            return {}

        custom_mode = override_cfg.get("mode") if isinstance(override_cfg, dict) else None
        sym_aliases = symbol_query_aliases(pos.symbol)

        if current_price is None:
            last_bar = None
            px_tfs: list[str] = []
            for tf in (self.check_timeframe, "D1", "H4", "H1", "M15"):
                if tf and tf not in px_tfs:
                    px_tfs.append(tf)
            for tf in px_tfs:
                last_bar = (
                    await session.execute(
                        select(PriceOHLCV)
                        .where(PriceOHLCV.symbol.in_(sym_aliases))
                        .where(PriceOHLCV.timeframe == tf)
                        .order_by(PriceOHLCV.timestamp.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if last_bar:
                    break

            if not last_bar:
                return {}
            current_price = last_bar.close

        # Get ATR (with multi-timeframe fallback for D1-only Equity CFDs & H4 Metals)
        atr_tfs: list[str] = []
        pref_atr_tfs = (
            ("D1", self.check_timeframe, "H4", "H1", "M15")
            if custom_mode == "equity_sma5_d1"
            else ("H4", self.check_timeframe, "D1", "H1", "M15")
            if custom_mode == "metals_h4_ema20_trail"
            else (self.check_timeframe, "D1", "H4", "H1", "M15")
        )
        for tf in pref_atr_tfs:
            if tf and tf not in atr_tfs:
                atr_tfs.append(tf)

        atr_row = None
        for tf in atr_tfs:
            atr_row = (
                await session.execute(
                    select(TechnicalIndicator)
                    .where(TechnicalIndicator.symbol.in_(sym_aliases))
                    .where(TechnicalIndicator.timeframe == tf)
                    .where(TechnicalIndicator.indicator_name == "ATR_14")
                    .order_by(TechnicalIndicator.timestamp.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if atr_row:
                break

        atr = 0.0
        if atr_row:
            try:
                atr = float(json.loads(atr_row.value_json))
            except Exception:
                if not custom_mode:
                    return {}
        elif not custom_mode:
            return {}

        entry = pos.entry_price
        current_sl = pos.sl

        new_sl = None
        reason = ""

        # TimesFM 3.0 Dynamic Volatility Trailing Adjustment & Per-Ticket Overrides
        effective_trail_mult = self.trail_atr_multiple
        effective_be_mult = self.breakeven_atr_multiple
        static_pips = None
        static_be_pips = None
        raw_override = getattr(pos, "trailing_override_json", None)
        if raw_override:
            try:
                override = json.loads(raw_override)
                if isinstance(override, dict):
                    if override.get("disabled", False) or override.get("enabled") is False:
                        return {}
                    val_pips = override.get("trailing_pips") or override.get("pips")
                    if val_pips is not None:
                        static_pips = float(val_pips)
                    if "breakeven_pips" in override:
                        static_be_pips = float(override["breakeven_pips"])
                    if "trail_atr_multiple" in override:
                        effective_trail_mult = float(override["trail_atr_multiple"])
                    if "breakeven_atr_multiple" in override:
                        effective_be_mult = float(override["breakeven_atr_multiple"])
            except Exception as e:
                logger.debug(f"Failed to parse trailing_override_json for ticket {pos.mt5_ticket}: {e}")

        custom_handled = False
        if custom_mode in ("equity_sma5_d1", "metals_h4_ema20_trail", *R_TRAILING_MODES):
            custom_handled, custom_sl, custom_reason, early_close_res = await self._evaluate_custom_exit_mode(
                session=session,
                pos=pos,
                override_cfg=override_cfg,
                current_price=float(current_price),
                entry=float(entry),
                current_sl=current_sl,
                atr=float(atr),
            )
            if early_close_res is not None:
                return early_close_res
            if custom_sl is not None:
                new_sl = custom_sl
                reason = custom_reason

        from monika.core.config.settings import get_timesfm_config

        if (
            not custom_handled
            and static_pips is None
            and get_timesfm_config(self.settings).get("volatility_trailing_adjustment", True)
            and not getattr(pos, "trailing_override_json", None)
        ):
            try:
                from monika.infrastructure.ml.timesfm_engine import TimesFMEngine

                tfm_engine = TimesFMEngine(self.settings)
                tfm_fc = await tfm_engine.get_latest_forecast(session, pos.symbol, timeframe="H1", max_age_hours=8.0)
                if tfm_fc and not tfm_fc.get("is_fallback", False):
                    vr = float(tfm_fc.get("volatility_expansion_ratio", 1.0))
                    if vr >= 1.30:
                        effective_trail_mult = round(effective_trail_mult * 1.25, 2)
                    elif vr <= 0.75:
                        effective_trail_mult = round(effective_trail_mult * 0.80, 2)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        profit_distance = 0.0
        if not custom_handled and static_pips is not None and static_pips > 0:
            from monika.infrastructure.brokers.broker_adapter import _get_pip_size

            pip_size = _get_pip_size(pos.symbol)
            trail_dist = static_pips * pip_size
            be_dist = (static_be_pips * pip_size) if static_be_pips is not None else trail_dist

            if pos.direction == "buy":
                profit_distance = current_price - entry
                if profit_distance >= be_dist:
                    be_sl = entry + (1.0 * pip_size)
                    if be_sl > current_sl:
                        new_sl = be_sl
                        reason = f"static_pips_breakeven (profit={profit_distance / pip_size:.1f}p >= {be_dist / pip_size:.1f}p)"
                if profit_distance >= trail_dist:
                    trailing_sl = current_price - trail_dist
                    if trailing_sl > current_sl and (new_sl is None or trailing_sl > new_sl):
                        new_sl = trailing_sl
                        reason = f"static_pips_trailing (profit={profit_distance / pip_size:.1f}p, trail_sl={trailing_sl:.4f})"
            elif pos.direction == "sell":
                profit_distance = entry - current_price
                if profit_distance >= be_dist:
                    be_sl = entry - (1.0 * pip_size)
                    if be_sl < current_sl:
                        new_sl = be_sl
                        reason = f"static_pips_breakeven (profit={profit_distance / pip_size:.1f}p >= {be_dist / pip_size:.1f}p)"
                if profit_distance >= trail_dist:
                    trailing_sl = current_price + trail_dist
                    if trailing_sl < current_sl and (new_sl is None or trailing_sl < new_sl):
                        new_sl = trailing_sl
                        reason = f"static_pips_trailing (profit={profit_distance / pip_size:.1f}p, trail_sl={trailing_sl:.4f})"
        elif not custom_handled and pos.direction == "buy":
            profit_distance = current_price - entry
            sl_distance = entry - current_sl if current_sl else None

            # Auto-Breakeven saat threshold breakeven (effective_be_mult * atr) tercapai
            if profit_distance >= (effective_be_mult * atr):
                breakeven_sl = entry + (0.1 * atr)  # sedikit di atas entry untuk cover spread & komisi
                if (
                    breakeven_sl > (current_sl or 0.0)
                    and current_price >= entry + (0.4 * atr)
                    and breakeven_sl < current_price - (0.1 * atr)
                ):
                    new_sl = breakeven_sl
                    reason = f"tp1_breakeven (profit={profit_distance:.5f} >= {effective_be_mult:.1f}x ATR {atr:.5f})"

            # Trail: jika harga bergerak searah profit sebesar >= 2 * effective_be_mult * atr, mulai trailing SL
            if profit_distance >= 2 * effective_be_mult * atr:
                trailing_sl = current_price - (effective_trail_mult * atr)
                if trailing_sl > (current_sl or 0.0) and (new_sl is None or trailing_sl > new_sl):
                    new_sl = trailing_sl
                    reason = f"trailing_stop (profit={profit_distance:.4f}, trail={trailing_sl:.4f}, mult={effective_trail_mult}x)"

            # Near-TP profit ratchet lock
            if pos.tp and pos.tp > entry:
                tp_dist = pos.tp - entry
                if profit_distance >= 0.90 * tp_dist:
                    lock_sl = entry + (0.45 * tp_dist)
                    if lock_sl > (current_sl or 0.0) and (new_sl is None or lock_sl > new_sl):
                        new_sl = lock_sl
                        reason = f"near_tp_lock (profit={profit_distance:.5f} >= 0.90 TP, locked 0.45 TP {lock_sl:.5f})"

        elif not custom_handled and pos.direction == "sell":
            profit_distance = entry - current_price
            sl_distance = current_sl - entry if current_sl else None

            # Auto-Breakeven saat threshold breakeven (effective_be_mult * atr) tercapai
            if profit_distance >= (effective_be_mult * atr):
                breakeven_sl = entry - (0.1 * atr)
                if (
                    (current_sl is None or breakeven_sl < current_sl)
                    and current_price <= entry - (0.4 * atr)
                    and breakeven_sl > current_price + (0.1 * atr)
                ):
                    new_sl = breakeven_sl
                    reason = f"tp1_breakeven (profit={profit_distance:.5f} >= {effective_be_mult:.1f}x ATR {atr:.5f})"

            if profit_distance >= 2 * effective_be_mult * atr:
                trailing_sl = current_price + (effective_trail_mult * atr)
                if (current_sl is None or trailing_sl < current_sl) and (new_sl is None or trailing_sl < new_sl):
                    new_sl = trailing_sl
                    reason = f"trailing_stop (profit={profit_distance:.4f}, trail={trailing_sl:.4f}, mult={effective_trail_mult}x)"

            # Near-TP profit ratchet lock
            if pos.tp and pos.tp < entry:
                tp_dist = entry - pos.tp
                if profit_distance >= 0.90 * tp_dist:
                    lock_sl = entry - (0.45 * tp_dist)
                    if (current_sl is None or lock_sl < current_sl) and (new_sl is None or lock_sl < new_sl):
                        new_sl = lock_sl
                        reason = f"near_tp_lock (profit={profit_distance:.5f} >= 0.90 TP, locked 0.45 TP {lock_sl:.5f})"

        # Check TP1 milestone and advance TradePlan status to PARTIAL_TP1_HIT
        is_tp1_hit = profit_distance >= (1.0 * atr)
        if is_tp1_hit:
            try:
                from sqlalchemy.orm import selectinload

                from monika.infrastructure.database.models import TradePlan, TradePlanLeg

                tp_filters = [
                    TradePlan.symbol == pos.symbol,
                    TradePlan.status.in_(["PENDING_PROBE", "PROBE_FILLED", "CONFIRMED_SCALE_IN"]),
                ]
                if pos.analysis_id is not None:
                    tp_filters.append(TradePlan.analysis_id == pos.analysis_id)

                tp_stmt = (
                    select(TradePlan)
                    .options(selectinload(TradePlan.legs))
                    .where(*tp_filters)
                    .order_by(TradePlan.created_at.desc())
                    .limit(1)
                )
                plan_record = (await session.execute(tp_stmt)).scalar_one_or_none()
                if plan_record:
                    probe_lots_to_close = 0.0
                    for leg in plan_record.legs:
                        if leg.leg_type == "probe" and leg.status == "filled":
                            probe_vol = getattr(leg, "volume", None)
                            if probe_vol is None:
                                probe_vol = getattr(leg, "allocated_lots", None)
                            probe_lots_to_close += float(probe_vol or (pos.volume * 0.3 if pos.volume else 0.0))

                    # Execute actual partial close via ExecutionService with proper ticket mutex
                    # Only execute partial close if position has remaining volume for runner leg (> probe_lots + 1e-4)
                    close_success = False
                    if (
                        probe_lots_to_close > 0
                        and pos.volume
                        and pos.volume > (probe_lots_to_close + 1e-4)
                        and pos.mt5_ticket
                        and self.execution_service
                    ):
                        try:
                            close_res = await self.execution_service.close_position_by_ticket(
                                pos.mt5_ticket,
                                lots=probe_lots_to_close,
                                requested_by="trailing_stop_manager_tp1",
                                reason="Trailing stop TP1 probe partial scale-out",
                            )
                            if isinstance(close_res, dict):
                                close_success = bool(close_res.get("success"))
                            elif hasattr(close_res, "get"):
                                raw_success = close_res.get("success")
                                if asyncio.iscoroutine(raw_success):
                                    raw_success.close()
                                close_success = bool(raw_success)
                            logger.info(
                                f"[{pos.symbol}] Executed MT5 partial close for TP1: ticket={pos.mt5_ticket}, lots={probe_lots_to_close}, result={close_res}"
                            )
                        except Exception as close_err:
                            logger.error(f"[{pos.symbol}] Failed MT5 partial close on TP1: {close_err}")
                    elif probe_lots_to_close > 0 and pos.volume and pos.volume <= (probe_lots_to_close + 1e-4):
                        # Min lot (0.01) cannot be partially scaled out without closing whole position.
                        # Preserve position runner integrity and protect via BE / trailing stop.
                        close_success = True
                        logger.info(
                            f"[{pos.symbol}] TP1 milestone reached on minimum lot {pos.volume:.2f} — skipping partial scale-out to preserve runner."
                        )

                    # Only advance TradePlan status if close succeeded or paper trading
                    if close_success or getattr(pos, "is_paper", False):
                        plan_record.status = "PARTIAL_TP1_HIT"
                        for leg in plan_record.legs:
                            if leg.leg_type == "probe" and leg.status == "filled":
                                leg.status = "tp_hit"
                        await session.commit()
                        logger.info(f"[{pos.symbol}] TradePlan #{plan_record.id} advanced to PARTIAL_TP1_HIT")
            except Exception as tp_stat_err:
                logger.debug(f"TradePlan status update non-fatal: {tp_stat_err}")

        # Financial Fortress: Physical Invariant Geometric Sanity Assertion
        if new_sl is not None:
            min_dist = (0.2 * atr) if atr > 0 else 0.0001
            if pos.direction == "buy" and new_sl >= (current_price - min_dist):
                logger.error(
                    f"[TrailingStopManager] Rejected suicide stop adjustment: "
                    f"BUY new_sl ({new_sl}) >= current_price ({current_price}) - buffer ({min_dist:.5f}) for {pos.symbol} (ticket {pos.mt5_ticket})"
                )
                new_sl = None
            elif pos.direction == "sell" and new_sl <= (current_price + min_dist):
                logger.error(
                    f"[TrailingStopManager] Rejected suicide stop adjustment: "
                    f"SELL new_sl ({new_sl}) <= current_price ({current_price}) + buffer ({min_dist:.5f}) for {pos.symbol} (ticket {pos.mt5_ticket})"
                )
                new_sl = None

        if new_sl is not None and self.execution_service is not None:
            tracked = None
            if hasattr(self.order_emulator, "get_tracked_position"):
                try:
                    tracked = self.order_emulator.get_tracked_position(pos.mt5_ticket)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            elif hasattr(self.order_emulator, "tracked_positions"):
                tracked = getattr(self.order_emulator, "tracked_positions", {}).get(pos.mt5_ticket)

            if tracked and getattr(tracked, "is_modifying", False):
                logger.debug(f"[TrailingStopManager] Ticket {pos.mt5_ticket} is being modified by emulator, skipping.")
                return {}

            logger.info(
                f"TrailingStop: adjusting {pos.symbol} ticket={pos.mt5_ticket} "
                f"SL from {current_sl:.4f} to {new_sl:.4f} — {reason}"
            )
            ticket_lock = None
            if hasattr(self.execution_service, "get_ticket_lock"):
                try:
                    raw_lock = self.execution_service.get_ticket_lock(pos.mt5_ticket)
                    if hasattr(raw_lock, "__aenter__") and hasattr(raw_lock, "__aexit__"):
                        ticket_lock = raw_lock
                    elif asyncio.iscoroutine(raw_lock):
                        raw_lock.close()
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

            emulator_lock = getattr(self.order_emulator, "_lock", None)
            async with (
                ticket_lock
                if ticket_lock is not None
                else (emulator_lock if emulator_lock is not None else asyncio.Lock())
            ):
                # Re-verify latest position SL under lock to prevent backwards move
                freshest_sl = getattr(pos, "sl", None)
                if tracked and hasattr(tracked, "current_sl") and tracked.current_sl is not None:
                    freshest_sl = tracked.current_sl
                if freshest_sl is not None:
                    if pos.direction == "buy" and new_sl <= freshest_sl:
                        logger.debug(
                            f"[TrailingStopManager] Ticket {pos.mt5_ticket} BUY new SL {new_sl} <= freshest SL {freshest_sl}, skipping."
                        )
                        return {}
                    elif pos.direction == "sell" and new_sl >= freshest_sl:
                        logger.debug(
                            f"[TrailingStopManager] Ticket {pos.mt5_ticket} SELL new SL {new_sl} >= freshest SL {freshest_sl}, skipping."
                        )
                        return {}

                if tracked:
                    tracked.is_modifying = True
                try:
                    result = await self.execution_service.modify_position_sl_tp(
                        pos.mt5_ticket, sl=new_sl, tp=None, requested_by="trailing_stop_manager"
                    )
                    if result.get("success"):
                        if tracked:
                            tracked.current_sl = new_sl
                            tracked.last_sl_update = clock.now().timestamp()
                        if getattr(pos, "is_paper", False) is not True and pos.analysis_id:
                            try:
                                from monika.application.analytics.paper_tracker import PaperTracker

                                tracker = PaperTracker(self.settings)
                                await tracker.update_paper_trade_sl(session, pos.analysis_id, new_sl)
                                await session.commit()
                            except Exception as e:
                                logger.debug(f"Paper trade SL sync failed (non-fatal): {e}")
                    return {
                        "symbol": pos.symbol,
                        "ticket": pos.mt5_ticket,
                        "old_sl": current_sl,
                        "new_sl": new_sl,
                        "reason": reason,
                        "success": result.get("success", False),
                    }
                except Exception as e:
                    logger.error(f"Trailing stop adjustment failed: {e}")
                    return {"error": str(e)}
                finally:
                    if tracked:
                        tracked.is_modifying = False

        return {}

    async def _close_position_with_paper_sync(
        self,
        session: AsyncSession,
        pos: Position,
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
            from monika.domain.risk.position_math import validated_stop_distance
            from monika.infrastructure.database.models import PaperTradeRecord

            now_utc = clock.now()
            if now_utc.tzinfo is None:
                now_utc = now_utc.replace(tzinfo=timezone.utc)
            pos.status = "closed"
            pos.closed_at = now_utc
            if pos.analysis_id:
                pt = (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.analysis_id == pos.analysis_id)
                        .where(PaperTradeRecord.status == "open")
                        .limit(1)
                    )
                ).scalar_one_or_none()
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
                        pt.pnl_pct = round((move / sl_dist) * float(risk_pct), 4)
                        pt.accounting_status = "ok"
                    else:
                        pt.pnl_pct = None
                        pt.accounting_status = "invalid_initial_stop"
                    pt.status = "closed"
                    pt.closed_at = now_utc
                    pt.exit_price = float(exit_price)
                    pt.exit_reason = reason[:100]
            await session.commit()
        elif close_ok:
            await session.commit()
        return close_ok

    async def _evaluate_custom_exit_mode(
        self,
        *,
        session: AsyncSession,
        pos: Position,
        override_cfg: Dict[str, Any],
        current_price: float,
        entry: float,
        current_sl: Optional[float],
        atr: float,
    ) -> tuple[bool, Optional[float], str, Optional[dict[str, Any]]]:
        """Handle deterministic exit modes (equity_sma5_d1, metals_m15_be65, metals_h4_ema20_trail)."""
        from datetime import timedelta
        from zoneinfo import ZoneInfo

        from monika.application.validation.data_validator import _is_nyse_holiday
        from monika.domain.market.instrument_identity import symbol_query_aliases
        from monika.infrastructure.database.models import AssetAnalysis

        mode = str(override_cfg.get("mode") or "")
        now_utc = clock.now()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)

        age_hours = 0.0
        if getattr(pos, "opened_at", None):
            opened = pos.opened_at.replace(tzinfo=timezone.utc) if pos.opened_at.tzinfo is None else pos.opened_at
            age_hours = max(0.0, (now_utc - opened).total_seconds() / 3600.0)

        sym_aliases = symbol_query_aliases(pos.symbol)

        async def _resolve_risk_distance() -> float:
            from monika.infrastructure.database.models import PaperTradeRecord

            orig_sl = override_cfg.get("initial_sl")
            if isinstance(orig_sl, (int, float)) and not isinstance(orig_sl, bool) and float(orig_sl) > 0:
                return abs(entry - float(orig_sl))
            if getattr(pos, "analysis_id", None):
                pt_sl = (
                    await session.execute(
                        select(PaperTradeRecord.initial_stop_loss)
                        .where(PaperTradeRecord.analysis_id == pos.analysis_id)
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if isinstance(pt_sl, (int, float)) and not isinstance(pt_sl, bool) and float(pt_sl) > 0:
                    return abs(entry - float(pt_sl))
                ana_sl = (
                    await session.execute(select(AssetAnalysis.stop_loss).where(AssetAnalysis.id == pos.analysis_id))
                ).scalar_one_or_none()
                if isinstance(ana_sl, (int, float)) and not isinstance(ana_sl, bool) and float(ana_sl) > 0:
                    return abs(entry - float(ana_sl))
            if current_sl is not None and current_sl > 0:
                c_sl = float(current_sl)
                if (pos.direction == "buy" and c_sl < entry) or (pos.direction == "sell" and c_sl > entry):
                    return abs(entry - c_sl)
            return 0.0

        if mode == "equity_sma5_d1":
            ny_tz = ZoneInfo("America/New_York")
            now_ny = now_utc.astimezone(ny_tz)
            max_days = int(override_cfg.get("max_hold_trading_days", 4))
            trading_days_held = 0
            if getattr(pos, "opened_at", None):
                opened = pos.opened_at.replace(tzinfo=timezone.utc) if pos.opened_at.tzinfo is None else pos.opened_at
                opened_ny = opened.astimezone(ny_tz)
                cur_d = opened_ny.date()
                while cur_d < now_ny.date():
                    cur_d += timedelta(days=1)
                    if cur_d.weekday() < 5 and not _is_nyse_holiday(cur_d):
                        trading_days_held += 1
                if cur_d == now_ny.date() and now_ny.date() > opened_ny.date():
                    if (now_ny.hour < 15 or (now_ny.hour == 15 and now_ny.minute < 55)) and trading_days_held > 0:
                        trading_days_held -= 1

            d1_rows = list(
                (
                    await session.execute(
                        select(PriceOHLCV)
                        .where(PriceOHLCV.symbol.in_(sym_aliases))
                        .where(PriceOHLCV.timeframe == "D1")
                        .where(PriceOHLCV.timestamp <= now_utc)
                        .order_by(PriceOHLCV.timestamp.desc())
                        .limit(12)
                    )
                )
                .scalars()
                .all()
            )
            d1_asc = list(reversed(d1_rows))
            closed_d1: list[Any] = []
            for bar in d1_asc:
                bt = getattr(bar, "timestamp", None)
                if bt is not None:
                    bt_utc = bt.replace(tzinfo=timezone.utc) if bt.tzinfo is None else bt
                    bt_ny = bt_utc.astimezone(ny_tz)
                    if (
                        bt_ny.date() == now_ny.date()
                        and now_ny.weekday() < 5
                        and (now_ny.hour < 15 or (now_ny.hour == 15 and now_ny.minute < 55))
                    ):
                        continue
                closed_d1.append(bar)

            exit_reason: Optional[str] = None
            if trading_days_held >= max_days:
                exit_reason = f"equity_sma5_d1_max_hold ({trading_days_held}d >= {max_days}d)"
            elif len(closed_d1) >= 5:
                sma5 = sum(float(b.close) for b in closed_d1[-5:]) / 5.0
                last_d1_close = float(closed_d1[-1].close)
                if (pos.direction == "buy" and last_d1_close > sma5) or (
                    pos.direction == "sell" and last_d1_close < sma5
                ):
                    exit_reason = f"equity_sma5_d1_close_exit (close={last_d1_close:.2f} vs sma5={sma5:.2f})"

            if exit_reason:
                ok = await self._close_position_with_paper_sync(
                    session,
                    pos,
                    requested_by="trailing_stop_manager_equity_sma5",
                    reason=exit_reason,
                    exit_price=current_price,
                )
                return (
                    True,
                    None,
                    exit_reason,
                    {
                        "symbol": pos.symbol,
                        "ticket": pos.mt5_ticket,
                        "action": "closed",
                        "reason": exit_reason,
                        "success": ok,
                    },
                )
            return True, None, "", None

        if mode in R_TRAILING_MODES:
            if mode == "metals_m15_be65":
                max_hold_hours = float(override_cfg.get("max_hold_hours", 12.0))
                friday_cutoff = str(override_cfg.get("friday_close_utc", "20:30"))
                min_int = now_utc.minute if isinstance(getattr(now_utc, "minute", None), int) else 0
                is_friday_cutoff = now_utc.weekday() == 4 and f"{now_utc.hour:02d}:{min_int:02d}" >= friday_cutoff
                if age_hours >= max_hold_hours or is_friday_cutoff:
                    close_reason = (
                        f"metals_m15_be65_friday_close ({friday_cutoff} UTC)"
                        if is_friday_cutoff
                        else f"metals_m15_be65_max_hold ({age_hours:.1f}h >= {max_hold_hours:.1f}h)"
                    )
                    ok = await self._close_position_with_paper_sync(
                        session,
                        pos,
                        requested_by="trailing_stop_manager_metals_be65",
                        reason=close_reason,
                        exit_price=current_price,
                    )
                    return (
                        True,
                        None,
                        close_reason,
                        {
                            "symbol": pos.symbol,
                            "ticket": pos.mt5_ticket,
                            "action": "closed",
                            "reason": close_reason,
                            "success": ok,
                        },
                    )

            risk_dist = await _resolve_risk_distance()
            if risk_dist <= 0.0:
                return True, None, "", None
            initial_sl = (entry - risk_dist) if pos.direction == "buy" else (entry + risk_dist)
            ratchet_sl, ratchet_reason = compute_r_ratchet_stop(
                direction=pos.direction,
                entry_price=entry,
                initial_sl=initial_sl,
                current_sl=current_sl,
                favorable_price=current_price,
                override_cfg=override_cfg,
            )
            if ratchet_sl is not None:
                if "initial_sl" not in override_cfg:
                    override_cfg["initial_sl"] = float(initial_sl)
                    pos.trailing_override_json = json.dumps(override_cfg)
                return True, ratchet_sl, ratchet_reason, None
            return True, None, "", None

        if mode == "metals_h4_ema20_trail":
            max_hold_hours = float(override_cfg.get("max_hold_hours", 192.0))
            if age_hours >= max_hold_hours:
                close_reason = f"metals_h4_ema20_max_hold ({age_hours:.1f}h >= {max_hold_hours:.1f}h)"
                ok = await self._close_position_with_paper_sync(
                    session,
                    pos,
                    requested_by="trailing_stop_manager_h4_ema20",
                    reason=close_reason,
                    exit_price=current_price,
                )
                return (
                    True,
                    None,
                    close_reason,
                    {
                        "symbol": pos.symbol,
                        "ticket": pos.mt5_ticket,
                        "action": "closed",
                        "reason": close_reason,
                        "success": ok,
                    },
                )

            risk_dist = await _resolve_risk_distance()
            trail_trigger_r = float(override_cfg.get("trail_trigger_r", 1.2))
            ema_period = int(override_cfg.get("trail_ema_period", 20))
            trail_atr_mult = float(override_cfg.get("trail_atr_mult", 0.5))
            profit_dist = (current_price - entry) if pos.direction == "buy" else (entry - current_price)
            if risk_dist <= 0 or profit_dist < (trail_trigger_r * risk_dist):
                return True, None, "", None

            cur_h4_bucket = now_utc.replace(hour=(now_utc.hour // 4) * 4, minute=0, second=0, microsecond=0)
            h4_rows = list(
                (
                    await session.execute(
                        select(PriceOHLCV)
                        .where(PriceOHLCV.symbol.in_(sym_aliases))
                        .where(PriceOHLCV.timeframe == "H4")
                        .where(PriceOHLCV.timestamp < cur_h4_bucket)
                        .order_by(PriceOHLCV.timestamp.desc())
                        .limit(ema_period + 30)
                    )
                )
                .scalars()
                .all()
            )
            h4_asc = list(reversed(h4_rows))
            if len(h4_asc) < ema_period:
                return True, None, "", None

            closes = [float(b.close) for b in h4_asc]
            alpha = 2.0 / (ema_period + 1)
            ema_val = sum(closes[:ema_period]) / float(ema_period)
            for c in closes[ema_period:]:
                ema_val = alpha * c + (1.0 - alpha) * ema_val

            h4_atr = atr if atr > 0 else 0.0
            if h4_atr <= 0 and len(h4_asc) >= 15:
                trs = []
                for idx in range(1, len(h4_asc)):
                    hi = float(h4_asc[idx].high)
                    lo = float(h4_asc[idx].low)
                    pc = float(h4_asc[idx - 1].close)
                    trs.append(max(hi - lo, abs(hi - pc), abs(lo - pc)))
                if trs:
                    h4_atr = sum(trs[-14:]) / float(len(trs[-14:]))

            if pos.direction == "buy":
                trail_sl = ema_val - (trail_atr_mult * h4_atr)
                if trail_sl > (current_sl or 0.0) and trail_sl < current_price:
                    return True, trail_sl, f"metals_h4_ema20_trail (EMA20={ema_val:.3f}, ATR={h4_atr:.3f})", None
            elif pos.direction == "sell":
                trail_sl = ema_val + (trail_atr_mult * h4_atr)
                if (current_sl is None or current_sl <= 0 or trail_sl < current_sl) and trail_sl > current_price:
                    return True, trail_sl, f"metals_h4_ema20_trail (EMA20={ema_val:.3f}, ATR={h4_atr:.3f})", None
            return True, None, "", None

        return False, None, "", None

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
                    logging.getLogger("monika.suppressed").debug("suppressed")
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
                logging.getLogger("monika.suppressed").debug("suppressed")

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

        from sqlalchemy import select

        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import Position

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

        try:
            async with get_session() as session:
                positions = (
                    (
                        await session.execute(
                            select(Position)
                            .where(Position.symbol.in_(symbol_query_aliases(symbol)))
                            .where(Position.status == "open")
                            .where(Position.is_paper.is_(bool(eff_is_paper)))
                        )
                    )
                    .scalars()
                    .all()
                )

                if not positions:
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
                            pos_atr = 0.0
                            atr_row = None
                            for tf in (self.check_timeframe, "H4", "D1", "H1", "M15"):
                                atr_row = (
                                    await session.execute(
                                        select(TechnicalIndicator)
                                        .where(TechnicalIndicator.symbol.in_(symbol_query_aliases(pos.symbol)))
                                        .where(TechnicalIndicator.timeframe == tf)
                                        .where(TechnicalIndicator.indicator_name == "ATR_14")
                                        .order_by(TechnicalIndicator.timestamp.desc())
                                        .limit(1)
                                    )
                                ).scalar_one_or_none()
                                if atr_row:
                                    break
                            if atr_row:
                                import json

                                try:
                                    pos_atr = float(json.loads(atr_row.value_json))
                                except Exception:
                                    logging.getLogger("monika.suppressed").debug("suppressed")

                            emu_meta: dict[str, Any] = {
                                "initial_sl": float(pos.sl),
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
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
        except Exception as e:
            logger.debug(f"[TrailingStopManager] on_tick failed for {sym_clean}: {e}")
