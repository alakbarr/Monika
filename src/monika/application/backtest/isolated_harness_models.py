"""
IsolatedStrategyBacktestHarness: Institutional Isolated Strategy Backtesting & Walk-Forward Engine.

Provides strictly isolated, zero-lookahead historical bar-by-bar evaluation for any EdgeStrategy subclass.
Features:
1. Zero Lookahead Enforcement: Slices data temporally as of current bar timestamp.
2. Multi-Timeframe Alignment: Accurately feeds H1, M15, H4, and D1 candles using session.info["candle_cache"].
3. Simulation-to-Live Parity: Computes stops/targets matching EdgeStrategyRunner (ATR/ADR intraday levels when unspecified).
4. Realistic Friction Profile: Asset-specific spreads, volatility slippage, and commissions.
5. Institutional Statistical Gating: Integrates Walk-Forward Efficiency (WFE), Deflated Sharpe Ratio (DSR),
   Probabilistic Sharpe Ratio (PSR), and full AlphaValidation (2.0x cost stress, directional bias, split-half consistency).
"""

import asyncio
import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Type, Union

import re as _re
from types import SimpleNamespace
import numpy as np

from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.backtest.alpha_validation import AlphaValidation, validate_alpha
from monika.application.backtest.outcome_evaluator import ASSET_FRICTION_PROFILE
from monika.application.backtest.performance_metrics import (
    compute_trade_statistics,
    window_days_from_trades,
)
from monika.application.backtest.statistical_tests import (
    compute_sample_moments,
    deflated_sharpe_ratio,
    probabilistic_sharpe_ratio,
)
from monika.domain.market.instrument_identity import is_equity_cfd_symbol, symbol_query_aliases
from monika.domain.ports.backtest_port import BacktestTradeRecord as BacktestTrade, get_backtest_data_port
from monika.domain.risk.position_sizing import get_instrument_spec

_RE_EMA = _re.compile(r"EMA_(\d+)")
_RE_SMA = _re.compile(r"SMA_(\d+)")
_RE_RSI = _re.compile(r"RSI_(\d+)")
_RE_FROM = _re.compile(r"FROM\s+([a-zA-Z_][\w]*)")
_RE_GTE = _re.compile(r"timestamp\s*>=\s*'([^']+)'", _re.IGNORECASE)
_RE_LT = _re.compile(r"timestamp\s*<\s*'([^']+)'", _re.IGNORECASE)
_RE_LTE = _re.compile(r"timestamp\s*<=\s*'([^']+)'", _re.IGNORECASE)
_RE_GT = _re.compile(r"timestamp\s*>\s*'([^']+)'", _re.IGNORECASE)
_RE_SYM = _re.compile(r"\bsymbol\s*=\s*'([^']+)'", _re.IGNORECASE)
_RE_SYM_IN = _re.compile(r"\bsymbol\s+IN\s*\(([^)]+)\)", _re.IGNORECASE)

_PARSED_INDICATOR_CACHE: dict[str, tuple[str, int]] = {}
_PARSED_FROM_CACHE: dict[str, str] = {}


def _get_parsed_indicator(stmt_str: str) -> tuple[str, int]:
    cached = _PARSED_INDICATOR_CACHE.get(stmt_str)
    if cached is not None:
        return cached
    if "EMA" in stmt_str:
        m = _RE_EMA.search(stmt_str)
        res = ("EMA", int(m.group(1)) if m else 20)
    elif "SMA" in stmt_str:
        m = _RE_SMA.search(stmt_str)
        res = ("SMA", int(m.group(1)) if m else 20)
    elif "RSI" in stmt_str:
        m = _RE_RSI.search(stmt_str)
        res = ("RSI", int(m.group(1)) if m else 14)
    else:
        res = ("UNKNOWN", 0)
    if len(_PARSED_INDICATOR_CACHE) < 500:
        _PARSED_INDICATOR_CACHE[stmt_str] = res
    return res


def _get_parsed_from(comp_str: str) -> str:
    cached = _PARSED_FROM_CACHE.get(comp_str)
    if cached is not None:
        return cached
    m_from = _RE_FROM.search(comp_str)
    table = (m_from.group(1) if m_from else "").lower()
    if len(_PARSED_FROM_CACHE) < 500:
        _PARSED_FROM_CACHE[comp_str] = table
    return table


logger = logging.getLogger("TradingAgent.IsolatedStrategyHarness")


