# ==============================================================================
# File: application/scheduler/_condition_event_rules.py
# ==============================================================================

"""Causal indicator condition & macro/event rule evaluators for TriggerChecker."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import math
from typing import Any, Optional, Sequence

from monika.application.services.custom_indicator_sandbox import run_custom_indicator_confined
from monika.application.services.custom_indicator_service import (
    CustomIndicatorService,
    normalize_indicator_slug,
    normalize_render_mode,
)
from monika.core.config.strategy_profiles import is_classic_stage2_disabled
from monika.domain.indicators.custom_indicator_validator import normalize_ohlcv_frame
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.service_market_store_port import ServiceMarketStorePort

logger = logging.getLogger("TradingAgent.TriggerChecker")


def _ensure_utc(dt: datetime) -> datetime:
    """Return timezone-aware UTC datetime."""
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def _parse_utc_timestamp(raw_ts: object) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp string or datetime into UTC."""
    if isinstance(raw_ts, datetime):
        return _ensure_utc(raw_ts)
    if not raw_ts:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw_ts).strip().replace("Z", "+00:00"))
    except ValueError, TypeError:
        return None
    return _ensure_utc(parsed)


def _parse_condition_dict(trigger: Any) -> dict[str, Any]:
    raw = getattr(trigger, "condition_json", None)
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str):
        try:
            loaded = json.loads(raw)
            return dict(loaded) if isinstance(loaded, dict) else {}
        except ValueError, TypeError:
            return {}
    return {}


def _extract_finite_tail(values: Sequence[float] | Any) -> tuple[Optional[float], Optional[float]]:
    """Extract strictly causal `(prev, curr)` from trailing finite scalar values."""
    finite_vals: list[float] = []
    for raw in list(values or []):
        if isinstance(raw, bool):
            continue
        try:
            val = float(raw)
        except TypeError, ValueError:
            continue
        if math.isfinite(val):
            finite_vals.append(val)
    if not finite_vals:
        return None, None
    curr = finite_vals[-1]
    prev = finite_vals[-2] if len(finite_vals) >= 2 else None
    return prev, curr


def _compute_causal_builtin_series(
    indicator_name: str, closes: list[float], highs: list[float], lows: list[float]
) -> tuple[Optional[float], Optional[float]]:
    """Compute causal trailing `(prev, curr)` for core built-in indicator keys from OHLCV history."""
    upper = indicator_name.strip().upper()
    if len(closes) < 2:
        return None, None

    def _ema(seq: list[float], period: int) -> list[float]:
        k = 2.0 / (period + 1.0)
        out = [seq[0]]
        for x in seq[1:]:
            out.append(x * k + out[-1] * (1.0 - k))
        return out

    if upper.startswith("SMA"):
        parts = upper.split("_")
        period = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 20
        period = max(2, min(period, len(closes)))
        if len(closes) <= period:
            return None, sum(closes[-period:]) / period
        curr = sum(closes[-period:]) / period
        prev = sum(closes[-period - 1 : -1]) / period
        return prev, curr

    if upper.startswith("EMA"):
        parts = upper.split("_")
        period = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 20
        ema_vals = _ema(closes, max(2, period))
        return ema_vals[-2], ema_vals[-1]

    if upper.startswith("RSI"):
        parts = upper.split("_")
        period = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 14
        period = max(2, period)
        if len(closes) < period + 2:
            return None, None

        def _rsi_at(slice_closes: list[float]) -> float:
            gains = 0.0
            losses = 0.0
            window = slice_closes[-(period + 1) :]
            for idx in range(1, len(window)):
                diff = window[idx] - window[idx - 1]
                if diff >= 0:
                    gains += diff
                else:
                    losses += -diff
            avg_g = gains / period
            avg_l = losses / period
            if avg_l <= 0.0:
                return 100.0 if avg_g > 0 else 50.0
            rs = avg_g / avg_l
            return 100.0 - (100.0 / (1.0 + rs))

        return _rsi_at(closes[:-1]), _rsi_at(closes)

    if upper.startswith("ATR"):
        parts = upper.split("_")
        period = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 14
        if len(closes) < period + 2:
            return None, None
        trs = [
            max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
            for i in range(1, len(closes))
        ]
        curr = sum(trs[-period:]) / period
        prev = sum(trs[-period - 1 : -1]) / period
        return prev, curr

    if upper.startswith("MACD"):
        if len(closes) < 28:
            return None, None
        fast = _ema(closes, 12)
        slow = _ema(closes, 26)
        macd = [f - s for f, s in zip(fast, slow)]
        return macd[-2], macd[-1]

    return None, None


