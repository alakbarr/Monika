# ==============================================================================
# File: domain/indicators/order_flow.py
# ==============================================================================

"""
Pure Domain Order Flow & Liquidity Quantitative Engine.

Computes Order Book Imbalance (OBI) from raw L2 depth structures or falls back
to Lee-Ready Tick Rule CVD & VPIN without broker socket I/O or silent volume
fabrication (zero volume fails closed).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from monika.domain.indicators.microstructure import compute_vpin

logger = logging.getLogger("TradingAgent.OrderFlow")


@dataclass
class OrderFlowSnapshot:
    """Snapshot data representing order flow and liquidity metrics for a symbol."""

    symbol: str
    mode: str  # "REAL_DOM_L2" | "SYNTHETIC_TICK_RULE"
    order_book_imbalance: float  # [-1.0, 1.0]. Positive = Bid Dominant, Negative = Ask Dominant
    cvd_session_delta: float  # Cumulative session volume delta
    cvd_divergence: str  # "BEARISH_ABSORPTION" | "BULLISH_ABSORPTION" | "NONE"
    top_of_book_depth: Dict[str, Any] = field(default_factory=dict)
    vpin: Optional[float] = None
    timestamp: Optional[datetime] = None

    def to_dict(self) -> Dict[str, Any]:
        ts_val = (
            self.timestamp.isoformat()
            if self.timestamp is not None and hasattr(self.timestamp, "isoformat")
            else (str(self.timestamp) if self.timestamp is not None else None)
        )
        return {
            "symbol": self.symbol,
            "mode": self.mode,
            "order_book_imbalance": round(self.order_book_imbalance, 4),
            "cvd_session_delta": round(self.cvd_session_delta, 2),
            "cvd_divergence": self.cvd_divergence,
            "top_of_book_depth": self.top_of_book_depth,
            "vpin": round(self.vpin, 4) if (self.vpin is not None and math.isfinite(self.vpin)) else None,
            "timestamp": ts_val,
        }


class OrderFlowEngine:
    """Pure quantitative computation for L2 DOM imbalance and Lee-Ready Tick Rule CVD."""

    @staticmethod
    def compute_dom_l2_snapshot(
        symbol: str,
        books: Sequence[Any],
        as_of: Optional[datetime] = None,
    ) -> OrderFlowSnapshot:
        """Compute pure mathematical Order Book Imbalance from broker L2 book rows."""
        if not books:
            return OrderFlowSnapshot(
                symbol=symbol,
                mode="REAL_DOM_L2",
                order_book_imbalance=0.0,
                cvd_session_delta=0.0,
                cvd_divergence="NONE",
                top_of_book_depth={"bid_depth": 0.0, "ask_depth": 0.0, "spread": 0.0},
                timestamp=as_of,
            )

        def _val(item: Any, key: str, default: Any = 0.0) -> Any:
            return item.get(key, default) if isinstance(item, dict) else getattr(item, key, default)

        # MT5 BookInfo convention: type 1 = SELL/Ask, 2 = BUY/Bid
        bids = [b for b in books if _val(b, "type", 0) in (2,)]
        asks = [b for b in books if _val(b, "type", 0) in (1,)]

        bid_vol = sum(float(_val(b, "volume", _val(b, "volume_dbl", 0.0)) or 0.0) for b in bids)
        ask_vol = sum(float(_val(b, "volume", _val(b, "volume_dbl", 0.0)) or 0.0) for b in asks)
        tot = bid_vol + ask_vol
        obi = (bid_vol - ask_vol) / tot if tot > 0 else 0.0

        top_bid = max([float(_val(b, "price", 0.0)) for b in bids], default=0.0)
        top_ask = min([float(_val(b, "price", 0.0)) for b in asks], default=0.0)
        spread = round(top_ask - top_bid, 5) if top_ask > top_bid else 0.0

        return OrderFlowSnapshot(
            symbol=symbol,
            mode="REAL_DOM_L2",
            order_book_imbalance=obi,
            cvd_session_delta=round(bid_vol - ask_vol, 2),
            cvd_divergence="NONE",
            top_of_book_depth={"bid_depth": bid_vol, "ask_depth": ask_vol, "spread": spread},
            timestamp=as_of,
        )

    @staticmethod
    def compute_tick_rule_cvd(
        symbol: str,
        df: Any = None,
        lookback: int = 200,
        as_of: Optional[datetime] = None,
    ) -> OrderFlowSnapshot:
        """Compute Lee-Ready Tick Rule CVD and VPIN directly from in-memory OHLCV data (fail closed on zero/missing volume)."""
        prices: List[float] = []
        volumes: List[float] = []

        if df is not None and len(df) >= 2 and "close" in df:
            try:
                sub_df = df.tail(lookback)
                prices = [float(x) for x in sub_df["close"].values]
                if "volume" in sub_df:
                    volumes = [
                        float(v) if (v is not None and math.isfinite(float(v)) and float(v) > 0.0) else 0.0
                        for v in sub_df["volume"].values
                    ]
                else:
                    volumes = [0.0] * len(prices)
            except Exception as df_err:
                logger.debug("Error parsing in-memory df for CVD: %s", df_err)

        tot_vol = float(sum(volumes)) if volumes else 0.0
        eff_ts = as_of
        if eff_ts is None and df is not None and len(df) > 0:
            try:
                if "timestamp" in df:
                    raw_t = df["timestamp"].iloc[-1]
                    eff_ts = raw_t.to_pydatetime() if hasattr(raw_t, "to_pydatetime") else raw_t
                elif "time" in df:
                    raw_t = df["time"].iloc[-1]
                    eff_ts = raw_t.to_pydatetime() if hasattr(raw_t, "to_pydatetime") else raw_t
                elif isinstance(getattr(df, "index", None), pd.DatetimeIndex):
                    eff_ts = df.index[-1].to_pydatetime()
            except Exception:
                eff_ts = None
        if len(prices) < 2 or tot_vol <= 0.0:
            return OrderFlowSnapshot(
                symbol=symbol,
                mode="SYNTHETIC_TICK_RULE",
                order_book_imbalance=0.0,
                cvd_session_delta=0.0,
                cvd_divergence="NONE",
                top_of_book_depth={"bid_depth": 0.0, "ask_depth": 0.0, "spread": 0.0},
                vpin=None,
                timestamp=eff_ts,
            )

        prices_arr = np.asarray(prices, dtype=np.float64)
        volumes_arr = np.asarray(volumes, dtype=np.float64)

        from monika.core.native.rust_bridge import tick_rule_cvd_f64

        fast_cvd = tick_rule_cvd_f64(prices_arr, volumes_arr)
        if fast_cvd is not None:
            cvd_series = fast_cvd.tolist()
        else:
            diffs = np.diff(prices_arr, prepend=prices_arr[0])
            raw_dirs = np.where(diffs > 0.0, 1.0, np.where(diffs < 0.0, -1.0, 0.0))
            raw_dirs[0] = 1.0
            nonzero_mask = raw_dirs != 0.0
            idx = np.where(nonzero_mask, np.arange(len(prices_arr)), 0)
            np.maximum.accumulate(idx, out=idx)
            dirs = raw_dirs[idx]
            cvd_series = np.cumsum(dirs * volumes_arr).tolist()

        cvd = float(cvd_series[-1]) if cvd_series else 0.0

        divergence = "NONE"
        if len(prices) >= 4:
            k = min(len(prices), 15)
            delta_p = prices[-1] - prices[-k]
            delta_cvd = cvd_series[-1] - cvd_series[-k]
            if delta_p > 0 and delta_cvd < 0:
                divergence = "BEARISH_ABSORPTION"
            elif delta_p < 0 and delta_cvd > 0:
                divergence = "BULLISH_ABSORPTION"

        synthetic_obi = max(-1.0, min(1.0, cvd / tot_vol)) if tot_vol > 0.0 else 0.0

        vpin_val: Optional[float] = None
        if any(tag in symbol.upper() for tag in ("BTC", "XAU")) and len(prices) >= 20:
            try:
                t_df = pd.DataFrame({"price": prices, "volume": volumes})
                bucket_vol = tot_vol / 50.0
                raw_vpin = compute_vpin(t_df, bucket_volume=bucket_vol)
                if math.isfinite(raw_vpin):
                    vpin_val = round(raw_vpin, 4)
            except (ImportError, ValueError, TypeError) as vpin_err:
                logger.debug("VPIN computation failed for %s: %s", symbol, vpin_err)

        return OrderFlowSnapshot(
            symbol=symbol,
            mode="SYNTHETIC_TICK_RULE",
            order_book_imbalance=synthetic_obi,
            cvd_session_delta=round(cvd, 2),
            cvd_divergence=divergence,
            top_of_book_depth={"bid_depth": max(0.0, cvd), "ask_depth": max(0.0, -cvd), "spread": 0.0},
            vpin=vpin_val,
            timestamp=eff_ts,
        )


def compute_symbol_microstructure(
    symbol: str,
    trades_df: Optional[pd.DataFrame] = None,
    ohlcv_df: Optional[pd.DataFrame] = None,
) -> Dict[str, float]:
    """Delegate asset-class microstructure metrics (VPIN, Kyle's Lambda, Amihud, Roll Spread) to canonical engine."""
    from monika.domain.indicators.microstructure import get_microstructure_metrics

    return get_microstructure_metrics(symbol=symbol, trades_df=trades_df, ohlcv_df=ohlcv_df)
