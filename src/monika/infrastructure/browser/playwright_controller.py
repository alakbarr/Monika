"""Playwright-backed live browser automation controller."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field
import importlib
import inspect
import logging
import re
from typing import Any, Dict, List, Optional

from monika.infrastructure.browser.ssrf_proxy import SSRFEnforcingProxy

logger = logging.getLogger("TradingAgent.Infrastructure.Browser.Playwright")

_ARIA_REF_PATTERN = re.compile(r"^@?(e\d+)$")
_ARIA_DISCOVERY_JS = """
() => {
  const candidates = Array.from(
    document.querySelectorAll(
      'a[href], button, input, select, textarea, [role="button"], [role="link"], [role="textbox"], [tabindex]'
    )
  );
  const out = [];
  for (const el of candidates) {
    if (out.length >= 100) break;
    const rect = typeof el.getBoundingClientRect === 'function' ? el.getBoundingClientRect() : null;
    if (rect && rect.width === 0 && rect.height === 0) continue;
    const idx = out.length + 1;
    const ref = 'e' + idx;
    try { el.setAttribute('data-monika-aria-ref', ref); } catch (e) {}
    const label = (
      el.getAttribute('aria-label')
      || el.innerText
      || el.value
      || el.getAttribute('placeholder')
      || el.getAttribute('name')
      || ''
    ).trim().slice(0, 120);
    out.push({
      tag: (el.tagName || '').toLowerCase(),
      role: el.getAttribute('role') || (el.tagName || '').toLowerCase(),
      label: label,
      name: el.getAttribute('name') || '',
      id: el.id || '',
      placeholder: el.getAttribute('placeholder') || '',
      href: el.getAttribute('href') || '',
      selector: "[data-monika-aria-ref='" + ref + "']",
    });
  }
  return out;
}
"""


@dataclass
class BrowserPageSnapshot:
    """Compressed semantic DOM snapshot of a Playwright page."""

    url: str
    title: str = ""
    status_code: int = 200
    text_excerpt: str = ""
    interactive_elements_count: int = 0
    aria_refs: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["compressed_dom"] = self.text_excerpt
        return d


class PlaywrightUnavailableError(RuntimeError):
    """Raised fail-closed when Playwright or a live browser session is unavailable."""


class PlaywrightBrowserController:
    """Real Playwright browser session controller for interactive click and type actions."""

    def __init__(self) -> None:
        self._pages: Dict[str, Any] = {}
        self._session_aria_selectors: Dict[str, Dict[str, str]] = {}
        self._playwright: Any = None
        self._browser: Any = None
        self._proxy: Optional[SSRFEnforcingProxy] = None
        self._browser_lock = asyncio.Lock()

    async def _ensure_browser(self) -> Any:
        async with self._browser_lock:
            if self._browser is not None:
                return self._browser
            try:
                pw_async = importlib.import_module("playwright.async_api")
            except ImportError as exc:
                raise PlaywrightUnavailableError(
                    "Playwright is required for live browser interaction (pip install playwright)."
                ) from exc
            if self._proxy is None:
                self._proxy = SSRFEnforcingProxy(require_auth=True)
                await self._proxy.start()
            self._playwright = await pw_async.async_playwright().start()
            self._browser = await self._playwright.chromium.launch(
                headless=True,
                args=["--disable-webrtc", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
                proxy={
                    "server": self._proxy.proxy_url,
                    "username": self._proxy.username,
                    "password": self._proxy.password,
                },
            )
            return self._browser

    async def get_or_open_page(self, session_id: str, url: Optional[str] = None) -> Any:
        page = self._pages.get(session_id)
        if page is None:
            browser = await self._ensure_browser()
            context = await browser.new_context()
            page = await context.new_page()
            self._pages[session_id] = page
        if url:
            await page.goto(url, wait_until="domcontentloaded", timeout=15000)
        return page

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

    async def click(self, session_id: str, selector: str) -> bool:
        page = self._pages.get(session_id)
        if page is None:
            raise PlaywrightUnavailableError(
                f"No active Playwright page for session '{session_id}'. Call navigate() with Playwright first."
            )
        target_selector = self.resolve_selector(session_id, selector)
        await page.click(target_selector, timeout=10000)
        return True

    async def type_text(self, session_id: str, selector: str, text: str) -> bool:
        page = self._pages.get(session_id)
        if page is None:
            raise PlaywrightUnavailableError(
                f"No active Playwright page for session '{session_id}'. Call navigate() with Playwright first."
            )
        target_selector = self.resolve_selector(session_id, selector)
        await page.fill(target_selector, text, timeout=10000)
        return True

    async def close_session(self, session_id: str) -> bool:
        page = self._pages.pop(session_id, None)
        self._session_aria_selectors.pop(session_id, None)
        if page is None:
            return False
        try:
            await page.context.close()
        except Exception as exc:
            logger.debug(f"[Playwright] Failed to close page context for '{session_id}': {exc}")
        return True

    async def close(self) -> None:
        """Close all pages, Chromium browser, Playwright driver, and SSRF proxy."""
        for sid in list(self._pages.keys()):
            await self.close_session(sid)
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
            self._browser = None
        if self._playwright is not None:
            try:
                await self._playwright.stop()
            except Exception:
                pass
            self._playwright = None
        if self._proxy is not None:
            await self._proxy.stop()
            self._proxy = None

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
            raw_elements = page.evaluate(_ARIA_DISCOVERY_JS)
            if inspect.isawaitable(raw_elements):
                raw_elements = await raw_elements
        except Exception as exc:
            logger.debug(f"[Playwright] Interactive DOM extraction skipped for '{session_id}': {exc}")
            self._session_aria_selectors[session_id] = {}
            return []
        if not isinstance(raw_elements, list):
            self._session_aria_selectors[session_id] = {}
            return []
        normalized_inputs = [el for el in raw_elements if isinstance(el, dict)]
        refs = self.build_aria_refs(normalized_inputs)
        selector_map: Dict[str, str] = {}
        for item in refs:
            ref_id = str(item.get("ref") or "")
            if not ref_id:
                continue
            css_sel = str(item.get("selector") or "").strip() or f"[data-monika-aria-ref='{ref_id}']"
            item.setdefault("selector", css_sel)
            selector_map[ref_id] = css_sel
        self._session_aria_selectors[session_id] = selector_map
        return refs

    async def _build_snapshot(self, session_id: str, page: Any, default_url: str = "") -> BrowserPageSnapshot:
        """Build a semantic snapshot with populated ARIA refs for an active page."""
        title = await page.title() if hasattr(page, "title") else ""
        text = await page.inner_text("body") if hasattr(page, "inner_text") else ""
        aria_refs = await self._extract_aria_refs(session_id, page)
        return BrowserPageSnapshot(
            url=getattr(page, "url", default_url) or default_url,
            title=str(title or ""),
            status_code=200,
            text_excerpt=str(text or "")[:4000],
            interactive_elements_count=len(aria_refs),
            aria_refs=aria_refs,
        )

    async def navigate(self, session_id: str, url: str) -> BrowserPageSnapshot:
        """Navigate session page to `url` and return a semantic snapshot."""
        page = await self.get_or_open_page(session_id, url=url)
        return await self._build_snapshot(session_id, page, default_url=url)

    async def get_snapshot(self, session_id: str) -> Optional[BrowserPageSnapshot]:
        """Return semantic snapshot of an active browser session page, or None."""
        page = self._pages.get(session_id)
        if page is None:
            return None
        return await self._build_snapshot(session_id, page, default_url="")


_GLOBAL_PLAYWRIGHT_CONTROLLER: Optional[PlaywrightBrowserController] = None


def get_playwright_browser_controller() -> PlaywrightBrowserController:
    """Return shared PlaywrightBrowserController instance."""
    global _GLOBAL_PLAYWRIGHT_CONTROLLER
    if _GLOBAL_PLAYWRIGHT_CONTROLLER is None:
        _GLOBAL_PLAYWRIGHT_CONTROLLER = PlaywrightBrowserController()
    return _GLOBAL_PLAYWRIGHT_CONTROLLER
