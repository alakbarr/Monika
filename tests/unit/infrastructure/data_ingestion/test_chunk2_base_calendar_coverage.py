"""Full-coverage unit tests for Chunk 2 of infrastructure/data_ingestion (BaseScraper + calendars)."""

from __future__ import annotations

import asyncio
import builtins
import importlib
import json
import os
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from monika.infrastructure.data_ingestion.scrapers import base_scraper
from monika.infrastructure.data_ingestion.scrapers.calendar import (
    calendar_finnhub,
    calendar_forexfactory,
    calendar_investing,
)
from monika.infrastructure.llm.rate_limiting import http_retry


class _CalWait:
    def __init__(self, result: bool = True, exc: Exception | None = None) -> None:
        self.result = result
        self.exc = exc
        self.calls: list[str] = []

    def __call__(self, secs: float = 0.0) -> None:
        return None

    def ele_displayed(self, selector: str, timeout: float = 10.0) -> bool:
        self.calls.append(selector)
        if self.exc is not None:
            raise self.exc
        return self.result


class _BoomTable:
    @property
    def text(self) -> str:
        raise RuntimeError("bad")


class _CalListen:
    def __init__(self, wait_res: object = None, stop_exc: Exception | None = None) -> None:
        self.wait_res = wait_res
        self.stop_exc = stop_exc
        self.started: list[str] = []
        self.stopped = 0

    def start(self, target: str) -> None:
        self.started.append(target)

    def wait(self, timeout: float = 3.0) -> object:
        return self.wait_res

    def stop(self) -> None:
        self.stopped += 1
        if self.stop_exc is not None:
            raise self.stop_exc


class _CalScroll:
    def __init__(self, raise_bottom: bool = False) -> None:
        self.raise_bottom = raise_bottom

    def to_bottom(self) -> None:
        if self.raise_bottom:
            raise RuntimeError("scroll bottom error")

    def to_center(self) -> None:
        raise RuntimeError("scroll center error")


class _CalWindow:
    def size(self, w: int, h: int) -> None:
        return None


class _CalSet:
    def __init__(self) -> None:
        self.window = _CalWindow()


class _CalElement:
    def __init__(
        self,
        text: str = "",
        inner_html: str = "",
        eles_map: dict[str, list[object]] | None = None,
        displayed: bool = True,
        click_raises: bool = False,
        clear_raises: bool = False,
    ) -> None:
        self.text = text
        self.inner_html = inner_html
        self._eles_map = eles_map or {}
        self.states = SimpleNamespace(is_displayed=displayed)
        self.scroll = _CalScroll()
        self.click_raises = click_raises
        self.clear_raises = clear_raises
        self.values: list[str] = []

    def click(self, by_js: bool = False) -> None:
        if self.click_raises:
            raise RuntimeError("click blocked")

    def clear(self) -> None:
        if self.clear_raises:
            raise RuntimeError("clear error")

    def input(self, val: str) -> None:
        self.values.append(val)

    def eles(self, selector: str) -> list[object]:
        return list(self._eles_map.get(selector, []))


class _CalPage:
    def __init__(self) -> None:
        self.url = "https://example.com"
        self.title = "Normal Page"
        self.html = ""
        self.process_id: int | None = None
        self.wait = _CalWait()
        self.listen = _CalListen()
        self.scroll = _CalScroll()
        self.set = _CalSet()
        self.ele_map: dict[str, object] = {}
        self.eles_map: dict[str, list[object]] = {}
        self.ele_raises: set[str] = set()
        self.eles_raises: set[str] = set()
        self.run_js_map: dict[str, object] = {}
        self.run_js_raises: bool = False
        self.get_exc: Exception | None = None
        self.quit_type_error: bool = False
        self.quit_exc: Exception | None = None
        self.on_get: object = None

    def get(self, url: str, timeout: float = 10.0) -> None:
        self.url = url
        if self.get_exc is not None:
            raise self.get_exc
        if callable(self.on_get):
            self.on_get(self, url)

    def ele(self, selector: str, timeout: float = 0.5) -> object:
        if selector in self.ele_raises:
            raise RuntimeError(f"ele boom: {selector}")
        return self.ele_map.get(selector)

    def eles(self, selector: str, timeout: float = 0.5) -> list[object]:
        if selector in self.eles_raises:
            raise RuntimeError(f"eles boom: {selector}")
        return list(self.eles_map.get(selector, []))

    def run_js(self, script: str, *args: object) -> object:
        if self.run_js_raises:
            raise RuntimeError("js error")
        for prefix, val in self.run_js_map.items():
            if prefix in script:
                return val(script, *args) if callable(val) else val
        return None

    def quit(self, *args: object, **kwargs: object) -> None:
        if self.quit_type_error and kwargs:
            raise TypeError("legacy quit no kwargs")
        if self.quit_exc is not None:
            raise self.quit_exc


class _FakeChromeOptions:
    def set_local_port(self, p: int) -> None:
        return None

    def set_browser_path(self, p: str) -> None:
        return None

    def set_user_data_path(self, p: str) -> None:
        return None

    def set_pref(self, k: str, v: object) -> None:
        return None

    def set_timeouts(self, **kw: object) -> None:
        return None

    def set_load_mode(self, m: str) -> None:
        return None

    def no_imgs(self, flag: bool) -> None:
        return None

    def headless(self, flag: bool) -> None:
        return None

    def set_user_agent(self, ua: str) -> None:
        return None

    def set_argument(self, arg: str) -> None:
        return None


def _patch_browser(monkeypatch: pytest.MonkeyPatch, page_factory: object) -> None:
    monkeypatch.setattr(base_scraper, "ChromiumOptions", _FakeChromeOptions)
    monkeypatch.setattr(base_scraper, "ChromiumPage", page_factory)


