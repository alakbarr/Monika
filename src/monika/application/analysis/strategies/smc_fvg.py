from datetime import datetime
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import numpy as np

from monika.application.analysis.strategies.base_strategy import CandleDict, EdgeSignal, EdgeStrategy
from monika.application.analysis.strategies.registry import StrategyRegistry
from monika.core.native.rust_bridge import find_fvg_f64


@StrategyRegistry.register
class SMCFairValueGapStrategy(EdgeStrategy):
    """
    SMC Fair Value Gap (FVG) Strategy.
    Identifies 3-candle price imbalances on H1/H4 timeframes and trades pullbacks
    into unmitigated FVG zones with targeted Risk-Reward ratios.
    """

    strategy_id = "smc_fvg"
    applicable_symbols = {
        "EURUSD",
        "GBPUSD",
        "USDJPY",
        "AUDUSD",
        "XAUUSD",
        "USDCHF",
        "NZDUSD",
        "USDCAD",
        "BTCUSD",
        "ETHUSD",
        "US30",
    }
    compatible_regimes = {"TREND", "STRONG_TREND", "RANGING", "EXPANDING_FAST"}
    factor_family = "trend"

    async def evaluate(self, session: Any, symbol: str, settings: dict, as_of: Optional[datetime] = None) -> EdgeSignal:
        timeframe = self.cfg.get("timeframe", "H1")
        min_rr = float(self.cfg.get("min_rr", 2.0))
        lookback = int(self.cfg.get("lookback", 60))

        candles = await self.get_historical_candles(
            session, symbol, timeframe=timeframe, limit=lookback, as_of=as_of, closed_only=True
        )
        if len(candles) < 15:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=f"Insufficient candle history ({len(candles)}/{lookback}) on {timeframe}",
            )

        current = candles[-1]
        current_price = current.close

        # Detect FVGs from history
        # 3-candle imbalance:
        # Bullish FVG: candle[i+2].low > candle[i].high -> gap between candle[i].high and candle[i+2].low
        # Bearish FVG: candle[i+2].high < candle[i].low -> gap between candle[i+2].high and candle[i].low
        bullish_fvgs = []
        bearish_fvgs = []

        hist = candles[:-1]
        n_hist = len(hist)
        fvg_highs = np.array([float(c.high) for c in hist], dtype=np.float64)
        fvg_lows = np.array([float(c.low) for c in hist], dtype=np.float64)
        fvg_atr = np.zeros(n_hist, dtype=np.float64)
        rust_fvg = find_fvg_f64(fvg_highs, fvg_lows, fvg_atr, min_atr_factor=0.0)

        if rust_fvg is not None:
            formed_indices, fvg_types, gap_highs, gap_lows, filled_indices = rust_fvg
            for k in range(len(formed_indices)):
                if int(filled_indices[k]) >= 0:
                    continue
                c1_idx = int(formed_indices[k]) - 2
                g_low = float(gap_lows[k])
                g_high = float(gap_highs[k])
                g_mid = (g_low + g_high) / 2.0
                if int(fvg_types[k]) == 1:
                    bullish_fvgs.append(
                        {
                            "gap_low": g_low,
                            "gap_high": g_high,
                            "gap_mid": g_mid,
                            "c1_low": float(fvg_lows[c1_idx]),
                            "index": c1_idx,
                        }
                    )
                else:
                    bearish_fvgs.append(
                        {
                            "gap_low": g_low,
                            "gap_high": g_high,
                            "gap_mid": g_mid,
                            "c1_high": float(fvg_highs[c1_idx]),
                            "index": c1_idx,
                        }
                    )
        else:
            for i in range(len(candles) - 3):
                c1, c2, c3 = candles[i], candles[i + 1], candles[i + 2]

                # Bullish FVG
                if c3.low > c1.high:
                    gap_low = c1.high
                    gap_high = c3.low
                    gap_mid = (gap_low + gap_high) / 2.0
                    # Check mitigation in subsequent closed candles (excluding current active candle)
                    subsequent_candles = candles[i + 3 : -1]
                    mitigated = any(c.low <= gap_mid for c in subsequent_candles) if subsequent_candles else False
                    if not mitigated:
                        bullish_fvgs.append(
                            {
                                "gap_low": gap_low,
                                "gap_high": gap_high,
                                "gap_mid": gap_mid,
                                "c1_low": c1.low,
                                "index": i,
                            }
                        )

                # Bearish FVG
                elif c3.high < c1.low:
                    gap_high = c1.low
                    gap_low = c3.high
                    gap_mid = (gap_low + gap_high) / 2.0
                    subsequent_candles = candles[i + 3 : -1]
                    mitigated = any(c.high >= gap_mid for c in subsequent_candles) if subsequent_candles else False
                    if not mitigated:
                        bearish_fvgs.append(
                            {
                                "gap_low": gap_low,
                                "gap_high": gap_high,
                                "gap_mid": gap_mid,
                                "c1_high": c1.high,
                                "index": i,
                            }
                        )

        # Evaluate if current price is within or testing the most recent unmitigated Bullish FVG
        # Robust ATR baseline to prevent microscopic stop losses
        trs = [max(float(candles[-j].high) - float(candles[-j].low), 0.0001) for j in range(1, min(len(candles), 15))]
        atr_fl = sum(trs) / len(trs) if trs else (current_price * 0.005)

        if bullish_fvgs:
            latest_fvg = bullish_fvgs[-1]
            if latest_fvg["gap_low"] <= current_price <= latest_fvg["gap_high"] * 1.002:
                sl_dist = max(atr_fl * 0.75, (latest_fvg["gap_high"] - latest_fvg["gap_low"]) * 0.5)
                sl = current_price - sl_dist
                risk = current_price - sl
                if risk > 0:
                    tp = current_price + (risk * min_rr)
                    return EdgeSignal(
                        strategy_id=self.strategy_id,
                        symbol=symbol,
                        direction="buy",
                        valid=True,
                        confidence=0.80,
                        entry_price=current_price,
                        stop_loss=round(sl, 5),
                        take_profit=round(tp, 5),
                        factor_family="trend",
                        exit_style="intraday_adr",
                        ttl_minutes=180,
                        rationale=f"SMC Bullish FVG retest on {timeframe} ({latest_fvg['gap_low']:.5f} - {latest_fvg['gap_high']:.5f}) with RR 1:{min_rr}",
                        tags=["smc", "fvg", "bullish_imbalance"],
                        meta={"fvg": latest_fvg, "timeframe": timeframe},
                    )

        # Evaluate if current price is within or testing the most recent unmitigated Bearish FVG
        if bearish_fvgs:
            latest_fvg = bearish_fvgs[-1]
            if latest_fvg["gap_low"] * 0.998 <= current_price <= latest_fvg["gap_high"]:
                sl_dist = max(atr_fl * 0.75, (latest_fvg["gap_high"] - latest_fvg["gap_low"]) * 0.5)
                sl = current_price + sl_dist
                risk = sl - current_price
                if risk > 0:
                    tp = current_price - (risk * min_rr)
                    return EdgeSignal(
                        strategy_id=self.strategy_id,
                        symbol=symbol,
                        direction="sell",
                        valid=True,
                        confidence=0.80,
                        entry_price=current_price,
                        stop_loss=round(sl, 5),
                        take_profit=round(tp, 5),
                        factor_family="trend",
                        exit_style="intraday_adr",
                        ttl_minutes=180,
                        rationale=f"SMC Bearish FVG retest on {timeframe} ({latest_fvg['gap_low']:.5f} - {latest_fvg['gap_high']:.5f}) with RR 1:{min_rr}",
                        tags=["smc", "fvg", "bearish_imbalance"],
                        meta={"fvg": latest_fvg, "timeframe": timeframe},
                    )

        return EdgeSignal(
            strategy_id=self.strategy_id,
            symbol=symbol,
            direction=None,
            valid=False,
            confidence=0.0,
            rationale=f"No active FVG re-test confluence found on {timeframe}",
        )
