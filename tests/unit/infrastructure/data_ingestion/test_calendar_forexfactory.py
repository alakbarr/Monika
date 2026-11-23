import json
import socket
from unittest.mock import MagicMock, patch

from monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory import ForexFactoryCalendarScraper
from monika.infrastructure.database.adapters import parse_timestamp


def _fake_getaddrinfo(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("93.184.216.34", 443))]


class TestForexFactoryCalendarScraper:
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_fetch_events_fail_navigate(self, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.DATA_DIR", tmp_path
        )
        visited_urls: list[str] = []
        mock_page = MagicMock()
        mock_page.process_id = None
        mock_page.html = ""
        mock_page.wait.ele_displayed.return_value = False
        mock_page.get.side_effect = lambda url, **kw: visited_urls.append(url)
        mock_page_cls.return_value = mock_page

        scraper = ForexFactoryCalendarScraper()
        events = scraper.fetch_events(prefer_feed=False)
        assert events == []
        assert len(visited_urls) == 2

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_fetch_events_success_with_utc_normalization(self, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.DATA_DIR", tmp_path
        )
        mock_page = MagicMock()
        mock_page.process_id = None
        mock_page.wait.ele_displayed.return_value = True
        mock_page.html = """
        <table class="calendar__table">
            <tr class="calendar__row calendar__row--new-day">
                <td class="calendar__date"><span class="date">Thu Aug 27</span></td>
                <td class="calendar__time">8:30am</td>
                <td class="calendar__currency">USD</td>
                <td class="calendar__impact"><span class="icon--ff-impact-red"></span></td>
                <td class="calendar__event">Initial Jobless Claims</td>
                <td class="calendar__actual">228K</td>
                <td class="calendar__forecast">230K</td>
                <td class="calendar__previous">235K</td>
            </tr>
        </table>
        """
        mock_page_cls.return_value = mock_page

        scraper = ForexFactoryCalendarScraper()
        events = scraper.fetch_events(prefer_feed=False)
        assert len(events) == 2
        event = events[0]
        assert event.event_name == "Initial Jobless Claims"
        assert event.currency == "USD"
        assert event.impact == "High"

        dt = parse_timestamp(event.time)
        assert dt is not None
        assert dt.tzname() == "UTC"
        assert dt.hour == 12
        assert dt.minute == 30

    @patch("monika.core.security.ssrf_guard.socket.getaddrinfo", side_effect=_fake_getaddrinfo)
    @patch("monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.httpx.Client")
    def test_fetch_feed_events_success(self, mock_client_cls, _mock_dns, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.DATA_DIR", tmp_path
        )
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.content = b"""[
            {
                "title": "Non-Farm Employment Change",
                "country": "USD",
                "date": "2026-09-25T08:30:00-04:00",
                "impact": "High",
                "forecast": "150K",
                "previous": "142K"
            },
            {
                "title": "ECB Monetary Policy Statement",
                "country": "EUR",
                "date": "2026-09-25T07:45:00-04:00",
                "impact": "Medium",
                "forecast": "",
                "previous": ""
            }
        ]"""
        mock_client = MagicMock()
        mock_client.get.return_value = mock_resp
        mock_client_cls.return_value.__enter__.return_value = mock_client

        scraper = ForexFactoryCalendarScraper()
        events = scraper.fetch_events(prefer_feed=True)
        assert len(events) == 2
        assert events[0].event_name == "Non-Farm Employment Change"
        assert events[0].currency == "USD"
        assert events[0].impact == "High"
        assert events[0].forecast == "150K"
        assert events[0].previous == "142K"
        assert events[0].time == "2026-09-25T12:30:00Z"
        assert events[0].country == "US"

        assert events[1].event_name == "ECB Monetary Policy Statement"
        assert events[1].currency == "EUR"
        assert events[1].impact == "Medium"
        assert events[1].forecast is None
        assert (tmp_path / "cache" / "ff_calendar_thisweek.json").exists()

    def test_fetch_feed_from_cache_hit(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.DATA_DIR", tmp_path
        )
        cache_dir = tmp_path / "cache"
        cache_dir.mkdir(parents=True)
        cached_data = [
            {
                "title": "Cached Event",
                "country": "GBP",
                "date": "2026-09-25T10:00:00-04:00",
                "impact": "Low",
                "forecast": "1.0%",
                "previous": "0.8%",
            }
        ]
        (cache_dir / "ff_calendar_thisweek.json").write_text(json.dumps(cached_data), encoding="utf-8")

        scraper = ForexFactoryCalendarScraper()
        events = scraper.fetch_events(prefer_feed=True)
        assert len(events) == 1
        assert events[0].event_name == "Cached Event"
        assert events[0].currency == "GBP"
        assert events[0].country == "GB"