def test_base_scraper_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.setattr(base_scraper.time, "sleep", lambda s: None)

    # 1. ProfileLock non-blocking, negative timeout cross-thread wait, release when empty, force same-thread release
    lock = base_scraper.ProfileLock("unit_lock")
    lock.release()  # empty owner no-op (135)
    assert lock.acquire(blocking=False) is True
    assert lock.acquire(blocking=False) is True  # same thread re-entrant
    lock.release(force=True)  # force release from owner thread (147->152)
    assert not lock.is_locked

    other_res: list[bool] = []
    assert lock.acquire(blocking=False) is True
    t_nonblock = threading.Thread(target=lambda: other_res.append(lock.acquire(blocking=False)))
    t_nonblock.start()
    t_nonblock.join()
    assert other_res == [False]  # 112

    wait_res: list[bool] = []
    ready_ev = threading.Event()

    def _wait_neg_timeout() -> None:
        ready_ev.set()
        wait_res.append(lock.acquire(blocking=True, timeout=-1.0))
        lock.release()

    t_wait = threading.Thread(target=_wait_neg_timeout)
    t_wait.start()
    ready_ev.wait(timeout=1.0)
    lock.release()
    t_wait.join(timeout=2.0)
    assert wait_res == [True]

    # 2. _apply_drissionpage_cdp_search_patch & KeyError handling & ImportError reload
    base_scraper._apply_drissionpage_cdp_search_patch()  # 33 early return when already patched
    from DrissionPage._pages.chromium_base import ChromiumBase

    with monkeypatch.context() as mp:
        mp.setattr(base_scraper, "_DRISSIONPAGE_SEARCH_PATCHED", False)
        mp.setattr(
            ChromiumBase,
            "_find_elements",
            lambda self, loc, to, index=1, relative=False, raise_err=None: (_ for _ in ()).throw(KeyError("searchId")),
        )
        base_scraper._apply_drissionpage_cdp_search_patch()
        mp.setitem(
            sys.modules,
            "DrissionPage._elements.none_element",
            SimpleNamespace(NoneElement=lambda s: (_ for _ in ()).throw(RuntimeError("ne fail"))),
        )
        assert ChromiumBase._find_elements(SimpleNamespace(), "loc", 1, index=1) is None  # 62-63

        # Re-raise non-searchId KeyError
        mp.setattr(base_scraper, "_DRISSIONPAGE_SEARCH_PATCHED", False)
        mp.setattr(
            ChromiumBase,
            "_find_elements",
            lambda self, loc, to, index=1, relative=False, raise_err=None: (_ for _ in ()).throw(KeyError("otherKey")),
        )
        base_scraper._apply_drissionpage_cdp_search_patch()
        with pytest.raises(KeyError, match="otherKey"):
            ChromiumBase._find_elements(SimpleNamespace(), "loc", 1)

        # Import failure inside _apply_drissionpage_cdp_search_patch (68-69)
        mp.setattr(base_scraper, "_DRISSIONPAGE_SEARCH_PATCHED", False)
        mp.setitem(sys.modules, "DrissionPage._elements.none_element", None)
        base_scraper._apply_drissionpage_cdp_search_patch()

    # Reload with blocked DrissionPage to cover lines 3-5
    orig_import = builtins.__import__
    try:

        def _block_dp(name: str, globals_d=None, locals_d=None, fromlist=(), level=0):
            if name == "DrissionPage" or name.startswith("DrissionPage."):
                raise ImportError("no DrissionPage")
            return orig_import(name, globals_d, locals_d, fromlist, level)

        with monkeypatch.context() as mp:
            mp.setattr(builtins, "__import__", _block_dp)
            reloaded = importlib.reload(base_scraper)
            assert reloaded.ChromiumPage is None and reloaded.ChromiumOptions is None
    finally:
        importlib.reload(base_scraper)

    # 3. kill_process_tree all failure & fallback branches (psutil errors, ImportError, Windows/POSIX)
    assert base_scraper.kill_process_tree(0) is False

    class _NoSuchProc(Exception):
        pass

    class _AccessDenied(Exception):
        pass

    fake_psutil_child = SimpleNamespace(kill=lambda: (_ for _ in ()).throw(_NoSuchProc("gone")))
    fake_psutil_proc = SimpleNamespace(children=lambda recursive=True: [fake_psutil_child], kill=lambda: None)
    fake_psutil_mod = SimpleNamespace(
        NoSuchProcess=_NoSuchProc,
        AccessDenied=_AccessDenied,
        Process=lambda pid: fake_psutil_proc,
        wait_procs=lambda procs, timeout=2: ([], []),
    )
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "psutil", fake_psutil_mod)
        assert base_scraper.kill_process_tree(9991) is True

        mp.setattr(fake_psutil_mod, "Process", lambda pid: (_ for _ in ()).throw(_NoSuchProc("missing")))
        assert base_scraper.kill_process_tree(9992) is True

        mp.setitem(
            sys.modules,
            "psutil",
            SimpleNamespace(Process=lambda pid: (_ for _ in ()).throw(_AccessDenied("denied"))),
        )
        mp.setattr(base_scraper.platform, "system", lambda: "Linux")
        killed_sigs: list[tuple[int, int]] = []
        mp.setattr(base_scraper.os, "kill", lambda pid, sig: killed_sigs.append((pid, sig)))
        assert base_scraper.kill_process_tree(9993) is True and len(killed_sigs) == 1

        mp.setitem(sys.modules, "psutil", fake_psutil_mod)
        mp.setattr(fake_psutil_mod, "Process", lambda pid: (_ for _ in ()).throw(RuntimeError("unexpected psutil")))

        mp.setattr(base_scraper.os, "kill", lambda pid, sig: (_ for _ in ()).throw(OSError("eperm")))
        assert base_scraper.kill_process_tree(9994) is False

        mp.setitem(sys.modules, "psutil", None)
        mp.setattr(base_scraper.platform, "system", lambda: "Windows")
        mp.setattr(base_scraper.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
        assert base_scraper.kill_process_tree(9995) is True

    # 4. _detect_browser_path / _detect_browser_major_version / _kill_stale_profile_processes / _cleanup_stale_profile_locks
    s_lazy = base_scraper.BaseScraper(lazy=True)
    with monkeypatch.context() as mp:
        mp.setattr(os.path, "exists", lambda p: False)
        assert s_lazy._detect_browser_path() is None

        # winreg empty/non-digit + winreg outer error + subprocess non-digit/hit/bad/err + non-win32
        reg_vals = iter([("", 1), ("abc.1", 1)])

        class _FakeRegKey:
            def __enter__(self) -> _FakeRegKey:
                return self

            def __exit__(self, *a: object) -> None:
                return None

        fake_winreg = SimpleNamespace(
            HKEY_CURRENT_USER=1,
            HKEY_LOCAL_MACHINE=2,
            OpenKey=lambda root, path: _FakeRegKey(),
            QueryValueEx=lambda k, name: next(reg_vals, ("badver", 1)),
        )
        mp.setattr(base_scraper.sys, "platform", "win32")
        mp.setitem(sys.modules, "winreg", fake_winreg)
        mp.setattr(
            base_scraper.subprocess,
            "run",
            lambda *a, **kw: SimpleNamespace(stdout="Google Chrome 1a.2 130.0.1\n", stderr=""),
        )
        assert s_lazy._detect_browser_major_version("chrome.exe") == "130"

        fake_winreg_err = SimpleNamespace(
            HKEY_CURRENT_USER=1,
            HKEY_LOCAL_MACHINE=2,
            OpenKey=lambda root, path: (_ for _ in ()).throw(FileNotFoundError("no key")),
        )
        mp.setitem(sys.modules, "winreg", fake_winreg_err)
        mp.setattr(base_scraper.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="nodots", stderr=""))
        assert s_lazy._detect_browser_major_version("chrome.exe") == "131"

        mp.setitem(sys.modules, "winreg", SimpleNamespace())

        mp.setattr(base_scraper.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("exec fail")))
        assert s_lazy._detect_browser_major_version("chrome.exe") == "131"

        mp.setitem(sys.modules, "winreg", None)
        mp.setattr(base_scraper.sys, "platform", "linux")
        assert s_lazy._detect_browser_major_version(None) == "131"

    # _kill_stale_profile_processes + _cleanup_stale_profile_locks
    prof_dir = tmp_path / "stale_prof"
    prof_dir.mkdir(parents=True)
    lock_p = prof_dir / "LOCK"
    lock_p.write_text("x", encoding="utf-8")
    resolved_prof = prof_dir.resolve()

    with monkeypatch.context() as mp:
        # Fill _CLEAN_PROFILE_DIRS >= 256 to cover eviction on both 418 and 450
        orig_clean = set(base_scraper._CLEAN_PROFILE_DIRS)
        orig_active = set(base_scraper._ACTIVE_BROWSER_PIDS)
        try:
            base_scraper._CLEAN_PROFILE_DIRS.update(Path(f"fake_clean_{idx}") for idx in range(260))
            base_scraper._ACTIVE_BROWSER_PIDS.add(8880)

            p_nonbrowser = SimpleNamespace(pid=7001, info={"name": "python.exe", "cmdline": []})
            p_child_active = SimpleNamespace(
                pid=7002,
                info={"name": "chrome.exe", "cmdline": [str(resolved_prof)]},
                ppid=lambda: 8880,
            )
            p_ppid_err = SimpleNamespace(
                pid=7003,
                info={"name": "msedge.exe", "cmdline": None},
                ppid=lambda: (_ for _ in ()).throw(RuntimeError("ppid err")),
                cmdline=lambda: ["--user-data-dir=/unrelated"],
            )
            p_nosuch = SimpleNamespace(
                pid=7004,
                info={"name": "chromium.exe", "cmdline": None},
                ppid=lambda: 1,
                cmdline=lambda: (_ for _ in ()).throw(_NoSuchProc("gone")),
            )
            p_boom = SimpleNamespace(
                pid=7005,
                info={"name": "chrome.exe", "cmdline": None},
                ppid=lambda: 1,
                cmdline=lambda: (_ for _ in ()).throw(RuntimeError("weird")),
            )
            stale_psutil = SimpleNamespace(
                NoSuchProcess=_NoSuchProc,
                AccessDenied=_AccessDenied,
                process_iter=lambda attrs=None: [p_nonbrowser, p_child_active, p_ppid_err, p_nosuch, p_boom],
            )
            mp.setitem(sys.modules, "psutil", stale_psutil)
            mp.setattr(Path, "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(PermissionError("locked")))
            base_scraper.BaseScraper._cleanup_stale_profile_locks(prof_dir)

            # ImportError & outer exception in _kill_stale_profile_processes
            mp.setitem(sys.modules, "psutil", None)
            base_scraper.BaseScraper._kill_stale_profile_processes(prof_dir)
            mp.setitem(
                sys.modules,
                "psutil",
                SimpleNamespace(process_iter=lambda attrs=None: (_ for _ in ()).throw(RuntimeError("iter err"))),
            )
            base_scraper.BaseScraper._kill_stale_profile_processes(prof_dir)
        finally:
            base_scraper._CLEAN_PROFILE_DIRS.clear()
            base_scraper._CLEAN_PROFILE_DIRS.update(orig_clean)
            base_scraper._ACTIVE_BROWSER_PIDS.clear()
            base_scraper._ACTIVE_BROWSER_PIDS.update(orig_active)

    # 5. _initialize_browser edge cases + ensure_browser error / mid-init close / context manager
    with monkeypatch.context() as mp:
        mp.setattr(base_scraper, "ChromiumOptions", None)
        assert s_lazy._initialize_browser(True) is None

    # ChromiumPage fails once -> fallback recovers cleanly, PID via ._browser & _process_id & raising
    pages_created = {"n": 0}
    rec_page = _CalPage()
    rec_page._browser = SimpleNamespace(process_id=32101)
    with monkeypatch.context() as mp:
        mp.setattr(base_scraper, "ChromiumOptions", _FakeChromeOptions)

        def _fail_once_page(opts: object) -> _CalPage:
            pages_created["n"] += 1
            if pages_created["n"] == 1:
                raise RuntimeError("port in use")
            return rec_page

        mp.setattr(base_scraper, "ChromiumPage", _fail_once_page)
        mp.setattr(os.path, "exists", lambda p: False)
        orig_clean = set(base_scraper._CLEAN_PROFILE_DIRS)
        try:
            base_scraper._CLEAN_PROFILE_DIRS.update(Path(f"fake_c_{i}") for i in range(260))
            s_prof = base_scraper.BaseScraper(
                headless=True, profile_name="clean_recover", load_mode="unknown", lazy=True
            )
            got = s_prof._initialize_browser(True)
            assert got is rec_page and s_prof.browser_pid == 32101
            s_prof.close()
        finally:
            base_scraper._CLEAN_PROFILE_DIRS.clear()
            base_scraper._CLEAN_PROFILE_DIRS.update(orig_clean)

    # _initialize_browser fallback ALSO fails + _process_id + PID getattr raising
    with monkeypatch.context() as mp:
        mp.setattr(base_scraper, "ChromiumOptions", _FakeChromeOptions)
        mp.setattr(base_scraper, "ChromiumPage", lambda opts: (_ for _ in ()).throw(RuntimeError("all ports fail")))
        assert s_lazy._initialize_browser(True) is None

        # PID via _process_id vs property raising
        class _RaisingPidPage(_CalPage):
            @property
            def browser(self) -> object:
                raise RuntimeError("pid attr err")

        s_pid1 = base_scraper.BaseScraper(lazy=True)
        mp.setattr(base_scraper, "ChromiumPage", lambda opts: SimpleNamespace(_process_id=44401))
        assert s_pid1._initialize_browser(True) is not None and s_pid1.browser_pid == 44401

        s_pid2 = base_scraper.BaseScraper(lazy=True)
        mp.setattr(base_scraper, "ChromiumPage", lambda opts: _RaisingPidPage())
        assert s_pid2._initialize_browser(True) is not None and s_pid2.browser_pid is None

    # ensure_browser: _initialize_browser raises -> closes lock cleanly (261-263)
    import socket

    with monkeypatch.context() as mp:
        mp.setattr(base_scraper, "ChromiumOptions", _FakeChromeOptions)
        mp.setattr(base_scraper, "ChromiumPage", lambda opts: SimpleNamespace(quit=lambda **kw: None))
        s_init_err = base_scraper.BaseScraper(profile_name="err_init_prof", lazy=True)
        mp.setattr(socket, "socket", lambda *a: (_ for _ in ()).throw(RuntimeError("sock err")))
        with pytest.raises(RuntimeError, match="sock err"):
            s_init_err.ensure_browser()

    # ensure_browser: mid-init close with quit TypeError -> generic Exception + temp dir + browser_pid
    with monkeypatch.context() as mp:
        mp.setattr(base_scraper, "ChromiumOptions", _FakeChromeOptions)
        mp.setattr(base_scraper, "kill_process_tree", lambda pid: False)
        mid_page = _CalPage()
        setattr(mid_page, "process_id", 55501)
        mid_page.quit_type_error = True
        s_mid = base_scraper.BaseScraper(headless=True, lazy=True)
        tmp_fake = tmp_path / "ephemeral_dir"
        tmp_fake.mkdir()

        def _mid_page_factory(opts: object) -> _CalPage:
            s_mid.is_closed = True
            s_mid._temp_profile_dir = tmp_fake
            return mid_page

        mp.setattr(base_scraper, "ChromiumPage", _mid_page_factory)
        assert s_mid.ensure_browser() is None

        # Variant where mid-init returns None cleanly (267->274)
        s_mid_none = base_scraper.BaseScraper(headless=True, lazy=True)

        def _mid_none_factory(opts: object) -> object:
            s_mid_none.is_closed = True
            return None

        mp.setattr(base_scraper, "ChromiumPage", _mid_none_factory)
        assert s_mid_none.ensure_browser() is None

        # Variant where mid-init quit raises generic Exception and browser_pid=55502
        mid_page2 = _CalPage()
        mid_page2.quit_exc = RuntimeError("mid quit err")
        s_mid2 = base_scraper.BaseScraper(headless=True, lazy=True)

        def _mid_page_factory2(opts: object) -> _CalPage:
            s_mid2.is_closed = True
            s_mid2.browser_pid = 55502
            return mid_page2

        mp.setattr(base_scraper, "ChromiumPage", _mid_page_factory2)
        assert s_mid2.ensure_browser() is None

    # Context manager + _is_cloudflare_challenge + navigate_with_fallback + _fallback + close
    with base_scraper.BaseScraper(lazy=True) as ctx_s:
        assert ctx_s._is_cloudflare_challenge() is False
        assert ctx_s._handle_cloudflare_challenge() is False
        ctx_s.page = _CalPage()
        ctx_s.page.ele_raises.add(
            "css:#challenge-running, #challenge-stage, div.cf-turnstile, #turnstile-wrapper, #cf-wrapper"
        )
        assert ctx_s._is_cloudflare_challenge() is False  # caught 570-571

        # iframe match (565-569)
        cf_iframe_page = _CalPage()
        cf_iframe_page.ele_map[
            'xpath://iframe[contains(@src, "challenges.cloudflare.com") or contains(@src, "turnstile")]'
        ] = object()
        ctx_s.page = cf_iframe_page
        assert ctx_s._is_cloudflare_challenge() is True

    # navigate_with_fallback branches: is_closed, page=None after ensure_browser, wait_selector=None, searchId KeyError, non-searchId KeyError
    closed_nav = base_scraper.BaseScraper(lazy=True)
    closed_nav.is_closed = True
    assert closed_nav.navigate_with_fallback("https://example.com") is False

    with monkeypatch.context() as mp:
        mp.setattr(base_scraper, "ChromiumOptions", None)
        no_page_nav = base_scraper.BaseScraper(lazy=True)
        assert no_page_nav.navigate_with_fallback("https://example.com", disable_fallback=True) is False
        assert no_page_nav.navigate_with_fallback("https://example.com", disable_fallback=False) is False

    nav_page = _CalPage()
    _patch_browser(monkeypatch, lambda opts: nav_page)
    monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "false")
    s_nav = base_scraper.BaseScraper(lazy=True)
    s_nav.ensure_browser()
    assert s_nav.navigate_with_fallback("https://example.com", wait_selector=None) is True  # 638

    nav_page.wait = _CalWait(exc=KeyError("searchId lost"))
    nav_page.ele_map["css:.ok"] = object()
    assert s_nav.navigate_with_fallback("https://example.com", wait_selector="css:.ok") is True  # 613-618

    nav_page.wait = _CalWait(exc=KeyError("other_key"))
    assert s_nav.navigate_with_fallback("https://example.com", wait_selector="css:.ok", disable_fallback=True) is False

    # Non-headless Cloudflare challenge unresolved (626->632)
    cf_non_hl = base_scraper.BaseScraper(headless=False, lazy=True)
    cf_non_hl.page = cf_iframe_page
    cf_non_hl.page.wait = _CalWait(result=False)
    assert (
        cf_non_hl.navigate_with_fallback("https://example.com", wait_selector="css:.missing", disable_fallback=True)
        is False
    )

    # _fallback: is_closed, not headless, init fails, CF + wait_selector=None, get raises
    s_fb = base_scraper.BaseScraper(lazy=True)
    s_fb.is_closed = True
    assert s_fb._fallback("https://example.com") is False

    s_fb2 = base_scraper.BaseScraper(headless=False, lazy=True)
    assert s_fb2._fallback("https://example.com") is False  # 649-650

    monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "true")
    with monkeypatch.context() as mp:
        mp.setattr(base_scraper, "ChromiumOptions", None)
        s_fb_nopage = base_scraper.BaseScraper(headless=True, lazy=True)
        assert s_fb_nopage._fallback("https://example.com") is False  # 675

    fb_page = _CalPage()
    fb_page.title = "Just a moment..."
    _patch_browser(monkeypatch, lambda opts: fb_page)
    s_fb_ok = base_scraper.BaseScraper(headless=True, lazy=True)
    assert s_fb_ok._fallback("https://example.com", wait_selector=None) is True  # 688

    fb_page.get_exc = RuntimeError("fb get fail")
    s_fb_err = base_scraper.BaseScraper(headless=True, lazy=True)
    assert s_fb_err._fallback("https://example.com") is False  # 690-691

    # close(): pid from _browser & raising, quit TypeError, kill_process_tree False with profile_name, lock release err, temp rmtree err
    s_close = base_scraper.BaseScraper(profile_name="close_prof", lazy=True)
    s_close.page = _CalPage()
    s_close.page._browser = SimpleNamespace(process_id=66601)
    s_close.page.quit_type_error = True
    setattr(
        s_close,
        "_profile_lock",
        SimpleNamespace(release=lambda expected_owner=None: (_ for _ in ()).throw(RuntimeError("rel err"))),
    )
    tmp_rm = tmp_path / "tmp_rm_err"
    tmp_rm.mkdir()
    s_close._temp_profile_dir = tmp_rm
    with monkeypatch.context() as mp:
        mp.setattr(base_scraper, "kill_process_tree", lambda pid: False)
        mp.setattr(base_scraper.shutil, "rmtree", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("rm err")))
        s_close._acquired_profile_lock = True
        s_close.close()

    # close() where reading page.browser raises (707-708)
    class _BrokenBrowserAttrPage(_CalPage):
        @property
        def browser(self) -> object:
            raise RuntimeError("attr boom")

    s_close2 = base_scraper.BaseScraper(lazy=True)
    s_close2.page = _BrokenBrowserAttrPage()
    s_close2.close()


