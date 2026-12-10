# ==============================================================================
# File: infrastructure/adapters/scheduler_ingestion_adapter.py
# ==============================================================================

"""
Concrete Infrastructure Adapter for SchedulerIngestionPort (PR R3.3 Wave B3 — Cluster S1).

Uses module-level dynamic lookups so existing test patches against
`monika.infrastructure.data_ingestion.*` classes remain transparent.
"""

from __future__ import annotations

import importlib
from typing import Any, Mapping, Optional

from monika.domain.ports.scheduler_ingestion_port import SchedulerIngestionPort


def _import_module_resilient(module_path: str) -> Any:
    """Import a submodule with 1-shot cache invalidation if transient OS OOM poisoned FileFinder."""
    try:
        return importlib.import_module(module_path)
    except ModuleNotFoundError:
        importlib.invalidate_caches()
        return importlib.import_module(module_path)


class InfrastructureSchedulerIngestionAdapter(SchedulerIngestionPort):
    """Concrete factory adapter wrapping macro fetchers, calendar/news/RSS scrapers, and process cleanup."""

    def create_macro_fetcher(
        self,
        source_name: str,
        tx: object,
        *,
        settings: Optional[Mapping[str, object]] = None,
    ) -> object:
        cfg: dict[str, Any] = dict(settings) if settings is not None else {}
        data_sources = cfg.get("data_sources", {}) if isinstance(cfg.get("data_sources"), dict) else {}
        fred_cfg = data_sources.get("fred", {}) if isinstance(data_sources.get("fred"), dict) else {}
        fred_key = fred_cfg.get("api_key")
        session: Any = tx

        if source_name == "coinglass_funding":
            from monika.infrastructure.data_ingestion.sources import coinglass_funding as mod

            return mod.CoinglasFundingFetcher(session)
        if source_name == "binance_sentiment":
            from monika.infrastructure.data_ingestion.scrapers.sentiment import binance_sentiment as mod

            return mod.BinanceSentimentFetcher(session)
        if source_name == "myfxbook_sentiment":
            from monika.infrastructure.data_ingestion.scrapers.sentiment import myfxbook_sentiment as mod

            return mod.MyFxBookSentimentFetcher(session)
        if source_name == "fxssi_sentiment":
            from monika.infrastructure.data_ingestion.scrapers.sentiment import fxssi_sentiment as mod

            return mod.FXSSISentimentFetcher(session)
        if source_name == "vix":
            from monika.infrastructure.data_ingestion.sources import vix_yfinance as mod

            return mod.VIXFetcher(session, fred_api_key=fred_key)
        if source_name == "fred":
            from monika.infrastructure.data_ingestion.sources import fred_treasury_yield as mod

            return mod.FREDDataFetcher(session, fred_cfg)
        if source_name == "cftc":
            from monika.infrastructure.data_ingestion.sources import cftc_cot as mod

            cot_cfg = data_sources.get("cftc_cot", {}) if isinstance(data_sources.get("cftc_cot"), dict) else {}
            return mod.CFTCCOTFetcher(session, cot_cfg)
        if source_name == "dxy":
            from monika.infrastructure.data_ingestion.sources import dxy_yfinance as mod

            return mod.DXYFetcher(session)
        if source_name == "bond_yields":
            from monika.infrastructure.data_ingestion.sources import bond_yields_fetcher as mod

            return mod.BondYieldFetcher(session)
        if source_name == "fear_greed":
            from monika.infrastructure.data_ingestion.sources import fear_greed as mod

            return mod.FearGreedFetcher(session)
        if source_name == "eia_oil":
            from monika.infrastructure.data_ingestion.sources import eia_oil_inventory as mod

            return mod.EIAInventoryFetcher(session)
        if source_name == "central_bank_watch":
            from monika.infrastructure.data_ingestion.sources import central_bank_watch as mod

            return mod.CentralBankWatchFetcher(session)
        if source_name == "fed_liquidity_h41":
            from monika.infrastructure.data_ingestion.sources import fed_liquidity_h41_fetcher as mod

            return mod.FedLiquidityH41Fetcher(session, api_key=fred_key)
        if source_name == "market_stress_auction":
            from monika.infrastructure.data_ingestion.sources import market_stress_auction_fetcher as mod

            return mod.MarketStressAuctionFetcher(session, api_key=fred_key)
        if source_name == "macro_trigger_router":
            mod = _import_module_resilient("monika.infrastructure.data_ingestion.scrapers.macro.macro_trigger_router")

            return mod.MacroTriggerRouter(session)
        if source_name == "cross_asset_macro":
            from monika.infrastructure.data_ingestion.sources import cross_asset_macro_fetcher as mod

            return mod.CrossAssetMacroFetcher(session)
        if source_name == "prediction_market":
            from monika.infrastructure.data_ingestion.sources import prediction_market as mod

            return mod.PredictionMarketClient(session=session)
        if source_name == "stablecoin_liquidity":
            from monika.infrastructure.data_ingestion.sources import stablecoin_liquidity as mod

            return mod.DefiLlamaStablecoinFetcher(session)
        if source_name == "equity_earnings_calendar":
            from monika.infrastructure.data_ingestion.sources import equity_earnings_calendar as mod

            return mod.EquityEarningsCalendarFetcher(session, settings=cfg)
        raise ValueError(f"Unsupported macro fetcher source: {source_name}")

    def create_calendar_scraper(
        self,
        source: str,
        *,
        headless: bool = True,
        lazy_browser: bool = True,
        profile_name: Optional[str] = None,
    ) -> object:
        if source == "investing":
            from monika.infrastructure.data_ingestion.scrapers.calendar import calendar_investing as mod

            kwargs: dict[str, Any] = {"headless": headless, "lazy_browser": lazy_browser}
            if profile_name is not None:
                kwargs["profile_name"] = profile_name
            return mod.InvestingCalendarScraper(**kwargs)
        if source == "forexfactory":
            from monika.infrastructure.data_ingestion.scrapers.calendar import calendar_forexfactory as mod

            return mod.ForexFactoryCalendarScraper(headless=headless)
        if source == "finnhub":
            from monika.infrastructure.data_ingestion.scrapers.calendar import calendar_finnhub as mod

            return mod.FinnhubCalendarScraper()
        raise ValueError(f"Unsupported calendar scraper source: {source}")

    def fetch_forexfactory_direct(
        self,
        *,
        max_cache_age: Optional[int] = None,
        ignore_cache: bool = False,
    ) -> list[object]:
        from monika.infrastructure.data_ingestion.scrapers.calendar import calendar_forexfactory as mod

        if max_cache_age is None and not ignore_cache:
            res = mod.fetch_forexfactory_feed_direct()
        else:
            kwargs: dict[str, Any] = {"ignore_cache": ignore_cache}
            if max_cache_age is not None:
                kwargs["max_cache_age"] = max_cache_age
            res = mod.fetch_forexfactory_feed_direct(**kwargs)
        return list(res) if res else []

    async def afetch_forexfactory_direct(
        self,
        *,
        max_cache_age: Optional[int] = None,
        ignore_cache: bool = False,
    ) -> list[object]:
        from monika.infrastructure.data_ingestion.scrapers.calendar import calendar_forexfactory as mod

        if max_cache_age is None and not ignore_cache:
            res = await mod.afetch_forexfactory_feed_direct()
        else:
            kwargs: dict[str, Any] = {"ignore_cache": ignore_cache}
            if max_cache_age is not None:
                kwargs["max_cache_age"] = max_cache_age
            res = await mod.afetch_forexfactory_feed_direct(**kwargs)
        return list(res) if res else []

    def create_news_scraper(
        self,
        source: str,
        *,
        headless: bool = True,
        list_url: Optional[str] = None,
        channels: Optional[list[str] | tuple[str, ...]] = None,
    ) -> object:
        if source == "tradingview":
            from monika.infrastructure.data_ingestion.scrapers.news import tradingview_news as mod

            return mod.TradingViewNewsScraper(headless=headless)
        if source == "kitco":
            from monika.infrastructure.data_ingestion.scrapers.news import kitco_news as mod

            return mod.KitcoNewsScraper(headless=headless)
        if source == "fedwatch":
            from monika.infrastructure.data_ingestion.scrapers.macro import cme_fedwatch as mod

            return mod.FedWatchScraper(headless=headless)
        if source == "twitter":
            from monika.infrastructure.data_ingestion.scrapers.social import twitter_watch as mod

            return mod.TwitterWatchScraper(headless=headless, list_url=list_url)
        if source == "telegram_osint":
            from monika.infrastructure.data_ingestion.scrapers.social import telegram_osint as mod

            return mod.TelegramOsintScraper(channels=channels)
        raise ValueError(f"Unsupported news scraper source: {source}")

    def list_rss_scraper_factories(
        self,
        enabled_sources: Mapping[str, object],
    ) -> list[tuple[str, object]]:
        from monika.infrastructure.data_ingestion.scrapers.news.rss_actionforex import ActionForexRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_aljazeera import AlJazeeraRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_bis import BisRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_bloomberg import BloombergRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_boe import BoeRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_boj import BojRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_cnbc import CnbcRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_coindesk import CoindeskRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_dow_jones import DowJonesRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_ecb import EcbRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_fed import FedRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_financialjuice import FinancialJuiceRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_forexlive import ForexliveRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_ft import FinancialTimesRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_fxstreet import FxstreetRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_investing import InvestingRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_marketwatch import MarketwatchRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_oil_energy import OilEnergyRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_rba import RbaRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_reuters import ReutersRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_theblock import TheBlockRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_wsj import WsjRssScraper
        from monika.infrastructure.data_ingestion.scrapers.news.rss_zerohedge import ZeroHedgeRssScraper

        def _is_enabled(key: str) -> bool:
            entry = enabled_sources.get(key)
            if isinstance(entry, Mapping):
                return bool(entry.get("enabled", True))
            return True

        catalog: list[tuple[str, object, bool]] = [
            ("fed_official", FedRssScraper, _is_enabled("rss_fed")),
            ("ecb_official", EcbRssScraper, _is_enabled("rss_ecb")),
            ("boe_official", BoeRssScraper, _is_enabled("rss_boe")),
            ("boj_official", BojRssScraper, _is_enabled("rss_boj")),
            ("rba_official", RbaRssScraper, _is_enabled("rss_rba")),
            ("bis_official", BisRssScraper, _is_enabled("rss_bis")),
            ("bloomberg", BloombergRssScraper, _is_enabled("rss_bloomberg")),
            ("wsj", WsjRssScraper, _is_enabled("rss_wsj")),
            ("marketwatch", MarketwatchRssScraper, _is_enabled("rss_marketwatch")),
            ("dow_jones", DowJonesRssScraper, _is_enabled("rss_dow_jones")),
            ("forexlive", ForexliveRssScraper, _is_enabled("rss_forexlive")),
            ("fxstreet", FxstreetRssScraper, _is_enabled("rss_fxstreet")),
            ("investing", InvestingRssScraper, _is_enabled("rss_investing")),
            ("coindesk", CoindeskRssScraper, _is_enabled("rss_coindesk")),
            ("reuters", ReutersRssScraper, _is_enabled("rss_reuters")),
            ("cnbc", CnbcRssScraper, _is_enabled("rss_cnbc")),
            ("ft", FinancialTimesRssScraper, _is_enabled("rss_ft")),
            ("financialjuice", FinancialJuiceRssScraper, _is_enabled("rss_financialjuice")),
            ("oil_energy", OilEnergyRssScraper, _is_enabled("rss_oil_energy")),
            ("zerohedge", ZeroHedgeRssScraper, _is_enabled("rss_zerohedge")),
            ("aljazeera", AlJazeeraRssScraper, _is_enabled("rss_aljazeera")),
            ("actionforex", ActionForexRssScraper, _is_enabled("rss_actionforex")),
            ("theblock", TheBlockRssScraper, _is_enabled("rss_theblock")),
        ]
        return [(name, cls) for name, cls, enabled in catalog if enabled]

    def kill_scraper_process_tree(self, pid: int) -> None:
        from monika.infrastructure.sandboxes import win32_job as mod

        mod.kill_process_tree(pid)


__all__ = ["InfrastructureSchedulerIngestionAdapter"]
