"""NYSE trading-day force-close expiry, unconditional calendar blackout & penta cognitive audit helpers."""

from __future__ import annotations

import asyncio
from collections.abc import Collection
from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Any, Mapping, Optional
from zoneinfo import ZoneInfo

from monika.core.validation.market_calendar import is_nyse_holiday
from monika.domain.market.currency_utils import get_symbol_currencies
from monika.domain.market.instrument_identity import EQUITY_YAHOO_TICKER_MAP, canonical_symbol
from monika.domain.ports.analysis_repository import get_analysis_data_port
from monika.domain.ports.macro_data_port import get_macro_data_port

logger = logging.getLogger("TradingAgent.EdgeCalendarAndExpiry")

_NY_TZ = ZoneInfo("America/New_York")
_EQUITY_SLEEVES: frozenset[str] = frozenset(
    {"connors_rsi2_equity", "equity_intraday_gap_fade", "equity_gap_fade_bear_short"}
)
_MACRO_SENSITIVE_SLEEVES: frozenset[str] = frozenset(
    {"index_ibs_pullback", "metals_donchian_trend", "london_gold_breakout", "fx_yield_carry_jpy"}
)
_BLACKOUT_CURRENCIES: frozenset[str] = frozenset({"USD", "JPY", "EUR", "GBP", "AUD", "CAD", "CHF", "NZD"})
_TIER1_MACRO_KEYWORDS: tuple[str, ...] = (
    "FOMC",
    "FED ",
    "FEDERAL RESERVE",
    "INTEREST RATE",
    "RATE DECISION",
    "CPI",
    "CONSUMER PRICE",
    "NON-FARM",
    "NONFARM",
    "NFP",
    "PAYROLL",
    "PCE",
    "POWELL",
    "ECB",
    "BOE",
    "BOJ",
    "RBA",
    "BOC",
    "SNB",
    "RBNZ",
    "GDP",
    "UNEMPLOYMENT",
)


def compute_nyse_trading_day_force_close_utc(opened_utc: datetime, max_hold_trading_days: int) -> datetime:
    """Compute 15:55 America/New_York on the N-th NYSE trading day after ``opened_utc``, in UTC."""
    base_utc = (
        opened_utc.astimezone(timezone.utc)
        if opened_utc.tzinfo is not None
        else opened_utc.replace(tzinfo=timezone.utc)
    )
    cur_date = base_utc.astimezone(_NY_TZ).date()
    target_days = max(1, int(max_hold_trading_days))
    counted = 0
    while counted < target_days:
        cur_date = cur_date + timedelta(days=1)
        if cur_date.weekday() < 5 and not is_nyse_holiday(cur_date):
            counted += 1
    close_ny = datetime(cur_date.year, cur_date.month, cur_date.day, 15, 55, tzinfo=_NY_TZ)
    return close_ny.astimezone(timezone.utc)


def compute_force_close_fire_at_iso(
    *,
    now_utc: datetime,
    max_hold_minutes: float,
    meta: Mapping[str, Any] | None,
) -> str:
    """Resolve ISO UTC timestamp for force_close trigger, using NYSE trading days when configured."""
    raw_td = meta.get("max_hold_trading_days") if isinstance(meta, Mapping) else None
    if raw_td is None and isinstance(meta, Mapping):
        ov = meta.get("trailing_override")
        if isinstance(ov, Mapping):
            raw_td = ov.get("max_hold_trading_days")
    if isinstance(raw_td, (int, float)) and not isinstance(raw_td, bool) and int(raw_td) > 0:
        return compute_nyse_trading_day_force_close_utc(now_utc, int(raw_td)).isoformat()
    return (now_utc + timedelta(minutes=float(max_hold_minutes))).isoformat()


def compute_leg_force_close_iso(now_utc: datetime, leg: Any) -> str:
    """Compute force_close ISO UTC timestamp directly from an EdgeSignal leg."""
    return compute_force_close_fire_at_iso(
        now_utc=now_utc,
        max_hold_minutes=float(getattr(leg, "max_hold_minutes", 0.0) or 0.0),
        meta=getattr(leg, "meta", None),
    )


