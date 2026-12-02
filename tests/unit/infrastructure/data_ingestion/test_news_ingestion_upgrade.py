from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import json
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.prefetch.news_digest import NewsDigestProcessor
from monika.application.analysis.prefetch.stage2_prefetcher import Stage2DataBundler
from monika.application.analysis.tools.handlers.macro import sentiment_commodities as macro_sc
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.scheduler.macro_data_scheduler import MacroDataScheduler
from monika.application.scheduler.scraper_runner import ScraperRunner
from monika.core.container import get_container
from monika.core.primitives.currency_tags import extract_currency_tags
from monika.domain.ports.notification_port import NotificationDeliveryResult
from monika.infrastructure.data_ingestion.scrapers.models import ScrapedNews, ScraperFetchError
from monika.infrastructure.data_ingestion.scrapers.news import rss_base
from monika.infrastructure.data_ingestion.scrapers.news.rss_actionforex import ActionForexRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_aljazeera import AlJazeeraRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_bis import BisRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_boe import BoeRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_boj import BojRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_dow_jones import DowJonesRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_ecb import EcbRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_fed import FedRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_financialjuice import FinancialJuiceRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_forexlive import ForexliveRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_investing import InvestingRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_marketwatch import MarketwatchRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_oil_energy import OilEnergyRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_rba import RbaRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_theblock import TheBlockRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_wsj import WsjRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.rss_zerohedge import ZeroHedgeRssScraper
from monika.infrastructure.data_ingestion.scrapers.news.tradingview_news import TradingViewNewsScraper
from monika.infrastructure.data_ingestion.scrapers.social import twitter_watch
from monika.infrastructure.data_ingestion.scrapers.social.telegram_osint import (
    DEFAULT_TELEGRAM_OSINT_CHANNELS,
    TelegramOsintScraper,
    _extract_title_and_summary,
    _normalize_channels,
    _parse_iso_datetime,
    _parse_telegram_channel_html,
)
from monika.infrastructure.data_ingestion.sources.stablecoin_liquidity import (
    DefiLlamaStablecoinFetcher,
    parse_defillama_stablecoins_payload,
)
from monika.infrastructure.database.adapters import _merge_currency_tags, scraped_news_to_model
from tests.conftest import create_mock_async_session


