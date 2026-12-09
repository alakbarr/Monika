"""
Enhanced Context Divergence Score (CDS) System
Implements 3-dimensional CDS per "Hallucination as Context Drift" research:
- Spatial: beliefs about environment (brief bias vs price action)
- Temporal: timestamp alignment across data sources (batched GROUP BY symbol)
- Task: decision history consistency

Fail-closed (`F6-CRIT-30`): missing crucial market data or DB errors return 1.0
(maximum divergence / block trading), never 0.0.
"""

from __future__ import annotations

import json
import logging
import math
from datetime import datetime, timezone
from typing import Any, Optional

from monika.application.bootstrap import resolve_port
from monika.core.primitives import clock
from monika.core.serialization import coerce_str_dict
from monika.domain.market.bias_utils import normalize_bias
from monika.domain.ports.protocol_store_port import BatchedTemporalTimestamps, ProtocolStorePort

logger = logging.getLogger("TradingAgent.EnhancedCDS")

SPATIAL_WEIGHT = 0.35
TEMPORAL_WEIGHT = 0.35
TASK_WEIGHT = 0.30

ASSET_SIGNAL_THRESHOLDS = {
    "BTCUSD": 0.015,
    "ETHUSD": 0.02,
    "XAUUSD": 0.008,
    "XTIUSD": 0.012,
    "XBRUSD": 0.012,
    "EURUSD": 0.005,
    "GBPUSD": 0.005,
    "USDJPY": 0.005,
    "AUDUSD": 0.005,
    "DEFAULT": 0.005,
}


def get_signal_threshold(symbol: str) -> float:
    return ASSET_SIGNAL_THRESHOLDS.get(symbol, ASSET_SIGNAL_THRESHOLDS["DEFAULT"])


async def compute_spatial_cds(
    session: Any,
    symbol: str,
    brief_currency_bias: dict[str, Any],
    lookback_bars: int = 20,
    is_reversal: bool = False,
    *,
    store: Optional[ProtocolStorePort] = None,
) -> float:
    """
    Compute spatial CDS: divergence between Stage 1 macro beliefs and current price action.
    Fail-closed: returns 1.0 when OHLCV bars are missing/corrupt or DB query fails.
    """
    from monika.application.protocol.context_coherence import SYMBOL_CURRENCY_MAP

    signal_threshold = get_signal_threshold(symbol)
    pair_info = SYMBOL_CURRENCY_MAP.get(symbol)
    if not pair_info:
        return 0.0

    base_currency = str(pair_info["base"])
    quote_currency = str(pair_info["quote"])

    try:
        repo = resolve_port("protocol_store", ProtocolStorePort, store)
        bars = await repo.list_recent_h4_bars(symbol, limit=lookback_bars, tx=session)
    except Exception as exc:
        logger.warning("[CDS-Spatial] DB error fetching H4 bars for %s (fail-closed 1.0): %s", symbol, exc)
        return 1.0

    if len(bars) < 5:
        return 1.0

    first_close = bars[0].close
    last_close = bars[-1].close
    if not math.isfinite(first_close) or first_close <= 0 or not math.isfinite(last_close) or last_close <= 0:
        return 1.0

    pct_change = (last_close - first_close) / first_close
    if abs(pct_change) < signal_threshold:
        return 0.0

    if pct_change > 0:
        base_implied = "bullish"
        quote_implied = "bearish"
    else:
        base_implied = "bearish"
        quote_implied = "bullish"

    bias_key = base_currency
    if base_currency in ("XTI", "XBR", "WTI", "BRENT") and "OIL" in brief_currency_bias:
        bias_key = "OIL"
    elif base_currency in ("BTC", "BTCUSD") and "BTC" in brief_currency_bias:
        bias_key = "BTC"
    elif base_currency in ("XAU", "GOLD") and "XAU" in brief_currency_bias:
        bias_key = "XAU"

    base_brief_bias = normalize_bias(brief_currency_bias.get(bias_key, "neutral"))
    quote_brief_bias = normalize_bias(brief_currency_bias.get(quote_currency, "neutral"))

    ref_scale = max(signal_threshold * 2.0, 0.005)
    magnitude_factor = min(abs(pct_change) / ref_scale, 3.0)
    if is_reversal:
        magnitude_factor = min(magnitude_factor, 1.0)

    divergences = 0.0
    checks = 0

    if base_brief_bias not in ("neutral",):
        checks += 1
        if base_implied != base_brief_bias:
            divergences += 1.0 * magnitude_factor

    if quote_brief_bias not in ("neutral",):
        checks += 1
        if quote_implied != quote_brief_bias:
            divergences += 1.0 * magnitude_factor

    if checks == 0:
        return 0.0

    raw_cds = divergences / checks
    if is_reversal:
        return min(raw_cds, 0.30)
    return min(raw_cds, 1.0)


