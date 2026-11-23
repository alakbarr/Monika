from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from monika.infrastructure.data_ingestion.scrapers.base_scraper import BaseScraper, kill_process_tree


class _FakeOptions:
    def __init__(self):
        self.local_port = None
        self.browser_path = None
        self.user_data_path = None
        self.prefs = {}
        self.timeouts = None
        self.load_mode = None
        self.no_imgs_flag = False
        self.headless_val = None
        self.user_agent = None
        self.arguments = []

    def set_local_port(self, port):
        self.local_port = port

    def set_browser_path(self, path):
        self.browser_path = path

    def set_user_data_path(self, path):
        self.user_data_path = path

    def set_pref(self, k, v):
        self.prefs[k] = v

    def set_timeouts(self, **kw):
        self.timeouts = kw

    def set_load_mode(self, mode):
        self.load_mode = mode

    def no_imgs(self, flag):
        self.no_imgs_flag = flag

    def headless(self, val):
        self.headless_val = val

    def set_user_agent(self, ua):
        self.user_agent = ua

    def set_argument(self, arg):
        self.arguments.append(arg)


class _FakeWait:
    def __init__(self, displayed_result=True, error=None):
        self.displayed_result = displayed_result
        self.error = error
        self.calls = []

    def ele_displayed(self, selector, timeout=None):
        self.calls.append((selector, timeout))
        if self.error is not None:
            raise self.error
        return self.displayed_result


class _FakePage:
    def __init__(self, options=None, process_id=None, get_error=None, wait_result=True, wait_error=None):
        self.init_options = options
        self.process_id = process_id
        self.get_error = get_error
        self.visited_urls = []
        self.wait = _FakeWait(displayed_result=wait_result, error=wait_error)
        self.ele_calls = []
        self.ele_return = None
        self.html = ""
        self.quit_calls = 0
        self.quit_error = None

    def get(self, url):
        self.visited_urls.append(url)
        if self.get_error is not None:
            raise self.get_error

    def ele(self, selector, timeout=None):
        self.ele_calls.append((selector, timeout))
        return self.ele_return

    def quit(self, timeout=None, force=None):
        self.quit_calls += 1
        if self.quit_error is not None:
            raise self.quit_error


