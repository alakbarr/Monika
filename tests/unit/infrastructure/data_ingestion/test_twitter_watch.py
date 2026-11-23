import json
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from monika.infrastructure.data_ingestion.scrapers.social.twitter_watch import TwitterWatchScraper


def _setup_scraper_dirs(scraper: TwitterWatchScraper, tmp_path) -> None:
    scraper.session_dir = tmp_path
    scraper.rotation_state_file = tmp_path / "twitter_pool_state.json"
    scraper.quarantined_file = tmp_path / "twitter_quarantined.json"


def _make_fake_page():
    page = MagicMock()
    page.process_id = None
    page.url = "https://x.com/home"
    page.eles.return_value = []
    page.wait.ele_displayed.return_value = True
    return page


class TestTwitterWatchScraper:
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_load_cookies_success(self, mock_page_cls, _mock_opts, tmp_path):
        injected_cookies = []
        mock_page = _make_fake_page()
        mock_page.set.cookies.side_effect = lambda c: injected_cookies.append(c)
        mock_page.wait.ele_displayed.return_value = False
        mock_page_cls.return_value = mock_page

        (tmp_path / "twitter_session_1.json").write_text('[{"name": "test", "value": "1"}]', encoding="utf-8")

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)
        tweets = scraper.fetch_latest_tweets()

        assert tweets == []
        primary_batch = injected_cookies[0]
        assert any(c.get("name") == "test" and c.get("value") == "1" for c in primary_batch)
        assert any(c.get("name") == "lang" and c.get("value") == "en" for c in primary_batch)

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_load_cookies_forces_lang_en_from_id(self, mock_page_cls, _mock_opts, tmp_path):
        injected_cookies = []
        mock_page = _make_fake_page()
        mock_page.set.cookies.side_effect = lambda c: injected_cookies.append(c)
        mock_page.wait.ele_displayed.return_value = False
        mock_page_cls.return_value = mock_page

        # Dict format with lang=id
        dict_dir = tmp_path / "dict"
        dict_dir.mkdir()
        (dict_dir / "twitter_session_dict.json").write_text(
            '{"auth_token": "abc123xyz", "lang": "id"}', encoding="utf-8"
        )
        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, dict_dir)
        scraper.fetch_latest_tweets()
        assert isinstance(injected_cookies[0], dict)
        assert injected_cookies[0]["lang"] == "en"

        # List format with lang=id
        injected_cookies.clear()
        list_dir = tmp_path / "list"
        list_dir.mkdir()
        (list_dir / "twitter_session_list.json").write_text(
            '[{"name": "lang", "value": "id", "domain": ".x.com"}]', encoding="utf-8"
        )
        _setup_scraper_dirs(scraper, list_dir)
        scraper.fetch_latest_tweets()
        assert isinstance(injected_cookies[0], list)
        assert injected_cookies[0][0]["value"] == "en"

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_pick_session_no_sessions(self, mock_page_cls, _mock_opts, tmp_path):
        mock_page_cls.return_value = _make_fake_page()
        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)

        tweets = scraper.fetch_latest_tweets()
        assert tweets == []
        assert scraper.last_fetch_status == "no_articles"

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_pick_session_with_sessions(self, mock_page_cls, _mock_opts, tmp_path):
        mock_page = _make_fake_page()
        mock_page.wait.ele_displayed.return_value = False
        mock_page_cls.return_value = mock_page

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)

        s1 = tmp_path / "twitter_session_1.json"
        s2 = tmp_path / "twitter_session_2.json"
        s1.write_text('[{"name": "s1", "value": "1"}]', encoding="utf-8")
        s2.write_text('[{"name": "s2", "value": "2"}]', encoding="utf-8")
        scraper.quarantined_file.write_text(json.dumps([str(s1)]), encoding="utf-8")

        scraper.fetch_latest_tweets()
        state = json.loads(scraper.rotation_state_file.read_text(encoding="utf-8"))
        assert str(s2) in state["used"]
        assert str(s1) not in state["used"]

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_fetch_latest_tweets_no_session(self, mock_page_cls, _mock_opts, tmp_path):
        mock_page_cls.return_value = _make_fake_page()
        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)

        tweets = scraper.fetch_latest_tweets()
        assert tweets == []

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_fetch_latest_tweets_success(self, mock_page_cls, _mock_opts, tmp_path):
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page

        (tmp_path / "twitter_session_1.json").write_text('[{"name": "test", "value": "1"}]', encoding="utf-8")

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)

        mock_article = MagicMock()
        now_iso = datetime.now(timezone.utc).isoformat()
        mock_article.html = f'''
        <article>
            <a href="/testuser/status/123456">Link</a>
            <time datetime="{now_iso}"></time>
            <div data-testid="User-Name"><span>@testuser</span></div>
            <div data-testid="tweetText">Hello world</div>
            <div data-testid="tweetPhoto"><img src="http://img.com/1.jpg"></div>
        </article>
        '''

        old_time = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        mock_old = MagicMock()
        mock_old.html = f'''
        <article>
            <a href="/testuser/status/111111">Link</a>
            <time datetime="{old_time}"></time>
        </article>
        '''

        mock_page.eles.side_effect = [
            [],
            [mock_article, mock_old, mock_old, mock_old, mock_old, mock_old, mock_old],
        ]

        with patch("time.sleep"):
            tweets = scraper.fetch_latest_tweets()

        assert len(tweets) == 1
        assert tweets[0].username == "testuser"
        assert tweets[0].content == "Hello world"
        assert tweets[0].media_urls == ["http://img.com/1.jpg"]
        assert tweets[0].url == "https://x.com/testuser/status/123456"

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_fetch_latest_tweets_exits_on_time_budget(self, mock_page_cls, _mock_opts, tmp_path):
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page

        (tmp_path / "twitter_session_1.json").write_text('[{"name": "test", "value": "1"}]', encoding="utf-8")

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)

        with patch("time.monotonic", side_effect=[0.0, 70.0, 70.0]):
            tweets = scraper.fetch_latest_tweets()
            assert tweets == []

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_fetch_latest_tweets_exits_on_time_budget_in_article_loop(self, mock_page_cls, _mock_opts, tmp_path):
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page

        (tmp_path / "twitter_session_1.json").write_text('[{"name": "test", "value": "1"}]', encoding="utf-8")

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)

        mock_article = MagicMock()
        mock_article.html = '<article><a href="/user/status/1">Link</a></article>'
        mock_page.eles.side_effect = [
            [],
            [mock_article, mock_article],
        ]

        with patch("time.monotonic", side_effect=[0.0, 10.0, 70.0, 70.0, 70.0]):
            with patch("time.sleep"):
                tweets = scraper.fetch_latest_tweets()
                assert tweets == []

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_fetch_latest_tweets_rotates_and_quarantines_expired_session_after_wait(
        self, mock_page_cls, _mock_opts, tmp_path
    ):
        mock_page = _make_fake_page()
        mock_page.url = "https://x.com/i/lists/123"
        mock_page.wait.ele_displayed.side_effect = [False, True]
        mock_page_cls.return_value = mock_page

        s1 = tmp_path / "twitter_session_dead.json"
        s2 = tmp_path / "twitter_session_good.json"
        s1.write_text('[{"name": "auth_token", "value": "dead", "domain": ".twitter.com"}]', encoding="utf-8")
        s2.write_text('[{"name": "auth_token", "value": "good", "domain": ".twitter.com"}]', encoding="utf-8")

        scraper = TwitterWatchScraper()
        _setup_scraper_dirs(scraper, tmp_path)

        now_iso = datetime.now(timezone.utc).isoformat()
        mock_article = MagicMock()
        mock_article.html = f'''
        <article>
            <a href="/macro/status/999">Link</a>
            <time datetime="{now_iso}"></time>
            <div data-testid="User-Name"><span>@macro</span></div>
            <div data-testid="tweetText">Fed update</div>
        </article>
        '''
        old_iso = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        mock_old = MagicMock()
        mock_old.html = f'<article><a href="/macro/status/1">L</a><time datetime="{old_iso}"></time></article>'

        mock_page.eles.side_effect = [
            [],
            [MagicMock()],
            [],
            [mock_article] + [mock_old] * 6,
        ]

        # Seed rotation state so s1 is tried first deterministically
        scraper.rotation_state_file.write_text(
            json.dumps({"available": [str(s1)], "used": [str(s2)]}), encoding="utf-8"
        )

        with patch("time.sleep"):
            tweets = scraper.fetch_latest_tweets()

        assert len(tweets) == 1
        assert tweets[0].content == "Fed update"
        quarantined = json.loads(scraper.quarantined_file.read_text(encoding="utf-8"))
        assert str(s1) in quarantined
        assert str(s2) not in quarantined
