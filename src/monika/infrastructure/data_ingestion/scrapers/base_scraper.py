try:
    from DrissionPage import ChromiumOptions, ChromiumPage
except ImportError:
    ChromiumPage = None
    ChromiumOptions = None

import logging
import os
import platform
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("TradingAgent.Scraper")

_DRISSIONPAGE_SEARCH_PATCHED = False


def _apply_drissionpage_cdp_search_patch() -> None:
    """
    Safely patch DrissionPage ChromiumBase._find_elements to handle transient CDP searchId
    desynchronization errors during page navigation, redirects, and frame reconstruction.
    """
    global _DRISSIONPAGE_SEARCH_PATCHED
    if _DRISSIONPAGE_SEARCH_PATCHED:
        return
    try:
        from DrissionPage._elements.none_element import NoneElement
        from DrissionPage._pages.chromium_base import ChromiumBase

        orig_find = ChromiumBase._find_elements

        def _safe_find_elements(
            self: Any,
            locator: Any,
            timeout: Any,
            index: Any = 1,
            relative: Any = False,
            raise_err: Any = None,
        ) -> Any:
            try:
                return orig_find(
                    self,
                    locator,
                    timeout,
                    index=index,
                    relative=relative,
                    raise_err=raise_err,
                )
            except KeyError as e:
                if "searchId" in str(e):
                    logger.debug(f"[BaseScraper] Handled transient CDP searchId race condition for locator '{locator}'")
                    try:
                        return NoneElement(self) if index is not None else []
                    except Exception:
                        return None if index is not None else []
                raise

        ChromiumBase._find_elements = _safe_find_elements
        _DRISSIONPAGE_SEARCH_PATCHED = True
    except Exception as patch_err:
        logger.debug(f"[BaseScraper] Could not apply DrissionPage search patch: {patch_err}")


_apply_drissionpage_cdp_search_patch()

PROFILE_LOCK_TIMEOUT_SECONDS: float = 10.0


class ProfileLock:
    """
    Thread-safe synchronization primitive for browser user data directories.
    Features:
    - Mutual exclusion across scrapers sharing the same profile directory.
    - Owner-thread re-entrancy (matching RLock semantics for same-thread operations).
    - Cross-thread forced release: if a supervisor/watchdog thread calls close()
      on timeout, the lock is safely reset and released so it never becomes orphaned.
    - Bounded-time acquisition: acquire(timeout=...) to prevent infinite process hangs.
    """

    def __init__(self, name: str):
        self.name = name
        self._mutex = threading.Lock()
        self._cond = threading.Condition(self._mutex)
        self._owner: Optional[int] = None
        self._count: int = 0

    @property
    def is_locked(self) -> bool:
        with self._mutex:
            return self._owner is not None

    def acquire(self, blocking: bool = True, timeout: float = -1.0) -> bool:
        current_thread = threading.get_ident()
        with self._cond:
            if self._owner == current_thread:
                self._count += 1
                return True

            if not blocking:
                if self._owner is None:
                    self._owner = current_thread
                    self._count = 1
                    return True
                return False

            if timeout < 0:
                while self._owner is not None:
                    self._cond.wait()
                self._owner = current_thread
                self._count = 1
                return True
            else:
                end_time = time.monotonic() + timeout
                while self._owner is not None:
                    remaining = end_time - time.monotonic()
                    if remaining <= 0:
                        return False
                    self._cond.wait(remaining)
                self._owner = current_thread
                self._count = 1
                return True

    def release(self, force: bool = False, expected_owner: Optional[int] = None) -> None:
        current_thread = threading.get_ident()
        with self._cond:
            if self._owner is None:
                return
            if expected_owner is not None and self._owner != expected_owner:
                return

            if self._owner == current_thread and not force:
                self._count -= 1
                if self._count <= 0:
                    self._owner = None
                    self._count = 0
                    self._cond.notify_all()
            else:
                # Cross-thread or forced release
                if self._owner != current_thread:
                    logger.warning(
                        f"[ProfileLock] Cross-thread lock release for profile '{self.name}' "
                        f"(owner_tid={self._owner}, caller_tid={current_thread}). Forcibly releasing lock."
                    )
                self._owner = None
                self._count = 0
                self._cond.notify_all()


