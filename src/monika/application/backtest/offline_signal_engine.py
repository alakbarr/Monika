from __future__ import annotations

import logging
from typing import Any, Dict, Union

import pandas as pd
import polars as pl

from monika.core.dataframe.polars_bridge import is_polars, to_pandas, to_polars
from monika.domain.indicators.polars_indicators import (
    compute_atr_polars,
    compute_ema_polars,
    compute_rsi_polars,
)

logger = logging.getLogger(__name__)


class OfflineSignalEngine:
    """
    Vectorized offline signal engine delegating 100% of indicator math
    to the canonical Polars/Rust SSOT indicators (`polars_indicators.py`).
    """

    def __init__(self, settings: Dict[str, Any]):
        self.settings = settings

    def _normalize_df(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        col_map = {}
        for c in df.columns:
            c_lower = str(c).lower()
            if c_lower == "open":
                col_map[c] = "Open"
            elif c_lower == "high":
                col_map[c] = "High"
            elif c_lower == "low":
                col_map[c] = "Low"
            elif c_lower == "close":
                col_map[c] = "Close"
            elif c_lower == "volume":
                col_map[c] = "Volume"
        if col_map:
            df = df.rename(columns=col_map)
        return df

    def _calculate_atr(self, df: pd.DataFrame, period: int = 14) -> pd.Series:
        norm = self._normalize_df(df)
        pl_df = pl.DataFrame(
            {
                "high": norm["High"].to_numpy(dtype=float),
                "low": norm["Low"].to_numpy(dtype=float),
                "close": norm["Close"].to_numpy(dtype=float),
            }
        )
        return pd.Series(compute_atr_polars(pl_df, period=period).to_numpy(), index=df.index, dtype=float)

    def _calculate_ema(self, df: pd.DataFrame, period: int) -> pd.Series:
        norm = self._normalize_df(df)
        s_pl = pl.Series("close", norm["Close"].to_numpy(dtype=float))
        return pd.Series(compute_ema_polars(s_pl, period=period).to_numpy(), index=df.index, dtype=float)

    def _calculate_rsi(self, df: pd.DataFrame, period: int = 14) -> pd.Series:
        norm = self._normalize_df(df)
        s_pl = pl.Series("close", norm["Close"].to_numpy(dtype=float))
        return pd.Series(compute_rsi_polars(s_pl, period=period).to_numpy(), index=df.index, dtype=float)

    def generate_signals(self, df: Union[pd.DataFrame, pl.DataFrame]) -> Union[pd.DataFrame, pl.DataFrame]:
        """
        Generates buy/sell signals based on canonical SSOT technical confluence.
        Applies a strict 1-bar shift to prevent look-ahead bias on execution.
        """
        input_is_polars = is_polars(df)
        pdf: pd.DataFrame = to_pandas(df) if isinstance(df, pl.DataFrame) else df

        if pdf.empty or len(pdf) < 200:
            logger.warning("DataFrame is too small for accurate signal generation")
            df_out = pdf.copy()
            df_out["Signal"] = 0
            df_out["ConfluenceScore"] = 0
            return to_polars(df_out) if input_is_polars else df_out

        df = self._normalize_df(pdf)

        df["ATR"] = self._calculate_atr(df, period=14)
        df["EMA_50"] = self._calculate_ema(df, 50)
        df["EMA_200"] = self._calculate_ema(df, 200)
        df["RSI"] = self._calculate_rsi(df, period=14)

        trend_up = df["EMA_50"] > df["EMA_200"]
        trend_down = df["EMA_50"] < df["EMA_200"]

        buy_cond = trend_up & (df["RSI"] < 40)
        sell_cond = trend_down & (df["RSI"] > 60)

        raw_signal = pd.Series(0, index=df.index, dtype=int)
        raw_signal.loc[buy_cond] = 1
        raw_signal.loc[sell_cond] = -1

        raw_confluence = pd.Series(0, index=df.index, dtype=int)
        raw_confluence.loc[buy_cond] = 5
        raw_confluence.loc[sell_cond] = 5

        min_bars_gap = self.settings.get("backtest", {}).get("min_bars_between_signals", 10)
        clean_signal = pd.Series(0, index=df.index, dtype=int)
        clean_confluence = pd.Series(0, index=df.index, dtype=int)
        cooldown = 0
        for i in range(len(raw_signal)):
            if cooldown > 0:
                cooldown -= 1
                continue
            sig_val = int(raw_signal.iloc[i])
            if sig_val != 0:
                clean_signal.iloc[i] = sig_val
                clean_confluence.iloc[i] = int(raw_confluence.iloc[i])
                cooldown = min_bars_gap

        # Shift signals by 1 bar: signal on close of bar t is actionable at bar t+1 (zero look-ahead)
        df["Signal"] = clean_signal.shift(1).fillna(0).astype(int)
        df["ConfluenceScore"] = clean_confluence.shift(1).fillna(0).astype(int)

        if input_is_polars:
            return to_polars(df)
        return df

    def generate_signals_polars(self, df: Union[pd.DataFrame, pl.DataFrame]) -> pl.DataFrame:
        """Dedicated Polars entrypoint guaranteed to return a Polars DataFrame."""
        res = self.generate_signals(df)
        return to_polars(res)

    def calculate_stops_and_targets(self, df: pd.DataFrame, risk_reward_ratio: float = 2.0) -> pd.DataFrame:
        """
        Calculates Stop Loss and Take Profit levels using bar Open and prior-bar ATR (shifted by 1).
        """
        df = self._normalize_df(df).copy()
        if "Open" not in df.columns:
            raise ValueError("DataFrame must contain 'Open' column for zero-lookahead point-in-time execution")
        exec_price = df["Open"]

        if "ATR" in df.columns:
            atr_series = df["ATR"].shift(1)
        else:
            atr_series = exec_price * 0.005

        buy_mask = df["Signal"] == 1
        df.loc[buy_mask, "StopLoss"] = exec_price[buy_mask] - (atr_series[buy_mask] * 1.5)
        df.loc[buy_mask, "TakeProfit"] = exec_price[buy_mask] + (atr_series[buy_mask] * 1.5 * risk_reward_ratio)

        sell_mask = df["Signal"] == -1
        df.loc[sell_mask, "StopLoss"] = exec_price[sell_mask] + (atr_series[sell_mask] * 1.5)
        df.loc[sell_mask, "TakeProfit"] = exec_price[sell_mask] - (atr_series[sell_mask] * 1.5 * risk_reward_ratio)

        hold_mask = df["Signal"] == 0
        df.loc[hold_mask, "StopLoss"] = 0.0
        df.loc[hold_mask, "TakeProfit"] = 0.0

        return df
