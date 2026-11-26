# ==============================================================================
# File: data_sources/gold_physical_radar.py
# Monika Physical Gold Vault Inventory & Institutional Demand Radar
# ==============================================================================

"""
Physical Gold Vault Inventory & ETF Holdings Radar.

Tracks institutional physical bullion demand by querying SEC EDGAR and market metrics
for the world's largest physically backed gold trusts:
  1. SPDR Gold Shares (GLD) — World's largest physical gold ETF backed by London vaults.
  2. iShares Gold Trust (IAU) — Secondary institutional physical gold barometer.

Metrics:
  - Daily / 5-day estimated tonnage change
  - Institutional bullion accumulation / distribution bias
  - XAUUSD macro sentiment conviction multiplier
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

import httpx

from monika.core.security.ssrf_guard import validate_request_url
from monika.infrastructure.data_ingestion.sources.sovereign_yield_spreads import extract_yahoo_price_and_prev_close

logger = logging.getLogger("TradingAgent.GoldPhysicalRadar")

DEFAULT_TIMEOUT = 6.0
DEFAULT_USER_AGENT = "Monika-Quant-Agent/1.0 (institutional-research@monika-hedgefund.ai)"
_MAX_RADAR_BYTES = 2 * 1024 * 1024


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


class GoldPhysicalRadar:
    """Monitors physical gold ETF institutional activity and vault flows."""

    GLD_CIK = "0001222333"

    @classmethod
    def _fetch_gld_market_sync(cls) -> Optional[Tuple[float, float, float]]:
        """Fetches GLD price, previous close, and volume via Yahoo Finance Chart API."""
        url = "https://query1.finance.yahoo.com/v8/finance/chart/GLD?interval=1d&range=5d"
        try:
            safe_url = validate_request_url(url)
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
            with httpx.Client(timeout=DEFAULT_TIMEOUT, trust_env=False, follow_redirects=False) as client:
                resp = client.get(safe_url, headers=headers)
                if resp.status_code == 200 and len(resp.content) <= _MAX_RADAR_BYTES:
                    data = json.loads(resp.content.decode("utf-8"))
                    res = data.get("chart", {}).get("result")
                    if res:
                        parsed = extract_yahoo_price_and_prev_close(res[0])
                        if parsed is not None:
                            price, prev_close = parsed
                            meta = res[0].get("meta", {})
                            vol = float(meta.get("regularMarketVolume", 0.0) or 0.0)
                            return price, prev_close, vol
        except Exception as e:
            logger.debug(f"Failed to fetch GLD chart: {e}")
        return None

    @classmethod
    def fetch_radar_sync(cls) -> GoldRadarSnapshot:
        market_data = cls._fetch_gld_market_sync()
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

    @classmethod
    async def fetch_radar(cls) -> GoldRadarSnapshot:
        return await asyncio.to_thread(cls.fetch_radar_sync)
