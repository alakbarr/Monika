# ==============================================================================
# File: infrastructure/adapters/market_data_feed_adapter.py
# ==============================================================================

"""Concrete Infrastructure Adapter for Canonical Domain Port #3 (MarketDataFeedPort)."""

from __future__ import annotations

from typing import Any

from monika.domain.ports.market_data_feed_port import MarketDataFeedPort
from monika.infrastructure.data_ingestion.scrapers import profile_reaper
from monika.infrastructure.data_ingestion.sources import (
    academic_search,
    bond_yields_fetcher,
    brent_yfinance,
    cftc_cot,
    circuit_breaker,
    coinglass_funding,
    crypto_orderbook_depth,
    dxy_yfinance,
    eia_oil_inventory,
    fear_greed,
    fred_treasury_yield,
    gold_physical_radar,
    prediction_market,
    sovereign_yield_spreads,
    validators,
    vix_yfinance,
    web_reader,
    web_search,
)
from monika.infrastructure.database import adapters as scraper_adapters


class InfrastructureMarketDataFeedAdapter(MarketDataFeedPort):
    """Concrete MarketDataFeedPort resolving external data fetchers, scrapers, and web clients."""

    def _resolve_fetcher_map(self) -> dict[str, Any]:
        from monika.infrastructure.data_ingestion.scrapers.calendar.calendar_finnhub import FinnhubCalendarScraper
        from monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory import (
            ForexFactoryCalendarScraper,
        )
        from monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing import InvestingCalendarScraper
        from monika.infrastructure.data_ingestion.scrapers.macro.central_bank_doc_scraper import (
            CentralBankDocScraper,
        )
        from monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch import FedWatchScraper
        from monika.infrastructure.data_ingestion.scrapers.sentiment.binance_sentiment import BinanceSentimentFetcher
        from monika.infrastructure.data_ingestion.scrapers.sentiment.fxssi_sentiment import FXSSISentimentFetcher
        from monika.infrastructure.data_ingestion.scrapers.sentiment.myfxbook_sentiment import MyFxBookSentimentFetcher

        return {
            "vix": vix_yfinance.VIXFetcher,
            "dxy": dxy_yfinance.DXYFetcher,
            "brent": brent_yfinance.get_brent_price,
            "cot": cftc_cot.CFTCCOTFetcher,
            "bond_yields": bond_yields_fetcher.BondYieldFetcher,
            "treasury_yields": fred_treasury_yield.FREDDataFetcher,
            "fear_greed": fear_greed.FearGreedFetcher,
            "eia_oil": eia_oil_inventory.EIAInventoryFetcher,
            "coinglass_funding": coinglass_funding.CoinglasFundingFetcher,
            "crypto_orderbook": crypto_orderbook_depth.CryptoOrderbookDepth,
            "gold_radar": gold_physical_radar.GoldPhysicalRadar,
            "sovereign_spreads": sovereign_yield_spreads.SovereignYieldSpreads,
            "calendar_investing": InvestingCalendarScraper,
            "calendar_finnhub": FinnhubCalendarScraper,
            "calendar_forexfactory": ForexFactoryCalendarScraper,
            "central_bank_docs": CentralBankDocScraper,
            "cme_fedwatch": FedWatchScraper,
            "binance_sentiment": BinanceSentimentFetcher,
            "fxssi_sentiment": FXSSISentimentFetcher,
            "myfxbook_sentiment": MyFxBookSentimentFetcher,
        }

    def get_fetcher_class(self, name: str) -> Any:
        fmap = self._resolve_fetcher_map()
        key = (name or "").strip().lower()
        if key not in fmap:
            raise KeyError(f"Unknown market data fetcher: '{name}'")
        return fmap[key]

    def create_fetcher(self, name: str, *args: Any, **kwargs: Any) -> Any:
        cls = self.get_fetcher_class(name)
        return cls(*args, **kwargs)

    def get_web_search(self, *args: Any, **kwargs: Any) -> Any:
        return web_search.WebSearch(*args, **kwargs)

    def get_web_reader(self, *args: Any, **kwargs: Any) -> Any:
        return web_reader.WebReader(*args, **kwargs)

    def get_academic_search(self, *args: Any, **kwargs: Any) -> Any:
        return academic_search.AcademicSearchClient(*args, **kwargs)

    def get_prediction_market_client(self, *args: Any, **kwargs: Any) -> Any:
        return prediction_market.PredictionMarketClient(*args, **kwargs)

    def get_circuit_breaker(self) -> Any:
        return circuit_breaker.get_data_feed_circuit_breaker()

    def get_validators(self) -> Any:
        return validators

    def get_scraper_adapters(self) -> Any:
        return scraper_adapters

    def get_browser_profile_reaper(self) -> Any:
        return profile_reaper


__all__ = ["InfrastructureMarketDataFeedAdapter"]