@pytest.mark.asyncio
async def test_calendar_finnhub_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    orig_async_sleep = asyncio.sleep
    monkeypatch.setattr(calendar_finnhub.time, "sleep", lambda s: None)
    monkeypatch.setattr(calendar_finnhub.asyncio, "sleep", lambda s: orig_async_sleep(0))
    orig_cb = dict(http_retry._CIRCUIT_BREAKER)
    try:
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = False
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 0.0
        http_retry._CIRCUIT_BREAKER.clear()

        # Cooldown expiry reset (81-83)
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = True
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 1.0
        assert calendar_finnhub.FinnhubCalendarScraper._in_403_cooldown() is False

        # Missing API key
        monkeypatch.setenv("FINNHUB_API_KEY", "")
        no_key = calendar_finnhub.FinnhubCalendarScraper(api_key="")
        assert no_key.fetch_today_events() == []
        assert await no_key.afetch_today_events() == []
        assert no_key.fetch_earnings_calendar() == []
        assert await no_key.afetch_earnings_calendar() == []

        sc = calendar_finnhub.FinnhubCalendarScraper(api_key="demo-key")

        # 403 cooldown skip
        calendar_finnhub.FinnhubCalendarScraper._record_403()
        assert sc.fetch_today_events() == []
        assert await sc.afetch_today_events() == []
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = False
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 0.0

        # Circuit breaker open skip (107-108, 222-223)
        http_retry._CIRCUIT_BREAKER["finnhub.io"] = time.time() + 120.0
        assert sc.fetch_today_events() == []
        assert await sc.afetch_today_events() == []
        http_retry._CIRCUIT_BREAKER.pop("finnhub.io", None)

        # Sync HTTP fetch responses via fetch_public_url_sync
        def _use_sync_seq(mp: pytest.MonkeyPatch, seq: list[object]) -> None:
            def _pop_sync(*_a: object, **_kw: object) -> tuple[int, str, bytes]:
                nxt = seq.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                assert isinstance(nxt, tuple)
                return nxt

            mp.setattr(calendar_finnhub, "fetch_public_url_sync", _pop_sync)

        # 403 sync
        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(403, "text/plain", b"")])
            assert sc.fetch_today_events() == []
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = False
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 0.0

        # 429, 503, RuntimeError exhausting retries
        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(429, "text/plain", b""), (503, "text/plain", b""), RuntimeError("net err")])
            with pytest.raises(calendar_finnhub.ScraperFetchError, match="net err"):
                sc.fetch_today_events()
        http_retry._CIRCUIT_BREAKER.pop("finnhub.io", None)

        # 400 immediate ScraperFetchError
        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(400, "text/plain", b"")])
            with pytest.raises(calendar_finnhub.ScraperFetchError, match="HTTP 400"):
                sc.fetch_today_events()

        # 200 success + parse edge cases + heartbeat exception
        sample_cal = {
            "economicCalendar": [
                {
                    "event": "US CPI",
                    "country": "US",
                    "impact": "high",
                    "actual": "3.1",
                    "estimate": "3.0%",
                    "prev": "--",
                    "unit": "%",
                    "time": "2026-11-20 13:30:00",
                },
                "not-a-dict-raises-in-parse",
            ]
        }
        sample_cal_bytes = json.dumps(sample_cal).encode("utf-8")
        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(200, "application/json", sample_cal_bytes)])
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources.circuit_breaker.record_feed_heartbeat",
                lambda *a, **kw: None,
            )
            assert len(sc.fetch_today_events()) == 1

        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(200, "application/json", sample_cal_bytes)])
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources.circuit_breaker.record_feed_heartbeat",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("hb err")),
            )
            evs = sc.fetch_today_events()
            assert len(evs) == 1 and evs[0].actual == "3.1%" and evs[0].forecast == "3.0%" and evs[0].previous is None

        # Earnings sync: symbol & 200 vs 404 error
        with monkeypatch.context() as mp:
            _use_sync_seq(
                mp,
                [(200, "application/json", json.dumps({"earningsCalendar": [{"symbol": "AAPL"}]}).encode("utf-8"))],
            )
            assert sc.fetch_earnings_calendar(symbol="aapl") == [{"symbol": "AAPL"}]

        with monkeypatch.context() as mp:
            _use_sync_seq(mp, [(404, "text/plain", b"")])
            with pytest.raises(calendar_finnhub.ScraperFetchError, match="earnings"):
                sc.fetch_earnings_calendar()

        # Async afetch_today_events + afetch_earnings_calendar via HttpClientFactory.fetch_public_url
        def _use_async_seq(seq: list[tuple[int, object] | Exception]) -> None:
            queue = list(seq)

            async def _fetch_pub(*_a: object, **_kw: object) -> tuple[int, str, bytes]:
                nxt = queue.pop(0)
                if isinstance(nxt, Exception):
                    raise nxt
                code, payload = nxt
                body = json.dumps(payload).encode("utf-8") if payload is not None else b""
                return code, "application/json", body

            monkeypatch.setattr(
                calendar_finnhub.HttpClientFactory,
                "get_instance",
                lambda: SimpleNamespace(fetch_public_url=_fetch_pub),
            )

        _use_async_seq([(403, None)])
        assert await sc.afetch_today_events() == []
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = False
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 0.0

        _use_async_seq([(429, None), (502, None), RuntimeError("async net err")])
        with pytest.raises(calendar_finnhub.ScraperFetchError, match="async net err"):
            await sc.afetch_today_events()
        http_retry._CIRCUIT_BREAKER.pop("finnhub.io", None)

        _use_async_seq([(400, None)])
        with pytest.raises(calendar_finnhub.ScraperFetchError, match="HTTP 400"):
            await sc.afetch_today_events()

        _use_async_seq([(200, sample_cal)])
        with monkeypatch.context() as mp:
            mp.setattr(
                "monika.infrastructure.data_ingestion.sources.circuit_breaker.record_feed_heartbeat",
                lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("async hb err")),
            )
            a_evs = await sc.afetch_today_events()
            assert len(a_evs) == 1

        _use_async_seq([(200, {"earningsCalendar": [{"symbol": "MSFT"}]})])
        assert await sc.afetch_earnings_calendar(symbol="msft") == [{"symbol": "MSFT"}]

        _use_async_seq([(500, None)])
        with pytest.raises(calendar_finnhub.ScraperFetchError, match="earnings"):
            await sc.afetch_earnings_calendar()
    finally:
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_detected = False
        calendar_finnhub.FinnhubCalendarScraper._endpoint_403_until = 0.0
        http_retry._CIRCUIT_BREAKER.clear()
        http_retry._CIRCUIT_BREAKER.update(orig_cb)


