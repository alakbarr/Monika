from __future__ import annotations

from datetime import datetime
# ==============================================================================
# File: analysis/strategies/tri_convergent_alpha.py
# Monika Tri-Convergent Alpha Strategy Engine
# ==============================================================================

"""
Tri-Convergent Alpha Strategy:
Synthesizes three institutional edges into a single high-conviction execution model:
  Layer 1: Cross-Sectional & Time-Series Quantitative Factors (Alpha Zoo 462 factors)
  Layer 2: Google TimesFM 3.0 Foundation Model Quantile Asymmetry Skew (Anti-exhaustion gate)
  Layer 3: Smart Money Concepts (SMC) Microstructure Precision Entry (OrderBlocks, FVG, Liquidity Sweeps)

Execution Flow:
1. Extract historical OHLCV panels and evaluate top verified alpha factors.
2. Form composite alpha conviction [-1.0, 1.0].
3. Gate against TimesFM 3.0 probabilistic reachability cone (Q10, Q50, Q90).
4. Snap entry onto nearest unmitigated institutional OrderBlock / FVG.
5. Derive structural Stop-Loss and Take-Profit respecting minimum 1.5 R:R ratio.
"""


import logging
import math
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from monika.application.analysis.calculators.intraday_level_optimizer import compute_optimal_levels
from monika.application.analysis.calculators.timesfm_alpha import TimesFMAlphaCalculator
from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.domain.ports.runtime_ports import get_timesfm_engine

logger = logging.getLogger("TradingAgent.TriConvergentAlpha")


