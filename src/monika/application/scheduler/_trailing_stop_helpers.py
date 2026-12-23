# ==============================================================================
# File: scheduler/_trailing_stop_helpers.py
# ==============================================================================

"""Helper functions decomposed from _trailing_stop_evaluators for trailing stops and custom exits."""

import asyncio
from datetime import datetime, timedelta, timezone
import inspect
import json
import logging
from typing import Any, Dict, Optional

from monika.core.config.settings import get_timesfm_config
from monika.domain.market.currency_utils import get_symbol_currencies

logger = logging.getLogger(__name__)


async def check_news_window_pause(_tsm: Any, manager: Any, session: Any, pos: Any, store: Any, now: datetime) -> bool:
    """Return True if high-impact news for pos currencies pauses trailing adjustment."""
    news_window_minutes = manager.settings.get("trading", {}).get("risk", {}).get("news_window_minutes", 30)
    window = timedelta(minutes=news_window_minutes)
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
            return True
    except Exception as e:
        _tsm.logger.debug(f"TrailingStop news check failed for {pos.symbol}: {e}")
    return False


async def resolve_live_price(
    _tsm: Any, manager: Any, pos: Any, current_price_override: Optional[float]
) -> Optional[float]:
    """Fetch current price from override or MT5 open positions when available."""
    if current_price_override is not None:
        return current_price_override
    if manager.execution_service and hasattr(manager.execution_service, "mt5") and manager.execution_service.mt5:
        try:
            open_mt5 = await manager.execution_service.mt5.get_open_positions()
            for p in open_mt5:
                if p.get("ticket") == pos.mt5_ticket and p.get("price_current"):
                    return float(p.get("price_current"))
        except Exception as e:
            _tsm.logger.debug(f"TrailingStopManager: Could not get MT5 live price for ticket {pos.mt5_ticket}: {e}")
    return None


def parse_trailing_override(
    _tsm: Any, manager: Any, pos: Any
) -> tuple[Dict[str, Any], Optional[float], Optional[float], float, float]:
    """Parse trailing_override_json once and extract static pip / ATR multiplier overrides."""
    effective_trail_mult = manager.trail_atr_multiple
    effective_be_mult = manager.breakeven_atr_multiple
    static_pips: Optional[float] = None
    static_be_pips: Optional[float] = None
    override_cfg: Dict[str, Any] = {}

    raw_ov = getattr(pos, "trailing_override_json", None)
    if isinstance(raw_ov, dict):
        override_cfg = raw_ov
    elif isinstance(raw_ov, str) and raw_ov:
        try:
            parsed = json.loads(raw_ov)
            if isinstance(parsed, dict):
                override_cfg = parsed
        except Exception as e:
            _tsm.logger.debug(f"Failed to parse trailing_override_json for ticket {pos.mt5_ticket}: {e}")

    if override_cfg:
        val_pips = override_cfg.get("trailing_pips") or override_cfg.get("pips")
        if val_pips is not None:
            static_pips = float(val_pips)
        if "breakeven_pips" in override_cfg:
            static_be_pips = float(override_cfg["breakeven_pips"])
        if "trail_atr_multiple" in override_cfg:
            effective_trail_mult = float(override_cfg["trail_atr_multiple"])
        if "breakeven_atr_multiple" in override_cfg:
            effective_be_mult = float(override_cfg["breakeven_atr_multiple"])

    return override_cfg, static_pips, static_be_pips, effective_trail_mult, effective_be_mult


async def check_fixed_horizon_exit(
    _tsm: Any, manager: Any, session: Any, pos: Any, override_cfg: Dict[str, Any], current_price: Optional[float]
) -> dict:
    """Close position when macro council fixed-horizon max_hold_hours has elapsed."""
    max_hold_h = float(override_cfg.get("max_hold_hours", 120.0))
    now_utc = _tsm.clock.now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    opened_at = getattr(pos, "opened_at", None)
    if opened_at is not None:
        opened_utc = opened_at.replace(tzinfo=timezone.utc) if opened_at.tzinfo is None else opened_at
        age_h = max(0.0, (now_utc - opened_utc).total_seconds() / 3600.0)
        if age_h >= max_hold_h:
            close_px = current_price if current_price is not None else float(getattr(pos, "entry_price", 0.0) or 0.0)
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


