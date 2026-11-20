# ==============================================================================
# File: tests/scrapers/test_data_ingestion_coverage_closure.py
# Description: Integration tests with real in-memory async SQLite for
# MacroTriggerRouter, FearGreedFetcher, EIAInventoryFetcher, BinanceSentimentFetcher,
# BPSStatsFetcher, MT5VIXFetcher, and central-bank RSS scrapers (FED/ECB/BOE/BOJ/RBA).
# ==============================================================================

from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.core.primitives import clock
from monika.infrastructure.data_ingestion.scrapers.macro.macro_trigger_router import MacroTriggerRouter
from monika.infrastructure.data_ingestion.scrapers.models import ScraperFetchError
from monika.infrastructure.data_ingestion.scrapers.news.rss_boe import BoeRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_boj import BojRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_ecb import EcbRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_fed import FedRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_rba import RbaRssScraper
from monika.infrastructure.data_ingestion.scrapers.sentiment.binance_sentiment import BinanceSentimentFetcher
from monika.infrastructure.data_ingestion.sources.bps_stats import BPSStatsFetcher, _is_official_domain
from monika.infrastructure.data_ingestion.sources.eia_oil_inventory import EIAInventoryFetcher
from monika.infrastructure.data_ingestion.sources.fear_greed import FearGreedFetcher
from monika.infrastructure.data_ingestion.sources.vix_mt5 import MT5VIXFetcher, _is_valid_vix
from monika.infrastructure.database.domain_models.base import Base
from monika.infrastructure.database.domain_models.market import (
    CentralBankDocument,
    EconomicReportDecomposition,
    MacroLiquidityCreditMetric,
    PriceOHLCV,
    VIXData,
)
from monika.infrastructure.database.domain_models.system import SystemConfig


async def _make_memory_session() -> tuple[AsyncSession, object]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    session = factory()
    return session, engine


# ---------------------------------------------------------------------------
# MacroTriggerRouter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_macro_trigger_router_jit_cache_hit_miss_and_event_dispatch():
    session, engine = await _make_memory_session()
    try:
        router = MacroTriggerRouter(session)
        now_utc = datetime(2026, 10, 15, 14, 0, tzinfo=timezone.utc)

        # 1. Report already cached in DB -> zero network fetcher calls
        session.add(
            EconomicReportDecomposition(
                report_type="CPI",
                country="US",
                currency="USD",
                period="2026-10",
                release_date=now_utc,
                component_name="Headline CPI",
                category="headline",
                value_actual=2.4,
            )
        )
        await session.flush()

        router.gov_fetcher.fetch_and_store_report = AsyncMock(return_value=[{"ok": True}])
        cached_res = await router.ensure_report_available("CPI", period="2026-10")
        assert cached_res == []
        router.gov_fetcher.fetch_and_store_report.assert_not_awaited()

        # 2. Report missing -> JIT dispatches to gov_fetcher / survey_fetcher
        miss_res = await router.ensure_report_available("NFP", period="2026-10")
        assert miss_res == [{"ok": True}]
        router.gov_fetcher.fetch_and_store_report.assert_awaited_once_with(
            report_type="NFP", period="2026-10", country="US", currency="USD"
        )

        # 3. CB docs < 2 dispatches; >= 2 returns None
        router.cb_scraper.fetch_and_store_document = AsyncMock(return_value={"bank": "FED"})
        assert await router.ensure_cb_document_available("FED", "MINUTES") == {"bank": "FED"}
        for idx in (1, 2):
            session.add(
                CentralBankDocument(
                    bank="FED",
                    doc_type="MINUTES",
                    meeting_date=datetime(2026, idx, 1, tzinfo=timezone.utc),
                    title=f"Minutes {idx}",
                    source_url="https://federalreserve.gov/m",
                    full_text="text",
                    paragraphs_json="[]",
                )
            )
        await session.flush()
        assert await router.ensure_cb_document_available("FED", "MINUTES") is None

        # 4. Liquidity JIT & Calendar event routing
        router.liq_fetcher.fetch_and_store_liquidity = AsyncMock()
        router.auction_fetcher.fetch_and_store_treasury_auction = AsyncMock()
        router.auction_fetcher.fetch_and_store_credit_and_money_market = AsyncMock()
        assert await router.ensure_liquidity_and_stress_available() == {"status": "ingested_jit"}
        session.add(
            MacroLiquidityCreditMetric(
                metric_type="FED_NET_LIQUIDITY",
                country="US",
                record_date=now_utc,
                value=6100.0,
            )
        )
        await session.flush()
        assert await router.ensure_liquidity_and_stress_available() == {}

        router.survey_fetcher.fetch_and_store_surveys = AsyncMock()
        assert await router.on_calendar_event_released("US Consumer Price Index YoY") is True
        assert await router.on_calendar_event_released("ECB Interest Rate Decision") is True
        assert await router.on_calendar_event_released("BOJ Monetary Policy Statement") is True
        assert await router.on_calendar_event_released("ISM Services PMI") is True
        assert await router.on_calendar_event_released("Unmapped Random Speech") is False
    finally:
        await session.close()
        await engine.dispose()


