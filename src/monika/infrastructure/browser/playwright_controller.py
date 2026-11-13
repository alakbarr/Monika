"""Playwright-backed live browser automation controller."""

from __future__ import annotations

import importlib
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger("TradingAgent.Infrastructure.Browser.Playwright")


class PlaywrightUnavailableError(RuntimeError):
    """Raised fail-closed when Playwright or a live browser session is unavailable."""


class PlaywrightBrowserController:
    """Real Playwright browser session controller for interactive click and type actions."""

    def __init__(self) -> None:
        self._pages: Dict[str, Any] = {}
        self._playwright: Any = None
        self._browser: Any = None

    async def _ensure_browser(self) -> Any:
        if self._browser is not None:
            return self._browser
        try:
            pw_async = importlib.import_module("playwright.async_api")
        except ImportError as exc:
            raise PlaywrightUnavailableError(
                "Playwright is required for live browser interaction (pip install playwright)."
            ) from exc
        self._playwright = await pw_async.async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=True)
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

    async def click(self, session_id: str, selector: str) -> bool:
        page = self._pages.get(session_id)
        if page is None:
            raise PlaywrightUnavailableError(
                f"No active Playwright page for session '{session_id}'. Call navigate() with Playwright first."
            )
        await page.click(selector, timeout=10000)
        return True

    async def type_text(self, session_id: str, selector: str, text: str) -> bool:
        page = self._pages.get(session_id)
        if page is None:
            raise PlaywrightUnavailableError(
                f"No active Playwright page for session '{session_id}'. Call navigate() with Playwright first."
            )
        await page.fill(selector, text, timeout=10000)
        return True

    async def close_session(self, session_id: str) -> None:
        page = self._pages.pop(session_id, None)
        if page is not None:
            try:
                await page.context.close()
            except Exception as exc:
                logger.debug(f"[Playwright] Failed to close page context for '{session_id}': {exc}")