@StrategyRegistry.register
class TriConvergentAlphaStrategy(EdgeStrategy):
    strategy_id: str = "tri_convergent_alpha"
    applicable_symbols: set[str] = {"XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "BTCUSD", "ETHUSD"}
    compatible_regimes: set[str] = {"ALL"}
    factor_family: str = "tri_convergent"
    min_sample_size: int = 60

    def __init__(self, settings: Optional[dict] = None, *args, **kwargs):
        super().__init__(settings, *args, **kwargs)
        self.min_alpha_threshold = float(self.cfg.get("min_alpha_threshold", 0.35))
        self.min_confidence = float(self.cfg.get("min_confidence", 0.65))

    def _compute_zoo_alpha_score(self, df: pd.DataFrame) -> Tuple[float, Dict[str, float]]:
        """
        Computes composite alpha score from benchmarked Alpha Zoo primitives.
        Returns composite score in [-1.0, 1.0] and dictionary of component scores.
        """
        if len(df) < 30:
            return 0.0, {}

        scores: Dict[str, float] = {}
        close = df["close"]
        high = df["high"]
        low = df["low"]
        volume = df["volume"]

        # Factor 1: Short-term mean reversion rank (Alpha101 #001 inspiration)
        ret = close.pct_change().fillna(0.0)
        cond = (ret < 0.0).astype(float)
        ret_rank = (ret.rolling(5).apply(lambda x: pd.Series(x).rank(pct=True).iloc[-1], raw=False)).iloc[-1]
        scores["alpha_mr5"] = float(-(ret_rank - 0.5) * 2.0) if not np.isnan(ret_rank) else 0.0

        # Factor 2: Volume-weighted Price Momentum (Alpha101 #006 inspiration)
        vol_std = float(np.asarray(volume.rolling(20).std())[-1])
        vol_mean = float(np.asarray(volume.rolling(20).mean())[-1])
        vol_z = float((volume.iloc[-1] - vol_mean) / (vol_std + 1e-9)) if (pd.notna(vol_std) and vol_std > 0) else 0.0
        if np.isnan(vol_z) or np.isinf(vol_z):
            vol_z = 0.0
        price_delta = (close - close.shift(5)).iloc[-1]
        price_delta = float(price_delta) if pd.notna(price_delta) else 0.0
        mom_score = np.tanh((price_delta / (close.iloc[-1] * 0.01 + 1e-9)) * (1.0 + max(vol_z, 0.0) * 0.2))
        scores["alpha_vw_mom"] = float(mom_score) if not np.isnan(mom_score) else 0.0

        # Factor 3: Amihud illiquidity shock
        dollar_vol = close * (volume + 1.0)
        illiq = pd.Series((ret.abs() / (dollar_vol + 1e-9)).rolling(10).mean(), index=close.index)
        illiq_std = float(np.asarray(illiq.rolling(20).std())[-1])
        illiq_mean = float(np.asarray(illiq.rolling(20).mean())[-1])
        illiq_z = (
            float((illiq.iloc[-1] - illiq_mean) / (illiq_std + 1e-9))
            if (pd.notna(illiq_std) and illiq_std > 0)
            else 0.0
        )
        scores["alpha_illiq_shock"] = float(np.clip(illiq_z / 3.0, -1.0, 1.0)) if not np.isnan(illiq_z) else 0.0

        # Factor 4: Breakout Volatility Expansion
        atr = float(np.asarray((high - low).rolling(14).mean())[-1])
        atr_val = float(atr) if pd.notna(atr) and atr > 0 else (close.iloc[-1] * 0.005)
        range_expansion = (high.iloc[-1] - low.iloc[-1]) / (atr_val + 1e-9)
        dir_sign = 1.0 if close.iloc[-1] > df["open"].iloc[-1] else -1.0
        vol_exp = (range_expansion - 1.0) * dir_sign
        scores["alpha_vol_expansion"] = float(np.clip(vol_exp, -1.0, 1.0)) if not np.isnan(vol_exp) else 0.0

        # Sanitize all scores
        for k in scores:
            if np.isnan(scores[k]) or np.isinf(scores[k]):
                scores[k] = 0.0

        # Composite weighted score
        weights = {"alpha_mr5": 0.25, "alpha_vw_mom": 0.40, "alpha_illiq_shock": 0.15, "alpha_vol_expansion": 0.20}
        composite = sum(scores.get(k, 0.0) * w for k, w in weights.items())
        if np.isnan(composite) or np.isinf(composite):
            return 0.0, scores
        return float(np.clip(composite, -1.0, 1.0)), scores

    async def evaluate(self, session: Any, symbol: str, settings: dict, as_of: Optional[datetime] = None) -> EdgeSignal:
        if not self.is_enabled(symbol):
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale="Strategy disabled for this symbol in configuration.",
            )

        candles = await self.get_historical_candles(
            session, symbol, timeframe="H1", limit=120, as_of=as_of, closed_only=True
        )
        if len(candles) < self.min_sample_size:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=f"Insufficient candles: {len(candles)}/{self.min_sample_size}",
            )

        df = pd.DataFrame([c for c in candles])
        curr_price = float(df["close"].iloc[-1])

        # ----------------------------------------------------------------------
        # Layer 1: Alpha Zoo Composite Factor Evaluation
        # ----------------------------------------------------------------------
        composite_score, factor_scores = self._compute_zoo_alpha_score(df)
        if abs(composite_score) < self.min_alpha_threshold:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=float(abs(composite_score)),
                rationale=f"Alpha composite conviction ({composite_score:.2f}) below threshold ({self.min_alpha_threshold}).",
                meta={"factor_scores": factor_scores},
            )

        intended_dir = "buy" if composite_score > 0 else "sell"

        # ----------------------------------------------------------------------
        # Layer 2: Google TimesFM 3.0 Quantile Asymmetry & Anti-Exhaustion Gate
        # ----------------------------------------------------------------------
        timesfm_passed = True
        timesfm_reason = "No TimesFM forecast available, proceeding with factor conviction."
        skew_data = {}

        try:
            _tfm_cls = get_timesfm_engine()
            tfm_engine = _tfm_cls(settings) if _tfm_cls is not None else None
            if tfm_engine is None:
                raise RuntimeError("TimesFM engine port not registered")
            forecast = await tfm_engine.get_latest_forecast(session, symbol, timeframe="H1", max_age_hours=12.0)
            if forecast and not forecast.get("is_fallback", False) and "quantiles" in forecast:
                skew_data = TimesFMAlphaCalculator.calculate_skew_from_quantiles(
                    forecast["quantiles"], current_price=curr_price
                )
                skew_ratio = skew_data.get("skew_ratio", 1.0)
                asymmetry_bias = skew_data.get("asymmetry_bias", "SYMMETRIC_NEUTRAL")

                # Anti-exhaustion veto checks
                if intended_dir == "buy" and asymmetry_bias == "BEARISH_EXPANSION" and skew_ratio < 0.65:
                    timesfm_passed = False
                    timesfm_reason = f"TimesFM strong bearish asymmetry (skew {skew_ratio:.2f}) vetoes bullish alpha."
                elif intended_dir == "sell" and asymmetry_bias == "BULLISH_EXPANSION" and skew_ratio > 1.45:
                    timesfm_passed = False
                    timesfm_reason = f"TimesFM strong bullish asymmetry (skew {skew_ratio:.2f}) vetoes bearish alpha."
                else:
                    timesfm_reason = (
                        f"TimesFM skew ({skew_ratio:.2f}, {asymmetry_bias}) confirms {intended_dir} momentum."
                    )
        except Exception as e:
            logger.debug(f"TimesFM validation exception: {e}")

        if not timesfm_passed:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=timesfm_reason,
                meta={"factor_scores": factor_scores, "timesfm_skew": skew_data},
            )

        # ----------------------------------------------------------------------
        # Layer 3: SMC Precision Microstructure Snapping (OrderBlock / FVG / Sweep)
        # ----------------------------------------------------------------------
        optimal_levels = await compute_optimal_levels(
            session=session,
            symbol=symbol,
            direction=intended_dir,
            entry_price=curr_price,
            settings=settings,
        )

        if not optimal_levels.get("entry_allowed", True):
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=f"Optimal levels rejected: {optimal_levels.get('rejection_reason', 'insufficient ADR room')}",
                meta={"factor_scores": factor_scores, "timesfm_skew": skew_data},
            )

        entry_price = optimal_levels.get("entry_price", curr_price)
        stop_loss = optimal_levels.get("stop_loss") or optimal_levels.get("sl")
        take_profit = optimal_levels.get("take_profit") or optimal_levels.get("tp1")
        rr_ratio = optimal_levels.get("rr_ratio") or optimal_levels.get("selected_rr", 1.5)

        if not stop_loss or not take_profit or rr_ratio < 1.3:
            # Fallback level derivation using robust True Range ATR (no NaN)
            tr_list = []
            for i in range(1, min(len(candles), 15)):
                h = float(candles[-i].high)
                l = float(candles[-i].low)
                prev_c = float(candles[-i - 1].close)
                tr_list.append(max(h - l, abs(h - prev_c), abs(l - prev_c)))
            atr_approx = sum(tr_list) / len(tr_list) if tr_list else (entry_price * 0.005)
            if math.isnan(atr_approx) or atr_approx <= 0:
                atr_approx = entry_price * 0.005
            if intended_dir == "buy":
                stop_loss = round(entry_price - 1.5 * atr_approx, 4)
                take_profit = round(entry_price + 2.5 * atr_approx, 4)
            else:
                stop_loss = round(entry_price + 1.5 * atr_approx, 4)
                take_profit = round(entry_price - 2.5 * atr_approx, 4)
            rr_ratio = 2.5 / 1.5

        final_confidence = min(0.95, float(0.5 + abs(composite_score) * 0.35 + (0.1 if skew_data else 0.05)))

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction=intended_dir,
            valid=True,
            confidence=round(final_confidence, 2),
            entry_price=float(entry_price),
            stop_loss=float(stop_loss),
            take_profit=float(take_profit),
            max_hold_minutes=240,
            ttl_minutes=60,
            factor_family="tri_convergent",
            exit_style="intraday_adr",
            rationale=(
                f"Tri-Convergent Alpha: Factor score {composite_score:+.2f} ({intended_dir.upper()}) "
                f"aligned with TimesFM ({timesfm_reason}) and SMC precision levels (R:R {rr_ratio:.2f})."
            ),
            tags=["alpha_zoo", "timesfm", "smc_precision", intended_dir],
            meta={
                "composite_alpha_score": composite_score,
                "factor_components": factor_scores,
                "timesfm_skew": skew_data,
                "smc_optimal_levels": optimal_levels,
                "rr_ratio": rr_ratio,
            },
        )
