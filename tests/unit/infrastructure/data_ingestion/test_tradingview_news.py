import json
import os
import socket
from unittest.mock import MagicMock, patch

from monika.infrastructure.data_ingestion.scrapers.news.tradingview_news import TradingViewNewsScraper


def _make_fake_page():
    page = MagicMock()
    page.process_id = None
    page.html = ""
    page.wait.ele_displayed.return_value = True
    return page


def _fake_getaddrinfo(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]


class TestTradingViewNewsScraper:
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("monika.core.security.ssrf_guard.socket.getaddrinfo", side_effect=_fake_getaddrinfo)
    @patch("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.httpx.Client")
    def test_fetch_news_fail(self, mock_client_cls, _mock_dns, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR", tmp_path)
        mock_page = _make_fake_page()
        mock_page.wait.ele_displayed.return_value = False
        mock_page_cls.return_value = mock_page

        mock_resp = MagicMock(status_code=500, content=b"")
        mock_client = MagicMock()
        mock_client.get.return_value = mock_resp
        mock_client_cls.return_value.__enter__.return_value = mock_client

        scraper = TradingViewNewsScraper()
        news = scraper.fetch_news()
        assert news == []

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("monika.core.security.ssrf_guard.socket.getaddrinfo", side_effect=_fake_getaddrinfo)
    @patch("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.httpx.Client")
    def test_fetch_news_fallback_http_api_success(
        self, mock_client_cls, _mock_dns, mock_page_cls, _mock_opts, tmp_path, monkeypatch
    ):
        monkeypatch.setattr("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR", tmp_path)
        mock_page = _make_fake_page()
        mock_page.wait.ele_displayed.return_value = False
        mock_page_cls.return_value = mock_page

        payload = {
            "items": [
                {
                    "title": "Fed Holds Rates Steady",
                    "storyPath": "/news/123",
                    "provider": "Reuters",
                    "published": "2026-10-16T00:00:00Z",
                    "summary": "Fed decides to keep rates unchanged.",
                }
            ]
        }
        mock_resp = MagicMock(status_code=200, content=json.dumps(payload).encode("utf-8"))
        mock_client = MagicMock()
        mock_client.get.return_value = mock_resp
        mock_client_cls.return_value.__enter__.return_value = mock_client

        scraper = TradingViewNewsScraper()
        news = scraper.fetch_news(limit=5)
        assert len(news) == 1
        assert news[0].title == "Fed Holds Rates Steady"
        assert news[0].source == "Reuters"
        assert news[0].url == "https://www.tradingview.com/news/123"
        assert news[0].summary == "Fed decides to keep rates unchanged."
        assert (tmp_path / "news" / "tradingview.jsonl").exists()

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_fetch_news_success(self, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR", tmp_path)
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page

        a1 = MagicMock()
        mock_parent = MagicMock()
        mock_parent.attr.return_value = "/news/article-123"
        a1.parent.return_value = mock_parent

        title_ele = MagicMock()
        title_ele.text = "This is a very long title for testing"
        time_ele = MagicMock()
        time_ele.attr.return_value = "1620000000"
        body_ele = MagicMock()
        body_ele.text = "This is a very long body summary for testing"

        a1.ele.side_effect = lambda sel, timeout=None: (
            title_ele if "title" in sel else (time_ele if "time" in sel else body_ele)
        )
        mock_page.eles.side_effect = lambda sel, timeout=None: [a1] if "news-headline-card" in sel else [body_ele]

        scraper = TradingViewNewsScraper(watchlist_id="")
        news = scraper.fetch_news(limit=5)

        assert len(news) == 1
        assert news[0].title == "This is a very long title for testing"
        assert news[0].summary == "This is a very long body summary for testing"
        assert news[0].timestamp == "1620000000"
        assert news[0].url == "https://www.tradingview.com/news/article-123"

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_fetch_news_aborts_when_closed(self, mock_page_cls, _mock_opts):
        mock_page_cls.return_value = _make_fake_page()
        scraper = TradingViewNewsScraper()
        scraper.is_closed = True
        news = scraper.fetch_news(limit=5)
        assert news == []

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_configurable_watchlist_id(self, mock_page_cls, _mock_opts):
        mock_page_cls.return_value = _make_fake_page()
        s1 = TradingViewNewsScraper(watchlist_id="999999")
        assert s1.target_url == "https://www.tradingview.com/news-flow/?watchlist=999999"

        s2 = TradingViewNewsScraper(settings={"scraping": {"tradingview_watchlist_id": "888888"}})
        assert s2.target_url == "https://www.tradingview.com/news-flow/?watchlist=888888"

        with patch.dict(os.environ, {"TRADINGVIEW_WATCHLIST_ID": "777777"}):
            s3 = TradingViewNewsScraper()
            assert s3.target_url == "https://www.tradingview.com/news-flow/?watchlist=777777"

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_tradingview_empty_state_falls_back_to_public_flow(self, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr("monika.infrastructure.data_ingestion.scrapers.news.tradingview_news.DATA_DIR", tmp_path)
        sess_dir = tmp_path / "sessions"
        sess_dir.mkdir(parents=True)
        (sess_dir / "tv_session.json").write_text(json.dumps([{"name": "sessionid", "value": "abc"}]), encoding="utf-8")

        visited_urls: list[str] = []
        mock_page = _make_fake_page()
        mock_page.get.side_effect = lambda url, **kw: visited_urls.append(url)
        mock_page_cls.return_value = mock_page

        empty_card = MagicMock()
        mock_page.ele.side_effect = lambda sel, timeout=None: empty_card if "empty-state-cards" in sel else None

        a1 = MagicMock()
        parent_a = MagicMock()
        parent_a.attr.return_value = "/news/public-1"
        a1.parent.return_value = parent_a
        title_ele = MagicMock()
        title_ele.text = "This is a headline from public news flow"
        time_ele = MagicMock()
        time_ele.attr.return_value = "2026-10-16T00:00:00Z"
        body_ele = MagicMock()
        body_ele.text = "Body summary from public news flow"
        a1.ele.side_effect = lambda sel, timeout=None: (
            title_ele if "title" in sel else (time_ele if "time" in sel else body_ele)
        )
        mock_page.eles.side_effect = lambda sel, timeout=None: [a1] if "news-headline-card" in sel else []

        scraper = TradingViewNewsScraper(watchlist_id="12345")
        news = scraper.fetch_news(limit=5)
        assert "https://www.tradingview.com/news-flow/" in visited_urls
        assert len(news) == 1
        assert news[0].title == "This is a headline from public news flow"
