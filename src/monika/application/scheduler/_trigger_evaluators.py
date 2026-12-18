"""Pure trigger condition evaluators and Decision Model trigger validation helpers."""

import asyncio
import json
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from monika.domain.ports.model_provider_port import ModelProviderGatewayPort

logger = logging.getLogger("TradingAgent.TriggerChecker")


async def evaluate_trigger(checker: Any, trigger: Any) -> "bool | str":
    """Evaluasi apakah kondisi terpenuhi (True), belum (False), kedaluwarsa ('expired'), atau cacat ('invalid')."""
    trigger_type = trigger.trigger_type
    if trigger_type and trigger_type.startswith("price_") and trigger_type not in ("price_level", "price"):
        trigger_type = "price_level"

    try:
        condition = json.loads(trigger.condition_json) if trigger.condition_json else {}
    except Exception:
        logger.warning(f"Trigger {trigger.id} has invalid condition_json")
        return "invalid"

    if condition.get("pre_news_shield") or trigger_type == "pre_news_shield":
        return check_pre_news_shield(trigger, condition)

    if trigger_type in ("price_level", "price", "indicator", "news"):
        max_h = checker.max_age_hours
        if condition.get("is_user_alert"):
            try:
                raw_ttl = float(condition.get("ttl_hours") or condition.get("expires_in_hours") or 168.0)
            except TypeError, ValueError:
                raw_ttl = 168.0
            max_h = max(1.0, min(720.0, raw_ttl))
        if checker._trigger_age_exceeded(trigger, max_hours=max_h):
            return "expired"

    if trigger_type == "event_rule":
        from monika.application.scheduler import trigger_checker as _tc
        from monika.application.scheduler._condition_event_rules import (
            evaluate_event_rule_condition,
        )

        now_dt = _tc.clock.now()
        if now_dt.tzinfo is None:
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        ev_state = evaluate_event_rule_condition(condition, now_dt)
        if ev_state == "expired":
            return "expired"
        return ev_state == "fire"

    if trigger_type == "indicator" or (trigger_type in ("price_level", "price") and condition.get("indicator")):
        return await checker._check_indicator(trigger, condition)
    elif trigger_type in ("price_level", "price"):
        return await checker._check_price_level(trigger, condition)
    elif trigger_type in ("time", "force_close", "cancel_pending", "order_ttl", "cancel_pending_order"):
        return checker._check_time(trigger, condition)
    elif trigger_type in ("macro_event", "macro", "post_news"):
        return checker._check_macro_event(trigger, condition)
    elif trigger_type == "news":
        return False
    else:
        logger.debug(f"Unknown trigger type: {trigger_type}")
        return "invalid"


def check_pre_news_shield(trigger: Any, condition: dict) -> "bool | str":
    """Evaluate pre_news_shield trigger firing lead_minutes before event_time and expiring 30m after."""
    from monika.application.scheduler import trigger_checker as _tc

    raw_time = condition.get("event_time") or condition.get("time") or condition.get("release_time")
    if not raw_time:
        return "invalid"
    try:
        if isinstance(raw_time, (int, float)):
            event_dt = datetime.fromtimestamp(raw_time, tz=timezone.utc)
        else:
            event_dt = datetime.fromisoformat(str(raw_time).replace("Z", "+00:00"))
            if event_dt.tzinfo is None:
                event_dt = event_dt.replace(tzinfo=timezone.utc)
        lead_minutes = max(1.0, float(condition.get("lead_minutes") or 30.0))
    except TypeError, ValueError:
        return "invalid"

    now_dt = _tc.clock.now()
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    if now_dt > event_dt + timedelta(minutes=30):
        return "expired"
    return now_dt >= event_dt - timedelta(minutes=lead_minutes)


def check_macro_event(trigger: Any, condition: dict) -> "bool | str":
    """
    Evaluates macro_event triggers (e.g. post-NFP/CPI settlement).
    Fires only after the post-event settlement window (default 15 minutes) has elapsed.
    """
    from monika.application.scheduler import trigger_checker as _tc

    raw_time = condition.get("event_time") or condition.get("time") or condition.get("release_time")
    if not raw_time:
        return False

    try:
        if isinstance(raw_time, (int, float)):
            event_dt = datetime.fromtimestamp(raw_time, tz=timezone.utc)
        else:
            import dateutil.parser as dparser

            event_dt = dparser.parse(str(raw_time))
            if event_dt.tzinfo is None:
                event_dt = event_dt.replace(tzinfo=timezone.utc)

        settlement_mins = float(condition.get("settlement_minutes", 15.0))
        fire_dt = event_dt + timedelta(minutes=settlement_mins)
        now_dt = _tc.clock.now()

        if now_dt >= fire_dt:
            if (now_dt - fire_dt).total_seconds() > 7200:
                return "expired"
            return True
        return False
    except Exception as e:
        logger.debug(f"Error checking macro_event trigger {trigger.id}: {e}")
        return False