@dataclass
class StrategyTradeRecord:
    symbol: str
    direction: str
    entry_time: datetime
    entry_price: float
    exit_time: datetime
    exit_price: float
    stop_loss: float
    take_profit: float
    pnl_pct: float
    exit_reason: str
    bars_held: int
    confidence: float
    strategy_id: str
    r_multiple: float = 0.0


@dataclass
class HarnessMetrics:
    total_trades: int
    win_rate_pct: float
    profit_factor: float
    sharpe_ratio: float
    sortino_ratio: float
    max_drawdown_pct: float
    total_pnl_pct: float
    calmar_ratio: float = 0.0
    trade_returns: List[float] = field(default_factory=list)
    trades: List[StrategyTradeRecord] = field(default_factory=list)
    evaluation_errors: int = 0
    error_samples: List[str] = field(default_factory=list)
    per_trade_sharpe: float = 0.0
    t_statistic: float = 0.0
    trades_per_year: Optional[float] = None
    window_days: Optional[float] = None
    is_reliable: bool = False

    @property
    def is_evaluable(self) -> bool:
        """A strategy that raised while being evaluated produced no valid evidence."""
        return self.evaluation_errors == 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_trades": self.total_trades,
            "win_rate_pct": self.win_rate_pct,
            "profit_factor": self.profit_factor,
            "sharpe_ratio": self.sharpe_ratio,
            "sortino_ratio": self.sortino_ratio,
            "max_drawdown_pct": self.max_drawdown_pct,
            "total_pnl_pct": self.total_pnl_pct,
            "calmar_ratio": self.calmar_ratio,
            "evaluation_errors": self.evaluation_errors,
            "per_trade_sharpe": self.per_trade_sharpe,
            "t_statistic": self.t_statistic,
            "trades_per_year": self.trades_per_year,
            "window_days": self.window_days,
            "is_reliable": self.is_reliable,
        }


def _coerce_candle_dt(candle: CandleDict) -> Optional[datetime]:
    raw_t = candle.get("time") or candle.get("timestamp")
    if isinstance(raw_t, datetime):
        return raw_t.replace(tzinfo=timezone.utc) if raw_t.tzinfo is None else raw_t
    if isinstance(raw_t, str) and raw_t:
        try:
            dt = datetime.fromisoformat(raw_t.replace("Z", "+00:00"))
            return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
        except ValueError:
            return None
    return None


