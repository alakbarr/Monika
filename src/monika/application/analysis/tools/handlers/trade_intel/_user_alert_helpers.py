"""Enhanced user alert helpers (7-day TTL, indicator alerts, pre-news shield)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool
from monika.domain.ports import get_default_risk_data_provider
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort

_HIGH_IMPACT_KEYWORDS = ("CPI", "NFP", "FOMC", "NON-FARM", "PAYROLL", "FED", "INTEREST RATE")


def _store() -> ToolTradeIntelStorePort:
    from monika.core.container import resolve_port

    return resolve_port("tool_trade_intel_store", ToolTradeIntelStorePort)


def _clamp_ttl_hours(raw_ttl: Any) -> float:
    val = 168.0 if raw_ttl is None else float(raw_ttl)
    return max(1.0, min(720.0, val))


async def handle_create_price_alert_impl(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs: Any
) -> dict:
    """Create a 7-day (configurable 1-720h) price or indicator alert."""
    effective_session = session or getattr(executor, "session", None)
    symbol = (args.get("symbol") or getattr(executor, "symbol", "") or "").strip().upper().replace("/", "")
    indicator = str(args.get("indicator") or "").strip().lower()
    raw_level = args.get("price_level") if args.get("price_level") is not None else args.get("threshold")
    price_level = float(raw_level or 0.0)
    condition = str(args.get("condition") or "above").lower()
    if indicator == "close_above":
        condition = "above"
    elif indicator == "close_below":
        condition = "below"

    if not symbol or price_level <= 0:
        return {"error": "Valid symbol and positive price_level are required"}
    if not effective_session:
        return {"status": "no_session"}

    ttl_hours = _clamp_ttl_hours(args.get("expires_in_hours"))
    trigger_reanalysis = bool(args.get("trigger_reanalysis", False))
    timeframe = str(args.get("timeframe") or "H1").upper()
    note = args.get("note") or "Ad-hoc user price alert"

    payload: dict[str, Any] = {
        "symbol": symbol,
        "price": price_level,
        "target_price": price_level,
        "direction": condition,
        "condition": condition,
        "is_user_alert": True,
        "expires_in_hours": ttl_hours,
        "trigger_reanalysis": trigger_reanalysis,
        "note": note,
    }
    if indicator and indicator not in ("close_above", "close_below"):
        payload["indicator"] = indicator
        payload["indicator_name"] = indicator.upper()
        payload["timeframe"] = timeframe
        payload["threshold"] = price_level

    trigger: Any = await _store().create_price_alert_trigger(
        tx=effective_session,
        condition_json=json.dumps(payload),
        created_at=clock.now(),
    )
    if "indicator" in payload and hasattr(trigger, "trigger_type"):
        trigger.trigger_type = "indicator"

    return {
        "status": "created",
        "trigger_id": trigger.id,
        "symbol": symbol,
        "condition": condition,
        "price_level": price_level,
        "expires_in_hours": ttl_hours,
        "trigger_reanalysis": trigger_reanalysis,
        "message": f"Price alert #{trigger.id} berhasil dibuat untuk {symbol} ({condition} {price_level}, TTL {ttl_hours:.0f}j)",
    }


def _is_high_impact_event(ev: dict[str, Any]) -> bool:
    impact = str(ev.get("impact") or ev.get("importance") or "").lower()
    title = str(ev.get("title") or ev.get("event") or ev.get("name") or "").upper()
    return impact == "high" or any(kw in title for kw in _HIGH_IMPACT_KEYWORDS)


async def handle_schedule_pre_news_shield(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs: Any
) -> dict:
    """Schedule pre_news_shield DB triggers or build blackout schedules from explicit event lists."""
    effective_session = session or getattr(executor, "session", None)
    if isinstance(args, dict) and "events" in args:
        from monika.application.analysis.tools.handlers.mt5_trader_toolkit import (
            handle_schedule_pre_news_shield as _build_shield_windows,
        )

        res = await _build_shield_windows(args, session=effective_session, **kwargs)
        if res.get("status") == "success" and effective_session:
            raw_windows = res.get("windows")
            windows_list = raw_windows if isinstance(raw_windows, list) else []
            persisted: list[dict[str, Any]] = []
            for win in windows_list:
                if not isinstance(win, dict):
                    continue
                cond = {
                    "pre_news_shield": True,
                    "is_user_alert": True,
                    "symbol": ",".join(win.get("affected_symbols") or []) or str(win.get("currency") or "USD"),
                    "event_title": str(win.get("title") or "High Impact News"),
                    "event_time": str(win.get("event_utc") or ""),
                    "lead_minutes": max(1, int(float(args.get("minutes_before") or 30))),
                    "action_mode": str(win.get("action_mode") or "block_new_entries"),
                }
                trigger: Any = await _store().create_price_alert_trigger(
                    tx=effective_session,
                    condition_json=json.dumps(cond),
                    created_at=clock.now(),
                )
                if hasattr(trigger, "trigger_type"):
                    trigger.trigger_type = "pre_news_shield"
                persisted.append({"trigger_id": trigger.id, "event_title": cond["event_title"]})
            res["persisted_triggers"] = persisted
        return res

    if not effective_session:
        return {"status": "no_session"}

    lead_minutes = max(1, int(float(args.get("lead_minutes") or 30)))
    symbol = (args.get("symbol") or getattr(executor, "symbol", "") or "").strip().upper().replace("/", "")
    explicit_time = args.get("event_time")
    explicit_title = args.get("event_title")

    events: list[dict[str, Any]] = []
    if explicit_time and explicit_title:
        events = [{"title": str(explicit_title), "event_time": str(explicit_time), "impact": "high"}]
    else:
        now = clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        lookahead_h = max(1.0, float(args.get("lookahead_hours") or 48.0))
        provider = get_default_risk_data_provider(session=effective_session)
        raw_events = await provider.get_economic_calendar_events(
            now, now + timedelta(hours=lookahead_h), session=effective_session
        )
        events = [ev for ev in raw_events if isinstance(ev, dict) and _is_high_impact_event(ev)]

    if not events:
        return {"status": "no_events", "created": 0, "triggers": []}

    created_triggers: list[dict[str, Any]] = []
    for ev in events:
        ev_time = ev.get("event_time") or ev.get("time") or ev.get("timestamp")
        ev_title = ev.get("title") or ev.get("event") or ev.get("name") or "High-Impact Event"
        if isinstance(ev_time, datetime):
            ev_time = ev_time.isoformat()
        cond = {
            "pre_news_shield": True,
            "is_user_alert": True,
            "symbol": symbol or str(ev.get("currency") or "USD"),
            "event_title": str(ev_title),
            "event_time": str(ev_time),
            "lead_minutes": lead_minutes,
        }
        trigger: Any = await _store().create_price_alert_trigger(
            tx=effective_session,
            condition_json=json.dumps(cond),
            created_at=clock.now(),
        )
        if hasattr(trigger, "trigger_type"):
            trigger.trigger_type = "pre_news_shield"
        created_triggers.append({"trigger_id": trigger.id, "event_title": str(ev_title), "event_time": str(ev_time)})

    return {
        "status": "created",
        "created": len(created_triggers),
        "lead_minutes": lead_minutes,
        "triggers": created_triggers,
    }


@register_tool(
    "schedule_pre_news_shield",
    aliases=["pre_news_shield"],
    category="EXECUTION",
    parallel_safe=False,
)
class SchedulePreNewsShieldHandler(ToolHandler):
    name = "schedule_pre_news_shield"
    category = "EXECUTION"
    parallel_safe = False

    async def execute(
        self, args: Dict[str, Any], session: Any = None, executor: Optional[Any] = None, **kwargs: Any
    ) -> Any:
        return await handle_schedule_pre_news_shield(args, session=session, executor=executor, **kwargs)
