# ==============================================================================
# File: application/analytics/paper_suspension.py
# ==============================================================================

"""
Symbol Suspension & Streak Policy Engine for Paper Trading.
Handles consecutive loss tracking, cool-off windows, and auto-suspensions.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.core.primitives.clock import ensure_utc
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort, ClosedTradeSummary
from monika.domain.ports.notification_port import NotificationPort

logger = logging.getLogger("TradingAgent.PaperTracker")


def _resolve_store(store: Optional[AnalyticsQueryStorePort] = None) -> AnalyticsQueryStorePort:
    from monika.core.container import resolve_port

    return resolve_port("analytics_query_store", AnalyticsQueryStorePort, store)


def _normalize_symbol(symbol: str) -> str:
    return str(symbol or "").strip().upper().replace("/", "")


def _normalize_strategy_id(strategy_id: Optional[str]) -> Optional[str]:
    if strategy_id is None:
        return None
    cleaned = str(strategy_id).strip().lower()
    return cleaned or None


def _resolve_track(strategy_id: Optional[str], track: Optional[str] = None) -> Optional[str]:
    if track is not None:
        cleaned = str(track).strip().lower()
        if cleaned:
            return cleaned
    if strategy_id:
        from monika.core.risk.sleeve_policy import get_sleeve_policy

        pol = get_sleeve_policy(strategy_id)
        if pol is not None:
            return pol.track
    return None


def _entry_matches_scope(
    entry: dict[str, Any],
    *,
    strategy_id: Optional[str],
    track: Optional[str],
) -> bool:
    """Return True if a suspension entry applies to the requested (strategy_id, track) scope."""
    if strategy_id is None and track is None:
        return True
    e_sid = _normalize_strategy_id(entry.get("strategy_id"))
    e_track = _resolve_track(e_sid, entry.get("track"))
    if e_sid is None and e_track is None:
        # Global symbol suspension applies to every sleeve/track
        return True
    if strategy_id is not None and e_sid == strategy_id:
        return True
    if track is not None and e_sid is None and e_track == track:
        return True
    return False


async def get_suspended_symbols(
    session: object,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
    strategy_id: Optional[str] = None,
    track: Optional[str] = None,
) -> list[str]:
    """Return list of symbols currently suspended for the given scope (fail-closed on corruption)."""
    repo = _resolve_store(store)
    raw_val = await repo.get_config_value("suspended_symbols", tx=session)
    if not raw_val:
        return []

    req_sid = _normalize_strategy_id(strategy_id)
    req_track = _resolve_track(req_sid, track)
    try:
        data = json.loads(raw_val)
        if not isinstance(data, list):
            logger.error("[PaperSuspension] suspended_symbols payload is not a list; failing closed")
            return ["*"]
        now = ensure_utc(clock.now()) or clock.now()
        active_syms: list[str] = []
        for entry in data:
            if not isinstance(entry, dict) or not entry.get("symbol"):
                continue
            if not _entry_matches_scope(entry, strategy_id=req_sid, track=req_track):
                continue
            sym_norm = _normalize_symbol(str(entry["symbol"]))
            if not entry.get("until"):
                logger.warning(f"[PaperSuspension] Missing 'until' timestamp for {sym_norm}; keeping suspended")
                active_syms.append(sym_norm)
                continue
            try:
                until_dt = ensure_utc(datetime.fromisoformat(str(entry["until"])))
            except (ValueError, TypeError) as dt_err:
                logger.warning(
                    f"[PaperSuspension] Malformed suspension timestamp for {sym_norm}; failing closed: {dt_err}"
                )
                active_syms.append(sym_norm)
                continue
            if until_dt is None or until_dt > now:
                active_syms.append(sym_norm)
        return active_syms
    except Exception as exc:
        logger.error(f"[PaperSuspension] Failed to parse suspended_symbols config; failing closed: {exc}")
        return ["*"]


async def check_and_suspend_poor_performers(
    session: object,
    settings: dict[str, Any],
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
    notification_port: Optional[NotificationPort] = None,
) -> list[str]:
    """Auto-suspend symbols with consecutive losses respecting streak_loss_policy."""
    repo = _resolve_store(store)
    from monika.core.config.trading_mode import resolve_trading_mode

    mode_spec = resolve_trading_mode(settings)
    streak_policy = mode_spec.streak_loss_policy
    is_auto_execute = settings.get("trading", {}).get("auto_execute", False)

    if not is_auto_execute and streak_policy in ("disabled", "warn_and_scale"):
        logger.debug(f"[PaperTracker] Skipping auto-suspension (streak_loss_policy: '{streak_policy}')")
        return []

    newly_suspended: list[str] = []
    raw_max_losses = settings.get("trading", {}).get("risk", {}).get("max_consecutive_losses_per_symbol", 3)
    try:
        max_consecutive_losses = max(1, int(raw_max_losses))
    except ValueError, TypeError:
        max_consecutive_losses = 3
    suspension_hours = mode_spec.suspension_hours

    asset_universe = settings.get("trading", {}).get("asset_universe", [])
    raw_val = await repo.get_config_value("suspended_symbols", tx=session)

    current: list[dict[str, Any]] = []
    if raw_val:
        try:
            loaded = json.loads(raw_val)
            if isinstance(loaded, list):
                current = loaded
        except Exception:
            current = []

    now = ensure_utc(clock.now()) or clock.now()

    for symbol in asset_universe:
        matching_prev = [s for s in current if s.get("symbol") == symbol]
        prev_entry = next(
            (s for s in matching_prev if s.get("strategy_id") is None),
            matching_prev[0] if matching_prev else None,
        )
        last_suspended_until = None
        if prev_entry and "until" in prev_entry:
            try:
                last_suspended_until = ensure_utc(datetime.fromisoformat(str(prev_entry["until"])))
            except ValueError, TypeError:
                last_suspended_until = None

        closed_after = last_suspended_until if (last_suspended_until and last_suspended_until <= now) else None
        recent = await repo.list_closed_trades(
            symbol=symbol,
            exit_reasons=("sl_hit", "tp_hit"),
            closed_after=closed_after,
            limit=(max_consecutive_losses + 1) * 4,
            tx=session,
        )

        by_strategy: dict[Optional[str], list[ClosedTradeSummary]] = {}
        for tr in recent:
            sid = tr.source_strategy_id if isinstance(tr.source_strategy_id, str) and tr.source_strategy_id else None
            by_strategy.setdefault(sid, []).append(tr)

        for sid, strat_trades in by_strategy.items():
            sid_prev = next(
                (s for s in matching_prev if s.get("strategy_id") == sid),
                prev_entry if sid is None else None,
            )
            sid_until = None
            if sid_prev and "until" in sid_prev:
                try:
                    sid_until = ensure_utc(datetime.fromisoformat(str(sid_prev["until"])))
                except ValueError, TypeError:
                    sid_until = None

            consecutive_losses = 0
            for trade in strat_trades:
                t_closed = ensure_utc(trade.closed_at)
                if (
                    sid_until is not None
                    and sid_until <= now
                    and isinstance(t_closed, datetime)
                    and t_closed <= sid_until
                ):
                    break
                if trade.exit_reason == "sl_hit":
                    consecutive_losses += 1
                else:
                    break

            if consecutive_losses >= max_consecutive_losses:
                until = (now + timedelta(hours=suspension_hours)).isoformat()
                sid_norm = _normalize_strategy_id(sid)
                sid_track = _resolve_track(sid_norm)
                current = [
                    s
                    for s in current
                    if not (
                        _normalize_symbol(str(s.get("symbol", ""))) == _normalize_symbol(symbol)
                        and _normalize_strategy_id(s.get("strategy_id")) == sid_norm
                    )
                ]
                suspend_entry: dict[str, Any] = {
                    "symbol": symbol,
                    "suspended_at": now.isoformat(),
                    "until": until,
                    "reason": f"{consecutive_losses} consecutive losses",
                }
                if sid_norm is not None:
                    suspend_entry["strategy_id"] = sid_norm
                if sid_track is not None:
                    suspend_entry["track"] = sid_track
                current.append(suspend_entry)

                if symbol not in newly_suspended:
                    newly_suspended.append(symbol)
                logger.warning(
                    f"AUTO-SUSPENDED {symbol} (strategy={sid or 'global'}): {consecutive_losses} consecutive SL hits. "
                    f"Suspended for {suspension_hours}h."
                )

                try:
                    from monika.core.container import resolve_port

                    notif = resolve_port("notification_port", NotificationPort, notification_port)
                    await notif.send_warning(
                        f"<b>▲ {symbol} AUTO-SUSPENDED</b>\n"
                        f"{consecutive_losses} consecutive losses detected"
                        f"{f' ({sid})' if sid else ''}.\n"
                        f"Suspended for {suspension_hours}h until {until[:16]} UTC.\n"
                        "Review recent analyses to identify systematic issues."
                    )
                except Exception as exc:
                    logger.debug("Paper suspension alert notification skipped: %s", exc)

    if newly_suspended:
        await repo.upsert_config_value(
            "suspended_symbols",
            json.dumps(current),
            commit=True,
            known_absent=(raw_val is None),
            tx=session,
        )

    return newly_suspended


async def suspend_symbol(
    session: object,
    symbol: str,
    duration_hours: float = 24.0,
    reason: str = "manual_command",
    strategy_id: Optional[str] = None,
    track: Optional[str] = None,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    """Suspend trading for a symbol (and optional strategy_id/track) for `duration_hours`."""
    repo = _resolve_store(store)
    sym_norm = _normalize_symbol(symbol)
    strat_norm = _normalize_strategy_id(strategy_id)
    track_norm = _resolve_track(strat_norm, track)
    raw_val = await repo.get_config_value("suspended_symbols", tx=session)

    current: list[dict[str, Any]] = []
    if raw_val:
        try:
            loaded = json.loads(raw_val)
            if isinstance(loaded, list):
                current = loaded
        except Exception:
            current = []

    now = clock.now()
    until = now + timedelta(hours=duration_hours)
    until_iso = until.isoformat()

    entry: dict[str, Any] = {"symbol": sym_norm, "until": until_iso, "reason": reason}
    if strat_norm is not None:
        entry["strategy_id"] = strat_norm
    if track_norm is not None:
        entry["track"] = track_norm
    updated = False
    for s in current:
        if (
            isinstance(s, dict)
            and _normalize_symbol(str(s.get("symbol", ""))) == sym_norm
            and _normalize_strategy_id(s.get("strategy_id")) == strat_norm
            and _resolve_track(_normalize_strategy_id(s.get("strategy_id")), s.get("track")) == track_norm
        ):
            s["symbol"] = sym_norm
            s["until"] = until_iso
            s["reason"] = reason
            if strat_norm is not None:
                s["strategy_id"] = strat_norm
            if track_norm is not None:
                s["track"] = track_norm
            updated = True
            break
    if not updated:
        current.append(entry)

    await repo.upsert_config_value("suspended_symbols", json.dumps(current), commit=True, tx=session)
    logger.warning(f"[PaperTracker] Symbol {sym_norm} suspended manually until {until_iso} (reason={reason})")
    return {"symbol": sym_norm, "until": until_iso, "duration_hours": duration_hours, "reason": reason}


async def unsuspend_symbol(
    session: object,
    symbol: str,
    strategy_id: Optional[str] = None,
    track: Optional[str] = None,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> bool:
    """Unsuspend trading for a specific symbol (optionally scoped to strategy_id/track)."""
    repo = _resolve_store(store)
    sym_norm = _normalize_symbol(symbol)
    strat_norm = _normalize_strategy_id(strategy_id)
    track_norm = _resolve_track(strat_norm, track)
    raw_val = await repo.get_config_value("suspended_symbols", tx=session)
    if not raw_val:
        return False
    try:
        current = json.loads(raw_val)
        if strat_norm is None and track_norm is None:
            new_list = [s for s in current if _normalize_symbol(str(s.get("symbol", ""))) != sym_norm]
        else:
            new_list = [
                s
                for s in current
                if not (
                    _normalize_symbol(str(s.get("symbol", ""))) == sym_norm
                    and _normalize_strategy_id(s.get("strategy_id")) == strat_norm
                    and (
                        track_norm is None
                        or _resolve_track(_normalize_strategy_id(s.get("strategy_id")), s.get("track")) == track_norm
                    )
                )
            ]
        if len(new_list) != len(current):
            await repo.upsert_config_value("suspended_symbols", json.dumps(new_list), commit=True, tx=session)
            logger.info(f"[PaperTracker] Symbol {symbol} unsuspended successfully.")
            return True
    except Exception as e:
        logger.error(f"Failed to unsuspend {symbol}: {e}")
    return False


async def unsuspend_all(
    session: object,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> list[str]:
    """Unsuspend all symbols."""
    repo = _resolve_store(store)
    raw_val = await repo.get_config_value("suspended_symbols", tx=session)
    if not raw_val:
        return []
    try:
        current = json.loads(raw_val)
        cleared_symbols = [str(s.get("symbol")) for s in current if s.get("symbol")]
        await repo.upsert_config_value("suspended_symbols", json.dumps([]), commit=True, tx=session)
        logger.info(f"[PaperTracker] All symbols unsuspended: {cleared_symbols}")
        return cleared_symbols
    except Exception as e:
        logger.error(f"Failed to unsuspend all: {e}")
        return []


async def get_streak_status(
    session: object,
    symbol: str,
    settings: Optional[dict[str, Any]] = None,
    strategy_id: Optional[str] = None,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    """Return consecutive loss streak and suspension state for `symbol`."""
    repo = _resolve_store(store)
    sym_norm = _normalize_symbol(symbol)
    strat_norm = _normalize_strategy_id(strategy_id)
    sym_candidates = list(dict.fromkeys([s for s in (symbol, symbol.strip().upper(), sym_norm) if s]))

    recent = await repo.list_closed_trades(
        symbol_candidates=sym_candidates,
        strategy_id=strat_norm,
        exit_reasons=("sl_hit", "tp_hit"),
        limit=5,
        tx=session,
    )

    consecutive_losses = 0
    for trade in recent:
        if trade.exit_reason == "sl_hit":
            consecutive_losses += 1
        else:
            break

    suspended_list = await get_suspended_symbols(session, store=repo, strategy_id=strat_norm)
    norm_suspended = {_normalize_symbol(s) for s in suspended_list}
    is_suspended = sym_norm in norm_suspended or "*" in suspended_list

    from monika.core.config.trading_mode import resolve_trading_mode

    streak_policy = resolve_trading_mode(settings).streak_loss_policy

    return {
        "symbol": sym_norm,
        "consecutive_losses": consecutive_losses,
        "is_suspended": is_suspended,
        "streak_policy": streak_policy,
    }


async def check_recent_streak(
    session: object,
    lookback: int = 5,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
    notification_port: Optional[NotificationPort] = None,
) -> dict[str, Any]:
    """Detect sudden losing streaks across recent closed paper trades."""
    repo = _resolve_store(store)
    recent = await repo.list_closed_trades(exit_reasons=("sl_hit", "tp_hit"), limit=lookback, tx=session)

    if len(recent) < lookback:
        return {"streak_data": "insufficient", "count": len(recent)}

    losses = [r for r in recent if r.exit_reason == "sl_hit"]
    wins = [r for r in recent if r.exit_reason == "tp_hit"]
    recent_wr = len(wins) / len(recent) * 100.0

    result: dict[str, Any] = {
        "lookback": lookback,
        "recent_win_rate": recent_wr,
        "recent_wins": len(wins),
        "recent_losses": len(losses),
        "alert_triggered": len(losses) >= lookback - 1,
    }

    if result["alert_triggered"]:
        msg = (
            "<b>● LOSING STREAK DETECTED</b>\n"
            f"Last {lookback} trades: {len(losses)} losses, {len(wins)} wins\n"
            f"Recent win rate: {recent_wr:.0f}%\n"
            "Consider pausing and reviewing recent analyses."
        )
        try:
            from monika.core.container import resolve_port

            notif = resolve_port("notification_port", NotificationPort, notification_port)
            await notif.send_critical(msg)
        except Exception as exc:
            logger.debug("Critical suspension alert delivery skipped: %s", exc)

    return result