# ---------------------------------------------------------------------------
# FearGreedFetcher, EIAInventoryFetcher, BinanceSentimentFetcher
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_fear_greed_simulated_and_live_persistence():
    session, engine = await _make_memory_session()
    try:
        fetcher = FearGreedFetcher(session)

        # Simulated mode missing VIX -> unavailable
        clock.set_simulated_now(datetime(2026, 10, 15, 21, 0, tzinfo=timezone.utc))
        missing = await fetcher.fetch()
        assert missing["status"] == "unavailable"

        # Seed real VIXData row before eod_cutoff
        session.add(VIXData(date=datetime(2026, 10, 15, 0, 0, tzinfo=timezone.utc), close=24.0))
        await session.flush()
        sim_out = await fetcher.fetch()
        assert sim_out["current_value"] == 40
        assert sim_out["classification"] == "Fear"
        clock.reset_to_system_time()

        # Live mode persists SystemConfig in real DB
        api_payload = {
            "data": [
                {"value": str(68 - i), "value_classification": "Greed", "timestamp": str(1760000000 - i * 86400)}
                for i in range(7)
            ]
        }
        with patch(
            "monika.infrastructure.data_ingestion.sources.fear_greed.fetch_with_retry",
            new=AsyncMock(return_value=api_payload),
        ):
            live_out = await fetcher.fetch()

        assert live_out["current_value"] == 68
        assert live_out["wow_change"] == 6
        stored = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == "fear_greed_latest"))
        ).scalar_one()
        assert json.loads(stored.value or "{}")["current_value"] == 68
    finally:
        clock.reset_to_system_time()
        await session.close()
        await engine.dispose()


@pytest.mark.asyncio
async def test_eia_and_binance_sentiment_fetchers_real_db(monkeypatch: pytest.MonkeyPatch):
    session, engine = await _make_memory_session()
    try:
        monkeypatch.delenv("EIA_API_KEY", raising=False)
        eia_unconfigured = EIAInventoryFetcher(session)
        assert await eia_unconfigured.fetch() == {"error": "EIA_API_KEY not configured"}

        monkeypatch.setenv("EIA_API_KEY", "test-eia-key")
        eia = EIAInventoryFetcher(session)
        eia_payload = {
            "response": {
                "data": [
                    {"period": "2026-10-09", "value": "420500"},
                    {"period": "2026-10-02", "value": "423500"},
                ]
            }
        }
        with patch(
            "monika.infrastructure.data_ingestion.sources.eia_oil_inventory.fetch_with_retry",
            new=AsyncMock(return_value=eia_payload),
        ):
            eia_out = await eia.fetch()
        assert eia_out["latest_inventory_mbbl"] == 420.5
        assert eia_out["wow_change_mbbl"] == -3.0
        assert eia_out["trend"] == "draw"
        assert eia_out["market_signal"] == "bullish_supply"

        # Binance sentiment simulated mode from PriceOHLCV
        sim_ts = datetime(2026, 10, 15, 16, 0, tzinfo=timezone.utc)
        for i in range(4):
            session.add(
                PriceOHLCV(
                    symbol="BTCUSD",
                    timeframe="H4",
                    timestamp=datetime(2026, 10, 15, i * 4, 0, tzinfo=timezone.utc),
                    open=60000.0,
                    high=60500.0,
                    low=59900.0,
                    close=60400.0 if i < 3 else 59800.0,
                    volume=100.0,
                )
            )
        await session.flush()
        clock.set_simulated_now(sim_ts)
        bin_fetcher = BinanceSentimentFetcher(session)
        sim_sent = await bin_fetcher.fetch()
        assert sim_sent["ratios"]["BTCUSDT"]["long_percent"] == 75.0
        clock.reset_to_system_time()

        # Live fallback from fapi empty list -> dapi list
        mock_fetch = AsyncMock(
            side_effect=[
                [],
                [{"longAccount": "0.62", "shortAccount": "0.38", "longShortRatio": "1.63"}],
                [{"longAccount": "0.55", "shortAccount": "0.45", "longShortRatio": "1.22"}],
            ]
        )
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.sentiment.binance_sentiment.fetch_with_retry",
            new=mock_fetch,
        ):
            live_sent = await bin_fetcher.fetch()
        assert live_sent["ratios"]["BTCUSDT"]["long_short_ratio"] == 1.63
        assert live_sent["ratios"]["ETHUSDT"]["long_percent"] == pytest.approx(55.0)
    finally:
        clock.reset_to_system_time()
        await session.close()
        await engine.dispose()


