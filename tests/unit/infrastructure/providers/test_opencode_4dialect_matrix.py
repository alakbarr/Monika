# ==============================================================================
# File: tests/provider/test_opencode_4dialect_matrix.py
# ==============================================================================

"""4-Dialect Loopback Matrix & Parameter Clamping Tests for OpenCodeProvider."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from aiohttp import web

from monika.infrastructure.providers.opencode.client import OpenCodeProvider
from monika.infrastructure.providers.opencode.models import get_opencode_model_specs, resolve_opencode_model


class _OpenCodeFourDialectMockServer:
    def __init__(self) -> None:
        self.app = web.Application()
        self.app.router.add_post("/openai/v1/chat/completions", self._handle_chat_completions)
        self.app.router.add_post("/zen/openai/v1/chat/completions", self._handle_chat_completions)
        self.app.router.add_post("/openai/v1/responses", self._handle_responses)
        self.app.router.add_post("/anthropic/v1/messages", self._handle_messages)
        self.app.router.add_post(r"/google/v1beta/models/{model_action}", self._handle_gemini)
        self.runner: web.AppRunner | None = None
        self.base_root: str = ""
        self.requests: list[dict[str, Any]] = []
        self.zen_balance_cost: float | None = None

    async def __aenter__(self) -> _OpenCodeFourDialectMockServer:
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        assert site._server is not None
        sockets = getattr(site._server, "sockets", None)
        assert sockets
        port = sockets[0].getsockname()[1]
        self.base_root = f"http://127.0.0.1:{port}"
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self.runner is not None:
            await self.runner.cleanup()

    def _record(self, dialect: str, request: web.Request, body: dict[str, Any]) -> None:
        self.requests.append(
            {
                "dialect": dialect,
                "path": request.path,
                "headers": {k.lower(): v for k, v in request.headers.items()},
                "body": body,
            }
        )

    async def _handle_chat_completions(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self._record("chat-completions", request, body)
        model = body.get("model", "unknown")

        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        usage: dict[str, Any] = {"prompt_tokens": 10, "completion_tokens": 5}
        if self.zen_balance_cost is not None:
            usage["cost"] = self.zen_balance_cost
            usage["billing_source"] = "balance"
        chunk1 = {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": '{"ok": true}'}, "finish_reason": None}],
        }
        chunk2 = {
            "id": "chatcmpl-1",
            "object": "chat.completion.chunk",
            "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            "usage": usage,
        }
        await resp.write(f"data: {json.dumps(chunk1)}\n\n".encode("utf-8"))
        await resp.write(f"data: {json.dumps(chunk2)}\n\n".encode("utf-8"))
        await resp.write(b"data: [DONE]\n\n")
        await resp.write_eof()
        return resp

    async def _handle_responses(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self._record("responses", request, body)
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        events = [
            ("response.output_text.delta", {"type": "response.output_text.delta", "delta": '{"ok": true}'}),
            (
                "response.completed",
                {
                    "type": "response.completed",
                    "response": {
                        "id": "resp_oc_1",
                        "status": "completed",
                        "output": [],
                        "usage": {"input_tokens": 12, "output_tokens": 6},
                    },
                },
            ),
        ]
        for ev, payload in events:
            await resp.write(f"event: {ev}\ndata: {json.dumps(payload)}\n\n".encode("utf-8"))
        await resp.write_eof()
        return resp

    async def _handle_messages(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self._record("messages", request, body)
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        events = [
            (
                "message_start",
                {
                    "type": "message_start",
                    "message": {
                        "id": "msg_oc_1",
                        "type": "message",
                        "role": "assistant",
                        "model": body.get("model", "claude-haiku-5-5"),
                        "content": [],
                        "stop_reason": None,
                        "stop_sequence": None,
                        "usage": {"input_tokens": 14, "output_tokens": 1},
                    },
                },
            ),
            (
                "content_block_start",
                {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            ),
            (
                "content_block_delta",
                {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": '{"ok": true}'}},
            ),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            (
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": 7},
                },
            ),
            ("message_stop", {"type": "message_stop"}),
        ]
        for ev, payload in events:
            await resp.write(f"event: {ev}\ndata: {json.dumps(payload)}\n\n".encode("utf-8"))
        await resp.write_eof()
        return resp

    async def _handle_gemini(self, request: web.Request) -> web.StreamResponse:
        body = await request.json()
        self._record("generate-content", request, body)
        resp = web.StreamResponse(status=200, headers={"Content-Type": "text/event-stream"})
        await resp.prepare(request)
        chunk = {
            "candidates": [
                {
                    "content": {"role": "model", "parts": [{"text": '{"ok": true}'}]},
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 4},
        }
        await resp.write(f"data: {json.dumps(chunk)}\n\n".encode("utf-8"))
        await resp.write_eof()
        return resp


@pytest.mark.asyncio
async def test_opencode_all_30_models_and_aliases_dispatch_to_correct_dialect(monkeypatch: pytest.MonkeyPatch):
    from openai._client import AsyncOpenAI as RealAsyncOpenAI

    monkeypatch.setattr("openai.AsyncOpenAI", RealAsyncOpenAI)
    oc_specs = get_opencode_model_specs()
    chat_specs = {mid: sp for mid, sp in oc_specs.items() if sp.dialect != "systemone"}
    assert len(oc_specs) >= 45
    assert len(chat_specs) >= 40
    async with _OpenCodeFourDialectMockServer() as srv:
        with patch(
            "monika.infrastructure.providers.base.client.save_token_usage_record", new_callable=AsyncMock
        ) as mock_rec:
            for model_id, spec in chat_specs.items():
                provider = OpenCodeProvider(
                    model=f"opencode/{model_id}",
                    api_key="oc_sk_test_123",
                    base_url=srv.base_root,
                    plan="go",
                    temperature=0.4,
                )
                try:
                    resp = await provider._generate_raw(
                        messages=[{"role": "user", "content": "ping"}],
                        system_prompt="sys",
                        tools=[
                            {
                                "name": "get_price",
                                "description": "price",
                                "input_schema": {"type": "object", "properties": {}},
                            }
                        ],
                        tool_choice="required",
                    )
                    assert resp.content and resp.content[0].text == '{"ok": true}'
                    last_req = srv.requests[-1]
                    assert last_req["dialect"] == spec.dialect
                    assert last_req["headers"]["x-opencode-session"].startswith("ses_")
                    assert last_req["headers"]["x-opencode-request"].startswith("msg_")
                    assert last_req["headers"]["user-agent"] == "Monika-TradingAgent/1.0"
                    if not spec.supports_temperature:
                        assert "temperature" not in last_req["body"]
                    if not spec.supported_tool_choices:
                        assert "tool_choice" not in last_req["body"]
                finally:
                    await provider.aclose()

            assert mock_rec.call_count == len(chat_specs)
            for call in mock_rec.call_args_list:
                assert call.kwargs["is_paid"] is False
                assert call.kwargs["exact_cost"] == 0.0

    # Aliases resolve cleanly
    assert resolve_opencode_model("gemini-4-argon-contributor")[0] == "gemini-4-argon"
    assert resolve_opencode_model("claude-haiku-5.5")[0] == "claude-haiku-5-5"
    assert resolve_opencode_model("muse-spark-1.3")[0] == "muse-spark-1.3-contributor"


@pytest.mark.asyncio
async def test_opencode_zen_billing_balance_and_structured_fallback(monkeypatch: pytest.MonkeyPatch):
    from openai._client import AsyncOpenAI as RealAsyncOpenAI

    monkeypatch.setattr("openai.AsyncOpenAI", RealAsyncOpenAI)
    async with _OpenCodeFourDialectMockServer() as srv:
        srv.zen_balance_cost = 0.0125
        with patch(
            "monika.infrastructure.providers.base.client.save_token_usage_record", new_callable=AsyncMock
        ) as mock_rec:
            # Paid Zen model with balance cost + no native structured_output (hy3)
            zen_provider = OpenCodeProvider(
                model="opencode/hy3",
                api_key="oc_sk_zen",
                base_url=f"{srv.base_root}/zen/openai/v1",
                plan="zen",
            )
            try:
                parsed, usage = await zen_provider._generate_structured(
                    system_prompt="Return json.",
                    user_message="go",
                    json_schema={"type": "object", "properties": {"ok": {"type": "boolean"}}},
                )
                assert parsed == {"ok": True}
                assert "response_format" not in srv.requests[-1]["body"]
                assert mock_rec.call_args.kwargs["exact_cost"] == pytest.approx(0.0125)
                assert mock_rec.call_args.kwargs["is_paid"] is True
                assert mock_rec.call_args.kwargs["cost_source"] == "opencode_zen_balance"
            finally:
                await zen_provider.aclose()

            # Free model stays is_paid=False even under plan="zen"
            srv.zen_balance_cost = None
            free_provider = OpenCodeProvider(
                model="opencode/beam-free",
                api_key="oc_sk_zen",
                base_url=srv.base_root,
                plan="zen",
            )
            try:
                await free_provider._generate_raw(messages=[{"role": "user", "content": "hi"}])
                assert mock_rec.call_args.kwargs["is_paid"] is False
                assert mock_rec.call_args.kwargs["exact_cost"] == 0.0
            finally:
                await free_provider.aclose()
