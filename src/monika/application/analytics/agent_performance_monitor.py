"""
Agent Performance Monitor - tracks accuracy metrics per agent type.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Optional

from monika.core.container import get_container
from monika.domain.market.bias_utils import normalize_bias
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort

logger = logging.getLogger("TradingAgent.AgentPerformanceMonitor")

_CURRENCY_PROXY: dict[str, dict[str, Any]] = {
    "USD": {"symbol": "EURUSD", "invert": True},
    "EUR": {"symbol": "EURUSD", "invert": False},
    "GBP": {"symbol": "GBPUSD", "invert": False},
    "JPY": {"symbol": "USDJPY", "invert": True},
    "AUD": {"symbol": "AUDUSD", "invert": False},
    "XAU": {"symbol": "XAUUSD", "invert": False},
}


def _resolve_store(store: Optional[AnalyticsQueryStorePort] = None) -> AnalyticsQueryStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("analytics_query_store", AnalyticsQueryStorePort, store)


async def compute_agent_accuracy_report(
    session: object,
    days_back: int = 30,
    horizon_start_h: int = 4,
    horizon_end_h: int = 8,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    """Compute accuracy metrics for Stage 1 currency bias forecasts."""
    repo = _resolve_store(store)
    since = datetime.now(UTC) - timedelta(days=days_back)
    briefs = await repo.list_recent_briefs(since=since, limit=100, tx=session)

    stage1_accuracy: dict[str, Any] = {"total": 0, "correct": 0, "by_currency": {}}
    brier_score_sum = 0.0

    proxy_symbols = list({str(p["symbol"]) for p in _CURRENCY_PROXY.values()})
    candles_by_symbol: dict[str, list[tuple[datetime, float]]] = {s: [] for s in proxy_symbols}
    if briefs:
        valid_times = [b.generated_at for b in briefs[:50] if b.generated_at is not None]
        if valid_times:
            oldest_brief = min(valid_times)
            if oldest_brief.tzinfo is None:
                oldest_brief = oldest_brief.replace(tzinfo=UTC)
            bulk_start = oldest_brief - timedelta(hours=2)
            raw_candles = await repo.list_h4_closes(proxy_symbols, since=bulk_start, tx=session)
            for sym, c_ts, close_val in raw_candles:
                ts_aware = c_ts.replace(tzinfo=UTC) if c_ts.tzinfo is None else c_ts
                candles_by_symbol.setdefault(sym, []).append((ts_aware, float(close_val)))

    for brief in briefs[:50]:
        if not brief.structured_json or brief.generated_at is None:
            continue
        try:
            b_data = json.loads(brief.structured_json)
            currency_bias = b_data.get("currency_bias", {})
            confidence = float(b_data.get("confidence", 0.5))
            brief_time = (
                brief.generated_at.replace(tzinfo=UTC) if brief.generated_at.tzinfo is None else brief.generated_at
            )
            check_time_start = brief_time + timedelta(hours=horizon_start_h)
            check_time_end = brief_time + timedelta(hours=horizon_end_h)

            for currency, bias in currency_bias.items():
                if currency not in _CURRENCY_PROXY or bias == "neutral":
                    continue
                proxy = _CURRENCY_PROXY[currency]
                symbol = str(proxy["symbol"])
                invert = bool(proxy["invert"])
                sym_candles = candles_by_symbol.get(symbol, [])

                candidates_at_brief = [c for c in sym_candles if abs((c[0] - brief_time).total_seconds()) <= 3600]
                price_at_brief = (
                    min(candidates_at_brief, key=lambda c: abs((c[0] - brief_time).total_seconds()))[1]
                    if candidates_at_brief
                    else None
                )
                price_after = next(
                    (c_close for c_ts, c_close in sym_candles if check_time_start <= c_ts <= check_time_end), None
                )
                if not price_at_brief or not price_after:
                    continue

                price_moved_up = price_after > price_at_brief
                if invert:
                    price_moved_up = not price_moved_up

                brief_was_bullish = normalize_bias(bias) == "bullish"
                is_correct = brief_was_bullish == price_moved_up
                actual_outcome = 1.0 if is_correct else 0.0
                brier_score_sum += (confidence - actual_outcome) ** 2

                cur_bucket = stage1_accuracy["by_currency"].setdefault(
                    currency, {"correct": 0, "total": 0, "brier_sum": 0.0}
                )
                cur_bucket["total"] += 1
                cur_bucket["brier_sum"] += (confidence - actual_outcome) ** 2
                if is_correct:
                    cur_bucket["correct"] += 1

                stage1_accuracy["total"] += 1
                if is_correct:
                    stage1_accuracy["correct"] += 1
        except Exception as e:
            logger.debug(f"Stage 1 accuracy check failed for brief {brief.brief_id}: {e}")

    overall_stage1 = stage1_accuracy["correct"] / stage1_accuracy["total"] * 100 if stage1_accuracy["total"] > 0 else 0
    brier_score = brier_score_sum / stage1_accuracy["total"] if stage1_accuracy["total"] > 0 else 0

    by_currency_rates: dict[str, dict[str, Any]] = {}
    for currency, data in stage1_accuracy["by_currency"].items():
        if data["total"] >= 5:
            by_currency_rates[currency] = {
                "accuracy": round(data["correct"] / data["total"] * 100, 1),
                "brier_score": round(data["brier_sum"] / data["total"], 3),
                "total": data["total"],
            }

    return {
        "stage1_bias_accuracy": {
            "overall": round(overall_stage1, 1),
            "brier_score": round(brier_score, 3),
            "total_checked": stage1_accuracy["total"],
            "by_currency": by_currency_rates,
            "interpretation": (
                "EXCELLENT"
                if overall_stage1 >= 60
                else "GOOD"
                if overall_stage1 >= 55
                else "ACCEPTABLE"
                if overall_stage1 >= 50
                else "BELOW_RANDOM - review Stage 1 prompts"
            ),
        },
        "generated_at": datetime.now(UTC).isoformat(),
        "days_analyzed": days_back,
    }


async def compute_dynamic_escalation_threshold(
    session: object,
    base_limit: int = 1,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> int:
    """Compute dynamic escalation budget based on VIX regime and recent accuracy."""
    repo = _resolve_store(store)
    escalation_limit = base_limit
    try:
        vix_close = await repo.get_latest_vix_close(tx=session)
        if vix_close is not None:
            if vix_close >= 30:
                escalation_limit += 2
            elif vix_close >= 20:
                escalation_limit += 1

        accuracy_report = await compute_agent_accuracy_report(session, days_back=7, store=repo)
        overall_acc = accuracy_report.get("stage1_bias_accuracy", {}).get("overall", 50)
        if overall_acc < 45:
            escalation_limit += 1
    except Exception as e:
        logger.error(f"Failed to compute dynamic escalation threshold: {e}")

    return min(escalation_limit, 5)


async def compute_agent_accuracy_report_multi_horizon(
    session: object,
    days_back: int = 30,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    short = await compute_agent_accuracy_report(session, days_back, 4, 8, store=store)
    long = await compute_agent_accuracy_report(session, days_back, 24, 32, store=store)
    short_acc = short["stage1_bias_accuracy"]
    long_acc = long["stage1_bias_accuracy"]
    if short_acc["total_checked"] > 0 and long_acc["total_checked"] > 0:
        combined: Optional[float] = round(0.3 * short_acc["overall"] + 0.7 * long_acc["overall"], 1)
    elif long_acc["total_checked"] > 0:
        combined = long_acc["overall"]
    elif short_acc["total_checked"] > 0:
        combined = short_acc["overall"]
    else:
        combined = None
    return {"short_horizon": short_acc, "long_horizon": long_acc, "combined_overall_accuracy": combined}


async def get_currency_confidence_ceiling(
    session: object,
    days_back: int = 30,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, float]:
    multi = await compute_agent_accuracy_report_multi_horizon(session, days_back, store=store)
    ceilings: dict[str, float] = {}
    long_by_currency = multi["long_horizon"].get("by_currency", {})
    short_by_currency = multi["short_horizon"].get("by_currency", {})
    for cur in set(long_by_currency) | set(short_by_currency):
        long_data = long_by_currency.get(cur)
        short_data = short_by_currency.get(cur)
        data = long_data if (long_data and long_data["total"] >= 5) else short_data
        if not data:
            continue
        win_rate, total = data["accuracy"], data["total"]
        if total < 5:
            ceilings[cur] = 0.85
        elif win_rate < 30:
            ceilings[cur] = 0.5
        elif win_rate < 45:
            ceilings[cur] = 0.65
        elif win_rate < 60:
            ceilings[cur] = 0.8
        else:
            ceilings[cur] = 0.95
    return ceilings
