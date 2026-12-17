from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from monika.infrastructure.data_ingestion.scrapers.social.twitter_watch import TwitterWatchScraper


def _setup_scraper_dirs(scraper: TwitterWatchScraper, tmp_path) -> None:
    scraper.session_dir = tmp_path
    scraper.rotation_state_file = tmp_path / "twitter_pool_state.json"
    scraper.quarantined_file = tmp_path / "twitter_quarantined.json"


def _make_playwright_twitter(
    *, page_url: str = "https://x.com/home", wait_side_effect: Any = None, eval_side_effect: Any = None
):
    injected_batches: list[list[dict[str, Any]]] = []
    clear_calls = {"count": 0}
    fake_page = MagicMock()
    fake_page.url = page_url
    fake_page.goto = AsyncMock()
    if wait_side_effect is not None:
        fake_page.wait_for_selector = AsyncMock(side_effect=wait_side_effect)
    else:
        fake_page.wait_for_selector = AsyncMock()
    fake_page.locator = MagicMock(return_value=MagicMock(count=AsyncMock(return_value=0)))
    if eval_side_effect is not None:
        fake_page.evaluate = AsyncMock(side_effect=eval_side_effect)
    else:
        fake_page.evaluate = AsyncMock(return_value=[])

    async def _add_cookies(batch: list[dict[str, Any]]) -> None:
        injected_batches.append(batch)

    async def _clear_cookies() -> None:
        clear_calls["count"] += 1

    fake_context = MagicMock()
    fake_context.add_init_script = AsyncMock()
    fake_context.route = AsyncMock()
    fake_context.clear_cookies = AsyncMock(side_effect=_clear_cookies)
    fake_context.add_cookies = AsyncMock(side_effect=_add_cookies)
    fake_context.new_page = AsyncMock(return_value=fake_page)
    fake_context.close = AsyncMock()
    fake_browser = MagicMock(new_context=AsyncMock(return_value=fake_context))

    class _Controller:
        @asynccontextmanager
        async def acquire_browser(self, priority: str = "normal"):
            yield fake_browser

    return _Controller(), fake_page, fake_context, injected_batches, clear_calls


