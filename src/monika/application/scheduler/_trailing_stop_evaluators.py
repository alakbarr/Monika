# ==============================================================================
# File: scheduler/_trailing_stop_evaluators.py
# ==============================================================================

"""Per-position trailing stop, breakeven, TP1 scale-out, and custom exit evaluators."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo

from monika.application.validation.data_validator import _is_nyse_holiday
from monika.core.config.settings import get_timesfm_config
from monika.core.risk.trailing_math import (
    compute_equity_profit_lock_sl,
    is_equity_intraday_eod_due,
)
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.market.instrument_identity import symbol_query_aliases

logger = logging.getLogger(__name__)


async def check_position(
    manager: Any,
    session: Any,
    pos: Any,
    current_price_override: Optional[float] = None,
) -> dict:
    """Evaluasi logika Breakeven & Trailing per posisi."""
    from monika.application.scheduler import trailing_stop_manager as _tsm

    if not pos.sl or not pos.entry_price or not pos.mt5_ticket:
        return {}

    store = _tsm._trade_store()
    news_window_minutes = manager.settings.get("trading", {}).get("risk", {}).get("news_window_minutes", 30)
    window = timedelta(minutes=news_window_minutes)
    now = _tsm.clock.now()

    opened_at_val = getattr(pos, "opened_at", None)
    if isinstance(opened_at_val, datetime):
        pos_open = opened_at_val if opened_at_val.tzinfo else opened_at_val.replace(tzinfo=timezone.utc)
        if (now - pos_open).total_seconds() < 900:
            _tsm.logger.debug(
                f"[TrailingStopManager] Position {pos.symbol} (ticket {pos.mt5_ticket}) "
                f"held < 15m ({(now - pos_open).total_seconds():.0f}s), skipping adjustment."
            )
            return {}

    try:
        pos_currencies = get_symbol_currencies(pos.symbol)
        upcoming_list: list[Any] = await store.list_upcoming_calendar_events(
            impacts=["high", "High", "HIGH"],
            window_start=now,
            window_end=now + window,
            currencies=list(pos_currencies),
            limit=1,
            tx=session,
        )
        upcoming_pos_news = upcoming_list[0] if upcoming_list else None
        if upcoming_pos_news:
            event_time_str = upcoming_pos_news.event_time.strftime("%H:%M UTC") if upcoming_pos_news.event_time else "?"
            _tsm.logger.info(
                f"TrailingStop: pausing for {pos.symbol} during news window ({upcoming_pos_news.event_name} at {event_time_str})"
            )
            return {}
    except Exception as e:
        _tsm.logger.debug(f"TrailingStop news check failed for {pos.symbol}: {e}")

    current_price = current_price_override
    if (
        current_price is None
        and manager.execution_service
        and hasattr(manager.execution_service, "mt5")
        and manager.execution_service.mt5
    ):
        try:
            open_mt5 = await manager.execution_service.mt5.get_open_positions()
            for p in open_mt5:
                if p.get("ticket") == pos.mt5_ticket and p.get("price_current"):
                    current_price = float(p.get("price_current"))
                    break
        except Exception as e:
            _tsm.logger.debug(f"TrailingStopManager: Could not get MT5 live price for ticket {pos.mt5_ticket}: {e}")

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

    from monika.core.risk.trailing_math import FIXED_HORIZON_MODE

    custom_mode = override_cfg.get("mode") if isinstance(override_cfg, dict) else None
    if custom_mode == FIXED_HORIZON_MODE:
        max_hold_h = float(override_cfg.get("max_hold_hours", 120.0))
        now_utc = _tsm.clock.now()
        if now_utc.tzinfo is None:
            now_utc = now_utc.replace(tzinfo=timezone.utc)
        opened_at = getattr(pos, "opened_at", None)
        if opened_at is not None:
            opened_utc = opened_at.replace(tzinfo=timezone.utc) if opened_at.tzinfo is None else opened_at
            age_h = max(0.0, (now_utc - opened_utc).total_seconds() / 3600.0)
            if age_h >= max_hold_h:
                close_px = (
                    current_price if current_price is not None else float(getattr(pos, "entry_price", 0.0) or 0.0)
                )
                reason_fh = f"macro_council_fixed_horizon_max_hold ({age_h:.1f}h >= {max_hold_h:.1f}h)"
                ok = await manager._close_position_with_paper_sync(
                    session,
                    pos,
                    requested_by="trailing_stop_manager_fixed_horizon",
                    reason=reason_fh,
                    exit_price=float(close_px),
                )
                return {
                    "symbol": pos.symbol,
                    "ticket": pos.mt5_ticket,
                    "action": "closed",
                    "reason": reason_fh,
                    "success": ok,
                }
        return {}

    if override_cfg.get("disabled", False) or override_cfg.get("enabled") is False:
        return {}
    sym_aliases = symbol_query_aliases(pos.symbol)

    if current_price is None:
        px_tfs = list(dict.fromkeys(tf for tf in (manager.check_timeframe, "D1", "H4", "H1", "M15") if tf))
        current_price = await store.get_latest_close_price(symbols=sym_aliases, timeframes=px_tfs, tx=session)
        if current_price is None:
            return {}

    pref_atr_tfs = (
        ("D1", manager.check_timeframe, "H4", "H1", "M15")
        if custom_mode in ("equity_sma5_d1", "equity_intraday_eod")
        else ("H4", manager.check_timeframe, "D1", "H1", "M15")
        if custom_mode == "metals_h4_ema20_trail"
        else (manager.check_timeframe, "D1", "H4", "H1", "M15")
    )
    atr_tfs = list(dict.fromkeys(tf for tf in pref_atr_tfs if tf))
    atr_opt = await store.get_latest_atr_indicator(symbols=sym_aliases, timeframes=atr_tfs, tx=session)
    if atr_opt is None and not custom_mode:
        return {}
    atr = atr_opt if atr_opt is not None else 0.0

    entry, current_sl, new_sl, reason = pos.entry_price, pos.sl, None, ""
    effective_trail_mult, effective_be_mult = manager.trail_atr_multiple, manager.breakeven_atr_multiple
    static_pips = static_be_pips = None
    raw_override = getattr(pos, "trailing_override_json", None)
    if raw_override:
        try:
            override = json.loads(raw_override)
            if isinstance(override, dict):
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
            _tsm.logger.debug(f"Failed to parse trailing_override_json for ticket {pos.mt5_ticket}: {e}")

    custom_handled = False
    if custom_mode in ("equity_sma5_d1", "equity_intraday_eod", "metals_h4_ema20_trail", *_tsm.R_TRAILING_MODES):
        custom_handled, custom_sl, custom_reason, early_close_res = await manager._evaluate_custom_exit_mode(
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
            new_sl, reason = custom_sl, custom_reason

    if (
        not custom_handled
        and static_pips is None
        and get_timesfm_config(manager.settings).get("volatility_trailing_adjustment", True)
        and not getattr(pos, "trailing_override_json", None)
    ):
        try:
            tfm_fc: Any = await store.get_timesfm_volatility_forecast(
                symbol=pos.symbol, settings=manager.settings, tx=session, timeframe="H1", max_age_hours=8.0
            )
            if tfm_fc and not tfm_fc.get("is_fallback", False):
                vr = float(tfm_fc.get("volatility_expansion_ratio", 1.0))
                if vr >= 1.30:
                    effective_trail_mult = round(effective_trail_mult * 1.25, 2)
                elif vr <= 0.75:
                    effective_trail_mult = round(effective_trail_mult * 0.80, 2)
        except Exception as exc:
            logger.debug("TrailingStop evaluator volatility regime adjustment skipped: %s", exc)

    profit_distance = 0.0
    if not custom_handled and static_pips is not None and static_pips > 0:
        pip_size = _tsm._get_pip_size(pos.symbol)
        trail_dist = static_pips * pip_size
        be_dist = (static_be_pips * pip_size) if static_be_pips is not None else trail_dist

        if pos.direction == "buy":
            profit_distance = current_price - entry
            if profit_distance >= be_dist:
                be_sl = entry + (1.0 * pip_size)
                if be_sl > current_sl:
                    new_sl = be_sl
                    reason = (
                        f"static_pips_breakeven (profit={profit_distance / pip_size:.1f}p >= {be_dist / pip_size:.1f}p)"
                    )
            if profit_distance >= trail_dist:
                trailing_sl = current_price - trail_dist
                if trailing_sl > current_sl and (new_sl is None or trailing_sl > new_sl):
                    new_sl = trailing_sl
                    reason = (
                        f"static_pips_trailing (profit={profit_distance / pip_size:.1f}p, trail_sl={trailing_sl:.4f})"
                    )
        elif pos.direction == "sell":
            profit_distance = entry - current_price
            if profit_distance >= be_dist:
                be_sl = entry - (1.0 * pip_size)
                if be_sl < current_sl:
                    new_sl = be_sl
                    reason = (
                        f"static_pips_breakeven (profit={profit_distance / pip_size:.1f}p >= {be_dist / pip_size:.1f}p)"
                    )
            if profit_distance >= trail_dist:
                trailing_sl = current_price + trail_dist
                if trailing_sl < current_sl and (new_sl is None or trailing_sl < new_sl):
                    new_sl = trailing_sl
                    reason = (
                        f"static_pips_trailing (profit={profit_distance / pip_size:.1f}p, trail_sl={trailing_sl:.4f})"
                    )
    elif not custom_handled and pos.direction == "buy":
        profit_distance = current_price - entry
        if profit_distance >= (effective_be_mult * atr):
            breakeven_sl = entry + (0.1 * atr)
            if (
                breakeven_sl > (current_sl or 0.0)
                and current_price >= entry + (0.4 * atr)
                and breakeven_sl < current_price - (0.1 * atr)
            ):
                new_sl = breakeven_sl
                reason = f"tp1_breakeven (profit={profit_distance:.5f} >= {effective_be_mult:.1f}x ATR {atr:.5f})"
        if profit_distance >= 2 * effective_be_mult * atr:
            trailing_sl = current_price - (effective_trail_mult * atr)
            if trailing_sl > (current_sl or 0.0) and (new_sl is None or trailing_sl > new_sl):
                new_sl = trailing_sl
                reason = f"trailing_stop (profit={profit_distance:.4f}, trail={trailing_sl:.4f}, mult={effective_trail_mult}x)"
        if pos.tp and pos.tp > entry:
            tp_dist = pos.tp - entry
            if profit_distance >= 0.90 * tp_dist:
                lock_sl = entry + (0.45 * tp_dist)
                if lock_sl > (current_sl or 0.0) and (new_sl is None or lock_sl > new_sl):
                    new_sl = lock_sl
                    reason = f"near_tp_lock (profit={profit_distance:.5f} >= 0.90 TP, locked 0.45 TP {lock_sl:.5f})"
    elif not custom_handled and pos.direction == "sell":
        profit_distance = entry - current_price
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
        if pos.tp and pos.tp < entry:
            tp_dist = entry - pos.tp
            if profit_distance >= 0.90 * tp_dist:
                lock_sl = entry - (0.45 * tp_dist)
                if (current_sl is None or lock_sl < current_sl) and (new_sl is None or lock_sl < new_sl):
                    new_sl = lock_sl
                    reason = f"near_tp_lock (profit={profit_distance:.5f} >= 0.90 TP, locked 0.45 TP {lock_sl:.5f})"

    if profit_distance >= (1.0 * atr):
        try:
            plan_record: Any = await store.get_latest_trade_plan_with_legs(
                analysis_id=pos.analysis_id,
                symbol=pos.symbol,
                statuses=["PENDING_PROBE", "PROBE_FILLED", "CONFIRMED_SCALE_IN"],
                tx=session,
            )
            if plan_record:
                probe_lots_to_close = 0.0
                for leg in plan_record.legs:
                    if leg.leg_type == "probe" and leg.status == "filled":
                        probe_vol = getattr(leg, "volume", None)
                        if probe_vol is None:
                            probe_vol = getattr(leg, "allocated_lots", None)
                        probe_lots_to_close += float(probe_vol or (pos.volume * 0.3 if pos.volume else 0.0))

                close_success = False
                if (
                    probe_lots_to_close > 0
                    and pos.volume
                    and pos.volume > (probe_lots_to_close + 1e-4)
                    and pos.mt5_ticket
                    and manager.execution_service
                ):
                    try:
                        close_res = await manager.execution_service.close_position_by_ticket(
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
                        _tsm.logger.info(
                            f"[{pos.symbol}] Executed MT5 partial close for TP1: ticket={pos.mt5_ticket}, lots={probe_lots_to_close}, result={close_res}"
                        )
                    except Exception as close_err:
                        _tsm.logger.error(f"[{pos.symbol}] Failed MT5 partial close on TP1: {close_err}")
                elif probe_lots_to_close > 0 and pos.volume and pos.volume <= (probe_lots_to_close + 1e-4):
                    close_success = True
                    _tsm.logger.info(
                        f"[{pos.symbol}] TP1 milestone reached on minimum lot {pos.volume:.2f} — skipping partial scale-out to preserve runner."
                    )

                if close_success or getattr(pos, "is_paper", False):
                    if type(session).__module__.startswith("sqlalchemy."):
                        # Real DB session: advance TradePlan in an isolated fresh tx so outer read snapshot never breaks
                        async with _tsm.get_session() as tp_sess:
                            fresh_plan: Any = await store.get_latest_trade_plan_with_legs(
                                analysis_id=pos.analysis_id,
                                symbol=pos.symbol,
                                statuses=["PENDING_PROBE", "PROBE_FILLED", "CONFIRMED_SCALE_IN"],
                                tx=tp_sess,
                            )
                            if fresh_plan is not None:
                                fresh_plan.status = "PARTIAL_TP1_HIT"
                                for f_leg in fresh_plan.legs:
                                    if f_leg.leg_type == "probe" and f_leg.status == "filled":
                                        f_leg.status = "tp_hit"
                                await tp_sess.commit()
                    else:
                        plan_record.status = "PARTIAL_TP1_HIT"
                        for leg in plan_record.legs:
                            if leg.leg_type == "probe" and leg.status == "filled":
                                leg.status = "tp_hit"
                        await session.commit()
                    _tsm.logger.info(f"[{pos.symbol}] TradePlan #{plan_record.id} advanced to PARTIAL_TP1_HIT")
        except Exception as tp_stat_err:
            _tsm.logger.debug(f"TradePlan status update non-fatal: {tp_stat_err}")

    done_tickets: set[int] = getattr(manager, "_partial_tp1_done_tickets", set())
    pos_volume = float(getattr(pos, "volume", 0.0) or 0.0)
    if (
        not custom_handled
        and getattr(manager, "partial_tp_enabled", False)
        and pos_volume > 0.0
        and pos.mt5_ticket
        and pos.mt5_ticket not in done_tickets
        and not getattr(pos, "is_paper", False)
    ):
        from monika.core.risk.trailing_math import compute_partial_tp1_plan
        from monika.domain.risk.instruments.instruments import get_instrument_spec

        spec = get_instrument_spec(pos.symbol)
        tp1_plan = compute_partial_tp1_plan(
            direction=pos.direction,
            entry_price=entry,
            current_price=current_price,
            current_sl=new_sl or current_sl,
            atr=atr,
            total_volume=pos_volume,
            volume_min=float(spec.min_lot) if spec is not None else 0.01,
            volume_step=float(spec.lot_step) if spec is not None else 0.01,
            partial_tp_enabled=bool(manager.partial_tp_enabled),
            partial_tp1_fraction=float(getattr(manager, "partial_tp1_fraction", 0.60)),
            partial_tp1_atr_multiple=float(getattr(manager, "partial_tp1_atr_multiple", 1.00)),
            partial_tp1_be_buffer_atr=float(getattr(manager, "partial_tp1_be_buffer_atr", 0.05)),
            runner_tp2_atr_multiple=float(getattr(manager, "runner_tp2_atr_multiple", 2.25)),
            stops_level_distance=float(spec.stops_level_pips * spec.pip_size) if spec is not None else 0.0,
        )
        if tp1_plan["triggered"]:
            close_fn = (
                getattr(manager.execution_service, "close_position_by_ticket", None)
                if manager.execution_service
                else None
            )
            if tp1_plan["should_partial_close"] and callable(close_fn):
                try:
                    c_raw = close_fn(
                        pos.mt5_ticket,
                        lots=tp1_plan["partial_lots"],
                        requested_by="trailing_stop_manager_partial_tp1",
                        reason=f"Partial TP1 scale-out ({tp1_plan['partial_lots']:.2f} lots) -> Runner",
                    )
                    c_res = await c_raw if asyncio.iscoroutine(c_raw) else c_raw
                    if isinstance(c_res, dict) and c_res.get("success"):
                        done_tickets.add(int(pos.mt5_ticket))
                except Exception as pt_err:
                    _tsm.logger.debug(f"[{pos.symbol}] Config Partial TP1 close skipped: {pt_err}")
            if tp1_plan["be_sl"] is not None:
                be_cand = float(tp1_plan["be_sl"])
                new_sl = be_cand
                reason = f"config_tp1_be (be_sl={be_cand:.5f}, runner_lots={tp1_plan['runner_lots']:.2f})"

    if new_sl is not None:
        min_dist = (0.2 * atr) if atr > 0 else 0.0001
        if pos.direction == "buy" and new_sl >= (current_price - min_dist):
            _tsm.logger.error(
                f"[TrailingStopManager] Rejected suicide stop adjustment: "
                f"BUY new_sl ({new_sl}) >= current_price ({current_price}) - buffer ({min_dist:.5f}) for {pos.symbol} (ticket {pos.mt5_ticket})"
            )
            new_sl = None
        elif pos.direction == "sell" and new_sl <= (current_price + min_dist):
            _tsm.logger.error(
                f"[TrailingStopManager] Rejected suicide stop adjustment: "
                f"SELL new_sl ({new_sl}) <= current_price ({current_price}) + buffer ({min_dist:.5f}) for {pos.symbol} (ticket {pos.mt5_ticket})"
            )
            new_sl = None

    if new_sl is not None and manager.execution_service is not None:
        tracked = None
        if hasattr(manager.order_emulator, "get_tracked_position"):
            try:
                tracked = manager.order_emulator.get_tracked_position(pos.mt5_ticket)
            except Exception as exc:
                logger.debug("TrailingStop emulator tracked position lookup skipped for %s: %s", pos.mt5_ticket, exc)
        elif hasattr(manager.order_emulator, "tracked_positions"):
            tracked = getattr(manager.order_emulator, "tracked_positions", {}).get(pos.mt5_ticket)

        if tracked and getattr(tracked, "is_modifying", False):
            _tsm.logger.debug(f"[TrailingStopManager] Ticket {pos.mt5_ticket} is being modified by emulator, skipping.")
            return {}

        _tsm.logger.info(
            f"TrailingStop: adjusting {pos.symbol} ticket={pos.mt5_ticket} "
            f"SL from {current_sl:.4f} to {new_sl:.4f} — {reason}"
        )
        ticket_lock = None
        if hasattr(manager.execution_service, "get_ticket_lock"):
            try:
                raw_lock = manager.execution_service.get_ticket_lock(pos.mt5_ticket)
                if hasattr(raw_lock, "__aenter__") and hasattr(raw_lock, "__aexit__"):
                    ticket_lock = raw_lock
                elif asyncio.iscoroutine(raw_lock):
                    raw_lock.close()
            except Exception as exc:
                logger.debug("TrailingStop ticket lock acquisition skipped: %s", exc)

        emulator_lock = getattr(manager.order_emulator, "_lock", None)
        async with (
            ticket_lock if ticket_lock is not None else (emulator_lock if emulator_lock is not None else asyncio.Lock())
        ):
            freshest_sl = pos.sl
            if tracked and hasattr(tracked, "current_sl") and tracked.current_sl is not None:
                freshest_sl = tracked.current_sl
            if pos.direction == "buy" and new_sl <= freshest_sl:
                _tsm.logger.debug(
                    f"[TrailingStopManager] Ticket {pos.mt5_ticket} BUY new SL {new_sl} <= freshest SL {freshest_sl}, skipping."
                )
                return {}
            elif pos.direction == "sell" and new_sl >= freshest_sl:
                _tsm.logger.debug(
                    f"[TrailingStopManager] Ticket {pos.mt5_ticket} SELL new SL {new_sl} >= freshest SL {freshest_sl}, skipping."
                )
                return {}

            if tracked:
                tracked.is_modifying = True
            try:
                result = await manager.execution_service.modify_position_sl_tp(
                    pos.mt5_ticket, sl=new_sl, tp=None, requested_by="trailing_stop_manager"
                )
                if result.get("success"):
                    if tracked:
                        tracked.current_sl = new_sl
                        tracked.last_sl_update = _tsm.clock.now().timestamp()
                    if getattr(pos, "is_paper", False) is not True and pos.analysis_id:
                        try:
                            from monika.application.analytics.paper_tracker import PaperTracker

                            if type(session).__module__.startswith("sqlalchemy."):
                                async with _tsm.get_session() as pt_sess:
                                    await PaperTracker(manager.settings).update_paper_trade_sl(
                                        pt_sess, pos.analysis_id, new_sl
                                    )
                                    await pt_sess.commit()
                            else:
                                await PaperTracker(manager.settings).update_paper_trade_sl(
                                    session, pos.analysis_id, new_sl
                                )
                                await session.commit()
                        except Exception as e:
                            _tsm.logger.debug(f"Paper trade SL sync failed (non-fatal): {e}")
                return {
                    "symbol": pos.symbol,
                    "ticket": pos.mt5_ticket,
                    "old_sl": current_sl,
                    "new_sl": new_sl,
                    "reason": reason,
                    "success": result.get("success", False),
                }
            except Exception as e:
                _tsm.logger.error(f"Trailing stop adjustment failed: {e}")
                return {"error": str(e)}
            finally:
                if tracked:
                    tracked.is_modifying = False

    return {}


async def evaluate_custom_exit_mode(
    manager: Any,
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
    from monika.application.scheduler import trailing_stop_manager as _tsm

    store = _tsm._trade_store()
    mode = str(override_cfg.get("mode") or "")
    now_utc = _tsm.clock.now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    age_hours = 0.0
    if getattr(pos, "opened_at", None):
        opened = pos.opened_at.replace(tzinfo=timezone.utc) if pos.opened_at.tzinfo is None else pos.opened_at
        age_hours = max(0.0, (now_utc - opened).total_seconds() / 3600.0)

    sym_aliases = symbol_query_aliases(pos.symbol)

    def _closed_res(r: str, ok_val: bool) -> tuple[bool, Optional[float], str, Optional[dict[str, Any]]]:
        return (
            True,
            None,
            r,
            {"symbol": pos.symbol, "ticket": pos.mt5_ticket, "action": "closed", "reason": r, "success": ok_val},
        )

    async def _resolve_risk_distance() -> float:
        orig_sl = override_cfg.get("initial_sl")
        if isinstance(orig_sl, (int, float)) and not isinstance(orig_sl, bool) and float(orig_sl) > 0:
            return abs(entry - float(orig_sl))
        if getattr(pos, "analysis_id", None):
            init_sl_val = await store.get_initial_stop_for_analysis(analysis_id=int(pos.analysis_id), tx=session)
            if init_sl_val is not None and init_sl_val > 0:
                return abs(entry - float(init_sl_val))
        if current_sl is not None and current_sl > 0:
            c_sl = float(current_sl)
            if (pos.direction == "buy" and c_sl < entry) or (pos.direction == "sell" and c_sl > entry):
                return abs(entry - c_sl)
        return 0.0

    if mode == "equity_intraday_eod":
        eod_hour = int(override_cfg.get("eod_close_et_hour", 15))
        eod_min = int(override_cfg.get("eod_close_et_minute", 55))
        if is_equity_intraday_eod_due(now_utc, getattr(pos, "opened_at", None), eod_hour=eod_hour, eod_minute=eod_min):
            ok = await manager._close_position_with_paper_sync(
                session,
                pos,
                requested_by="trailing_stop_manager_equity_intraday_eod",
                reason="equity_intraday_eod",
                exit_price=current_price,
            )
            return _closed_res("equity_intraday_eod", ok)
        return True, None, "", None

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

        d1_rows: list[Any] = await store.list_recent_ohlcv_bars(
            symbols=sym_aliases, timeframe="D1", before_or_at=now_utc, inclusive=True, limit=12, tx=session
        )
        closed_d1: list[Any] = []
        for bar in reversed(d1_rows):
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
            if (pos.direction == "buy" and last_d1_close > sma5) or (pos.direction == "sell" and last_d1_close < sma5):
                exit_reason = f"equity_sma5_d1_close_exit (close={last_d1_close:.2f} vs sma5={sma5:.2f})"

        if exit_reason:
            ok = await manager._close_position_with_paper_sync(
                session,
                pos,
                requested_by="trailing_stop_manager_equity_sma5",
                reason=exit_reason,
                exit_price=current_price,
            )
            return _closed_res(exit_reason, ok)

        profit_lock_mult = float(override_cfg.get("profit_lock_atr_mult", 0.0) or 0.0)
        entry_atr_val = float(override_cfg.get("entry_atr") or atr or 0.0)
        lock_sl = compute_equity_profit_lock_sl(
            direction=pos.direction,
            entry_price=entry,
            current_sl=current_sl,
            favorable_price=current_price,
            atr_value=entry_atr_val,
            trigger_atr_mult=profit_lock_mult,
            lock_atr_mult=1.0,
        )
        if lock_sl is not None:
            return True, lock_sl, f"equity_profit_lock (+{profit_lock_mult:.1f} ATR)", None
        return True, None, "", None

    if mode in _tsm.R_TRAILING_MODES:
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
                ok = await manager._close_position_with_paper_sync(
                    session,
                    pos,
                    requested_by="trailing_stop_manager_metals_be65",
                    reason=close_reason,
                    exit_price=current_price,
                )
                return _closed_res(close_reason, ok)

        risk_dist = await _resolve_risk_distance()
        if risk_dist <= 0.0:
            return True, None, "", None
        initial_sl = (entry - risk_dist) if pos.direction == "buy" else (entry + risk_dist)
        ratchet_sl, ratchet_reason = _tsm.compute_r_ratchet_stop(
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
            ok = await manager._close_position_with_paper_sync(
                session,
                pos,
                requested_by="trailing_stop_manager_h4_ema20",
                reason=close_reason,
                exit_price=current_price,
            )
            return _closed_res(close_reason, ok)

        risk_dist = await _resolve_risk_distance()
        trail_trigger_r = float(override_cfg.get("trail_trigger_r", 1.2))
        ema_period = int(override_cfg.get("trail_ema_period", 20))
        trail_atr_mult = float(override_cfg.get("trail_atr_mult", 0.5))
        profit_dist = (current_price - entry) if pos.direction == "buy" else (entry - current_price)
        if risk_dist <= 0 or profit_dist < (trail_trigger_r * risk_dist):
            return True, None, "", None

        cur_h4_bucket = now_utc.replace(hour=(now_utc.hour // 4) * 4, minute=0, second=0, microsecond=0)
        h4_rows: list[Any] = await store.list_recent_ohlcv_bars(
            symbols=sym_aliases,
            timeframe="H4",
            before_or_at=cur_h4_bucket,
            inclusive=False,
            limit=ema_period + 30,
            tx=session,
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
                hi, lo, pc = float(h4_asc[idx].high), float(h4_asc[idx].low), float(h4_asc[idx - 1].close)
                trs.append(max(hi - lo, abs(hi - pc), abs(lo - pc)))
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
