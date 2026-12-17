# ==============================================================================
# File: infrastructure/ml/timesfm/repository.py
# ==============================================================================

"""Database persistence and historical series queries for TimesFM 3.0 forecasts."""

import asyncio
from datetime import datetime, timedelta
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

import monika.core.primitives.clock as clock
from monika.infrastructure.database.models import (
    PriceOHLCV,
    TechnicalIndicator,
    TimesFMForecast,
)

logger = logging.getLogger("TradingAgent.TimesFMEngine")


async def fetch_multivariate_series(
    session: AsyncSession,
    symbol: str,
    multivariate_covariates: List[str],
    timeframe: str = "H1",
    limit: int = 512,
    as_of: Optional[datetime] = None,
) -> Tuple[pd.DataFrame, Dict[str, pd.Series]]:
    """Fetch target OHLCV series and causal forward-filled macro covariates."""
    now = as_of or clock.now()
    stmt = (
        select(PriceOHLCV)
        .where(PriceOHLCV.symbol == symbol, PriceOHLCV.timeframe == timeframe)
        .where(PriceOHLCV.timestamp <= now)
        .order_by(PriceOHLCV.timestamp.desc())
        .limit(limit)
    )
    res = await session.execute(stmt)
    target_rows = list(reversed(res.scalars().all()))

    if not target_rows or len(target_rows) < 30:
        return pd.DataFrame(), {}

    target_df = pd.DataFrame(
        [
            {
                "timestamp": r.timestamp,
                "open": r.open,
                "high": r.high,
                "low": r.low,
                "close": r.close,
                "volume": r.volume or 0.0,
            }
            for r in target_rows
        ]
    ).set_index("timestamp")

    covariates: Dict[str, pd.Series] = {}
    for cov_name in multivariate_covariates:
        if cov_name == symbol:
            continue
        cov_stmt = (
            select(PriceOHLCV.timestamp, PriceOHLCV.close)
            .where(PriceOHLCV.symbol == cov_name, PriceOHLCV.timeframe == timeframe)
            .where(PriceOHLCV.timestamp <= now)
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(limit)
        )
        c_res = await session.execute(cov_stmt)
        c_rows = list(reversed(c_res.all()))
        if c_rows and len(c_rows) >= 20:
            s = pd.Series({r[0]: r[1] for r in c_rows})
            covariates[cov_name] = s.reindex(target_df.index).ffill()

    return target_df, covariates


async def get_baseline_atr(
    session: AsyncSession,
    symbol: str,
    timeframe: str = "H1",
    as_of: Optional[datetime] = None,
) -> float:
    """Fetch latest ATR_14 indicator for volatility expansion normalization."""
    eff_as_of = as_of or clock.get_simulated_now() or clock.now()
    stmt = select(TechnicalIndicator).where(
        TechnicalIndicator.symbol == symbol,
        TechnicalIndicator.timeframe == timeframe,
        TechnicalIndicator.indicator_name == "ATR_14",
        TechnicalIndicator.timestamp <= eff_as_of,
    )
    stmt = stmt.order_by(desc(TechnicalIndicator.timestamp)).limit(1)
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row and row.value_json:
        try:
            data = json.loads(row.value_json)
            if isinstance(data, (int, float)):
                return float(data)
            if isinstance(data, dict):
                return float(data.get("atr", data.get("value", 0.0)))
        except Exception as exc:
            logger.debug("[TimesFM] ATR normalization fallback skipped: %s", exc)
    return 0.0


async def save_neural_forecast(session: AsyncSession, forecast_dict: Dict[str, Any]) -> TimesFMForecast:
    """Persist neural TimesFM quantile projection to database (fail closed against fallback data)."""
    if bool(forecast_dict.get("is_fallback", False)):
        raise ValueError("Refusing to persist synthetic statistical fallback TimesFM forecast (is_fallback=True).")

    gen_time = forecast_dict.get("generated_at") or clock.now()
    if isinstance(gen_time, str):
        gen_time = datetime.fromisoformat(gen_time.replace("Z", "+00:00"))

    record = TimesFMForecast(
        symbol=forecast_dict["symbol"],
        timeframe=forecast_dict.get("timeframe", "H1"),
        generated_at=gen_time,
        horizon_steps=forecast_dict.get("horizon_steps", 24),
        quantiles_json=json.dumps(forecast_dict["quantiles"]),
        expected_range=float(forecast_dict["expected_range"]),
        quantile_skew=float(forecast_dict["quantile_skew"]),
        volatility_expansion_ratio=float(forecast_dict["volatility_expansion_ratio"]),
        reachability_envelope=json.dumps(forecast_dict.get("reachability_envelope", [])),
        model_backend=forecast_dict.get("model_backend", "neural_timesfm_3.0"),
        is_fallback=False,
    )
    session.add(record)
    await session.flush()
    return record


async def fetch_latest_neural_forecast(
    session: AsyncSession,
    symbol: str,
    timeframe: str = "H1",
    max_age_hours: float = 8.0,
    as_of: Optional[datetime] = None,
) -> Optional[Dict[str, Any]]:
    """Retrieve latest non-stale neural TimesFM forecast respecting point-in-time as_of cutoff."""
    ref_time = as_of if as_of is not None else clock.now()
    cutoff = ref_time - timedelta(hours=max_age_hours)

    stmt = (
        select(TimesFMForecast)
        .where(TimesFMForecast.symbol == symbol, TimesFMForecast.timeframe == timeframe)
        .where(TimesFMForecast.is_fallback.is_(False))
        .where(TimesFMForecast.generated_at >= cutoff)
        .where(TimesFMForecast.generated_at <= ref_time)
        .order_by(desc(TimesFMForecast.generated_at))
        .limit(1)
    )
    exec_res = await session.execute(stmt)
    record = None
    if hasattr(exec_res, "scalar_one_or_none"):
        record = exec_res.scalar_one_or_none()
        if asyncio.iscoroutine(record):
            record = await record
    if not record or not hasattr(record, "quantiles_json") or getattr(record, "is_fallback", False) is True:
        return None

    try:
        quantiles = json.loads(record.quantiles_json)
        envelope = json.loads(record.reachability_envelope) if record.reachability_envelope else []
        return {
            "id": record.id,
            "symbol": record.symbol,
            "timeframe": record.timeframe,
            "generated_at": record.generated_at,
            "horizon_steps": record.horizon_steps,
            "quantiles": quantiles,
            "expected_range": record.expected_range,
            "quantile_skew": record.quantile_skew,
            "volatility_expansion_ratio": record.volatility_expansion_ratio,
            "reachability_envelope": envelope,
            "model_backend": getattr(record, "model_backend", "neural_timesfm_3.0"),
            "is_fallback": False,
        }
    except Exception as e:
        logger.error(f"[{symbol}] Failed to parse stored TimesFM forecast: {e}")
        return None


__all__ = [
    "fetch_latest_neural_forecast",
    "fetch_multivariate_series",
    "get_baseline_atr",
    "save_neural_forecast",
]
