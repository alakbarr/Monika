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
import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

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
from monika.domain.risk.position_sizing import get_instrument_spec
from monika.infrastructure.database.models import BacktestTrade, PriceOHLCV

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
        res.append(
            CandleDict(
                {
                    "timestamp": chunk[-1].timestamp,
                    "time": chunk[-1].get("time"),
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


class ZeroLookaheadSliceSession(AsyncSession):
    """
    Proxy AsyncSession providing strictly zero-lookahead temporal slices across multiple timeframes.
    Supports session.info['candle_cache'] and smart dispatching of direct session.execute(stmt) queries:
    1. Synchronized multi-timeframe candles (H1, M15, H4, D1).
    2. Scalar float series if PriceOHLCV.close or volume is queried directly.
    3. Simulates TechnicalIndicator rows (EMA, ATR) and StructureBreak rows from historical candle cache.
    """

    def __init__(
        self,
        candle_cache: Dict[tuple[str, str], List[CandleDict]],
        as_of_time: datetime,
        symbol: str = "EURUSD",
    ):
        super().__init__()
        self.candle_cache = candle_cache
        self.as_of_time = as_of_time
        self.symbol = symbol.upper()
        full_cache: Dict[Any, List[CandleDict]] = dict(candle_cache)
        as_of_str = str(as_of_time) if as_of_time is not None else None
        for (sym, tf), c_list in list(candle_cache.items()):
            if as_of_str is not None:
                full_cache[(sym, tf, as_of_str)] = c_list
            full_cache[(sym, tf, None)] = c_list
        self._custom_info: Dict[str, Any] = {"candle_cache": full_cache}

    @property
    def info(self) -> Dict[str, Any]:
        return self._custom_info

    def _resolve_target_symbols(self, comp_str: str) -> tuple[list[str], bool]:
        syms: list[str] = []
        m_eq = _RE_SYM.search(comp_str)
        if m_eq:
            syms.append(m_eq.group(1).strip().upper())
        m_in = _RE_SYM_IN.search(comp_str)
        if m_in:
            for item in m_in.group(1).split(","):
                clean = item.strip().strip("'").strip('"').strip().upper()
                if clean and clean not in syms:
                    syms.append(clean)
        if syms:
            return syms, True
        return [self.symbol], False

    def _lookup_candles(self, target_syms: list[str], tf: str, *, allow_fallback: bool) -> List[CandleDict]:
        for sym in target_syms:
            for candidate in [sym] + [a for a in sorted(symbol_query_aliases(sym)) if a != sym]:
                direct = self.candle_cache.get((candidate, tf))
                if direct:
                    return list(direct)
        for sym in target_syms:
            for candidate in [sym] + [a for a in sorted(symbol_query_aliases(sym)) if a != sym]:
                h1 = self.candle_cache.get((candidate, "H1"))
                if h1:
                    if tf == "H4":
                        return resample_candles(h1, 4)
                    if tf == "D1":
                        return resample_candles(h1, 24)
                    return list(h1)
        if allow_fallback:
            for alt_tf in ("H1", "M15", "H4", "D1"):
                cand = self.candle_cache.get((self.symbol, alt_tf))
                if cand:
                    return list(cand)
        return []

    async def execute(self, stmt, *args, **kwargs):
        import json as _json

        class _SliceScalarResult:
            def __init__(self, data, is_asc: bool = False):
                self._data = data
                self._is_asc = is_asc

            def scalars(self):
                return self

            def all(self):
                return list(self._data) if self._is_asc else list(reversed(self._data))

            def scalar_one_or_none(self):
                return self._data[-1] if self._data else None

            def first(self):
                return self._data[0] if (self._is_asc and self._data) else (self._data[-1] if self._data else None)

        try:
            comp_str = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        except Exception:
            comp_str = str(stmt)
        stmt_str = comp_str.upper()

        tf = "H1"
        for candidate_tf in ("M15", "H4", "D1", "H1"):
            if f"'{candidate_tf}'" in stmt_str or f'"{candidate_tf}"' in stmt_str:
                tf = candidate_tf
                break

        target_syms, explicit_sym = self._resolve_target_symbols(comp_str)
        h1_candles = self._lookup_candles(target_syms, tf, allow_fallback=not explicit_sym)
        if not h1_candles and not explicit_sym:
            h1_candles = self.candle_cache.get((self.symbol, "H1"), [])
        last_close = float(h1_candles[-1].close) if h1_candles else 1.0

        # 1. TechnicalIndicator query dispatch
        if "TECHNICALINDICATOR" in stmt_str or "INDICATOR" in stmt_str:
            if "ATR" in stmt_str:
                atr_val = last_close * 0.005
                if len(h1_candles) >= 15:
                    recent_h1 = h1_candles[-15:]
                    trs = [
                        max(
                            recent_h1[j].high - recent_h1[j].low,
                            abs(recent_h1[j].high - recent_h1[j - 1].close),
                            abs(recent_h1[j].low - recent_h1[j - 1].close),
                        )
                        for j in range(1, len(recent_h1))
                    ]
                    atr_val = float(np.mean(trs[-14:])) if trs else atr_val
                mock_row = MockIndicatorRow(
                    value_json=_json.dumps({"atr": round(atr_val, 5), "value": round(atr_val, 5)}),
                    timestamp=self.as_of_time,
                )
                return _SliceScalarResult([mock_row])

            elif "EMA" in stmt_str:
                kind, period = _get_parsed_indicator(stmt_str)
                if len(h1_candles) >= period:
                    closes = [float(c.close) for c in h1_candles]
                    alpha = 2.0 / (period + 1.0)
                    ema = closes[0]
                    for c in closes[1:]:
                        ema = alpha * c + (1.0 - alpha) * ema
                    ema_val = round(ema, 5)
                else:
                    ema_val = round(last_close, 5)
                mock_row = MockIndicatorRow(
                    value_json=_json.dumps({"value": ema_val}),
                    timestamp=self.as_of_time,
                )
                return _SliceScalarResult([mock_row])

            elif "SMA" in stmt_str:
                kind, period = _get_parsed_indicator(stmt_str)
                if len(h1_candles) >= period:
                    sma_val = round(float(np.mean([float(c.close) for c in h1_candles[-period:]])), 5)
                else:
                    sma_val = round(last_close, 5)
                mock_row = MockIndicatorRow(
                    value_json=_json.dumps({"value": sma_val, "sma": sma_val}),
                    timestamp=self.as_of_time,
                )
                return _SliceScalarResult([mock_row])

            elif "RSI" in stmt_str:
                kind, period = _get_parsed_indicator(stmt_str)
                if len(h1_candles) >= period + 1:
                    closes = [float(c.close) for c in h1_candles]
                    diffs = [closes[k] - closes[k - 1] for k in range(1, len(closes))]
                    recent_diffs = diffs[-period:]
                    gains = [d for d in recent_diffs if d > 0]
                    losses = [-d for d in recent_diffs if d < 0]
                    avg_gain = sum(gains) / period if gains else 0.0
                    avg_loss = sum(losses) / period if losses else 0.0
                    if avg_loss == 0.0:
                        rsi_val = 100.0 if avg_gain > 0 else 50.0
                    else:
                        rs = avg_gain / avg_loss
                        rsi_val = round(100.0 - (100.0 / (1.0 + rs)), 2)
                else:
                    rsi_val = 50.0
                mock_row = MockIndicatorRow(
                    value_json=_json.dumps({"value": rsi_val, "rsi": rsi_val}),
                    timestamp=self.as_of_time,
                )
                return _SliceScalarResult([mock_row])

            elif "BOLLINGER" in stmt_str or "BB" in stmt_str:
                period = 20
                if len(h1_candles) >= period:
                    closes = [float(c.close) for c in h1_candles[-period:]]
                    mean_val = float(np.mean(closes))
                    std_val = float(np.std(closes, ddof=1)) if len(closes) > 1 else 0.0
                    upper = round(mean_val + 2.0 * std_val, 5)
                    lower = round(mean_val - 2.0 * std_val, 5)
                    mid = round(mean_val, 5)
                else:
                    mid = round(last_close, 5)
                    upper = round(last_close * 1.01, 5)
                    lower = round(last_close * 0.99, 5)
                mock_row = MockIndicatorRow(
                    value_json=_json.dumps({"value": mid, "middle": mid, "upper": upper, "lower": lower}),
                    timestamp=self.as_of_time,
                )
                return _SliceScalarResult([mock_row])

            elif "ADX" in stmt_str:
                mock_row = MockIndicatorRow(
                    value_json=_json.dumps({"value": 25.0, "adx": 25.0}),
                    timestamp=self.as_of_time,
                )
                return _SliceScalarResult([mock_row])

            else:
                mock_row = MockIndicatorRow(
                    value_json=_json.dumps({"value": last_close}),
                    timestamp=self.as_of_time,
                )
                return _SliceScalarResult([mock_row])

        # 2. StructureBreak query dispatch
        if "STRUCTUREBREAK" in stmt_str or "STRUCTURE_BREAK" in stmt_str:
            if len(h1_candles) >= 5:
                direction = "bullish" if h1_candles[-1].close >= h1_candles[-5].close else "bearish"
                mock_break = MockStructureBreakRow(direction=direction, formed_at=self.as_of_time)
                return _SliceScalarResult([mock_break])
            return _SliceScalarResult([])

        # 3. TimesFM forecast query dispatch
        if "TIMESFM" in stmt_str:
            mock_tfm = MockTimesFMForecastRow(
                symbol=self.symbol,
                generated_at=self.as_of_time,
                close_price=last_close,
            )
            return _SliceScalarResult([mock_tfm])

        # 4. Auxiliary tables without a candle-backed implementation return no rows.
        #    Order blocks, FVG zones, swing points and friends cannot be rebuilt
        #    from candles, so the slice session must answer with an empty result
        #    exactly like a database without those rows. Falling through to the
        #    candle branch would hand the strategy candle rows where it expects
        #    zone rows, which fails with an unrelated AttributeError.
        source_table = _get_parsed_from(comp_str)
        if source_table and source_table != "price_ohlcv":
            return _SliceScalarResult([])

        # 5. Filtered candle series matching resolved target symbol & timeframe
        candles = list(h1_candles)

        is_asc = " ASC" in stmt_str or "ASCENDING" in stmt_str
        filtered = list(candles)
        try:
            m_gte = _RE_GTE.search(comp_str)
            m_lt = _RE_LT.search(comp_str)
            m_lte = _RE_LTE.search(comp_str)
            m_gt = _RE_GT.search(comp_str)

            def _get_time(c):
                t = getattr(c, "time", None) or getattr(c, "timestamp", None)
                if isinstance(t, str):
                    try:
                        t = datetime.fromisoformat(t)
                    except Exception:
                        return None
                if isinstance(t, datetime):
                    return t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t
                return None

            if m_gte:
                t_gte = datetime.fromisoformat(m_gte.group(1)).replace(tzinfo=timezone.utc)
                filtered = [c for c in filtered if (ct := _get_time(c)) is not None and ct >= t_gte]
            if m_gt:
                t_gt = datetime.fromisoformat(m_gt.group(1)).replace(tzinfo=timezone.utc)
                filtered = [c for c in filtered if (ct := _get_time(c)) is not None and ct > t_gt]
            if m_lt:
                t_lt = datetime.fromisoformat(m_lt.group(1)).replace(tzinfo=timezone.utc)
                filtered = [c for c in filtered if (ct := _get_time(c)) is not None and ct < t_lt]
            if m_lte:
                t_lte = datetime.fromisoformat(m_lte.group(1)).replace(tzinfo=timezone.utc)
                if not (filtered and (last_ct := _get_time(filtered[-1])) is not None and last_ct <= t_lte):
                    filtered = [c for c in filtered if (ct := _get_time(c)) is not None and ct <= t_lte]
        except Exception as exc:
            raise RuntimeError(f"ZeroLookaheadSliceSession failed to parse time filter (fail-closed): {exc}") from exc

        # Which columns are actually selected? The SQL text cannot answer this:
        # every time-filtered query mentions price_ohlcv.timestamp in its WHERE
        # clause, so a text search would wrongly treat it as a selected column.
        selected_columns: set[str] = set()
        try:
            selected_columns = {str(getattr(col, "name", "")).lower() for col in stmt.selected_columns}
        except Exception:
            selected_columns = set()

        # A query that selects the timestamp together with the close must return
        # rows that behave like database rows: attribute access (row.timestamp)
        # and tuple unpacking (ts, close = row) both have to work. Returning a
        # flat list of floats silently breaks strategies that unpack the rows.
        selects_timestamp = "timestamp" in selected_columns
        selects_close = "close" in selected_columns
        if selects_close and selects_timestamp:
            rows = [_PriceRow(c) for c in filtered]
            return _SliceScalarResult(rows, is_asc=is_asc)

        # If scalar column like .close was queried (e.g. tsm_momentum):
        if selects_close and not selects_timestamp:
            float_closes = [float(c.close) for c in filtered]
            return _SliceScalarResult(float_closes, is_asc=is_asc)
        elif "volume" in selected_columns and not selects_close:
            float_vols = [float(getattr(c, "volume", 0.0) or 0.0) for c in filtered]
            return _SliceScalarResult(float_vols, is_asc=is_asc)

        return _SliceScalarResult(filtered, is_asc=is_asc)

    async def commit(self):
        pass

    async def rollback(self):
        pass


class IsolatedStrategyBacktestHarness:
    """
    Isolated Backtesting & Walk-Forward Optimization Harness for EdgeStrategy instances.
    Enforces deterministic clock freezing, multi-timeframe alignment, and conservative execution.
    """

    def __init__(
        self,
        strategy: Optional[Union[Type[EdgeStrategy], EdgeStrategy]] = None,
        symbol: str = "EURUSD",
        settings: Optional[Dict[str, Any]] = None,
        strategy_cls: Optional[Union[Type[EdgeStrategy], EdgeStrategy]] = None,
        strategy_params: Optional[Dict[str, Any]] = None,
        custom_friction_profile: Optional[Dict[str, Dict[str, float]]] = None,
        fail_fast_on_error: bool = False,
        parity_mode: bool = False,
        initial_equity: float = 10000.0,
    ):
        target_strat = strategy if strategy is not None else strategy_cls
        if target_strat is None:
            raise ValueError("Either strategy or strategy_cls must be provided.")
        self.settings = dict(settings or {})
        self.strategy_params = dict(strategy_params or {})
        self.symbol = symbol.upper()
        self.strategy_cls = target_strat if isinstance(target_strat, type) else target_strat.__class__
        self.strategy_instance = target_strat if not isinstance(target_strat, type) else None
        self.fail_fast_on_error = fail_fast_on_error
        self.parity_mode = bool(parity_mode)
        self.initial_equity = float(initial_equity)
        self.last_gap_report: Optional[tuple[int, float]] = None

        # Build friction profile
        friction_dict = dict(ASSET_FRICTION_PROFILE)
        if custom_friction_profile:
            friction_dict.update(custom_friction_profile)
        default_friction = (
            {"spread_pips": 2.0, "slippage_pips": 1.0}
            if is_equity_cfd_symbol(self.symbol)
            else {"spread_pips": 1.5, "slippage_pips": 0.5}
        )
        self.friction = friction_dict.get(self.symbol, default_friction)

        # Pip size determination via SSOT InstrumentSpec
        spec = get_instrument_spec(self.symbol)
        self.pip_size = float(getattr(spec, "pip_size", 0.0001) or 0.0001)

        self.spread_cost = self.friction.get("spread_pips", 1.5) * self.pip_size
        self.slippage_cost = self.friction.get("slippage_pips", 0.5) * self.pip_size

    def _get_strategy_instance(self) -> EdgeStrategy:
        if self.strategy_instance is not None:
            inst = self.strategy_instance
        else:
            try:
                inst = self.strategy_cls(self.settings)
            except TypeError:
                try:
                    inst = self.strategy_cls(**self.settings)
                except TypeError:
                    inst = self.strategy_cls()

        if self.strategy_params and hasattr(inst, "cfg"):
            inst.cfg = dict(getattr(inst, "cfg", {}))
            inst.cfg.update(self.strategy_params)
        return inst

    async def fetch_historical_candles(
        self,
        session: AsyncSession,
        timeframe: str = "H1",
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        limit: int = 1500,
        symbol_override: Optional[str] = None,
    ) -> List[CandleDict]:
        """Fetch historical candles in strictly chronological order."""
        target_sym = (symbol_override or self.symbol).upper()
        aliases = symbol_query_aliases(target_sym)
        sym_filter = PriceOHLCV.symbol.in_(aliases) if len(aliases) > 1 else (PriceOHLCV.symbol == target_sym)
        stmt = select(PriceOHLCV).where(
            sym_filter,
            PriceOHLCV.timeframe == timeframe.upper(),
        )
        if start_date:
            stmt = stmt.where(PriceOHLCV.timestamp >= start_date)
        if end_date:
            stmt = stmt.where(PriceOHLCV.timestamp <= end_date)
        stmt = stmt.order_by(PriceOHLCV.timestamp.desc()).limit(limit)

        rows = (await session.execute(stmt)).scalars().all()
        if len(rows) > 1 and hasattr(rows[0], "timestamp") and hasattr(rows[-1], "timestamp"):
            if rows[0].timestamp and rows[-1].timestamp and rows[0].timestamp > rows[-1].timestamp:
                chronological_rows = list(reversed(rows))
            else:
                chronological_rows = list(rows)
        else:
            chronological_rows = list(rows)

        candles = [
            CandleDict(
                {
                    "timestamp": getattr(r, "timestamp", None),
                    "time": getattr(r, "timestamp", None),
                    "open": float(getattr(r, "open", 0.0)),
                    "high": float(getattr(r, "high", 0.0)),
                    "low": float(getattr(r, "low", 0.0)),
                    "close": float(getattr(r, "close", 0.0)),
                    "volume": float(getattr(r, "volume", 0.0) or 0.0),
                }
            )
            for r in chronological_rows
        ]
        if len(candles) >= 2:
            from monika.application.backtest.price_series import CanonicalPriceLoader

            ts_list = [dt for c in candles if (dt := _coerce_candle_dt(c)) is not None]
            if len(ts_list) >= 2:
                self.last_gap_report = CanonicalPriceLoader(self.settings).count_gaps(
                    ts_list, symbol=target_sym, timeframe=timeframe.upper()
                )
        return candles

    def _calculate_atr(self, candles: List[CandleDict], period: int = 14) -> float:
        """Compute Wilder's ATR over a candle slice."""
        if len(candles) < period + 1:
            return float(candles[-1].close) * 0.005 if candles else 0.001
        sub = candles[-(period + 1) :]
        tr_list = []
        for j in range(1, len(sub)):
            c = sub[j]
            prev_c = sub[j - 1]
            tr = max(
                c.high - c.low,
                abs(c.high - prev_c.close),
                abs(c.low - prev_c.close),
            )
            tr_list.append(tr)
        return float(np.mean(tr_list)) if tr_list else float(candles[-1].close) * 0.005

    def _resolve_sl_tp(
        self,
        sig: EdgeSignal,
        entry_price: float,
        atr: float,
        strat_instance: Optional[EdgeStrategy] = None,
    ) -> tuple[Optional[float], Optional[float]]:
        """Resolves Stop Loss and Take Profit levels respecting dynamic strategy params.

        Synthetic harness fabrication with ungrounded default multipliers is eliminated.
        If self-contained levels or explicit strategy multipliers are absent, returns (None, None).
        """
        if sig.stop_loss is not None and sig.take_profit is not None:
            return float(sig.stop_loss), float(sig.take_profit)

        sl_mult = None
        tp_mult = None
        if isinstance(sig.meta, dict):
            sl_mult = sig.meta.get("sl_atr_multiplier")
            tp_mult = sig.meta.get("tp_sl_multiplier")
        if sl_mult is None and self.strategy_params:
            sl_mult = self.strategy_params.get("sl_atr_multiplier")
        if tp_mult is None and self.strategy_params:
            tp_mult = self.strategy_params.get("tp_sl_multiplier")
        if sl_mult is None and strat_instance and hasattr(strat_instance, "cfg"):
            sl_mult = strat_instance.cfg.get("sl_atr_multiplier")
        if tp_mult is None and strat_instance and hasattr(strat_instance, "cfg"):
            tp_mult = strat_instance.cfg.get("tp_sl_multiplier")

        if sl_mult is None or tp_mult is None:
            # Self-contained bracket or explicit strategy parameter is mandatory.
            # Never fabricate arbitrary synthetic default brackets.
            return None, None

        sl_atr = float(sl_mult)
        tp_ratio = float(tp_mult)

        sl_dist = atr * sl_atr
        tp_dist = sl_dist * tp_ratio

        if sig.direction == "buy":
            sl = entry_price - sl_dist
            tp = entry_price + tp_dist
        else:
            sl = entry_price + sl_dist
            tp = entry_price - tp_dist

        return sl, tp

    def _calculate_trade_pnl(
        self,
        direction: str,
        entry_price: float,
        exit_price: float,
        sl: float,
    ) -> tuple[float, float, float]:
        """
        Calculates risk-normalized return (R-multiple) and standardized equity return.
        1R = initial distance to stop loss.
        Standard return normalized to 1.0% equity risk per trade.
        Returns: (equity_return, pnl_pct, r_multiple)
        """
        price_diff = (exit_price - entry_price) if direction == "buy" else (entry_price - exit_price)
        risk_dist = abs(entry_price - sl)
        if risk_dist > 1e-7:
            r_multiple = price_diff / risk_dist
        else:
            r_multiple = (price_diff / entry_price) * 100.0 if entry_price > 0 else 0.0

        equity_return = r_multiple * 0.01
        pnl_pct = r_multiple * 1.0
        return round(equity_return, 5), round(pnl_pct, 3), round(r_multiple, 3)

    async def run_simulation(
        self,
        session: AsyncSession,
        start_date: Optional[datetime] = None,
        end_date: Optional[datetime] = None,
        lookback_candles: int = 1000,
        min_candles: int = 60,
        burn_in_bars: int = 20,
        max_hold_bars: int = 24,
    ) -> HarnessMetrics:
        """
        Executes zero-lookahead historical bar-by-bar simulation for this strategy.
        Enforces frozen simulated clock per bar stepping to eliminate lookahead bias.
        """
        from zoneinfo import ZoneInfo

        from monika.core.primitives.clock import frozen_time

        strat_instance = self._get_strategy_instance()
        strat_id = str(getattr(strat_instance, "strategy_id", "unknown") or "unknown")
        exec_tf = str(
            getattr(strat_instance, "execution_timeframe", None)
            or getattr(strat_instance, "entry_timeframe", "H1")
            or "H1"
        ).upper()
        bar_delta_map = {
            "M15": timedelta(minutes=15),
            "H1": timedelta(hours=1),
            "H4": timedelta(hours=4),
            "D1": timedelta(days=1),
        }
        bar_delta = bar_delta_map.get(exec_tf, timedelta(hours=1))

        h1_candles = await self.fetch_historical_candles(
            session=session,
            timeframe="H1",
            start_date=start_date,
            end_date=end_date,
            limit=lookback_candles,
        )
        m15_candles = await self.fetch_historical_candles(
            session=session,
            timeframe="M15",
            start_date=start_date,
            end_date=end_date,
            limit=lookback_candles * 4,
        )
        h4_candles = await self.fetch_historical_candles(
            session=session,
            timeframe="H4",
            start_date=start_date,
            end_date=end_date,
            limit=max(100, lookback_candles // 4),
        )
        if not h4_candles and h1_candles:
            h4_candles = resample_candles(h1_candles, 4)

        d1_candles = await self.fetch_historical_candles(
            session=session,
            timeframe="D1",
            start_date=start_date,
            end_date=end_date,
            limit=max(260, lookback_candles),
        )
        if not d1_candles and h1_candles:
            d1_candles = resample_candles(h1_candles, 24)

        us500_d1_candles: List[CandleDict] = []
        if is_equity_cfd_symbol(self.symbol) or strat_id == "connors_rsi2_equity":
            us500_d1_candles = await self.fetch_historical_candles(
                session=session,
                timeframe="D1",
                start_date=start_date,
                end_date=end_date,
                limit=max(260, lookback_candles),
                symbol_override="US500",
            )

        if exec_tf == "M15" and m15_candles:
            primary_candles = m15_candles
        elif exec_tf == "H4" and h4_candles:
            primary_candles = h4_candles
        elif exec_tf == "D1" and d1_candles:
            primary_candles = d1_candles
        else:
            primary_candles = h1_candles if h1_candles else (d1_candles or h4_candles or m15_candles)
            if primary_candles is d1_candles and d1_candles:
                bar_delta = timedelta(days=1)

        if len(primary_candles) < min_candles:
            logger.info(
                f"[IsolatedHarness] Insufficient {exec_tf} candles for {self.symbol} "
                f"({len(primary_candles)} < {min_candles}). Returning empty metrics."
            )
            return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        trade_records: List[StrategyTradeRecord] = []
        trade_returns: List[float] = []
        evaluation_errors = 0
        error_samples: List[str] = []
        parity_equity = float(self.initial_equity)
        parity_sizer = None
        parity_gate = None
        if self.parity_mode:
            from monika.domain.risk.position_sizing import PositionSizer
            from monika.domain.risk.risk_gate import RiskGate

            parity_sizer = PositionSizer(self.settings)
            parity_gate = RiskGate(self.settings)

        primary_opens = np.array([float(c.open) for c in primary_candles], dtype=np.float64)
        primary_highs = np.array([float(c.high) for c in primary_candles], dtype=np.float64)
        primary_lows = np.array([float(c.low) for c in primary_candles], dtype=np.float64)
        primary_closes = np.array([float(c.close) for c in primary_candles], dtype=np.float64)
        primary_timestamps = np.array(
            [int(dt.timestamp()) if (dt := _coerce_candle_dt(c)) is not None else 0 for c in primary_candles],
            dtype=np.int64,
        )

        ny_tz = ZoneInfo("America/New_York")
        i = burn_in_bars
        m15_idx = 0
        h1_idx = 0
        h4_idx = 0
        d1_idx = 0
        us500_idx = 0

        while i < len(primary_candles) - 5:
            if i % 25 == 0:
                await asyncio.sleep(0)
            current_bar = primary_candles[i]
            cur_time = _coerce_candle_dt(current_bar) or datetime.now(timezone.utc)
            next_bar = primary_candles[i + 1]
            next_dt = _coerce_candle_dt(next_bar)

            # Equity D1 strategies evaluate at NYSE cash open (09:35 ET) on day i+1 using closed D1 bars <= i
            eval_time = cur_time
            slice_cutoff = cur_time
            if exec_tf == "D1" and strat_id == "connors_rsi2_equity" and next_dt is not None:
                eval_et = datetime(
                    next_dt.year,
                    next_dt.month,
                    next_dt.day,
                    9,
                    35,
                    tzinfo=ny_tz,
                )
                eval_time = eval_et.astimezone(timezone.utc)
                slice_cutoff = cur_time

            while (
                m15_idx < len(m15_candles)
                and (_coerce_candle_dt(m15_candles[m15_idx]) or slice_cutoff) + timedelta(minutes=15) <= slice_cutoff
            ):
                m15_idx += 1
            while (
                h1_idx < len(h1_candles)
                and (_coerce_candle_dt(h1_candles[h1_idx]) or slice_cutoff) + timedelta(hours=1) <= slice_cutoff
            ):
                h1_idx += 1
            while (
                h4_idx < len(h4_candles)
                and (_coerce_candle_dt(h4_candles[h4_idx]) or slice_cutoff) + timedelta(hours=4) <= slice_cutoff
            ):
                h4_idx += 1
            while (
                d1_idx < len(d1_candles)
                and (_coerce_candle_dt(d1_candles[d1_idx]) or slice_cutoff) + timedelta(days=1) <= slice_cutoff
            ):
                d1_idx += 1
            while (
                us500_idx < len(us500_d1_candles)
                and (_coerce_candle_dt(us500_d1_candles[us500_idx]) or slice_cutoff) + timedelta(days=1) <= slice_cutoff
            ):
                us500_idx += 1

            prim_slice = primary_candles[: i + 1]
            h1_slice = h1_candles[:h1_idx] if h1_candles else prim_slice
            m15_slice = m15_candles[:m15_idx] if m15_candles else prim_slice
            h4_slice = h4_candles[:h4_idx] if h4_candles else prim_slice
            d1_slice = d1_candles[:d1_idx] if d1_candles else prim_slice

            slice_cache: Dict[tuple[str, str], List[CandleDict]] = {
                (self.symbol, "H1"): h1_slice,
                (self.symbol, "M15"): m15_slice,
                (self.symbol, "H4"): h4_slice,
                (self.symbol, "D1"): d1_slice,
            }
            if us500_d1_candles:
                slice_cache[("US500", "D1")] = us500_d1_candles[:us500_idx]

            slice_session = ZeroLookaheadSliceSession(slice_cache, as_of_time=eval_time, symbol=self.symbol)

            sig: Optional[EdgeSignal] = None
            try:
                # Freeze clock deterministically at historical bar time
                with frozen_time(eval_time):
                    eval_fn = getattr(strat_instance, "evaluate")
                    try:
                        eval_coro = eval_fn(
                            session=slice_session,
                            symbol=self.symbol,
                            settings=self.settings,
                            as_of=eval_time,
                        )
                    except TypeError:
                        eval_coro = eval_fn(
                            session=slice_session,
                            symbol=self.symbol,
                            settings=self.settings,
                        )
                    sig = await asyncio.wait_for(eval_coro, timeout=5.0)
            except Exception as e:
                logger.debug(f"[IsolatedHarness] Evaluation exception at bar {i} for {self.symbol}: {e}")
                evaluation_errors += 1
                if len(error_samples) < 3:
                    error_samples.append(f"{type(e).__name__}: {e}")
                if self.fail_fast_on_error:
                    return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                i += 1
                continue

            if sig is not None and not isinstance(sig, EdgeSignal):
                if self.fail_fast_on_error:
                    return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                i += 1
                continue

            if sig is not None and (
                "error" in getattr(sig, "tags", []) or "evaluation_error" in getattr(sig, "tags", [])
            ):
                if self.fail_fast_on_error:
                    return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                i += 1
                continue

            if not sig or not sig.valid or sig.direction not in ("buy", "sell"):
                i += 1
                continue

            # Standardized next-bar-open fill semantics (Zero lookahead)
            # Signal formed on close of bar i is filled at open of bar i+1
            if i + 1 >= len(primary_candles):
                break
            next_bar = primary_candles[i + 1]
            next_time = next_bar.get("time") or cur_time
            base_price = float(next_bar.open)
            eff_spread_cost = self.spread_cost
            eff_slippage_cost = self.slippage_cost
            if self.parity_mode:
                from monika.domain.execution.market_friction import MarketFrictionModel, default_friction_for_symbol

                base_f = default_friction_for_symbol(self.symbol)
                s_mult = (
                    MarketFrictionModel.session_spread_multiplier(next_time) if isinstance(next_time, datetime) else 1.0
                )
                eff_spread_cost = base_f["spread_pips"] * s_mult * self.pip_size
                eff_slippage_cost = base_f["slippage_pips"] * self.pip_size
            if sig.direction == "buy":
                entry_price = base_price + (eff_spread_cost / 2.0) + eff_slippage_cost
            else:
                entry_price = base_price - (eff_spread_cost / 2.0) - eff_slippage_cost

            atr = self._calculate_atr(prim_slice, period=14)

            # Resolve Stop Loss and Take Profit
            sl, tp = self._resolve_sl_tp(sig, entry_price, atr, strat_instance)
            if sl is None or tp is None:
                if self.fail_fast_on_error:
                    logger.debug(f"[IsolatedHarness] Signal without SL/TP rejected under fail_fast for {self.symbol}")
                    return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                logger.debug(f"[IsolatedHarness] Signal without SL/TP rejected for {self.symbol}")
                i += 1
                continue

            parity_lots: Optional[float] = None
            if self.parity_mode and parity_sizer is not None and parity_gate is not None:
                from types import SimpleNamespace

                sizing = await parity_sizer.calculate_with_session(
                    session=session,
                    symbol=self.symbol,
                    direction=sig.direction,
                    entry_price=entry_price,
                    stop_loss=sl,
                    take_profit=tp,
                    account_equity=parity_equity,
                    source_strategy_id=str(getattr(strat_instance, "strategy_id", "unknown") or "unknown"),
                    is_paper=True,
                    is_backtest=True,
                    as_of=eval_time,
                )
                if not sizing.is_valid or sizing.recommended_lots <= 0:
                    i += 1
                    continue
                lg_analysis = SimpleNamespace(
                    symbol=self.symbol,
                    decision=sig.direction,
                    confluence_score=14,
                    confidence=float(sig.confidence or 0.7),
                    priced_in_score=3,
                    decision_source="isolated_parity",
                    source_strategy_id=str(getattr(strat_instance, "strategy_id", "unknown") or "unknown"),
                    macro_gate_exempt=bool((getattr(sig, "meta", None) or {}).get("macro_gate_exempt", False)),
                    entry_price=entry_price,
                    stop_loss=sl,
                    take_profit=tp,
                )
                verdict = await parity_gate.check(
                    session=session,
                    symbol=self.symbol,
                    direction=sig.direction,
                    sizing=sizing,
                    account_equity=parity_equity,
                    analysis=lg_analysis,
                    as_of=eval_time,
                    simulated_equity=parity_equity,
                    simulated_positions=[],
                    is_backtest=True,
                )
                if not verdict.approved:
                    i += 1
                    continue
                parity_lots = float(sizing.recommended_lots)

            # Forward bar-by-bar outcome simulation with conservative intra-bar sequencing and gap modeling
            from monika.core.native.rust_bridge import sim_trade_outcome_f64

            fast_outcome = sim_trade_outcome_f64(
                direction=1 if sig.direction == "buy" else -1,
                entry_price=entry_price,
                sl=sl,
                tp=tp,
                future_opens=primary_opens[i + 1 :],
                future_highs=primary_highs[i + 1 :],
                future_lows=primary_lows[i + 1 :],
                future_closes=primary_closes[i + 1 :],
                future_timestamps=primary_timestamps[i + 1 :],
                slippage_cost=self.slippage_cost,
                max_hold_bars=max_hold_bars,
            )

            if fast_outcome is not None:
                exit_price = fast_outcome["exit_price"]
                exit_reason = fast_outcome["exit_reason"]
                bars_held = fast_outcome["bars_held"]
                exit_idx = min(i + max(1, bars_held), len(primary_candles) - 1)
                exit_time = _coerce_candle_dt(primary_candles[exit_idx]) or (eval_time + bar_delta * bars_held)
                ret_equity = round(fast_outcome["equity_return"], 5)
                ret_pct = round(fast_outcome["pnl_pct"], 3)
                r_mult = round(fast_outcome["r_multiple"], 3)
            else:
                exit_price = entry_price
                exit_reason = "time_exit"
                exit_time = eval_time
                bars_held = 0

                max_eval_bar = min(i + max_hold_bars + 1, len(primary_candles))
                for f_idx in range(i + 1, max_eval_bar):
                    f_bar = primary_candles[f_idx]
                    f_open = float(f_bar.open)
                    f_high = float(f_bar.high)
                    f_low = float(f_bar.low)
                    bars_held += 1
                    exit_time = _coerce_candle_dt(f_bar) or (eval_time + bar_delta * bars_held)

                    if sig.direction == "buy":
                        # Gap open past stop loss
                        if f_open <= sl:
                            exit_price = f_open - self.slippage_cost
                            exit_reason = "stop_loss"
                            break
                        # Intra-bar collision: conservative worst-case
                        if f_low <= sl and f_high >= tp:
                            exit_price = sl - self.slippage_cost
                            exit_reason = "stop_loss"
                            break
                        elif f_low <= sl:
                            exit_price = sl - self.slippage_cost
                            exit_reason = "stop_loss"
                            break
                        elif f_high >= tp:
                            exit_price = tp
                            exit_reason = "take_profit"
                            break
                    else:  # sell
                        # Gap open past stop loss
                        if f_open >= sl:
                            exit_price = f_open + self.slippage_cost
                            exit_reason = "stop_loss"
                            break
                        # Intra-bar collision: conservative worst-case
                        if f_high >= sl and f_low <= tp:
                            exit_price = sl + self.slippage_cost
                            exit_reason = "stop_loss"
                            break
                        elif f_high >= sl:
                            exit_price = sl + self.slippage_cost
                            exit_reason = "stop_loss"
                            break
                        elif f_low <= tp:
                            exit_price = tp
                            exit_reason = "take_profit"
                            break
                else:
                    last_held_bar = primary_candles[max_eval_bar - 1]
                    exit_price = float(last_held_bar.close)
                    exit_reason = "time_exit"

                ret_equity, ret_pct, r_mult = self._calculate_trade_pnl(
                    direction=sig.direction,
                    entry_price=entry_price,
                    exit_price=exit_price,
                    sl=sl,
                )
            if self.parity_mode and parity_lots is not None:
                from monika.domain.execution.market_friction import MarketFrictionModel

                raw_pips = (
                    (exit_price - entry_price) if sig.direction == "buy" else (entry_price - exit_price)
                ) / self.pip_size
                spec = get_instrument_spec(self.symbol)
                c_size = float(getattr(spec, "contract_size", 100000.0) or 100000.0)
                pip_val = MarketFrictionModel.pip_value_per_lot(
                    self.symbol,
                    pip_size=self.pip_size,
                    contract_size=c_size,
                    exit_price=exit_price,
                )
                net_usd = raw_pips * pip_val * parity_lots
                bd = MarketFrictionModel.compute_pnl_breakdown(
                    net_usd, entry_price, parity_lots, c_size, entry_equity=parity_equity
                )
                parity_equity = max(0.0, parity_equity + float(bd["pnl_usd"] or 0.0))
                eq_pct = float(bd["pnl_equity_pct"] or 0.0)
                ret_equity = round(eq_pct / 100.0, 5)
                ret_pct = round(eq_pct, 3)

            trade_returns.append(ret_equity)
            trade_records.append(
                StrategyTradeRecord(
                    symbol=self.symbol,
                    direction=sig.direction,
                    entry_time=next_time,
                    entry_price=round(entry_price, 5),
                    exit_time=exit_time,
                    exit_price=round(exit_price, 5),
                    stop_loss=round(sl, 5),
                    take_profit=round(tp, 5),
                    pnl_pct=ret_pct,
                    exit_reason=exit_reason,
                    bars_held=bars_held,
                    confidence=float(sig.confidence or 0.7),
                    strategy_id=getattr(strat_instance, "strategy_id", "unknown"),
                    r_multiple=r_mult,
                )
            )

            i += max(1, bars_held)

        metrics = self._compute_metrics(trade_returns, trade_records)
        metrics.evaluation_errors = evaluation_errors
        metrics.error_samples = list(error_samples)
        return metrics

    run_single_window = run_simulation

    def _compute_metrics(self, returns: List[float], records: List[StrategyTradeRecord]) -> HarnessMetrics:
        """Calculates comprehensive institutional performance metrics."""
        if not returns:
            return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        total_trades = len(returns)
        wins = [r for r in returns if r > 0.0]
        losses = [r for r in returns if r < 0.0]

        win_rate_pct = round((len(wins) / total_trades) * 100.0, 1)

        sum_wins = sum(wins)
        sum_losses = abs(sum(losses))
        profit_factor = round(sum_wins / sum_losses, 2) if sum_losses > 1e-9 else (10.0 if sum_wins > 0 else 0.0)

        mean_ret = float(np.mean(returns))
        std_ret = float(np.std(returns, ddof=1)) if len(returns) > 1 else 1e-6

        # Canonical statistics: a per-trade ratio, an annualised ratio derived
        # from the observed trade frequency, and the t-statistic kept separate.
        stats = compute_trade_statistics(returns, window_days=window_days_from_trades(records))
        sharpe_ratio = stats["annualized_sharpe"] if stats["annualized_sharpe"] is not None else 0.0

        downside_var = sum(r * r for r in losses) / max(1, total_trades) if losses else 0.0
        downside_std = math.sqrt(downside_var) if downside_var > 0 else 1e-6
        sortino_ratio = (
            round(float((mean_ret / (downside_std + 1e-9)) * stats["trades_per_year"] ** 0.5), 2)
            if stats["trades_per_year"]
            else 0.0
        )

        # Fast-path via native Rust equity & drawdown evaluator
        from monika.core.native.rust_bridge import sim_equity_and_drawdown_f64

        native_res = sim_equity_and_drawdown_f64(np.asarray(returns, dtype=np.float64)) if returns else None
        if native_res is not None:
            eq_arr, _, max_dd = native_res
            equity = float(eq_arr[-1]) if len(eq_arr) > 0 else 1.0
        else:
            equity = 1.0
            peak = 1.0
            max_dd = 0.0
            for r in returns:
                equity *= 1.0 + r
                if equity > peak:
                    peak = equity
                dd = ((peak - equity) / peak) * 100.0 if peak > 0 else 0.0
                if dd > max_dd:
                    max_dd = dd

        total_pnl_pct = round((equity - 1.0) * 100.0, 2)
        calmar_ratio = round(total_pnl_pct / max_dd, 2) if max_dd > 0.01 else (10.0 if total_pnl_pct > 0 else 0.0)

        return HarnessMetrics(
            total_trades=total_trades,
            win_rate_pct=win_rate_pct,
            profit_factor=profit_factor,
            sharpe_ratio=sharpe_ratio,
            sortino_ratio=sortino_ratio,
            max_drawdown_pct=round(max_dd, 2),
            total_pnl_pct=total_pnl_pct,
            calmar_ratio=calmar_ratio,
            trade_returns=returns,
            trades=records,
            per_trade_sharpe=round(float(stats["per_trade_sharpe"]), 3),
            t_statistic=float(stats["t_statistic"]),
            trades_per_year=stats["trades_per_year"],
            window_days=stats["window_days"],
            is_reliable=bool(stats["is_reliable"]),
        )

    async def run_walk_forward(
        self,
        session: AsyncSession,
        n_folds: int = 4,
        is_ratio: float = 0.65,
        total_candles: int = 1500,
        min_candles: int = 120,
        trial_counter: int = 1,
        param_specs: Optional[List[Any]] = None,
    ) -> Dict[str, Any]:
        """
        Executes rolling-window Walk-Forward Optimization (WFO).
        Applies Deflated Sharpe Ratio (DSR) and AlphaValidation across stitched OOS trades.
        Ensures zero-lookahead, full dataset coverage, and optional fold-level plateau optimization.
        """
        strat_instance = self._get_strategy_instance()
        primary_tf = str(
            getattr(strat_instance, "execution_timeframe", None)
            or getattr(strat_instance, "entry_timeframe", "H1")
            or "H1"
        ).upper()
        all_candles = await self.fetch_historical_candles(session=session, timeframe=primary_tf, limit=total_candles)
        if not all_candles and primary_tf != "H1":
            all_candles = await self.fetch_historical_candles(session=session, timeframe="H1", limit=total_candles)

        if len(all_candles) < min_candles:
            return {
                "passed": False,
                "overall_wfe": 0.0,
                "aggregate_is_sharpe": 0.0,
                "aggregate_oos_sharpe": 0.0,
                "dsr": 0.0,
                "total_oos_trades": 0,
                "reason": f"Insufficient candles ({len(all_candles)} < {min_candles})",
            }

        N = len(all_candles)
        total_oos = int(N * (1.0 - is_ratio))
        oos_size = max(10, total_oos // n_folds)
        is_size = int(N * is_ratio)

        is_sharpes: List[float] = []
        oos_sharpes: List[float] = []
        is_pnls: List[float] = []
        oos_pnls: List[float] = []
        all_oos_trades: List[StrategyTradeRecord] = []

        for fold_idx in range(n_folds):
            oos_start = N - (n_folds - fold_idx) * oos_size
            oos_end = oos_start + oos_size
            is_start = max(0, oos_start - is_size)
            is_end = oos_start

            is_candles = all_candles[is_start:is_end]
            oos_candles = all_candles[oos_start:oos_end]

            if len(is_candles) < 20 or len(oos_candles) < 5:
                continue

            # In-Sample Plateau Optimization per fold if param_specs supplied (Anti-Leakage)
            if param_specs and len(is_candles) >= 30:
                try:
                    from monika.application.analysis.calculators.quant_plateau_optimizer import QuantPlateauOptimizer

                    async def _eval_fold_plateau(params: Dict[str, Any]) -> Dict[str, Any]:
                        self.strategy_params = params
                        m = await self._run_simulation_on_candles(is_candles)
                        return {
                            "sharpe": m.sharpe_ratio,
                            "trades": m.total_trades,
                            "trade_returns": [t.pnl_pct / 100.0 for t in m.trades],
                            "pnl_pct": m.total_pnl_pct,
                        }

                    fold_opt = QuantPlateauOptimizer(
                        param_space=param_specs,
                        n_trials=8,
                        n_neighbors_per_candidate=2,
                        min_trade_count=3,
                    )
                    fold_opt_res = await fold_opt.optimize(_eval_fold_plateau)
                    if (
                        fold_opt_res
                        and getattr(
                            fold_opt_res, "found_plateau", getattr(fold_opt_res, "best_plateau_score", 0.0) > 0.0
                        )
                        and fold_opt_res.best_parameters
                    ):
                        self.strategy_params = fold_opt_res.best_parameters
                except Exception as fold_err:
                    logger.debug(f"[IsolatedHarness] Fold {fold_idx} plateau opt note: {fold_err}")

            is_metrics = await self._run_simulation_on_candles(is_candles)
            oos_metrics = await self._run_simulation_on_candles(oos_candles)

            is_sharpes.append(is_metrics.sharpe_ratio)
            oos_sharpes.append(oos_metrics.sharpe_ratio)
            is_pnls.append(is_metrics.total_pnl_pct)
            oos_pnls.append(oos_metrics.total_pnl_pct)
            all_oos_trades.extend(oos_metrics.trades)

        avg_is_sharpe = float(np.mean(is_sharpes)) if is_sharpes else 0.0
        avg_oos_sharpe = float(np.mean(oos_sharpes)) if oos_sharpes else 0.0

        # Institutional Annualized WFE (Robert Pardo): OOS Sharpe / IS Sharpe
        if avg_is_sharpe > 0.1:
            wfe = round(max(0.0, avg_oos_sharpe) / avg_is_sharpe, 2)
        else:
            wfe = 0.0

        # Deflated Sharpe Ratio (DSR) using actual observed OOS trades with consistent trade-level scale
        oos_returns = [t.pnl_pct / 100.0 for t in all_oos_trades]
        _, _, oos_skew, oos_kurt = (
            compute_sample_moments(oos_returns) if len(oos_returns) >= 3 else (0.0, 0.0, 0.0, 0.0)
        )

        if len(oos_returns) >= 3 and np.std(oos_returns, ddof=1) > 1e-9:
            trade_sr = float(np.mean(oos_returns) / np.std(oos_returns, ddof=1))
            dsr_score = deflated_sharpe_ratio(
                observed_sr=trade_sr,
                n_trials=max(1, trial_counter),
                n_obs=len(all_oos_trades),
                skew=oos_skew,
                excess_kurt=oos_kurt,
                sr_std=max(0.1, 1.0 / math.sqrt(len(all_oos_trades))),
            )
        else:
            dsr_score = 0.5 if avg_oos_sharpe > 0 else 0.0

        eq_exempt = (
            True
            if (
                getattr(self.strategy_cls, "factor_family", "") == "mean_reversion_equity"
                or getattr(self.strategy_cls, "strategy_id", "") == "connors_rsi2_equity"
            )
            else None
        )
        alpha_val = validate_alpha(
            trades=all_oos_trades,
            cost_multiplier=2.0,
            directional_bias_exempt=eq_exempt,
        )

        passed = bool(
            wfe >= 0.60
            and avg_oos_sharpe >= 0.50
            and len(all_oos_trades) >= 5
            and (dsr_score >= 0.90 if len(all_oos_trades) >= 15 else True)
            and alpha_val.passed
        )

        return {
            "passed": passed,
            "overall_wfe": wfe,
            "aggregate_is_sharpe": round(avg_is_sharpe, 2),
            "aggregate_oos_sharpe": round(avg_oos_sharpe, 2),
            "dsr": round(dsr_score, 2),
            "total_oos_trades": len(all_oos_trades),
            "alpha_validation": alpha_val,
            "all_oos_trades": all_oos_trades,
            "is_sharpes": is_sharpes,
            "oos_sharpes": oos_sharpes,
        }

    async def _run_simulation_on_candles(self, candles: List[CandleDict]) -> HarnessMetrics:
        """Helper to simulate on a pre-sliced list of candles with full clock freezing and resampled HTF."""
        from monika.core.primitives.clock import frozen_time

        if len(candles) < 25:
            return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

        strat_instance = self._get_strategy_instance()
        trade_records: List[StrategyTradeRecord] = []
        trade_returns: List[float] = []
        evaluation_errors = 0
        error_samples: List[str] = []
        parity_equity = float(self.initial_equity)
        parity_sizer = None
        parity_gate = None
        if self.parity_mode:
            from monika.domain.risk.position_sizing import PositionSizer
            from monika.domain.risk.risk_gate import RiskGate

            parity_sizer = PositionSizer(self.settings)
            parity_gate = RiskGate(self.settings)

        h4_candles = resample_candles(candles, 4)
        d1_candles = resample_candles(candles, 24)
        h4_idx = 0
        d1_idx = 0

        i = 15
        while i < len(candles) - 2:
            if i % 25 == 0:
                await asyncio.sleep(0)
            current_bar = candles[i]
            cur_time = current_bar.get("time") or datetime.now(timezone.utc)

            while h4_idx < len(h4_candles) and (h4_candles[h4_idx].get("time") or cur_time) <= cur_time:
                h4_idx += 1
            while d1_idx < len(d1_candles) and (d1_candles[d1_idx].get("time") or cur_time) <= cur_time:
                d1_idx += 1

            h1_slice = candles[: i + 1]
            h4_slice = h4_candles[:h4_idx]
            d1_slice = d1_candles[:d1_idx]

            slice_cache: Dict[tuple[str, str], List[CandleDict]] = {
                (self.symbol, "H1"): h1_slice,
                (self.symbol, "M15"): h1_slice,
                (self.symbol, "H4"): h4_slice if h4_slice else h1_slice,
                (self.symbol, "D1"): d1_slice if d1_slice else h1_slice,
            }
            slice_session = ZeroLookaheadSliceSession(slice_cache, as_of_time=cur_time, symbol=self.symbol)

            try:
                with frozen_time(cur_time):
                    eval_fn = getattr(strat_instance, "evaluate")
                    try:
                        eval_coro = eval_fn(
                            session=slice_session,
                            symbol=self.symbol,
                            settings=self.settings,
                            as_of=cur_time,
                        )
                    except TypeError:
                        eval_coro = eval_fn(
                            session=slice_session,
                            symbol=self.symbol,
                            settings=self.settings,
                        )
                    sig = await asyncio.wait_for(eval_coro, timeout=5.0)
            except Exception as exc:
                # A strategy that raises must not look like a strategy without an
                # edge: count the error so the caller can refuse to treat the
                # result as evidence.
                evaluation_errors += 1
                if len(error_samples) < 3:
                    error_samples.append(f"{type(exc).__name__}: {exc}")
                logger.debug("[IsolatedHarness] Strategy evaluation error at %s: %s", cur_time, exc)
                i += 1
                continue

            if not sig or not sig.valid or sig.direction not in ("buy", "sell"):
                i += 1
                continue

            # Standardized next-bar-open fill semantics (Zero lookahead)
            if i + 1 >= len(candles):
                break
            next_bar = candles[i + 1]
            next_time = (
                next_bar.get("time") or next_bar.get("timestamp")
                if isinstance(next_bar, dict)
                else getattr(next_bar, "timestamp", cur_time)
            ) or cur_time
            base_price = float(next_bar.get("open") or 0.0) if isinstance(next_bar, dict) else float(next_bar.open)
            entry_price = (
                base_price + (self.spread_cost / 2.0) + self.slippage_cost
                if sig.direction == "buy"
                else base_price - (self.spread_cost / 2.0) - self.slippage_cost
            )
            atr = self._calculate_atr(h1_slice, period=14)

            sl, tp = self._resolve_sl_tp(sig, entry_price, atr, strat_instance)
            if sl is None or tp is None:
                if self.fail_fast_on_error:
                    return HarnessMetrics(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                i += 1
                continue

            parity_lots: Optional[float] = None
            if self.parity_mode and parity_sizer is not None and parity_gate is not None:
                from types import SimpleNamespace

                sizing = await parity_sizer.calculate_with_session(
                    session=None,
                    symbol=self.symbol,
                    direction=sig.direction,
                    entry_price=entry_price,
                    stop_loss=sl,
                    take_profit=tp,
                    account_equity=parity_equity,
                    source_strategy_id=str(getattr(strat_instance, "strategy_id", "unknown") or "unknown"),
                    is_paper=True,
                    is_backtest=True,
                    as_of=cur_time,
                )
                if not sizing.is_valid or sizing.recommended_lots <= 0:
                    i += 1
                    continue
                lg_analysis = SimpleNamespace(
                    symbol=self.symbol,
                    decision=sig.direction,
                    confluence_score=14,
                    confidence=float(sig.confidence or 0.7),
                    priced_in_score=3,
                    decision_source="isolated_parity",
                    source_strategy_id=str(getattr(strat_instance, "strategy_id", "unknown") or "unknown"),
                    macro_gate_exempt=bool((getattr(sig, "meta", None) or {}).get("macro_gate_exempt", False)),
                    entry_price=entry_price,
                    stop_loss=sl,
                    take_profit=tp,
                )
                verdict = await parity_gate.check(
                    session=None,
                    symbol=self.symbol,
                    direction=sig.direction,
                    sizing=sizing,
                    account_equity=parity_equity,
                    analysis=lg_analysis,
                    as_of=cur_time,
                    simulated_equity=parity_equity,
                    simulated_positions=[],
                    is_backtest=True,
                )
                if not verdict.approved:
                    i += 1
                    continue
                parity_lots = float(sizing.recommended_lots)

            exit_price = entry_price
            exit_reason = "time_exit"
            exit_time = cur_time
            bars_held = 0

            max_eval_bar = min(i + 15, len(candles))
            for f_idx in range(i + 1, max_eval_bar):
                f_bar = candles[f_idx]
                f_open = float(f_bar.get("open") or 0.0) if isinstance(f_bar, dict) else float(f_bar.open)
                f_high = float(f_bar.get("high") or 0.0) if isinstance(f_bar, dict) else float(f_bar.high)
                f_low = float(f_bar.get("low") or 0.0) if isinstance(f_bar, dict) else float(f_bar.low)
                bars_held += 1
                raw_time = f_bar.get("time") if isinstance(f_bar, dict) else getattr(f_bar, "time", cur_time)
                exit_time = raw_time if isinstance(raw_time, datetime) else cur_time

                if sig.direction == "buy":
                    if f_open <= sl:
                        exit_price = f_open - self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    if f_low <= sl and f_high >= tp:
                        exit_price = sl - self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    elif f_low <= sl:
                        exit_price = sl - self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    elif f_high >= tp:
                        exit_price = tp
                        exit_reason = "take_profit"
                        break
                else:  # sell
                    if f_open >= sl:
                        exit_price = f_open + self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    if f_high >= sl and f_low <= tp:
                        exit_price = sl + self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    elif f_high >= sl:
                        exit_price = sl + self.slippage_cost
                        exit_reason = "stop_loss"
                        break
                    elif f_low <= tp:
                        exit_price = tp
                        exit_reason = "take_profit"
                        break
            else:
                last_bar = candles[max_eval_bar - 1]
                exit_price = (
                    float(last_bar.get("close") or 0.0) if isinstance(last_bar, dict) else float(last_bar.close)
                )

            ret_equity, ret_pct, r_mult = self._calculate_trade_pnl(
                direction=sig.direction,
                entry_price=entry_price,
                exit_price=exit_price,
                sl=sl,
            )
            if self.parity_mode and parity_lots is not None:
                from monika.domain.execution.market_friction import MarketFrictionModel

                raw_pips = (
                    (exit_price - entry_price) if sig.direction == "buy" else (entry_price - exit_price)
                ) / self.pip_size
                spec = get_instrument_spec(self.symbol)
                c_size = float(getattr(spec, "contract_size", 100000.0) or 100000.0)
                pip_val = MarketFrictionModel.pip_value_per_lot(
                    self.symbol,
                    pip_size=self.pip_size,
                    contract_size=c_size,
                    exit_price=exit_price,
                )
                net_usd = raw_pips * pip_val * parity_lots
                bd = MarketFrictionModel.compute_pnl_breakdown(
                    net_usd, entry_price, parity_lots, c_size, entry_equity=parity_equity
                )
                parity_equity = max(0.0, parity_equity + float(bd["pnl_usd"] or 0.0))
                eq_pct = float(bd["pnl_equity_pct"] or 0.0)
                ret_equity = round(eq_pct / 100.0, 5)
                ret_pct = round(eq_pct, 3)

            trade_returns.append(ret_equity)
            trade_records.append(
                StrategyTradeRecord(
                    symbol=self.symbol,
                    direction=sig.direction,
                    entry_time=next_time,
                    entry_price=entry_price,
                    exit_time=exit_time,
                    exit_price=exit_price,
                    stop_loss=sl,
                    take_profit=tp,
                    pnl_pct=ret_pct,
                    exit_reason=exit_reason,
                    bars_held=bars_held,
                    confidence=float(sig.confidence or 0.7),
                    strategy_id=getattr(strat_instance, "strategy_id", "unknown"),
                    r_multiple=r_mult,
                )
            )
            i += max(1, bars_held)

        metrics = self._compute_metrics(trade_returns, trade_records)
        metrics.evaluation_errors = evaluation_errors
        metrics.error_samples = list(error_samples)
        return metrics

    def generate_markdown_report(self, res: Dict[str, Any]) -> str:
        """Generates an institutional markdown report for harness results."""
        wfe = res.get("overall_wfe", 0.0)
        is_sr = res.get("aggregate_is_sharpe", 0.0)
        oos_sr = res.get("aggregate_oos_sharpe", 0.0)
        dsr = res.get("dsr", 0.0)
        trades = res.get("all_oos_trades", [])
        alpha_val = res.get("alpha_validation")
        strat_name = self.strategy_cls.__name__ if hasattr(self.strategy_cls, "__name__") else str(self.strategy_cls)
        strat_id = getattr(self.strategy_cls, "strategy_id", "unknown")

        wins = sum(1 for t in trades if getattr(t, "pnl_pct", 0.0) > 0)
        win_rate = (wins / len(trades) * 100.0) if trades else 0.0

        lines = [
            f"# Isolated Alpha Evaluation: {strat_name} ({self.symbol})",
            f"**Strategy ID**: `{strat_id}` | **Symbol**: `{self.symbol}`",
            "",
            "## Summary Performance",
            f"- **Walk-Forward Efficiency (WFE)**: `{wfe:.2f}` ({'PASS (>= 0.60)' if wfe >= 0.60 else 'FAIL (< 0.60)'})",
            f"- **Aggregate In-Sample Sharpe**: `{is_sr:.2f}`",
            f"- **Aggregate Out-of-Sample Sharpe**: `{oos_sr:.2f}` ({'PASS (>= 0.50)' if oos_sr >= 0.50 else 'FAIL (< 0.50)'})",
            f"- **Deflated Sharpe Ratio (DSR)**: `{dsr:.2f}` ({'PASS (>= 0.60)' if dsr >= 0.60 else 'FAIL (< 0.60)'})",
            f"- **Total OOS Trades**: `{len(trades)}` (Win Rate: `{win_rate:.1f}%`)",
            f"- **Alpha Validation**: `{'PASS' if alpha_val and getattr(alpha_val, 'passed', False) else 'FAIL'}`",
        ]
        if alpha_val and hasattr(alpha_val, "details"):
            lines.append(f"  - Validation Details: {alpha_val.details}")
        return "\n".join(lines)