def test_calendar_forexfactory_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(calendar_forexfactory, "DATA_DIR", tmp_path)
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "false")

    # _clean_val & _write_cache_atomic edge cases
    assert calendar_forexfactory._clean_val(None) is None
    assert calendar_forexfactory._clean_val("--") is None
    assert calendar_forexfactory._clean_val("2.5%") == "2.5%"
    cache_file = tmp_path / "cache" / "ff_calendar_thisweek.json"
    calendar_forexfactory._write_cache_atomic(cache_file, [])  # 57 empty early return

    with monkeypatch.context() as mp:
        mp.setattr(
            calendar_forexfactory.os, "replace", lambda s, d: (_ for _ in ()).throw(RuntimeError("replace fail"))
        )
        mp.setattr(calendar_forexfactory.os, "unlink", lambda p: (_ for _ in ()).throw(OSError("unlink fail")))
        with pytest.raises(RuntimeError, match="replace fail"):
            calendar_forexfactory._write_cache_atomic(cache_file, [{"title": "x"}])

    # _fetch_faireconomy_feed_http branches (SSRF, non-200, exception, oversized, non-list)
    with pytest.raises(calendar_forexfactory.SSRFViolationError):
        calendar_forexfactory._fetch_faireconomy_feed_http("http://127.0.0.1/private.json")

    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "fetch_public_url_sync", lambda *a, **kw: (429, "text/plain", b""))
        assert calendar_forexfactory._fetch_faireconomy_feed_http("https://nfs.faireconomy.media/x.json") is None
        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (_ for _ in ()).throw(ValueError("exceeded cap")),
        )
        assert calendar_forexfactory._fetch_faireconomy_feed_http("https://nfs.faireconomy.media/x.json") is None
        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (200, "application/json", b"x" * (calendar_forexfactory._MAX_FEED_BYTES + 1)),
        )
        assert calendar_forexfactory._fetch_faireconomy_feed_http("https://nfs.faireconomy.media/x.json") is None
        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (200, "application/json", b'{"not": "a list"}'),
        )
        assert calendar_forexfactory._fetch_faireconomy_feed_http("https://nfs.faireconomy.media/x.json") is None

    # _parse_faireconomy_items (non-dict, naive date, bad date, duplicate, custom dateutil no isoparse)
    raw_items = json.loads(
        json.dumps(
            [
                "non-dict",
                {"title": "NFP", "country": "USD", "impact": "High", "date": "2026-11-20T08:30:00", "actual": "200K"},
                {"title": "NFP", "country": "USD", "impact": "High", "date": "2026-11-20T08:30:00"},
                {"title": "BadDate", "country": "", "impact": "Weird", "date": "not-a-date"},
            ]
        )
    )
    parsed = calendar_forexfactory._parse_faireconomy_items(raw_items)
    assert len(parsed) == 2

    ff = calendar_forexfactory.ForexFactoryCalendarScraper(lazy=True)
    ff._save_to_cache([])
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "DATA_DIR", tmp_path)
        bad_f = tmp_path / "cache" / "ff_calendar_thisweek.json"
        bad_f.parent.mkdir(parents=True, exist_ok=True)
        bad_f.write_text("{bad-json", encoding="utf-8")
        assert ff._load_from_cache(max_age_seconds=3600) is None
        bad_f.write_text('{"not": "list"}', encoding="utf-8")
        assert ff._load_from_cache(max_age_seconds=3600) is None
        old_ts = time.time() - 99999
        os.utime(bad_f, (old_ts, old_ts))
        assert ff._load_from_cache(max_age_seconds=10) is None

    # Cache write error in _save_to_cache
    reg_file = tmp_path / "not_a_dir"
    reg_file.write_text("x", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "DATA_DIR", reg_file)
        ff._save_to_cache([{"title": "A"}])

    # fetch_feed_events: HTTP fail -> browser JS ok & error -> stale cache hit
    ff_page = _CalPage()
    ff_page.run_js_map["document.body.innerText"] = json.dumps(
        [{"title": "CPI", "country": "USD", "impact": "High", "date": "2026-11-20T08:30:00Z", "actual": "3.0%"}]
    )
    ff.page = ff_page
    with monkeypatch.context() as mp:
        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("http fail")),
        )
        evs_js = ff.fetch_feed_events(ignore_cache=True)
        assert len(evs_js) == 1

        ff_page.run_js_raises = True
        stale_res = ff.fetch_feed_events(ignore_cache=True)
        assert len(stale_res) == 1  # served from 24h stale cache after save!

        cache_file.unlink(missing_ok=True)
        assert ff.fetch_feed_events(ignore_cache=True) == []

        # _fetch_faireconomy_feed_http empty list + run_js non-'[' and dict JSON
        mp.setattr(calendar_forexfactory, "fetch_public_url_sync", lambda *a, **kw: (200, "application/json", b"[]"))
        ff_page.run_js_raises = False
        ff_page.run_js_map["document.body.innerText"] = "not json"
        assert ff.fetch_feed_events(ignore_cache=True) == []
        ff_page.run_js_map["document.body.innerText"] = '[{"date":"not-a-date"}]'
        assert len(ff.fetch_feed_events(ignore_cache=True)) == 1
        cache_file.unlink(missing_ok=True)
        ff_page.run_js_map["document.body.innerText"] = "{}"
        assert ff.fetch_feed_events(ignore_cache=True) == []

        # page=None on empty HTTP response (234->246) + HTTP feed success + prefer_feed=True return (229, 270)
        ff.page = None
        assert ff.fetch_feed_events(ignore_cache=True) == []
        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (
                200,
                "application/json",
                b'[{"title":"CPI","country":"USD","impact":"High","date":"2026-11-20T08:30:00Z"}]',
            ),
        )
        evs_direct = ff.fetch_events(prefer_feed=True, ignore_cache=True)
        assert len(evs_direct) == 1 and evs_direct[0].event_name == "CPI"
        assert len(ff.fetch_feed_events(ignore_cache=False)) == 1
        cache_file.unlink(missing_ok=True)
        ff.page = ff_page

    # fetch_events HTML scraper branches (prefer_feed=False, fail nav, no page, no table, rows parsing, is_closed breaks)
    html_ff = """
    <table class="calendar__table">
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date"><span class="date">Nov 20</span></td>
        <td class="calendar__time">All Day</td>
        <td class="calendar__currency">USD</td>
        <td class="calendar__impact"><span class="icon--ff-impact-red"></span></td>
        <td class="calendar__event">CPI</td>
        <td class="calendar__actual">3.0%</td>
        <td class="calendar__forecast">2.9%</td>
        <td class="calendar__previous">2.8%</td>
      </tr>
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date">2026-11-21</td>
        <td class="calendar__time">8:30am</td>
        <td class="calendar__currency">EUR</td>
        <td class="calendar__impact"><span class="icon--ff-impact-ora"></span></td>
        <td class="calendar__event">PMI</td>
      </tr>
      <tr class="calendar__row">
        <td class="calendar__time">bad_non_ampm</td>
        <td class="calendar__currency">GBP</td>
        <td class="calendar__impact"><span class="icon--ff-impact-yel"></span></td>
        <td class="calendar__event">GDP</td>
      </tr>
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date">2026-11-20</td>
        <td class="calendar__time">8:30am UTC</td>
        <td class="calendar__currency">CHF</td>
        <td class="calendar__impact"><span class="icon--ff-impact-other"></span></td>
        <td class="calendar__event">SNB Speech</td>
      </tr>
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date">Nov 20</td>
        <td class="calendar__time">invalid_time_fallback</td>
        <td class="calendar__currency">AUD</td>
        <td class="calendar__event">RBA Note</td>
      </tr>
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date">InvalidDateStrXYZ</td>
        <td class="calendar__time">9:00pm</td>
        <td class="calendar__currency">JPY</td>
        <td class="calendar__impact"></td>
        <td class="calendar__event">Rate</td>
      </tr>
      <tr class="calendar__row calendar__row--new-day">
        <td class="calendar__date"></td>
        <td class="calendar__time">bad_non_ampm</td>
        <td class="calendar__currency">NZD</td>
        <td class="calendar__event">SkippedEmptyDate</td>
      </tr>
      <tr class="calendar__row">
        <td class="calendar__currency">CAD</td>
      </tr>
      <tr class="calendar__row">
        <td class="calendar__event">NoCcy</td>
      </tr>
    </table>
    """
    html_page = _CalPage()
    html_page.wait = _CalWait(result=True)
    html_page.html = html_ff
    _patch_browser(monkeypatch, lambda opts: html_page)

    ff_html = calendar_forexfactory.ForexFactoryCalendarScraper(lazy=True)
    ff_html.ensure_browser()
    # Test prefer_feed=True empty falling through + Dec->Jan / Jan->Dec + fallback date parsing
    with monkeypatch.context() as mp:
        mp.setattr(ff_html, "fetch_feed_events", lambda **kw: [])
        ff_evs = ff_html.fetch_events(prefer_feed=True)
        assert len(ff_evs) == 12

    orig_dt = calendar_forexfactory.datetime

    class _DecDatetime(orig_dt):
        @classmethod
        def now(cls, tz=None):
            return orig_dt(2026, 12, 30, 12, 0, tzinfo=tz)

    class _JanDatetime(orig_dt):
        @classmethod
        def now(cls, tz=None):
            return orig_dt(2027, 1, 2, 12, 0, tzinfo=tz)

    html_page.html = (
        '<table class="calendar__table"><tr class="calendar__row calendar__row--new-day">'
        '<td class="calendar__date">Jan 2</td><td class="calendar__time">9:00am</td>'
        '<td class="calendar__currency">USD</td><td class="calendar__event">NY</td></tr></table>'
    )
    ff_html.urls = ["https://www.forexfactory.com/1"]
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "datetime", _DecDatetime)
        assert ff_html.fetch_events(prefer_feed=False)[0].time.startswith("2027-")

    html_page.html = (
        '<table class="calendar__table"><tr class="calendar__row calendar__row--new-day">'
        '<td class="calendar__date">Dec 30</td><td class="calendar__time">9:00am</td>'
        '<td class="calendar__currency">USD</td><td class="calendar__event">PrevY</td></tr>'
        '<tr class="calendar__row calendar__row--new-day">'
        '<td class="calendar__time">9:30am</td><td class="calendar__currency">EUR</td>'
        '<td class="calendar__event">NoDateTd</td></tr>'
        '<tr class="calendar__row calendar__row--new-day">'
        '<td class="calendar__date">Nov 20</td><td class="calendar__time">99:99am</td>'
        '<td class="calendar__currency">GBP</td><td class="calendar__event">BadTimeGoodDate</td></tr></table>'
    )
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "datetime", _JanDatetime)
        evs_mixed = ff_html.fetch_events(prefer_feed=False)
        assert evs_mixed[0].time.startswith("2026-") and len(evs_mixed) == 3

    # 245->247 (navigate True while is_closed set inside) & 250 (navigate True while page=None)
    ff_isclosed = calendar_forexfactory.ForexFactoryCalendarScraper(lazy=True)
    ff_isclosed.urls = ["https://www.forexfactory.com/1"]
    with monkeypatch.context() as mp:
        mp.setattr(
            ff_isclosed,
            "navigate_with_fallback",
            lambda *a, **kw: setattr(ff_isclosed, "is_closed", True) or True,
        )
        assert ff_isclosed.fetch_events(prefer_feed=False) == []

    ff_nop = calendar_forexfactory.ForexFactoryCalendarScraper(lazy=True)
    ff_nop.urls = ["https://www.forexfactory.com/1"]
    with monkeypatch.context() as mp:
        mp.setattr(ff_nop, "navigate_with_fallback", lambda *a, **kw: True)
        assert ff_nop.fetch_events(prefer_feed=False) == []
    ff_html.close()

    # Empty table, no page, failed nav, is_closed mid-rows & mid-urls
    ff_edge = calendar_forexfactory.ForexFactoryCalendarScraper(lazy=True)
    ff_edge.urls = ["https://www.forexfactory.com/1", "https://www.forexfactory.com/2"]
    no_tbl_page = _CalPage()
    no_tbl_page.wait = _CalWait(result=True)
    no_tbl_page.html = "<html><body>no table</body></html>"
    ff_edge.page = no_tbl_page
    assert ff_edge.fetch_events(prefer_feed=False) == []

    ff_fail_nav = calendar_forexfactory.ForexFactoryCalendarScraper(lazy=True)
    fail_nav_page = _CalPage()
    fail_nav_page.wait = _CalWait(result=False)
    ff_fail_nav.page = fail_nav_page
    assert ff_fail_nav.fetch_events(prefer_feed=False) == []

    # is_closed during row loop
    ff_mid_row = calendar_forexfactory.ForexFactoryCalendarScraper(lazy=True)

    class _CloseOnSecondHtml(_CalPage):
        @property
        def html(self) -> str:
            return html_ff

        @html.setter
        def html(self, val: str) -> None:
            return None

    close_page = _CloseOnSecondHtml()
    close_page.wait = _CalWait(result=True)
    ff_mid_row.page = close_page
    orig_san = calendar_forexfactory.PromptInjectionScanner.sanitize_or_block
    with monkeypatch.context() as mp:
        mp.setattr(
            calendar_forexfactory.PromptInjectionScanner,
            "sanitize_or_block",
            lambda txt, source="": setattr(ff_mid_row, "is_closed", True) or orig_san(txt, source=source),
        )
        ff_mid_row.fetch_events(prefer_feed=False)

    # fetch_forexfactory_feed_direct: fresh cache, corrupt cache -> http, stale 24h cache, no cache -> []
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(
        json.dumps([{"title": "DirectCache", "country": "USD", "date": "2026-11-20T08:00:00Z"}]), encoding="utf-8"
    )
    assert len(calendar_forexfactory.fetch_forexfactory_feed_direct()) == 1

    stale_ts = time.time() - 7200
    os.utime(cache_file, (stale_ts, stale_ts))
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "fetch_public_url_sync", lambda *a, **kw: (503, "text/plain", b""))
        assert len(calendar_forexfactory.fetch_forexfactory_feed_direct(max_cache_age=60)) == 1

        cache_file.write_text("{corrupt", encoding="utf-8")
        assert calendar_forexfactory.fetch_forexfactory_feed_direct(ignore_cache=False) == []

        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (
                200,
                "application/json",
                json.dumps([{"title": "FreshHTTP", "country": "EUR", "date": "2026-11-20T08:00:00Z"}]).encode("utf-8"),
            ),
        )
        assert len(calendar_forexfactory.fetch_forexfactory_feed_direct(ignore_cache=True)) == 1

        # Fresh non-list cache -> HTTP fail exception -> stale non-list / >86400 cache
        cache_file.write_text('{"not":"list"}', encoding="utf-8")
        mp.setattr(
            calendar_forexfactory,
            "fetch_public_url_sync",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("ff http boom")),
        )
        assert calendar_forexfactory.fetch_forexfactory_feed_direct(max_cache_age=999999) == []

        very_old = time.time() - 200000
        os.utime(cache_file, (very_old, very_old))
        assert calendar_forexfactory.fetch_forexfactory_feed_direct(max_cache_age=60) == []

        # _parse_forexfactory_table_html invalid HTML ValueError + async afetch_forexfactory_feed_direct paths
        assert calendar_forexfactory._parse_forexfactory_table_html("\x00", "https://ff.com") == []

        import asyncio as _ff_asyncio

        cache_file.unlink(missing_ok=True)

        async def _ff_async_ok(*_a: object, **_kw: object) -> tuple[int, str, bytes]:
            return (
                200,
                "application/json",
                json.dumps([{"title": "AsyncDirect", "country": "USD", "date": "2026-11-20T08:00:00Z"}]).encode(
                    "utf-8"
                ),
            )

        mp.setattr(
            calendar_forexfactory.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(fetch_public_url=_ff_async_ok),
        )

        assert len(_ff_asyncio.run(calendar_forexfactory.afetch_forexfactory_feed_direct(ignore_cache=True))) == 1
        # Fresh cache hit on afetch_forexfactory_feed_direct
        assert len(_ff_asyncio.run(calendar_forexfactory.afetch_forexfactory_feed_direct(max_cache_age=3600))) == 1

        # Error, SSRF & ValueError paths on afetch_forexfactory_feed_direct / _afetch_faireconomy_feed_http
        cache_file.unlink(missing_ok=True)
        mp.setattr(
            calendar_forexfactory.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(
                fetch_public_url=lambda *a, **kw: (_ for _ in ()).throw(
                    calendar_forexfactory.SSRFViolationError("loopback")
                )
            ),
        )
        assert _ff_asyncio.run(calendar_forexfactory.afetch_forexfactory_feed_direct(ignore_cache=True)) == []

        mp.setattr(
            calendar_forexfactory.HttpClientFactory,
            "get_instance",
            lambda: SimpleNamespace(
                fetch_public_url=lambda *a, **kw: (_ for _ in ()).throw(ValueError("exceeded cap"))
            ),
        )
        assert (
            _ff_asyncio.run(calendar_forexfactory._afetch_faireconomy_feed_http("https://ff.local/feed.json")) is None
        )
        assert _ff_asyncio.run(calendar_forexfactory.afetch_forexfactory_feed_direct(ignore_cache=True)) == []