# ---------------------------------------------------------------------------
# BPSStatsFetcher, MT5VIXFetcher, and Central Bank RSS Scrapers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_bps_stats_domain_allowlist_and_extraction():
    assert _is_official_domain("https://www.bps.go.id/pressrelease/2026") is True
    assert _is_official_domain("https://bi.go.id/id/statistik") is True
    assert _is_official_domain("https://evilbps.go.id/fake") is False
    assert _is_official_domain("https://bps.go.id.attacker.com/fake") is False
    assert _is_official_domain("javascript:alert(1)") is False

    fake_ws = SimpleNamespace(
        search=AsyncMock(
            side_effect=[
                {
                    "results": [
                        {"url": "https://untrusted-blog.com/news", "content": "Inflasi 9.9%"},
                        {"url": "https://www.bps.go.id/news", "title": "BPS", "content": "Inflasi YoY sebesar 2,45%."},
                    ]
                },
                {
                    "results": [
                        {
                            "url": "https://www.bi.go.id/trade",
                            "title": "BI",
                            "content": "Neraca perdagangan surplus 3.12 miliar dolar AS.",
                        }
                    ]
                },
            ]
        )
    )
    fetcher = BPSStatsFetcher()
    with patch("monika.infrastructure.data_ingestion.sources.web_search.WebSearchService", return_value=fake_ws):
        cpi = await fetcher.fetch_indonesia_inflation()
        trade = await fetcher.fetch_indonesia_trade_balance()

    assert cpi["status"] == "success"
    assert cpi["value_pct"] == 2.45
    assert cpi["is_synthetic"] is False
    assert trade["status"] == "success"
    assert trade["value_usd_billion"] == 3.12
    assert trade["surplus"] is True


@pytest.mark.asyncio
async def test_mt5_vix_fetcher_validates_prices_and_converts_broker_time(monkeypatch: pytest.MonkeyPatch):
    assert _is_valid_vix(18.5) is True
    assert _is_valid_vix(0.0) is False
    assert _is_valid_vix(-2.0) is False
    assert _is_valid_vix(math.nan) is False

    fake_mt5 = SimpleNamespace(
        TIMEFRAME_M5=5,
        terminal_info=lambda: SimpleNamespace(connected=True),
        symbol_info=lambda sym: SimpleNamespace(visible=True) if sym == "VOLX" else None,
        symbol_select=lambda sym, vis: True,
        symbol_info_tick=lambda sym: SimpleNamespace(last=21.75, time=1760544000),
        copy_rates_from_pos=lambda sym, tf, pos, count: None,
    )
    monkeypatch.setitem(sys.modules, "MetaTrader5", fake_mt5)
    with patch(
        "monika.infrastructure.brokers.mt5.broker_time.BrokerTimeResolver.resolve_offset_seconds", return_value=7200
    ):
        res = await MT5VIXFetcher.fetch_vix()

    assert res is not None
    val, ts = res
    assert val == 21.75
    assert ts == datetime.fromtimestamp(1760544000 - 7200, tz=timezone.utc)


@pytest.mark.asyncio
async def test_central_bank_rss_scrapers_parse_xxe_safe_and_ssrf_block():
    rss_xml = (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<rss version="2.0"><channel><item>'
        b"<title>Rate Statement</title>"
        b"<link>https://centralbank.example/stmt-1</link>"
        b"<pubDate>Thu, 15 Oct 2026 12:00:00 GMT</pubDate>"
        b"<description><![CDATA[<p>Policy rate held at 4.00%.</p>]]></description>"
        b"</item></channel></rss>"
    )
    xxe_payload = (
        b'<?xml version="1.0"?>'
        b'<!DOCTYPE foo [<!ENTITY secret SYSTEM "file:///etc/passwd">]>'
        b'<rss version="2.0"><channel><item>'
        b"<title>&secret; Decision</title>"
        b"<link>https://centralbank.example/stmt-2</link>"
        b"</item></channel></rss>"
    )

    for scraper_cls in (FedRssScraper, EcbRssScraper, BoeRssScraper, BojRssScraper, RbaRssScraper):
        scraper = scraper_cls()
        parsed = scraper.parse_xml_bytes(rss_xml, limit=5)
        assert len(parsed) == 1
        assert parsed[0].title == "Rate Statement"
        assert "Policy rate held at 4.00%." in parsed[0].summary
        assert parsed[0].timestamp == "2026-10-15T12:00:00Z"

        # Entities must never expand into local filesystem contents
        xxe_parsed = scraper.parse_xml_bytes(xxe_payload, limit=5)
        assert xxe_parsed == [] or "root:" not in xxe_parsed[0].title

        with pytest.raises(ScraperFetchError, match="SSRF guard"):
            await scraper.afetch_news(feed_url="http://127.0.0.1/feed.xml")
