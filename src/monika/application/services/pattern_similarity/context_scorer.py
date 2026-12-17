# ==============================================================================
# File: application/services/pattern_similarity/context_scorer.py
# ==============================================================================

"""
4-Tier Resilient Market Context Scorer (Application Layer).

Evaluates historical macroeconomic and market regime compatibility using
PatternSimilarityDataPort with SSOT Yang-Zhang Volatility & Wilder ATR proxies.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from monika.core.primitives.bounded_lru_cache import BoundedLRUCache
from monika.domain.indicators.classic import compute_atr, compute_yang_zhang_volatility
from monika.domain.indicators.pattern_similarity.models import (
    ContextAnnotation,
    MarketContext,
    PatternMatch,
)

logger = logging.getLogger("TradingAgent.PatternContext")

_TF_BARS_PER_YEAR: Dict[str, int] = {
    "M5": 252 * 288,
    "M15": 252 * 96,
    "M30": 252 * 48,
    "H1": 252 * 24,
    "H4": 252 * 6,
    "D1": 252,
    "W1": 52,
}


class ContextScorer:
    """Evaluates how closely historical pattern macro context aligns with current conditions."""

    BASE_WEIGHTS = {
        "volatility_similarity": 0.25,
        "usd_trend_similarity": 0.20,
        "regime_similarity": 0.25,
        "rate_cycle_similarity": 0.15,
        "asset_trend_similarity": 0.15,
    }

    VIX_THRESHOLDS = {
        "low": 16.0,
        "normal": 24.0,
        "elevated": 34.0,
    }

    def __init__(self, session: Any, settings: Optional[dict] = None, data_port: Optional[Any] = None):
        self.session = session
        self.settings = settings or {}
        self._data_port = data_port
        self._current_context_cache: BoundedLRUCache[Tuple[str, str, float], MarketContext] = BoundedLRUCache(
            maxsize=256, default_ttl_seconds=3600.0
        )

    def _get_data_port(self) -> Any:
        if self._data_port is not None:
            return self._data_port
        from monika.domain.ports import get_default_pattern_similarity_repository

        return get_default_pattern_similarity_repository(settings=self.settings, session=self.session)

    def get_cached_context(self, symbol: str, timeframe: str, latest_ts: float = 0.0) -> Optional[MarketContext]:
        """Retrieve cached current MarketContext keyed by (symbol, timeframe, latest_ts)."""
        cached = self._current_context_cache.get((symbol, timeframe, latest_ts))
        if cached is not None:
            return cached
        with self._current_context_cache._lock:
            for (sym, tf, _), (ctx, _, _) in reversed(list(self._current_context_cache._cache.items())):
                if sym == symbol and tf == timeframe:
                    return ctx
            for (sym, _, _), (ctx, _, _) in reversed(list(self._current_context_cache._cache.items())):
                if sym == symbol:
                    return ctx
        return None

    async def score_matches(
        self,
        matches: List[PatternMatch],
        symbol: str,
        timeframe: str,
        historical_bars: np.ndarray,
    ) -> None:
        """Compute context similarity scores & metadata attributes for matches in-place."""
        if not matches or len(historical_bars) == 0:
            return

        latest_ts = float(historical_bars[-1, 0]) if len(historical_bars) > 0 else 0.0
        cache_key = (symbol, timeframe, latest_ts)
        curr_ctx = self._current_context_cache.get(cache_key)
        if curr_ctx is None:
            curr_slice = historical_bars[-60:] if len(historical_bars) >= 60 else historical_bars
            curr_ctx = await self._fetch_or_compute_context(
                symbol=symbol,
                timeframe=timeframe,
                match_date=None,
                bars_slice=curr_slice,
            )
            self._current_context_cache.put(cache_key, curr_ctx)

        for match in matches:
            match_date = datetime.fromtimestamp(match.end_time, tz=timezone.utc)
            slice_start = max(0, match.start_index - 30)
            bars_slice = historical_bars[slice_start : match.end_index]

            hist_ctx = await self._fetch_or_compute_context(
                symbol=symbol,
                timeframe=timeframe,
                match_date=match_date,
                bars_slice=bars_slice,
            )

            sim_score, coverage_ratio = self._compute_adaptive_similarity(curr_ctx, hist_ctx)

            match.context_score = float(sim_score)
            match.context_coverage = float(coverage_ratio)
            match.vix_level = float(hist_ctx.vix_level) if math.isfinite(hist_ctx.vix_level) else None
            match.vix_category = hist_ctx.vix_category
            match.dxy_trend = hist_ctx.dxy_trend
            match.asset_trend = hist_ctx.asset_trend
            match.context_label = (
                "HIGH"
                if sim_score >= 0.70 and coverage_ratio >= 0.60
                else "MEDIUM"
                if sim_score >= 0.40 and coverage_ratio >= 0.40
                else "LOW"
                if coverage_ratio >= 0.40
                else "UNVERIFIED"
            )

    async def _fetch_or_compute_context(
        self,
        symbol: str,
        timeframe: str = "D1",
        match_date: Optional[datetime] = None,
        bars_slice: Optional[np.ndarray] = None,
    ) -> MarketContext:
        """Tier 1 DB query with Tier 2 SSOT OHLCV proxy fallback."""
        data_sources: Dict[str, str] = {}

        vix_val, vix_src = await self._get_vix_or_proxy(match_date, bars_slice, timeframe=timeframe)
        data_sources["vix"] = vix_src

        dxy_trend, dxy_src = await self._get_dxy_trend_or_proxy(match_date)
        data_sources["dxy"] = dxy_src

        regime = self._compute_regime_from_bars(bars_slice)
        data_sources["regime"] = "ohlcv"

        rate_cycle, rate_src = await self._get_rate_cycle(match_date)
        data_sources["rate_cycle"] = rate_src

        asset_trend = self._compute_trend_from_bars(bars_slice)
        data_sources["asset_trend"] = "ohlcv"

        return MarketContext(
            vix_level=vix_val,
            vix_category=self._categorize_vix(vix_val),
            dxy_trend=dxy_trend,
            market_regime=regime,
            rate_cycle=rate_cycle,
            asset_trend=asset_trend,
            data_sources=data_sources,
        )

    async def _get_vix_or_proxy(
        self,
        match_date: Optional[datetime],
        bars_slice: Optional[np.ndarray],
        timeframe: str = "D1",
    ) -> Tuple[float, str]:
        """Fetch VIX via PatternSimilarityDataPort or fall back to annualized Yang-Zhang Realized Volatility."""
        try:
            port = self._get_data_port()
            if port is not None:
                vix_res = await port.get_vix_value(match_date=match_date, session=self.session)
                if vix_res is not None:
                    vix_close, vix_dt = vix_res
                    if match_date is None or abs((match_date - vix_dt).days) <= 14:
                        return float(vix_close), "db"
        except Exception as exc:
            logger.debug("VIX DB lookup error: %s", exc)

        if bars_slice is not None and len(bars_slice) >= 10:
            proxy_val = self._compute_yang_zhang_proxy(bars_slice, timeframe=timeframe)
            return float(proxy_val), "ohlcv_proxy"

        return float("nan"), "missing"

    async def _get_dxy_trend_or_proxy(self, match_date: Optional[datetime]) -> Tuple[str, str]:
        """Fetch DXY trend via PatternSimilarityDataPort or fall back to USD basket proxy."""
        try:
            port = self._get_data_port()
            if port is not None:
                series = await port.get_dxy_series(match_date=match_date, limit=15, session=self.session)
                if len(series) >= 5:
                    latest_dt = series[-1][0]
                    if match_date is None or abs((match_date - latest_dt).days) <= 14:
                        prices = [p[1] for p in series]
                        diff = prices[-1] - prices[0]
                        pct = (diff / prices[0]) * 100.0 if prices[0] > 0 else 0.0
                        trend = "bullish" if pct > 0.5 else ("bearish" if pct < -0.5 else "flat")
                        return trend, "db"
        except Exception as exc:
            logger.debug("DXY DB lookup error: %s", exc)

        try:
            from monika.domain.market.usd_strength_proxy import compute_usd_strength_proxy

            proxy_res = await compute_usd_strength_proxy(
                self.session, lookback_bars=20, timeframe="D1", as_of=match_date
            )
            raw_score = proxy_res.get("weighted_usd_change_pct")
            if raw_score is None:
                raw_score = proxy_res.get("composite_usd_score", 0.0)
            score = float(raw_score or 0.0)
            trend = "bullish" if score > 0.4 else ("bearish" if score < -0.4 else "flat")
            return trend, "usd_basket_proxy"
        except Exception:
            return "unknown", "missing"

    async def _get_rate_cycle(self, match_date: Optional[datetime]) -> Tuple[str, str]:
        """Determine monetary policy cycle via PatternSimilarityDataPort."""
        try:
            port = self._get_data_port()
            if port is not None:
                rows = await port.get_interest_rate_history(
                    bank="FED", match_date=match_date, limit=2, session=self.session
                )
                if len(rows) >= 2:
                    rate_diff = rows[0][1] - rows[1][1]
                    if rate_diff > 0.1:
                        return "hiking", "db"
                    if rate_diff < -0.1:
                        return "cutting", "db"
                    return "pause", "db"
                if len(rows) == 1:
                    return "pause", "db"
        except Exception as exc:
            logger.debug("Pattern similarity drawdown gate DB check skipped: %s", exc)
        return "unknown", "missing"

    def _compute_regime_from_bars(self, bars: Optional[np.ndarray]) -> str:
        """Classify OHLCV bar regime using SSOT Wilder ATR displacement efficiency ratio."""
        if bars is None or len(bars) < 15:
            return "trend"

        highs = pd.Series(bars[:, 2], dtype=np.float64)
        lows = pd.Series(bars[:, 3], dtype=np.float64)
        closes = pd.Series(bars[:, 4], dtype=np.float64)
        atr_series = compute_atr(highs, lows, closes, period=min(14, len(bars) - 1)).dropna()
        if atr_series.empty or atr_series.iloc[-1] <= 0.0:
            return "trend"

        atr = float(atr_series.iloc[-1])
        displacement = abs(float(closes.iloc[-1]) - float(closes.iloc[-14]))
        efficiency_ratio = displacement / (atr * 14.0 + 1e-12)

        if efficiency_ratio > 0.45:
            return "trend"
        if efficiency_ratio < 0.20:
            return "range"
        return "volatile_chop"

    def _compute_trend_from_bars(self, bars: Optional[np.ndarray]) -> str:
        """Determines price position relative to EMA."""
        if bars is None or len(bars) < 20:
            return "neutral"

        closes = bars[:, 4]
        period = min(50, len(closes))
        alpha = 2.0 / (period + 1.0)
        ema = float(closes[0])
        for c in closes[1:]:
            ema = alpha * float(c) + (1.0 - alpha) * ema

        if closes[-1] > ema * 1.002:
            return "above_ema"
        if closes[-1] < ema * 0.998:
            return "below_ema"
        return "neutral"

    def _compute_yang_zhang_proxy(self, bars: np.ndarray, timeframe: str = "D1") -> float:
        """Compute SSOT Yang-Zhang Realized Volatility annualized percentage by timeframe."""
        if len(bars) < 10:
            return float("nan")

        df_bars = pd.DataFrame(
            {
                "open": bars[:, 1].astype(np.float64),
                "high": bars[:, 2].astype(np.float64),
                "low": bars[:, 3].astype(np.float64),
                "close": bars[:, 4].astype(np.float64),
            }
        )

        window = min(20, len(bars) - 1)
        bars_per_year = _TF_BARS_PER_YEAR.get(timeframe.upper(), 252)
        yz_series = compute_yang_zhang_volatility(df_bars, window=window).dropna()

        if yz_series.empty or not math.isfinite(float(yz_series.iloc[-1])):
            return float("nan")
        annualized_pct = float(yz_series.iloc[-1]) * math.sqrt(bars_per_year) * 100.0
        return float(np.clip(annualized_pct, 8.0, 75.0))

    def _categorize_vix(self, vix: float) -> str:
        if not math.isfinite(vix):
            return "unknown"
        if vix < self.VIX_THRESHOLDS["low"]:
            return "low"
        if vix < self.VIX_THRESHOLDS["normal"]:
            return "normal"
        if vix < self.VIX_THRESHOLDS["elevated"]:
            return "elevated"
        return "crisis"

    def _compute_adaptive_similarity(self, current: MarketContext, historical: MarketContext) -> Tuple[float, float]:
        """Tier 3: Dynamic adaptive weight re-normalization across available context dimensions."""
        active_weights: Dict[str, float] = {}
        sub_scores: Dict[str, float] = {}

        if math.isfinite(current.vix_level) and math.isfinite(historical.vix_level):
            sub_scores["volatility_similarity"] = (
                1.0
                if current.vix_category == historical.vix_category
                else 0.5
                if abs(current.vix_level - historical.vix_level) <= 8.0
                else 0.0
            )
            active_weights["volatility_similarity"] = self.BASE_WEIGHTS["volatility_similarity"]

        if historical.dxy_trend != "unknown" and current.dxy_trend != "unknown":
            sub_scores["usd_trend_similarity"] = 1.0 if current.dxy_trend == historical.dxy_trend else 0.0
            active_weights["usd_trend_similarity"] = self.BASE_WEIGHTS["usd_trend_similarity"]

        sub_scores["regime_similarity"] = (
            1.0
            if current.market_regime == historical.market_regime
            else 0.5
            if self._regimes_compatible(current.market_regime, historical.market_regime)
            else 0.0
        )
        active_weights["regime_similarity"] = self.BASE_WEIGHTS["regime_similarity"]

        if historical.rate_cycle != "unknown" and current.rate_cycle != "unknown":
            sub_scores["rate_cycle_similarity"] = 1.0 if current.rate_cycle == historical.rate_cycle else 0.0
            active_weights["rate_cycle_similarity"] = self.BASE_WEIGHTS["rate_cycle_similarity"]

        sub_scores["asset_trend_similarity"] = 1.0 if current.asset_trend == historical.asset_trend else 0.0
        active_weights["asset_trend_similarity"] = self.BASE_WEIGHTS["asset_trend_similarity"]

        tot_active = sum(active_weights.values())
        tot_base = sum(self.BASE_WEIGHTS.values())
        coverage = float(tot_active / tot_base)
        weighted_score = min(1.0, max(0.0, sum(sub_scores[k] * (w / tot_active) for k, w in active_weights.items())))

        return float(weighted_score), coverage

    def _regimes_compatible(self, r1: str, r2: str) -> bool:
        if r1 == r2:
            return True
        return (r1, r2) in {
            ("trend", "volatile_chop"),
            ("volatile_chop", "trend"),
            ("range", "squeeze"),
            ("squeeze", "range"),
        }

    async def annotate_top_matches(self, matches: List[PatternMatch], limit: int = 5) -> List[ContextAnnotation]:
        """Tier 2: Annotate top matches with historical narrative via PatternSimilarityDataPort."""
        port = self._get_data_port()
        if port is None:
            return []

        annotations: List[ContextAnnotation] = []
        top_slice = sorted(matches, key=lambda m: m.similarity, reverse=True)[:limit]

        for match in top_slice:
            match_dt = datetime.fromtimestamp(match.end_time, tz=timezone.utc)
            chronicles = await port.get_market_chronicles(
                start_date=match_dt - timedelta(days=7),
                end_date=match_dt + timedelta(days=7),
                limit=3,
                session=self.session,
            )
            annotations.append(
                ContextAnnotation(
                    match=match,
                    chronicle_events=[f"[{c['category'].upper()}] {c['headline']}" for c in chronicles],
                    context_label=match.context_label,
                    context_score=match.context_score,
                )
            )
        return annotations
