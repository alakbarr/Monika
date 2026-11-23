"""Loopback HTTP/SSE wire-compliance tests for CodexProvider & responses_protocol."""

from __future__ import annotations

import base64
import json
import time
from typing import Any
from unittest.mock import patch

import aiohttp
from aiohttp import web
import pytest

from monika.infrastructure.auth.codex_device_flow import (
    CodexCredentials,
    extract_codex_account_id,
    read_codex_cli_credentials,
)
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.llm.rate_limiting.streaming import IncompleteStreamError
from monika.infrastructure.providers.codex_provider import CodexProvider
from monika.infrastructure.providers.responses_protocol import strip_unicode_property_escapes


def _make_fake_jwt(account_id: str, exp_offset: int = 3600) -> str:
    header = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).decode().rstrip("=")
    payload_dict = {
        "exp": int(time.time()) + exp_offset,
        "https://api.openai.com/auth": {"chatgpt_account_id": account_id},
    }
    payload = base64.urlsafe_b64encode(json.dumps(payload_dict).encode()).decode().rstrip("=")
    return f"{header}.{payload}.sig"


def _sse_event(obj: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(obj)}\n\n".encode("utf-8")


@pytest.mark.asyncio
async def test_codex_loopback_wire_contract_and_tool_calls(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-paid-should-never-leak")
    captured_requests: list[dict[str, Any]] = []
    call_count = 0

    async def handle_responses(request: web.Request) -> web.StreamResponse:
        nonlocal call_count
        call_count += 1
        body = await request.json()
        captured_requests.append(
            {
                "path": request.path,
                "headers": dict(request.headers),
                "body": body,
            }
        )

        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)

        if call_count == 1:
            await resp.write(
                _sse_event({"type": "response.reasoning_summary_text.delta", "delta": "Checking trend..."})
            )
            await resp.write(
                _sse_event(
                    {
                        "type": "response.output_item.added",
                        "item": {"type": "function_call", "id": "fc_1", "call_id": "call_abc", "name": "get_price"},
                    }
                )
            )
            await resp.write(
                _sse_event(
                    {
                        "type": "response.function_call_arguments.delta",
                        "item_id": "fc_1",
                        "delta": '{"symbol":"XAUUSD"}',
                    }
                )
            )
            await resp.write(
                _sse_event(
                    {
                        "type": "response.output_item.done",
                        "item": {
                            "type": "function_call",
                            "id": "fc_1",
                            "call_id": "call_abc",
                            "name": "get_price",
                            "arguments": '{"symbol":"XAUUSD"}',
                        },
                    }
                )
            )
            await resp.write(
                _sse_event(
                    {
                        "type": "response.completed",
                        "response": {"usage": {"input_tokens": 120, "output_tokens": 15}},
                    }
                )
            )
        else:
            await resp.write(_sse_event({"type": "response.output_text.delta", "delta": '{"bias":"bullish"}'}))
            await resp.write(
                _sse_event(
                    {
                        "type": "response.completed",
                        "response": {"usage": {"input_tokens": 40, "output_tokens": 8}},
                    }
                )
            )
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_post("/backend-api/codex/responses", handle_responses)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    try:
        jwt_tok = _make_fake_jwt("acct-loopback-99")
        creds = CodexCredentials(access_token=jwt_tok, account_id="acct-loopback-99", source="test")
        with (
            patch("monika.infrastructure.providers.codex_provider.resolve_codex_credentials", return_value=creds),
            patch("monika.infrastructure.providers.codex_provider.async_resolve_codex_credentials", return_value=creds),
        ):
            provider = CodexProvider(
                model="gpt-5.4-high",
                base_url=f"http://127.0.0.1:{port}/backend-api/codex",
                temperature=0.7,
                max_tokens=999,
            )
            assert provider.provider == "codex"
            assert provider.supports_non_streaming is False

            watchdog_ticks = 0

            class _Watchdog:
                def advance_generation(self, n: int) -> None:
                    nonlocal watchdog_ticks
                    watchdog_ticks += n

            provider.set_active_watchdog(_Watchdog())

            tools = [
                {
                    "type": "function",
                    "function": {
                        "name": "get_price",
                        "description": "Fetch symbol price",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "symbol": {"type": "string", "pattern": r"^\p{L}+\d*$"},
                            },
                            "required": ["symbol"],
                        },
                    },
                }
            ]
            resp1 = await provider.run_tool_agent(
                messages=[{"role": "user", "content": "Check XAUUSD"}],
                tools=tools,
                system_prompt="",
                tool_choice={"type": "function", "function": {"name": "get_price"}},
            )
            assert resp1.stop_reason == "tool_use"
            assert resp1.is_paid is False
            tool_blocks = [b for b in resp1.content if b.type == "tool_use"]
            assert len(tool_blocks) == 1
            assert tool_blocks[0].name == "get_price"
            assert tool_blocks[0].input == {"symbol": "XAUUSD"}
            assert watchdog_ticks > 0

            # Second call: classify_json
            parsed = await provider.classify_json(
                "Return bias", schema={"type": "object", "properties": {"bias": {"type": "string"}}}
            )
            assert parsed == {"bias": "bullish"}

        req1 = captured_requests[0]
        assert req1["path"] == "/backend-api/codex/responses"
        assert req1["headers"]["Authorization"] == f"Bearer {jwt_tok}"
        assert "sk-openai-paid-should-never-leak" not in json.dumps(req1)
        assert req1["headers"]["ChatGPT-Account-ID"] == "acct-loopback-99"
        assert req1["headers"]["originator"] == "codex_cli_rs"
        assert req1["headers"]["OpenAI-Beta"] == "responses=experimental"
        assert req1["headers"]["session_id"]
        assert req1["headers"]["x-client-request-id"]

        body1 = req1["body"]
        assert body1["model"] == "gpt-5.4"
        assert body1["reasoning"] == {"effort": "high", "summary": "auto"}
        assert body1["stream"] is True
        assert body1["store"] is False
        assert body1["instructions"] == "You are a helpful assistant."
        for forbidden in ("temperature", "max_tokens", "max_completion_tokens", "max_output_tokens", "top_p"):
            assert forbidden not in body1
        # Unicode property escape stripped
        assert r"\p{L}" not in json.dumps(body1["tools"])
    finally:
        await runner.cleanup()


