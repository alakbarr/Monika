# ==============================================================================
# File: infrastructure/adapters/tool_market_runtime_adapter.py
# ==============================================================================

"""
Concrete Infrastructure Adapter for ToolMarketRuntimePort (PR R3.4 Slice D).

Uses dynamic module attribute lookups so existing test patches against
`monika.infrastructure.brokers.*` and `monika.infrastructure.data_ingestion.*`
remain fully transparent.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
from typing import Any, Mapping, Optional, Sequence

from monika.domain.ports.tool_market_runtime_port import ToolMarketRuntimePort

logger = logging.getLogger("Monika.Infrastructure.ToolMarketRuntimeAdapter")


class InfrastructureToolMarketRuntimeAdapter(ToolMarketRuntimePort):
    """Concrete runtime adapter wrapping non-DB fetchers, scrapers, validators, and broker helpers."""

    def get_broker_client(
        self,
        settings: Optional[Mapping[str, object]] = None,
    ) -> Optional[object]:
        from monika.infrastructure.brokers.mt5 import client as broker_client_mod

        if settings is None:
            return broker_client_mod.get_mt5_client()
        return broker_client_mod.get_mt5_client(dict(settings))

    def get_broker_terminal_info(
        self,
        *,
        require_bridge_available: bool = True,
    ) -> Optional[object]:
        from monika.infrastructure.brokers import mt5_compat as compat_mod
        from monika.infrastructure.brokers.mt5 import client as mt5_client_mod

        bridge = compat_mod.ensure_mt5_module()
        if not bridge:
            return None
        if require_bridge_available and not (
            compat_mod.is_native_mt5_available() or compat_mod.is_mt5linux_available()
        ):
            return None
        core = getattr(bridge, "_core", None)
        core_file = getattr(core, "__file__", None)
        if isinstance(core_file, str) and core_file.lower().endswith(".pyd"):
            cli = getattr(mt5_client_mod.MT5Client, "_instance", None)
            if cli is not None and getattr(cli, "_uses_process_isolation", lambda: False)():
                return getattr(cli, "_cached_terminal_info", None)
        return bridge.terminal_info()

    def validate_ohlcv_freshness(
        self,
        bars: Sequence[Mapping[str, object]],
        *,
        symbol: str,
        reference_date: datetime,
        max_stale_days: int = 5,
    ) -> None:
        from monika.infrastructure.data_ingestion.sources import validators as validators_mod

        validators_mod.validate_ohlcv_freshness(
            [dict(b) for b in bars],
            symbol=symbol,
            reference_date=reference_date,
            max_stale_days=max_stale_days,
        )

    def create_data_fetcher(
        self,
        source_name: str,
        *,
        tx: Optional[object] = None,
        config: Optional[Mapping[str, object]] = None,
    ) -> object:
        session: Any = tx
        if source_name == "leading_survey":
            from monika.infrastructure.data_ingestion.sources import leading_survey_fetcher as mod

            return mod.LeadingSurveyFetcher(session)
        if source_name == "bps_stats":
            from monika.infrastructure.data_ingestion.sources import bps_stats as mod

            return mod.BPSStatsFetcher()
        if source_name == "coinglass_funding":
            from monika.infrastructure.data_ingestion.sources import coinglass_funding as mod

            return mod.CoinglasFundingFetcher(session)
        if source_name == "stablecoin_liquidity":
            from monika.infrastructure.data_ingestion.sources import stablecoin_liquidity as mod

            return mod.DefiLlamaStablecoinFetcher(session)
        if source_name == "fear_greed":
            from monika.infrastructure.data_ingestion.sources import fear_greed as mod

            return mod.FearGreedFetcher(session)
        if source_name == "eia_oil":
            from monika.infrastructure.data_ingestion.sources import eia_oil_inventory as mod

            return mod.EIAInventoryFetcher(session)
        if source_name == "binance_sentiment":
            from monika.infrastructure.data_ingestion.scrapers.sentiment import binance_sentiment as mod

            return mod.BinanceSentimentFetcher(session)
        if source_name == "myfxbook_sentiment":
            from monika.infrastructure.data_ingestion.scrapers.sentiment import myfxbook_sentiment as mod

            return mod.MyFxBookSentimentFetcher(session)
        if source_name == "fxssi_sentiment":
            from monika.infrastructure.data_ingestion.scrapers.sentiment import fxssi_sentiment as mod

            return mod.FXSSISentimentFetcher(session)
        if source_name == "cftc_cot":
            from monika.infrastructure.data_ingestion.sources import cftc_cot as mod

            return mod.CFTCCOTFetcher(session, config=dict(config) if config is not None else {})
        if source_name == "bond_yields":
            from monika.infrastructure.data_ingestion.sources import bond_yields_fetcher as mod

            return mod.BondYieldFetcher(session)
        if source_name == "vix":
            from monika.infrastructure.data_ingestion.sources import vix_yfinance as mod

            return mod.VIXFetcher(session)
        if source_name == "dxy":
            from monika.infrastructure.data_ingestion.sources import dxy_yfinance as mod

            return mod.DXYFetcher(session)
        raise ValueError(f"Unsupported tool market data fetcher source: {source_name}")

    def create_scraper(
        self,
        source_name: str,
        *,
        headless: bool = True,
        lazy_browser: bool = True,
        profile_name: Optional[str] = None,
    ) -> object:
        if source_name == "finnhub_calendar":
            from monika.infrastructure.data_ingestion.scrapers.calendar import calendar_finnhub as mod

            return mod.FinnhubCalendarScraper()
        if source_name == "investing_calendar":
            from monika.infrastructure.data_ingestion.scrapers.calendar import calendar_investing as mod

            kwargs: dict[str, Any] = {"headless": headless, "lazy_browser": lazy_browser}
            if profile_name is not None:
                kwargs["profile_name"] = profile_name
            return mod.InvestingCalendarScraper(**kwargs)
        if source_name == "twitter_watch":
            from monika.infrastructure.data_ingestion.scrapers.social import twitter_watch as mod

            return mod.TwitterWatchScraper(headless=headless)
        raise ValueError(f"Unsupported tool market scraper source: {source_name}")

    async def list_recent_twitter_news(
        self,
        *,
        query: str,
        hours_back: int = 24,
        limit: int = 10,
        tx: Optional[object] = None,
    ) -> list[dict[str, object]]:
        from sqlalchemy import func, or_, select

        import monika.core.primitives.clock as clock
        from monika.infrastructure.database import db as db_mod
        from monika.infrastructure.database.models import NewsItem

        cutoff = clock.now() - timedelta(hours=max(1, int(hours_back)))
        clean_query = query.strip()
        eff_limit = max(1, int(limit))

        stmt = select(NewsItem).where(NewsItem.source == "twitter").where(NewsItem.fetched_at >= cutoff)
        if clean_query:
            escaped_query = clean_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped_query}%"
            stmt = stmt.where(
                or_(
                    NewsItem.title.ilike(pattern, escape="\\"),
                    NewsItem.summary.ilike(pattern, escape="\\"),
                    NewsItem.currency_tags.ilike(pattern, escape="\\"),
                )
            )
        stmt = stmt.order_by(func.coalesce(NewsItem.published_at, NewsItem.fetched_at).desc()).limit(eff_limit)

        def _serialize(rows: Sequence[Any]) -> list[dict[str, object]]:
            return [
                {
                    "id": getattr(r, "id", None),
                    "title": getattr(r, "title", ""),
                    "summary": getattr(r, "summary", ""),
                    "url": getattr(r, "url", ""),
                    "source": getattr(r, "source", "twitter"),
                    "currency_tags": getattr(r, "currency_tags", None),
                    "published_at": r.published_at.isoformat()
                    if getattr(r, "published_at", None) is not None
                    else None,
                    "fetched_at": r.fetched_at.isoformat() if getattr(r, "fetched_at", None) is not None else None,
                }
                for r in rows
            ]

        try:
            if tx is not None:
                session: Any = tx
                rows = (await session.execute(stmt)).scalars().all()
                return _serialize(rows)
            async with db_mod.get_session(read_only=True) as session:
                rows = (await session.execute(stmt)).scalars().all()
                return _serialize(rows)
        except Exception as exc:
            logger.warning(f"Failed querying persisted twitter NewsItem rows (failing closed): {exc}")
            return []

    def get_web_search_service(
        self,
        settings: Optional[Mapping[str, object]] = None,
    ) -> object:
        from monika.infrastructure.data_ingestion.sources import web_search as mod

        return mod.get_web_search_service(dict(settings) if settings is not None else {})

    def create_web_search_client(self) -> object:
        from monika.infrastructure.data_ingestion.sources import web_search as mod

        return mod.WebSearch()

    def create_web_reader(self, *, max_chars: int = 12000) -> object:
        from monika.infrastructure.data_ingestion.sources import web_reader as mod

        return mod.WebReader(max_chars=max_chars)

    def create_academic_search_client(self) -> object:
        from monika.infrastructure.data_ingestion.sources import academic_search as mod

        return mod.AcademicSearchClient()


__all__ = ["InfrastructureToolMarketRuntimeAdapter"]