def resample_candles(h1_candles: List[CandleDict], factor: int) -> List[CandleDict]:
    """Resamples H1 candles into higher timeframe (e.g. factor=4 for H4, factor=24 for D1)."""
    if not h1_candles:
        return []

    first_dt = _coerce_candle_dt(h1_candles[0])
    calendar_grouped = isinstance(first_dt, datetime) and factor in (4, 24)
    if calendar_grouped:
        chunks = []
        current_chunk = []
        current_key = None
        for c in h1_candles:
            t = _coerce_candle_dt(c)
            if t is None:
                current_chunk.append(c)
                continue
            key = (t.year, t.month, t.day) if factor == 24 else (t.year, t.month, t.day, t.hour // 4)
            if current_key is None:
                current_key = key
                current_chunk.append(c)
            elif key == current_key:
                current_chunk.append(c)
            else:
                if current_chunk:
                    chunks.append(current_chunk)
                current_chunk = [c]
                current_key = key
        if current_chunk:
            chunks.append(current_chunk)
    else:
        # Try native Rust contiguous array resampling if factor chunks align
        try:
            from monika.core.native.rust_bridge import resample_candles_f64

            n_c = len(h1_candles)
            if n_c >= factor:
                ts_arr = np.array([getattr(c, "timestamp", 0) for c in h1_candles], dtype=np.int64)
                o_arr = np.array([float(getattr(c, "open", 0.0)) for c in h1_candles], dtype=np.float64)
                h_arr = np.array([float(getattr(c, "high", 0.0)) for c in h1_candles], dtype=np.float64)
                l_arr = np.array([float(getattr(c, "low", 0.0)) for c in h1_candles], dtype=np.float64)
                c_arr = np.array([float(getattr(c, "close", 0.0)) for c in h1_candles], dtype=np.float64)
                v_arr = np.array([float(getattr(c, "volume", 0.0) or 0.0) for c in h1_candles], dtype=np.float64)

                res_r = resample_candles_f64(ts_arr, o_arr, h_arr, l_arr, c_arr, v_arr, factor=factor)
                if res_r is not None:
                    out_ts, out_o, out_h, out_l, out_c, out_v = res_r
                    res = []
                    for k in range(len(out_ts)):
                        chunk_last_idx = (k + 1) * factor - 1
                        time_val = h1_candles[chunk_last_idx].get("time")
                        res.append(
                            CandleDict(
                                {
                                    "timestamp": int(out_ts[k]),
                                    "time": time_val,
                                    "open": float(out_o[k]),
                                    "high": float(out_h[k]),
                                    "low": float(out_l[k]),
                                    "close": float(out_c[k]),
                                    "volume": float(out_v[k]),
                                }
                            )
                        )
                    return res
        except Exception as exc:
            logger.debug(f"[IsolatedHarness] Rust candle resample fallback to Python: {exc}")

        chunks = [h1_candles[i : i + factor] for i in range(0, len(h1_candles), factor)]

    res = []
    for chunk in chunks:
        if not chunk or (not calendar_grouped and len(chunk) < factor):
            continue
        c_open = chunk[0].open
        c_high = max(c.high for c in chunk)
        c_low = min(c.low for c in chunk)
        c_close = chunk[-1].close
        c_vol = sum(getattr(c, "volume", 0.0) or 0.0 for c in chunk)
        c_time = chunk[-1].get("time")
        c0_time = chunk[0].get("time")
        if calendar_grouped and len(chunk) < factor and isinstance(c0_time, datetime):
            min_close_bar_time = c0_time + timedelta(hours=max(1, factor - 1))
            if not isinstance(c_time, datetime) or c_time < min_close_bar_time:
                c_time = min_close_bar_time
        res.append(
            CandleDict(
                {
                    "timestamp": chunk[-1].timestamp,
                    "time": c_time,
                    "open": float(c_open),
                    "high": float(c_high),
                    "low": float(c_low),
                    "close": float(c_close),
                    "volume": float(c_vol),
                }
            )
        )
    return res


class MockIndicatorRow:
    def __init__(self, value_json: str, timestamp: Optional[datetime] = None):
        self.value_json = value_json
        self.timestamp = timestamp or datetime.now(timezone.utc)


class MockStructureBreakRow:
    def __init__(self, direction: str, formed_at: Optional[datetime] = None):
        self.direction = direction
        self.formed_at = formed_at or datetime.now(timezone.utc)


class MockTimesFMForecastRow:
    def __init__(self, symbol: str, generated_at: Optional[datetime] = None, close_price: float = 1.0):
        import json as _json

        self.id = 1
        self.symbol = symbol
        self.timeframe = "H1"
        self.generated_at = generated_at or datetime.now(timezone.utc)
        self.horizon_steps = 24
        self.quantiles_json = _json.dumps(
            {
                "Q10": [close_price * 0.995] * 24,
                "Q50": [close_price] * 24,
                "Q90": [close_price * 1.005] * 24,
            }
        )
        self.expected_range = close_price * 0.01
        self.quantile_skew = 0.0
        self.volatility_expansion_ratio = 1.0
        self.reachability_envelope = _json.dumps([])
        self.model_backend = "mock_timesfm_backtest"
        self.is_fallback = False


class _PriceRow:
    """Row-like object for multi-column price queries.

    Strategies read price rows in two different ways: attribute access
    (``row.high``) and tuple unpacking (``ts, close = row``). A database row
    supports both, so the harness emulation has to as well.
    """

    __slots__ = ("timestamp", "close", "open", "high", "low", "volume")

    def __init__(self, candle: Any) -> None:
        self.timestamp = getattr(candle, "time", None) or getattr(candle, "timestamp", None)
        self.close = float(getattr(candle, "close", 0.0) or 0.0)
        self.open = float(getattr(candle, "open", 0.0) or 0.0)
        self.high = float(getattr(candle, "high", 0.0) or 0.0)
        self.low = float(getattr(candle, "low", 0.0) or 0.0)
        self.volume = float(getattr(candle, "volume", 0.0) or 0.0)

    def __iter__(self):
        return iter((self.timestamp, self.close))

    def __getitem__(self, index: int):
        return (self.timestamp, self.close)[index]

    def __len__(self) -> int:
        return 2

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"_PriceRow(timestamp={self.timestamp}, close={self.close})"