class TestTwitterDualDomUpgrade:
    def test_snowflake_to_utc_handles_synthetic_invalid_and_valid_ids(self) -> None:
        assert twitter_watch._snowflake_to_utc("not-digits") is None
        assert twitter_watch._snowflake_to_utc("12345") is None
        dt = twitter_watch._snowflake_to_utc("1995000000000000000")
        assert dt is not None and dt.tzinfo == timezone.utc and dt.year >= 2025

    def test_default_block_types_keeps_stylesheets_enabled(self) -> None:
        assert "stylesheet" not in twitter_watch.DEFAULT_BLOCK_TYPES

    def test_parse_twitter_article_html_legacy_and_tailwind_dom(self) -> None:
        now_dt = datetime.now(timezone.utc)
        cutoff = now_dt - timedelta(minutes=60)
        recent_iso = (now_dt - timedelta(minutes=10)).isoformat()
        legacy_html = (
            f'<article data-testid="tweet"><div>NewsCorp reposted</div>'
            f'<a href="/newscorp/status/1995000000000000001"><time datetime="{recent_iso}"></time></a>'
            f'<div data-testid="tweetText">Fed signals patience on policy rates.</div></article>'
        )
        t_leg, is_old_leg = twitter_watch._parse_twitter_article_html(legacy_html, cutoff_time=cutoff, seen_urls=set())
        assert is_old_leg is False and t_leg is not None
        assert t_leg.is_retweet is True
        assert t_leg.username == "newscorp"
        assert "Fed signals patience" in t_leg.content

        # New X Tailwind/Base-UI DOM: no data-testid, no <time>, recent snowflake timestamp + repost variant
        recent_ms = int((now_dt - timedelta(minutes=5)).timestamp() * 1000) - twitter_watch._TWITTER_EPOCH_MS
        recent_sf_id = str(recent_ms << 22)
        new_dom_html = (
            f'<article class="css-tailwind"><div>News reposted</div>'
            f'<a href="/WatcherGuru/status/{recent_sf_id}"><span>2m</span></a>'
            f'<div dir="auto" lang="en">JUST IN: US CPI cools faster than consensus estimate.</div></article>'
        )
        t_new, is_old_new = twitter_watch._parse_twitter_article_html(new_dom_html, cutoff_time=cutoff, seen_urls=set())
        assert is_old_new is False and t_new is not None
        assert t_new.is_retweet is True
        assert t_new.username == "watcherguru"
        assert "US CPI cools faster" in t_new.content

        # Overflow & year > 2090 snowflake timestamp + avatar element guard on doc[0]
        assert twitter_watch._snowflake_to_utc((9999999999999 << 22)) is None
        future_ms = int(datetime(2095, 1, 1, tzinfo=timezone.utc).timestamp() * 1000) - twitter_watch._TWITTER_EPOCH_MS
        assert twitter_watch._snowflake_to_utc(future_ms << 22) is None
        avatar_dom_html = (
            f'<article><div data-post-avatar="true">Avatar</div>'
            f'<a href="/WatcherGuru/status/{int(recent_sf_id) + 2}"></a>'
            f'<div dir="auto" class="whitespace-pre-wrap">Oil jumps on supply disruption headlines.</div></article>'
        )
        t_av, old_av = twitter_watch._parse_twitter_article_html(avatar_dom_html, cutoff_time=cutoff, seen_urls=set())
        assert old_av is False and t_av is not None and t_av.is_retweet is False

        # Pinned tweet in new DOM is filtered out cleanly
        pinned_dom_html = (
            f'<article class="css-tailwind"><div>Pinned</div>'
            f'<a href="/WatcherGuru/status/{int(recent_sf_id) + 1}"></a>'
            f'<div dir="auto" lang="en">Pinned announcement thread.</div></article>'
        )
        assert twitter_watch._parse_twitter_article_html(pinned_dom_html, cutoff_time=cutoff, seen_urls=set()) == (
            None,
            False,
        )

        # Malformed/empty DOM
        assert twitter_watch._parse_twitter_article_html("<div></div>", cutoff_time=cutoff, seen_urls=set()) == (
            None,
            False,
        )
        assert twitter_watch._parse_twitter_article_html("", cutoff_time=cutoff, seen_urls=set()) == (None, False)

    @pytest.mark.asyncio
    async def test_afetch_latest_tweets_sets_dom_parse_failed_when_articles_unparsed(
        self, tmp_path: object, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(twitter_watch, "DATA_DIR", tmp_path)

        class _FakePage:
            def __init__(self) -> None:
                self.url = "https://x.com/i/lists/123"
                self._eval_calls = 0

            async def goto(self, *a: object, **kw: object) -> None:
                return None

            async def wait_for_selector(self, *a: object, **kw: object) -> None:
                return None

            async def evaluate(self, script: str = "", *_a: object, **_kw: object) -> object:
                if "querySelectorAll('article')" in script:
                    return ["<article><div>unparsed widget</div></article>"]
                return None

        class _FakeCtx:
            def __init__(self) -> None:
                self._page = _FakePage()

            async def add_init_script(self, *_a: object, **_kw: object) -> None:
                return None

            async def route(self, *_a: object, **_kw: object) -> None:
                return None

            async def add_cookies(self, *_a: object, **_kw: object) -> None:
                return None

            async def new_page(self) -> _FakePage:
                return self._page

            async def clear_cookies(self) -> None:
                return None

            async def close(self) -> None:
                return None

        fake_browser = SimpleNamespace(new_context=AsyncMock(return_value=_FakeCtx()))
        fake_cm = MagicMock()
        fake_cm.__aenter__ = AsyncMock(return_value=fake_browser)
        fake_cm.__aexit__ = AsyncMock(return_value=False)
        fake_ctrl = MagicMock()
        fake_ctrl.acquire_browser = MagicMock(return_value=fake_cm)
        monkeypatch.setattr(twitter_watch, "get_playwright_browser_controller", lambda: fake_ctrl)

        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir(parents=True)
        (sess_dir / "twitter_session_acct1.json").write_text(
            json.dumps([{"name": "auth_token", "value": "tok"}]), encoding="utf-8"
        )

        scraper = twitter_watch.TwitterWatchScraper(list_url="https://x.com/i/lists/123")
        monkeypatch.setattr(scraper, "_is_login_wall", AsyncMock(return_value=False))
        tweets = await scraper.afetch_latest_tweets(max_age_minutes=360)
        assert tweets == []
        assert scraper.last_fetch_status == "dom_parse_failed"
        assert scraper.last_dom_articles_count > 0
        assert scraper.last_old_articles_count == 0


class TestRssBaseAndNewFeeds:
    def test_tzinfos_and_staleness_detector(self) -> None:
        dt_est = rss_base._parse_published_dt("Tue, 01 Dec 2026 10:30:00 EST")
        assert dt_est is not None and dt_est.tzinfo == timezone.utc and dt_est.hour == 15
        dt_naive = rss_base._parse_published_dt("2026-12-01T10:30:00")
        assert dt_naive is not None and dt_naive.tzinfo == timezone.utc
        assert rss_base._parse_published_dt("") is None
        assert rss_base._parse_published_dt("not a date") is None

        stale_scraper = rss_base.RssBaseScraper("stale_test", "https://example.com/rss", stale_threshold_days=14)
        stale_scraper.parse_xml_bytes(
            b"<rss><channel><item><title>Old</title><link>https://example.com/1</link>"
            b"<pubDate>Mon, 01 Jan 2024 00:00:00 GMT</pubDate></item></channel></rss>"
        )
        assert stale_scraper.is_stale_feed is True
        assert stale_scraper.last_newest_item_at is not None

        fresh_iso = datetime.now(timezone.utc).isoformat()
        stale_scraper.parse_xml_bytes(
            f"<rss><channel><item><title>New</title><link>https://example.com/2</link>"
            f"<pubDate>{fresh_iso}</pubDate></item></channel></rss>".encode("utf-8")
        )
        assert stale_scraper.is_stale_feed is False

    @pytest.mark.asyncio
    async def test_multi_feed_async_and_sync_dedup_and_error_branches(self, monkeypatch: pytest.MonkeyPatch) -> None:
        rss1 = b"<rss><channel><item><title>Story A</title><link>https://ex.com/a</link><pubDate>2026-12-01T12:00:00Z</pubDate></item></channel></rss>"
        rss2 = (
            b"<rss><channel>"
            b"<item><title>Story A Dup</title><link>https://ex.com/a</link></item>"
            b"<item><title>Story B</title><link>https://ex.com/b</link></item>"
            b"</channel></rss>"
        )

        async def _fake_fetch(url: str, **_kw: object) -> tuple[int, dict[str, str], bytes]:
            if url.endswith("/bad"):
                return 500, {}, b"err"
            return 200, {}, rss1 if url.endswith("/1") else rss2

        monkeypatch.setattr(
            rss_base.HttpClientFactory, "get_instance", lambda: SimpleNamespace(fetch_public_url=_fake_fetch)
        )
        multi = rss_base.RssBaseScraper(
            "multi",
            "https://example.com/1",
            extra_feed_urls=("https://example.com/2", "https://example.com/bad"),
        )
        items = await multi.afetch_news(limit=10)
        assert [i.url for i in items] == ["https://ex.com/a", "https://ex.com/b"]

        async def _all_fail(url: str, **_kw: object) -> tuple[int, dict[str, str], bytes]:
            return 500, {}, b"fail"

        monkeypatch.setattr(
            rss_base.HttpClientFactory, "get_instance", lambda: SimpleNamespace(fetch_public_url=_all_fail)
        )
        with pytest.raises(ScraperFetchError):
            await multi.afetch_news(limit=10)

        # Explicit feed_url overrides extra_feed_urls
        monkeypatch.setattr(
            rss_base.HttpClientFactory, "get_instance", lambda: SimpleNamespace(fetch_public_url=_fake_fetch)
        )
        single = await multi.afetch_news(limit=10, feed_url="https://example.com/1")
        assert len(single) == 1

        # Sync multi-feed path via feedparser mock
        calls: list[str] = []

        def _fake_fp(url: str, **_kw: object) -> SimpleNamespace:
            calls.append(url)
            if url.endswith("/bad"):
                return SimpleNamespace(status=500, bozo=1, bozo_exception=RuntimeError("fp err"), entries=[])
            if url.endswith("/1"):
                return SimpleNamespace(status=200, bozo=0, entries=[{"title": "Sync A", "link": "https://ex.com/sa"}])
            return SimpleNamespace(
                status=200,
                bozo=0,
                entries=[
                    {"title": "Sync A Dup", "link": "https://ex.com/sa"},
                    {"title": "Sync B", "link": "https://ex.com/sb"},
                ],
            )

        monkeypatch.setitem(sys.modules, "feedparser", SimpleNamespace(parse=_fake_fp))
        sync_items = multi.fetch_news(limit=10)
        assert [i.url for i in sync_items] == ["https://ex.com/sa", "https://ex.com/sb"]

        def _fp_all_fail(url: str, **_kw: object) -> SimpleNamespace:
            return SimpleNamespace(status=500, bozo=1, bozo_exception=RuntimeError("boom"), entries=[])

        monkeypatch.setitem(sys.modules, "feedparser", SimpleNamespace(parse=_fp_all_fail))
        assert multi.fetch_news(limit=10) == []

    def test_all_upgraded_and_new_rss_classes_instantiate_cleanly(self) -> None:
        classes = (
            DowJonesRssScraper,
            WsjRssScraper,
            MarketwatchRssScraper,
            InvestingRssScraper,
            FedRssScraper,
            ForexliveRssScraper,
            RbaRssScraper,
            EcbRssScraper,
            BoeRssScraper,
            BojRssScraper,
            FinancialJuiceRssScraper,
            OilEnergyRssScraper,
            BisRssScraper,
            ZeroHedgeRssScraper,
            AlJazeeraRssScraper,
            ActionForexRssScraper,
            TheBlockRssScraper,
        )
        seen_names: set[str] = set()
        for cls in classes:
            inst = cls()
            assert inst.feed_url.startswith("https://")
            assert inst.source_name not in seen_names
            seen_names.add(inst.source_name)
        assert len(OilEnergyRssScraper().extra_feed_urls) == 2
        assert len(InvestingRssScraper().extra_feed_urls) == 3


class TestComponent4TagsPrefilterTradingView:
    def test_merge_currency_tags_and_currency_tags_gaps(self) -> None:
        assert _merge_currency_tags("USD,EUR", "eur, XAU,  ") == "USD,EUR,XAU"
        assert _merge_currency_tags(None, None) == ""

        sn = ScrapedNews(
            title="Weekly Market Wrap",
            url="https://tradingview.com/news/1",
            source="TradingView",
            currency_tags_hint="XAU,USD",
        )
        model = scraped_news_to_model(sn)
        assert model.currency_tags == "XAU,USD"

        assert extract_currency_tags("Australian retail sales surprise") == "AUD"
        assert "JPY" in (extract_currency_tags("Japan finance minister warns on usdjpy") or "")
        assert extract_currency_tags("Strait of Hormuz tanker disruption spikes crude stockpiles") == "XTI"
        assert extract_currency_tags("") is None

    def test_macro_context_word_boundary_prefilter(self) -> None:
        proc = NewsDigestProcessor({})
        assert proc._is_potentially_relevant("", "") is False
        assert proc._is_potentially_relevant("FedEx driver delivered boiling soup for my wardrobe", "") is False
        assert proc._is_potentially_relevant("Enterprise software startup raises Series B on Nasdaq", "") is False
        assert proc._is_potentially_relevant("Japan finance minister warns on forex intervention", "") is True
        assert proc._is_potentially_relevant("Country threatens retaliatory strikes in Strait", "") is True

    @pytest.mark.asyncio
    async def test_tradingview_related_symbols_mapping_and_fallback_endpoints(
        self, tmp_path: object, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR",
            tmp_path,
        )
        assert TradingViewNewsScraper._map_related_symbols_to_tags([]) is None
        assert (
            TradingViewNewsScraper._map_related_symbols_to_tags(
                [
                    "",
                    {"symbol": "OANDA:XAUUSD"},
                    {"symbol": "TVC:USOIL"},
                    {"symbol": "BINANCE:BTCUSDT"},
                    {"symbol": "TVC:DXY"},
                    {"symbol": "FX:EURUSD"},
                ]
            )
            == "XAU,XTI,BTC,USD,EUR"
        )
        deduped = TradingViewNewsScraper._dedup_raw_items(
            [
                json.loads('"not-a-dict"'),
                {"title": "Older", "storyPath": "/news/old", "published": 100},
                {"title": "Dup", "storyPath": "/news/old", "published": 100},
                {"title": "Newer", "id": "n2", "published": 200},
                {},
            ]
        )
        assert len(deduped) == 2 and deduped[0]["title"] == "Newer"

        # Primary endpoints return 404/empty -> fallback returns item with relatedSymbols
        fallback_payload = {
            "items": [
                {
                    "title": "Bullion jumps cleanly",
                    "storyPath": "/news/xau-1",
                    "provider": {"name": "Dow Jones"},
                    "published": 1764600000,
                    "urgency": 2,
                    "relatedSymbols": [{"symbol": "OANDA:XAUUSD"}],
                }
            ]
        }

        def _fake_sync(url: str, **_kw: object) -> tuple[int, str, bytes]:
            if "category:forex" in url:
                return 200, "application/json", json.dumps(fallback_payload).encode("utf-8")
            if "symbol:" in url:
                raise RuntimeError("transient primary error")
            return 404, "text/plain", b""

        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.fetch_public_url_sync",
            side_effect=_fake_sync,
        ):
            tv = TradingViewNewsScraper()
            res = tv.fetch_news(limit=5)
        assert len(res) == 1
        assert res[0].currency_tags_hint == "XAU"
        assert res[0].source == "Dow Jones"

        # Fallback failure branch in sync fallback loop
        def _fake_sync_all_fail(url: str, **_kw: object) -> tuple[int, str, bytes]:
            if "category:forex" in url:
                raise RuntimeError("fb error")
            return 500, "text/plain", b""

        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.fetch_public_url_sync",
            side_effect=_fake_sync_all_fail,
        ):
            assert TradingViewNewsScraper().fetch_news(limit=5) == []