async def _load_causal_bars(symbol: str, timeframe: str, now_utc: datetime, tx: object) -> list[dict[str, Any]]:
    """Fetch strictly causal OHLCV bars (`as_of=now_utc`) via ServiceMarketStorePort using an active tx."""
    from monika.application.bootstrap import resolve_port

    try:
        market_store = resolve_port("service_market_store", ServiceMarketStorePort)
        rows = await market_store.list_ohlcv_bars(
            symbol.upper(),
            timeframe.upper(),
            limit=250,
            as_of=now_utc,
            tx=tx,
        )
        return [dict(r) for r in (rows or [])]
    except Exception as exc:
        logger.debug("ServiceMarketStorePort.list_ohlcv_bars unavailable for %s %s: %s", symbol, timeframe, exc)
        return []


def _compare_indicator_threshold(
    condition: str,
    threshold: float,
    curr: float,
    prev: Optional[float],
) -> bool:
    """Evaluate deterministic comparison semantics without lookahead or silent fallthrough."""
    if not math.isfinite(threshold) or not math.isfinite(curr):
        return False
    op = condition.strip().lower()
    if op == "above":
        return curr > threshold
    if op == "below":
        return curr < threshold
    if op == "cross_above":
        return prev is not None and math.isfinite(prev) and prev <= threshold < curr
    if op == "cross_below":
        return prev is not None and math.isfinite(prev) and prev >= threshold > curr
    return False


def _extract_numeric_from_indicator_row(
    ind_row: Any, indicator_name: str, condition: dict[str, Any], now_utc: datetime
) -> Optional[float]:
    """Extract finite scalar value from a TechnicalIndicator row (`value_json` or `value`), skipping stale >24h rows."""
    row_ts = getattr(ind_row, "timestamp", None)
    if isinstance(row_ts, datetime):
        row_utc = _ensure_utc(row_ts)
        if (_ensure_utc(now_utc) - row_utc).total_seconds() > 86400:
            return None
    raw_val = getattr(ind_row, "value", None)
    if raw_val is None and hasattr(ind_row, "value_json"):
        raw_vj = getattr(ind_row, "value_json", None)
        if isinstance(raw_vj, str):
            try:
                parsed_json = json.loads(raw_vj)
            except ValueError, TypeError:
                parsed_json = None
        else:
            parsed_json = raw_vj
        if isinstance(parsed_json, (int, float)) and not isinstance(parsed_json, bool):
            raw_val = parsed_json
        elif isinstance(parsed_json, dict):
            req_key = condition.get("field") or condition.get("key") or condition.get("sub_key")
            if req_key and parsed_json.get(str(req_key)) is not None:
                raw_val = parsed_json[str(req_key)]
            else:
                ind_up = indicator_name.upper()
                if "MACD" in ind_up and parsed_json.get("macd") is not None:
                    raw_val = parsed_json["macd"]
                else:
                    for v in parsed_json.values():
                        if v is not None:
                            raw_val = v
                            break
    elif raw_val is None and isinstance(ind_row, (int, float)) and not isinstance(ind_row, bool):
        raw_val = ind_row
    if raw_val is None or isinstance(raw_val, bool):
        return None
    try:
        parsed_f = float(raw_val)
        return parsed_f if math.isfinite(parsed_f) else None
    except TypeError, ValueError:
        return None


