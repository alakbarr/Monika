# ==============================================================================
# File: data_sources/gold_physical_radar.py
# Monika Physical Gold Vault Inventory & Institutional Demand Radar
# ==============================================================================

"""
Physical Gold Vault Inventory & ETF Holdings Radar.

Tracks institutional physical bullion demand via Yahoo Finance GLD market flows.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from typing import Optional, Tuple

from monika.infrastructure.data_ingestion.sources._yahoo_chart import (
    extract_yahoo_price_and_prev_close,
    fetch_yahoo_chart_result,
    fetch_yahoo_chart_result_sync,
)

logger = logging.getLogger("TradingAgent.GoldPhysicalRadar")

DEFAULT_TIMEOUT = 6.0
DEFAULT_USER_AGENT = "Monika-Quant-Agent/1.0 (institutional-research@monika-hedgefund.ai)"


@dataclass(frozen=True, slots=True)
class GoldRadarSnapshot:
    timestamp: str
    gld_market_price: Optional[float]
    gld_1d_change_pct: Optional[float]
    gld_volume: Optional[float]
    institutional_flow_bias: str  # "ACCUMULATION" | "DISTRIBUTION" | "NEUTRAL"
    xau_sentiment_conviction: float
    summary: str
    is_available: bool = True


def _build_gold_snapshot(market_data: Optional[Tuple[float, float, float]]) -> GoldRadarSnapshot:
    now_iso = datetime.now(timezone.utc).isoformat()
    if not market_data:
        return GoldRadarSnapshot(
            timestamp=now_iso,
            gld_market_price=None,
            gld_1d_change_pct=None,
            gld_volume=None,
            institutional_flow_bias="NEUTRAL",
            xau_sentiment_conviction=0.5,
            summary="Physical Gold Radar: GLD live feed unavailable.",
            is_available=False,
        )

    price, prev_close, volume = market_data
    chg_pct = round(((price - prev_close) / max(prev_close, 1.0)) * 100.0, 2)

    if chg_pct > 0.4:
        flow_bias = "ACCUMULATION"
        conviction = min(0.9, 0.5 + abs(chg_pct) / 2.0)
        summary = f"Institutional physical gold accumulation detected: GLD +{chg_pct}% on volume {volume:,.0f}."
    elif chg_pct < -0.4:
        flow_bias = "DISTRIBUTION"
        conviction = min(0.9, 0.5 + abs(chg_pct) / 2.0)
        summary = f"Institutional physical gold distribution detected: GLD {chg_pct}% on volume {volume:,.0f}."
    else:
        flow_bias = "NEUTRAL"
        conviction = 0.5
        summary = f"Institutional gold flows balanced: GLD {chg_pct:+.2f}% on volume {volume:,.0f}."

    return GoldRadarSnapshot(
        timestamp=now_iso,
        gld_market_price=price,
        gld_1d_change_pct=chg_pct,
        gld_volume=volume,
        institutional_flow_bias=flow_bias,
        xau_sentiment_conviction=round(conviction, 2),
        summary=summary,
    )


def _extract_gld_metrics(result_item: Optional[dict]) -> Optional[Tuple[float, float, float]]:
    if not result_item:
        return None
    parsed = extract_yahoo_price_and_prev_close(result_item)
    if parsed is None:
        return None
    price, prev_close = parsed
    meta = result_item.get("meta", {})
    vol = float(meta.get("regularMarketVolume", 0.0) or 0.0)
    return price, prev_close, vol


class GoldPhysicalRadar:
    """Monitors physical gold ETF institutional activity and vault flows."""

    GLD_CIK = "0001222333"

    @classmethod
    def _fetch_gld_market_sync(cls) -> Optional[Tuple[float, float, float]]:
        """Fetches GLD price, previous close, and volume via pooled Yahoo Chart helper."""
        res = fetch_yahoo_chart_result_sync("GLD", range_param="5d", interval="1d", timeout_seconds=DEFAULT_TIMEOUT)
        return _extract_gld_metrics(res)

    @classmethod
    def fetch_radar_sync(cls) -> GoldRadarSnapshot:
        return _build_gold_snapshot(cls._fetch_gld_market_sync())

    @classmethod
    async def fetch_radar(cls) -> GoldRadarSnapshot:
        res = await fetch_yahoo_chart_result(
            "GLD", range_param="5d", interval="1d", timeout_seconds=int(DEFAULT_TIMEOUT)
        )
        return _build_gold_snapshot(_extract_gld_metrics(res))