def _extract_equity_match_tokens(symbol: str) -> tuple[str, ...]:
    canon = canonical_symbol(symbol).upper()
    yahoo = EQUITY_YAHOO_TICKER_MAP.get(canon, canon).upper()
    return tuple(dict.fromkeys(tok for tok in (canon, yahoo) if tok))


async def check_deterministic_calendar_blackout(
    session: Any,
    *,
    symbol: str,
    strategy_id: str,
    now_utc: datetime,
    macro_port: Any = None,
    require_port: bool = True,
) -> tuple[bool, str]:
    """Fail-closed DB EconomicCalendar blackout (EQ_EARN ±24h equities; Tier-1 USD macro ±2h metals/indices)."""
    strat_key = str(strategy_id or "").strip().lower()
    is_equity = strat_key in _EQUITY_SLEEVES
    is_macro_sensitive = strat_key in _MACRO_SENSITIVE_SLEEVES or strat_key.startswith(("custom_", "sat_", "alpha_"))
    if not is_equity and not is_macro_sensitive:
        return False, ""

    eff_port = macro_port if macro_port is not None else (get_macro_data_port(session) if require_port else None)
    if eff_port is None:
        return True, "calendar_blackout_unverifiable: macro_data_port unavailable (fail-closed)"

    utc_now = now_utc.astimezone(timezone.utc) if now_utc.tzinfo is not None else now_utc.replace(tzinfo=timezone.utc)
    try:
        if is_equity:
            events = await eff_port.get_economic_calendar(
                start_time=utc_now - timedelta(hours=24),
                end_time=utc_now + timedelta(hours=24),
                currencies=["EQ_EARN"],
            )
            tokens = _extract_equity_match_tokens(symbol)
            for ev in events or []:
                ev_name = str(ev.get("event_name") or "").upper()
                if any(re.search(rf"\b{re.escape(tok)}\b", ev_name) for tok in tokens):
                    return True, f"EQ_EARN blackout ±24h ({ev.get('event_name')})"
        if is_macro_sensitive:
            matched_ccys = list(dict.fromkeys(c for c in get_symbol_currencies(symbol) if c in _BLACKOUT_CURRENCIES))
            query_ccys = matched_ccys or ["USD"]
            events = await eff_port.get_economic_calendar(
                start_time=utc_now - timedelta(hours=2),
                end_time=utc_now + timedelta(hours=2),
                currencies=query_ccys,
                impacts=["high", "High", "HIGH"],
            )
            for ev in events or []:
                ev_name = str(ev.get("event_name") or "")
                ev_upper = ev_name.upper()
                if any(kw in ev_upper for kw in _TIER1_MACRO_KEYWORDS):
                    return True, f"Tier-1 {'/'.join(query_ccys)} macro blackout ±2h ({ev_name})"
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(
            "[CalendarBlackout] Fail-closed blackout due to DB/port error on %s (%s): %s",
            symbol,
            strategy_id,
            exc,
        )
        return True, f"calendar_blackout_unverifiable: {type(exc).__name__} (fail-closed)"
    return False, ""


