# ==============================================================================
# File: indicators/smc/models.py
# ==============================================================================

"""Shared dataclasses, timestamp helpers, and causal ATR helpers for SMC."""

from __future__ import annotations

import bisect
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from monika.core.native.rust_bridge import atr_f64

logger = logging.getLogger(__name__)


def _to_utc_datetime(val: Any) -> Optional[datetime]:
    """Convert Timestamp / datetime / ISO string to UTC-aware datetime, or None."""
    if val is None or val == "":
        return None
    try:
        ts = pd.to_datetime(val, utc=True)
        if pd.isna(ts):
            return None
        return ts.to_pydatetime() if hasattr(ts, "to_pydatetime") else ts
    except ValueError, TypeError:
        return None


def _search_ts(timestamps: list[datetime], target_ts: Any, side: str = "right") -> int:
    """Find index in sorted timestamps list using bisect, ensuring timezone alignment."""
    if not timestamps or target_ts is None:
        return 0
    ref_tz = getattr(timestamps[0], "tzinfo", None)
    t = target_ts.to_pydatetime() if hasattr(target_ts, "to_pydatetime") else target_ts
    t_tz = getattr(t, "tzinfo", None)
    if ref_tz is not None and t_tz is None:
        t = t.replace(tzinfo=timezone.utc)
    elif ref_tz is None and t_tz is not None:
        t = t.replace(tzinfo=None)
    if side == "left":
        return bisect.bisect_left(timestamps, t)
    return bisect.bisect_right(timestamps, t)


def _slice_after_timestamp(df: pd.DataFrame, ts_raw: Any) -> pd.DataFrame:
    """
    Return rows strictly after ts_raw using normalized UTC DatetimeIndex comparison.
    Fail-closed: unparseable or missing timestamp yields an empty slice rather than scanning pre-formation bars.
    """
    if df is None or df.empty:
        return df.iloc[0:0] if df is not None else pd.DataFrame()
    ts_utc = _to_utc_datetime(ts_raw)
    if ts_utc is None:
        return df.iloc[0:0]

    idx_dt = pd.to_datetime(df.index, utc=True, errors="coerce")
    valid = ~idx_dt.isna()
    mask = valid & (idx_dt > pd.Timestamp(ts_utc))
    return df.loc[mask]