def test_calendar_investing_full_coverage(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(calendar_investing, "DATA_DIR", tmp_path)
    monkeypatch.setattr("monika.core.paths.DATA_DIR", tmp_path)
    monkeypatch.setattr(calendar_investing.InvestingCalendarScraper, "CACHE_FILE", tmp_path / "cache" / "inv_cal.json")
    monkeypatch.setenv("SCRAPER_ALLOW_GUI_FALLBACK", "false")
    calendar_investing.InvestingCalendarScraper.clear_cache()

    assert calendar_investing.InvestingCalendarScraper.cleanup_profile_cache_bloat(None) == 0

    # Non-lazy init with profile_name vs None + clear_cache unlink failure + disk cache edge cases
    page_inv = _CalPage()
    page_inv.wait = _CalWait(result=True)
    _patch_browser(monkeypatch, lambda opts: page_inv)
    non_lazy = calendar_investing.InvestingCalendarScraper(lazy_browser=False, profile_name="inv_nonlazy")
    non_lazy.close()
    non_lazy_noprof = calendar_investing.InvestingCalendarScraper(lazy_browser=False, profile_name=None)
    non_lazy_noprof.close()

    # Disk cache read/write edge cases (expired memory, non-dict disk, expired disk, write OSError)
    c_file = calendar_investing.InvestingCalendarScraper.CACHE_FILE
    c_file.parent.mkdir(parents=True, exist_ok=True)
    calendar_investing.InvestingCalendarScraper._SHARED_CACHE[(False, "default")] = (time.time() - 99999.0, [])
    c_file.write_text("{corrupt-json", encoding="utf-8")
    assert calendar_investing.InvestingCalendarScraper.get_cached_events() is None
    c_file.write_text("[]", encoding="utf-8")
    assert calendar_investing.InvestingCalendarScraper.get_cached_events() is None
    c_file.write_text(json.dumps({"False_default": []}), encoding="utf-8")
    assert calendar_investing.InvestingCalendarScraper.get_cached_events() is None
    old_c = time.time() - 99999.0
    os.utime(c_file, (old_c, old_c))
    assert calendar_investing.InvestingCalendarScraper.get_cached_events() is None
    calendar_investing.InvestingCalendarScraper.save_cached_events(False, None, [])  # 165 empty return
    # Corrupt existing cache file gets overwritten safely by save_cached_events (179-180)
    c_file.write_text("{corrupt-json-for-save", encoding="utf-8")
    ev_sample = calendar_investing.CalendarEvent(
        time="2026-11-20T12:00:00Z", currency="USD", impact="High", event_name="NFP"
    )
    calendar_investing.InvestingCalendarScraper.save_cached_events(False, None, [ev_sample])
    assert len(calendar_investing.InvestingCalendarScraper.get_cached_events() or []) == 1

    not_dir_p = tmp_path / "not_dir_file"
    not_dir_p.write_text("x", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(calendar_investing.InvestingCalendarScraper, "CACHE_FILE", not_dir_p / "inv.json")
        calendar_investing.InvestingCalendarScraper.save_cached_events(False, None, [ev_sample])

    # clear_cache with unlink raising
    with monkeypatch.context() as mp:
        mp.setattr(Path, "unlink", lambda self, missing_ok=False: (_ for _ in ()).throw(PermissionError("no unlink")))
        calendar_investing.InvestingCalendarScraper.clear_cache()

    # ensure_browser: lock timeout fallback + init exception
    inv = calendar_investing.InvestingCalendarScraper(lazy_browser=True, profile_name="inv_lock_prof")
    with monkeypatch.context() as mp:
        mp.setattr(calendar_investing.ProfileLock, "acquire", lambda self, blocking=True, timeout=-1.0: False)
        assert inv.ensure_browser() is page_inv
        assert inv.ensure_browser() is page_inv  # cached self.page (82)
        inv.close()

    import socket

    inv_err = calendar_investing.InvestingCalendarScraper(lazy_browser=True, profile_name="inv_err_prof")
    with monkeypatch.context() as mp:
        mp.setattr(socket, "socket", lambda *a: (_ for _ in ()).throw(RuntimeError("sock err")))
        with pytest.raises(RuntimeError, match="sock err"):
            inv_err.ensure_browser()

    # _apply_time_filter_human_like: page=None, tab click ok & js fallback & search err, custom picker all branches
    inv_tf = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
    assert inv_tf._apply_time_filter_human_like("today") is False

    tf_page = _CalPage()
    inv_tf.page = tf_page
    tf_page.ele_map["#timeFrame_today"] = _CalElement(click_raises=True)
    assert inv_tf._apply_time_filter_human_like("today") is True  # click failed -> run_js click succeeded
    assert inv_tf._apply_time_filter_human_like("this week") is False  # no buttons -> custom missing

    # Tab ele lookup raises -> falls back to Custom dates -> picker missing after retry -> stop()
    tf_page.ele_raises.add("#timeFrame_nextWeek")
    tf_page.ele_map["tag:button@@text():Custom dates"] = _CalElement(click_raises=True)
    assert inv_tf._apply_time_filter_human_like("next week") is False

    # Picker found, date_inputs < 2 -> start_cell & end_cell missing (304->311, 312->319), then present + click & apply_btn missing
    picker_no_inputs = _CalElement(eles_map={"tag:input": []})
    tf_page.ele_map[
        "xpath://div[contains(@class, 'DateRangePicker') or contains(@class, 'date-range-picker') or @data-test='date-range-picker']"
    ] = picker_no_inputs
    assert inv_tf._apply_time_filter_human_like("other") is False
    now_tf = datetime.now(UTC)
    s_mmdd = now_tf.strftime("%m/%d/%Y")
    tf_page.ele_map[f'xpath://div[@data-date="{s_mmdd}"]'] = _CalElement(click_raises=True)
    assert inv_tf._apply_time_filter_human_like("other") is False  # apply_btn missing

    # Picker with 2 inputs throwing on clear + apply_btn click fallback + listen.wait returning packet vs None
    in1 = _CalElement(clear_raises=True)
    in2 = _CalElement()
    tf_page.ele_map[
        "xpath://div[contains(@class, 'DateRangePicker') or contains(@class, 'date-range-picker') or @data-test='date-range-picker']"
    ] = _CalElement(eles_map={"tag:input": [in1, in2]})
    tf_page.ele_map['xpath://button[contains(normalize-space(), "Apply") or @data-test="date-picker-apply"]'] = (
        _CalElement(click_raises=True)
    )
    tf_page.listen = _CalListen(wait_res={"ok": True})
    assert inv_tf._apply_time_filter_human_like("other") is True

    tf_page.listen = _CalListen(wait_res=None, stop_exc=RuntimeError("stop fail"))
    assert inv_tf._apply_time_filter_human_like("other") is False

    # Outer exception in custom dates
    tf_page.ele_raises.add("tag:button@@text():Custom dates")
    tf_page.ele_raises.add("xpath://button[contains(normalize-space(), 'Custom')]")
    assert inv_tf._apply_time_filter_human_like("other") is False

    # _find_calendar_table + _load_all_calendar_rows
    inv_tf.page = None
    assert inv_tf._find_calendar_table() is None
    inv_tf._load_all_calendar_rows()

    tbl_page = _CalPage()
    inv_tf.page = tbl_page
    tbl_match_txt = _CalElement(text="Time Cur Imp Event Forecast")
    tbl_small = _CalElement(text="small", eles_map={"tag:tr": [object()]})
    tbl_match_rows = _CalElement(text="other", eles_map={"tag:tr": [object()] * 11})
    tbl_boom = _BoomTable()
    tbl_page.eles_map["tag:table"] = [tbl_boom, tbl_small, tbl_match_txt]
    assert inv_tf._find_calendar_table() is tbl_match_txt
    tbl_page.eles_map["tag:table"] = [tbl_match_rows]
    assert inv_tf._find_calendar_table() is tbl_match_rows

    # _load_all_calendar_rows: missing table scroll, Load more button click & raise, count progression then stall
    tbl_page.eles_map["tag:table"] = []
    tbl_page.scroll = _CalScroll(raise_bottom=True)
    inv_tf._load_all_calendar_rows()

    tbl_page.scroll = _CalScroll(raise_bottom=False)
    tbl_page.ele_map["css:[data-test='calendar-table']"] = tbl_match_txt
    tbl_page.ele_map[
        'xpath://button[contains(., "Load more") or contains(., "Load More") or contains(., "Show more")]'
    ] = _CalElement(displayed=True)
    counts_seq = [10, 10]
    tbl_page.run_js_map["querySelectorAll"] = lambda *a: counts_seq.pop(0) if counts_seq else 10
    inv_tf._load_all_calendar_rows()

    tbl_page.ele_raises.add(
        'xpath://button[contains(., "Load more") or contains(., "Load More") or contains(., "Show more")]'
    )
    counts_seq = [10, 10]
    inv_tf._load_all_calendar_rows()
    tbl_page.ele_raises.discard(
        'xpath://button[contains(., "Load more") or contains(., "Load More") or contains(., "Show more")]'
    )

    inv_tf.is_closed = True
    inv_tf._load_all_calendar_rows()

    # fetch_events: mock ForexFactory fallback so NO network hits!
    inv_live = calendar_investing.InvestingCalendarScraper(lazy_browser=True, profile_name=None)
    inv_live._SHARED_CACHE.clear()
    calendar_investing.InvestingCalendarScraper.clear_cache()

    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "DATA_DIR", tmp_path)
        mp.setattr(calendar_forexfactory, "fetch_forexfactory_feed_direct", lambda: [])
        mp.setattr(base_scraper, "ChromiumOptions", None)
        assert inv_live.fetch_events() == []  # page None -> _fallback_forexfactory

    # _fallback_forexfactory success branch & error branch
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "fetch_forexfactory_feed_direct", lambda: [ev_sample])
        assert len(inv_live._fallback_forexfactory()) == 1
        mp.setattr(
            calendar_forexfactory,
            "fetch_forexfactory_feed_direct",
            lambda: (_ for _ in ()).throw(RuntimeError("ff err")),
        )
        assert inv_live._fallback_forexfactory() == []

    sample_inv_html = """
    <table>
      <tr><th class="theDay">Jan 2</th></tr>
      <tr><th class="theDay">Dec 30</th></tr>
      <tr><td colspan="8">Invalid Header Text XYZ</td></tr>
      <tr><td></td><td>Time</td><td>Cur</td><td>Event</td><td>Imp</td><td>Act</td><td>For</td><td>Prev</td></tr>
      <tr><td></td><td>14:30</td><td>US</td><td>NFP (Nov)</td><td><span>High</span></td><td>210K</td><td>200K</td><td>190K</td></tr>
      <tr><td></td><td>15:00</td><td>EU</td><td>ECB Speech (Q4)</td><td><span class="opacity-20"></span></td><td>-</td><td>--</td><td>1.0</td></tr>
      <tr><td></td><td>99:99</td><td>GB</td><td>Bank Holiday</td><td><span></span></td><td></td><td></td><td></td></tr>
      <tr><td></td><td>Tentative</td><td>JP</td><td>BoJ Policy (Dec)</td><td><span class="opacity-20"></span><span class="opacity-20"></span></td><td>0.5%</td><td>0.5%</td><td>0.5%</td></tr>
      <tr><td>short</td></tr>
    </table>
    """
    fast_page = _CalPage()
    fast_page.wait = _CalWait(result=True)
    fast_page.ele_map['css:[data-test="sign-up-dialog-close-button"]'] = _CalElement(click_raises=True)
    fast_page.ele_map["css:[data-test='calendar-table']"] = _CalElement(inner_html=sample_inv_html)
    fast_page.run_js_map["Intl.DateTimeFormat"] = ""
    _patch_browser(monkeypatch, lambda opts: fast_page)

    inv_fast = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
    res_fast = inv_fast.fetch_events(fast_mode=True, force_refresh=True)
    assert len(res_fast) == 4
    assert len(inv_fast.fetch_events(fast_mode=True, force_refresh=False)) == 4
    inv_fast.close()

    # Normal mode with time_filter failed, missing table once then parsed, and browser tz error
    norm_page = _CalPage()
    norm_page.wait = _CalWait(result=True)
    norm_page.run_js_raises = True
    norm_page.ele_raises.add('css:[data-test="sign-up-dialog-close-button"]')
    norm_page.ele_map["css:.economic-calendar"] = _CalElement(inner_html=sample_inv_html)
    _patch_browser(monkeypatch, lambda opts: norm_page)
    inv_norm = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
    assert len(inv_norm.fetch_events(fast_mode=False, force_refresh=True)) == 4
    inv_norm.close()

    # Normal mode with is_closed flipping during time_filters loop (485) + _parse_table_html with page=None & Dec/Jan rollover (529->540, 555, 557)
    inv_loop_close = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
    inv_loop_close.page = norm_page
    with monkeypatch.context() as mp:
        mp.setattr(
            inv_loop_close,
            "_apply_time_filter_human_like",
            lambda lbl: setattr(inv_loop_close, "is_closed", True) or False,
        )
        assert len(inv_loop_close.fetch_events(fast_mode=False, force_refresh=True)) == 4

    inv_no_page = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
    inv_no_page.page = None
    import datetime as dt_mod

    orig_dt_cls = dt_mod.datetime

    class _DecInvDT(orig_dt_cls):
        @classmethod
        def now(cls, tz=None):
            return orig_dt_cls(2026, 12, 30, 12, 0, tzinfo=tz)

    class _JanInvDT(orig_dt_cls):
        @classmethod
        def now(cls, tz=None):
            return orig_dt_cls(2027, 1, 2, 12, 0, tzinfo=tz)

    with monkeypatch.context() as mp:
        mp.setattr(dt_mod, "datetime", _DecInvDT)
        inv_no_page._parse_table_html(sample_inv_html, {})
        mp.setattr(dt_mod, "datetime", _JanInvDT)
        inv_no_page._parse_table_html(sample_inv_html, {})
    assert inv_no_page._parse_table_html("", {}) == []
    with monkeypatch.context() as mp_inv:
        mp_inv.setattr(
            calendar_investing.lxml_html,
            "fromstring",
            lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("bad html")),
        )
        assert inv_no_page._parse_table_html("<table><tr></tr></table>", {}) == []
    assert inv_no_page._parse_table_html(calendar_investing.lxml_html.fromstring("<table></table>"), {}) == []

    # Navigate success while is_closed flips True (454->456)
    inv_mid_close = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
    inv_mid_close.page = norm_page
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "fetch_forexfactory_feed_direct", lambda: [])
        mp.setattr(
            inv_mid_close,
            "navigate_with_fallback",
            lambda *a, **kw: setattr(inv_mid_close, "is_closed", True) or True,
        )
        assert inv_mid_close.fetch_events(force_refresh=True) == []

    # Fast mode empty table & zero valid rows -> fallback (mocked offline!)
    fast_empty_page = _CalPage()
    fast_empty_page.wait = _CalWait(result=True)
    _patch_browser(monkeypatch, lambda opts: fast_empty_page)
    with monkeypatch.context() as mp:
        mp.setattr(calendar_forexfactory, "fetch_forexfactory_feed_direct", lambda: [])
        inv_fast_empty = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
        assert inv_fast_empty.fetch_events(fast_mode=True, force_refresh=True) == []
        inv_fast_empty.close()

        fast_zero_page = _CalPage()
        fast_zero_page.wait = _CalWait(result=True)
        fast_zero_page.ele_map["css:.economic-calendar"] = _CalElement(
            inner_html="<table><tr><td>only one</td></tr></table>"
        )
        _patch_browser(monkeypatch, lambda opts: fast_zero_page)
        inv_fast_zero = calendar_investing.InvestingCalendarScraper(lazy_browser=True)
        assert inv_fast_zero.fetch_events(fast_mode=True, force_refresh=True) == []
        inv_fast_zero.close()

        # __main__ block (650-658)
        import runpy

        _patch_browser(monkeypatch, lambda opts: fast_page)
        assert calendar_investing.__file__ is not None
        runpy.run_path(calendar_investing.__file__, run_name="__main__")
        calendar_investing.InvestingCalendarScraper.clear_cache()