async def compute_temporal_cds(
    session: Any,
    symbol: str,
    settings: Optional[dict[str, Any]] = None,
    is_weekend: Optional[bool] = None,
    now: Optional[datetime] = None,
    *,
    prefetched_temporal: Optional[BatchedTemporalTimestamps] = None,
    store: Optional[ProtocolStorePort] = None,
) -> float:
    """
    Compute temporal CDS: how synchronized are data sources in time?
    Accepts `prefetched_temporal` to eliminate N+1 queries across a multi-symbol cycle (`F6-CRIT-30`).
    Fail-closed: returns 1.0 when <2 timestamp sources are present or DB query fails.
    """
    if now is None:
        now = clock.now()
    weekday = now.weekday()
    if is_weekend is None:
        is_weekend = weekday >= 5
    is_monday_open = weekday == 0 and now.hour < 4
    include_vix = not (is_weekend or is_monday_open)
    eod_cutoff = clock.get_eod_cutoff(now) if include_vix else None

    if prefetched_temporal is None:
        try:
            repo = resolve_port("protocol_store", ProtocolStorePort, store)
            prefetched_temporal = await repo.get_batched_temporal_timestamps(
                [symbol],
                now=now,
                eod_cutoff=eod_cutoff,
                include_vix=include_vix,
                tx=session,
            )
        except Exception as exc:
            logger.warning("[CDS-Temporal] DB error for %s (fail-closed 1.0): %s", symbol, exc)
            return 1.0

    timestamps: dict[str, float] = {}

    h4_ts = prefetched_temporal.h4_ohlcv_by_symbol.get(symbol)
    if h4_ts is not None:
        ts = h4_ts.replace(tzinfo=timezone.utc) if h4_ts.tzinfo is None else h4_ts
        timestamps["h4_ohlcv"] = (now - ts).total_seconds() / 3600

    ind_ts = prefetched_temporal.indicators_by_symbol.get(symbol)
    if ind_ts is not None:
        ts = ind_ts.replace(tzinfo=timezone.utc) if ind_ts.tzinfo is None else ind_ts
        timestamps["indicators"] = (now - ts).total_seconds() / 3600

    brief_ts = prefetched_temporal.brief_ts
    if brief_ts is not None:
        ts = brief_ts.replace(tzinfo=timezone.utc) if brief_ts.tzinfo is None else brief_ts
        raw_brief_age_h = max(0.0, (now - ts).total_seconds() / 3600)
        max_brief_cadence = float(
            settings.get("data_quality", {}).get("max_stage2_brief_age_hours", 12.0) if settings else 12.0
        )
        timestamps["brief"] = max(0.0, raw_brief_age_h - max_brief_cadence)

    if include_vix and eod_cutoff is not None:
        vix_ts: Any = prefetched_temporal.vix_ts
        if vix_ts is not None:
            if hasattr(vix_ts, "hour"):
                vix_dt = vix_ts.replace(tzinfo=timezone.utc) if vix_ts.tzinfo is None else vix_ts
            else:
                vix_dt = datetime(vix_ts.year, vix_ts.month, vix_ts.day, tzinfo=timezone.utc)
            vix_date = vix_dt.date()
            cutoff_date = eod_cutoff.date()
            if vix_date >= cutoff_date:
                timestamps["vix"] = 0.0
            else:
                days_behind = max(0, (cutoff_date - vix_date).days)
                timestamps["vix"] = float(days_behind * 24.0)

    if len(timestamps) < 2:
        return 1.0

    ages = list(timestamps.values())
    age_spread_hours = max(ages) - min(ages)

    max_allowed = 6.0
    if settings:
        max_allowed = float(settings.get("ssvp", {}).get("temporal_cds_max_age_spread_hours", 6.0))

    is_crypto = symbol.upper().startswith(("BTC", "ETH", "SOL", "XRP"))
    if not is_crypto and (is_weekend or is_monday_open):
        return 0.0

    if is_weekend or is_monday_open:
        max_allowed = max_allowed * 2.5

    if age_spread_hours <= max_allowed:
        return 0.0

    return min((age_spread_hours - max_allowed) / (max_allowed * 2), 1.0)


async def compute_task_cds(
    session: Any,
    symbol: str,
    current_decision: Optional[str] = None,
    *,
    store: Optional[ProtocolStorePort] = None,
) -> float:
    """
    Compute task CDS: how consistent is the current analysis with recent history?
    Fail-closed: returns 1.0 on DB failure.
    """
    if not current_decision or current_decision not in ("buy", "sell"):
        return 0.0

    try:
        repo = resolve_port("protocol_store", ProtocolStorePort, store)
        recent_analyses = await repo.list_recent_analysis_decisions(symbol, limit=5, tx=session)
    except Exception as exc:
        logger.warning("[CDS-Task] DB error for %s (fail-closed 1.0): %s", symbol, exc)
        return 1.0

    if len(recent_analyses) < 3:
        return 0.0

    consecutive_waits = 0
    for analysis in recent_analyses:
        if analysis.decision in ("wait", "avoid"):
            consecutive_waits += 1
        else:
            break

    if consecutive_waits >= 3:
        return max(0.0, 0.25 - (consecutive_waits - 3) * 0.05)

    last_tradeable = None
    for analysis in recent_analyses:
        if analysis.decision in ("buy", "sell"):
            last_tradeable = analysis
            break

    if last_tradeable and last_tradeable.decision != current_decision and last_tradeable.generated_at is not None:
        gen_at = last_tradeable.generated_at
        if gen_at.tzinfo is None:
            gen_at = gen_at.replace(tzinfo=timezone.utc)
        else:
            gen_at = gen_at.astimezone(timezone.utc)
        time_since_last = (datetime.now(timezone.utc) - gen_at).total_seconds() / 3600
        if time_since_last < 4.0:
            return 0.25

    return 0.0