async def run_penta_calendar_and_cognitive_audit(
    runner: Any,
    session: Any,
    *,
    sig: Any,
    vals: Mapping[str, Any],
    sig_meta: dict[str, Any],
    now_utc: datetime,
    penta_sleeves: Collection[str],
    cognitive_auditor_cfg: Optional[Mapping[str, Any]] = None,
) -> tuple[bool, Optional[dict[str, Any]]]:
    """Run unconditional calendar blackout followed by optional cognitive audit for penta sleeves.

    Returns `(blocked, cognitive_audit_meta)` where `blocked=True` suppresses trade materialization.
    """
    if sig.strategy_id not in penta_sleeves:
        return False, None

    blk_blocked, blk_reason = await check_deterministic_calendar_blackout(
        session,
        symbol=sig.symbol,
        strategy_id=sig.strategy_id,
        now_utc=now_utc,
    )
    if blk_blocked:
        logger.info("[%s] %s blocked by deterministic calendar blackout: %s", sig.strategy_id, sig.symbol, blk_reason)
        return True, None

    analysis_cfg = (runner.settings or {}).get("analysis", {})
    cog_cfg = (
        cognitive_auditor_cfg
        if isinstance(cognitive_auditor_cfg, Mapping)
        else (analysis_cfg.get("cognitive_auditor") if isinstance(analysis_cfg, dict) else None)
    )
    zoma_cfg = analysis_cfg.get("zoma_visual_auditor") if isinstance(analysis_cfg, dict) else None
    cog_enabled = (
        bool(cog_cfg.get("enabled"))
        if isinstance(cog_cfg, dict) and cog_cfg.get("enabled") is not None
        else (bool(zoma_cfg.get("enabled", True)) if isinstance(zoma_cfg, dict) else True)
    )
    is_e8 = sig.strategy_id == "equity_gap_fade_bear_short"
    if not cog_enabled and not is_e8:
        return False, None

    from monika.application.analysis.council.cognitive_strategy_auditor import (
        audit_edge_candidate,
        resolve_cognitive_track,
    )

    gw = getattr(runner, "model_gateway", None)
    if gw is None:
        try:
            from monika.core.container import resolve_port
            from monika.domain.ports.model_provider_port import ModelProviderGatewayPort

            gw = resolve_port("model_provider_port", ModelProviderGatewayPort)
        except Exception:
            gw = None

    macro_brief_payload: Optional[dict[str, Any]] = None
    macro_port = get_macro_data_port(session)
    if macro_port is not None:
        try:
            macro_brief_payload = await macro_port.get_latest_fundamental_brief(as_of=now_utc)
        except Exception:
            macro_brief_payload = None

    track = resolve_cognitive_track(sig.strategy_id)
    bars_by_tf: Optional[dict[str, Any]] = None
    recent_symbol_news: list[dict[str, Any]] = []
    ana_port = get_analysis_data_port(session)
    if ana_port is not None:
        if track == "track2_multimodal":
            bars_by_tf = {}
            for tf_n, lim_n in (("D1", 260), ("H4", 55), ("H1", 55), ("M15", 55)):
                try:
                    tf_rows = await ana_port.get_ohlcv_bars(sig.symbol, tf_n, limit=lim_n, as_of=now_utc)
                    if tf_rows:
                        bars_by_tf[tf_n] = tf_rows
                except Exception as exc:
                    logger.debug("Edge strategy OHLCV bar load skipped for %s/%s: %s", sig.symbol, tf_n, exc)
        else:
            try:
                recent_symbol_news = await ana_port.get_recent_symbol_news(
                    sig.symbol,
                    since_utc=now_utc - timedelta(hours=48),
                    as_of=now_utc,
                    limit=5,
                )
            except Exception as exc:
                logger.debug("Edge strategy symbol news load skipped for %s: %s", sig.symbol, exc)

    cognitive_audit_meta = await audit_edge_candidate(
        {
            "symbol": sig.symbol,
            "strategy_id": sig.strategy_id,
            "direction": str(sig.direction or "").upper(),
            "entry_price": vals["entry_price"],
            "stop_loss": vals["stop_loss"],
            "take_profit": vals["take_profit"],
            "rationale": sig.rationale,
            "meta": sig_meta,
        },
        settings=runner.settings,
        model_gateway=gw,
        macro_brief=macro_brief_payload,
        bars_by_tf=bars_by_tf,
        telemetry=sig_meta,
        recent_symbol_news=recent_symbol_news,
        as_of=now_utc,
        require_cognitive_approval=is_e8,
    )
    sig.meta["cognitive_audit"] = cognitive_audit_meta
    logger.debug(
        "[%s] %s cognitive_audit status=%s approved=%s track=%s",
        sig.strategy_id,
        sig.symbol,
        cognitive_audit_meta.get("status"),
        cognitive_audit_meta.get("approved", True),
        cognitive_audit_meta.get("track"),
    )
    if not cognitive_audit_meta.get("approved", True):
        logger.info(
            "[%s] %s vetoed by cognitive auditor (%s): %s",
            sig.strategy_id,
            sig.symbol,
            cognitive_audit_meta.get("track"),
            cognitive_audit_meta.get("rationale"),
        )
        return True, cognitive_audit_meta
    return False, cognitive_audit_meta


__all__ = [
    "check_deterministic_calendar_blackout",
    "compute_force_close_fire_at_iso",
    "compute_leg_force_close_iso",
    "compute_nyse_trading_day_force_close_utc",
    "run_penta_calendar_and_cognitive_audit",
]
