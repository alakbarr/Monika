from unittest.mock import MagicMock, patch

from monika.infrastructure.data_ingestion.scrapers.macro.cme_fedwatch import FedWatchScraper


def _make_fake_page():
    page = MagicMock()
    page.process_id = None
    return page


class TestFedWatchScraper:
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("time.sleep", return_value=None)
    def test_fetch_probabilities_success(self, _mock_sleep, mock_page_cls, _mock_opts):
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page

        scraper = FedWatchScraper()

        mock_iframe = MagicMock()
        mock_page.get_frame.return_value = mock_iframe

        mock_tab = MagicMock()
        mock_tab.text = "Sep 16, 2026"
        mock_iframe.ele.side_effect = lambda sel, timeout=None: mock_tab if "ctrl0" in sel else None

        mock_iframe.html = """
        <html>
            <table></table>
            <table></table>
            <table></table>
            <table></table>
            <table>
                <tr>
                    <td>5.25-5.50 (Current)</td>
                    <td>10.0%</td>
                    <td></td>
                    <td></td>
                    <td></td>
                </tr>
                <tr>
                    <td>5.00-5.25</td>
                    <td>60.0%</td>
                    <td></td>
                    <td></td>
                    <td></td>
                </tr>
                <tr>
                    <td>5.25-5.50</td>
                    <td>40.0%</td>
                    <td></td>
                    <td></td>
                    <td></td>
                </tr>
            </table>
        </html>
        """

        meetings = scraper.fetch_probabilities()

        assert len(meetings) == 1
        meeting = meetings[0]
        assert meeting.meeting_date == "Sep 16, 2026"
        assert meeting.current_rate_ref == 0.06
        assert "CUT 25 bps (60.0%)" in meeting.most_likely
        assert len(meeting.probabilities) == 3

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("time.sleep", return_value=None)
    def test_fetch_probabilities_no_iframe(self, _mock_sleep, mock_page_cls, _mock_opts, monkeypatch):
        monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "false")
        mock_page = _make_fake_page()
        mock_page.get_frame.return_value = None
        mock_page_cls.return_value = mock_page

        ticks = iter([0.0, 5.0, 35.0])
        scraper = FedWatchScraper()
        with patch("time.time", side_effect=lambda: next(ticks, 40.0)):
            meetings = scraper.fetch_probabilities()
        assert meetings == []

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("time.sleep", return_value=None)
    def test_fetch_probabilities_dynamic_table_detection(self, _mock_sleep, mock_page_cls, _mock_opts):
        """Verify dynamic table detection works when table is at index 0 with TARGET RATE header."""
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page
        scraper = FedWatchScraper()

        mock_iframe = MagicMock()
        mock_page.get_frame.return_value = mock_iframe
        mock_tab = MagicMock()
        mock_tab.text = "Nov 05, 2026"
        mock_iframe.ele.side_effect = lambda sel, timeout=None: mock_tab if "ctrl0" in sel else None

        mock_iframe.html = """
        <html>
            <table>
                <thead>
                    <tr><th>TARGET RATE</th><th>PROBABILITY</th><th>PRIOR DAY</th><th>1 WEEK</th><th>1 MONTH</th></tr>
                </thead>
                <tbody>
                    <tr><td>4.50-4.75 (Current)</td><td>20.0%</td><td></td><td></td><td></td></tr>
                    <tr><td>4.25-4.50</td><td>80.0%</td><td></td><td></td><td></td></tr>
                </tbody>
            </table>
        </html>
        """
        meetings = scraper.fetch_probabilities()
        assert len(meetings) == 1
        assert meetings[0].meeting_date == "Nov 05, 2026"
        assert len(meetings[0].probabilities) == 2
        assert "CUT 25 bps (80.0%)" in meetings[0].most_likely

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("time.sleep", return_value=None)
    def test_fetch_probabilities_dynamic_rate_fallback(self, _mock_sleep, mock_page_cls, _mock_opts, monkeypatch):
        """Verify dynamic rate is fetched when table has no (Current) marker."""
        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page
        scraper = FedWatchScraper()

        mock_iframe = MagicMock()
        mock_page.get_frame.return_value = mock_iframe
        mock_tab = MagicMock()
        mock_tab.text = "Dec 16, 2026"
        mock_iframe.ele.side_effect = lambda sel, timeout=None: mock_tab if "ctrl0" in sel else None

        mock_iframe.html = """
        <html>
            <table>
                <tr><th>TARGET RATE</th><th>PROBABILITY</th><th>X</th><th>Y</th><th>Z</th></tr>
                <tr><td>4.75-5.00</td><td>15.0%</td><td></td><td></td><td></td></tr>
                <tr><td>4.50-4.75</td><td>85.0%</td><td></td><td></td><td></td></tr>
            </table>
        </html>
        """

        class _FailingSessionCM:
            async def __aenter__(self):
                raise RuntimeError("no db in unit test")

            async def __aexit__(self, *_args):
                return False

        monkeypatch.setenv("FED_FUNDS_RATE", "4.75")
        with (
            patch("monika.infrastructure.database.db.get_session", return_value=_FailingSessionCM()),
            patch("monika.core.config.settings.get_settings", return_value={}),
        ):
            meetings = scraper.fetch_probabilities()
        assert len(meetings) == 1
        assert meetings[0].meeting_date == "Dec 16, 2026"
        assert meetings[0].current_rate_ref == 0.05
        assert len(meetings[0].probabilities) == 2

    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions")
    @patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage")
    @patch("time.sleep", return_value=None)
    def test_fetch_probabilities_element_lost_retry(self, _mock_sleep, mock_page_cls, _mock_opts):
        """Verify scraper gracefully retries and recovers when ElementLostError occurs during tab click."""
        from DrissionPage.errors import ElementLostError

        mock_page = _make_fake_page()
        mock_page_cls.return_value = mock_page
        scraper = FedWatchScraper()

        mock_iframe = MagicMock()
        mock_page.get_frame.return_value = mock_iframe
        mock_tab = MagicMock()
        mock_tab.text = "Jan 27, 2027"

        clicks = {"count": 0}

        def _click(by_js=False):
            clicks["count"] += 1
            if clicks["count"] == 1:
                raise ElementLostError("Transient DOM refresh")

        mock_tab.click.side_effect = _click
        mock_iframe.ele.side_effect = lambda sel, timeout=None: mock_tab if "ctrl0" in sel else None

        mock_iframe.html = """
        <html>
            <table>
                <thead>
                    <tr><th>TARGET RATE</th><th>PROBABILITY</th><th>PRIOR DAY</th><th>1 WEEK</th><th>1 MONTH</th></tr>
                </thead>
                <tbody>
                    <tr><td>4.50-4.75 (Current)</td><td>25.0%</td><td></td><td></td><td></td></tr>
                    <tr><td>4.25-4.50</td><td>75.0%</td><td></td><td></td><td></td></tr>
                </tbody>
            </table>
        </html>
        """
        meetings = scraper.fetch_probabilities()
        assert len(meetings) == 1
        assert meetings[0].meeting_date == "Jan 27, 2027"
        assert clicks["count"] == 2
