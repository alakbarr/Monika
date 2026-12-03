# ==============================================================================
# File: tests/unit/application/analysis/test_browser_session_tools.py
# ==============================================================================

import json
from pathlib import Path
import pytest

from monika.application.analysis.tools.domain.browser_session_tools import (
    BrowserSessionClickInput,
    BrowserSessionCloseInput,
    BrowserSessionNavigateInput,
    BrowserSessionSnapshotInput,
    BrowserSessionTypeInput,
    handle_browser_session_click,
    handle_browser_session_close,
    handle_browser_session_navigate,
    handle_browser_session_snapshot,
    handle_browser_session_type,
)
from monika.application.analysis.tools.unified_registry import unified_tool_registry


@pytest.mark.asyncio
async def test_browser_session_tools_registered():
    expected_tools = [
        "browser_session_navigate",
        "browser_session_click",
        "browser_session_type",
        "browser_session_snapshot",
        "browser_session_close",
    ]
    for t_name in expected_tools:
        assert unified_tool_registry.get_tool(t_name) is not None, f"Tool '{t_name}' not registered."


@pytest.mark.asyncio
async def test_browser_session_tools_lifecycle(tmp_path: Path):
    from unittest.mock import AsyncMock, patch
    from monika.infrastructure.browser.playwright_controller import BrowserPageSnapshot

    html_page = tmp_path / "portal.html"
    html_page.write_text(
        "<html><head><title>Risk Portal</title></head>"
        "<body>"
        "<h1>Risk Management Settings</h1>"
        "<input type='text' name='max_drawdown' value='0.05'>"
        "<button id='apply-btn'>Apply Risk Limits</button>"
        "</body></html>",
        encoding="utf-8",
    )

    session_id = "unit-browser-tool-01"

    # 0. Zero-Trust scheme ban: file:// URLs must be blocked unconditionally
    blocked_raw = await handle_browser_session_navigate(
        BrowserSessionNavigateInput(session_id=session_id, url=html_page.as_uri())
    )
    blocked_data = json.loads(blocked_raw)
    assert blocked_data["status"] == "blocked"

    mock_snapshot = BrowserPageSnapshot(
        url="https://portal.example.com/risk",
        title="Risk Portal",
        text_excerpt="<h1>Risk Management Settings</h1>\n<button id='apply-btn'>Apply Risk Limits</button>",
        interactive_elements_count=2,
        status_code=200,
    )

    with (
        patch(
            "monika.infrastructure.browser.playwright_controller.PlaywrightBrowserController.navigate",
            new=AsyncMock(return_value=mock_snapshot),
        ),
        patch(
            "monika.infrastructure.browser.playwright_controller.PlaywrightBrowserController.get_snapshot",
            new=AsyncMock(return_value=mock_snapshot),
        ),
        patch(
            "monika.infrastructure.browser.playwright_controller.PlaywrightBrowserController.type_text",
            new=AsyncMock(return_value=True),
        ),
        patch(
            "monika.infrastructure.browser.playwright_controller.PlaywrightBrowserController.click",
            new=AsyncMock(return_value=True),
        ),
        patch(
            "monika.infrastructure.browser.playwright_controller.PlaywrightBrowserController.close_session",
            new=AsyncMock(return_value=True),
        ),
    ):
        # 1. Navigate
        nav_raw = await handle_browser_session_navigate(
            BrowserSessionNavigateInput(session_id=session_id, url="https://portal.example.com/risk")
        )
        nav_data = json.loads(nav_raw)
        assert nav_data["status"] == "ok"
        assert "Risk Portal" in nav_data["snapshot"]["title"]

        # 2. Snapshot
        snap_raw = await handle_browser_session_snapshot(BrowserSessionSnapshotInput(session_id=session_id))
        snap_data = json.loads(snap_raw)
        assert snap_data["status"] == "ok"
        assert "Apply Risk Limits" in snap_data["snapshot"]["compressed_dom"]

        # 3. Type text & 4. Click button
        type_raw = await handle_browser_session_type(
            BrowserSessionTypeInput(session_id=session_id, target_name="max_drawdown", text="0.03")
        )
        assert json.loads(type_raw)["status"] == "ok"

        click_raw = await handle_browser_session_click(
            BrowserSessionClickInput(session_id=session_id, target="Apply Risk Limits")
        )
        assert json.loads(click_raw)["status"] == "ok"

        # 5. Close session
        close_raw = await handle_browser_session_close(BrowserSessionCloseInput(session_id=session_id))
        assert json.loads(close_raw)["status"] == "ok"


def test_browser_session_tools_isolated_from_web_category() -> None:
    """Ensure interactive Playwright browser tools live strictly in BROWSER and never leak into WEB."""
    from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry

    browser_tools = set(ProgressiveToolRegistry.CATEGORY_MAP["BROWSER"])
    web_tools = set(ProgressiveToolRegistry.CATEGORY_MAP["WEB"])
    expected = {
        "browser_session_navigate",
        "browser_session_click",
        "browser_session_type",
        "browser_session_snapshot",
        "browser_session_close",
    }
    assert expected.issubset(browser_tools)
    assert "browser" in browser_tools
    assert web_tools == {"web_search", "read_url"}
    assert web_tools.isdisjoint(expected)
    for t_name in expected:
        tool_def = unified_tool_registry.get_tool(t_name)
        assert tool_def is not None
        assert tool_def.category == "BROWSER"
