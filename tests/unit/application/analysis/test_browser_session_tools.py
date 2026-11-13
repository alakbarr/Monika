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

    # 1. Navigate
    nav_raw = await handle_browser_session_navigate(
        BrowserSessionNavigateInput(session_id=session_id, url=html_page.as_uri())
    )
    nav_data = json.loads(nav_raw)
    assert nav_data["status"] == "ok"
    assert "Risk Portal" in nav_data["snapshot"]["title"]

    # 2. Snapshot
    snap_raw = await handle_browser_session_snapshot(BrowserSessionSnapshotInput(session_id=session_id))
    snap_data = json.loads(snap_raw)
    assert snap_data["status"] == "ok"
    assert "Apply Risk Limits" in snap_data["snapshot"]["compressed_dom"]

    # 3. Type text & 4. Click button (delegate to PlaywrightBrowserController)
    from unittest.mock import AsyncMock, patch

    with (
        patch(
            "monika.infrastructure.browser.playwright_controller.PlaywrightBrowserController.type_text",
            new=AsyncMock(return_value=True),
        ),
        patch(
            "monika.infrastructure.browser.playwright_controller.PlaywrightBrowserController.click",
            new=AsyncMock(return_value=True),
        ),
    ):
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
