# ==============================================================================
# File: analysis/tools/domain/browser_tool.py
# ==============================================================================

"""
Interactive Browser Automation Tool via Consolidated Stealth Playwright.
Provides real browser automation when web_search, scrapers, or HTTP read_url fail
due to JavaScript rendering, Cloudflare Turnstile, complex SPAs, or interactive pages.
"""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path as Path
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.container import resolve_port
from monika.core.security.ssrf_guard import async_validate_request_url
from monika.domain.ports.tool_runtime_port import ToolRuntimePort

logger = logging.getLogger("TradingAgent.Tools.Browser")

_BROWSER_TOOL_SESSION_ID = "monika_browser_tool"


class BrowserSessionManager:
    """Manages active interactive browser tool session through PlaywrightBrowserController."""

    session_id: str = _BROWSER_TOOL_SESSION_ID

    @classmethod
    def get_controller(cls) -> Any:
        return resolve_port("tool_runtime_port", ToolRuntimePort).get_browser_controller()

    @classmethod
    async def aclose(cls) -> None:
        try:
            await cls.get_controller().close_session(cls.session_id)
        except Exception as exc:
            logger.debug("BrowserTool session close skipped: %s", exc)


class BrowserActionInput(BaseModel):
    action: str = Field(
        ..., description="Action to perform: 'open', 'extract', 'click', 'type', 'screenshot', 'close'."
    )
    url: Optional[str] = Field(None, description="Target URL (required for 'open').")
    selector: Optional[str] = Field(None, description="CSS or XPath selector for click/type/extract.")
    text: Optional[str] = Field(None, description="Text to type into input field (for 'type').")
    headless: bool = Field(True, description="Run browser in headless mode (default True).")


@unified_tool_registry.register(
    name="browser",
    category="RESEARCH",
    input_model=BrowserActionInput,
)
async def handle_browser_tool(params: BrowserActionInput, context: Optional[Any] = None) -> Dict[str, Any]:
    """Execute interactive browser automation asynchronously via PlaywrightBrowserController."""
    action = params.action.lower().strip()
    if action == "close":
        await BrowserSessionManager.aclose()
        return {"status": "success", "message": "Browser session closed."}

    controller = BrowserSessionManager.get_controller()
    session_id = BrowserSessionManager.session_id

    try:
        if action == "open":
            if not params.url:
                return {"status": "error", "error": "Parameter 'url' is required for action 'open'."}
            try:
                safe_url = await async_validate_request_url(params.url)
            except Exception as ssrf_err:
                return {
                    "status": "error",
                    "error": f"SSRFProtectionViolation: URL '{params.url}' is blocked: {ssrf_err}",
                }
            page = await controller.get_or_open_page(session_id, safe_url)
            if page is None:
                return {"status": "error", "error": "Failed to initialize Playwright browser page."}
            title = ""
            if hasattr(page, "title"):
                raw_title = page.title()
                title = str((await raw_title) if hasattr(raw_title, "__await__") else raw_title)
            return {
                "status": "success",
                "action": "open",
                "url": params.url,
                "title": title,
                "current_url": getattr(page, "url", safe_url),
            }

        if action == "extract":
            extracted_str = str((await controller.extract(session_id, selector=params.selector)) or "")
            return {
                "status": "success",
                "action": "extract",
                "selector": params.selector,
                "content": extracted_str[:10000],
                "length": len(extracted_str),
            }

        if action == "click":
            if not params.selector:
                return {"status": "error", "error": "Parameter 'selector' is required for action 'click'."}
            await controller.click(session_id, params.selector)
            return {
                "status": "success",
                "action": "click",
                "selector": params.selector,
            }

        if action == "type":
            if not params.selector or params.text is None:
                return {"status": "error", "error": "Parameters 'selector' and 'text' are required for action 'type'."}
            await controller.type_text(session_id, params.selector, params.text)
            return {
                "status": "success",
                "action": "type",
                "selector": params.selector,
                "typed_text": params.text,
            }

        if action == "screenshot":
            from monika.core.paths import get_data_dir

            out_dir = get_data_dir() / "screenshots"
            await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
            filename = f"browser_{int(time.time())}.png"
            filepath = out_dir / filename
            saved = await controller.screenshot(session_id, str(filepath))
            return {
                "status": "success",
                "action": "screenshot",
                "file_path": str(saved),
                "filename": filename,
            }

        return {
            "status": "error",
            "error": f"Unknown action: '{action}'. Must be open, extract, click, type, screenshot, or close.",
        }
    except Exception as e:
        logger.error(f"Browser action '{action}' failed: {e}", exc_info=True)
        return {"status": "error", "action": action, "error": str(e)}