class TestBaseScraper:
    def test_init_headless(self):
        created_opts = []
        created_pages = []

        def _make_opts():
            o = _FakeOptions()
            created_opts.append(o)
            return o

        def _make_page(opts):
            p = _FakePage(options=opts)
            created_pages.append(p)
            return p

        with (
            patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions", side_effect=_make_opts),
            patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage", side_effect=_make_page),
        ):
            scraper = BaseScraper(headless=True)

        assert scraper.headless is True
        assert scraper.profile_name is None
        assert len(created_opts) == 1
        opts = created_opts[0]
        assert opts.headless_val is True
        assert opts.user_agent and "Chrome/" in opts.user_agent
        assert "--lang=en-US,en" in opts.arguments
        assert "--disable-features=Translate" in opts.arguments
        assert "--disable-translate" in opts.arguments
        assert opts.prefs["intl.accept_languages"] == "en-US,en"
        assert opts.prefs["translate.enabled"] is False
        assert scraper.page is created_pages[0]
        assert scraper.page.init_options is opts

    def test_init_profile(self, tmp_path, monkeypatch):
        monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
        profile_dir = tmp_path / "sessions" / "browser_profile" / "test_profile"
        profile_dir.mkdir(parents=True)
        stale_lock = profile_dir / "LOCK"
        stale_lock.write_text("stale", encoding="utf-8")

        created_opts = []

        def _make_opts():
            o = _FakeOptions()
            created_opts.append(o)
            return o

        with (
            patch("psutil.process_iter", return_value=[]),
            patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions", side_effect=_make_opts),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage",
                side_effect=lambda opts: _FakePage(options=opts),
            ),
        ):
            scraper = BaseScraper(headless=False, profile_name="test_profile")
            try:
                assert not scraper.headless
                assert scraper.profile_name == "test_profile"
                assert created_opts[0].headless_val is False
                assert created_opts[0].user_data_path == str(profile_dir)
                assert not stale_lock.exists()
            finally:
                scraper.close()

    def test_navigate_success(self):
        fake_page = _FakePage(wait_result=True)
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions",
                side_effect=_FakeOptions,
            ),
            patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage", return_value=fake_page),
        ):
            scraper = BaseScraper(headless=True)
            res = scraper.navigate_with_fallback("http://test.com", "div.content")

        assert res is True
        assert fake_page.visited_urls == ["http://test.com"]
        assert fake_page.wait.calls == [("div.content", 30)]

    def test_navigate_fallback(self, monkeypatch):
        monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "true")
        created_opts = []
        first_page = _FakePage(get_error=Exception("Connection blocked"))
        fallback_page = _FakePage(wait_result=True)
        pages = iter([first_page, fallback_page])

        def _make_opts():
            o = _FakeOptions()
            created_opts.append(o)
            return o

        with (
            patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions", side_effect=_make_opts),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage",
                side_effect=lambda _opts: next(pages),
            ),
        ):
            scraper = BaseScraper(headless=True)
            res = scraper.navigate_with_fallback("http://test.com", "div.content")

        assert res is True
        assert not scraper.headless
        assert scraper.page is fallback_page
        assert len(created_opts) == 2
        assert created_opts[1].headless_val is False

    def test_navigate_handles_searchid_keyerror_and_recovers(self):
        fake_page = _FakePage(wait_error=KeyError("searchId"))
        fake_page.ele_return = MagicMock()
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions",
                side_effect=_FakeOptions,
            ),
            patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage", return_value=fake_page),
        ):
            scraper = BaseScraper(headless=True)
            res = scraper.navigate_with_fallback("http://test.com", "div.content")

        assert res is True
        assert fake_page.ele_calls == [("div.content", 2)]

    def test_navigate_handles_searchid_keyerror_and_fails_if_ele_missing(self, monkeypatch):
        monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "false")
        fake_page = _FakePage(wait_error=KeyError("searchId"))
        fake_page.ele_return = None
        fake_page.html = "<html><body>No element here</body></html>"
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions",
                side_effect=_FakeOptions,
            ),
            patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage", return_value=fake_page),
        ):
            scraper = BaseScraper(headless=True)
            res = scraper.navigate_with_fallback("http://test.com", "div.content")

        assert res is False
        assert fake_page.ele_calls[0] == ("div.content", 2)

    def test_drissionpage_cdp_search_patch_behavior(self):
        from DrissionPage._elements.none_element import NoneElement
        from DrissionPage._pages.chromium_base import ChromiumBase

        class DummyBase(ChromiumBase):
            def __init__(self):
                self._none_ele_value = None
                self._none_ele_return_value = False

        dummy = DummyBase()
        orig_method = ChromiumBase._find_elements

        def mock_broken_find(self, *args, **kwargs):
            raise KeyError("searchId")

        try:
            ChromiumBase._find_elements = mock_broken_find
            import monika.infrastructure.data_ingestion.scrapers.base_scraper as bs_mod

            bs_mod._DRISSIONPAGE_SEARCH_PATCHED = False
            bs_mod._apply_drissionpage_cdp_search_patch()

            result_single = dummy._find_elements("div.test", timeout=1, index=1)
            assert isinstance(result_single, NoneElement)

            result_multi = dummy._find_elements("div.test", timeout=1, index=None)
            assert result_multi == []

            def mock_other_keyerror(self, *args, **kwargs):
                raise KeyError("other_key")

            ChromiumBase._find_elements = mock_other_keyerror
            bs_mod._DRISSIONPAGE_SEARCH_PATCHED = False
            bs_mod._apply_drissionpage_cdp_search_patch()

            with pytest.raises(KeyError, match="other_key"):
                dummy._find_elements("div.test", timeout=1)
        finally:
            ChromiumBase._find_elements = orig_method

    def test_close(self):
        fake_page = _FakePage()
        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions",
                side_effect=_FakeOptions,
            ),
            patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage", return_value=fake_page),
        ):
            scraper = BaseScraper()
            scraper.close()
            assert fake_page.quit_calls == 1
            assert scraper.is_closed is True

            # Re-open flag to verify exception during quit() is swallowed safely
            scraper.is_closed = False
            fake_page.quit_error = Exception("Test")
            scraper.close()
            assert fake_page.quit_calls == 2

    def test_close_kills_browser_pid(self):
        fake_page = _FakePage(process_id=12345)
        killed_pids = []

        def _fake_process(pid):
            proc = MagicMock()
            proc.children.return_value = []
            proc.kill.side_effect = lambda: killed_pids.append(pid)
            return proc

        with (
            patch(
                "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions",
                side_effect=_FakeOptions,
            ),
            patch("monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage", return_value=fake_page),
            patch("psutil.Process", side_effect=_fake_process),
            patch("psutil.wait_procs", return_value=([], [])),
        ):
            scraper = BaseScraper()
            assert scraper.browser_pid == 12345
            scraper.close()

        assert killed_pids == [12345]
        assert scraper.browser_pid is None

    def test_kill_process_tree_invalid_inputs(self):
        assert kill_process_tree(None) is False
        assert kill_process_tree(0) is False
        assert kill_process_tree(-100) is False
        assert kill_process_tree(True) is False
        assert kill_process_tree(False) is False
        assert kill_process_tree("12345") is False
        assert kill_process_tree(MagicMock()) is False

    def test_kill_process_tree_psutil(self):
        killed_order = []
        waited_batches = []

        class _FakeProc:
            def __init__(self, name, children=None):
                self.name = name
                self._children = children or []

            def children(self, recursive=False):
                return self._children

            def kill(self):
                killed_order.append(self.name)

        child1 = _FakeProc("child1")
        child2 = _FakeProc("child2")
        parent = _FakeProc("parent", children=[child1, child2])
        requested_pids = []

        def _make_proc(pid):
            requested_pids.append(pid)
            return parent

        with (
            patch("psutil.Process", side_effect=_make_proc),
            patch("psutil.wait_procs", side_effect=lambda procs, timeout=None: waited_batches.append(list(procs))),
        ):
            res = kill_process_tree(9999)

        assert res is True
        assert requested_pids == [9999]
        assert killed_order == ["child1", "child2", "parent"]
        assert waited_batches == [[child1, child2, parent]]

    def test_kill_process_tree_taskkill_fallback(self, monkeypatch):
        import platform

        monkeypatch.setattr(platform, "system", lambda: "Windows")
        commands = []
        with (
            patch("psutil.Process", side_effect=Exception("psutil error")),
            patch("subprocess.run", side_effect=lambda cmd, **kw: commands.append(cmd)),
        ):
            res = kill_process_tree(8888)

        assert res is True
        assert commands == [["taskkill", "/F", "/T", "/PID", "8888"]]

    def test_cleanup_stale_profile_processes(self, tmp_path, monkeypatch):
        monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
        profile_dir = tmp_path / "sessions" / "browser_profile" / "stale_prof"
        profile_dir.mkdir(parents=True)

        fake_proc = MagicMock()
        fake_proc.pid = 7777
        fake_proc.info = {"name": "chrome.exe", "cmdline": ["chrome.exe", f"--user-data-dir={profile_dir}"]}
        killed_pids = []

        def _fake_process(pid):
            proc = MagicMock()
            proc.children.return_value = []
            proc.kill.side_effect = lambda: killed_pids.append(pid)
            return proc

        with (
            patch("psutil.process_iter", return_value=[fake_proc]),
            patch("psutil.Process", side_effect=_fake_process),
            patch("psutil.wait_procs", return_value=([], [])),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions",
                side_effect=_FakeOptions,
            ),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage",
                side_effect=lambda opts: _FakePage(options=opts),
            ),
        ):
            scraper = BaseScraper(headless=True, profile_name="stale_prof")
            scraper.close()

        assert killed_pids == [7777]

    def test_cleanup_stale_profile_processes_skips_active_pids(self, tmp_path, monkeypatch):
        from monika.infrastructure.data_ingestion.scrapers.base_scraper import (
            _ACTIVE_BROWSER_PIDS,
            _PROFILE_LOCKS_GUARD,
        )

        monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
        profile_dir = tmp_path / "sessions" / "browser_profile" / "active_prof"
        profile_dir.mkdir(parents=True)

        fake_proc_active = MagicMock()
        fake_proc_active.pid = 9991
        fake_proc_active.ppid.return_value = 1
        fake_proc_active.info = {"name": "chrome.exe", "cmdline": ["chrome.exe", f"--user-data-dir={profile_dir}"]}

        fake_proc_child = MagicMock()
        fake_proc_child.pid = 9992
        fake_proc_child.ppid.return_value = 9991
        fake_proc_child.info = {"name": "chrome.exe", "cmdline": ["chrome.exe", f"--user-data-dir={profile_dir}"]}

        killed_pids = []

        def _fake_process(pid):
            proc = MagicMock()
            proc.children.return_value = []
            proc.kill.side_effect = lambda: killed_pids.append(pid)
            return proc

        with _PROFILE_LOCKS_GUARD:
            _ACTIVE_BROWSER_PIDS.add(9991)

        try:
            with (
                patch("psutil.process_iter", return_value=[fake_proc_active, fake_proc_child]),
                patch("psutil.Process", side_effect=_fake_process),
                patch("psutil.wait_procs", return_value=([], [])),
                patch(
                    "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions",
                    side_effect=_FakeOptions,
                ),
                patch(
                    "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage",
                    side_effect=lambda opts: _FakePage(options=opts),
                ),
            ):
                scraper = BaseScraper(headless=True, profile_name="active_prof")
                scraper.close()
            assert killed_pids == []
        finally:
            with _PROFILE_LOCKS_GUARD:
                _ACTIVE_BROWSER_PIDS.discard(9991)

    def test_profile_lock_lifecycle(self, tmp_path, monkeypatch):
        monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
        with (
            patch("psutil.process_iter", return_value=[]),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumOptions",
                side_effect=_FakeOptions,
            ),
            patch(
                "monika.infrastructure.data_ingestion.scrapers.base_scraper.ChromiumPage",
                side_effect=lambda opts: _FakePage(options=opts),
            ),
        ):
            scraper = BaseScraper(profile_name="sync_test_profile")
            assert scraper._acquired_profile_lock is True
            assert scraper._profile_lock is not None

            scraper.close()
            assert scraper._acquired_profile_lock is False
            scraper.close()
            assert scraper._acquired_profile_lock is False
