# ==============================================================================
# File: infrastructure/mcp/servers/fetch_server.py
# Description: Free Built-in Web Fetcher MCP Server
# Extracts clean text from public HTTP/HTTPS URLs using SSRFPinningResolver.
# ==============================================================================

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional
import urllib.parse

from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.core.security.ssrf_guard import async_validate_request_url
from monika.infrastructure.mcp.protocol import (
    LATEST_PROTOCOL_VERSION,
    METHOD_NOT_FOUND,
    make_error_response,
    make_result_response,
    run_stdio_jsonrpc,
)
from monika.infrastructure.network.http_client_factory import HttpClientFactory

_MAX_FETCH_BYTES = 2 * 1024 * 1024
_MAX_CHARS_CAP = 12_000
_ALLOWED_MIME_PREFIXES = ("text/", "application/json", "application/xml", "application/xhtml+xml")


async def validate_safe_url(url: str) -> str:
    """Validate that the URL uses http/https and resolves strictly to public IP space."""
    parsed = urllib.parse.urlparse((url or "").strip())
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError("URL must start with http:// or https://")
    if not parsed.hostname:
        raise ValueError("URL must include a valid hostname")
    return await async_validate_request_url(url)


class FetchMcpServer:
    """Zero-trust public web page text extraction MCP server."""

    def __init__(self) -> None:
        self.name = "web-fetch-server"
        self.version = "1.1.0"

    def get_tool_definitions(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "fetch_url_text",
                "description": "Fetch and extract clean readable text from a public web page URL.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "HTTP or HTTPS URL to fetch."},
                        "max_chars": {"type": "integer", "description": "Max characters (100..12000, default 4000)."},
                    },
                    "required": ["url"],
                },
            }
        ]

    def _clean_html(self, html_content: str) -> str:
        text = re.sub(r"<script.*?</script>", "", html_content, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<style.*?</style>", "", text, flags=re.DOTALL | re.IGNORECASE)
        text = re.sub(r"<[^>]+>", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text

    async def handle_tool_call(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        if tool_name == "fetch_url_text":
            url = str(arguments.get("url", "") or "").strip()
            max_chars = max(100, min(int(arguments.get("max_chars", 4000)), _MAX_CHARS_CAP))
            safe_url = await validate_safe_url(url)

            status, content_type, body = await HttpClientFactory.get_instance().fetch_public_url(
                safe_url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Monika/1.1"},
                max_bytes=_MAX_FETCH_BYTES,
                max_redirects=5,
                timeout_seconds=15.0,
            )
            if status >= 400:
                raise RuntimeError(f"HTTP error {status} fetching URL")

            ct_clean = content_type.split(";", 1)[0].strip().lower()
            if ct_clean and not ct_clean.startswith(_ALLOWED_MIME_PREFIXES):
                raise ValueError(f"Unsupported MIME content type '{ct_clean}' for text extraction")

            raw_text = body.decode("utf-8", errors="replace")
            cleaned = self._clean_html(raw_text)
            sanitized = PromptInjectionScanner.sanitize_or_block(cleaned[:max_chars], source="mcp_fetch")
            return {"url": safe_url, "length": len(sanitized), "content": sanitized[:max_chars]}

        raise ValueError(f"Unknown tool: '{tool_name}'")

    async def handle_request(self, req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params", {}) or {}

        if method == "initialize":
            return make_result_response(
                req_id,
                {
                    "protocolVersion": LATEST_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": self.name, "version": self.version},
                },
            )
        elif method == "notifications/initialized":
            return None
        elif method == "ping":
            return make_result_response(req_id, {})
        elif method == "tools/list":
            return make_result_response(req_id, {"tools": self.get_tool_definitions()})
        elif method == "tools/call":
            t_name = params.get("name")
            args = params.get("arguments", {}) or {}
            if not isinstance(t_name, str) or not isinstance(args, dict):
                return make_error_response(
                    req_id, -32602, "Invalid params: expected string 'name' and object 'arguments'"
                )
            try:
                res = await self.handle_tool_call(t_name, args)
                return make_result_response(
                    req_id,
                    {"content": [{"type": "text", "text": json.dumps(res, indent=2)}]},
                )
            except Exception as e:
                return make_result_response(
                    req_id,
                    {"isError": True, "content": [{"type": "text", "text": f"Error: {e}"}]},
                )
        return make_error_response(req_id, METHOD_NOT_FOUND, f"Unknown method: '{method}'")

    async def run(self) -> None:
        await run_stdio_jsonrpc(self.handle_request)


if __name__ == "__main__":
    import asyncio

    server = FetchMcpServer()
    asyncio.run(server.run())
