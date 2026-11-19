# ==============================================================================
# File: indicators/order_flow.py
# ==============================================================================

"""
Dual-Mode Order Flow & Liquidity Engine.
- Primary: Real Level 2 Market Depth (DOM) via mt5.market_book_add / mt5.market_book_get
  (Order Book Imbalance OBI, Top-of-Book Depth).
- Seamless Fallback: Lee-Ready Tick Rule CVD (Cumulative Volume Delta) &
  Institutional Absorption Divergence detection when DOM is unsupported by the broker.
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import numpy as np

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
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "mode": self.mode,
            "order_book_imbalance": round(self.order_book_imbalance, 4),
            "cvd_session_delta": round(self.cvd_session_delta, 2),
            "cvd_divergence": self.cvd_divergence,
            "top_of_book_depth": self.top_of_book_depth,
            "vpin": round(self.vpin, 4) if self.vpin is not None else None,
            "timestamp": self.timestamp.isoformat() if hasattr(self.timestamp, "isoformat") else str(self.timestamp),
        }


class OrderFlowEngine:
    """
    Mesin Order Flow & Likuiditas Dual-Mode.
    Mendeteksi ketersediaan DOM L2 MT5, atau beralih mulus ke Lee-Ready CVD.
    """

    def __init__(self, mt5_client=None, settings: Optional[dict] = None):
        self.mt5_client = mt5_client
        self.settings = settings or {}
        self._dom_supported_symbols: Dict[str, bool] = {}

    async def _check_and_subscribe_dom(self, symbol: str) -> bool:
        """Cek apakah broker mendukung DOM Level 2 untuk simbol ini."""
        if symbol in self._dom_supported_symbols:
            return self._dom_supported_symbols[symbol]
        if self.mt5_client is None:
            self._dom_supported_symbols[symbol] = False
            return False
        try:
            supported = await self.mt5_client.market_book_add(symbol)
            self._dom_supported_symbols[symbol] = bool(supported)
            return self._dom_supported_symbols[symbol]
        except Exception as e:
            logger.debug(f"DOM check error for {symbol}: {e}")
            self._dom_supported_symbols[symbol] = False
            return False

    async def _compute_dom_l2_snapshot(self, symbol: str) -> OrderFlowSnapshot:
        """Hitung Order Book Imbalance (OBI) dan kedalaman likuiditas dari DOM L2 riil."""
        if not self.mt5_client:
            return OrderFlowSnapshot(
                symbol=symbol,
                mode="REAL_DOM_L2",
                order_book_imbalance=0.0,
                cvd_session_delta=0.0,
                cvd_divergence="NONE",
                top_of_book_depth={"bid_depth": 0.0, "ask_depth": 0.0, "spread": 0.0},
            )

        try:
            books = await self.mt5_client.market_book_get(symbol)
            if books:

                def _val(item: Any, key: str, default: Any = 0.0) -> Any:
                    if isinstance(item, dict):
                        return item.get(key, default)
                    return getattr(item, key, default)

                # MT5 BookInfo: type (1=SELL, 2=BUY), price, volume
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
                )
        except Exception as e:
            logger.debug(f"DOM computation error for {symbol}: {e}")

        return OrderFlowSnapshot(
            symbol=symbol,
            mode="REAL_DOM_L2",
            order_book_imbalance=0.0,
            cvd_session_delta=0.0,
            cvd_divergence="NONE",
            top_of_book_depth={"bid_depth": 0.0, "ask_depth": 0.0, "spread": 0.0},
        )

    async def _compute_tick_rule_cvd_snapshot(
        self,
        session: Optional[Any] = None,
        symbol: str = "",
        lookback: int = 200,
        df: Any = None,
        timeframe: str = "H1",
    ) -> OrderFlowSnapshot:
        """
        Kalkulasi Cumulative Volume Delta (CVD) berbasis Lee-Ready Tick Rule & deteksi absorpsi.
        Mendukung komputasi langsung dari DataFrame in-memory jika tersedia, atau query database PriceOHLCV.
        """
        prices: List[float] = []
        volumes: List[float] = []

        if df is not None and len(df) >= 2 and "close" in df:
            try:
                sub_df = df.tail(lookback)
                prices = [float(x) for x in sub_df["close"].values]
                if "volume" in sub_df:
                    volumes = [float(v or 1.0) for v in sub_df["volume"].values]
                else:
                    volumes = [1.0] * len(prices)
            except Exception as df_err:
                logger.debug(f"Error parsing in-memory df for CVD: {df_err}")

        if len(prices) < 2:
            return OrderFlowSnapshot(
                symbol=symbol,
                mode="SYNTHETIC_TICK_RULE",
                order_book_imbalance=0.0,
                cvd_session_delta=0.0,
                cvd_divergence="NONE",
                top_of_book_depth={"bid_depth": 0.0, "ask_depth": 0.0, "spread": 0.0},
                vpin=None,
            )

        if len(volumes) < len(prices):
            volumes = list(volumes) + [1.0] * (len(prices) - len(volumes))
        elif len(volumes) > len(prices):
            volumes = list(volumes[: len(prices)])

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

        # Evaluasi divergensi (penyerapan institusi) berbasis delta lokal
        divergence = "NONE"
        if len(prices) >= 4:
            k = min(len(prices), 15)
            delta_p = prices[-1] - prices[-k]
            delta_cvd = cvd_series[-1] - cvd_series[-k]
            if delta_p > 0 and delta_cvd < 0:
                divergence = "BEARISH_ABSORPTION"
            elif delta_p < 0 and delta_cvd > 0:
                divergence = "BULLISH_ABSORPTION"

        tot_vol = sum(volumes) if volumes else 1.0
        synthetic_obi = (cvd / tot_vol) if tot_vol > 0 else 0.0
        synthetic_obi = max(-1.0, min(1.0, synthetic_obi))

        # Calculate VPIN if asset is BTCUSD or XAUUSD
        vpin_val: Optional[float] = None
        if any(sym_tag in symbol.upper() for sym_tag in ("BTC", "XAU")) and len(prices) >= 20:
            try:
                import math
                import pandas as pd

                from monika.domain.indicators.microstructure import compute_vpin

                t_df = pd.DataFrame({"price": prices, "volume": volumes})
                tot_v = float(np.sum(volumes))
                if tot_v > 0.0 and math.isfinite(tot_v):
                    bucket_vol = tot_v / 50.0
                    raw_vpin = compute_vpin(t_df, bucket_volume=bucket_vol)
                    if math.isfinite(raw_vpin):
                        vpin_val = round(raw_vpin, 4)
            except (ImportError, ValueError, TypeError) as vpin_err:
                logger.debug(f"VPIN computation failed for {symbol}: {vpin_err}")

        return OrderFlowSnapshot(
            symbol=symbol,
            mode="SYNTHETIC_TICK_RULE",
            order_book_imbalance=synthetic_obi,
            cvd_session_delta=round(cvd, 2),
            cvd_divergence=divergence,
            top_of_book_depth={"bid_depth": max(0.0, cvd), "ask_depth": max(0.0, -cvd), "spread": 0.0},
            vpin=vpin_val,
        )

    async def analyze_order_flow(
        self,
        session: Optional[Any] = None,
        symbol: str = "",
        lookback: int = 200,
        df: Any = None,
        timeframe: str = "H1",
    ) -> OrderFlowSnapshot:
        """Entry point utama: coba DOM L2 jika broker mendukung, atau beralih ke Lee-Ready CVD."""
        is_dom_avail = await self._check_and_subscribe_dom(symbol)
        if is_dom_avail:
            return await self._compute_dom_l2_snapshot(symbol)
        return await self._compute_tick_rule_cvd_snapshot(session, symbol, lookback, df=df, timeframe=timeframe)


async def fetch_latest_order_flow(session: Any = None, symbol: str = "") -> OrderFlowSnapshot:
    """
    Ambil snapshot order flow terbaru.
    Pure domain stub; for DB-cached retrieval from TechnicalIndicator table,
    use monika.application.services.order_flow_service.fetch_latest_order_flow.
    """
    engine = OrderFlowEngine()
    return await engine.analyze_order_flow(session, symbol)
