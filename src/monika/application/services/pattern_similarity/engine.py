# ==============================================================================
# File: application/services/pattern_similarity/engine.py
# ==============================================================================

"""
Main Pattern Similarity Screening Engine (Application Layer).

Orchestrates multi-timeframe scanning, resilient context scoring, cross-symbol
matching & outcome weighting, and LLM verdict weight calibration.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from monika.domain.indicators.pattern_similarity.models import (
    MultiTimeframeScreeningResult,
    PatternMatch,
    PatternOutcome,
    SingleTimeframeResult,
)
from monika.domain.indicators.pattern_similarity.normalizer import PriceNormalizer
from monika.domain.indicators.pattern_similarity.outcome_analyzer import OutcomeAnalyzer
from monika.domain.indicators.pattern_similarity.scanner import SimilarityScanner

from .context_scorer import ContextScorer
from .context_verifier import PatternContextVerifier

logger = logging.getLogger("TradingAgent.PatternSimilarityEngine")


class PatternSimilarityEngine:
    """Context-aware, multi-timeframe historical chart pattern similarity engine."""

    DEFAULT_WINDOW_SIZES = {"D1": 40, "H4": 30, "H1": 24}
    DEFAULT_LOOKBACK_YEARS = {"D1": 4.0, "H4": 3.0, "H1": 1.5}
    TF_WEIGHTS = {"D1": 0.40, "H4": 0.35, "H1": 0.25}

    def __init__(self, session: Any, settings: Optional[dict] = None, data_port: Optional[Any] = None):
        self.session = session
        self.settings = settings or {}
        self._data_port = data_port

        self.normalizer = PriceNormalizer()
        self.scanner = SimilarityScanner()
        self.context_scorer = ContextScorer(session, self.settings, data_port=data_port)
        self.outcome_analyzer = OutcomeAnalyzer()
        self.context_verifier = PatternContextVerifier(self.settings, data_port=data_port)

        ps_cfg = self.settings.get("pattern_similarity", {})
        self.enabled = ps_cfg.get("enabled", True)
        self.top_k = ps_cfg.get("top_k", 20)
        self.min_similarity = ps_cfg.get("min_similarity", 0.75)
        self.min_matches = ps_cfg.get("min_matches_for_signal", 5)
        self.cross_symbol_enabled = ps_cfg.get("cross_symbol_enabled", True)
        self.cross_symbol_weight = ps_cfg.get("cross_symbol_weight", 0.5)
        self.cross_symbol_max_symbols = ps_cfg.get("cross_symbol_max_symbols", 3)
        self.llm_context_verify = ps_cfg.get("llm_context_verify", True)
        self.window_sizes = ps_cfg.get("window_sizes", self.DEFAULT_WINDOW_SIZES)
        self.lookback_years = ps_cfg.get("lookback_years", self.DEFAULT_LOOKBACK_YEARS)

    def _get_data_port(self) -> Any:
        if self._data_port is not None:
            return self._data_port
        from monika.domain.ports import get_default_pattern_similarity_repository

        return get_default_pattern_similarity_repository(settings=self.settings, session=self.session)

    async def screen(
        self,
        symbol: str,
        timeframes: Optional[List[str]] = None,
        llm_client: Optional[Any] = None,
    ) -> MultiTimeframeScreeningResult:
        """Executes end-to-end multi-timeframe pattern similarity screening for a symbol."""
        if not self.enabled:
            return MultiTimeframeScreeningResult.empty(symbol)

        tfs = timeframes or ["D1", "H4", "H1"]
        per_tf_results: Dict[str, SingleTimeframeResult] = {}
        per_tf_outcomes: Dict[str, List[PatternOutcome]] = {}
        current_bars_by_tf: Dict[str, Optional[np.ndarray]] = {}

        for tf in tfs:
            tf_res, tf_outcomes, cur_bars = await self._screen_single_tf(symbol, tf)
            per_tf_results[tf] = tf_res
            per_tf_outcomes[tf] = tf_outcomes
            current_bars_by_tf[tf] = cur_bars

        if self.cross_symbol_enabled:
            await self._add_cross_symbol_matches(symbol, per_tf_results, per_tf_outcomes, current_bars_by_tf)

        aggregated = self._aggregate_multi_tf(symbol, per_tf_results)

        if self.llm_context_verify and aggregated.has_significant_results():
            await self._verify_contexts_with_llm(symbol, aggregated, per_tf_outcomes, llm_client)

        return aggregated

    async def compare_specific_date(
        self,
        symbol: str,
        target_date_str: str,
        timeframe: str = "D1",
        window_size: int = 30,
    ) -> str:
        """Compare current market pattern against an exact historical date window."""
        from dateutil import parser

        port = self._get_data_port()
        if port is None:
            return "Error: Pattern similarity data repository unavailable."

        try:
            target_dt = parser.parse(target_date_str)
            if target_dt.tzinfo is None:
                target_dt = target_dt.replace(tzinfo=timezone.utc)
        except Exception:
            return f"Error: Invalid date format '{target_date_str}'. Use ISO format YYYY-MM-DD."

        cur_bars = await port.get_ohlcv_bars(
            symbol=symbol, timeframe=timeframe, limit=window_size, session=self.session
        )
        if not cur_bars or len(cur_bars) < window_size:
            return f"Error: Insufficient recent price history for {symbol} ({timeframe})."

        hist_bars = await port.get_ohlcv_bars(
            symbol=symbol, timeframe=timeframe, limit=window_size, until=target_dt, session=self.session
        )
        if not hist_bars or len(hist_bars) < window_size:
            return f"Error: Insufficient historical price bars around {target_date_str} for {symbol} ({timeframe})."

        cur_closes = np.array([float(b["close"]) for b in cur_bars])
        hist_closes = np.array([float(b["close"]) for b in hist_bars])

        cur_norm = PriceNormalizer.z_normalize(cur_closes)
        hist_norm = PriceNormalizer.z_normalize(hist_closes)

        corr = float(np.corrcoef(cur_norm, hist_norm)[0, 1]) if np.std(cur_norm) > 0 and np.std(hist_norm) > 0 else 0.0
        eucl_dist = float(np.linalg.norm(cur_norm - hist_norm))
        similarity_score = max(0.0, 1.0 - (eucl_dist / (np.sqrt(len(cur_norm)) * 2)))

        cur_ret = ((cur_closes[-1] - cur_closes[0]) / max(abs(cur_closes[0]), 1e-12)) * 100.0
        hist_ret = ((hist_closes[-1] - hist_closes[0]) / max(abs(hist_closes[0]), 1e-12)) * 100.0

        return (
            f"=== Pattern Comparison: {symbol} ({timeframe}) ===\n"
            f"Current Window: {cur_bars[0]['timestamp'].strftime('%Y-%m-%d')} to {cur_bars[-1]['timestamp'].strftime('%Y-%m-%d')} (Return: {cur_ret:+.2f}%)\n"
            f"Target Window:  {hist_bars[0]['timestamp'].strftime('%Y-%m-%d')} to {hist_bars[-1]['timestamp'].strftime('%Y-%m-%d')} (Return: {hist_ret:+.2f}%)\n"
            f"Correlation: {corr:.3f}\n"
            f"Similarity Score: {similarity_score * 100:.1f}%\n"
            f"Normalized Euclidean Distance: {eucl_dist:.2f}\n"
            f"Interpretation: {'High Structural Match' if corr > 0.7 else ('Moderate Resemblance' if corr > 0.4 else 'Low / Divergent Structure')}"
        )

    async def _screen_single_tf(
        self, symbol: str, timeframe: str
    ) -> Tuple[SingleTimeframeResult, List[PatternOutcome], Optional[np.ndarray]]:
        """Screen a single timeframe and return result, full outcomes, and cached current_bars."""
        w_size = int(self.window_sizes.get(timeframe, self.DEFAULT_WINDOW_SIZES.get(timeframe, 30)))
        lb_years = float(self.lookback_years.get(timeframe, self.DEFAULT_LOOKBACK_YEARS.get(timeframe, 2.0)))

        current_bars = await self._fetch_recent_bars(symbol, timeframe, w_size)
        if current_bars is None or len(current_bars) < w_size:
            return SingleTimeframeResult.empty(timeframe), [], current_bars

        historical_bars = await self._fetch_historical_bars(symbol, timeframe, lb_years)
        if historical_bars is None or len(historical_bars) < w_size * 2:
            return SingleTimeframeResult.empty(timeframe), [], current_bars

        matches = await asyncio.to_thread(
            self.scanner.find_similar_patterns,
            current_bars,
            historical_bars,
            w_size,
            self.top_k,
            self.min_similarity,
            "euclidean",
        )
        if not matches:
            return SingleTimeframeResult.empty(timeframe), [], current_bars

        await self.context_scorer.score_matches(
            matches=matches,
            symbol=symbol,
            timeframe=timeframe,
            historical_bars=historical_bars,
        )

        outcomes = self.outcome_analyzer.analyze_outcomes(
            matches=matches,
            historical_bars=historical_bars,
            timeframe=timeframe,
        )
        stats = self.outcome_analyzer.compute_context_weighted_statistics(
            outcomes=outcomes,
            min_matches=self.min_matches,
            significance_threshold=0.10,
        )

        avg_sim = float(np.mean([m.similarity for m in matches]))
        sorted_outcomes = sorted(outcomes, key=lambda o: o.match.similarity, reverse=True)[:5] if outcomes else []

        return (
            SingleTimeframeResult(
                timeframe=timeframe,
                statistics=stats,
                top_matches=sorted(matches, key=lambda m: m.similarity, reverse=True)[:5],
                top_outcomes=sorted_outcomes,
                avg_similarity=avg_sim,
            ),
            outcomes,
            current_bars,
        )

    async def _add_cross_symbol_matches(
        self,
        primary_symbol: str,
        per_tf: Dict[str, SingleTimeframeResult],
        per_tf_outcomes: Dict[str, List[PatternOutcome]],
        current_bars_by_tf: Dict[str, Optional[np.ndarray]],
    ) -> None:
        """Score & merge cross-symbol matches only for timeframes below min_matches."""
        universe = self.settings.get("trading", {}).get("asset_universe", [])
        other_symbols = [s for s in universe if s != primary_symbol][: self.cross_symbol_max_symbols]
        if not other_symbols:
            return

        for tf, res in per_tf.items():
            if res.match_count >= self.min_matches:
                continue

            current_bars = current_bars_by_tf.get(tf)
            w_size = int(self.window_sizes.get(tf, 30))
            if current_bars is None or len(current_bars) < w_size:
                continue
            lb_years = float(self.lookback_years.get(tf, 2.0))
            needed = max(0, self.top_k - res.match_count)
            if needed == 0:
                continue

            tf_outcomes = per_tf_outcomes.setdefault(tf, [])
            added_any = False

            for other_sym in other_symbols:
                other_hist = await self._fetch_historical_bars(other_sym, tf, lb_years)
                if other_hist is None or len(other_hist) < w_size * 2:
                    continue

                cross_matches = await asyncio.to_thread(
                    self.scanner.find_similar_patterns,
                    current_bars,
                    other_hist,
                    w_size,
                    min(4, needed),
                    self.min_similarity + 0.05,
                )
                if not cross_matches:
                    continue

                for m in cross_matches:
                    m.is_cross_symbol = True
                    m.source_symbol = other_sym
                    m.weight = self.cross_symbol_weight

                await self.context_scorer.score_matches(
                    matches=cross_matches,
                    symbol=other_sym,
                    timeframe=tf,
                    historical_bars=other_hist,
                )
                cross_outcomes = self.outcome_analyzer.analyze_outcomes(
                    matches=cross_matches,
                    historical_bars=other_hist,
                    timeframe=tf,
                )
                res.add_cross_symbol_matches(cross_matches)
                tf_outcomes.extend(cross_outcomes)
                added_any = True

            if added_any and tf_outcomes:
                res.statistics = self.outcome_analyzer.compute_context_weighted_statistics(
                    outcomes=tf_outcomes,
                    min_matches=self.min_matches,
                    significance_threshold=0.10,
                )
                res.top_outcomes = sorted(tf_outcomes, key=lambda o: o.match.similarity, reverse=True)[:5]

    def _aggregate_multi_tf(
        self, symbol: str, per_tf: Dict[str, SingleTimeframeResult]
    ) -> MultiTimeframeScreeningResult:
        """Weighted aggregation across all timeframes."""
        weighted_bull = 0.0
        weighted_bear = 0.0
        total_weight = 0.0
        sig_tfs: List[str] = []
        biases: Dict[str, str] = {}

        for tf, res in per_tf.items():
            if not res.statistics.is_significant:
                continue
            w = self.TF_WEIGHTS.get(tf, 0.25)
            weighted_bull += w * res.statistics.bullish_pct
            weighted_bear += w * res.statistics.bearish_pct
            total_weight += w
            sig_tfs.append(tf)
            biases[tf] = res.statistics.directional_bias

        if total_weight > 0:
            consensus_bull = weighted_bull / total_weight
            consensus_bear = weighted_bear / total_weight
        else:
            consensus_bull = 0.5
            consensus_bear = 0.5

        if consensus_bull >= 0.60:
            overall_bias = "bullish"
        elif consensus_bear >= 0.60:
            overall_bias = "bearish"
        else:
            overall_bias = "neutral"

        active_biases = [b for b in biases.values() if b != "neutral"]
        has_conflict = len(set(active_biases)) > 1

        if len(sig_tfs) >= 3 and not has_conflict:
            confidence = "high"
        elif len(sig_tfs) >= 2 and not has_conflict:
            confidence = "medium"
        elif len(sig_tfs) >= 1:
            confidence = "low"
        else:
            confidence = "none"

        return MultiTimeframeScreeningResult(
            symbol=symbol,
            overall_bias=overall_bias,
            confidence=confidence,
            consensus_bullish_pct=float(consensus_bull),
            consensus_bearish_pct=float(consensus_bear),
            has_timeframe_conflict=has_conflict,
            significant_timeframes=sig_tfs,
            per_timeframe=per_tf,
            screening_timestamp=datetime.now(timezone.utc),
        )

    async def _verify_contexts_with_llm(
        self,
        symbol: str,
        result: MultiTimeframeScreeningResult,
        per_tf_outcomes: Dict[str, List[PatternOutcome]],
        llm_client: Optional[Any],
    ) -> None:
        """Invoke LLM verifier on top matches and feed adjustment_factor back into weighted statistics."""
        if not llm_client:
            return
        top_tf = result.significant_timeframes[0] if result.significant_timeframes else "D1"
        curr_ctx = self.context_scorer.get_cached_context(symbol=symbol, timeframe=top_tf)
        if not curr_ctx:
            return

        web_search_enabled = self.settings.get("pattern_similarity", {}).get("web_search_fallback", True)
        verdicts = await self.context_verifier.verify_top_matches(
            symbol=symbol,
            result=result,
            current_context=curr_ctx,
            session=self.session,
            llm_client=llm_client,
            web_search_enabled=web_search_enabled,
            limit=3,
        )
        result.context_verdicts = verdicts
        if not verdicts:
            return

        # Apply adjustment_factor weights back into matched PatternMatch objects and refresh stats
        for v in verdicts:
            v.match.weight = float(max(0.05, min(1.0, v.match.weight * v.adjustment_factor)))

        for tf, tf_outcomes in per_tf_outcomes.items():
            if tf in result.per_timeframe and tf_outcomes:
                result.per_timeframe[tf].statistics = self.outcome_analyzer.compute_context_weighted_statistics(
                    outcomes=tf_outcomes,
                    min_matches=self.min_matches,
                    significance_threshold=0.10,
                )

        refreshed = self._aggregate_multi_tf(symbol, result.per_timeframe)
        result.overall_bias = refreshed.overall_bias
        result.confidence = refreshed.confidence
        result.consensus_bullish_pct = refreshed.consensus_bullish_pct
        result.consensus_bearish_pct = refreshed.consensus_bearish_pct
        result.has_timeframe_conflict = refreshed.has_timeframe_conflict
        result.significant_timeframes = refreshed.significant_timeframes

    async def _fetch_recent_bars(self, symbol: str, timeframe: str, count: int) -> Optional[np.ndarray]:
        port = self._get_data_port()
        if port is None:
            return None
        rows = await port.get_ohlcv_bars(symbol=symbol, timeframe=timeframe, limit=count, session=self.session)
        if len(rows) < count:
            return None
        data = [
            [
                r["timestamp"].timestamp() if r.get("timestamp") else 0.0,
                r["open"],
                r["high"],
                r["low"],
                r["close"],
                r.get("volume", 0.0),
            ]
            for r in rows
        ]
        return np.array(data, dtype=float)

    async def _fetch_historical_bars(self, symbol: str, timeframe: str, lookback_years: float) -> Optional[np.ndarray]:
        port = self._get_data_port()
        if port is None:
            return None
        rows = await port.get_ohlcv_bars(
            symbol=symbol, timeframe=timeframe, lookback_years=lookback_years, session=self.session
        )
        if len(rows) < 40:
            return None
        data = [
            [
                r["timestamp"].timestamp() if r.get("timestamp") else 0.0,
                r["open"],
                r["high"],
                r["low"],
                r["close"],
                r.get("volume", 0.0),
            ]
            for r in rows
        ]
        return np.array(data, dtype=float)
