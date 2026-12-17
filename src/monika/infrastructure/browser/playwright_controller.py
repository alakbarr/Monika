"""Playwright-backed live browser automation controller."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field
import heapq
import importlib
import inspect
import logging
from pathlib import Path
import psutil
import re
import time
from typing import Any, Dict, Iterable, List, Literal, Optional, Set, Union
from urllib.parse import urlparse

from monika.core.primitives.async_tasks import cancel_and_await_task
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import SSRFViolationError, async_validate_request_url, quiet_dns_warnings
from monika.infrastructure.browser._browser_telemetry import (
    ARIA_DISCOVERY_JS as _ARIA_DISCOVERY_JS,
    SessionTelemetryBuffer,
    TELEMETRY_HOST_SUFFIXES,
    attach_page_telemetry_listeners,
    is_route_request_allowed,
    validate_browser_navigation_url,
    validate_scoped_dev_port,
)
from monika.infrastructure.browser.ssrf_proxy import SSRFEnforcingProxy
from monika.infrastructure.browser.stealth_helpers import (
    STEALTH_INIT_SCRIPT,
    build_stealth_context_kwargs,
    launch_browser_with_stealth_fallback,
    normalize_playwright_cookies,
    should_abort_resource_type,
)
from monika.infrastructure.sandboxes.win32_job import (
    release_confined_processes,
    snapshot_child_pids,
    track_and_confine_new_children,
)

logger = logging.getLogger("TradingAgent.Infrastructure.Browser.Playwright")

_ALLOWED_BROWSER_SCHEMES = frozenset({"http", "https"})
_MAX_SESSIONS = 16
_DOM_OP_TIMEOUT_SECONDS = 10.0
DEFAULT_BROWSER_IDLE_TTL_SECONDS = 30.0
DEFAULT_MIN_BROWSER_FREE_RAM_MB = 350
DEFAULT_BROWSER_TIER_MODE: Literal["auto", "chrome", "chromium"] = "auto"
_RAM_CHECK_CACHE_TTL_SECONDS = 5.0
DEFAULT_BLOCK_TYPES = frozenset({"image", "media", "font"})
SCRAPER_BLOCK_TYPES = frozenset({"image", "media", "font", "stylesheet"})
_ARIA_REF_PATTERN = re.compile(r"^@?(e\d+)$")


@dataclass
class BrowserPageSnapshot:
    """Compressed semantic DOM snapshot of a Playwright page."""

    url: str
    title: str = ""
    status_code: int = 200
    text_excerpt: str = ""
    interactive_elements_count: int = 0
    aria_refs: List[Dict[str, Any]] = field(default_factory=list)
    console_errors: List[str] = field(default_factory=list)
    page_errors: List[str] = field(default_factory=list)
    failed_requests: List[Dict[str, Any]] = field(default_factory=list)
    screenshot_path: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["compressed_dom"] = self.text_excerpt
        return d


class PlaywrightUnavailableError(RuntimeError):
    """Raised fail-closed when Playwright or a live browser session is unavailable."""


class BrowserMemoryDeferredError(PlaywrightUnavailableError):
    """Raised fail-closed when cold browser launch is deferred under low free RAM."""


class BrowserSessionError(SSRFViolationError):
    """Raised fail-closed when a browser session URL violates zero-trust navigation policy."""


async def _validate_browser_url(
    url: str,
    *,
    allowed_loopback_ports: Optional[Iterable[int]] = None,
) -> str:
    """Enforce unconditional HTTP(S)-only scheme & SSRF validation on browser URLs (with optional scoped loopback)."""
    return await validate_browser_navigation_url(
        url,
        allowed_schemes=_ALLOWED_BROWSER_SCHEMES,
        allowed_loopback_ports=allowed_loopback_ports,
        error_cls=BrowserSessionError,
        async_validator=async_validate_request_url,
    )


async def _ssrf_route_guard(
    route: Any,
    *,
    allowed_loopback_ports: Optional[Iterable[int]] = None,
) -> None:
    """Intercept subresource/navigation requests inside Playwright contexts and block non-HTTP(S) or private IPs."""
    req = getattr(route, "request", None)
    req_url = str(getattr(req, "url", "") or "")
    with quiet_dns_warnings():
        ok = await is_route_request_allowed(
            req_url,
            allowed_schemes=_ALLOWED_BROWSER_SCHEMES,
            allowed_loopback_ports=allowed_loopback_ports,
            async_validator=async_validate_request_url,
        )
    if not ok:
        await route.abort("blockedbyclient")
        return
    await route.continue_()


def is_blocked_telemetry_host(url: str) -> bool:
    """Return True when `url` targets a known third-party ad-tech or telemetry domain."""
    host = urlparse(url).hostname
    if not host:
        return False
    normalized = host.lower().rstrip(".")
    return any(normalized == suffix or normalized.endswith(f".{suffix}") for suffix in TELEMETRY_HOST_SUFFIXES)


async def _guarded_context_route(
    route: Any,
    blocked_types: frozenset[str],
    *,
    block_telemetry: bool = False,
    allowed_loopback_ports: Optional[Iterable[int]] = None,
) -> None:
    """Enforce SSRF URL check first, then optional telemetry host and heavy resource blocking."""
    req = getattr(route, "request", None)
    req_url = str(getattr(req, "url", "") or "")
    with quiet_dns_warnings():
        ok = await is_route_request_allowed(
            req_url,
            allowed_schemes=_ALLOWED_BROWSER_SCHEMES,
            allowed_loopback_ports=allowed_loopback_ports,
            async_validator=async_validate_request_url,
        )
    if not ok:
        await route.abort("blockedbyclient")
        return
    if block_telemetry and is_blocked_telemetry_host(req_url):
        await route.abort("blockedbyclient")
        return
    res_type = str(getattr(req, "resource_type", "") or "")
    if blocked_types and should_abort_resource_type(res_type, blocked_types):
        await route.abort("blockedbyclient")
        return
    await route.continue_()


async def _maybe_await(res: Any) -> Any:
    if inspect.isawaitable(res):
        return await res
    return res


class PlaywrightBrowserController:
    """Consolidated single-profile stealth Playwright controller with SSRF proxy, priority lock & idle reaper."""

    def __init__(
        self,
        idle_ttl_seconds: float = DEFAULT_BROWSER_IDLE_TTL_SECONDS,
        min_browser_free_ram_mb: int = DEFAULT_MIN_BROWSER_FREE_RAM_MB,
        browser_tier_mode: Literal["auto", "chrome", "chromium"] = DEFAULT_BROWSER_TIER_MODE,
    ) -> None:
        self._pages: Dict[str, Any] = {}
        self._session_last_used: Dict[str, float] = {}
        self._session_aria_selectors: Dict[str, Dict[str, str]] = {}
        self._session_block_prefs: Dict[str, Dict[str, bool]] = {}
        self._session_telemetry: Dict[str, SessionTelemetryBuffer] = {}
        self._allowed_loopback_ports: Set[int] = set()
        self._playwright: Any = None
        self._browser: Any = None
        self._proxy: Optional[SSRFEnforcingProxy] = None
        self._job_handle: Optional[int] = None
        self._confined_pids: List[int] = []
        self._idle_ttl_seconds: float = float(idle_ttl_seconds)
        self._min_browser_free_ram_mb: int = max(64, int(min_browser_free_ram_mb))
        self._browser_tier_mode: Literal["auto", "chrome", "chromium"] = browser_tier_mode
        self._ram_cache_ts: float = -_RAM_CHECK_CACHE_TTL_SECONDS
        self._cached_avail_ram_mb: Optional[int] = None
        self._last_activity_at: float = time.monotonic()

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._browser_lock: Optional[asyncio.Lock] = None
        self._browser_semaphore: Optional[asyncio.Semaphore] = None
        self._browser_busy: bool = False
        self._active_browser_ops: int = 0
        self._waiter_seq: int = 0
        self._browser_waiters: List[tuple[int, int, asyncio.Future[None]]] = []
        self._reaper_task: Optional[asyncio.Task[None]] = None

    def _ensure_loop_sync(self, loop: asyncio.AbstractEventLoop) -> None:
        if self._loop is not loop:
            self._loop = loop
            self._browser_lock = asyncio.Lock()
            self._browser_semaphore = asyncio.Semaphore(1)
            self._browser_busy = False
            self._active_browser_ops = 0
            self._browser_waiters.clear()
            self._reaper_task = None

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        self._ensure_loop_sync(loop)
        assert self._browser_lock is not None
        return self._browser_lock

    def _get_browser_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        self._ensure_loop_sync(loop)
        assert self._browser_semaphore is not None
        return self._browser_semaphore

    def _handoff_next_waiter(self) -> None:
        while self._browser_waiters:
            _, _, next_fut = heapq.heappop(self._browser_waiters)
            if not next_fut.done():
                next_fut.set_result(None)
                return
        self._browser_busy = False

    @asynccontextmanager
    async def acquire_browser(
        self,
        priority: Literal["release_critical", "normal"] = "normal",
    ) -> AsyncIterator[Any]:
        """Serialize access through the single Chromium tree with `release_critical` priority preemption."""
        loop = asyncio.get_running_loop()
        self._ensure_loop_sync(loop)
        prio_rank = 0 if priority == "release_critical" else 1
        if not self._browser_busy:
            self._browser_busy = True
        else:
            fut: asyncio.Future[None] = loop.create_future()
            self._waiter_seq += 1
            heapq.heappush(self._browser_waiters, (prio_rank, self._waiter_seq, fut))
            try:
                await fut
            except BaseException:
                if fut.done() and not fut.cancelled():
                    self._handoff_next_waiter()
                else:
                    fut.cancel()
                raise

        sem = self._get_browser_semaphore()
        await sem.acquire()
        self._active_browser_ops += 1
        self._last_activity_at = time.monotonic()
        try:
            yield await self._ensure_browser(priority=priority)
        finally:
            self._active_browser_ops = max(0, self._active_browser_ops - 1)
            self._last_activity_at = time.monotonic()
            sem.release()
            self._handoff_next_waiter()

    def _start_idle_reaper_unlocked(self) -> None:
        if self._reaper_task is not None and not self._reaper_task.done():
            return
        if self._idle_ttl_seconds <= 0:
            return
        loop = asyncio.get_running_loop()
        self._reaper_task = loop.create_task(self._idle_reaper_loop())

    async def _idle_reaper_loop(self) -> None:
        interval = max(0.05, min(self._idle_ttl_seconds, 15.0))
        try:
            while self._browser is not None:
                await asyncio.sleep(interval)
                await self.prune_idle()
        except asyncio.CancelledError:
            raise

    def _can_prune_idle(self, ttl: float) -> bool:
        if (
            self._browser is None
            or self._pages
            or self._browser_busy
            or self._active_browser_ops > 0
            or self._browser_waiters
        ):
            return False
        if ttl > 0.0 and (time.monotonic() - self._last_activity_at) < ttl:
            return False
        return True

    async def prune_idle(self, *, idle_ttl_seconds: Optional[float] = None) -> bool:
        """Close idle browser + SSRF proxy atomically when no page, active op, or waiter is held."""
        ttl = self._idle_ttl_seconds if idle_ttl_seconds is None else float(idle_ttl_seconds)
        if not self._can_prune_idle(ttl):
            return False
        async with self._get_lock():
            if not self._can_prune_idle(ttl):
                return False
            await self._close_unlocked()
            return True

    def apply_scraping_config(self, scraping_cfg: Mapping[str, Any]) -> None:
        """Apply validated scraping config limits (idle TTL, free RAM guard, browser tier mode)."""
        idle_ttl = scraping_cfg.get("browser_idle_ttl_seconds")
        if isinstance(idle_ttl, int | float) and not isinstance(idle_ttl, bool) and float(idle_ttl) >= 5.0:
            self._idle_ttl_seconds = float(idle_ttl)
        min_ram = scraping_cfg.get("min_browser_free_ram_mb")
        if isinstance(min_ram, int | float) and not isinstance(min_ram, bool) and int(min_ram) >= 64:
            self._min_browser_free_ram_mb = int(min_ram)
        tier_mode = scraping_cfg.get("browser_tier_mode")
        if tier_mode in ("auto", "chrome", "chromium"):
            self._browser_tier_mode = tier_mode

    def _check_ram_budget_for_cold_launch(self, priority: Literal["release_critical", "normal"]) -> None:
        if self._browser is not None or priority == "release_critical":
            return
        now = time.monotonic()
        if self._cached_avail_ram_mb is None or (now - self._ram_cache_ts) >= _RAM_CHECK_CACHE_TTL_SECONDS:
            self._cached_avail_ram_mb = int(psutil.virtual_memory().available // (1024 * 1024))
            self._ram_cache_ts = now
        if self._cached_avail_ram_mb < self._min_browser_free_ram_mb:
            raise BrowserMemoryDeferredError(
                f"Cold browser launch deferred: available RAM {self._cached_avail_ram_mb} MB "
                f"< minimum {self._min_browser_free_ram_mb} MB."
            )

    async def _ensure_browser(
        self,
        *,
        priority: Literal["release_critical", "normal"] = "normal",
    ) -> Any:
        async with self._get_lock():
            if self._browser is not None:
                is_connected_fn = getattr(self._browser, "is_connected", None)
                if callable(is_connected_fn) and not is_connected_fn():
                    await self._reset_browser_unlocked()
                else:
                    self._last_activity_at = time.monotonic()
                    return self._browser
            self._check_ram_budget_for_cold_launch(priority)
            try:
                pw_async = importlib.import_module("playwright.async_api")
            except ImportError as exc:
                raise PlaywrightUnavailableError(
                    "Playwright is required for live browser interaction (pip install playwright)."
                ) from exc
            if self._proxy is None:
                self._proxy = SSRFEnforcingProxy(
                    require_auth=True,
                    allowed_loopback_ports=self._allowed_loopback_ports,
                )
                await self._proxy.start()
            before_pids = snapshot_child_pids()
            self._playwright = await pw_async.async_playwright().start()
            proxy_cfg = {
                "server": self._proxy.proxy_url,
                "username": self._proxy.username,
                "password": self._proxy.password,
            }
            try:
                self._browser = await launch_browser_with_stealth_fallback(
                    self._playwright,
                    headless=True,
                    proxy_config=proxy_cfg,
                    tier_mode=self._browser_tier_mode,
                )
            except Exception:
                h_job, pids = track_and_confine_new_children(before_pids)
                if self._playwright is not None:
                    try:
                        await self._playwright.stop()
                    except Exception as exc:
                        logger.debug("[Playwright] Stopping stale driver on launch retry skipped: %s", exc)
                    self._playwright = None
                release_confined_processes(h_job, pids)
                raise
            self._job_handle, self._confined_pids = track_and_confine_new_children(before_pids)
            self._last_activity_at = time.monotonic()
            self._start_idle_reaper_unlocked()
            return self._browser

    def allow_dev_server_port(self, port: int) -> int:
        """Allow scoped loopback QA navigation on an ephemeral local dev-server port."""
        validated = validate_scoped_dev_port(port)
        self._allowed_loopback_ports.add(validated)
        if self._proxy is not None:
            self._proxy.allow_loopback_port(validated)
        return validated

    def revoke_dev_server_port(self, port: int) -> None:
        """Revoke a previously scoped local dev-server port from controller and proxy."""
        self._allowed_loopback_ports.discard(port)
        if self._proxy is not None:
            self._proxy.revoke_loopback_port(port)

    async def _reset_browser_unlocked(self) -> None:
        self._pages.clear()
        self._session_last_used.clear()
        self._session_aria_selectors.clear()
        self._session_block_prefs.clear()
        self._session_telemetry.clear()
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception as exc:
                logger.debug("[Playwright] Browser close skipped: %s", exc)
            self._browser = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception as exc:
                logger.debug("[Playwright] Driver stop skipped: %s", exc)
            self._playwright = None
        if self._job_handle is not None or self._confined_pids:
            release_confined_processes(self._job_handle, self._confined_pids)
            self._job_handle = None
            self._confined_pids = []

    async def get_or_open_page(
        self,
        session_id: str,
        url: Optional[str] = None,
        *,
        block_heavy_assets: bool = True,
        allow_stylesheets: bool = True,
    ) -> Any:
        validated_url: Optional[str] = None
        if url is not None:
            validated_url = await _validate_browser_url(url, allowed_loopback_ports=self._allowed_loopback_ports)

        self._last_activity_at = time.monotonic()
        page = self._pages.get(session_id)
        if page is None:
            if len(self._pages) >= _MAX_SESSIONS and self._session_last_used:
                oldest_sid = min(self._session_last_used, key=lambda k: self._session_last_used[k])
                await self.close_session(oldest_sid)

            browser = await self._ensure_browser()
            context = await browser.new_context(**build_stealth_context_kwargs())
            if hasattr(context, "add_init_script"):
                await _maybe_await(context.add_init_script(STEALTH_INIT_SCRIPT))

            prefs = {
                "block_heavy_assets": block_heavy_assets,
                "allow_stylesheets": allow_stylesheets,
            }
            self._session_block_prefs[session_id] = prefs

            if hasattr(context, "route"):

                async def _session_route_guard(route: Any) -> None:
                    if not prefs["block_heavy_assets"]:
                        await _ssrf_route_guard(route, allowed_loopback_ports=self._allowed_loopback_ports)
                        return
                    blocked = (
                        DEFAULT_BLOCK_TYPES if prefs["allow_stylesheets"] else DEFAULT_BLOCK_TYPES | {"stylesheet"}
                    )
                    await _guarded_context_route(route, blocked, allowed_loopback_ports=self._allowed_loopback_ports)

                await context.route("**/*", _session_route_guard)

            page = await context.new_page()
            self._pages[session_id] = page
            tel = self._session_telemetry.setdefault(session_id, SessionTelemetryBuffer())
            attach_page_telemetry_listeners(page, tel)
        else:
            prefs = self._session_block_prefs.setdefault(
                session_id,
                {"block_heavy_assets": block_heavy_assets, "allow_stylesheets": allow_stylesheets},
            )
            prefs["block_heavy_assets"] = block_heavy_assets
            prefs["allow_stylesheets"] = allow_stylesheets

        self._session_last_used[session_id] = time.monotonic()
        self._last_activity_at = time.monotonic()
        if validated_url:
            await page.goto(validated_url, wait_until="domcontentloaded", timeout=15000)
        return page

    async def fetch_page(
        self,
        url: str,
        *,
        wait_selector: Optional[str] = None,
        cookies: Optional[Union[dict[str, Any], list[dict[str, Any]]]] = None,
        block_types: frozenset[str] = DEFAULT_BLOCK_TYPES,
        timeout_ms: int = 20000,
        priority: Literal["release_critical", "normal"] = "normal",
        wait_until: str = "domcontentloaded",
        default_cookie_domain: str = ".x.com",
    ) -> str:
        """Fetch SSRF-validated HTML via an isolated ephemeral Playwright context under Semaphore(1)."""
        validated_url = await _validate_browser_url(url, allowed_loopback_ports=self._allowed_loopback_ports)
        norm_cookies = normalize_playwright_cookies(cookies, default_domain=default_cookie_domain)
        async with self.acquire_browser(priority=priority) as browser:
            context = await browser.new_context(**build_stealth_context_kwargs())
            try:
                if hasattr(context, "add_init_script"):
                    await _maybe_await(context.add_init_script(STEALTH_INIT_SCRIPT))
                if norm_cookies and hasattr(context, "add_cookies"):
                    await _maybe_await(context.add_cookies(norm_cookies))
                if hasattr(context, "route"):

                    async def _ephemeral_route(route: Any) -> None:
                        await _guarded_context_route(
                            route, block_types, allowed_loopback_ports=self._allowed_loopback_ports
                        )

                    await context.route("**/*", _ephemeral_route)

                page = await context.new_page()
                await page.goto(validated_url, wait_until=wait_until, timeout=timeout_ms)
                if wait_selector:
                    await page.wait_for_selector(wait_selector, timeout=timeout_ms)
                return str((await page.content()) or "")
            finally:
                if hasattr(context, "clear_cookies"):
                    try:
                        await _maybe_await(context.clear_cookies())
                    except Exception as exc:
                        logger.debug("[Playwright] Cookie clear on clear_cookies() skipped: %s", exc)
                try:
                    await context.close()
                except Exception as exc:
                    logger.debug(f"[Playwright] Failed closing ephemeral context for '{validated_url}': {exc}")

    def resolve_selector(self, session_id: str, selector: str) -> str:
        """Resolve an ARIA ref token (`e1` or `@e1`) to a CSS selector when registered."""
        cleaned = (selector or "").strip()
        match = _ARIA_REF_PATTERN.fullmatch(cleaned)
        if not match:
            return selector
        ref_key = match.group(1)
        stored = self._session_aria_selectors.get(session_id, {}).get(ref_key)
        if stored:
            return stored
        return f"[data-monika-aria-ref='{ref_key}']"

    async def extract(self, session_id: str, selector: Optional[str] = None) -> str:
        """Extract clean text content from an active session page or optional CSS/XPath/ARIA selector."""
        page = self._pages.get(session_id)
        if page is None:
            raise PlaywrightUnavailableError(
                f"No active Playwright page for session '{session_id}'. Call navigate() with Playwright first."
            )
        self._session_last_used[session_id] = time.monotonic()
        self._last_activity_at = time.monotonic()
        if selector:
            target = self.resolve_selector(session_id, selector)
            if hasattr(page, "locator"):
                loc = page.locator(target)
                target_loc = getattr(loc, "first", loc)
                txt = await _maybe_await(target_loc.inner_text(timeout=10000))
                return str(txt or "")
            txt = await _maybe_await(page.inner_text(target))
            return str(txt or "")
        txt = await _maybe_await(page.inner_text("body"))
        return str(txt or "")

    async def screenshot(self, session_id: str, path: str) -> str:
        """Capture full-page PNG screenshot after temporarily allowing stylesheet/image loads."""
        page = self._pages.get(session_id)
        if page is None:
            raise PlaywrightUnavailableError(
                f"No active Playwright page for session '{session_id}'. Call navigate() with Playwright first."
            )
        self._session_last_used[session_id] = time.monotonic()
        self._last_activity_at = time.monotonic()
        prefs = self._session_block_prefs.get(session_id)
        prev_block = prefs["block_heavy_assets"] if prefs is not None else None
        if prefs is not None:
            prefs["block_heavy_assets"] = False
        try:
            await _maybe_await(page.screenshot(path=str(path), full_page=True))
        finally:
            if prefs is not None and prev_block is not None:
                prefs["block_heavy_assets"] = prev_block
        resolved = await asyncio.to_thread(lambda: str(Path(path).resolve()))
        self._session_telemetry.setdefault(session_id, SessionTelemetryBuffer()).last_screenshot_path = resolved
        return resolved

    async def click(self, session_id: str, selector: str) -> bool:
        page = self._pages.get(session_id)
        if page is None:
            raise PlaywrightUnavailableError(
                f"No active Playwright page for session '{session_id}'. Call navigate() with Playwright first."
            )
        self._session_last_used[session_id] = time.monotonic()
        self._last_activity_at = time.monotonic()
        target_selector = self.resolve_selector(session_id, selector)
        await page.click(target_selector, timeout=10000)
        return True

    async def type_text(self, session_id: str, selector: str, text: str) -> bool:
        page = self._pages.get(session_id)
        if page is None:
            raise PlaywrightUnavailableError(
                f"No active Playwright page for session '{session_id}'. Call navigate() with Playwright first."
            )
        self._session_last_used[session_id] = time.monotonic()
        self._last_activity_at = time.monotonic()
        target_selector = self.resolve_selector(session_id, selector)
        await page.fill(target_selector, text, timeout=10000)
        return True

    async def close_session(self, session_id: str) -> bool:
        page = self._pages.pop(session_id, None)
        self._session_last_used.pop(session_id, None)
        self._session_aria_selectors.pop(session_id, None)
        self._session_block_prefs.pop(session_id, None)
        self._session_telemetry.pop(session_id, None)
        if page is None:
            return False
        try:
            await page.context.close()
        except Exception as exc:
            logger.debug(f"[Playwright] Failed to close page context for '{session_id}': {exc}")
        return True

    async def _close_unlocked(self) -> None:
        current = asyncio.current_task()
        reaper = self._reaper_task
        self._reaper_task = None
        if reaper is not current:
            await cancel_and_await_task(reaper, name="playwright.reaper", logger=logger)

        for sid in list(self._pages.keys()):
            await self.close_session(sid)
        await self._reset_browser_unlocked()
        if self._proxy is not None:
            await self._proxy.stop()
            self._proxy = None

    async def close(self) -> None:
        """Close all pages, stealth Chromium browser, Playwright driver, confined Job/PIDs, and SSRF proxy."""
        async with self._get_lock():
            await self._close_unlocked()

    @staticmethod
    def build_aria_refs(elements: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Assign compact sequential ARIA refs (`e1`, `e2`, ...) to interactive elements."""
        out: List[Dict[str, Any]] = []
        for idx, el in enumerate(elements, start=1):
            item = dict(el)
            item["ref"] = f"e{idx}"
            out.append(item)
        return out

    async def _extract_aria_refs(self, session_id: str, page: Any) -> List[Dict[str, Any]]:
        """Discover visible interactive DOM elements and cache their selector mappings."""
        if not hasattr(page, "evaluate"):
            self._session_aria_selectors[session_id] = {}
            return []
        try:
            async with asyncio.timeout(_DOM_OP_TIMEOUT_SECONDS):
                raw_elements = await _maybe_await(page.evaluate(_ARIA_DISCOVERY_JS))
        except Exception as exc:
            logger.debug(f"[Playwright] Interactive DOM extraction skipped for '{session_id}': {exc}")
            self._session_aria_selectors[session_id] = {}
            return []
        if not isinstance(raw_elements, list):
            self._session_aria_selectors[session_id] = {}
            return []
        normalized_inputs: List[Dict[str, Any]] = []
        for el in raw_elements:
            if not isinstance(el, dict):
                continue
            item = dict(el)
            if "label" in item and isinstance(item["label"], str):
                item["label"] = PromptInjectionScanner.sanitize_or_block(item["label"], source="browser_dom_label")
            normalized_inputs.append(item)
        refs = self.build_aria_refs(normalized_inputs)
        selector_map: Dict[str, str] = {}
        for item in refs:
            ref_id = str(item["ref"])
            css_sel = str(item.get("selector") or "").strip() or f"[data-monika-aria-ref='{ref_id}']"
            item.setdefault("selector", css_sel)
            selector_map[ref_id] = css_sel
        self._session_aria_selectors[session_id] = selector_map
        return refs

    async def _build_snapshot(self, session_id: str, page: Any, default_url: str = "") -> BrowserPageSnapshot:
        """Build a semantic snapshot with sanitized DOM text and populated ARIA refs."""
        title = ""
        text = ""
        if hasattr(page, "title"):
            async with asyncio.timeout(_DOM_OP_TIMEOUT_SECONDS):
                raw_title = await page.title()
                title = PromptInjectionScanner.sanitize_or_block(str(raw_title or ""), source="browser_title")
        if hasattr(page, "inner_text"):
            async with asyncio.timeout(_DOM_OP_TIMEOUT_SECONDS):
                raw_text = await page.inner_text("body")
                text = PromptInjectionScanner.sanitize_or_block(
                    str(raw_text or "")[:4000],
                    source="browser_dom",
                )
        aria_refs = await self._extract_aria_refs(session_id, page)
        tel = self._session_telemetry.get(session_id)
        return BrowserPageSnapshot(
            url=getattr(page, "url", default_url) or default_url,
            title=title,
            status_code=200,
            text_excerpt=text[:4000],
            interactive_elements_count=len(aria_refs),
            aria_refs=aria_refs,
            console_errors=list(tel.console_errors) if tel is not None else [],
            page_errors=list(tel.page_errors) if tel is not None else [],
            failed_requests=list(tel.failed_requests) if tel is not None else [],
            screenshot_path=tel.last_screenshot_path if tel is not None else None,
        )

    async def navigate(self, session_id: str, url: str) -> BrowserPageSnapshot:
        """Validate `url`, navigate session page to it, and return a semantic snapshot."""
        page = await self.get_or_open_page(session_id, url=url)
        return await self._build_snapshot(session_id, page, default_url=url)

    async def get_snapshot(self, session_id: str) -> Optional[BrowserPageSnapshot]:
        """Return semantic snapshot of an active browser session page, or None."""
        page = self._pages.get(session_id)
        if page is None:
            return None
        self._session_last_used[session_id] = time.monotonic()
        self._last_activity_at = time.monotonic()
        return await self._build_snapshot(session_id, page, default_url="")


_GLOBAL_PLAYWRIGHT_CONTROLLER: Optional[PlaywrightBrowserController] = None
_IDLE_PRUNE_TASKS: set[asyncio.Task[bool]] = set()


def peek_playwright_browser_controller() -> Optional[PlaywrightBrowserController]:
    """Return active PlaywrightBrowserController instance if already created, without initializing."""
    return _GLOBAL_PLAYWRIGHT_CONTROLLER


def get_playwright_browser_controller() -> PlaywrightBrowserController:
    """Return shared PlaywrightBrowserController instance."""
    global _GLOBAL_PLAYWRIGHT_CONTROLLER
    if _GLOBAL_PLAYWRIGHT_CONTROLLER is None:
        _GLOBAL_PLAYWRIGHT_CONTROLLER = PlaywrightBrowserController()
    return _GLOBAL_PLAYWRIGHT_CONTROLLER