class TestTelegramOsintScraper:
    def test_helpers_and_html_parsing(self) -> None:
        assert _normalize_channels(["@clashreport", "clashreport", "bad!", "OSINTdefender"]) == (
            "clashreport",
            "OSINTdefender",
        )
        assert _parse_iso_datetime("") is None
        assert _parse_iso_datetime("bad") is None
        assert _parse_iso_datetime("2026-12-01T10:00:00") == datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        assert _extract_title_and_summary("   ") == ("   ", "   ")
        assert _extract_title_and_summary("JUST IN:\nFed holds rates steady") == (
            "JUST IN: Fed holds rates steady",
            "JUST IN:\nFed holds rates steady",
        )
        assert _parse_telegram_channel_html("", "clashreport", max_age_minutes=60) == []

        now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        fresh_iso = (now - timedelta(minutes=15)).isoformat()
        old_iso = (now - timedelta(hours=10)).isoformat()
        html = f"""
        <div class="tgme_widget_message_service"><div>Joined</div></div>
        <div class="tgme_widget_message"><div>No text node</div></div>
        <div class="tgme_widget_message"><div class="tgme_widget_message_text">short</div></div>
        <div class="tgme_widget_message"><div class="tgme_widget_message_text">Missing time element headline here</div></div>
        <div class="tgme_widget_message"><div class="tgme_widget_message_text">Too old headline from ten hours ago</div><time datetime="{old_iso}"></time></div>
        <div class="tgme_widget_message"><div class="tgme_widget_message_text">Missing URL headline without data-post</div><time datetime="{fresh_iso}"></time></div>
        <div class="tgme_widget_message" data-post="clashreport/9001">
            <div class="tgme_widget_message_text">BREAKING: Strait shipping lane disruption reported</div>
            <time datetime="{fresh_iso}"></time>
        </div>
        <div class="tgme_widget_message" data-post="clashreport/9001">
            <div class="tgme_widget_message_text">Duplicate post id should be skipped cleanly</div>
            <time datetime="{fresh_iso}"></time>
        </div>
        """
        items = _parse_telegram_channel_html(html, "clashreport", max_age_minutes=360, now=now)
        assert len(items) == 1
        assert items[0].url == "https://t.me/clashreport/9001"
        assert items[0].source == "Telegram (clashreport)"
        assert "Strait shipping lane" in items[0].title

        # Exception during lxml parse (invalid XML null bytes or patched)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.social.telegram_osint.lxml_html.fromstring",
            side_effect=ValueError("bad"),
        ):
            assert _parse_telegram_channel_html("<html></html>", "clashreport", max_age_minutes=60, now=now) == []

    @pytest.mark.asyncio
    async def test_fetch_partial_all_fail_dedup_and_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        fresh_iso = datetime.now(timezone.utc).isoformat()
        ok_html = (
            f'<div class="tgme_widget_message"><div class="tgme_widget_message_text">ECB official warns inflation risks remain elevated</div>'
            f'<time datetime="{fresh_iso}"></time>'
            f'<a class="tgme_widget_message_date" href="https://t.me/WatcherGuru/1"></a></div>'
        ).encode("utf-8")

        async def _partial_fetch(url: str, **_kw: object) -> tuple[int, dict[str, str], bytes]:
            if "clashreport" in url:
                raise RuntimeError("timeout")
            if "OSINTdefender" in url:
                return 503, {}, b""
            return 200, {}, ok_html

        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.social.telegram_osint.HttpClientFactory.get_instance",
            lambda: SimpleNamespace(fetch_public_url=_partial_fetch),
        )
        with TelegramOsintScraper(channels=list(DEFAULT_TELEGRAM_OSINT_CHANNELS)) as sc:
            assert _parse_iso_datetime("2026-12-01T10:00:00Z") == datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)

            async def _async_dedup(urls: object) -> set[str]:
                return set()

            res = await sc.afetch_news(limit=5, url_dedup_fn=_async_dedup)
            assert len(res) == 1 and res[0].source == "Telegram (WatcherGuru)"
            assert await sc.afetch_news(limit=5) != []
            assert sc.fetch_news(limit=5, url_dedup_fn=lambda _u: {"https://t.me/WatcherGuru/1"}) == []

            # Closed returns [] immediately (async & sync)
            sc.close()
            assert await sc.afetch_news(limit=5) == []
            assert sc.fetch_news(limit=5) == []

        # Sync wrapper and limit<=0
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.social.telegram_osint.HttpClientFactory.get_instance",
            lambda: SimpleNamespace(fetch_public_url=_partial_fetch),
        )
        sc_sync = TelegramOsintScraper(channels=["WatcherGuru"])
        assert sc_sync.fetch_news(limit=0) == []

        async def _all_fail(*_a: object, **_kw: object) -> tuple[int, dict[str, str], bytes]:
            return 500, {}, b""

        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.social.telegram_osint.HttpClientFactory.get_instance",
            lambda: SimpleNamespace(fetch_public_url=_all_fail),
        )
        assert await sc_sync.afetch_news(raise_on_error=False) == []
        with pytest.raises(ScraperFetchError):
            await sc_sync.afetch_news(raise_on_error=True)