async def _resolve_trigger_symbol(trigger: Any, condition: dict, store: Any) -> Optional[str]:
    from monika.application.scheduler import trigger_checker as _tc

    symbol = condition.get("symbol")
    if symbol:
        return symbol
    try:
        if hasattr(trigger, "analysis") and trigger.analysis:
            symbol = getattr(trigger.analysis, "symbol", None)
    except Exception:
        symbol = None
    if not symbol and getattr(trigger, "asset_analysis_id", None):
        try:
            async with _tc.get_session() as s:
                row: Any = await store.get_asset_analysis_by_id(
                    analysis_id=int(trigger.asset_analysis_id),
                    tx=s,
                )
                if row:
                    symbol = row.symbol
        except Exception as exc:
            logger.debug("TriggerEvaluator analysis symbol fallback lookup skipped: %s", exc)
    return symbol


async def check_price_level(checker: Any, trigger: Any, condition: dict) -> "bool | str":
    """Evaluasi harga crossing level (above/below)."""
    from monika.application.scheduler import trigger_checker as _tc

    raw_price = condition.get("price") if condition.get("price") is not None else condition.get("target_price")
    direction = condition.get("direction") or condition.get("condition")
    store = _tc._trigger_store()
    symbol = await _resolve_trigger_symbol(trigger, condition, store)

    if (raw_price is None or not direction) and condition.get("detail"):
        import re

        text = condition.get("detail", "").lower()
        above_m = re.search(r"(?:above|break[s]?\s+above|over|reache[s]?|hit[s]?)\s+([\d,]+(?:\.\d+)?)", text)
        below_m = re.search(r"(?:below|break[s]?\s+below|under|drop[s]?\s+to)\s+([\d,]+(?:\.\d+)?)", text)
        if above_m and raw_price is None:
            try:
                raw_price = float(above_m.group(1).replace(",", ""))
                direction = "above"
            except ValueError as exc:
                logger.debug("TriggerEvaluator invalid price-above threshold: %s", exc)
        elif below_m and raw_price is None:
            try:
                raw_price = float(below_m.group(1).replace(",", ""))
                direction = "below"
            except ValueError as exc:
                logger.debug("TriggerEvaluator invalid price-below threshold: %s", exc)

    if raw_price is None or not direction or not symbol:
        return "invalid"

    try:
        price = float(raw_price)
    except ValueError, TypeError:
        logger.warning(f"Invalid price value '{raw_price}' in trigger {trigger.id}")
        return "invalid"

    async with _tc.get_session() as session:
        from monika.domain.market.instrument_identity import symbol_query_aliases

        sym_aliases = symbol_query_aliases(symbol)
        tf = condition.get("timeframe")
        tf_list = [str(tf).strip().upper()] if tf else None
        last_bar: Any = await store.get_latest_price_bar(
            symbols=sym_aliases,
            timeframes=tf_list,
            tx=session,
        )

        if last_bar is None:
            return False

        bar_ts = getattr(last_bar, "timestamp", None)
        if isinstance(bar_ts, datetime):
            now = _tc.clock.now()
            if bar_ts.tzinfo is None:
                bar_ts = bar_ts.replace(tzinfo=timezone.utc)
            if (now - bar_ts).total_seconds() > 7200:
                logger.debug(
                    f"TriggerChecker: bar data for {symbol} is older than 2h ({last_bar.timestamp}), skipping price level trigger."
                )
                return False

        try:
            current_price = float(last_bar.close)
        except ValueError, TypeError:
            return False

        if direction == "below" and checker._mt5 and hasattr(checker._mt5, "get_current_price"):
            try:
                q = await checker._mt5.get_current_price(symbol)
                if q and isinstance(q, dict) and q.get("ask"):
                    current_price = float(q["ask"])
            except Exception as exc:
                logger.debug("TriggerEvaluator MT5 ask price lookup skipped for %s: %s", symbol, exc)

        is_met = False
        if direction == "above":
            is_met = current_price >= price
        elif direction == "below":
            is_met = current_price <= price

        if not is_met:
            return False

        min_vol = condition.get("min_volume")
        if min_vol is not None:
            try:
                vol = float(getattr(last_bar, "volume", 0.0) or 0.0)
                if vol < float(min_vol):
                    return False
            except (ValueError, TypeError) as exc:
                logger.debug("TriggerEvaluator volume threshold parse skipped: %s", exc)

        return True