async def adjust_trail_for_timesfm(
    manager: Any, session: Any, pos: Any, store: Any, effective_trail_mult: float
) -> float:
    """Scale trailing ATR multiple dynamically based on TimesFM volatility expansion ratio."""
    tfm_cfg = get_timesfm_config(manager.settings)
    if not tfm_cfg.get("volatility_trailing_adjustment", True):
        return effective_trail_mult
    raw_override = getattr(pos, "trailing_override_json", None)
    override_cfg: dict[str, Any] = {}
    if isinstance(raw_override, str) and raw_override.strip():
        try:
            parsed = json.loads(raw_override)
            if isinstance(parsed, dict):
                override_cfg = parsed
        except ValueError:
            override_cfg = {}
    mode = str(override_cfg.get("mode") or "")
    if override_cfg.get("disable_timesfm_trail") or mode in ("macro_council_fixed_horizon", "equity_intraday_eod"):
        return effective_trail_mult
    pos_sid = str(getattr(pos, "source_strategy_id", "") or override_cfg.get("strategy_id") or "")
    d1_strats = (
        "connors_rsi2_equity",
        "index_ibs_pullback",
        "equity_intraday_gap_fade",
        "equity_gap_fade_bear_short",
    )
    tf_lookup = (
        "D1"
        if (mode == "equity_sma5_d1" or pos_sid in d1_strats)
        else ("H4" if pos_sid in ("metals_donchian_trend", "crypto_donchian_h4") else "H1")
    )
    try:
        tfm_fc: Any = await store.get_timesfm_volatility_forecast(
            symbol=pos.symbol,
            settings=manager.settings,
            tx=session,
            timeframe=tf_lookup,
            max_age_hours=24.0 if tf_lookup == "D1" else 12.0,
        )
        if tfm_fc and not tfm_fc.get("is_fallback", False):
            vr = float(tfm_fc.get("volatility_expansion_ratio", 1.0))
            conformal_scale = tfm_fc.get("conformal_width_ratio") or tfm_fc.get("conformal_scale")
            eff_vr = vr
            if isinstance(conformal_scale, (int, float)) and not isinstance(conformal_scale, bool):
                cf = float(conformal_scale)
                if cf > 0.0:
                    eff_vr = max(vr, cf)
            if eff_vr >= 1.30:
                return round(effective_trail_mult * 1.25, 2)
            if eff_vr <= 0.75:
                return round(effective_trail_mult * 0.80, 2)
    except Exception as exc:
        logger.debug("TrailingStop evaluator volatility regime adjustment skipped: %s", exc)
    return effective_trail_mult


def _sl_improves(direction: str, candidate: float, current: Optional[float], *, zero_acts_none: bool) -> bool:
    if direction == "buy":
        ref = (current or 0.0) if zero_acts_none else float(current or 0.0)
        return candidate > ref
    assert current is not None
    return candidate < current


def compute_static_pips_sl(
    _tsm: Any,
    pos: Any,
    entry: float,
    current_price: float,
    current_sl: Optional[float],
    static_pips: float,
    static_be_pips: Optional[float],
) -> tuple[float, Optional[float], str]:
    """Compute breakeven and trailing SL from fixed pip distances symmetrically for buy/sell."""
    if pos.direction not in ("buy", "sell"):
        return 0.0, None, ""
    sign = 1.0 if pos.direction == "buy" else -1.0
    pip_size = _tsm._get_pip_size(pos.symbol)
    trail_dist = static_pips * pip_size
    be_dist = (static_be_pips * pip_size) if static_be_pips is not None else trail_dist
    profit_distance = (current_price - entry) * sign
    new_sl: Optional[float] = None
    reason = ""

    if profit_distance >= be_dist:
        be_sl = entry + sign * pip_size
        if _sl_improves(pos.direction, be_sl, current_sl, zero_acts_none=False):
            new_sl = be_sl
            reason = f"static_pips_breakeven (profit={profit_distance / pip_size:.1f}p >= {be_dist / pip_size:.1f}p)"
    if profit_distance >= trail_dist:
        trailing_sl = current_price - sign * trail_dist
        if _sl_improves(pos.direction, trailing_sl, current_sl, zero_acts_none=False) and (
            new_sl is None or _sl_improves(pos.direction, trailing_sl, new_sl, zero_acts_none=False)
        ):
            new_sl = trailing_sl
            reason = f"static_pips_trailing (profit={profit_distance / pip_size:.1f}p, trail_sl={trailing_sl:.4f})"
    return profit_distance, new_sl, reason


