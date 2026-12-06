# ==============================================================================
# File: analysis/tools/handlers/trade_intel/_condition_trigger_helpers.py
# ==============================================================================

"""Handlers & fail-closed bracket/event validators for P6 indicator alerts & event rules."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import math
from typing import Any, Dict, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.handlers.trade_intel.base import logger
from monika.application.analysis.tools.registry import register_tool
from monika.application.services.custom_indicator_service import (
    CustomIndicatorService,
    normalize_indicator_slug,
)
from monika.core.risk.ev_rr_policy import resolve_effective_min_rr, to_positive_decimal
from monika.domain.ports.service_market_store_port import ServiceMarketStorePort
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort

_ALLOWED_INDICATOR_CONDITIONS = frozenset({"above", "below", "cross_above", "cross_below"})
_ALLOWED_INDICATOR_ACTIONS = frozenset({"notify_only", "propose_reanalysis", "preplanned_order"})
_ALLOWED_EVENT_ACTIONS = frozenset(
    {"notify_only", "block_new_entries", "tighten_sl_to_be", "close_exposed", "propose_reanalysis"}
)


def _trade_store() -> ToolTradeIntelStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_trade_intel_store", ToolTradeIntelStorePort)


def validate_preplanned_bracket_fail_closed(
    preplanned: Any,
    settings: Optional[dict[str, Any]] = None,
) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """Validate optional trigger preplanned order geometry and minimum R:R ratio via pure Decimal."""
    if not isinstance(preplanned, dict) or not preplanned:
        return None, "preplanned_order dict is required when action_on_trigger='preplanned_order'."

    direction = str(preplanned.get("direction") or "").strip().lower()
    if direction not in ("buy", "sell"):
        return None, f"Invalid preplanned_order.direction '{direction}' (must be 'buy' or 'sell')."

    entry = to_positive_decimal(preplanned.get("entry_price"))
    sl = to_positive_decimal(preplanned.get("stop_loss"))
    tp = to_positive_decimal(preplanned.get("take_profit"))
    if entry is None or sl is None or tp is None:
        return None, "preplanned_order requires finite strictly positive entry_price, stop_loss, and take_profit."

    if direction == "buy" and not (sl < entry < tp):
        return None, "Buy preplanned_order requires stop_loss < entry_price < take_profit."
    if direction == "sell" and not (tp < entry < sl):
        return None, "Sell preplanned_order requires take_profit < entry_price < stop_loss."

    sl_dist = abs(entry - sl)
    tp_dist = abs(tp - entry)
    rr = tp_dist / sl_dist
    min_rr = resolve_effective_min_rr(settings)
    if rr < min_rr:
        return None, f"Rejected fail-closed: preplanned_order R:R {rr:.2f} < minimum {min_rr:.2f}."

    cleaned = dict(preplanned)
    cleaned.update(
        {
            "direction": direction,
            "entry_price": float(entry),
            "stop_loss": float(sl),
            "take_profit": float(tp),
            "rr_ratio": float(round(rr, 4)),
        }
    )
    return cleaned, None


async def handle_create_indicator_alert_impl(
    args: dict,
    session: Optional[Any] = None,
    executor: Optional[Any] = None,
    **kwargs: Any,
) -> dict:
    """Validate and persist a causal indicator alert trigger (`trigger_type='indicator'`)."""
    symbol = str(args.get("symbol") or "").strip().upper().replace("/", "")
    indicator = str(args.get("indicator") or "").strip()
    timeframe = str(args.get("timeframe") or "H1").strip().upper()
    condition = str(args.get("condition") or "above").strip().lower()
    action_on_trigger = str(args.get("action_on_trigger") or "notify_only").strip().lower()
    raw_threshold = args.get("threshold")
    note = str(args.get("note") or "").strip()

    if not symbol or not indicator:
        return {"status": "rejected", "error": "symbol and indicator are required."}
    if condition not in _ALLOWED_INDICATOR_CONDITIONS:
        return {"status": "rejected", "error": f"Unsupported indicator condition '{condition}'."}
    if action_on_trigger not in _ALLOWED_INDICATOR_ACTIONS:
        return {"status": "rejected", "error": f"Unsupported action_on_trigger '{action_on_trigger}'."}
    if isinstance(raw_threshold, bool) or raw_threshold is None:
        return {"status": "rejected", "error": "Finite numeric threshold is required."}
    try:
        threshold = float(raw_threshold)
    except TypeError, ValueError:
        return {"status": "rejected", "error": f"Invalid threshold '{raw_threshold}'."}
    if not math.isfinite(threshold):
        return {"status": "rejected", "error": "threshold must be finite (NaN/Inf rejected)."}

    raw_ttl = args.get("ttl_hours")
    try:
        ttl_hours = 168 if raw_ttl is None else int(raw_ttl)
    except TypeError, ValueError:
        return {"status": "rejected", "error": "Invalid ttl_hours integer."}
    if ttl_hours <= 0:
        return {"status": "rejected", "error": "ttl_hours must be > 0."}

    if indicator.lower().startswith("custom:"):
        slug = normalize_indicator_slug(indicator.split(":", 1)[1])
        try:
            item = await CustomIndicatorService.get_indicator(slug)
        except Exception:
            item = None
        if item is not None:
            if not bool(item.get("is_active", True)) or str(item.get("validation_status") or "").lower() == "rejected":
                return {
                    "status": "rejected",
                    "error": f"Custom indicator '{slug}' is inactive or failed Quantitative Fortress validation.",
                }

    settings = getattr(executor, "settings", None)
    preplanned = args.get("preplanned_order")
    cleaned_order: Optional[dict[str, Any]] = None
    if action_on_trigger == "preplanned_order" or preplanned is not None:
        cleaned_order, bracket_err = validate_preplanned_bracket_fail_closed(preplanned, settings=settings)
        if bracket_err is not None:
            return {"status": "rejected", "error": bracket_err}
        action_on_trigger = "preplanned_order"

    now_utc = clock.now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    payload: dict[str, Any] = {
        "symbol": symbol,
        "indicator": indicator,
        "timeframe": timeframe,
        "condition": condition,
        "threshold": threshold,
        "action_on_trigger": action_on_trigger,
        "trigger_reanalysis": action_on_trigger == "propose_reanalysis",
        "is_user_alert": True,
        "ttl_hours": ttl_hours,
        "note": note,
    }
    if cleaned_order is not None:
        payload["preplanned_order"] = cleaned_order

    store = _trade_store()
    if session is None:
        async with store.open_tx() as tx:
            trig: Any = await store.create_price_alert_trigger(
                tx=tx,
                condition_json=json.dumps(payload),
                created_at=now_utc,
                trigger_type="indicator",
            )
    else:
        trig = await store.create_price_alert_trigger(
            tx=session,
            condition_json=json.dumps(payload),
            created_at=now_utc,
            trigger_type="indicator",
        )

    return {
        "status": "success",
        "trigger_id": getattr(trig, "id", None),
        "trigger_type": "indicator",
        "symbol": symbol,
        "indicator": indicator,
        "timeframe": timeframe,
        "condition": condition,
        "threshold": threshold,
        "action_on_trigger": action_on_trigger,
        "message": f"Indicator alert armed: {symbol} {timeframe} {indicator} {condition} {threshold}.",
    }


def _parse_iso_utc(raw: object) -> Optional[datetime]:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
    except ValueError, TypeError:
        return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


async def _resolve_event_from_calendar(
    *,
    keyword: str,
    currency: Optional[str],
    now_utc: datetime,
    tx: object,
) -> tuple[Optional[str], Optional[datetime]]:
    from monika.application.bootstrap import resolve_port

    try:
        market_store = resolve_port("service_market_store", ServiceMarketStorePort)
        currencies = [currency.upper()] if currency else None
        events = await market_store.list_upcoming_calendar_events(
            as_of=now_utc,
            currencies=currencies,
            limit=30,
            tx=tx,
        )
    except Exception as exc:
        logger.debug("Calendar lookup failed for schedule_event_rule: %s", exc)
        return None, None

    kw_low = keyword.lower().strip()
    for ev in events or []:
        title = str(ev.get("event_name") or "")
        if kw_low and kw_low not in title.lower():
            continue
        ev_time = ev.get("event_time")
        parsed = ev_time if isinstance(ev_time, datetime) else _parse_iso_utc(ev_time)
        if parsed is not None:
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return title, parsed.astimezone(timezone.utc)
    return None, None


async def handle_schedule_event_rule_impl(
    args: dict,
    session: Optional[Any] = None,
    executor: Optional[Any] = None,
    **kwargs: Any,
) -> dict:
    """Validate and persist a time-relative macro/event protection or reanalysis rule."""
    keyword = str(args.get("event_keyword") or args.get("event_title") or "").strip()
    currency = str(args.get("currency") or "").strip().upper() or None
    action_on_trigger = str(args.get("action_on_trigger") or "block_new_entries").strip().lower()
    if action_on_trigger not in _ALLOWED_EVENT_ACTIONS:
        return {"status": "rejected", "error": f"Unsupported event rule action '{action_on_trigger}'."}

    raw_offset = args.get("offset_minutes")
    raw_duration = args.get("blackout_duration_minutes")
    try:
        offset_minutes = -30 if raw_offset is None else int(raw_offset)
        duration_mins = 45 if raw_duration is None else int(raw_duration)
    except TypeError, ValueError:
        return {"status": "rejected", "error": "offset_minutes and blackout_duration_minutes must be integers."}
    if duration_mins <= 0:
        return {"status": "rejected", "error": "blackout_duration_minutes must be > 0."}

    raw_symbols = args.get("symbols")
    symbols: list[str] = (
        [str(s).strip().upper().replace("/", "") for s in raw_symbols if str(s).strip()]
        if isinstance(raw_symbols, list)
        else []
    )
    now_utc = clock.now()
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)

    event_dt = _parse_iso_utc(args.get("event_time"))
    event_title = keyword or "Scheduled Macro Event"
    store = _trade_store()

    async def _persist(active_tx: object) -> dict:
        nonlocal event_dt, event_title
        if event_dt is None and keyword:
            found_title, found_dt = await _resolve_event_from_calendar(
                keyword=keyword,
                currency=currency,
                now_utc=now_utc,
                tx=active_tx,
            )
            if found_dt is not None:
                event_dt = found_dt
                event_title = found_title or event_title
        if event_dt is None:
            return {
                "status": "rejected",
                "error": "No valid UTC event_time provided or matching upcoming calendar event found.",
            }
        expiry_dt = event_dt + timedelta(minutes=duration_mins)
        if now_utc > expiry_dt:
            return {"status": "rejected", "error": "Event window has already expired."}

        payload = {
            "event_title": event_title,
            "event_keyword": keyword,
            "event_time": event_dt.isoformat(),
            "offset_minutes": offset_minutes,
            "blackout_duration_minutes": duration_mins,
            "action_on_trigger": action_on_trigger,
            "symbols": symbols,
            "only_profit": bool(args.get("only_profit", True)),
            "is_user_alert": True,
            "note": str(args.get("note") or "").strip(),
        }
        trig: Any = await store.create_price_alert_trigger(
            tx=active_tx,
            condition_json=json.dumps(payload),
            created_at=now_utc,
            trigger_type="event_rule",
        )
        return {
            "status": "success",
            "trigger_id": getattr(trig, "id", None),
            "trigger_type": "event_rule",
            "event_title": event_title,
            "event_time": event_dt.isoformat(),
            "offset_minutes": offset_minutes,
            "action_on_trigger": action_on_trigger,
            "symbols": symbols,
            "message": f"Event rule armed: '{event_title}' ({action_on_trigger} @ offset {offset_minutes}m).",
        }

    if session is None:
        async with store.open_tx() as tx:
            return await _persist(tx)
    return await _persist(session)


@register_tool(
    "create_indicator_alert",
    aliases=["indicator_alert"],
    category="EXECUTION",
    parallel_safe=False,
)
class CreateIndicatorAlertHandler(ToolHandler):
    """ToolHandler for `create_indicator_alert`."""

    name = "create_indicator_alert"
    category = "EXECUTION"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs: Any) -> Any:
        return await handle_create_indicator_alert_impl(args, session=session, executor=executor, **kwargs)


@register_tool(
    "schedule_event_rule",
    aliases=["event_rule"],
    category="EXECUTION",
    parallel_safe=False,
)
class ScheduleEventRuleHandler(ToolHandler):
    """ToolHandler for `schedule_event_rule`."""

    name = "schedule_event_rule"
    category = "EXECUTION"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs: Any) -> Any:
        return await handle_schedule_event_rule_impl(args, session=session, executor=executor, **kwargs)


__all__ = [
    "CreateIndicatorAlertHandler",
    "ScheduleEventRuleHandler",
    "handle_create_indicator_alert_impl",
    "handle_schedule_event_rule_impl",
    "validate_preplanned_bracket_fail_closed",
]