async def check_indicator(trigger: Any, condition: dict, *, checker: Any = None) -> "bool | str":
    """Evaluasi nilai indikator crossing threshold."""
    from monika.application.scheduler import trigger_checker as _tc

    indicator_name = condition.get("indicator")
    store = _tc._trigger_store()
    symbol = await _resolve_trigger_symbol(trigger, condition, store)

    timeframe = condition.get("timeframe", "H4")
    raw_threshold = condition.get("threshold")
    cond_op = condition.get("condition")
    direction = condition.get("direction")

    if cond_op is not None or str(indicator_name or "").lower().startswith("custom:"):
        from monika.application.scheduler._condition_event_rules import evaluate_indicator_condition

        if not indicator_name or not symbol or raw_threshold is None:
            return "invalid"
        op_clean = str(cond_op or direction or "above").strip().lower()
        if op_clean not in ("above", "below", "cross_above", "cross_below"):
            return "invalid"
        try:
            thresh_chk = float(raw_threshold)
        except ValueError, TypeError:
            return "invalid"
        if isinstance(raw_threshold, bool) or not math.isfinite(thresh_chk):
            return "invalid"
        cond_payload = dict(condition)
        cond_payload.setdefault("symbol", symbol)
        cond_payload.setdefault("timeframe", timeframe)
        cond_payload["condition"] = op_clean
        async with _tc.get_session() as session:
            now_dt = _tc.clock.now()
            if now_dt.tzinfo is None:
                now_dt = now_dt.replace(tzinfo=timezone.utc)
            fired, updated_cond = await evaluate_indicator_condition(
                trigger=trigger,
                cond=cond_payload,
                store=store,
                now_utc=now_dt,
                tx=session,
                checker=checker,
            )
            updater = getattr(store, "update_trigger_condition", None)
            if not fired and updated_cond != condition and updater is not None:
                await updater(
                    trigger_id=trigger.id,
                    condition_json=json.dumps(updated_cond),
                    tx=session,
                )
                await _tc.safe_commit(session, label="trigger_indicator_last_value")
            return fired

    if not indicator_name or not symbol or not direction or raw_threshold is None:
        return "invalid"

    try:
        threshold = float(raw_threshold)
    except ValueError, TypeError:
        logger.warning(f"Invalid threshold value '{raw_threshold}' in trigger {trigger.id}")
        return "invalid"

    async with _tc.get_session() as session:
        from monika.domain.market.instrument_identity import symbol_query_aliases

        sym_aliases = symbol_query_aliases(symbol)
        row: Any = await store.get_latest_indicator_row(
            symbols=sym_aliases,
            timeframe=timeframe,
            indicator_name=indicator_name,
            tx=session,
        )

        if row is None:
            return False

        row_ts = getattr(row, "timestamp", None)
        if isinstance(row_ts, datetime):
            now = _tc.clock.now()
            if row_ts.tzinfo is None:
                row_ts = row_ts.replace(tzinfo=timezone.utc)
            if (now - row_ts).total_seconds() > 86400:
                logger.debug(
                    f"TriggerChecker: indicator data for {symbol} {indicator_name} is older than 24h, skipping."
                )
                return False

        try:
            value = json.loads(row.value_json)
            if isinstance(value, (int, float)):
                numeric = float(value)
            elif isinstance(value, dict):
                requested_key = condition.get("field") or condition.get("key") or condition.get("sub_key")
                if requested_key and requested_key in value and value[requested_key] is not None:
                    numeric = float(value[requested_key])
                else:
                    ind_upper = indicator_name.upper() if indicator_name else ""
                    if "BBAND" in ind_upper or "BOLLINGER" in ind_upper:
                        target_k = "lower" if direction == "above" else "upper"
                        if target_k in value and value[target_k] is not None:
                            numeric = float(value[target_k])
                        elif "middle" in value and value["middle"] is not None:
                            numeric = float(value["middle"])
                        else:
                            numeric = float(next(v for v in value.values() if v is not None))
                    elif "MACD" in ind_upper:
                        target_k = condition.get("field", "macd")
                        if target_k in value and value[target_k] is not None:
                            numeric = float(value[target_k])
                        elif "macd" in value and value["macd"] is not None:
                            numeric = float(value["macd"])
                        elif "hist" in value and value["hist"] is not None:
                            numeric = float(value["hist"])
                        else:
                            numeric = float(next(v for v in value.values() if v is not None))
                    elif "STOCH" in ind_upper:
                        if "k" in value and value["k"] is not None:
                            numeric = float(value["k"])
                        elif "slowk" in value and value["slowk"] is not None:
                            numeric = float(value["slowk"])
                        else:
                            numeric = float(next(v for v in value.values() if v is not None))
                    else:
                        numeric = float(next(v for v in value.values() if v is not None))
            else:
                return False

            if direction == "above":
                return numeric >= float(threshold)
            elif direction == "below":
                return numeric <= float(threshold)
        except (TypeError, ValueError, StopIteration) as exc:
            logger.debug("TriggerEvaluator indicator comparison skipped: %s", exc)

    return False