def compute_atr_trailing_sl(
    pos: Any,
    entry: float,
    current_price: float,
    current_sl: Optional[float],
    atr: float,
    effective_be_mult: float,
    effective_trail_mult: float,
) -> tuple[float, Optional[float], str]:
    """Compute breakeven, trailing SL, and near-TP lock from ATR multiples symmetrically."""
    if pos.direction not in ("buy", "sell"):
        return 0.0, None, ""
    sign = 1.0 if pos.direction == "buy" else -1.0
    profit_distance = (current_price - entry) * sign
    new_sl: Optional[float] = None
    reason = ""

    if profit_distance >= (effective_be_mult * atr):
        breakeven_sl = entry + sign * (0.1 * atr)
        price_clear = (
            (current_price >= entry + 0.4 * atr and breakeven_sl < current_price - 0.1 * atr)
            if pos.direction == "buy"
            else (current_price <= entry - 0.4 * atr and breakeven_sl > current_price + 0.1 * atr)
        )
        if _sl_improves(pos.direction, breakeven_sl, current_sl, zero_acts_none=True) and price_clear:
            new_sl = breakeven_sl
            reason = f"tp1_breakeven (profit={profit_distance:.5f} >= {effective_be_mult:.1f}x ATR {atr:.5f})"

    if profit_distance >= 2 * effective_be_mult * atr:
        trailing_sl = current_price - sign * (effective_trail_mult * atr)
        if _sl_improves(pos.direction, trailing_sl, current_sl, zero_acts_none=True) and (
            new_sl is None or _sl_improves(pos.direction, trailing_sl, new_sl, zero_acts_none=False)
        ):
            new_sl = trailing_sl
            reason = (
                f"trailing_stop (profit={profit_distance:.4f}, trail={trailing_sl:.4f}, mult={effective_trail_mult}x)"
            )

    if pos.tp and ((pos.direction == "buy" and pos.tp > entry) or (pos.direction == "sell" and pos.tp < entry)):
        tp_dist = (pos.tp - entry) * sign
        if profit_distance >= 0.90 * tp_dist:
            lock_sl = entry + sign * (0.45 * tp_dist)
            if _sl_improves(pos.direction, lock_sl, current_sl, zero_acts_none=True) and (
                new_sl is None or _sl_improves(pos.direction, lock_sl, new_sl, zero_acts_none=False)
            ):
                new_sl = lock_sl
                reason = f"near_tp_lock (profit={profit_distance:.5f} >= 0.90 TP, locked 0.45 TP {lock_sl:.5f})"
    return profit_distance, new_sl, reason


async def _partial_close_probe_legs(_tsm: Any, manager: Any, pos: Any, probe_lots: float) -> bool:
    if (
        probe_lots > 0
        and pos.volume
        and pos.volume > (probe_lots + 1e-4)
        and pos.mt5_ticket
        and manager.execution_service
    ):
        try:
            close_res = await manager.execution_service.close_position_by_ticket(
                pos.mt5_ticket,
                lots=probe_lots,
                requested_by="trailing_stop_manager_tp1",
                reason="Trailing stop TP1 probe partial scale-out",
            )
            if isinstance(close_res, dict):
                ok = bool(close_res.get("success"))
            elif hasattr(close_res, "get"):
                raw_success = close_res.get("success")
                if asyncio.iscoroutine(raw_success):
                    raw_success.close()
                ok = bool(raw_success)
            else:
                ok = False
            _tsm.logger.info(
                f"[{pos.symbol}] Executed MT5 partial close for TP1: ticket={pos.mt5_ticket}, lots={probe_lots}, result={close_res}"
            )
            return ok
        except Exception as close_err:
            _tsm.logger.error(f"[{pos.symbol}] Failed MT5 partial close on TP1: {close_err}")
            return False
    if probe_lots > 0 and pos.volume and pos.volume <= (probe_lots + 1e-4):
        _tsm.logger.info(
            f"[{pos.symbol}] TP1 milestone reached on minimum lot {pos.volume:.2f} — skipping partial scale-out to preserve runner."
        )
        return True
    return False


