from datetime import datetime
from monika.application.analysis.strategies.base_strategy import EdgeStrategy, EdgeSignal
from typing import Optional, Dict, Any, List
import math, numpy as np, pandas as pd, datetime, logging, decimal


class SynthesizedStrategy_alpha_eurusd_6d622a(EdgeStrategy):
    strategy_id: str = "alpha_eurusd_6d622a"
    applicable_symbols: set = {"EURUSD"}

    def __init__(self, settings: Optional[Dict[str, Any]] = None, *args, **kwargs) -> None:
        super().__init__(settings or {}, *args, **kwargs)
        self.timeframe = self.param("timeframe", "H1")
        self.limit = self.param("limit", 150)
        self.base_window = self.param("base_window", 24)
        self.k = self.param("k", 0.5)
        self.vol_threshold = self.param("vol_threshold", 1.2)

    async def evaluate(
        self, session: Any, symbol: str, settings: Dict[str, Any], as_of: Optional[Any] = None
    ) -> EdgeSignal:
        current_settings = {**self.settings, **settings}
        timeframe = current_settings.get("timeframe", self.timeframe)
        limit = current_settings.get("limit", self.limit)

        try:
            candles = await self.get_historical_candles(
                session=session, symbol=symbol, timeframe=timeframe, limit=limit, as_of=as_of
            )
        except Exception as e:
            logging.error(f"Error fetching candles for {symbol}: {e}")
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=f"Failed to fetch candles: {str(e)}",
                tags=["error"],
            )

        if not candles or len(candles) < 60:
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=f"Insufficient candle history. Got {len(candles) if candles else 0}, need 60.",
                tags=["insufficient_data"],
            )

        try:
            # Convert candles to DataFrame safely
            data = []
            for c in candles:
                try:
                    high = float(c.high) if hasattr(c, "high") else float(c["high"])
                    low = float(c.low) if hasattr(c, "low") else float(c["low"])
                    close = float(c.close) if hasattr(c, "close") else float(c["close"])
                    open_val = float(c.open) if hasattr(c, "open") else float(c["open"])
                    volume = float(c.volume) if hasattr(c, "volume") else float(c["volume"])
                except Exception as exc:
                    logging.getLogger(__name__).debug("Skipping unparseable candle in %s: %s", symbol, exc)
                    continue
                data.append({"high": high, "low": low, "close": close, "open": open_val, "volume": volume})

            if len(data) < 60:
                return EdgeSignal(
                    strategy_id=self.strategy_id,
                    symbol=symbol,
                    direction=None,
                    valid=False,
                    confidence=0.0,
                    rationale="Insufficient valid candles after parsing.",
                    tags=["insufficient_data"],
                )

            df = pd.DataFrame(data)

            # Calculate volume-weighted dynamic parameters safely
            vol_ma = df["volume"].rolling(window=20, min_periods=1).mean().replace(0, 1e-9).fillna(1.0)
            vr = (df["volume"] / vol_ma).to_numpy(dtype=float)
            df["vol_ratio"] = np.where(np.isfinite(vr) & (vr > 1e-6), vr, 1.0)

            # Dynamic lookback window N_t based on volume ratio (guaranteed clean integer 10 to 50)
            raw_n = (self.base_window / df["vol_ratio"]).clip(10, 50).round().fillna(self.base_window)
            df["dynamic_n"] = raw_n.astype(int)

            # Only the latest bar's bands are inspected; slice its prior dynamic_n bars directly
            n_latest = int(df["dynamic_n"].iloc[-1])
            start_idx = max(0, len(df) - 1 - n_latest)
            df["upper_band"] = np.nan
            df["lower_band"] = np.nan
            df.iloc[-1, df.columns.get_loc("upper_band")] = float(df["high"].iloc[start_idx:-1].max())
            df.iloc[-1, df.columns.get_loc("lower_band")] = float(df["low"].iloc[start_idx:-1].min())

            # Volume-Weighted ATR (VWATR) for dynamic expansion
            df["prev_close"] = df["close"].shift(1)
            df["tr"] = np.maximum(
                df["high"] - df["low"],
                np.maximum((df["high"] - df["prev_close"]).abs(), (df["low"] - df["prev_close"]).abs()),
            )
            df["vwtr"] = df["tr"] * df["vol_ratio"]
            df["vwatr"] = df["vwtr"].ewm(span=14, adjust=False).mean()

            # Expansion Bands
            df["u_exp"] = df["upper_band"] + self.k * df["vwatr"]
            df["l_exp"] = df["lower_band"] - self.k * df["vwatr"]

            # Trend Filter (EMA 20 vs EMA 50)
            df["ema_fast"] = df["close"].ewm(span=20, adjust=False).mean()
            df["ema_slow"] = df["close"].ewm(span=50, adjust=False).mean()

            # Extract latest values
            latest = df.iloc[-1]
            close = latest["close"]
            u_exp = latest["u_exp"]
            l_exp = latest["l_exp"]
            vol_ratio = latest["vol_ratio"]
            ema_fast = latest["ema_fast"]
            ema_slow = latest["ema_slow"]

            if pd.isna(u_exp) or pd.isna(l_exp) or pd.isna(vol_ratio):
                return EdgeSignal(
                    strategy_id=self.strategy_id,
                    symbol=symbol,
                    direction=None,
                    valid=False,
                    confidence=0.0,
                    rationale="NaN values in calculated indicators.",
                    tags=["nan_values"],
                )

            direction = None
            confidence = 0.0
            rationale = ""
            tags = ["donchian_expansion"]

            # Signal Logic
            is_bullish_breakout = (close > u_exp) and (vol_ratio > self.vol_threshold) and (ema_fast > ema_slow)
            is_bearish_breakout = (close < l_exp) and (vol_ratio > self.vol_threshold) and (ema_fast < ema_slow)

            if is_bullish_breakout:
                direction = "buy"
                confidence = float(np.clip(0.5 + (vol_ratio - self.vol_threshold) * 0.25, 0.5, 0.95))
                rationale = (
                    f"Bullish dynamic Donchian expansion breakout. Close ({close:.5f}) > Upper Exp Band ({u_exp:.5f}) "
                    f"with Volume Ratio ({vol_ratio:.2f}x) and supportive EMA trend."
                )
                tags.extend(["bullish_breakout", "volume_surge"])
            elif is_bearish_breakout:
                direction = "sell"
                confidence = float(np.clip(0.5 + (vol_ratio - self.vol_threshold) * 0.25, 0.5, 0.95))
                rationale = (
                    f"Bearish dynamic Donchian expansion breakout. Close ({close:.5f}) < Lower Exp Band ({l_exp:.5f}) "
                    f"with Volume Ratio ({vol_ratio:.2f}x) and supportive EMA trend."
                )
                tags.extend(["bearish_breakout", "volume_surge"])
            else:
                direction = None
                confidence = 0.0
                rationale = (
                    f"No breakout detected. Close ({close:.5f}) is within dynamic Donchian expansion bands "
                    f"[{l_exp:.5f}, {u_exp:.5f}] with Volume Ratio {vol_ratio:.2f}x."
                )
                tags.append("no_signal")

            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=direction,
                valid=bool(direction is not None and confidence >= 0.50),
                confidence=confidence,
                rationale=rationale,
                tags=tags,
            )
        except Exception as calc_err:
            logging.warning(f"[{self.strategy_id}] Calculation error on {symbol}: {calc_err}")
            return EdgeSignal(
                strategy_id=self.strategy_id,
                symbol=symbol,
                direction=None,
                valid=False,
                confidence=0.0,
                rationale=f"Calculation error: {calc_err}",
                tags=["error"],
            )