async def evaluate_indicator_condition(
    *,
    trigger: Any,
    cond: dict[str, Any],
    store: Any,
    now_utc: datetime,
    tx: object,
    checker: Any = None,
) -> tuple[bool, dict[str, Any]]:
    """Evaluate built-in or sandboxed `custom:<slug>` indicator conditions cleanly."""
    sym = str(cond.get("symbol") or getattr(getattr(trigger, "analysis", None), "symbol", "") or "").strip().upper()
    ind_raw = str(cond.get("indicator") or "").strip()
    tf = str(cond.get("timeframe") or "H1").strip().upper()
    operator = str(cond.get("condition") or cond.get("operator") or "above").strip().lower()
    raw_thresh = cond.get("threshold", cond.get("value"))
    if isinstance(raw_thresh, bool) or raw_thresh is None or not sym or not ind_raw:
        return False, cond
    try:
        thresh = float(raw_thresh)
    except TypeError, ValueError:
        return False, cond
    if not math.isfinite(thresh):
        return False, cond

    prev_val: Optional[float] = None
    curr_val: Optional[float] = None

    if ind_raw.lower().startswith("custom:"):
        slug = normalize_indicator_slug(ind_raw.split(":", 1)[1])
        item = await CustomIndicatorService.get_indicator(slug, session_getter=getattr(store, "open_tx", None))
        if item is None or not bool(item.get("is_active", True)):
            return False, cond
        if str(item.get("validation_status") or "").lower() == "rejected":
            return False, cond
        bars = await _load_causal_bars(sym, tf, now_utc, tx)
        if not bars:
            return False, cond
        import pandas as pd

        df = pd.DataFrame(bars)
        ts_col = next((c for c in ("timestamp", "time", "date") if c in df.columns), None)
        if ts_col is not None:
            df.index = pd.DatetimeIndex(pd.to_datetime(df[ts_col], utc=True))
        clean_df = normalize_ohlcv_frame(df)
        render_mode = normalize_render_mode(item.get("render_mode"))
        computed = await run_custom_indicator_confined(
            str(item.get("python_code") or ""),
            clean_df,
            require_unit_bounds=(render_mode == "probability_band"),
        )
        raw_vals = computed.get("values")
        prev_val, curr_val = _extract_finite_tail([] if raw_vals is None else list(raw_vals))
    else:
        ind_row = await store.get_latest_indicator_row(symbols=[sym], timeframe=tf, indicator_name=ind_raw, tx=tx)
        if ind_row is not None:
            curr_val = _extract_numeric_from_indicator_row(ind_row, ind_raw, cond, now_utc)
        if curr_val is None:
            bars = await _load_causal_bars(sym, tf, now_utc, tx)
            if bars:
                closes = [float(b["close"]) for b in bars]
                highs = [float(b["high"]) for b in bars]
                lows = [float(b["low"]) for b in bars]
                prev_val, curr_val = _compute_causal_builtin_series(ind_raw, closes, highs, lows)

    if prev_val is None:
        raw_last = cond.get("last_value")
        if raw_last is None and checker is not None:
            cache = getattr(checker, "_last_indicator_values", None)
            if isinstance(cache, dict):
                raw_last = cache.get(getattr(trigger, "id", None))
        if raw_last is not None and not isinstance(raw_last, bool):
            try:
                parsed_last = float(raw_last)
                if math.isfinite(parsed_last):
                    prev_val = parsed_last
            except TypeError, ValueError:
                prev_val = None

    if curr_val is None:
        return False, cond

    fired = _compare_indicator_threshold(operator, thresh, curr_val, prev_val)
    updated_cond = dict(cond)
    updated_cond["last_value"] = curr_val
    if checker is not None:
        cache = getattr(checker, "_last_indicator_values", None)
        if not isinstance(cache, dict):
            cache = {}
            setattr(checker, "_last_indicator_values", cache)
        trig_id = getattr(trigger, "id", None)
        if trig_id is not None:
            cache[trig_id] = curr_val
    return fired, updated_cond


def evaluate_event_rule_condition(cond: dict[str, Any], now_utc: datetime) -> str:
    """Evaluate event rule timing window: return `'expired'`, `'fire'`, or `'pending'`."""
    event_dt = _parse_utc_timestamp(cond.get("event_time") or cond.get("time"))
    if event_dt is None:
        return "expired"
    try:
        offset_mins = int(cond.get("offset_minutes", -30))
        duration_mins = max(1, int(cond.get("blackout_duration_minutes", 45)))
    except TypeError, ValueError:
        return "expired"
    fire_at = event_dt + timedelta(minutes=offset_mins)
    expiry_at = event_dt + timedelta(minutes=duration_mins)
    if now_utc > expiry_at:
        return "expired"
    if now_utc >= fire_at:
        return "fire"
    return "pending"