async def process_trade_plan_tp1_scaleout(_tsm: Any, manager: Any, session: Any, pos: Any, store: Any) -> None:
    """Scale out probe legs and advance TradePlan to PARTIAL_TP1_HIT at >= 1 ATR profit."""
    try:
        plan_record: Any = await store.get_latest_trade_plan_with_legs(
            analysis_id=pos.analysis_id,
            symbol=pos.symbol,
            statuses=["PENDING_PROBE", "PROBE_FILLED", "CONFIRMED_SCALE_IN"],
            tx=session,
        )
        if not plan_record:
            return
        probe_lots_to_close = 0.0
        for leg in plan_record.legs:
            if leg.leg_type == "probe" and leg.status == "filled":
                probe_vol = getattr(leg, "volume", None)
                if probe_vol is None:
                    probe_vol = getattr(leg, "allocated_lots", None)
                probe_lots_to_close += float(probe_vol or (pos.volume * 0.3 if pos.volume else 0.0))

        close_success = await _partial_close_probe_legs(_tsm, manager, pos, probe_lots_to_close)
        if close_success or getattr(pos, "is_paper", False):
            if type(session).__module__.startswith("sqlalchemy."):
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


def is_partial_tp1_persisted(pos: Any) -> bool:
    """Return True if partial_tp1_executed is persisted inside position.trailing_override_json."""
    raw_ov = getattr(pos, "trailing_override_json", None)
    if not isinstance(raw_ov, str) or not raw_ov:
        return False
    try:
        parsed = json.loads(raw_ov)
    except ValueError, TypeError:
        return False
    return bool(isinstance(parsed, dict) and parsed.get("partial_tp1_executed"))


def queue_override_update(manager: Any, pos: Any, override_json: str) -> None:
    """Apply trailing_override_json on ``pos`` and enqueue durable write for post-scan writable tx."""
    try:
        setattr(pos, "trailing_override_json", override_json)
    except Exception as exc:
        logger.debug("Could not update trailing_override_json on position object: %s", exc)
    deferred = getattr(manager, "_deferred_override_updates", None) if manager is not None else None
    pos_id = getattr(pos, "id", None)
    if isinstance(deferred, list) and pos_id is not None:
        deferred.append((int(pos_id), override_json))


def mark_partial_tp1_persisted(pos: Any, manager: Any = None) -> None:
    """Merge partial_tp1_executed=True into position.trailing_override_json preserving existing keys."""
    raw_ov = getattr(pos, "trailing_override_json", None)
    payload: dict[str, Any] = {}
    if isinstance(raw_ov, str) and raw_ov:
        try:
            parsed = json.loads(raw_ov)
            if isinstance(parsed, dict):
                payload = parsed
        except ValueError, TypeError:
            payload = {}
    payload["partial_tp1_executed"] = True
    queue_override_update(manager, pos, json.dumps(payload))


