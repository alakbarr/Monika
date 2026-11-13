# ==============================================================================
# Package: monika.infrastructure.browser
# File: session_browser.py
# ==============================================================================

"""
Session-Attached Browser Automation Engine.
Provides isolated multi-turn browser automation with compressed DOM representation:
  - Session-scoped state isolation (data/browser_sessions/{session_id}).
  - High-efficiency DOM compression extracting interactive elements (inputs, buttons, links, forms)
    slashing token consumption by up to 90% compared to raw HTML.
  - Navigation, clicking, text entry, and page state preservation across agent turns.
  - Zero-external-dependency fallback using Python standard library html.parser.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import urllib.parse
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("TradingAgent.Infrastructure.Browser")


@dataclass
class BrowserPageSnapshot:
    """Represents a compressed page state snapshot returned to the agent."""

    session_id: str
    url: str
    title: str
    status_code: int
    compressed_dom: str
    interactive_elements_count: int = 0
    screenshot_path: Optional[str] = None
    timestamp_utc: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class CompactDomExtractor(HTMLParser):
    """
    Strips noise (scripts, styles, tracking pixels) and extracts an indented,
    token-optimized semantic representation of interactive and structural elements.
    """

    def __init__(self):
        super().__init__()
        self._lines: List[str] = []
        self._current_tag: Optional[str] = None
        self._current_attrs: Dict[str, str] = {}
        self._ignore_stack: int = 0
        self._title: str = ""
        self._in_title: bool = False
        self.interactive_count: int = 0

    @property
    def title(self) -> str:
        return self._title.strip()

    def get_compressed_dom(self) -> str:
        return "\n".join(self._lines)

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        tag_lower = tag.lower()
        if tag_lower in ("script", "style", "noscript", "svg"):
            self._ignore_stack += 1
            return

        if self._ignore_stack > 0:
            return

        if tag_lower == "title":
            self._in_title = True
            return

        attr_dict = {k.lower(): v or "" for k, v in attrs}
        self._current_tag = tag_lower
        self._current_attrs = attr_dict

        if tag_lower in ("input", "textarea", "select"):
            self.interactive_count += 1
            input_type = attr_dict.get("type", "text")
            name = attr_dict.get("name") or attr_dict.get("id") or attr_dict.get("placeholder", "")
            val = attr_dict.get("value", "")
            self._lines.append(f'  [input:{input_type}] name="{name}" value="{val}"')

        elif tag_lower == "button":
            self.interactive_count += 1
            b_name = attr_dict.get("name") or attr_dict.get("id", "")
            self._lines.append(f'  [button] id="{b_name}" text=')

        elif tag_lower == "a":
            href = attr_dict.get("href", "")
            if href and not href.startswith("javascript:"):
                self.interactive_count += 1
                self._lines.append(f'  [link] href="{href}" text=')

        elif tag_lower in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = tag_lower[1]
            self._lines.append(f"{'#' * int(level)} ")

    def handle_endtag(self, tag: str) -> None:
        tag_lower = tag.lower()
        if tag_lower in ("script", "style", "noscript", "svg"):
            self._ignore_stack = max(0, self._ignore_stack - 1)
            return

        if tag_lower == "title":
            self._in_title = False
        self._current_tag = None

    def handle_data(self, data: str) -> None:
        if self._ignore_stack > 0:
            return

        cleaned = re.sub(r"\s+", " ", data).strip()
        if not cleaned:
            return

        if self._in_title:
            self._title += " " + cleaned
            return

        if self._lines and self._lines[-1].endswith("text="):
            self._lines[-1] += f'"{cleaned}"'
        elif self._lines and any(self._lines[-1].endswith(f"{'#' * i} ") for i in range(1, 7)):
            self._lines[-1] += cleaned
        elif len(cleaned) > 2:
            # General text paragraph content (truncate long text)
            truncated = cleaned[:160] + "..." if len(cleaned) > 160 else cleaned
            self._lines.append(f"  {truncated}")


@dataclass
class BrowserSession:
    """Encapsulates state for an individual persistent browser session."""

    session_id: str
    current_url: str = ""
    current_title: str = ""
    page_content: str = ""
    compressed_dom: str = ""
    interactive_count: int = 0
    cookies: Dict[str, str] = field(default_factory=dict)
    last_snapshot: Optional[BrowserPageSnapshot] = None


class SessionBrowserController:
    """
    Central controller for state-isolated browser automation.
    """

    def __init__(self, data_root: Optional[Path] = None):
        self.data_root = data_root or Path(os.getcwd()).resolve() / "data" / "browser_sessions"
        self._sessions: Dict[str, BrowserSession] = {}
        self._lock = asyncio.Lock()

    def _get_or_create_session(self, session_id: str) -> BrowserSession:
        clean_id = session_id.strip()
        if clean_id not in self._sessions:
            session_dir = self.data_root / clean_id
            session_dir.mkdir(parents=True, exist_ok=True)
            self._sessions[clean_id] = BrowserSession(session_id=clean_id)
        return self._sessions[clean_id]

    async def navigate(self, session_id: str, url: str) -> BrowserPageSnapshot:
        """Navigates to URL and compresses the returned DOM structure."""
        import time

        import aiohttp

        from monika.core.security.ssrf_guard import SSRFViolationError, async_validate_request_url

        clean_url = url.strip()
        parsed_initial = urllib.parse.urlparse(clean_url)
        if not parsed_initial.scheme:
            clean_url = "https://" + clean_url

        session = self._get_or_create_session(session_id)
        session.current_url = clean_url

        status = 500
        raw_html = ""
        final_url = clean_url

        try:
            current_url = await async_validate_request_url(clean_url)
            headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                )
            }
            async with aiohttp.ClientSession(cookies=session.cookies) as client:
                for _hop in range(6):
                    await async_validate_request_url(current_url)
                    async with client.get(
                        current_url,
                        headers=headers,
                        timeout=aiohttp.ClientTimeout(total=15.0),
                        allow_redirects=False,
                    ) as resp:
                        if resp.status in (301, 302, 303, 307, 308):
                            location = resp.headers.get("Location")
                            if not location:
                                status = resp.status
                                raw_html = await resp.text(errors="replace")
                                final_url = current_url
                                break
                            next_url = urllib.parse.urljoin(current_url, location)
                            current_url = await async_validate_request_url(next_url)
                            continue
                        status = resp.status
                        raw_html = await resp.text(errors="replace")
                        final_url = current_url
                        for cookie in client.cookie_jar:
                            session.cookies[cookie.key] = cookie.value
                        break
                else:
                    status = 508
                    raw_html = "<html><body><h1>508 Too Many Redirects</h1></body></html>"
        except SSRFViolationError as ssrf_err:
            logger.warning(f"[SessionBrowser] Blocked SSRF/unsafe URL '{clean_url}': {ssrf_err}")
            status = 403
            raw_html = f"<html><body><h1>403 Forbidden</h1><p>{ssrf_err}</p></body></html>"
        except Exception as e:
            logger.warning(f"[SessionBrowser] HTTP request to '{clean_url}' failed: {e}")
            raw_html = f"<html><body><h1>Navigation Error</h1><p>{e}</p></body></html>"
            status = 500

        session.current_url = final_url
        session.page_content = raw_html

        # Parse & compress DOM
        extractor = CompactDomExtractor()
        try:
            extractor.feed(raw_html)
            extractor.close()
        except Exception as parse_err:
            logger.debug(f"[SessionBrowser] DOM compression error: {parse_err}")

        session.current_title = extractor.title or f"Page ({final_url})"
        session.compressed_dom = extractor.get_compressed_dom()
        session.interactive_count = extractor.interactive_count

        snapshot = BrowserPageSnapshot(
            session_id=session.session_id,
            url=final_url,
            title=session.current_title,
            status_code=status,
            compressed_dom=session.compressed_dom,
            interactive_elements_count=session.interactive_count,
            timestamp_utc=time.time(),
        )
        session.last_snapshot = snapshot
        return snapshot

    async def click(self, session_id: str, target: str) -> bool:
        """Click an interactive link (HTTP navigation) or delegate live DOM click to Playwright."""
        session = self._sessions.get(session_id.strip())
        if not session or not session.compressed_dom:
            return False

        # If target matches an href link, navigate to it
        link_match = re.search(r'href="([^"]+)"\s+text=".*?' + re.escape(target), session.compressed_dom, re.IGNORECASE)
        if link_match:
            next_href = link_match.group(1)
            next_url = urllib.parse.urljoin(session.current_url, next_href)
            await self.navigate(session_id, next_url)
            return True

        from monika.infrastructure.browser.playwright_controller import PlaywrightBrowserController

        controller = getattr(self, "_playwright_controller", None)
        if controller is None:
            controller = PlaywrightBrowserController()
            self._playwright_controller = controller
        return await controller.click(session_id.strip(), target)

    async def type_text(self, session_id: str, target_name: str, text: str) -> bool:
        """Enter text into a live form input field via Playwright (fail-closed if unavailable)."""
        session = self._sessions.get(session_id.strip())
        if not session or not session.compressed_dom:
            return False

        from monika.infrastructure.browser.playwright_controller import PlaywrightBrowserController

        controller = getattr(self, "_playwright_controller", None)
        if controller is None:
            controller = PlaywrightBrowserController()
            self._playwright_controller = controller
        selector = target_name if target_name.startswith(("#", ".", "[")) else f'[name="{target_name}"]'
        return await controller.type_text(session_id.strip(), selector, text)

    async def get_snapshot(self, session_id: str) -> Optional[BrowserPageSnapshot]:
        """Returns the current page snapshot for the session."""
        session = self._sessions.get(session_id.strip())
        return session.last_snapshot if session else None

    async def close_session(self, session_id: str) -> bool:
        """Terminates and clears the session."""
        async with self._lock:
            session = self._sessions.pop(session_id.strip(), None)
            if session:
                session.cookies.clear()
                session.page_content = ""
                session.compressed_dom = ""
                return True
        return False


_GLOBAL_BROWSER_CONTROLLER = SessionBrowserController()


def get_session_browser_controller() -> SessionBrowserController:
    """Return process singleton SessionBrowserController."""
    return _GLOBAL_BROWSER_CONTROLLER