@pytest.mark.asyncio
async def test_codex_loopback_incomplete_eof_and_sse_errors():
    mode = "eof"

    async def handle_responses(request: web.Request) -> web.StreamResponse:
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        if mode == "eof":
            await resp.write(_sse_event({"type": "response.output_text.delta", "delta": "partial"}))
        elif mode == "overload":
            await resp.write(
                _sse_event(
                    {
                        "type": "error",
                        "error": {"code": "server_is_overloaded", "message": "selected model is at capacity"},
                    }
                )
            )
        elif mode == "quota":
            await resp.write(
                _sse_event(
                    {
                        "type": "response.failed",
                        "response": {
                            "error": {
                                "code": "usage_limit_reached",
                                "message": "Usage limit reached",
                                "resets_in_seconds": 120,
                            }
                        },
                    }
                )
            )
        await resp.write_eof()
        return resp

    app = web.Application()
    app.router.add_post("/backend-api/codex/responses", handle_responses)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    try:
        creds = CodexCredentials(access_token=_make_fake_jwt("acct-err"), account_id="acct-err", source="test")
        with (
            patch("monika.infrastructure.providers.codex_provider.resolve_codex_credentials", return_value=creds),
            patch("monika.infrastructure.providers.codex_provider.async_resolve_codex_credentials", return_value=creds),
        ):
            provider = CodexProvider(model="gpt-5.4", base_url=f"http://127.0.0.1:{port}/backend-api/codex")

            mode = "eof"
            with pytest.raises(IncompleteStreamError):
                await provider.generate("hello")

            mode = "overload"
            with pytest.raises(APIStatusError) as exc_info:
                await provider.generate("hello")
            assert exc_info.value.status == 503

            mode = "quota"
            with pytest.raises(RateLimitError) as rl_info:
                await provider.generate("hello")
            assert rl_info.value.retry_after == pytest.approx(120.0)
    finally:
        await runner.cleanup()


def test_codex_jwt_account_extraction_and_pattern_strip(tmp_path):
    jwt_tok = _make_fake_jwt("acct-jwt-777")
    assert extract_codex_account_id({"access_token": jwt_tok}) == "acct-jwt-777"

    auth_file = tmp_path / "auth.json"
    auth_file.write_text(
        json.dumps(
            {
                "tokens": {"access_token": jwt_tok, "refresh_token": "rt-123"},
                "last_refresh": "2020-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    with patch("monika.infrastructure.auth.codex_device_flow.get_codex_cli_auth_path", return_value=auth_file):
        rec = read_codex_cli_credentials()
        assert rec is not None
        assert rec["account_id"] == "acct-jwt-777"

    cleaned = strip_unicode_property_escapes({"type": "string", "pattern": r"^[\p{L}\P{N}]+$"})
    assert cleaned["pattern"] == r"^[..]+$"