async def process_config_partial_tp1(
    _tsm: Any,
    manager: Any,
    pos: Any,
    entry: float,
    current_price: float,
    current_sl: Optional[float],
    new_sl: Optional[float],
    reason: str,
    atr: float,
) -> tuple[Optional[float], str]:
    """Execute config-driven partial TP1 scale-out and breakeven stop bump when enabled."""
    done_tickets: set[int] = getattr(manager, "_partial_tp1_done_tickets", set())
    pos_volume = float(getattr(pos, "volume", 0.0) or 0.0)
    if not (
        getattr(manager, "partial_tp_enabled", False)
        and pos_volume > 0.0
        and pos.mt5_ticket
        and pos.mt5_ticket not in done_tickets
        and not is_partial_tp1_persisted(pos)
        and not getattr(pos, "is_paper", False)
    ):
        return new_sl, reason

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
        exec_svc = manager.execution_service
        close_fn = getattr(exec_svc, "close_position_by_ticket", None) if exec_svc else None
        shared_done: set[int] = done_tickets
        if exec_svc is not None:
            if not hasattr(exec_svc, "_partial_tp1_done_tickets"):
                exec_svc._partial_tp1_done_tickets = set()
            shared_done = exec_svc._partial_tp1_done_tickets
        from monika.core.primitives.async_locks import get_shared_ticket_lock

        ticket_int = int(pos.mt5_ticket)
        pos_is_paper = bool(getattr(pos, "is_paper", False))
        ticket_lock: Any = None
        if exec_svc is not None and hasattr(exec_svc, "get_ticket_lock"):
            try:
                getter = exec_svc.get_ticket_lock
                sig = inspect.signature(getter)
                accepts_paper = "is_paper" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                )
                raw_ticket_lock = getter(ticket_int, is_paper=pos_is_paper) if accepts_paper else getter(ticket_int)
            except Exception as lock_err:
                logger.warning(
                    "[TrailingStopManager] Could not acquire ticket lock for partial TP1 #%s: %s",
                    ticket_int,
                    lock_err,
                )
                return new_sl, reason
            if inspect.iscoroutine(raw_ticket_lock):
                raw_ticket_lock.close()
                ticket_lock = get_shared_ticket_lock(ticket_int, is_paper=pos_is_paper)
            elif hasattr(raw_ticket_lock, "__aenter__") and hasattr(raw_ticket_lock, "__aexit__"):
                ticket_lock = raw_ticket_lock
            else:
                ticket_lock = get_shared_ticket_lock(ticket_int, is_paper=pos_is_paper)
        else:
            ticket_lock = get_shared_ticket_lock(ticket_int, is_paper=pos_is_paper)
        if tp1_plan["should_partial_close"] and callable(close_fn):
            async with ticket_lock:
                # RC-31: Re-check shared registry & DB override inside re-entrant ticket_lock.
                if ticket_int in done_tickets or ticket_int in shared_done or is_partial_tp1_persisted(pos):
                    return new_sl, reason
                try:
                    c_raw = close_fn(
                        pos.mt5_ticket,
                        lots=tp1_plan["partial_lots"],
                        requested_by="trailing_stop_manager_partial_tp1",
                        reason=f"Partial TP1 scale-out ({tp1_plan['partial_lots']:.2f} lots) -> Runner",
                    )
                    c_res = await c_raw if asyncio.iscoroutine(c_raw) else c_raw
                    if isinstance(c_res, dict) and c_res.get("success"):
                        done_tickets.add(ticket_int)
                        shared_done.add(ticket_int)
                        mark_partial_tp1_persisted(pos, manager=manager)
                except Exception as pt_err:
                    _tsm.logger.debug(f"[{pos.symbol}] Config Partial TP1 close skipped: {pt_err}")
        if tp1_plan["be_sl"] is not None:
            be_cand = float(tp1_plan["be_sl"])
            return be_cand, f"config_tp1_be (be_sl={be_cand:.5f}, runner_lots={tp1_plan['runner_lots']:.2f})"
    return new_sl, reason


def reject_suicide_stop(_tsm: Any, pos: Any, current_price: float, new_sl: float, atr: float) -> Optional[float]:
    """Fail-closed check blocking SL moves that cross or hug current market price."""
    min_dist = (0.2 * atr) if atr > 0 else 0.0001
    if pos.direction == "buy" and new_sl >= (current_price - min_dist):
        _tsm.logger.error(
            f"[TrailingStopManager] Rejected suicide stop adjustment: "
            f"BUY new_sl ({new_sl}) >= current_price ({current_price}) - buffer ({min_dist:.5f}) for {pos.symbol} (ticket {pos.mt5_ticket})"
        )
        return None
    if pos.direction == "sell" and new_sl <= (current_price + min_dist):
        _tsm.logger.error(
            f"[TrailingStopManager] Rejected suicide stop adjustment: "
            f"SELL new_sl ({new_sl}) <= current_price ({current_price}) + buffer ({min_dist:.5f}) for {pos.symbol} (ticket {pos.mt5_ticket})"
        )
        return None
    return new_sl