async def compute_composite_cds(
    session: Any,
    symbol: str,
    brief_data: dict[str, Any],
    current_decision: Optional[str] = None,
    settings: Optional[dict[str, Any]] = None,
    *,
    prefetched_temporal: Optional[BatchedTemporalTimestamps] = None,
    store: Optional[ProtocolStorePort] = None,
) -> tuple[float, dict[str, Any]]:
    """Compute full 3-dimensional composite CDS for a symbol."""
    currency_bias = coerce_str_dict(brief_data.get("currency_bias")) if isinstance(brief_data, dict) else {}

    is_reversal = False
    if brief_data:
        brief_text = (
            str(brief_data.get("summary", "") or "")
            + " "
            + str(brief_data.get("macro_narrative", "") or "")
            + " "
            + str(brief_data.get("notes", "") or "")
            + " "
            + str(brief_data.get("rationale", "") or "")
        ).lower()
        reversal_keywords = (
            "reversal",
            "turning point",
            "inflection",
            "pivot",
            "oversold",
            "overbought",
            "counter-trend",
            "bottoming",
            "topping",
        )
        if brief_data.get("is_reversal") or any(kw in brief_text for kw in reversal_keywords):
            is_reversal = True

    spatial = await compute_spatial_cds(session, symbol, currency_bias, is_reversal=is_reversal, store=store)
    temporal = await compute_temporal_cds(
        session,
        symbol,
        settings,
        prefetched_temporal=prefetched_temporal,
        store=store,
    )
    task = await compute_task_cds(session, symbol, current_decision, store=store)

    composite = SPATIAL_WEIGHT * spatial + TEMPORAL_WEIGHT * temporal + TASK_WEIGHT * task
    breakdown = {
        "spatial": round(spatial, 3),
        "temporal": round(temporal, 3),
        "task": round(task, 3),
        "composite": round(composite, 3),
        "dominant_dimension": max([("spatial", spatial), ("temporal", temporal), ("task", task)], key=lambda x: x[1])[
            0
        ],
    }
    logger.debug(
        "[CDS-%s] spatial=%.3f temporal=%.3f task=%.3f -> composite=%.3f",
        symbol,
        spatial,
        temporal,
        task,
        composite,
    )
    return round(composite, 3), breakdown


def get_cds_thresholds(settings: Optional[dict[str, Any]] = None) -> dict[str, float]:
    """Get CDS thresholds from settings or defaults (synchronous fallback)."""
    if settings:
        thresholds = settings.get("ssvp", {}).get("cds_thresholds", {})
        return {
            "warning": float(thresholds.get("warning", 0.35)),
            "sync_trigger": float(thresholds.get("sync_trigger", 0.50)),
            "block_buysell": float(thresholds.get("block_buysell", 0.65)),
            "abort_all": float(thresholds.get("abort_all", 0.75)),
        }
    return {
        "warning": 0.35,
        "sync_trigger": 0.50,
        "block_buysell": 0.65,
        "abort_all": 0.75,
    }


async def get_cds_thresholds_async(
    session: Any,
    settings: Optional[dict[str, Any]] = None,
    *,
    store: Optional[ProtocolStorePort] = None,
) -> dict[str, float]:
    """Get CDS thresholds, prioritizing dynamic overrides from DB via ProtocolStorePort."""
    base = get_cds_thresholds(settings)
    try:
        repo = resolve_port("protocol_store", ProtocolStorePort, store)
        raw_val = await repo.get_system_config_value("dynamic_cds_thresholds", tx=session)
        if raw_val:
            overrides = json.loads(raw_val)
            for k in base.keys():
                if k in overrides:
                    base[k] = float(overrides[k])

        w = max(0.1, min(0.5, float(base.get("warning", 0.35))))
        s = max(w + 0.05, min(0.65, float(base.get("sync_trigger", 0.50))))
        b = max(s + 0.05, min(0.75, float(base.get("block_buysell", 0.65))))
        a = max(b + 0.05, min(0.95, float(base.get("abort_all", 0.75))))
        base["warning"] = w
        base["sync_trigger"] = s
        base["block_buysell"] = b
        base["abort_all"] = a
    except Exception as e:
        logger.debug("Failed to fetch dynamic CDS thresholds: %s", e)

    return base
