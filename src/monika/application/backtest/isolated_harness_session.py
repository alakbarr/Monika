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

from monika.application.backtest.isolated_harness_models import (
    MockIndicatorRow,
    MockStructureBreakRow,
    MockTimesFMForecastRow,
    _PriceRow,
    _coerce_candle_dt,
    _get_parsed_from,
    _get_parsed_indicator,
    resample_candles,
)


class ZeroLookaheadSliceSession:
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
