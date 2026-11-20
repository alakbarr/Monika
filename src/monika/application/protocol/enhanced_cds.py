"""
Enhanced Context Divergence Score (CDS) System
Implements 3-dimensional CDS per "Hallucination as Context Drift" research:
- Spatial: beliefs about environment (brief bias vs price action)
- Temporal: timestamp alignment across data sources
- Task: decision history consistency
"""

import json
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger("TradingAgent.EnhancedCDS")

# Per-research: CDS = 1 - cosine_similarity(c_i, c_j)
# We approximate via semantic agreement scoring (0=agree, 1=max_divergence)

SPATIAL_WEIGHT = 0.35  # Environment beliefs
TEMPORAL_WEIGHT = 0.35  # Data freshness synchronization
TASK_WEIGHT = 0.30  # Decision history consistency


ASSET_SIGNAL_THRESHOLDS = {
    "BTCUSD": 0.015,  # 1.5% — crypto volatile
    "ETHUSD": 0.02,  # 2%
    "XAUUSD": 0.008,  # 0.8% — gold medium
    "XTIUSD": 0.012,  # 1.2% — oil medium
    "XBRUSD": 0.012,  # 1.2% — brent oil medium
    "EURUSD": 0.005,  # 0.5% — forex noise filter
    "GBPUSD": 0.005,
    "USDJPY": 0.005,
    "AUDUSD": 0.005,
    "DEFAULT": 0.005,
}


def get_signal_threshold(symbol: str) -> float:
    return ASSET_SIGNAL_THRESHOLDS.get(symbol, ASSET_SIGNAL_THRESHOLDS["DEFAULT"])


async def compute_spatial_cds(
    session: AsyncSession, symbol: str, brief_currency_bias: dict, lookback_bars: int = 20, is_reversal: bool = False
) -> float:
    """
    Compute spatial CDS: divergence between Stage 1 macro beliefs
    and current price action reality.

    Returns: 0.0 (no divergence) to 1.0 (maximum divergence)
    """
    from monika.application.protocol.context_coherence import SYMBOL_CURRENCY_MAP
    from monika.infrastructure.database.models import PriceOHLCV

    signal_threshold = get_signal_threshold(symbol)

    pair_info = SYMBOL_CURRENCY_MAP.get(symbol)
    if not pair_info:
        return 0.0

    base_currency = pair_info["base"]
    quote_currency = pair_info["quote"]

    bars = (
        (
            await session.execute(
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe == "H4")
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(lookback_bars)
            )
        )
        .scalars()
        .all()
    )

    if len(bars) < 5:
        return 1.0

    bars = list(reversed(bars))
    first_close = bars[0].close
    last_close = bars[-1].close

    if not first_close or first_close <= 0 or not last_close or last_close <= 0:
        return 1.0

    pct_change = (last_close - first_close) / first_close

    if abs(pct_change) < signal_threshold:
        return 0.0  # Movement too small to be meaningful

    # Determine what price action implies about currency direction
    if pct_change > 0:
        base_implied = "bullish"
        quote_implied = "bearish"
    else:
        base_implied = "bearish"
        quote_implied = "bullish"

    from monika.domain.market.bias_utils import normalize_bias

    # Resolve commodity and crypto aliases in brief_currency_bias
    bias_key = base_currency
    if base_currency in ("XTI", "XBR", "WTI", "BRENT") and "OIL" in brief_currency_bias:
        bias_key = "OIL"
    elif base_currency in ("BTC", "BTCUSD") and "BTC" in brief_currency_bias:
        bias_key = "BTC"
    elif base_currency in ("XAU", "GOLD") and "XAU" in brief_currency_bias:
        bias_key = "XAU"

    base_brief_bias = normalize_bias(brief_currency_bias.get(bias_key, "neutral"))
    quote_brief_bias = normalize_bias(brief_currency_bias.get(quote_currency, "neutral"))

    # Count divergences weighted by magnitude of price move relative to asset volatility threshold
    ref_scale = max(signal_threshold * 2.0, 0.005)
    magnitude_factor = min(abs(pct_change) / ref_scale, 3.0)
    if is_reversal:
        # For macro-backed reversal/inflection theses, past momentum naturally opposes
        # the new forward-looking fundamental thesis. Moderate magnitude penalty and cap at 0.30.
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

    # Normalize: 0.0 to 1.0
    raw_cds = divergences / checks
    if is_reversal:
        return min(raw_cds, 0.30)
    return min(raw_cds, 1.0)