class TestTwitterWatchScraper:
    def test_load_cookies_success(self, tmp_path):
        ctrl, _page, _ctx, injected_batches, clear_calls = _make_playwright_twitter(
            wait_side_effect=TimeoutError("no articles")
        )
        (tmp_path / "twitter_session_1.json").write_text('[{"name": "test", "value": "1"}]', encoding="utf-8")

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            tweets = scraper.fetch_latest_tweets()

        assert tweets == []
        assert clear_calls["count"] >= 2  # pre-attempt + finally
        primary_batch = injected_batches[0]
        assert any(
            c.get("name") == "test" and c.get("value") == "1" and c.get("domain") == ".x.com" for c in primary_batch
        )
        assert any(
            c.get("name") == "lang" and c.get("value") == "en" and c.get("domain") == ".x.com" for c in primary_batch
        )

    def test_load_cookies_forces_lang_en_and_normalizes_dict_and_list(self, tmp_path):
        # Dict format with lang=id -> list[dict] onto .x.com with lang=en
        ctrl, _page, _ctx, injected_batches, _clear = _make_playwright_twitter(
            wait_side_effect=TimeoutError("no articles")
        )
        dict_dir = tmp_path / "dict"
        dict_dir.mkdir()
        (dict_dir / "twitter_session_dict.json").write_text(
            '{"auth_token": "abc123xyz", "lang": "id"}', encoding="utf-8"
        )
        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, dict_dir)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper.fetch_latest_tweets()
        assert isinstance(injected_batches[0], list)
        assert any(c["name"] == "lang" and c["value"] == "en" and c["domain"] == ".x.com" for c in injected_batches[0])
        assert any(
            c["name"] == "auth_token" and c["value"] == "abc123xyz" and c["domain"] == ".x.com"
            for c in injected_batches[0]
        )

        # List format with lang=id and twitter.com domain -> .x.com and lang=en
        injected_batches.clear()
        list_dir = tmp_path / "list"
        list_dir.mkdir()
        (list_dir / "twitter_session_list.json").write_text(
            '[{"name": "lang", "value": "id", "domain": ".twitter.com"}]', encoding="utf-8"
        )
        _setup_scraper_dirs(scraper, list_dir)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper.fetch_latest_tweets()
        assert isinstance(injected_batches[0], list)
        assert injected_batches[0][0]["value"] == "en"
        assert injected_batches[0][0]["domain"] == ".x.com"

    def test_pick_session_no_sessions(self, tmp_path):
        ctrl, _page, _ctx, _batches, _clear = _make_playwright_twitter()
        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)

        with patch(
            "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            tweets = scraper.fetch_latest_tweets()
        assert tweets == []
        assert scraper.last_fetch_status == "no_articles"

    def test_pick_session_with_sessions_and_6h_quarantine_ttl(self, tmp_path):
        ctrl, _page, _ctx, _batches, _clear = _make_playwright_twitter(wait_side_effect=TimeoutError("no articles"))
        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)

        s1 = tmp_path / "twitter_session_1.json"
        s2 = tmp_path / "twitter_session_2.json"
        s3 = tmp_path / "twitter_session_3.json"
        s1.write_text('[{"name": "s1", "value": "1"}]', encoding="utf-8")
        s2.write_text('[{"name": "s2", "value": "2"}]', encoding="utf-8")
        s3.write_text('[{"name": "s3", "value": "3"}]', encoding="utf-8")

        now_utc = datetime.now(timezone.utc)
        scraper.quarantined_file.write_text(
            json.dumps(
                {
                    str(s1): (now_utc - timedelta(hours=1)).isoformat(),  # still quarantined (<6h)
                    str(s3): (now_utc - timedelta(hours=7)).isoformat(),  # expired (>6h), released
                }
            ),
            encoding="utf-8",
        )

        with patch(
            "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            scraper.fetch_latest_tweets()
        state = json.loads(scraper.rotation_state_file.read_text(encoding="utf-8"))
        assert str(s1) not in state["used"]
        assert str(s2) in state["used"] or str(s3) in state["used"]

    def test_fetch_latest_tweets_success(self, tmp_path, monkeypatch):
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        now_iso = datetime.now(timezone.utc).isoformat()
        art_html = f'''
        <article>
            <a href="/testuser/status/123456">Link</a>
            <time datetime="{now_iso}"></time>
            <div data-testid="User-Name"><span>@testuser</span></div>
            <div data-testid="tweetText">Hello world</div>
            <div data-testid="tweetPhoto"><img src="http://img.com/1.jpg"></div>
        </article>
        '''
        old_time = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        old_html = f'''
        <article>
            <a href="/testuser/status/111111">Link</a>
            <time datetime="{old_time}"></time>
        </article>
        '''

        ctrl, _page, _ctx, _batches, _clear = _make_playwright_twitter(
            eval_side_effect=[[art_html] + [old_html] * 6, None]
        )
        (tmp_path / "twitter_session_1.json").write_text('[{"name": "test", "value": "1"}]', encoding="utf-8")

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            tweets = scraper.fetch_latest_tweets()

        assert len(tweets) == 1
        assert tweets[0].username == "testuser"
        assert tweets[0].content == "Hello world"
        assert tweets[0].media_urls == ["http://img.com/1.jpg"]
        assert tweets[0].url == "https://x.com/testuser/status/123456"

    def test_fetch_latest_tweets_exits_on_time_budget(self, tmp_path):
        ctrl, _page, _ctx, _batches, _clear = _make_playwright_twitter()
        (tmp_path / "twitter_session_1.json").write_text('[{"name": "test", "value": "1"}]', encoding="utf-8")

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)
        ticks = iter([0.0, 70.0, 70.0])
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
                return_value=ctrl,
            ),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.time",
                SimpleNamespace(monotonic=lambda: next(ticks, 70.0)),
            ),
        ):
            tweets = scraper.fetch_latest_tweets()
        assert tweets == []

    def test_fetch_latest_tweets_exits_on_time_budget_in_article_loop(self, tmp_path):
        art_html = '<article><a href="/user/status/1">Link</a></article>'
        ctrl, _page, _ctx, _batches, _clear = _make_playwright_twitter(eval_side_effect=[[art_html, art_html]])
        (tmp_path / "twitter_session_1.json").write_text('[{"name": "test", "value": "1"}]', encoding="utf-8")

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)
        ticks = iter([0.0, 10.0, 70.0, 70.0, 70.0])
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
                return_value=ctrl,
            ),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.time",
                SimpleNamespace(monotonic=lambda: next(ticks, 70.0)),
            ),
        ):
            tweets = scraper.fetch_latest_tweets()
        assert tweets == []

    def test_fetch_latest_tweets_rotates_quarantines_and_clears_cookies_between_retries(self, tmp_path, monkeypatch):
        monkeypatch.setattr(asyncio, "sleep", AsyncMock())
        now_iso = datetime.now(timezone.utc).isoformat()
        good_html = f'''
        <article>
            <a href="/macro/status/999">Link</a>
            <time datetime="{now_iso}"></time>
            <div data-testid="User-Name"><span>@macro</span></div>
            <div data-testid="tweetText">Fed update</div>
        </article>
        '''
        old_iso = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        old_html = f'<article><a href="/macro/status/1">L</a><time datetime="{old_iso}"></time></article>'

        # Attempt 1 fails on wait_for_selector while page.url redirects to login -> quarantined + retry
        # Attempt 2 succeeds on wait_for_selector
        ctrl, fake_page, _ctx, _batches, clear_calls = _make_playwright_twitter(
            page_url="https://x.com/i/lists/123",
            wait_side_effect=[TimeoutError("timeout"), None],
            eval_side_effect=[[good_html] + [old_html] * 6, None],
        )
        fake_page.locator = MagicMock(
            side_effect=[
                MagicMock(count=AsyncMock(return_value=0)),  # before wait_for_selector attempt 1
                MagicMock(count=AsyncMock(return_value=1)),  # after wait_for_selector fail -> login wall
                MagicMock(count=AsyncMock(return_value=0)),  # before wait_for_selector attempt 2
            ]
        )

        s1 = tmp_path / "twitter_session_dead.json"
        s2 = tmp_path / "twitter_session_good.json"
        s1.write_text('[{"name": "auth_token", "value": "dead", "domain": ".twitter.com"}]', encoding="utf-8")
        s2.write_text('[{"name": "auth_token", "value": "good", "domain": ".twitter.com"}]', encoding="utf-8")

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)
        scraper.rotation_state_file.write_text(
            json.dumps({"available": [str(s1)], "used": [str(s2)]}), encoding="utf-8"
        )

        with patch(
            "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            tweets = scraper.fetch_latest_tweets()

        assert len(tweets) == 1
        assert tweets[0].content == "Fed update"
        assert clear_calls["count"] >= 3  # attempt 1 + attempt 2 + finally
        quarantined = json.loads(scraper.quarantined_file.read_text(encoding="utf-8"))
        assert isinstance(quarantined, dict)
        assert str(s1) in quarantined
        assert str(s2) not in quarantined

    def test_custom_quarantine_ttl_hours(self, tmp_path):
        import monika.infrastructure.data_ingestion.scrapers.social.twitter_watch as tw_mod

        tw_mod.set_default_twitter_quarantine_ttl_hours(12)
        try:
            default_ttl_scraper = TwitterWatchScraper()
            assert default_ttl_scraper._quarantine_ttl_seconds == 12 * 3600.0
        finally:
            tw_mod.set_default_twitter_quarantine_ttl_hours(6)

        custom_scraper = TwitterWatchScraper(quarantine_ttl_hours=2)
        _setup_scraper_dirs(custom_scraper, tmp_path)
        assert custom_scraper._quarantine_ttl_seconds == 2 * 3600.0

    def test_afetch_latest_tweets_handles_browser_memory_deferred(self, tmp_path):
        from monika.infrastructure.browser.playwright_controller import BrowserMemoryDeferredError

        s1 = tmp_path / "twitter_session_ok.json"
        s1.write_text('[{"name": "auth_token", "value": "good", "domain": ".twitter.com"}]', encoding="utf-8")

        class _DeferredCtrl:
            @asynccontextmanager
            async def acquire_browser(self, *, priority: str = "normal"):
                raise BrowserMemoryDeferredError("RAM below 350 MB")
                yield None

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)
        scraper.rotation_state_file.write_text(json.dumps({"available": [str(s1)], "used": []}), encoding="utf-8")
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
            return_value=_DeferredCtrl(),
        ):
            tweets = asyncio.run(scraper.afetch_latest_tweets())

        assert tweets == []
        assert scraper.last_fetch_status == "deferred_low_ram"

    def test_route_handler_blocks_stylesheets_and_telemetry(self, tmp_path):
        s1 = tmp_path / "twitter_session_ok.json"
        s1.write_text('[{"name": "auth_token", "value": "good", "domain": ".twitter.com"}]', encoding="utf-8")
        ctrl, _page, ctx, _batches, _clear = _make_playwright_twitter(wait_side_effect=TimeoutError("no articles"))
        captured_routes: list[Any] = []

        async def _capture_route(_pat: str, handler: Any) -> None:
            captured_routes.append(handler)

        ctx.route = AsyncMock(side_effect=_capture_route)
        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)
        scraper.rotation_state_file.write_text(json.dumps({"available": [str(s1)], "used": []}), encoding="utf-8")
        with patch(
            "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
            return_value=ctrl,
        ):
            asyncio.run(scraper.afetch_latest_tweets())
        assert len(captured_routes) == 1
        r_css = MagicMock(
            request=MagicMock(url="https://abs.twimg.com/app.css", resource_type="stylesheet"),
            abort=AsyncMock(),
            continue_=AsyncMock(),
        )
        r_tel = MagicMock(
            request=MagicMock(url="https://analytics.doubleclick.net/track", resource_type="xhr"),
            abort=AsyncMock(),
            continue_=AsyncMock(),
        )
        with patch(
            "monika.infrastructure.browser.playwright_controller.async_validate_request_url",
            AsyncMock(side_effect=lambda u: u),
        ):
            asyncio.run(captured_routes[0](r_css))
            asyncio.run(captured_routes[0](r_tel))
        r_css.abort.assert_not_awaited()
        r_css.continue_.assert_awaited_once()
        r_tel.abort.assert_awaited_once_with("blockedbyclient")

    def test_mask_session_filename_and_masked_logs(self, tmp_path, caplog):
        import logging
        from monika.infrastructure.data_ingestion.scrapers.social.twitter_watch import _mask_session_filename

        assert (
            _mask_session_filename("data/sessions/twitter_session_aswandarauf.json") == "twitter_session_***rauf.json"
        )
        assert _mask_session_filename("twitter_session_ok.json") == "twitter_session_***.json"
        assert _mask_session_filename("twitter_session_1234.json") == "twitter_session_***.json"
        assert _mask_session_filename("twitter_session_12345.json") == "twitter_session_***2345.json"
        assert _mask_session_filename("custom_acct.json") == "***acct.json"
        assert _mask_session_filename("foo.json") == "***.json"

        s1 = tmp_path / "twitter_session_aswandarauf.json"
        s1.write_text('[{"name": "auth_token", "value": "expired", "domain": ".twitter.com"}]', encoding="utf-8")
        ctrl, fake_page, _ctx, _batches, _clear = _make_playwright_twitter(
            page_url="https://x.com/i/flow/login", wait_side_effect=TimeoutError("no articles")
        )
        fake_page.url = "https://x.com/i/flow/login"
        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)
        scraper.rotation_state_file.write_text(json.dumps({"available": [str(s1)], "used": []}), encoding="utf-8")
        with (
            caplog.at_level(logging.INFO, logger="TradingAgent.TwitterScraper"),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.social.twitter_watch.get_playwright_browser_controller",
                return_value=ctrl,
            ),
        ):
            caplog.clear()
            asyncio.run(scraper.afetch_latest_tweets())
            asyncio.run(scraper.aclose(timeout=0.5))
        assert "aswandarauf" not in caplog.text
        assert "twitter_session_***rauf.json" in caplog.text
