# ==============================================================================
# File: indicators/pattern_similarity/outcome_analyzer.py
# ==============================================================================

"""
Forward price trajectory and outcome analyzer for historical pattern matches.
Computes forward returns, direction-aware MFE/MAE, directional bias, and
two-sided binomial significance using SSOT ATR normalization.
"""

from __future__ import annotations

import math
from typing import Dict, List

import numpy as np
import pandas as pd

from monika.domain.indicators.classic import compute_atr

from .models import OutcomeStatistics, PatternMatch, PatternOutcome


class OutcomeAnalyzer:
    """Evaluates what occurred after each matched historical chart pattern."""

    FORWARD_HORIZONS = {
        "D1": {"1d": 1, "2d": 2, "5d": 5, "10d": 10},
        "H4": {"4h": 1, "8h": 2, "1d": 6, "2d": 12, "5d": 30},
        "H1": {"1h": 1, "4h": 4, "8h": 8, "1d": 24, "2d": 48},
    }

    def analyze_outcomes(
        self,
        matches: List[PatternMatch],
        historical_bars: np.ndarray,
        timeframe: str,
        atr_period: int = 14,
    ) -> List[PatternOutcome]:
        """
        Calculates forward outcomes for all matches.
        historical_bars: shape (N, 6) with columns [timestamp, O, H, L, C, V].
        """
        horizons = self.FORWARD_HORIZONS.get(timeframe, self.FORWARD_HORIZONS["H4"])
        max_horizon_bars = max(horizons.values())
        n_bars = len(historical_bars)
        outcomes: List[PatternOutcome] = []

        for match in matches:
            end_idx = match.end_index
            if end_idx + max_horizon_bars >= n_bars or end_idx <= 0 or end_idx >= n_bars:
                continue

            entry_price = float(historical_bars[end_idx, 1])
            if not math.isfinite(entry_price) or entry_price <= 1e-8:
                continue

            lookback_start = max(0, end_idx - max(atr_period * 3, atr_period + 2))
            atr_slice = historical_bars[lookback_start:end_idx]
            atr = self._compute_atr(atr_slice, period=atr_period)
            if not math.isfinite(atr) or atr <= 1e-8:
                continue

            forward_returns: Dict[str, float] = {}
            for h_label, h_bars in horizons.items():
                target_idx = end_idx + h_bars
                if target_idx < n_bars:
                    future_close = float(historical_bars[target_idx, 4])
                    if math.isfinite(future_close):
                        forward_returns[h_label] = float((future_close - entry_price) / atr)

            ret_1d = forward_returns.get("1d", forward_returns.get("5d", 0.0))
            if ret_1d >= 0.25:
                direction = "bullish"
            elif ret_1d <= -0.25:
                direction = "bearish"
            else:
                direction = "neutral"

            forward_slice = historical_bars[end_idx : end_idx + max_horizon_bars]
            highs = forward_slice[:, 2].astype(float)
            lows = forward_slice[:, 3].astype(float)
            if not (np.all(np.isfinite(highs)) and np.all(np.isfinite(lows))):
                continue

            # Direction-aware MFE (>= 0 favorable excursion) & MAE (<= 0 adverse excursion)
            if direction == "bearish":
                mfe = float(max(0.0, (entry_price - float(np.min(lows))) / atr))
                mae = float(min(0.0, (entry_price - float(np.max(highs))) / atr))
            else:
                mfe = float(max(0.0, (float(np.max(highs)) - entry_price) / atr))
                mae = float(min(0.0, (float(np.min(lows)) - entry_price) / atr))

            outcomes.append(
                PatternOutcome(
                    match=match,
                    forward_returns=forward_returns,
                    mfe_atr=mfe,
                    mae_atr=mae,
                    direction=direction,
                    entry_price=entry_price,
                    atr_at_entry=atr,
                )
            )

        return outcomes

    def compute_context_weighted_statistics(
        self,
        outcomes: List[PatternOutcome],
        min_matches: int = 5,
        significance_threshold: float = 0.10,
    ) -> OutcomeStatistics:
        """
        Aggregates outcomes into statistics using composite weights:
        similarity * context_score * coverage_penalty * cross_symbol_weight.
        """
        n = len(outcomes)
        if n < min_matches:
            return OutcomeStatistics(
                is_significant=False,
                match_count=n,
                reason="insufficient_matches",
            )

        weights_list: List[float] = []
        directions_list: List[int] = []
        returns_1d_list: List[float] = []
        mfes_list: List[float] = []
        maes_list: List[float] = []

        for o in outcomes:
            m = o.match
            cov_penalty = 1.0 if m.context_coverage >= 0.50 else 0.50
            w = max(0.01, m.similarity * m.context_score * cov_penalty * m.weight)
            weights_list.append(w)

            dir_code = 1 if o.direction == "bullish" else (-1 if o.direction == "bearish" else 0)
            directions_list.append(dir_code)
            returns_1d_list.append(o.forward_returns.get("1d", 0.0))
            mfes_list.append(o.mfe_atr)
            maes_list.append(abs(o.mae_atr))

        weights = np.array(weights_list, dtype=float)
        weights /= np.sum(weights) + 1e-10

        directions_arr = np.array(directions_list)
        returns_1d = np.array(returns_1d_list, dtype=float)
        mfes = np.array(mfes_list, dtype=float)
        maes = np.array(maes_list, dtype=float)

        weighted_bull = float(np.sum(weights[directions_arr > 0]))
        weighted_bear = float(np.sum(weights[directions_arr < 0]))
        weighted_neutral = float(np.sum(weights[directions_arr == 0]))

        weighted_avg_ret = float(np.sum(weights * returns_1d))
        weighted_mfe = float(np.sum(weights * mfes))
        weighted_mae = float(np.sum(weights * maes))

        bull_raw = int(np.sum(directions_arr > 0))
        bear_raw = int(np.sum(directions_arr < 0))
        dominant_count = max(bull_raw, bear_raw)
        total_directional = bull_raw + bear_raw

        if total_directional >= 4:
            p_val = self._binomial_test(dominant_count, total_directional, p=0.5, two_sided=True)
        else:
            p_val = 1.0

        is_sig = (p_val <= significance_threshold) and (max(weighted_bull, weighted_bear) >= 0.60)
        if weighted_bull >= 0.60 and is_sig:
            bias = "bullish"
        elif weighted_bear >= 0.60 and is_sig:
            bias = "bearish"
        else:
            bias = "neutral"

        win_1r = float(np.mean(mfes >= 1.0))
        win_2r = float(np.mean(mfes >= 2.0))
        win_3r = float(np.mean(mfes >= 3.0))
        implied_rr = float(weighted_mfe / (weighted_mae + 1e-6))

        return OutcomeStatistics(
            is_significant=is_sig,
            match_count=n,
            bullish_pct=weighted_bull,
            bearish_pct=weighted_bear,
            neutral_pct=weighted_neutral,
            avg_return_1d_atr=weighted_avg_ret,
            std_return_1d_atr=float(np.std(returns_1d)),
            median_return_1d_atr=float(np.median(returns_1d)),
            avg_mfe_atr=weighted_mfe,
            avg_mae_atr=weighted_mae,
            implied_rr=implied_rr,
            win_rate_1r=win_1r,
            win_rate_2r=win_2r,
            win_rate_3r=win_3r,
            p_value=float(p_val),
            directional_bias=bias,
        )

    @staticmethod
    def _compute_atr(bars: np.ndarray, period: int = 14) -> float:
        """Compute canonical Wilder ATR over a bar slice; fails closed (0.0) on insufficient/non-finite data."""
        if len(bars) < 2:
            return 0.0
        highs = pd.Series(bars[:, 2], dtype=np.float64)
        lows = pd.Series(bars[:, 3], dtype=np.float64)
        closes = pd.Series(bars[:, 4], dtype=np.float64)
        eff_period = min(period, len(bars) - 1)
        if eff_period < 1:
            return 0.0
        atr_series = compute_atr(highs, lows, closes, period=eff_period)
        valid = atr_series.dropna()
        if valid.empty:
            return 0.0
        val = float(valid.iloc[-1])
        return val if math.isfinite(val) and val > 0.0 else 0.0

    @staticmethod
    def _binomial_test(k: int, n: int, p: float = 0.5, *, two_sided: bool = False) -> float:
        """
        Exact combinatoric Binomial Test under H0: p=0.5 (normal approx for n > 30).
        Defaults to one-sided P(X >= k); set ``two_sided=True`` for two-tailed p-value.
        """
        if k > n or n == 0 or k <= 0:
            return 1.0

        if n <= 30:
            one_sided = sum(math.comb(n, i) * (p**i) * ((1.0 - p) ** (n - i)) for i in range(k, n + 1))
        else:
            mu = n * p
            sigma = math.sqrt(n * p * (1.0 - p))
            if sigma < 1e-8:
                return 1.0
            z = (k - 0.5 - mu) / sigma
            one_sided = 0.5 * math.erfc(z / math.sqrt(2.0))

        p_val = 2.0 * one_sided if two_sided else one_sided
        return float(min(1.0, max(0.0, p_val)))
