# ==============================================================================
# File: scheduler/_trailing_stop_evaluators.py
# ==============================================================================

"""Per-position trailing stop, breakeven, TP1 scale-out, and custom exit evaluators."""

from datetime import datetime, timezone
import logging
import math
from typing import Any, Dict, Optional

from monika.application.scheduler._trailing_stop_exit_helpers import (
    eval_d1_atr_trail,
    eval_equity_intraday_eod,
    eval_equity_sma5_d1,
    eval_london_gold_intraday,
    eval_metals_h4_ema20_trail,
    eval_r_trailing_mode,
)
from monika.application.scheduler._trailing_stop_helpers import (
    adjust_trail_for_timesfm,
    check_fixed_horizon_exit,
    check_news_window_pause,
    compute_atr_trailing_sl,
    compute_static_pips_sl,
    execute_sl_modification,
    parse_trailing_override,
    process_config_partial_tp1,
    process_trade_plan_tp1_scaleout,
    reject_suicide_stop,
    resolve_live_price,
)
from monika.core.risk.trailing_math import FIXED_HORIZON_MODE
from monika.domain.market.instrument_identity import symbol_query_aliases

logger = logging.getLogger(__name__)


async def _resolve_price_and_atr(
    manager: Any,
    session: Any,
    store: Any,
    pos: Any,
    custom_mode: Any,
    current_price: Optional[float],
) -> Optional[tuple[float, float]]:
    sym_aliases = symbol_query_aliases(pos.symbol)
    if current_price is None:
        px_tfs = list(dict.fromkeys(tf for tf in (manager.check_timeframe, "D1", "H4", "H1", "M15") if tf))
        current_price = await store.get_latest_close_price(symbols=sym_aliases, timeframes=px_tfs, tx=session)
        if current_price is None:
            return None

    pref_atr_tfs = (
        ("D1", manager.check_timeframe, "H4", "H1", "M15")
        if custom_mode in ("equity_sma5_d1", "equity_intraday_eod", "d1_atr_trail")
        else ("H4", manager.check_timeframe, "D1", "H1", "M15")
        if custom_mode == "metals_h4_ema20_trail"
        else (manager.check_timeframe, "D1", "H4", "H1", "M15")
    )
    atr_opt = await store.get_latest_atr_indicator(
        symbols=sym_aliases, timeframes=list(dict.fromkeys(tf for tf in pref_atr_tfs if tf)), tx=session
    )
    if atr_opt is None and not custom_mode:
        return None
    return float(current_price), float(atr_opt) if atr_opt is not None else 0.0


async def _should_skip_recent_position(_tsm: Any, pos: Any, now: datetime) -> bool:
    opened_at_val = getattr(pos, "opened_at", None)
    if isinstance(opened_at_val, datetime):
        now_utc = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        pos_open = opened_at_val if opened_at_val.tzinfo else opened_at_val.replace(tzinfo=timezone.utc)
        if (now_utc - pos_open).total_seconds() < 900:
            _tsm.logger.debug(
                f"[TrailingStopManager] Position {pos.symbol} (ticket {pos.mt5_ticket}) "
                f"held < 15m ({(now_utc - pos_open).total_seconds():.0f}s), skipping adjustment."
            )
            return True
    return False


async def _compute_standard_trailing_sl(
    _tsm: Any,
    manager: Any,
    session: Any,
    pos: Any,
    store: Any,
    entry: float,
    current_price: float,
    current_sl: Optional[float],
    atr: float,
    static_pips: Optional[float],
    static_be_pips: Optional[float],
    effective_trail_mult: float,
    effective_be_mult: float,
) -> tuple[float, Optional[float], str]:
    if static_pips is None:
        effective_trail_mult = await adjust_trail_for_timesfm(manager, session, pos, store, effective_trail_mult)
    if static_pips is not None and static_pips > 0:
        return compute_static_pips_sl(_tsm, pos, entry, current_price, current_sl, static_pips, static_be_pips)
    return compute_atr_trailing_sl(pos, entry, current_price, current_sl, atr, effective_be_mult, effective_trail_mult)