def _causal_atr_array(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    """
    Compute causal per-bar True Range ATR without look-ahead:
    uses expanding causal True Range mean for bars < period and Wilder ATR for bars >= period.
    """
    n = len(closes)
    if n == 0:
        return np.array([], dtype=np.float64)

    tr = np.empty(n, dtype=np.float64)
    tr[0] = float(highs[0] - lows[0])
    if n > 1:
        tr[1:] = np.maximum(
            highs[1:] - lows[1:],
            np.maximum(np.abs(highs[1:] - closes[:-1]), np.abs(lows[1:] - closes[:-1])),
        )

    out = np.cumsum(tr) / np.arange(1, n + 1, dtype=np.float64)
    if n >= period:
        wilder = atr_f64(highs, lows, closes, period)
        if wilder is None:
            import polars as pl
            from monika.domain.indicators.polars_indicators import compute_atr_polars

            pl_df = pl.DataFrame({"high": highs, "low": lows, "close": closes})
            wilder = compute_atr_polars(pl_df, period=period).to_numpy()
        valid = np.isfinite(wilder)
        out[valid] = wilder[valid]
    return out


def _resolve_reference_time(df: Optional[pd.DataFrame], as_of: Optional[datetime] = None) -> datetime:
    """Resolve deterministic evaluation reference timestamp from as_of or last OHLCV bar."""
    if as_of is not None:
        return as_of if as_of.tzinfo is not None else as_of.replace(tzinfo=timezone.utc)
    if df is not None and not df.empty:
        last_dt = _to_utc_datetime(df.index[-1])
        if last_dt is not None:
            return last_dt
    return datetime(1970, 1, 1, tzinfo=timezone.utc)


@dataclass
class FVGData:
    symbol: str
    timeframe: str
    gap_high: float
    gap_low: float
    direction: str
    formed_at: datetime
    filled_at: Optional[datetime] = None


@dataclass
class OrderBlockData:
    symbol: str
    timeframe: str
    direction: str
    price_high: float
    price_low: float
    formed_at: datetime
    mitigated_at: Optional[datetime] = None
    has_confluent_fvg: bool = False
    confirmed_at: Optional[datetime] = None


@dataclass
class LiquidityZoneData:
    symbol: str
    timeframe: str
    zone_high: float
    zone_low: float
    type: str
    identified_at: datetime


@dataclass
class StructureBreakData:
    symbol: str
    timeframe: str
    type: str
    direction: str
    price: float
    formed_at: datetime


@dataclass
class InducementResult:
    """Outcome of Inducement (IDM) detection."""

    idm_detected: bool = False
    idm_price: float = 0.0
    idm_time: Optional[str] = None
    is_swept: bool = False
    sweep_time: Optional[str] = None
    valid_ob_low: Optional[float] = None
    valid_ob_high: Optional[float] = None
    details: Dict[str, Any] = field(default_factory=dict)


@dataclass
class BreakerBlockResult:
    """Detected Breaker Block or Mitigation Block (failed order block with flipped polarity)."""

    breaker_detected: bool = False
    block_type: str = "BREAKER_BLOCK"
    direction: str = ""
    price_low: float = 0.0
    price_high: float = 0.0
    original_ob_time: Optional[str] = None
    broken_at: Optional[str] = None
    retested: bool = False
    liquidity_swept: bool = False
    strength: float = 1.0


@dataclass
class InvertedFVGResult:
    """Detected Inverted Fair Value Gap (IFVG)."""

    ifvg_detected: bool = False
    direction: str = ""
    price_low: float = 0.0
    price_high: float = 0.0
    midpoint: float = 0.0
    original_fvg_type: str = ""
    original_fvg_time: Optional[str] = None
    inverted_at: Optional[str] = None
    retested: bool = False
    strength: float = 1.0


@dataclass
class JudasSwingResult:
    """Outcome of London Open (08:00 UTC) Judas Swing trap detection."""

    judas_detected: bool = False
    trap_direction: str = ""
    expansion_extreme: float = 0.0
    rejection_ratio: float = 0.0
    asian_high: float = 0.0
    asian_low: float = 0.0
    timestamp: Optional[str] = None
    details: str = ""


@dataclass
class EqualPoolResult:
    """Engineered Liquidity Pool formed by Equal Highs (EQH) or Equal Lows (EQL)."""

    pool_type: str = ""
    price_level: float = 0.0
    touch_count: int = 0
    tolerance_pips: float = 0.0
    swing_times: List[str] = field(default_factory=list)
    is_swept: bool = False


FVG_MAX_DISTANCE: dict[str, float] = {
    "XAUUSD": 0.07,
    "XTIUSD": 0.10,
    "XBRUSD": 0.10,
    "BTCUSD": 0.18,
    "EURUSD": 0.035,
    "GBPUSD": 0.035,
    "USDJPY": 0.035,
    "AUDUSD": 0.030,
}


def get_fvg_max_distance(symbol: str) -> float:
    """Return maximum allowed FVG distance ratio by asset class."""
    clean = symbol.upper().replace(".M", "").replace("/", "")
    if clean in FVG_MAX_DISTANCE:
        return FVG_MAX_DISTANCE[clean]
    if any(k in clean for k in ("BTC", "ETH", "SOL")):
        return 0.18
    if any(k in clean for k in ("XAU", "GOLD")):
        return 0.07
    if any(k in clean for k in ("XTI", "XBR", "OIL", "USOIL", "UKOIL")):
        return 0.10
    if any(k in clean for k in ("US30", "NAS100", "SPX500", "GER40")):
        return 0.05
    return 0.035