_PROFILE_LOCKS_GUARD = threading.Lock()
_PROFILE_LOCKS: dict[str, ProfileLock] = {}
_ACTIVE_BROWSER_PIDS: set[int] = set()
_CLEAN_PROFILE_DIRS: set[Path] = set()


def kill_process_tree(pid: Optional[int]) -> bool:
    """
    Terminates a process and all its children/descendants.
    Uses psutil if available, with a fallback to Windows taskkill /F /T /PID or POSIX SIGKILL.
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False

    killed = False
    # 1. Try psutil
    try:
        import psutil

        try:
            parent = psutil.Process(pid)
            children = parent.children(recursive=True)
            for child in children:
                try:
                    child.kill()
                except psutil.NoSuchProcess, psutil.AccessDenied:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            parent.kill()
            psutil.wait_procs(children + [parent], timeout=2)
            killed = True
        except psutil.NoSuchProcess:
            killed = True
        except Exception as p_err:
            logger.debug(f"psutil process tree kill failed for PID {pid}: {p_err}")
    except ImportError:
        logging.getLogger("monika.suppressed").debug("suppressed")
    except Exception as e:
        logger.debug(f"psutil unexpected error for PID {pid}: {e}")

    # 2. Fallback for Windows or if psutil was not installed / failed
    if not killed:
        try:
            if platform.system().lower() == "windows":
                cmd = ["taskkill", "/F", "/T", "/PID", str(pid)]
                subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
                killed = True
            else:
                sig = getattr(signal, "SIGKILL", getattr(signal, "SIGTERM", 9))
                os.kill(pid, sig)
                killed = True
        except Exception as e:
            logger.debug(f"Fallback process tree kill failed for PID {pid}: {e}")

    return killed


class BaseScraper:
    def __init__(self, headless=True, profile_name=None, load_mode="normal", no_imgs=False, lazy: bool = False):
        self.headless = headless
        self.profile_name = profile_name
        self.load_mode = load_mode
        self.no_imgs = no_imgs
        self.lazy = lazy
        self._temp_profile_dir = None
        self.is_closed = False
        self.browser_pid: Optional[int] = None
        self._browser_pid: Optional[int] = None
        self._close_lock = threading.Lock()
        self._profile_lock: Optional[ProfileLock] = None
        self._acquired_profile_lock: bool = False
        self._profile_lock_owner_tid: Optional[int] = None
        self.page = None

        if not self.lazy:
            self.ensure_browser()

    def ensure_browser(self):
        """Ensures the browser is booted up, acquiring locks if needed."""
        if self.page is not None or getattr(self, "is_closed", False):
            return self.page

        if self.profile_name:
            with _PROFILE_LOCKS_GUARD:
                if self.profile_name not in _PROFILE_LOCKS:
                    _PROFILE_LOCKS[self.profile_name] = ProfileLock(self.profile_name)
                self._profile_lock = _PROFILE_LOCKS[self.profile_name]

            acquired = self._profile_lock.acquire(timeout=PROFILE_LOCK_TIMEOUT_SECONDS)
            if acquired:
                self._acquired_profile_lock = True
                self._profile_lock_owner_tid = threading.get_ident()
            else:
                logger.warning(
                    f"[BaseScraper] Profile lock '{self.profile_name}' could not be acquired "
                    f"within {PROFILE_LOCK_TIMEOUT_SECONDS}s. Automatically falling back to an "
                    f"isolated ephemeral browser profile to prevent freezing the process."
                )
                self._profile_lock = None
                self._acquired_profile_lock = False
                self._profile_lock_owner_tid = None
                self.profile_name = None

        try:
            page = self._initialize_browser(self.headless)
        except Exception:
            self.close()
            raise

        with self._close_lock:
            if getattr(self, "is_closed", False):
                if page is not None:
                    try:
                        page.quit(timeout=2, force=True)
                    except TypeError:
                        page.quit()
                    except Exception as quit_err:
                        logger.debug(f"Error closing mid-init browser page: {quit_err}")
                pid = getattr(self, "browser_pid", None) or getattr(self, "_browser_pid", None)
                if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                    with _PROFILE_LOCKS_GUARD:
                        _ACTIVE_BROWSER_PIDS.discard(pid)
                    kill_process_tree(pid)
                    self.browser_pid = None
                    self._browser_pid = None
                self._cleanup_temp_dir()
                return None
            self.page = page
        return self.page

    def __del__(self):
        self.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _detect_browser_path(self) -> str | None:
        import os

        candidate_paths = [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ]
        for path in candidate_paths:
            if os.path.exists(path):
                return path
        return None

    def _detect_browser_major_version(self, browser_bin: str | None = None) -> str:
        """Mendeteksi versi mayor browser (Chrome/Edge) terpasang untuk menyelaraskan User-Agent dengan Client Hints."""
        if sys.platform == "win32":
            try:
                import winreg

                for reg_path in (
                    r"Software\Google\Chrome\BLBeacon",
                    r"SOFTWARE\Microsoft\Edge\BLBeacon",
                    r"SOFTWARE\WOW6432Node\Google\Chrome\BLBeacon",
                    r"SOFTWARE\WOW6432Node\Microsoft\Edge\BLBeacon",
                ):
                    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                        try:
                            with winreg.OpenKey(root, reg_path) as key:
                                val, _ = winreg.QueryValueEx(key, "version")
                                if val and isinstance(val, str):
                                    major = val.strip().split(".")[0]
                                    if major.isdigit():
                                        return major
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        if browser_bin:
            try:
                res = subprocess.run([browser_bin, "--version"], capture_output=True, text=True, timeout=2)
                out = res.stdout or res.stderr
                for token in out.split():
                    if "." in token and token[0].isdigit():
                        major = token.split(".")[0]
                        if major.isdigit():
                            return major
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        return "131"

    @classmethod
    def _kill_stale_profile_processes(cls, profile_dir: Path) -> None:
        """Membersihkan proses browser zombie yang masih mengunci direktori profil."""
        try:
            import psutil

            target = str(profile_dir.resolve()).lower()
            current_pid = os.getpid()
            with _PROFILE_LOCKS_GUARD:
                active_pids = set(_ACTIVE_BROWSER_PIDS)
            for proc in psutil.process_iter(["pid", "name"]):
                try:
                    if proc.pid == current_pid or proc.pid in active_pids:
                        continue
                    pinfo = getattr(proc, "info", None) or {}
                    pname = (pinfo.get("name") or "").lower()
                    if not any(b in pname for b in ("chrome", "edge", "msedge", "chromium")):
                        continue
                    if active_pids:
                        try:
                            if proc.ppid() in active_pids:
                                continue
                        except Exception:
                            logging.getLogger("monika.suppressed").debug("suppressed")
                    cmdline = pinfo.get("cmdline")
                    if cmdline is None:
                        cmdline = proc.cmdline()
                    cmd_str = " ".join(cmdline or []).lower()
                    if target in cmd_str or target.replace("\\", "/") in cmd_str:
                        logger.warning(
                            f"Found stale browser process (PID {proc.pid}) locking profile {profile_dir.name}. Terminating..."
                        )
                        kill_process_tree(proc.pid)
                except psutil.NoSuchProcess, psutil.AccessDenied:
                    continue
                except Exception:
                    continue
        except ImportError:
            logging.getLogger("monika.suppressed").debug("suppressed")
        except Exception as e:
            logger.debug(f"Error checking stale profile processes: {e}")

    @classmethod
    def _cleanup_stale_profile_locks(cls, profile_dir: Path) -> None:
        """Membersihkan file lock dan proses browser sisa crash agar sesi browser berikutnya tidak gagal start."""
        if not profile_dir.exists():
            return
        lock_names = ["LOCK", "SingletonLock", "SingletonSocket", "SingletonCookie", "lockfile"]
        has_lock_files = any(
            (target_dir / name).exists()
            for target_dir in (profile_dir, profile_dir / "Default")
            if target_dir.exists()
            for name in lock_names
        )
        resolved_dir = profile_dir.resolve()
        with _PROFILE_LOCKS_GUARD:
            if resolved_dir in _CLEAN_PROFILE_DIRS and not has_lock_files:
                return
        cls._kill_stale_profile_processes(profile_dir)
        for target_dir in [profile_dir, profile_dir / "Default"]:
            if target_dir.exists():
                for name in lock_names:
                    try:
                        p = target_dir / name
                        if p.exists():
                            p.unlink(missing_ok=True)
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
        with _PROFILE_LOCKS_GUARD:
            if len(_CLEAN_PROFILE_DIRS) >= 256:
                _CLEAN_PROFILE_DIRS.clear()
            _CLEAN_PROFILE_DIRS.add(resolved_dir)

    def _initialize_browser(self, headless: bool, port: int = 0):
        if ChromiumOptions is None or ChromiumPage is None:
            logger.warning("DrissionPage is not installed. Browser automation unavailable.")
            return None
        import socket

        options = ChromiumOptions()

        if port == 0:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
            sock.close()

        options.set_local_port(port)

        # Gunakan binary browser native (Edge/Chrome) jika terpasang untuk fingerprint TLS asli
        browser_bin = self._detect_browser_path()
        if browser_bin:
            options.set_browser_path(browser_bin)

        if self.profile_name:
            from monika.core.paths import DATA_DIR

            profile_dir = DATA_DIR / "sessions" / "browser_profile" / self.profile_name
            self._cleanup_stale_profile_locks(profile_dir)
            profile_dir.mkdir(parents=True, exist_ok=True)
            with _PROFILE_LOCKS_GUARD:
                if len(_CLEAN_PROFILE_DIRS) >= 256:
                    _CLEAN_PROFILE_DIRS.clear()
                _CLEAN_PROFILE_DIRS.add(profile_dir.resolve())
            options.set_user_data_path(str(profile_dir))
        else:
            # Profil sementara untuk menghindari cache kotor
            session_id = uuid.uuid4().hex[:8]
            profile_dir = Path(tempfile.gettempdir()) / f"trading_agent_browser_{session_id}"
            options.set_user_data_path(str(profile_dir))
            self._temp_profile_dir = profile_dir

        # DNS over HTTPS untuk melewati pemblokiran level ISP/DNS
        options.set_pref("dns_over_https.mode", "secure")
        options.set_pref("dns_over_https.templates", "https://cloudflare-dns.com/dns-query")

        options.set_timeouts(base=20, page_load=25, script=15)

        load_mode = getattr(self, "load_mode", "normal")
        if load_mode in ("normal", "eager", "none"):
            options.set_load_mode(load_mode)
        if getattr(self, "no_imgs", False):
            options.no_imgs(True)

        options.headless(headless)

        # User-agent desktop realistis tersinkronisasi dengan Client Hints (sec-ch-ua) versi browser terpasang
        major_ver = self._detect_browser_major_version(browser_bin)
        options.set_user_agent(
            f"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major_ver}.0.0.0 Safari/537.36"
        )

        # Strategi anti-deteksi dan peningkatan performa
        options.set_argument("--disable-gpu")
        options.set_argument("--disable-dev-shm-usage")
        options.set_argument("--disable-blink-features=AutomationControlled")
        options.set_argument("--disable-extensions")

        # Penegakan locale English dan nonaktifkan fitur terjemahan otomatis browser
        options.set_argument("--lang=en-US,en")
        options.set_argument("--disable-features=Translate")
        options.set_argument("--disable-translate")
        options.set_pref("intl.accept_languages", "en-US,en")
        options.set_pref("translate.enabled", False)
        options.set_pref("translate_whitelists", {})

        page = None
        try:
            page = ChromiumPage(options)
        except Exception as init_err:
            logger.warning(
                f"Failed to initialize ChromiumPage on port {port} (profile: {self.profile_name}): {init_err}"
            )
            # Fallback otomatis ke profil sementara bersih jika direktori profil bermasalah/terkunci
            session_id = uuid.uuid4().hex[:8]
            fallback_dir = Path(tempfile.gettempdir()) / f"trading_agent_browser_fb_{session_id}"
            self._temp_profile_dir = fallback_dir
            options.set_user_data_path(str(fallback_dir))
            import random

            fallback_port = random.randint(18000, 25000)
            options.set_local_port(fallback_port)
            try:
                page = ChromiumPage(options)
                logger.info(f"ChromiumPage successfully recovered using ephemeral profile on port {fallback_port}")
            except Exception as fb_err:
                logger.error(f"Fallback ChromiumPage initialization also failed: {fb_err}")
                return None

        try:
            pid = getattr(page, "process_id", None)
            if pid is None and hasattr(page, "browser"):
                pid = getattr(page.browser, "process_id", None)
            if pid is None and hasattr(page, "_browser"):
                pid = getattr(page._browser, "process_id", None)
            if pid is None and hasattr(page, "_process_id"):
                pid = getattr(page, "_process_id", None)
            if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                self.browser_pid = pid
                self._browser_pid = pid
                with _PROFILE_LOCKS_GUARD:
                    _ACTIVE_BROWSER_PIDS.add(pid)
            else:
                self.browser_pid = None
                self._browser_pid = None
        except Exception:
            self.browser_pid = None
            self._browser_pid = None
        return page

    _init_browser = _initialize_browser

    def _is_cloudflare_challenge(self) -> bool:
        """Mendeteksi apakah halaman sedang menampilkan Cloudflare challenge / Turnstile."""
        if not self.page:
            return False
        try:
            page_obj: Any = self.page
            title = page_obj.title.lower() if hasattr(page_obj, "title") and page_obj.title else ""
            cf_phrases = [
                "just a moment",
                "tunggu sebentar",
                "attention required",
                "security check",
                "pemeriksaan keamanan",
                "memeriksa koneksi",
                "verifikasi",
                "checking your browser",
                "cloudflare",
            ]
            if any(phrase in title for phrase in cf_phrases):
                return True
            if page_obj.ele(
                "css:#challenge-running, #challenge-stage, div.cf-turnstile, #turnstile-wrapper, #cf-wrapper",
                timeout=0.5,
            ):
                return True
            if page_obj.ele(
                'xpath://iframe[contains(@src, "challenges.cloudflare.com") or contains(@src, "turnstile")]',
                timeout=0.5,
            ):
                return True
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
        return False

    def _handle_cloudflare_challenge(self, wait_selector: Optional[str] = None, timeout: int = 40) -> bool:
        """Detects Cloudflare/anti-bot challenge and fails closed without attempting automated bypass."""
        if not self.page:
            return False
        logger.warning(
            "Anti-bot / Cloudflare challenge detected on target page. "
            "Automated CAPTCHA/Turnstile bypass is disabled; failing closed."
        )
        return False

        return False

    def _prepare_session(self):
        """Hook yang dapat di-override subclass untuk injeksi cookie/auth sebelum navigasi."""
        pass

    def navigate_with_fallback(
        self, url: str, wait_selector: Optional[str] = None, disable_fallback: bool = False, timeout: int = 30
    ) -> bool:
        """
        Mencoba navigasi ke URL. Jika terdeteksi Cloudflare challenge atau pemblokiran,
        sistem akan menangani challenge atau beralih ke mode non-headless sebagai cadangan.
        """
        if getattr(self, "is_closed", False):
            return False
        if not self.page:
            self.ensure_browser()
        if not self.page:
            return False if disable_fallback else self._fallback(url, wait_selector)
        try:
            page_obj: Any = self.page
            self._prepare_session()
            logger.info(f"Navigating to {url} (Headless: {self.headless})")
            page_obj.get(url)

            if wait_selector:
                wait_success = False
                try:
                    wait_success = bool(page_obj.wait.ele_displayed(wait_selector, timeout=timeout))
                except KeyError as ke:
                    if "searchId" in str(ke):
                        logger.warning(
                            f"[BaseScraper] Caught transient searchId race during wait for {wait_selector}, re-checking..."
                        )
                        wait_success = bool(page_obj.ele(wait_selector, timeout=2))
                    else:
                        raise

                if wait_success:
                    return True

                # Jika selector belum muncul, periksa apakah ada Cloudflare challenge
                if self._is_cloudflare_challenge():
                    if self._handle_cloudflare_challenge(wait_selector=wait_selector, timeout=15):
                        return True
                    if self.headless:
                        logger.info(
                            "Cloudflare challenge detected in headless mode and unresolved. Switching to non-headless fallback..."
                        )
                        return False if disable_fallback else self._fallback(url, wait_selector)

                logger.warning(f"Selector {wait_selector} not found. Possible block or slow loading.")
                return False if disable_fallback else self._fallback(url, wait_selector)

            return True

        except Exception as e:
            err_msg = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            logger.warning(f"Navigation failed: {err_msg}")
            return False if disable_fallback else self._fallback(url, wait_selector)

    def _fallback(self, url: str, wait_selector: Optional[str] = None) -> bool:
        if getattr(self, "is_closed", False):
            return False
        if not self.headless:
            logger.error("Already in non-headless mode and failed. Aborting.")
            return False

        import os

        allow_gui = os.getenv("SCRAPER_ALLOW_GUI_FALLBACK", "false").lower() in ("true", "1", "yes")
        if not allow_gui:
            if self._is_cloudflare_challenge():
                logger.warning(
                    "[BaseScraper] Cloudflare challenge encountered in headless mode. GUI fallback disabled (set SCRAPER_ALLOW_GUI_FALLBACK=true to enable). Aborting."
                )
            else:
                logger.warning(
                    f"[BaseScraper] Selector {wait_selector} not resolved in headless mode. GUI fallback disabled. Aborting."
                )
            return False

        logger.info("Falling back to non-headless mode...")
        self.close()
        self.is_closed = False
        self.headless = False
        import random

        new_port = random.randint(9300, 9500)
        self.page = self._initialize_browser(False, port=new_port)
        if not self.page:
            return False
        page_obj: Any = self.page

        try:
            self._prepare_session()
            page_obj.get(url)
            if self._is_cloudflare_challenge():
                if self._handle_cloudflare_challenge(wait_selector=wait_selector, timeout=45):
                    return True

            if wait_selector:
                logger.info(f"Waiting up to 45 seconds for {wait_selector}. Solve CAPTCHA if it appears.")
                return page_obj.wait.ele_displayed(wait_selector, timeout=45)
            return True
        except Exception as e:
            logger.error(f"Fallback navigation also failed: {e}")
            return False

    def close(self):
        with getattr(self, "_close_lock", _PROFILE_LOCKS_GUARD):
            if getattr(self, "is_closed", False):
                return
            self.is_closed = True

            pid = getattr(self, "browser_pid", None) or getattr(self, "_browser_pid", None)
            if pid is None and hasattr(self, "page") and self.page:
                try:
                    pid = getattr(self.page, "process_id", None)
                    if pid is None and hasattr(self.page, "browser"):
                        pid = getattr(self.page.browser, "process_id", None)
                    if pid is None and hasattr(self.page, "_browser"):
                        pid = getattr(self.page._browser, "process_id", None)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

            if isinstance(pid, int) and not isinstance(pid, bool):
                with _PROFILE_LOCKS_GUARD:
                    _ACTIVE_BROWSER_PIDS.discard(pid)

            quit_failed = False
            try:
                if hasattr(self, "page") and self.page:
                    try:
                        self.page.quit(timeout=2, force=True)
                    except TypeError:
                        self.page.quit()
            except Exception as e:
                quit_failed = True
                logger.debug(f"Error during page.quit(): {e}")
            finally:
                if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
                    if not kill_process_tree(pid):
                        quit_failed = True
                    self.browser_pid = None
                    self._browser_pid = None
                if quit_failed and getattr(self, "profile_name", None):
                    from monika.core.paths import DATA_DIR

                    with _PROFILE_LOCKS_GUARD:
                        _CLEAN_PROFILE_DIRS.discard(
                            (DATA_DIR / "sessions" / "browser_profile" / str(self.profile_name)).resolve()
                        )
                self._cleanup_temp_dir()
                profile_lock = getattr(self, "_profile_lock", None)
                owner_tid = getattr(self, "_profile_lock_owner_tid", None)
                if getattr(self, "_acquired_profile_lock", False) and profile_lock is not None:
                    try:
                        profile_lock.release(expected_owner=owner_tid)
                    except Exception as rel_err:
                        logger.debug(f"Profile lock release note: {rel_err}")
                    self._acquired_profile_lock = False
                    self._profile_lock = None
                    self._profile_lock_owner_tid = None

    def _cleanup_temp_dir(self):
        temp_dir = getattr(self, "_temp_profile_dir", None)
        if temp_dir and os.path.exists(temp_dir):
            try:
                shutil.rmtree(temp_dir, ignore_errors=True)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
            self._temp_profile_dir = None