class TestDefiLlamaStablecoinLiquidity:
    def test_parse_payload_regimes_and_fail_closed_validation(self) -> None:
        assert "error" in parse_defillama_stablecoins_payload("not-dict")
        assert "error" in parse_defillama_stablecoins_payload({"peggedAssets": []})
        assert "error" in parse_defillama_stablecoins_payload(
            {
                "peggedAssets": [
                    "skip",
                    {"circulating": {"peggedUSD": float("nan")}},
                    {"circulating": {"peggedUSD": True}},
                ]
            }
        )

        # Regimes
        def _payload(cur: float, prev_d: float, prev_w: float) -> dict[str, object]:
            return {
                "peggedAssets": [
                    {
                        "symbol": "USDT",
                        "circulating": {"peggedUSD": cur},
                        "circulatingPrevDay": {"peggedUSD": prev_d},
                        "circulatingPrevWeek": {"peggedUSD": prev_w},
                    },
                    {"symbol": "ZERO", "circulating": {"peggedUSD": 0}},
                ]
            }

        assert parse_defillama_stablecoins_payload(_payload(102e9, 101e9, 100e9))["liquidity_regime"] == "expanding"
        assert (
            parse_defillama_stablecoins_payload(_payload(100.5e9, 100e9, 100e9))["liquidity_regime"] == "mild_expansion"
        )
        assert parse_defillama_stablecoins_payload(_payload(98e9, 99e9, 100e9))["liquidity_regime"] == "contracting"
        assert (
            parse_defillama_stablecoins_payload(_payload(99.5e9, 100e9, 100e9))["liquidity_regime"]
            == "mild_contraction"
        )
        no_prev = parse_defillama_stablecoins_payload(_payload(100e9, 0.0, 0.0))
        assert no_prev["liquidity_regime"] == "neutral" and no_prev["change_7d_pct"] is None
        small_move = parse_defillama_stablecoins_payload(_payload(100.1e9, 100e9, 100e9))
        assert small_move["liquidity_regime"] == "neutral"

    @pytest.mark.asyncio
    async def test_fetcher_is_stale_errors_and_persist(self, monkeypatch: pytest.MonkeyPatch) -> None:
        assert await DefiLlamaStablecoinFetcher(None).is_stale() is True

        sess = create_mock_async_session()
        sess.execute = AsyncMock(
            side_effect=[
                SimpleNamespace(scalar_one_or_none=lambda: None),
                SimpleNamespace(scalar_one_or_none=lambda: datetime.now(timezone.utc) - timedelta(hours=1)),
            ]
        )
        fetcher = DefiLlamaStablecoinFetcher(sess)
        assert await fetcher.is_stale() is True
        assert await fetcher.is_stale(max_age_hours=6.0) is False

        # Request error, HTTP error, bad JSON, payload error, and success upsert
        seq: list[Exception | tuple[int, dict[str, str], bytes]] = [
            RuntimeError("net"),
            (503, {}, b""),
            (200, {}, b"{bad-json"),
            (200, {}, b'{"peggedAssets": []}'),
            (
                200,
                {},
                json.dumps(
                    {
                        "peggedAssets": [
                            {
                                "symbol": "USDT",
                                "circulating": {"peggedUSD": 120e9},
                                "circulatingPrevDay": {"peggedUSD": 119e9},
                                "circulatingPrevWeek": {"peggedUSD": 118e9},
                            }
                        ]
                    }
                ).encode("utf-8"),
            ),
        ]

        async def _fake_fetch(*_a: object, **_kw: object) -> tuple[int, dict[str, str], bytes]:
            nxt = seq.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            return nxt

        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.sources.stablecoin_liquidity.HttpClientFactory.get_instance",
            lambda: SimpleNamespace(fetch_public_url=_fake_fetch),
        )
        assert "error" in await fetcher.fetch()
        assert "error" in await fetcher.fetch()
        assert "error" in await fetcher.fetch()
        assert "error" in await fetcher.fetch()

        with (
            patch(
                "monika.infrastructure.data_ingestion.sources.stablecoin_liquidity.SystemConfig.upsert",
                new_callable=AsyncMock,
            ) as mock_upsert,
            patch(
                "monika.infrastructure.data_ingestion.sources.stablecoin_liquidity.safe_commit", new_callable=AsyncMock
            ) as mock_commit,
        ):
            ok = await fetcher.fetch()
        assert ok["liquidity_regime"] == "expanding"
        mock_upsert.assert_awaited_once()
        mock_commit.assert_awaited_once()

        # Fetch with session=None skips persistence cleanly
        no_db_body = json.dumps(
            {
                "peggedAssets": [
                    {
                        "symbol": "USDT",
                        "circulating": {"peggedUSD": 120e9},
                        "circulatingPrevDay": {"peggedUSD": 119e9},
                        "circulatingPrevWeek": {"peggedUSD": 118e9},
                    }
                ]
            }
        ).encode("utf-8")

        async def _ok_once(*_a: object, **_kw: object) -> tuple[int, dict[str, str], bytes]:
            return 200, {}, no_db_body

        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.sources.stablecoin_liquidity.HttpClientFactory.get_instance",
            lambda: SimpleNamespace(fetch_public_url=_ok_once),
        )
        no_db_res = await DefiLlamaStablecoinFetcher(None).fetch()
        assert no_db_res["liquidity_regime"] == "expanding"

    @pytest.mark.asyncio
    async def test_handler_and_scheduler_and_stage2_eth_wiring(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # 1. Cached SystemConfig hit vs parse error -> live fallback -> exception -> unavailable
        store = MagicMock()
        store.get_system_config_value = AsyncMock(
            side_effect=[
                json.dumps({"total_supply_usd": 1e11, "liquidity_regime": "expanding"}),
                "{bad-json",
                None,
                None,
            ]
        )
        runtime_port = MagicMock()
        runtime_port.create_data_fetcher.side_effect = [
            SimpleNamespace(fetch=AsyncMock(return_value={"total_supply_usd": 1.1e11})),
            SimpleNamespace(fetch=AsyncMock(return_value={"error": "upstream down"})),
            RuntimeError("port err"),
        ]
        monkeypatch.setattr(macro_sc, "_market_store", lambda: store)
        monkeypatch.setattr(macro_sc, "_runtime_port", lambda: runtime_port)

        r1 = await macro_sc.handle_get_stablecoin_liquidity({}, session=object())
        assert r1["liquidity_regime"] == "expanding"
        r2 = await macro_sc.handle_get_stablecoin_liquidity({}, session=object())
        assert r2["total_supply_usd"] == 1.1e11
        r3 = await macro_sc.handle_get_stablecoin_liquidity({}, session=object())
        assert r3["error"] == "upstream down"
        r4 = await macro_sc.handle_get_stablecoin_liquidity({}, session=object())
        assert r4["status"] == "unavailable"

        # 2. ScraperRunner: dom_parse_failed, telegram_osint, and RSS stale threshold warning
        warnings_sent: list[str] = []

        class _TestNotifPort:
            def __init__(self, *, fail_warn: bool = False) -> None:
                self.fail_warn = fail_warn

            @property
            def notifier(self) -> object:
                return self

            async def send_info(self, message: str) -> NotificationDeliveryResult:
                return NotificationDeliveryResult(delivered=True)

            async def send_markdown(self, message: str) -> NotificationDeliveryResult:
                return NotificationDeliveryResult(delivered=True)

            async def send_warning(self, message: str) -> NotificationDeliveryResult:
                if self.fail_warn:
                    raise RuntimeError("notify down")
                warnings_sent.append(message)
                return NotificationDeliveryResult(delivered=True)

            async def send_critical(self, message: str) -> NotificationDeliveryResult:
                return NotificationDeliveryResult(delivered=True)

            async def send_proposal(self, message: str, *, analysis_id: object = None) -> NotificationDeliveryResult:
                return NotificationDeliveryResult(delivered=True)

            async def send_cycle_summary(self, summary: object) -> NotificationDeliveryResult:
                return NotificationDeliveryResult(delivered=True)

            async def flush_outbox(self) -> int:
                return 0

            def create_notifier(self) -> object:
                return self

            def get_notifier_factory(self) -> object:
                return type(self)

        class _TestIngestionPort:
            def __init__(self) -> None:
                self.macro_fn: Callable[..., object] = lambda *_a, **_kw: MagicMock()
                self.news_fn: Callable[..., object] = lambda src, **_kw: (
                    _FailDomTwitter() if src == "twitter" else stub_tg
                )
                self.rss_list: list[tuple[str, object]] = [
                    ("wsj", lambda: _StaleRss() if rss_mode["stale"] else _FreshRss())
                ]

            def create_macro_fetcher(self, source_name: str, tx: object, *, settings: object = None) -> object:
                return self.macro_fn(source_name, tx, settings=settings)

            def create_calendar_scraper(self, source: str, **_kw: object) -> object:
                return object()

            def fetch_forexfactory_direct(self, **_kw: object) -> list[object]:
                return []

            async def afetch_forexfactory_direct(self, **_kw: object) -> list[object]:
                return []

            def create_news_scraper(self, source: str, **kw: object) -> object:
                return self.news_fn(source, **kw)

            def list_rss_scraper_factories(self, enabled_sources: object) -> list[tuple[str, object]]:
                return list(self.rss_list)

            def kill_scraper_process_tree(self, pid: int) -> None:
                return None

        class _FailDomTwitter:
            had_rendered_articles = True
            last_fetch_status = "dom_parse_failed"

            async def afetch_latest_tweets(self, **_kw: object) -> list[object]:
                return []

        class _StaleRss:
            is_stale_feed = True

            async def afetch_news(self, **_kw: object) -> list[object]:
                return []

        class _FreshRss:
            is_stale_feed = False

            async def afetch_news(self, **_kw: object) -> list[object]:
                return []

        class _StubTg:
            async def afetch_news(self, **_kw: object) -> list[ScrapedNews]:
                return [ScrapedNews("B", "https://t.me/w/1", "TG")]

        stub_tg = _StubTg()
        rss_mode = {"stale": True}
        stub_port = _TestIngestionPort()
        get_container().register("notification_port", _TestNotifPort())
        get_container().register("scheduler_ingestion_port", stub_port)

        runner = ScraperRunner(
            {
                "scraping": {
                    "consecutive_failure_alert": 2,
                    "sources": {"telegram_osint": {"enabled": True, "channels": ["WatcherGuru"]}},
                }
            }
        )
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = create_mock_async_session()
        try:
            with (
                patch("monika.application.scheduler.scraper_runner.get_session", return_value=mock_ctx),
                patch("monika.application.scheduler.scraper_runner.batch_save_tweets", AsyncMock(return_value=0)),
                patch("monika.application.scheduler.scraper_runner.batch_save_news", AsyncMock(return_value=1)),
            ):
                with pytest.raises(RuntimeError, match="dom_parse_failed|parsed 0 tweets"):
                    await runner._fetch_twitter()
                tg_res = await runner._fetch_telegram_osint()
                assert tg_res == {"saved": 1}

                await runner._run_rss_scrapers()
                await runner._run_rss_scrapers()
                assert len(warnings_sent) == 1
                rss_mode["stale"] = False
                await runner._run_rss_scrapers()
                assert "rss_wsj" not in runner._consecutive_stale

            # 3. Stage2DataBundler ETHUSD exercises stablecoin_liquidity path + stage2_report end-to-end
            bundler = Stage2DataBundler(create_mock_async_session(), {})

            async def _fake_exec(name: str, _args: object) -> dict[str, object]:
                if name == "get_stablecoin_liquidity":
                    return {"total_supply_billions": 200.0, "liquidity_regime": "expanding"}
                return {"error": "skip"}

            with (
                patch.object(bundler.executor, "execute", side_effect=_fake_exec),
                patch(
                    "monika.application.validation.data_validator.validate_data_freshness",
                    new_callable=AsyncMock,
                    return_value={"ready": True, "warnings": []},
                ),
                patch(
                    "monika.application.validation.data_temporal_validator.DataTemporalValidator.validate_and_warn",
                    new_callable=AsyncMock,
                    return_value="",
                ),
                patch(
                    "monika.application.services.technical_indicator_service.TechnicalIndicatorService.compute_multi_tf_workspace_summary",
                    new_callable=AsyncMock,
                    return_value={"primary_timeframe": "H4"},
                ),
                patch(
                    "monika.application.analysis.calculators.confluence_calculator.calculate_confluence",
                    new_callable=AsyncMock,
                    return_value={"buy_potential_score": 5, "sell_potential_score": 2, "reference_price": 3000.0},
                ),
            ):
                report_text, bundle_data = await bundler.fetch_bundle("ETHUSD")
            assert "STABLECOIN LIQUIDITY" in report_text
            assert "get_stablecoin_liquidity" in report_text
            assert bundle_data["stablecoin_liquidity"]["liquidity_regime"] == "expanding"

            # 4. MacroDataScheduler cached_fresh_6h, missing is_stale, live refresh, and exception branches on Step 17
            sched = MacroDataScheduler({})
            sc_fresh = SimpleNamespace(is_stale=AsyncMock(return_value=False), fetch=AsyncMock())
            stub_port.macro_fn = lambda src, *_a, **_kw: sc_fresh if src == "stablecoin_liquidity" else MagicMock()
            with patch("monika.application.scheduler.macro_data_scheduler.get_session", return_value=mock_ctx):
                sched_res = await sched.refresh_macro_data()
            assert sched_res["stablecoin_liquidity"] == {"status": "cached_fresh_6h"}
            sc_fresh.fetch.assert_not_awaited()

            sc_no_stale = SimpleNamespace(fetch=AsyncMock(return_value={"liquidity_regime": "neutral"}))
            stub_port.macro_fn = lambda src, *_a, **_kw: sc_no_stale if src == "stablecoin_liquidity" else MagicMock()
            with patch("monika.application.scheduler.macro_data_scheduler.get_session", return_value=mock_ctx):
                sched_res2 = await sched.refresh_macro_data()
            assert sched_res2["stablecoin_liquidity"] == {"liquidity_regime": "neutral"}

            def _raise_sc(*_a: object, **_kw: object) -> object:
                raise RuntimeError("sc err")

            stub_port.macro_fn = _raise_sc
            with patch("monika.application.scheduler.macro_data_scheduler.get_session", return_value=mock_ctx):
                sched_res3 = await sched.refresh_macro_data()
            assert "sc err" in sched_res3["stablecoin_liquidity"]["error"]
        finally:
            ensure_infra_ports_registered()

    @pytest.mark.asyncio
    async def test_close_remaining_edge_branches(self, tmp_path: object, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR",
            tmp_path,
        )
        # TradingView edge branches in _parse_api_items and sync/async fallback loops
        assert TradingViewNewsScraper._parse_api_items([]) == []
        assert TradingViewNewsScraper._parse_api_items({"items": ["skip", {"title": ""}]}) == []

        fb_payload = json.dumps({"items": [{"title": "Async TV Fallback", "storyPath": "/news/fb1"}]}).encode("utf-8")

        def _sync_empty_then_fb(url: str, **_kw: object) -> tuple[int, str, bytes]:
            if "category:forex" in url:
                return 200, "application/json", b'{"items": []}'
            if "headlines" in url:
                return 200, "application/json", fb_payload
            return 200, "application/json", b'{"items": []}'

        with patch(
            "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.fetch_public_url_sync",
            side_effect=_sync_empty_then_fb,
        ):
            res_fb = TradingViewNewsScraper().fetch_news(limit=5)
        assert len(res_fb) == 1 and res_fb[0].title == "Async TV Fallback"

        async def _async_fb(url: str, **_kw: object) -> tuple[int, str, bytes]:
            if "category:forex" in url:
                return 200, "application/json", fb_payload
            return 200, "application/json", b'{"items": []}'

        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.HttpClientFactory.get_instance",
            lambda: SimpleNamespace(fetch_public_url=_async_fb),
        )
        res_afb = await TradingViewNewsScraper().afetch_news(limit=5)
        assert len(res_afb) == 1 and res_afb[0].title == "Async TV Fallback"

        # handle_get_stablecoin_liquidity remaining branches (session=None, cached error payload, non-dict live_data)
        store = MagicMock()
        store.get_system_config_value = AsyncMock(return_value=json.dumps({"error": "bad cached"}))
        runtime_port = MagicMock()
        runtime_port.create_data_fetcher.side_effect = [
            SimpleNamespace(fetch=AsyncMock(return_value=None)),
            SimpleNamespace(fetch=AsyncMock(return_value=None)),
        ]
        monkeypatch.setattr(macro_sc, "_market_store", lambda: store)
        monkeypatch.setattr(macro_sc, "_runtime_port", lambda: runtime_port)
        assert (await macro_sc.handle_get_stablecoin_liquidity({}, session=None))["status"] == "unavailable"
        assert (await macro_sc.handle_get_stablecoin_liquidity({}, session=object()))["status"] == "unavailable"

        # rss_base single-feed fallback loop (async + sync) & sync published freshness timestamp
        fb_xml = b"<rss><channel><item><title>FB Story</title><link>https://ex.com/fb</link></item></channel></rss>"

        async def _fb_rss(url: str, **_kw: object) -> tuple[int, dict[str, str], bytes]:
            if "primary" in url:
                return 500, {}, b"err"
            return 200, {}, fb_xml

        monkeypatch.setattr(
            rss_base.HttpClientFactory, "get_instance", lambda: SimpleNamespace(fetch_public_url=_fb_rss)
        )
        fb_scraper = rss_base.RssBaseScraper("fb_test", "https://ex.com/primary", fallback_urls=("https://ex.com/fb",))
        assert len(await fb_scraper.afetch_news(limit=5)) == 1

        def _fp_fb(url: str, **_kw: object) -> SimpleNamespace:
            if "primary" in url:
                return SimpleNamespace(status=500, bozo=0, entries=[])
            return SimpleNamespace(
                status=200,
                bozo=0,
                entries=[
                    {"title": "Sync FB", "link": "https://ex.com/fb1", "published": "Tue, 01 Dec 2026 10:30:00 EST"}
                ],
            )

        monkeypatch.setitem(sys.modules, "feedparser", SimpleNamespace(parse=_fp_fb))
        assert len(fb_scraper.fetch_news(limit=5)) == 1 and fb_scraper.last_newest_item_at is not None

        # Single-feed + all fallback_urls fail (async raises ScraperFetchError, sync returns [])
        async def _all_fb_fail(*_a: object, **_kw: object) -> tuple[int, dict[str, str], bytes]:
            return 500, {}, b"err"

        monkeypatch.setattr(
            rss_base.HttpClientFactory, "get_instance", lambda: SimpleNamespace(fetch_public_url=_all_fb_fail)
        )
        with pytest.raises(ScraperFetchError):
            await fb_scraper.afetch_news(limit=5)
        monkeypatch.setitem(
            sys.modules,
            "feedparser",
            SimpleNamespace(parse=lambda *_a, **_kw: SimpleNamespace(status=500, bozo=0, entries=[])),
        )
        assert fb_scraper.fetch_news(limit=5) == []

        # MacroContextComponent._is_potentially_relevant leader+hotspot, diplomacy, and high-impact branches
        proc = NewsDigestProcessor({})
        assert proc._is_potentially_relevant("Trump meets Putin in summit on Iran", "") is True
        assert proc._is_potentially_relevant("Bilateral diplomatic accord signed", "") is True
        assert proc._is_potentially_relevant("Quantitative tightening accelerates at central bank", "") is True

        # ScraperRunner sync telegram_osint, run_all telegram_osint, and _send_rss_warning exception safety
        class _SyncTg:
            def fetch_news(self, **_kw: object) -> list[ScrapedNews]:
                return [ScrapedNews("S", "https://t.me/w/2", "TG")]

        class _SyncTgPort:
            def create_macro_fetcher(self, *_a: object, **_kw: object) -> object:
                return MagicMock()

            def create_calendar_scraper(self, *_a: object, **_kw: object) -> object:
                return object()

            def fetch_forexfactory_direct(self, **_kw: object) -> list[object]:
                return []

            async def afetch_forexfactory_direct(self, **_kw: object) -> list[object]:
                return []

            def create_news_scraper(self, source: str, **_kw: object) -> object:
                return _SyncTg()

            def list_rss_scraper_factories(self, _e: object) -> list[tuple[str, object]]:
                return []

            def kill_scraper_process_tree(self, pid: int) -> None:
                return None

        runner_sync = ScraperRunner(
            {
                "trading": {"schedule": {"scraper_stagger_seconds": 0}},
                "scraping": {
                    "sources": {
                        "telegram_osint": {"enabled": True},
                        "investing_calendar": {"enabled": False},
                        "tradingview": {"enabled": False},
                        "kitco": {"enabled": False},
                        "cme_fedwatch": {"enabled": False},
                        "twitter": {"enabled": False},
                    }
                },
            }
        )
        mock_ctx = AsyncMock()
        mock_ctx.__aenter__.return_value = create_mock_async_session()
        get_container().register("scheduler_ingestion_port", _SyncTgPort())
        try:
            with (
                patch("monika.application.scheduler.scraper_runner.get_session", return_value=mock_ctx),
                patch("monika.application.scheduler.scraper_runner.batch_save_news", AsyncMock(return_value=1)),
                patch("asyncio.sleep", AsyncMock()),
            ):
                all_res = await runner_sync.run_all()
            assert all_res["telegram_osint"] == {"saved": 1}

            class _BoomNotifPort:
                @property
                def notifier(self) -> object:
                    return self

                async def send_warning(self, _msg: str) -> object:
                    raise RuntimeError("notify down")

            get_container().register("notification_port", _BoomNotifPort())
            await runner_sync._send_rss_warning("test alert")
        finally:
            ensure_infra_ports_registered()
