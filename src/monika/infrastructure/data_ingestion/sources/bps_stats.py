# ==============================================================================
# File: data_sources/bps_stats.py
# ==============================================================================

"""
Badan Pusat Statistik (BPS) Indonesia Macro Data Source.
Fetches Indonesian macro indicators with strict official domain allowlisting
when web search heuristics are used.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, Tuple
from urllib.parse import urlparse

logger = logging.getLogger("TradingAgent.DataSources.BPS")

_OFFICIAL_BPS_DOMAINS: Tuple[str, ...] = (
    "bps.go.id",
    "bi.go.id",
    "kemenkeu.go.id",
    "kemendag.go.id",
)


def _is_official_domain(raw_url: Any) -> bool:
    if not isinstance(raw_url, str) or not raw_url.strip():
        return False
    try:
        parsed = urlparse(raw_url.strip())
    except Exception:
        return False
    if parsed.scheme.lower() not in ("https", "http"):
        return False
    host = (parsed.hostname or "").strip().rstrip(".").lower()
    if not host:
        return False
    return any(host == dom or host.endswith(f".{dom}") for dom in _OFFICIAL_BPS_DOMAINS)


class BPSStatsFetcher:
    """Fetcher for Indonesian macro statistics (BPS & BI)."""

    async def fetch_indonesia_inflation(self) -> Dict[str, Any]:
        """Fetch latest Indonesian Inflation rate (YoY, MoM) from official domains."""
        try:
            from monika.infrastructure.data_ingestion.sources.web_search import get_web_search_service

            ws = get_web_search_service()
            search_out = await ws.search("site:bps.go.id OR site:bi.go.id inflasi indonesia yoy persen", max_results=5)
            results = search_out.get("results", []) if isinstance(search_out, dict) else []
            for r in results:
                url = r.get("url")
                if not _is_official_domain(url):
                    continue
                snippet = (r.get("content") or r.get("snippet", "")) + " " + r.get("title", "")
                m = re.search(r"(\d+[\.,]\d+)\s*%", snippet)
                if m:
                    val = float(m.group(1).replace(",", "."))
                    if 1.0 <= val <= 8.0:
                        return {
                            "country": "Indonesia",
                            "indicator": "CPI Inflation YoY",
                            "value_pct": val,
                            "source": url,
                            "snippet": snippet[:150],
                            "status": "success",
                            "is_synthetic": False,
                            "is_verified": False,
                            "extraction_method": "web_search_regex",
                        }
        except Exception as e:
            logger.debug(f"BPS inflation fetch note: {e}")

        return {
            "country": "Indonesia",
            "indicator": "CPI Inflation YoY",
            "value_pct": None,
            "status": "unavailable",
            "is_synthetic": False,
            "is_verified": False,
            "note": "Inflation data unavailable from official sources",
        }

    async def fetch_indonesia_trade_balance(self) -> Dict[str, Any]:
        """Fetch latest Indonesian Trade Balance (surplus/deficit) from official domains."""
        try:
            from monika.infrastructure.data_ingestion.sources.web_search import get_web_search_service

            ws = get_web_search_service()
            search_out = await ws.search(
                "site:bps.go.id OR site:bi.go.id neraca perdagangan indonesia surplus miliar dolar",
                max_results=5,
            )
            results = search_out.get("results", []) if isinstance(search_out, dict) else []
            for r in results:
                url = r.get("url")
                if not _is_official_domain(url):
                    continue
                snippet = (r.get("content") or r.get("snippet", "")) + " " + r.get("title", "")
                m = re.search(r"(\d+[\.,]\d+)\s*(?:miliar|billion)", snippet, re.IGNORECASE)
                if m:
                    val = float(m.group(1).replace(",", "."))
                    is_surplus = "surplus" in snippet.lower()
                    return {
                        "country": "Indonesia",
                        "indicator": "Neraca Perdagangan (Trade Balance)",
                        "value_usd_billion": val if is_surplus else -val,
                        "surplus": is_surplus,
                        "source": url,
                        "snippet": snippet[:150],
                        "status": "success",
                        "is_synthetic": False,
                        "is_verified": False,
                        "extraction_method": "web_search_regex",
                    }
        except Exception as e:
            logger.debug(f"BPS trade balance note: {e}")

        return {
            "country": "Indonesia",
            "indicator": "Neraca Perdagangan (Trade Balance)",
            "value_usd_billion": None,
            "surplus": None,
            "status": "unavailable",
            "is_synthetic": False,
            "is_verified": False,
        }

    async def fetch_all_idr_macro(self) -> Dict[str, Any]:
        """Consolidates BI Rate, JISDOR, Inflation, and Trade Balance."""
        from monika.infrastructure.data_ingestion.scrapers.macro.bank_indonesia import BankIndonesiaFetcher

        bi = BankIndonesiaFetcher()
        bi_rate_res, jisdor_res, cpi_res, trade_res = await asyncio.gather(
            bi.fetch_bi_rate(),
            bi.fetch_jisdor_rate(),
            self.fetch_indonesia_inflation(),
            self.fetch_indonesia_trade_balance(),
            return_exceptions=True,
        )

        has_unavailable = any(
            isinstance(x, dict) and (x.get("status") == "unavailable" or x.get("is_synthetic", False))
            for x in (bi_rate_res, jisdor_res, cpi_res, trade_res)
        )

        return {
            "bi_rate": bi_rate_res if isinstance(bi_rate_res, dict) else {},
            "jisdor": jisdor_res if isinstance(jisdor_res, dict) else {},
            "inflation": cpi_res if isinstance(cpi_res, dict) else {},
            "trade_balance": trade_res if isinstance(trade_res, dict) else {},
            "status": "partial" if has_unavailable else "success",
            "is_synthetic": False,
            "is_verified": not has_unavailable,
        }
