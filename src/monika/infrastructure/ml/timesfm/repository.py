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
from monika.domain.risk.timesfm_math import compute_yang_zhang_log_vol
from monika.infrastructure.database.domain_models.market import DXYData, TreasuryYield, VIXData
from monika.infrastructure.database.models import (
    PriceOHLCV,
    TechnicalIndicator,
    TimesFMForecast,
)

logger = logging.getLogger("TradingAgent.TimesFMEngine")


def _causal_daily_shift(rows: list[Any]) -> pd.Series:
    """Shift daily macro observations to D+1 00:00 UTC so bar t sees only D-1 closes."""
    raw_idx = pd.to_datetime([r[0] for r in rows], utc=True)
    idx = pd.DatetimeIndex([ts.replace(hour=0, minute=0, second=0, microsecond=0) for ts in raw_idx]) + pd.Timedelta(
        days=1
    )
    vals = [float(r[1]) for r in rows]
    return pd.Series(vals, index=idx).groupby(level=0).last().sort_index()


async def _fetch_macro_table_series(
    session: AsyncSession,
    cov_name: str,
    now: datetime,
    limit: int,
) -> Optional[pd.Series]:
    key = cov_name.strip().upper()
    if key == "DXY":
        stmt = (
            select(DXYData.date, DXYData.close)
            .where(DXYData.date <= now)
            .order_by(DXYData.date.desc())
            .limit(max(60, limit))
        )
    elif key == "VIX":
        stmt = (
            select(VIXData.date, VIXData.close)
            .where(VIXData.date <= now)
            .order_by(VIXData.date.desc())
            .limit(max(60, limit))
        )
    elif key in ("US10Y", "TNX"):
        stmt = (
            select(TreasuryYield.date, TreasuryYield.yield_percent)
            .where(TreasuryYield.tenor == "10Y", TreasuryYield.date <= now)
            .order_by(TreasuryYield.date.desc())
            .limit(max(60, limit))
        )
    else:
        return None
    rows = list(reversed((await session.execute(stmt)).all()))
    if len(rows) < 20:
        return None
    return _causal_daily_shift(rows)


async def fetch_multivariate_series(
    session: AsyncSession,
    symbol: str,
    multivariate_covariates: List[str],
    timeframe: str = "H1",
    limit: int = 512,
    as_of: Optional[datetime] = None,
) -> Tuple[pd.DataFrame, Dict[str, pd.Series]]:
    """Fetch target OHLCV series and strictly causal forward-filled macro covariates."""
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
            aligned = s.reindex(target_df.index).ffill()
            if not aligned.isna().any():
                covariates[cov_name] = aligned
            continue
        macro_s = await _fetch_macro_table_series(session, cov_name, now, limit)
        if macro_s is not None:
            aligned_m = macro_s.reindex(pd.to_datetime(target_df.index, utc=True), method="ffill")
            if not aligned_m.isna().any():
                aligned_m.index = target_df.index
                covariates[cov_name] = aligned_m

    return target_df, covariates


def _cross_yz_drivers_for_symbol(symbol: str) -> tuple[str, str]:
    sym = symbol.upper()
    if sym in ("US100", "US500", "US30", "DE30", "JP225", "UK100"):
        return ("XAUUSD", "BTCUSD")
    if sym.startswith(("XAU", "XAG", "XTI", "XBR")):
        return ("US500", "BTCUSD")
    return ("US500", "XAUUSD")


async def fetch_cross_asset_yz_covariates(
    session: AsyncSession,
    symbol: str,
    target_index: pd.Index,
    timeframe: str,
    limit: int,
    as_of: Optional[datetime] = None,
) -> Dict[str, pd.Series]:
    """Fetch strictly causal cross-asset Yang-Zhang log-vol covariates aligned to `target_index`."""
    now = as_of or clock.now()
    out: Dict[str, pd.Series] = {}
    for drv in _cross_yz_drivers_for_symbol(symbol):
        if drv == symbol:
            continue
        stmt = (
            select(PriceOHLCV.timestamp, PriceOHLCV.open, PriceOHLCV.high, PriceOHLCV.low, PriceOHLCV.close)
            .where(PriceOHLCV.symbol == drv, PriceOHLCV.timeframe == timeframe)
            .where(PriceOHLCV.timestamp <= now)
            .order_by(PriceOHLCV.timestamp.desc())
            .limit(limit)
        )
        rows = list(reversed((await session.execute(stmt)).all()))
        if len(rows) < 20:
            continue
        ts_idx = pd.to_datetime([r[0] for r in rows], utc=True)
        yz = compute_yang_zhang_log_vol(
            [float(r[1]) for r in rows],
            [float(r[2]) for r in rows],
            [float(r[3]) for r in rows],
            [float(r[4]) for r in rows],
        )
        ser = pd.Series(yz, index=ts_idx).groupby(level=0).last().sort_index()
        aligned = ser.reindex(pd.to_datetime(target_index, utc=True), method="ffill")
        if not aligned.isna().any():
            out[f"{drv}_yz"] = aligned
    return out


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

    raw_quantiles = forecast_dict["quantiles"]
    sota_meta = forecast_dict.get("sota_meta")
    if isinstance(raw_quantiles, dict) and isinstance(sota_meta, dict):
        quantiles_payload: Any = {**raw_quantiles, "_sota_meta": sota_meta}
    else:
        quantiles_payload = raw_quantiles

    record = TimesFMForecast(
        symbol=forecast_dict["symbol"],
        timeframe=forecast_dict.get("timeframe", "H1"),
        generated_at=gen_time,
        horizon_steps=forecast_dict.get("horizon_steps", 24),
        quantiles_json=json.dumps(quantiles_payload),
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
        from monika.infrastructure.ml.timesfm.quantiles import extract_quantile_series

        parsed_q = json.loads(record.quantiles_json)
        sota_meta: Optional[Dict[str, Any]] = None
        if isinstance(parsed_q, dict):
            raw_meta = parsed_q.get("_sota_meta")
            if isinstance(raw_meta, dict):
                sota_meta = raw_meta
            quantiles: Any = extract_quantile_series(parsed_q) or {
                k: v for k, v in parsed_q.items() if k != "_sota_meta"
            }
        else:
            quantiles = parsed_q
        envelope = json.loads(record.reachability_envelope) if record.reachability_envelope else []
        out_dict: Dict[str, Any] = {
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
        if sota_meta is not None:
            out_dict["sota_meta"] = sota_meta
        return out_dict
    except Exception as e:
        logger.error(f"[{symbol}] Failed to parse stored TimesFM forecast: {e}")
        return None


__all__ = [
    "fetch_cross_asset_yz_covariates",
    "fetch_latest_neural_forecast",
    "fetch_multivariate_series",
    "get_baseline_atr",
    "save_neural_forecast",
]
