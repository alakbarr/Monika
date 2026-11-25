# ==============================================================================
# File: data_sources/sovereign_yield_spreads.py
# Monika Sovereign Bond Yield Spread & Macro Carry Engine
# ==============================================================================

"""
Sovereign 10-Year Government Bond Yield Spread Engine.

Extracts real-time and historical 10-year sovereign bond yields via Yahoo Finance
chart API with fail-closed fallback to verified database BondYieldData:
  - US 10Y vs Germany 10Y Bund (DE10Y)   -> EURUSD Fundamental Carry Driver
  - US 10Y vs UK 10Y Gilt (UK10Y)       -> GBPUSD Fundamental Carry Driver
  - US 10Y vs Japan 10Y JGB (JP10Y)      -> USDJPY Fundamental Carry Driver
  - US 10Y vs Australia 10Y (AU10Y)      -> AUDUSD Fundamental Carry Driver
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

import httpx

from monika.core.primitives import clock
from monika.core.security.ssrf_guard import validate_request_url
from monika.infrastructure.llm.rate_limiting.http_retry import fetch_with_retry

logger = logging.getLogger("TradingAgent.SovereignYieldSpreads")

DEFAULT_TIMEOUT: int = 6
DEFAULT_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
_MAX_CHART_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class YieldSpreadData:
    symbol_pair: str
    us_yield: float
    foreign_yield: float
    spread_bps: float
    spread_1d_change_bps: float
    macro_direction_bias: str  # "BULLISH_USD" | "BEARISH_USD" | "NEUTRAL"
    fundamental_signal: str  # e.g. "EURUSD_BEARISH" or "USDJPY_BULLISH"
    conviction: float  # 0.0 to 1.0


def _finite_pos_float(val: object) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(str(val))
    except ValueError, TypeError:
        return None
    return f if (math.isfinite(f) and f > 0.0) else None


def extract_yahoo_price_and_prev_close(result_item: dict[str, Any]) -> Optional[Tuple[float, float]]:
    """Extract (current_price, true_1d_prev_close) from a Yahoo Finance v8 chart result item."""
    meta = result_item.get("meta")
    if not isinstance(meta, dict):
        return None
    curr_price = _finite_pos_float(meta.get("regularMarketPrice"))
    if curr_price is None:
        return None
    prev_close = _finite_pos_float(meta.get("previousClose"))
    if prev_close is None:
        indicators = result_item.get("indicators")
        quotes = indicators.get("quote") if isinstance(indicators, dict) else None
        raw_closes = (
            quotes[0].get("close") if (isinstance(quotes, list) and quotes and isinstance(quotes[0], dict)) else None
        )
        if isinstance(raw_closes, list):
            valid_closes = [c for raw in raw_closes if (c := _finite_pos_float(raw)) is not None]
            if len(valid_closes) >= 2:
                prev_close = valid_closes[-2]
    if prev_close is None:
        prev_close = _finite_pos_float(meta.get("chartPreviousClose")) or curr_price
    return curr_price, prev_close


class SovereignYieldSpreads:
    """Calculates macro sovereign bond yield differentials for FX pairs."""

    YIELD_TICKERS = {
        "US_10Y": "^TNX",
    }

    @classmethod
    def _fetch_yahoo_chart_sync(cls, ticker: str) -> Optional[Tuple[float, float]]:
        """Returns (current_yield, previous_close_yield) via bounded SSRF-safe httpx."""
        encoded_ticker = urllib.parse.quote(ticker)
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded_ticker}?interval=1d&range=5d"
        try:
            safe_url = validate_request_url(url)
            with httpx.Client(timeout=float(DEFAULT_TIMEOUT), trust_env=False, follow_redirects=False) as client:
                resp = client.get(safe_url, headers={"User-Agent": DEFAULT_USER_AGENT})
                if resp.status_code == 200 and len(resp.content) <= _MAX_CHART_BYTES:
                    payload = json.loads(resp.content.decode("utf-8"))
                    result = payload.get("chart", {}).get("result")
                    if result:
                        return extract_yahoo_price_and_prev_close(result[0])
        except Exception as e:
            logger.debug(f"Failed fetching yield for {ticker}: {e}")
        return None

    @classmethod
    async def _fetch_yahoo_chart_async(cls, ticker: str) -> Optional[Tuple[float, float]]:
        """Returns (current_yield, previous_close_yield) via Yahoo Finance Chart API using fetch_with_retry."""
        try:
            encoded_ticker = urllib.parse.quote(ticker)
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{encoded_ticker}?interval=1d&range=5d"
            payload = await fetch_with_retry(
                url,
                headers={"User-Agent": DEFAULT_USER_AGENT},
                response_type="json",
                timeout=DEFAULT_TIMEOUT,
            )
            if isinstance(payload, dict):
                result = payload.get("chart", {}).get("result")
                if result and isinstance(result, list) and len(result) > 0:
                    return extract_yahoo_price_and_prev_close(result[0])
        except Exception as e:
            logger.debug(f"Failed fetching async yield for {ticker}: {e}")
        return None

    @classmethod
    async def _fetch_db_fallback(
        cls, country_tenor: str, session: Optional[Any] = None, as_of: Optional[datetime] = None
    ) -> Optional[Tuple[float, float]]:
        """Fetch latest (current_yield, previous_close_yield) from BondYieldData in database."""
        try:
            from sqlalchemy import select

            from monika.infrastructure.database.db import get_session
            from monika.infrastructure.database.domain_models.market import BondYieldData, TreasuryYield

            alias_map = {
                "GERMANY_10Y": ["DE_10Y", "GERMANY_10Y"],
                "JAPAN_10Y": ["JP_10Y", "JAPAN_10Y"],
                "UK_10Y": ["UK_10Y", "GB_10Y", "GB10Y"],
                "AUSTRALIA_10Y": ["AU_10Y", "AUSTRALIA_10Y"],
                "US_10Y": ["US_10Y", "US10Y"],
            }
            db_candidates = list(dict.fromkeys([country_tenor] + alias_map.get(country_tenor, [])))
            cutoff_date = as_of or clock.get_simulated_now() or clock.now()

            async def _query(s):
                res = (
                    (
                        await s.execute(
                            select(BondYieldData.yield_percent)
                            .where(BondYieldData.country_tenor.in_(db_candidates))
                            .where(BondYieldData.date <= cutoff_date)
                            .order_by(BondYieldData.date.desc())
                            .limit(2)
                        )
                    )
                    .scalars()
                    .all()
                )
                if res and len(res) >= 1:
                    curr = float(res[0])
                    prev = float(res[1]) if len(res) > 1 else curr
                    return curr, prev

                # On-demand populate if DB is empty for foreign bond yields (skip during simulation)
                if not res and country_tenor != "US_10Y" and not clock.is_simulated():
                    try:
                        from monika.infrastructure.data_ingestion.sources.bond_yields_fetcher import BondYieldFetcher

                        fetcher = BondYieldFetcher(s)
                        await fetcher.fetch()
                        refetched = (
                            (
                                await s.execute(
                                    select(BondYieldData.yield_percent)
                                    .where(BondYieldData.country_tenor.in_(db_candidates))
                                    .where(BondYieldData.date <= cutoff_date)
                                    .order_by(BondYieldData.date.desc())
                                    .limit(2)
                                )
                            )
                            .scalars()
                            .all()
                        )
                        if refetched and len(refetched) >= 1:
                            curr = float(refetched[0])
                            prev = float(refetched[1]) if len(refetched) > 1 else curr
                            return curr, prev
                    except Exception as fe:
                        logger.debug(f"On-demand bond yield fetch fallback failed for {country_tenor}: {fe}")

                if country_tenor == "US_10Y":
                    ty_res = (
                        (
                            await s.execute(
                                select(TreasuryYield.yield_percent)
                                .where(TreasuryYield.tenor == "10Y")
                                .where(TreasuryYield.date <= cutoff_date)
                                .order_by(TreasuryYield.date.desc())
                                .limit(2)
                            )
                        )
                        .scalars()
                        .all()
                    )
                    if ty_res and len(ty_res) >= 1:
                        curr = float(ty_res[0])
                        prev = float(ty_res[1]) if len(ty_res) > 1 else curr
                        return curr, prev
                return None

            if session is not None:
                return await _query(session)
            async with get_session() as s:
                return await _query(s)
        except Exception as e:
            logger.debug(f"DB fallback failed for {country_tenor}: {e}")
            return None

    @classmethod
    def get_spreads_sync(cls) -> Dict[str, Any]:
        """
        Synchronous wrapper around get_spreads().
        Fails closed if invoked inside an active asyncio event loop (never runs sync HTTP on event loop).
        """
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None

        if loop is not None and loop.is_running():
            logger.error(
                "SovereignYieldSpreads.get_spreads_sync() invoked inside an active event loop; failing closed."
            )
            return {
                "timestamp": clock.now().isoformat(),
                "us_10y_yield": None,
                "spreads": {},
                "status": "error",
                "error": "Synchronous get_spreads_sync() cannot run inside an active event loop; await get_spreads() instead.",
            }

        return asyncio.run(cls.get_spreads())

    @classmethod
    async def get_spreads(cls, session: Optional[Any] = None) -> Dict[str, Any]:
        """
        Asynchronously calculates macro yield spreads across core FX pairs.
        Uses Yahoo Finance async API as primary, falling back to verified BondYieldData in database.
        Fails closed without fabricating numbers if data is unavailable.
        """

        async def _get_yield_pair(ticker_key: str, country_tenor: str) -> Optional[Tuple[float, float]]:
            if clock.is_simulated():
                return await cls._fetch_db_fallback(country_tenor, session)
            ticker = cls.YIELD_TICKERS.get(ticker_key)
            if ticker:
                res = await cls._fetch_yahoo_chart_async(ticker)
                if res is not None:
                    return res
            # Failover to verified database storage
            return await cls._fetch_db_fallback(country_tenor, session)

        us_data = await _get_yield_pair("US_10Y", "US_10Y")
        if not us_data:
            logger.warning("SovereignYieldSpreads: US 10Y yield unavailable (fail-closed)")
            return {
                "timestamp": clock.now().isoformat(),
                "us_10y_yield": None,
                "spreads": {},
                "status": "error",
                "error": "US 10Y yield data unavailable",
            }

        us_yield, us_prev = us_data
        spreads: Dict[str, Any] = {}

        # 1. EURUSD (US 10Y vs German 10Y Bund)
        de_data = await _get_yield_pair("GERMANY_10Y", "DE_10Y")
        if de_data:
            de_yield, de_prev = de_data
            us_de_curr_bps = (us_yield - de_yield) * 100.0
            us_de_prev_bps = (us_prev - de_prev) * 100.0
            delta_us_de = us_de_curr_bps - us_de_prev_bps
            eur_bias = (
                "EURUSD_BEARISH"
                if delta_us_de > 1.0
                else ("EURUSD_BULLISH" if delta_us_de < -1.0 else "EURUSD_NEUTRAL")
            )
            eur_conviction = min(0.9, float(abs(delta_us_de) / 10.0 + 0.5))
            spreads["EURUSD"] = {
                "us_yield": round(us_yield, 3),
                "foreign_yield": round(de_yield, 3),
                "spread_bps": round(us_de_curr_bps, 1),
                "delta_1d_bps": round(delta_us_de, 1),
                "bias": eur_bias,
                "conviction": round(eur_conviction, 2),
            }

        # 2. USDJPY (US 10Y vs Japan 10Y JGB)
        jp_data = await _get_yield_pair("JAPAN_10Y", "JP_10Y")
        if jp_data:
            jp_yield, jp_prev = jp_data
            us_jp_curr_bps = (us_yield - jp_yield) * 100.0
            us_jp_prev_bps = (us_prev - jp_prev) * 100.0
            delta_us_jp = us_jp_curr_bps - us_jp_prev_bps
            jpy_bias = (
                "USDJPY_BULLISH"
                if delta_us_jp > 1.0
                else ("USDJPY_BEARISH" if delta_us_jp < -1.0 else "USDJPY_NEUTRAL")
            )
            jpy_conviction = min(0.9, float(abs(delta_us_jp) / 10.0 + 0.5))
            spreads["USDJPY"] = {
                "us_yield": round(us_yield, 3),
                "foreign_yield": round(jp_yield, 3),
                "spread_bps": round(us_jp_curr_bps, 1),
                "delta_1d_bps": round(delta_us_jp, 1),
                "bias": jpy_bias,
                "conviction": round(jpy_conviction, 2),
            }

        # 3. GBPUSD (US 10Y vs UK 10Y Gilt)
        uk_data = await _get_yield_pair("UK_10Y", "UK_10Y")
        if uk_data:
            uk_yield, uk_prev = uk_data
            us_uk_curr_bps = (us_yield - uk_yield) * 100.0
            us_uk_prev_bps = (us_prev - uk_prev) * 100.0
            delta_us_uk = us_uk_curr_bps - us_uk_prev_bps
            gbp_bias = (
                "GBPUSD_BEARISH"
                if delta_us_uk > 1.0
                else ("GBPUSD_BULLISH" if delta_us_uk < -1.0 else "GBPUSD_NEUTRAL")
            )
            gbp_conviction = min(0.9, float(abs(delta_us_uk) / 10.0 + 0.5))
            spreads["GBPUSD"] = {
                "us_yield": round(us_yield, 3),
                "foreign_yield": round(uk_yield, 3),
                "spread_bps": round(us_uk_curr_bps, 1),
                "delta_1d_bps": round(delta_us_uk, 1),
                "bias": gbp_bias,
                "conviction": round(gbp_conviction, 2),
            }

        # 4. AUDUSD (US 10Y vs Australia 10Y)
        au_data = await _get_yield_pair("AUSTRALIA_10Y", "AU_10Y")
        if au_data:
            au_yield, au_prev = au_data
            us_au_curr_bps = (us_yield - au_yield) * 100.0
            us_au_prev_bps = (us_prev - au_prev) * 100.0
            delta_us_au = us_au_curr_bps - us_au_prev_bps
            aud_bias = (
                "AUDUSD_BEARISH"
                if delta_us_au > 1.0
                else ("AUDUSD_BULLISH" if delta_us_au < -1.0 else "AUDUSD_NEUTRAL")
            )
            aud_conviction = min(0.9, float(abs(delta_us_au) / 10.0 + 0.5))
            spreads["AUDUSD"] = {
                "us_yield": round(us_yield, 3),
                "foreign_yield": round(au_yield, 3),
                "spread_bps": round(us_au_curr_bps, 1),
                "delta_1d_bps": round(delta_us_au, 1),
                "bias": aud_bias,
                "conviction": round(aud_conviction, 2),
            }

        return {
            "timestamp": clock.now().isoformat(),
            "us_10y_yield": round(us_yield, 3),
            "spreads": spreads,
        }