async def check_position(
    manager: Any,
    session: Any,
    pos: Any,
    current_price_override: Optional[float] = None,
) -> dict:
    """Evaluasi logika Breakeven & Trailing per posisi."""
    from monika.application.scheduler import trailing_stop_manager as _tsm

    if not pos.sl or not pos.entry_price or (not pos.mt5_ticket and not getattr(pos, "is_paper", False)):
        return {}

    store = _tsm._trade_store()
    now = _tsm.clock.now()
    override_cfg, static_pips, static_be_pips, effective_trail_mult, effective_be_mult = parse_trailing_override(
        _tsm, manager, pos
    )
    custom_mode = override_cfg.get("mode") if isinstance(override_cfg, dict) else None
    if custom_mode == _tsm.LONDON_GOLD_INTRADAY_MODE:
        now_utc = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
        age_hours = 0.0
        if getattr(pos, "opened_at", None):
            opened = pos.opened_at.replace(tzinfo=timezone.utc) if pos.opened_at.tzinfo is None else pos.opened_at
            age_hours = max(0.0, (now_utc - opened).total_seconds() / 3600.0)
        cur_px = await resolve_live_price(_tsm, manager, pos, current_price_override)
        if cur_px is None or not math.isfinite(cur_px) or cur_px <= 0:
            logger.debug(
                "Skipping london_gold_intraday evaluation for %s: live price unavailable (%r)",
                getattr(pos, "symbol", "UNKNOWN"),
                cur_px,
            )
            return {}
        _, _, _, early_res = await eval_london_gold_intraday(
            manager, session, pos, override_cfg, float(cur_px), age_hours, now_utc
        )
        return early_res or {}

    if await _should_skip_recent_position(_tsm, pos, now) or await check_news_window_pause(
        _tsm, manager, session, pos, store, now
    ):
        return {}

    current_price = await resolve_live_price(_tsm, manager, pos, current_price_override)
    if custom_mode == FIXED_HORIZON_MODE:
        return await check_fixed_horizon_exit(_tsm, manager, session, pos, override_cfg, current_price)

    if override_cfg.get("disabled", False) or override_cfg.get("enabled") is False:
        return {}

    resolved_mkt = await _resolve_price_and_atr(manager, session, store, pos, custom_mode, current_price)
    if resolved_mkt is None:
        return {}
    current_price, atr = resolved_mkt

    entry, current_sl, new_sl, reason = pos.entry_price, pos.sl, None, ""
    custom_handled = False
    if custom_mode in (
        "equity_sma5_d1",
        "equity_intraday_eod",
        "d1_atr_trail",
        "metals_h4_ema20_trail",
        _tsm.LONDON_GOLD_INTRADAY_MODE,
        *_tsm.R_TRAILING_MODES,
    ):
        custom_handled, custom_sl, custom_reason, early_close_res = await manager._evaluate_custom_exit_mode(
            session=session,
            pos=pos,
            override_cfg=override_cfg,
            current_price=current_price,
            entry=float(entry),
            current_sl=current_sl,
            atr=atr,
        )
        if early_close_res is not None:
            return early_close_res
        if custom_sl is not None:
            new_sl, reason = custom_sl, custom_reason

    profit_distance = 0.0
    if not custom_handled:
        profit_distance, new_sl, reason = await _compute_standard_trailing_sl(
            _tsm,
            manager,
            session,
            pos,
            store,
            entry,
            current_price,
            current_sl,
            atr,
            static_pips,
            static_be_pips,
            effective_trail_mult,
            effective_be_mult,
        )

    if profit_distance >= (1.0 * atr):
        await process_trade_plan_tp1_scaleout(_tsm, manager, session, pos, store)

    if not custom_handled:
        new_sl, reason = await process_config_partial_tp1(
            _tsm, manager, pos, entry, current_price, current_sl, new_sl, reason, atr
        )

    if new_sl is not None:
        new_sl = reject_suicide_stop(_tsm, pos, current_price, new_sl, atr)

    if new_sl is not None and manager.execution_service is not None:
        return await execute_sl_modification(_tsm, manager, session, pos, current_sl, new_sl, reason)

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
    if mode == _tsm.LONDON_GOLD_INTRADAY_MODE:
        return await eval_london_gold_intraday(manager, session, pos, override_cfg, current_price, age_hours, now_utc)
    if mode == "equity_intraday_eod":
        return await eval_equity_intraday_eod(manager, session, pos, override_cfg, current_price, now_utc)
    if mode == "equity_sma5_d1":
        return await eval_equity_sma5_d1(
            manager, session, store, pos, sym_aliases, override_cfg, current_price, entry, current_sl, atr, now_utc
        )
    if mode == "d1_atr_trail":
        return await eval_d1_atr_trail(
            manager, session, store, pos, sym_aliases, override_cfg, current_price, entry, current_sl, atr, now_utc
        )
    if mode in _tsm.R_TRAILING_MODES:
        return await eval_r_trailing_mode(
            _tsm, manager, session, store, pos, override_cfg, mode, current_price, entry, current_sl, age_hours, now_utc
        )
    if mode == "metals_h4_ema20_trail":
        return await eval_metals_h4_ema20_trail(
            manager,
            session,
            store,
            pos,
            sym_aliases,
            override_cfg,
            current_price,
            entry,
            current_sl,
            atr,
            age_hours,
            now_utc,
        )
    return False, None, "", None