async def compute_temporal_cds(
    session: AsyncSession,
    symbol: str,
    settings: Optional[dict] = None,
    is_weekend: Optional[bool] = None,
    now: Optional[datetime] = None,
) -> float:
    """
    Compute temporal CDS: how synchronized are data sources in time?
    High temporal CDS = data sources are from very different time points = unreliable joint analysis.

    Returns: 0.0 (all data synchronized) to 1.0 (maximum temporal spread)
    """
    from monika.core.primitives import clock
    from monika.infrastructure.database.models import FundamentalBrief, PriceOHLCV, TechnicalIndicator, VIXData

    if now is None:
        now = clock.now()
    weekday = now.weekday()  # 0=Monday, 5=Saturday, 6=Sunday
    if is_weekend is None:
        is_weekend = weekday >= 5
    is_monday_open = weekday == 0 and now.hour < 4  # Senin dini hari

    timestamps = {}

    # H4 OHLCV
    h4_ts = (
        await session.execute(
            select(PriceOHLCV.timestamp)
            .where(PriceOHLCV.symbol == symbol)
            .where(PriceOHLCV.timeframe == "H4")
            .where(PriceOHLCV.timestamp <= now)
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if h4_ts:
        ts = h4_ts.replace(tzinfo=timezone.utc) if h4_ts.tzinfo is None else h4_ts
        timestamps["h4_ohlcv"] = (now - ts).total_seconds() / 3600

    # Technical Indicators
    ind_ts = (
        await session.execute(
            select(TechnicalIndicator.timestamp)
            .where(TechnicalIndicator.symbol == symbol)
            .where(TechnicalIndicator.timeframe == "H4")
            .where(TechnicalIndicator.timestamp <= now)
            .order_by(TechnicalIndicator.timestamp.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if ind_ts:
        ts = ind_ts.replace(tzinfo=timezone.utc) if ind_ts.tzinfo is None else ind_ts
        timestamps["indicators"] = (now - ts).total_seconds() / 3600

    # Fundamental Brief
    brief_ts = (
        await session.execute(
            select(FundamentalBrief.generated_at)
            .where(FundamentalBrief.generated_at <= now)
            .order_by(FundamentalBrief.generated_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if brief_ts:
        ts = brief_ts.replace(tzinfo=timezone.utc) if brief_ts.tzinfo is None else brief_ts
        raw_brief_age_h = max(0.0, (now - ts).total_seconds() / 3600)
        max_brief_cadence = float(
            settings.get("data_quality", {}).get("max_stage2_brief_age_hours", 12.0) if settings else 12.0
        )
        timestamps["brief"] = max(0.0, raw_brief_age_h - max_brief_cadence)

    # VIX: SKIP di weekend dan Senin pagi (normal tidak ada update)
    if not (is_weekend or is_monday_open):
        eod_cutoff = clock.get_eod_cutoff(now)
        vix_ts = (
            await session.execute(
                select(VIXData.date).where(VIXData.date <= eod_cutoff).order_by(VIXData.date.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if vix_ts:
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
    max_age = max(ages)
    min_age = min(ages)
    age_spread_hours = max_age - min_age

    max_allowed = 6.0
    if settings:
        max_allowed = settings.get("ssvp", {}).get("temporal_cds_max_age_spread_hours", 6.0)

    # Weekend mode / Market closed handling for 24/5 assets
    is_crypto = symbol.upper().startswith(("BTC", "ETH", "SOL", "XRP"))
    if not is_crypto and (is_weekend or is_monday_open):
        return 0.0  # FX/Commodities markets are closed over the weekend; no temporal drift

    if is_weekend or is_monday_open:
        max_allowed = max_allowed * 2.5  # Toleransi lebih tinggi untuk Crypto di weekend

    if age_spread_hours <= max_allowed:
        return 0.0

    temporal_cds = min((age_spread_hours - max_allowed) / (max_allowed * 2), 1.0)
    return temporal_cds


async def compute_task_cds(session: AsyncSession, symbol: str, current_decision: Optional[str] = None) -> float:
    """
    Compute task CDS: how consistent is the current analysis
    with accumulated decision history?

    High task CDS = current analysis dramatically contradicts recent history
    without structural explanation = possible hallucination.

    Returns: 0.0 (consistent with history) to 1.0 (contradicts history)
    """
    from monika.infrastructure.database.models import AssetAnalysis

    if not current_decision or current_decision not in ("buy", "sell"):
        return 0.0  # WAIT/AVOID decisions don't create consistency risk

    # Get last 5 analyses for this symbol
    recent_analyses = (
        (
            await session.execute(
                select(AssetAnalysis)
                .where(AssetAnalysis.symbol == symbol)
                .where(AssetAnalysis.decision.in_(["buy", "sell", "wait", "avoid"]))
                .order_by(AssetAnalysis.generated_at.desc())
                .limit(5)
            )
        )
        .scalars()
        .all()
    )

    if len(recent_analyses) < 3:
        return 0.0  # Insufficient history

    # Count consecutive WAITs before current analysis
    consecutive_waits = 0
    for analysis in recent_analyses:
        if analysis.decision in ("wait", "avoid"):
            consecutive_waits += 1
        else:
            break

    # If 3+ consecutive WAITs and now suddenly BUY/SELL,
    # apply decaying penalty to break out of self-reinforcing WAIT loops.
    if consecutive_waits >= 3:
        task_cds = max(0.0, 0.25 - (consecutive_waits - 3) * 0.05)
        return task_cds

    # Check for directional flip without structure change
    last_tradeable = None
    for analysis in recent_analyses:
        if analysis.decision in ("buy", "sell"):
            last_tradeable = analysis
            break

    if last_tradeable and last_tradeable.decision != current_decision:
        # Directional flip — check if it's within short timeframe (potentially reactive)
        gen_at = last_tradeable.generated_at
        if gen_at.tzinfo is None:
            gen_at = gen_at.replace(tzinfo=timezone.utc)
        else:
            gen_at = gen_at.astimezone(timezone.utc)
        time_since_last = (datetime.now(timezone.utc) - gen_at).total_seconds() / 3600

        if time_since_last < 4.0:  # Flip within 4 hours
            # Rapid direction change - moderate task CDS
            return 0.25

    return 0.0


async def compute_composite_cds(
    session: AsyncSession,
    symbol: str,
    brief_data: dict,
    current_decision: Optional[str] = None,
    settings: Optional[dict] = None,
) -> tuple[float, dict]:
    """
    Compute full 3-dimensional composite CDS for a symbol.

    Returns: (composite_cds: float, breakdown: dict)
    """
    currency_bias = brief_data.get("currency_bias", {}) if brief_data else {}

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

    spatial = await compute_spatial_cds(session, symbol, currency_bias, is_reversal=is_reversal)
    temporal = await compute_temporal_cds(session, symbol, settings)
    task = await compute_task_cds(session, symbol, current_decision)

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
        f"[CDS-{symbol}] spatial={spatial:.3f} temporal={temporal:.3f} task={task:.3f} → composite={composite:.3f}"
    )

    return round(composite, 3), breakdown


def get_cds_thresholds(settings: Optional[dict] = None) -> dict:
    """Get CDS thresholds from settings or defaults (synchronous fallback)."""
    if settings:
        thresholds = settings.get("ssvp", {}).get("cds_thresholds", {})
        return {
            "warning": thresholds.get("warning", 0.35),
            "sync_trigger": thresholds.get("sync_trigger", 0.50),
            "block_buysell": thresholds.get("block_buysell", 0.65),
            "abort_all": thresholds.get("abort_all", 0.75),
        }
    return {
        "warning": 0.35,
        "sync_trigger": 0.50,
        "block_buysell": 0.65,
        "abort_all": 0.75,
    }


async def get_cds_thresholds_async(session: AsyncSession, settings: Optional[dict] = None) -> dict:
    """Get CDS thresholds, prioritizing dynamic overrides from DB."""
    import json

    from monika.infrastructure.database.models import SystemConfig

    base = get_cds_thresholds(settings)

    try:
        cfg = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == "dynamic_cds_thresholds"))
        ).scalar_one_or_none()

        if cfg and cfg.value:
            overrides = json.loads(cfg.value)
            for k in base.keys():
                if k in overrides:
                    base[k] = overrides[k]

        # Ensure monotonic order and sane bounds
        w = max(0.1, min(0.5, float(base.get("warning", 0.35))))
        s = max(w + 0.05, min(0.65, float(base.get("sync_trigger", 0.50))))
        b = max(s + 0.05, min(0.75, float(base.get("block_buysell", 0.65))))
        a = max(b + 0.05, min(0.95, float(base.get("abort_all", 0.75))))
        base["warning"] = w
        base["sync_trigger"] = s
        base["block_buysell"] = b
        base["abort_all"] = a
    except Exception as e:
        logger.debug(f"Failed to fetch dynamic CDS thresholds: {e}")

    return base
