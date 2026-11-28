# ==============================================================================
# Package: monika.infrastructure.browser
# File: __init__.py
# ==============================================================================

"""
Playwright-backed SSRF-isolated Browser Automation Package.
"""

from monika.infrastructure.browser.playwright_controller import (
    BrowserMemoryDeferredError,
    BrowserPageSnapshot,
    BrowserSessionError,
    PlaywrightBrowserController,
    PlaywrightUnavailableError,
    get_playwright_browser_controller,
)

__all__ = [
    "BrowserMemoryDeferredError",
    "BrowserPageSnapshot",
    "BrowserSessionError",
    "PlaywrightBrowserController",
    "PlaywrightUnavailableError",
    "get_playwright_browser_controller",
]