def check_time(trigger: Any, condition: dict) -> "bool | str":
    """Evaluasi waktu tercapai (time-based), expire plain 'time' triggers overdue >24h."""
    fire_at_str = condition.get("fire_at")
    if fire_at_str:
        try:
            fire_at = datetime.fromisoformat(fire_at_str)
            if fire_at.tzinfo is None:
                fire_at = fire_at.replace(tzinfo=timezone.utc)
            now_utc = datetime.now(timezone.utc)
            if now_utc >= fire_at:
                if getattr(trigger, "trigger_type", None) == "time" and (now_utc - fire_at).total_seconds() > 86400.0:
                    return "expired"
                return True
            return False
        except ValueError:
            return "invalid"

    return trigger_age_exceeded(trigger, max_hours=6)


def trigger_age_exceeded(trigger: Any, max_hours: float) -> bool:
    """Safety net: True jika usia trigger melebihi `max_hours`."""
    if trigger.created_at is None:
        return False
    created = trigger.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - created
    return age > timedelta(hours=max_hours)


async def validate_trigger_with_decision_model(
    checker: Any,
    trigger: Any,
    current_price: Optional[float] = None,
    symbol: Optional[str] = None,
    macro_context: Optional[str] = None,
) -> dict:
    """Evaluates whether a pending trade trigger remains valid using a Decision Model."""
    try:
        from monika.core.container import resolve_port
        from monika.application.scheduler._decision_context_builders import build_trigger_derived_metrics
        from monika.core.primitives.decision_primitives import Noul, Score

        client: Any = resolve_port("model_provider_port", ModelProviderGatewayPort).resolve_client_for_role(
            "decision_trigger_validator", checker.settings
        )

        created = trigger.created_at
        if created and created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        age_hours = (datetime.now(timezone.utc) - created).total_seconds() / 3600 if created else 0.0

        resolved_symbol = (
            symbol
            or getattr(getattr(trigger, "analysis", None), "symbol", None)
            or getattr(trigger, "symbol", "UNKNOWN")
        )

        state = build_trigger_derived_metrics(
            trigger,
            current_price=current_price,
            age_hours=age_hours,
            symbol=resolved_symbol,
            macro_context=macro_context,
        )

        questions = {
            "is_still_valid": Noul(
                instructions="Is this trade trigger still structurally valid and actionable given current price distance, staleness, and elapsed time?"
            ),
            "invalidation_risk": Score(
                instructions="Rate the risk that this trigger has been invalidated by market regime change",
                criteria=[
                    "No risk — setup intact",
                    "Low risk — minor deviation",
                    "Moderate risk — requires fresh check",
                    "High risk — conditions severely invalidated",
                ],
            ),
        }

        from monika.core.primitives.decision_primitives import is_score_uncertain

        async with asyncio.timeout(10.0):
            res = await client.classify_json(
                prompt="",
                state=state,
                decision_questions=questions,
                task_role="decision_trigger_validator",
            )
        if isinstance(res, dict) and res:
            out = dict(res)
            if is_score_uncertain(out, "invalidation_risk", min_spread_confidence=0.40):
                out["invalidation_risk_uncertain"] = True
            return out
        return res or {}
    except Exception as e:
        logger.debug(f"Trigger Decision Model validation bypassed: {e}")
        return {}