def _get_tracked_position(manager: Any, pos: Any) -> Any:
    if hasattr(manager.order_emulator, "get_tracked_position"):
        try:
            return manager.order_emulator.get_tracked_position(pos.mt5_ticket)
        except Exception as exc:
            logger.debug("TrailingStop emulator tracked position lookup skipped for %s: %s", pos.mt5_ticket, exc)
            return None
    if hasattr(manager.order_emulator, "tracked_positions"):
        return getattr(manager.order_emulator, "tracked_positions", {}).get(pos.mt5_ticket)
    return None


def _get_execution_lock(manager: Any, pos: Any) -> Any:
    from monika.core.primitives.async_locks import get_shared_ticket_lock

    ticket_key = int(getattr(pos, "mt5_ticket", None) or getattr(pos, "id", 0) or 0)
    pos_is_paper = bool(getattr(pos, "is_paper", False))
    if hasattr(manager.execution_service, "get_ticket_lock"):
        try:
            getter = manager.execution_service.get_ticket_lock
            sig = inspect.signature(getter)
            accepts_paper = "is_paper" in sig.parameters or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
            )
            raw_lock = getter(ticket_key, is_paper=pos_is_paper) if accepts_paper else getter(ticket_key)
            if hasattr(raw_lock, "__aenter__") and hasattr(raw_lock, "__aexit__"):
                return raw_lock
            if asyncio.iscoroutine(raw_lock):
                raw_lock.close()
        except Exception as exc:
            logger.debug("TrailingStop ticket lock acquisition skipped: %s", exc)
    emulator_lock = getattr(manager.order_emulator, "_lock", None)
    return emulator_lock if emulator_lock is not None else get_shared_ticket_lock(ticket_key, is_paper=pos_is_paper)


async def _sync_paper_trade_sl(_tsm: Any, manager: Any, session: Any, pos: Any, new_sl: float) -> None:
    if getattr(pos, "is_paper", False) is True or not pos.analysis_id:
        return
    deferred = getattr(manager, "_deferred_paper_sl_syncs", None)
    if getattr(manager, "_defer_db_writes", False) and isinstance(deferred, list):
        deferred.append((int(pos.analysis_id), float(new_sl)))
        return
    try:
        from monika.application.analytics.paper_tracker import PaperTracker

        if type(session).__module__.startswith("sqlalchemy."):
            async with _tsm.get_session(read_only=False) as pt_sess:
                await PaperTracker(manager.settings).update_paper_trade_sl(pt_sess, pos.analysis_id, new_sl)
                await pt_sess.commit()
        else:
            await PaperTracker(manager.settings).update_paper_trade_sl(session, pos.analysis_id, new_sl)
            await session.commit()
    except Exception as e:
        _tsm.logger.debug(f"Paper trade SL sync failed (non-fatal): {e}")


async def execute_sl_modification(
    _tsm: Any, manager: Any, session: Any, pos: Any, current_sl: Any, new_sl: float, reason: str
) -> dict:
    """Acquire emulator/ticket lock, enforce monotonic SL improvement, and apply broker + DB update."""
    tracked = _get_tracked_position(manager, pos)
    if tracked and getattr(tracked, "is_modifying", False):
        _tsm.logger.debug(f"[TrailingStopManager] Ticket {pos.mt5_ticket} is being modified by emulator, skipping.")
        return {}

    _tsm.logger.info(
        f"TrailingStop: adjusting {pos.symbol} ticket={pos.mt5_ticket} "
        f"SL from {current_sl:.4f} to {new_sl:.4f} — {reason}"
    )
    async with _get_execution_lock(manager, pos):
        freshest_sl = (
            tracked.current_sl
            if tracked and hasattr(tracked, "current_sl") and tracked.current_sl is not None
            else pos.sl
        )
        if pos.direction == "buy" and new_sl <= freshest_sl:
            _tsm.logger.debug(
                f"[TrailingStopManager] Ticket {pos.mt5_ticket} BUY new SL {new_sl} <= freshest SL {freshest_sl}, skipping."
            )
            return {}
        if pos.direction == "sell" and new_sl >= freshest_sl:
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
                await _sync_paper_trade_sl(_tsm, manager, session, pos, new_sl)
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
