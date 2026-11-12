# ==============================================================================
# Package: monika.infrastructure.browser
# File: __init__.py
# ==============================================================================

"""
Session-Attached Browser Automation Package.
Provides multi-tab, state-isolated browser automation with compressed DOM representation.
"""

from monika.infrastructure.browser.session_browser import (
    BrowserPageSnapshot,
    SessionBrowserController,
    get_session_browser_controller,
)

__all__ = [
    "BrowserPageSnapshot",
    "SessionBrowserController",
    "get_session_browser_controller",
]