async def dispatch_event_rule_action(
    checker: Any,
    trigger: Any,
    store: Any,
    reanalyzed: list[str],
) -> None:
    """Execute deterministic event-rule protection or notification when fired."""
    from monika.application.bootstrap import resolve_port
    from monika.application.scheduler import trigger_checker as _tc

    cond = _parse_condition_dict(trigger)
    action_mode = str(cond.get("action_on_trigger") or "notify_only").strip().lower()
    raw_symbols = cond.get("symbols")
    symbols: list[str] = (
        [str(s).strip().upper() for s in raw_symbols if str(s).strip()] if isinstance(raw_symbols, list) else []
    )
    target_symbols: list[Optional[str]] = list(symbols) if symbols else [None]
    event_title = str(
        cond.get("event_title") or cond.get("event_keyword") or cond.get("note") or "Scheduled Macro Event"
    )

    action_summary = "notification_sent"
    if action_mode == "block_new_entries":
        event_dt = _parse_utc_timestamp(cond.get("event_time"))
        duration_mins = max(1, int(cond.get("blackout_duration_minutes", 45)))
        blackout_until = (
            (event_dt + timedelta(minutes=duration_mins))
            if event_dt
            else (_ensure_utc(_tc.clock.now()) + timedelta(minutes=duration_mins))
        )
        payload = json.dumps(
            {
                "active": True,
                "trigger_id": getattr(trigger, "id", None),
                "event_title": event_title,
                "symbols": symbols,
                "blackout_until": blackout_until.isoformat(),
            }
        )
        async with store.open_tx() as session:
            await store.upsert_system_config(key="event_rule_blackout", value=payload, tx=session)
            await store.emit_trading_event(
                event_type="trigger.event_rule.block_new_entries",
                payload={"trigger_id": getattr(trigger, "id", None), "event_title": event_title, "symbols": symbols},
                correlation_id=f"event_rule_{getattr(trigger, 'id', 0)}",
                actor="trigger_checker",
                tx=session,
            )
            await store.commit_tx(session, label="event_rule_block_new_entries")
        action_summary = f"new_entries_blocked_until:{blackout_until.isoformat()}"
    elif action_mode == "tighten_sl_to_be":
        exec_svc = getattr(checker, "_execution_service", None)
        if exec_svc is None:
            logger.error(
                "Event rule #%s tighten_sl_to_be aborted: no ExecutionService attached (fail closed)",
                getattr(trigger, "id", "?"),
            )
            action_summary = "aborted_no_execution_service"
        else:
            only_profit = bool(cond.get("only_profit", True))
            results = []
            for sym in target_symbols:
                res = await exec_svc.apply_immediate_breakeven(
                    only_profit=only_profit,
                    symbol=sym,
                    requested_by="event_rule",
                )
                results.append(res)
            action_summary = f"tighten_sl_to_be:{len(results)}_scope(s)"
    elif action_mode == "close_exposed":
        exec_svc = getattr(checker, "_execution_service", None)
        if exec_svc is None:
            logger.error(
                "Event rule #%s close_exposed aborted: no ExecutionService attached (fail closed)",
                getattr(trigger, "id", "?"),
            )
            action_summary = "aborted_no_execution_service"
        else:
            results = []
            for sym in target_symbols:
                res = await exec_svc.close_positions_batch(
                    filter_type="all",
                    requested_by="event_rule",
                    reason=f"Event rule {event_title}",
                    symbol=sym,
                )
                results.append(res)
            action_summary = f"close_exposed:{len(results)}_scope(s)"
    elif action_mode == "propose_reanalysis":
        per_asset = getattr(checker, "_per_asset", None)
        if per_asset is not None and not is_classic_stage2_disabled(getattr(checker, "settings", None)):
            for sym in symbols:
                checker._spawn_background_reanalysis(sym)
                reanalyzed.append(sym)
        action_summary = f"reanalysis_spawned:{','.join(symbols) if symbols else 'none'}"

    try:
        notifier: Any = resolve_port("notification_port", NotificationPort).create_notifier()
        sym_label = ", ".join(symbols) if symbols else "ALL"
        msg = (
            f"📅 <b>Event Rule Triggered</b>\n\n"
            f"<b>Event:</b> {event_title}\n"
            f"<b>Action:</b> {action_mode} ({action_summary})\n"
            f"<b>Scope:</b> {sym_label}"
        )
        await notifier.send_message(msg)
    except Exception as notify_err:
        logger.error(
            "Failed sending event rule notification for trigger #%s: %s", getattr(trigger, "id", "?"), notify_err
        )


__all__ = [
    "dispatch_event_rule_action",
    "evaluate_event_rule_condition",
    "evaluate_indicator_condition",
]
