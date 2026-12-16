# ==============================================================================
# File: analysis/tools/domain/browser_session_tools.py
# ==============================================================================

"""
Session-Attached Browser Automation Domain Tools.
Provides multi-turn interactive web navigation, clicking, form submission,
and compressed semantic DOM inspection:
  - browser_session_navigate: Navigate to URL and receive compressed semantic DOM.
  - browser_session_click: Click an interactive link or button.
  - browser_session_type: Enter text into input or textarea elements.
  - browser_session_snapshot: Retrieve the active page snapshot without navigating.
  - browser_session_close: Clean up and close the browser session.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import tempfile
from typing import Any, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.application.bootstrap import resolve_port
from monika.domain.ports.tool_runtime_port import ToolRuntimePort

logger = logging.getLogger("TradingAgent.Tools.BrowserSession")


def get_playwright_browser_controller() -> Any:
    return resolve_port("tool_runtime_port", ToolRuntimePort).get_browser_controller()


class BrowserSessionNavigateInput(BaseModel):
    session_id: str = Field(..., description="Unique identifier of the persistent browser session.")
    url: str = Field(
        ..., description="Public HTTP or HTTPS web URL (or scoped localhost URL when dev_server_port is given)."
    )
    dev_server_port: Optional[int] = Field(
        default=None,
        description="Optional scoped localhost dev-server port (>=1024, outside Monika/Postgres/MT5 denylist).",
    )
    capture_screenshot: bool = Field(
        default=False,
        description="Capture a visual PNG screenshot after navigating to inspect layout or UI regressions.",
    )


class BrowserSessionClickInput(BaseModel):
    session_id: str = Field(..., description="Unique identifier of the persistent browser session.")
    target: str = Field(..., description="Text or identifier of the link/button to click.")


class BrowserSessionTypeInput(BaseModel):
    session_id: str = Field(..., description="Unique identifier of the persistent browser session.")
    target_name: str = Field(..., description="Name or identifier of the input field.")
    text: str = Field(..., description="Text string to input.")


class BrowserSessionSnapshotInput(BaseModel):
    session_id: str = Field(..., description="Unique identifier of the persistent browser session.")


class BrowserSessionCloseInput(BaseModel):
    session_id: str = Field(..., description="Unique identifier of the persistent browser session to terminate.")


@unified_tool_registry.register(
    name="browser_session_navigate",
    category="BROWSER",
    input_model=BrowserSessionNavigateInput,
    defer_loading=True,
    input_examples=[
        {"session_id": "qa_docs_1", "url": "https://example.com/docs"},
        {"session_id": "local_qa", "url": "http://127.0.0.1:5173/dashboard"},
    ],
)
async def handle_browser_session_navigate(
    params: BrowserSessionNavigateInput,
    context: Optional[Any] = None,
) -> str:
    """Navigate to a public HTTP(S) web page and return a token-compressed semantic DOM snapshot."""
    controller = get_playwright_browser_controller()
    if params.dev_server_port is not None:
        try:
            controller.allow_dev_server_port(params.dev_server_port)
        except ValueError as port_err:
            return json.dumps(
                {"status": "blocked", "session_id": params.session_id, "error": str(port_err)},
                indent=2,
            )
    try:
        snapshot = await controller.navigate(params.session_id, params.url)
        if params.capture_screenshot:
            safe_sid = re.sub(r"[^A-Za-z0-9_.-]+", "_", params.session_id)[:40] or "session"
            shot_file = str(Path(tempfile.gettempdir()) / f"monika_qa_{safe_sid}.png")
            resolved_shot = await controller.screenshot(params.session_id, shot_file)
            if getattr(snapshot, "screenshot_path", None) is None:
                snapshot.screenshot_path = resolved_shot
    except Exception as sec_err:
        if not resolve_port("tool_runtime_port", ToolRuntimePort).is_browser_session_error(sec_err):
            raise
        return json.dumps(
            {
                "status": "blocked",
                "session_id": params.session_id,
                "error": str(sec_err),
            },
            indent=2,
        )
    return json.dumps(
        {
            "status": "ok",
            "snapshot": snapshot.to_dict(),
            "message": f"Navigated to '{snapshot.url}' ({snapshot.status_code}). Found {snapshot.interactive_elements_count} interactive elements.",
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="browser_session_click",
    category="BROWSER",
    input_model=BrowserSessionClickInput,
)
async def handle_browser_session_click(
    params: BrowserSessionClickInput,
    context: Optional[Any] = None,
) -> str:
    """Click an interactive link or button within the active browser session."""
    controller = get_playwright_browser_controller()
    success = await controller.click(params.session_id, params.target)
    return json.dumps(
        {
            "status": "ok" if success else "failed",
            "session_id": params.session_id,
            "clicked": success,
            "target": params.target,
            "message": f"Successfully clicked '{params.target}'."
            if success
            else f"Target '{params.target}' not found in active page.",
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="browser_session_type",
    category="BROWSER",
    input_model=BrowserSessionTypeInput,
)
async def handle_browser_session_type(
    params: BrowserSessionTypeInput,
    context: Optional[Any] = None,
) -> str:
    """Enter text into a form input field within the active browser session."""
    controller = get_playwright_browser_controller()
    success = await controller.type_text(params.session_id, params.target_name, params.text)
    return json.dumps(
        {
            "status": "ok" if success else "failed",
            "session_id": params.session_id,
            "typed": success,
            "target_name": params.target_name,
            "message": f"Successfully typed text into '{params.target_name}'."
            if success
            else f"Input field '{params.target_name}' not found.",
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="browser_session_snapshot",
    category="BROWSER",
    input_model=BrowserSessionSnapshotInput,
)
async def handle_browser_session_snapshot(
    params: BrowserSessionSnapshotInput,
    context: Optional[Any] = None,
) -> str:
    """Inspect the current compressed DOM and page state of an active browser session."""
    controller = get_playwright_browser_controller()
    snapshot = await controller.get_snapshot(params.session_id)
    if not snapshot:
        return json.dumps(
            {
                "status": "error",
                "session_id": params.session_id,
                "error": f"Session '{params.session_id}' not found or has no active page.",
            },
            indent=2,
        )
    return json.dumps(
        {
            "status": "ok",
            "snapshot": snapshot.to_dict(),
        },
        indent=2,
    )


@unified_tool_registry.register(
    name="browser_session_close",
    category="BROWSER",
    input_model=BrowserSessionCloseInput,
)
async def handle_browser_session_close(
    params: BrowserSessionCloseInput,
    context: Optional[Any] = None,
) -> str:
    """Terminate and clear an active browser session."""
    controller = get_playwright_browser_controller()
    closed = await controller.close_session(params.session_id)
    return json.dumps(
        {
            "status": "ok" if closed else "not_found",
            "session_id": params.session_id,
            "closed": closed,
            "message": f"Browser session '{params.session_id}' closed." if closed else "Session not found.",
        },
        indent=2,
    )
