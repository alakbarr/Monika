from unittest.mock import MagicMock, patch

from monika.infrastructure.data_ingestion.scrapers.calendar.calendar_investing import InvestingCalendarScraper
from monika.infrastructure.data_ingestion.scrapers.models import CalendarEvent
from monika.infrastructure.database.adapters import parse_timestamp


def _make_fake_page():
    page = MagicMock()
    page.process_id = None
    page.html = ""
    page.wait.ele_displayed.return_value = True
    return page


class TestInvestingCalendarScraper:
    def setup_method(self):
        InvestingCalendarScraper.clear_cache()

    def teardown_method(self):
        InvestingCalendarScraper.clear_cache()

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.httpx.Client")
    def test_fetch_events_fail_navigate(self, mock_ff_client_cls, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.DATA_DIR", tmp_path
        )
        visited_urls: list[str] = []
        mock_page = _make_fake_page()
        mock_page.wait.ele_displayed.return_value = False
        mock_page.get.side_effect = lambda url, **kw: visited_urls.append(url)
        mock_page_cls.return_value = mock_page

        mock_ff_client = MagicMock()
        mock_ff_client.get.return_value = MagicMock(status_code=500, content=b"")
        mock_ff_client_cls.return_value.__enter__.return_value = mock_ff_client

        scraper = InvestingCalendarScraper()
        events = scraper.fetch_events()
        assert events == []
        assert visited_urls == [scraper.target_url]

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.httpx.Client")
    def test_fetch_events_no_table(self, mock_ff_client_cls, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "monika.infrastructure.data_ingestion.scrapers.calendar.calendar_forexfactory.DATA_DIR", tmp_path
        )
        mock_page = _make_fake_page()
        mock_page.ele.return_value = None
        mock_page.eles.return_value = []
        mock_page_cls.return_value = mock_page

        mock_ff_client = MagicMock()
        mock_ff_client.get.return_value = MagicMock(status_code=500, content=b"")
        mock_ff_client_cls.return_value.__enter__.return_value = mock_ff_client

        scraper = InvestingCalendarScraper()
        events = scraper.fetch_events()
        assert events == []

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_fetch_events_success(self, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", tmp_path / "cache.json")
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page

        mock_page.ele.side_effect = lambda sel, timeout=None: (
            None
            if "sign-up" in sel
            else MagicMock(
                inner_html="""
            <table>
                <tr>
                    <td>Check</td>
                    <td>10:00</td>
                    <td>US</td>
                    <td>NFP Act:100</td>
                    <td>opacity-20</td>
                    <td>100K</td>
                    <td>90K</td>
                    <td>80K</td>
                </tr>
                <tr>
                    <td>Check</td>
                    <td>14:00</td>
                    <td>EU</td>
                    <td>ECB Rate</td>
                    <td></td>
                    <td>-</td>
                    <td>-</td>
                    <td>-</td>
                </tr>
            </table>
            """
            )
        )

        scraper = InvestingCalendarScraper()
        events = scraper.fetch_events()
        assert len(events) == 2

        dt0 = parse_timestamp(events[0].time)
        assert dt0 is not None
        assert dt0.tzname() == "UTC"
        assert events[0].currency == "USD"
        assert events[0].event_name == "NFP"
        assert events[0].impact == "Medium"
        assert events[0].actual == "100K"

        dt1 = parse_timestamp(events[1].time)
        assert dt1 is not None
        assert dt1.tzname() == "UTC"
        assert events[1].currency == "EUR"
        assert events[1].event_name == "ECB Rate"
        assert events[1].impact == "High"
        assert events[1].actual is None
        assert events[1].forecast is None

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_apply_time_filter_button_success(self, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", tmp_path / "cache.json")
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page

        btn_clicks: list[bool] = []
        mock_btn = MagicMock()
        mock_btn.states.is_displayed = True
        mock_btn.click.side_effect = lambda by_js=False: btn_clicks.append(by_js)

        mock_table = MagicMock(
            inner_html="<table><tr><td>Check</td><td>10:00</td><td>US</td><td>CPI</td><td></td><td>3%</td><td>3%</td><td>3%</td></tr></table>"
        )

        def fake_ele(sel, timeout=None):
            if "sign-up" in sel:
                return None
            if "This Week" in sel:
                return mock_btn
            if "datatable" in sel or "economicCalendarData" in sel:
                return mock_table
            return None

        mock_page.ele.side_effect = fake_ele
        mock_page.run_js.return_value = 1

        scraper = InvestingCalendarScraper()
        events = scraper.fetch_events(fast_mode=False, time_filter="This Week")
        assert len(events) == 1
        assert events[0].event_name == "CPI"
        assert btn_clicks == [True]

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_apply_time_filter_custom_picker_fallback(self, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", tmp_path / "cache.json")
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page

        mock_custom_btn = MagicMock()
        mock_custom_btn.states.is_displayed = True

        mock_container = MagicMock()
        mock_input1 = MagicMock()
        mock_input2 = MagicMock()
        mock_container.eles.return_value = [mock_input1, mock_input2]

        apply_clicks: list[bool] = []
        mock_apply_btn = MagicMock()
        mock_apply_btn.click.side_effect = lambda by_js=False: apply_clicks.append(by_js)

        mock_table = MagicMock(
            inner_html="<table><tr><td>Check</td><td>10:00</td><td>US</td><td>GDP</td><td></td><td>2%</td><td>2%</td><td>2%</td></tr></table>"
        )

        def fake_ele(sel, timeout=None):
            if "sign-up" in sel or "Load more" in sel:
                return None
            if (
                "tag:button@@text():This Week" in sel
                or ("xpath://button" in sel and "This Week" in sel)
                or "#timeFrame_thisWeek" in sel
            ):
                return None
            if "Custom dates" in sel or "Custom" in sel:
                return mock_custom_btn
            if "DateRangePicker" in sel:
                return mock_container
            if "Apply" in sel:
                return mock_apply_btn
            if "datatable" in sel or "economicCalendarData" in sel:
                return mock_table
            return None

        mock_page.ele.side_effect = fake_ele
        mock_page.listen.wait.return_value = True
        mock_page.run_js.return_value = 1

        scraper = InvestingCalendarScraper()
        events = scraper.fetch_events(fast_mode=False, time_filter="This Week")
        assert len(events) == 1
        assert events[0].event_name == "GDP"
        assert apply_clicks == [True]

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_investing_scraper_initializes_with_eager_and_no_imgs(self, mock_page_cls, _mock_opts):
        mock_page_cls.return_value = _make_fake_page()
        scraper = InvestingCalendarScraper()
        assert scraper.load_mode == "eager"
        assert scraper.no_imgs is True

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_find_calendar_table_priority(self, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", tmp_path / "cache.json")
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page

        checked_selectors: list[tuple[str, float | None]] = []
        mock_table = MagicMock(
            inner_html="<table><tr><td>Check</td><td>10:00</td><td>US</td><td>PPI</td><td></td><td>1%</td><td>1%</td><td>1%</td></tr></table>"
        )

        def fake_ele(sel, timeout=None):
            checked_selectors.append((sel, timeout))
            if "sign-up" in sel:
                return None
            return mock_table

        mock_page.ele.side_effect = fake_ele

        scraper = InvestingCalendarScraper()
        events = scraper.fetch_events(fast_mode=True)
        assert len(events) == 1
        assert events[0].event_name == "PPI"
        table_checks = [(s, t) for s, t in checked_selectors if "datatable" in s]
        assert table_checks
        assert table_checks[0][1] == 0.5

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_load_all_calendar_rows_uses_fast_js_count(self, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", tmp_path / "cache.json")
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page

        js_scripts: list[str] = []
        mock_table = MagicMock(
            inner_html="<table><tr><td>Check</td><td>10:00</td><td>US</td><td>Retail Sales</td><td></td><td>1%</td><td>1%</td><td>1%</td></tr></table>"
        )
        mock_btn = MagicMock()
        mock_btn.states.is_displayed = True

        def fake_ele(sel, timeout=None):
            if "sign-up" in sel or "Load more" in sel:
                return None
            if "This Week" in sel:
                return mock_btn
            return mock_table

        def fake_run_js(script, *args):
            js_scripts.append(script)
            return 50

        mock_page.ele.side_effect = fake_ele
        mock_page.run_js.side_effect = fake_run_js

        scraper = InvestingCalendarScraper()
        events = scraper.fetch_events(fast_mode=False, time_filter="This Week")
        assert len(events) == 1
        assert any("querySelectorAll" in s for s in js_scripts)

    def test_shared_memory_and_disk_cache(self, tmp_path, monkeypatch):
        test_cache_file = tmp_path / "test_calendar_cache.json"
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", test_cache_file)
        InvestingCalendarScraper.clear_cache()

        sample_event = CalendarEvent(
            time="2026-10-31T10:00:00Z",
            currency="USD",
            impact="High",
            event_name="Federal Reserve Decision",
            actual="5.25%",
            forecast="5.25%",
            previous="5.50%",
        )

        assert InvestingCalendarScraper.get_cached_events(fast_mode=False, time_filter="This Week") is None

        InvestingCalendarScraper.save_cached_events(False, "This Week", [sample_event])
        assert test_cache_file.exists()

        cached = InvestingCalendarScraper.get_cached_events(fast_mode=False, time_filter="This Week")
        assert cached is not None
        assert len(cached) == 1
        assert cached[0].event_name == "Federal Reserve Decision"

        with InvestingCalendarScraper._CACHE_LOCK:
            InvestingCalendarScraper._SHARED_CACHE.clear()
        disk_cached = InvestingCalendarScraper.get_cached_events(fast_mode=False, time_filter="This Week")
        assert disk_cached is not None
        assert len(disk_cached) == 1
        assert disk_cached[0].currency == "USD"

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    def test_lazy_browser_initialization(self, mock_page_cls, _mock_opts, tmp_path, monkeypatch):
        test_cache_file = tmp_path / "test_calendar_cache_lazy.json"
        monkeypatch.setattr(InvestingCalendarScraper, "CACHE_FILE", test_cache_file)
        InvestingCalendarScraper.clear_cache()

        sample_event = CalendarEvent(
            time="2026-10-31T12:00:00Z",
            currency="EUR",
            impact="High",
            event_name="CPI Data",
        )
        InvestingCalendarScraper.save_cached_events(False, "This Week", [sample_event])

        scraper = InvestingCalendarScraper(headless=True, lazy_browser=True)
        assert scraper.page is None
        events = scraper.fetch_events(fast_mode=False, time_filter="This Week")
        assert len(events) == 1
        assert events[0].event_name == "CPI Data"
        assert mock_page_cls.call_count == 0
        scraper.close()

    def test_cleanup_profile_cache_bloat(self, tmp_path, monkeypatch):
        from monika.infrastructure.data_ingestion.scrapers.profile_reaper import BrowserProfileReaper

        profiles_root = tmp_path / "browser_profile"
        mock_base = profiles_root / "test_bloated_profile"
        mock_cache = mock_base / "Default" / "Cache"
        mock_cache.mkdir(parents=True, exist_ok=True)
        large_file = mock_cache / "data_0"
        expected_bytes = 105 * 1024 * 1024
        large_file.write_bytes(b"0" * expected_bytes)

        monkeypatch.setattr(BrowserProfileReaper, "get_profiles_dir", classmethod(lambda cls: profiles_root))

        cleaned = InvestingCalendarScraper.cleanup_profile_cache_bloat("test_bloated_profile")
        assert cleaned == expected_bytes
        assert not mock_cache.exists()
