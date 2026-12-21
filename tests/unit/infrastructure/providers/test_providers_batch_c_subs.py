"""Unit coverage for Wave 3E Batch C2: responses_protocol, codex, claude_agent, typesafe."""

from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from typesafe_sdk import Choice, ChoiceAnswer, Noul, NoulAnswer, Score, SystemOneResponse
from typesafe_sdk._core.response_types import Usage as TSUsage

from monika.infrastructure.auth.codex_device_flow import CodexCredentials
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.llm.rate_limiting.streaming import IncompleteStreamError, StreamConfig, StreamResult
from monika.infrastructure.providers import claude_agent_provider as cap_mod
from monika.infrastructure.providers import codex_provider as codex_mod
from monika.infrastructure.providers import responses_protocol as rp
from monika.infrastructure.providers import typesafe_provider as ts_mod


def test_responses_protocol_helpers_and_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    assert rp.strip_unicode_property_escapes({"pattern": r"\p{L}+", "arr": [{"pattern": r"\P{N}"}], "n": 1}) == {
        "pattern": ".+",
        "arr": [{"pattern": "."}],
        "n": 1,
    }
    assert rp.extract_codex_reasoning_suffix("gpt-5-xhigh") == ("gpt-5", "xhigh")
    assert rp.extract_codex_reasoning_suffix("-xhigh") == ("-xhigh", None)
    assert rp.flatten_instructions(None) == "You are a helpful assistant."
    assert (
        rp.flatten_instructions(("part1", ["part2", {"text": "p3"}, {"content": "p4"}, {"text": ""}, 99]))
        == "part1\n\npart2\n\np3\n\np4"
    )
    assert rp.flatten_instructions(["", 42]) == "You are a helpful assistant."

    assert rp.normalize_responses_tools(None) == []
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.providers.responses_protocol.ToolSchemaNormalizer.to_openai",
            lambda _t, **_k: [
                "skip",
                {"type": "function", "function": "bad"},
                {"type": "function", "function": {"name": ""}},
                {
                    "type": "function",
                    "function": {
                        "name": "t1",
                        "description": "d",
                        "parameters": {"type": "object", "properties": {"p": {"type": "string", "pattern": r"\p{L}"}}},
                    },
                },
            ],
        )
        nt = rp.normalize_responses_tools([{"name": "x"}])
        assert len(nt) == 1 and nt[0]["parameters"]["properties"]["p"]["pattern"] == "."

    assert rp.normalize_responses_tool_choice(None) is None
    assert rp.normalize_responses_tool_choice("any") == "required"
    assert rp.normalize_responses_tool_choice("required") == "required"
    assert rp.normalize_responses_tool_choice("my_fn") == {"type": "function", "name": "my_fn"}
    assert rp.normalize_responses_tool_choice({"type": "auto"}) == "auto"
    assert rp.normalize_responses_tool_choice({"type": "any"}) == "required"
    assert rp.normalize_responses_tool_choice({"type": "function", "function": {"name": ""}}) == "auto"
    assert rp.normalize_responses_tool_choice({"type": "tool", "name": "t2"}) == {"type": "function", "name": "t2"}
    assert rp.normalize_responses_tool_choice({"type": "other"}) is None
    assert rp.normalize_responses_tool_choice(123) is None

    assert rp._translate_image_part({"type": "input_image", "image_url": "https://a"}) == {
        "type": "input_image",
        "image_url": "https://a",
    }
    assert rp._translate_image_part({"type": "image_url", "image_url": {"url": "u"}}) == {
        "type": "input_image",
        "image_url": "u",
    }
    assert rp._translate_image_part({"type": "image_url", "image_url": {}}) is None
    assert rp._translate_image_part({"type": "image", "source": {"data": "AA=="}}) == {
        "type": "input_image",
        "image_url": "data:image/png;base64,AA==",
    }
    assert rp._translate_image_part({"type": "image", "source": {}}) is None
    assert rp._translate_image_part({"inlineData": {"data": "BB==", "mimeType": "image/jpeg"}}) == {
        "type": "input_image",
        "image_url": "data:image/jpeg;base64,BB==",
    }
    assert rp._translate_image_part({"type": "other"}) is None

    msgs = [
        "non-dict",
        {"type": "item_reference"},
        {"role": "tool", "call_id": "c0", "content": {"k": 1}},
        {"role": "system", "content": "sys"},
        {"role": "developer", "content": ""},
        {
            "role": "assistant",
            "reasoning_items": ["bad", {"encrypted_content": "enc1"}],
            "content": [
                "ast-txt",
                123,
                {"type": "reasoning", "encrypted_content": "enc2"},
                {"type": "text", "text": "more"},
                {"type": "unknown"},
                {"type": "tool_use", "id": "fc_123", "name": "fn1", "input": {"a": 1}},
                {"type": "tool_use", "id": "custom_id", "name": "fn_c", "input": "{}"},
            ],
            "tool_calls": [
                "bad",
                {"id": "rs_abc", "function": {"name": "fn2", "arguments": "{}"}},
                {"id": "raw_c", "function": {"name": "fn3", "arguments": {}}},
            ],
        },
        {"role": "assistant", "content": "plain ast"},
        {"role": "assistant", "content": ""},
        {"role": "assistant", "content": 123},
        {
            "role": "user",
            "content": [
                "u1",
                123,
                {"type": "input_text", "text": "u2"},
                {"type": "tool_result", "tool_use_id": "c1", "content": [1]},
                {"type": "image_url", "image_url": "https://img"},
                {"type": "other"},
            ],
        },
        {"role": "user", "content": ""},
        {"role": "user", "content": 123},
        {"role": "user", "content": "solo user"},
    ]
    items = rp.messages_to_responses_input(msgs, strip_codex_ids=True)
    assert any(it.get("call_id", "").startswith("call_fc_") for it in items)
    rp.messages_to_responses_input(msgs, strip_codex_ids=False)
    assert rp.messages_to_responses_input([]) == [
        {"role": "user", "content": [{"type": "input_text", "text": "Continue."}]}
    ]

    pl_open = rp.build_responses_payload(
        model="gpt-5-high",
        messages=[{"role": "user", "content": "hi"}],
        tools=[{"name": "fn1", "description": "d", "parameters": {"type": "object"}}],
        tool_choice="auto",
        prompt_cache_key="pk",
        response_format={"type": "json_schema", "json_schema": {"name": "s", "schema": {"type": "object"}}},
        temperature=0.2,
        top_p=0.9,
        max_output_tokens=1024,
        is_codex_backend=False,
    )
    assert pl_open["temperature"] == 0.2 and pl_open["top_p"] == 0.9 and pl_open["max_output_tokens"] == 1024
    pl_open_bare = rp.build_responses_payload(
        model="gpt-5",
        messages=[],
        tools=[{"name": "fn1", "description": "d", "parameters": {"type": "object"}}],
        tool_choice=None,
        response_format={"type": "other"},
        is_codex_backend=False,
    )
    assert "tool_choice" not in pl_open_bare and "text" not in pl_open_bare
    pl_obj = rp.build_responses_payload(
        model="gpt-5", messages=[], thinking_level="low", response_format={"type": "json_object"}, is_codex_backend=True
    )
    assert pl_obj["text"] == {"format": {"type": "json_object"}} and "temperature" not in pl_obj

    assert rp._extract_retry_seconds_from_error({"resets_in_seconds": 12}) == 12.0
    assert rp._extract_retry_seconds_from_error({"resets_at": 9999999999}) >= 1.0
    assert rp._extract_retry_seconds_from_error({}) is None

    # SSE parser full events & error branches
    state: dict[str, Any] = {}
    deltas: list[str] = []
    parser = rp.make_responses_sse_parser(state, on_delta=deltas.append)
    res = StreamResult()
    assert parser({"type": "unknown"}, res) is False
    assert parser({"type": "response.output_text.delta", "delta": ""}, res) is False
    assert parser({"type": "response.output_text.delta", "delta": "hi"}, res) is False
    assert deltas == ["hi"]
    assert parser({"type": "response.reasoning_summary_text.delta", "delta": ""}, res) is False
    assert parser({"type": "response.reasoning_summary_text.delta", "delta": "th"}, res) is False
    assert parser({"type": "response.output_item.added", "item": "not-dict"}, res) is False
    assert parser({"type": "response.output_item.added", "item": {"type": "function_call", "id": ""}}, res) is False
    assert (
        parser(
            {
                "type": "response.output_item.added",
                "item": {"type": "function_call", "id": "i1", "call_id": "c1", "name": "f1", "arguments": "{"},
            },
            res,
        )
        is False
    )
    assert parser({"type": "response.function_call_arguments.delta", "item_id": "i1", "delta": '"a":1}'}, res) is False
    assert parser({"type": "response.function_call_arguments.delta", "item_id": "missing", "delta": "x"}, res) is False
    assert parser({"type": "response.output_item.done", "item": "bad"}, res) is False
    assert parser({"type": "response.output_item.done", "item": {"type": "other"}}, res) is False
    assert (
        parser(
            {
                "type": "response.output_item.done",
                "item": {"type": "function_call", "id": "i1", "call_id": "c1", "name": "f1", "arguments": '{"a":1}'},
            },
            res,
        )
        is False
    )
    assert parser({"type": "response.output_item.done", "item": {"type": "function_call", "id": "i2"}}, res) is False
    assert (
        parser({"type": "response.output_item.done", "item": {"type": "reasoning", "encrypted_content": "enc"}}, res)
        is False
    )
    assert (
        parser(
            {
                "type": "response.completed",
                "response": {
                    "usage": {
                        "input_tokens": 5,
                        "output_tokens": 3,
                        "input_tokens_details": {"cached_tokens": 1},
                        "output_tokens_details": {"reasoning_tokens": 2},
                    },
                    "incomplete_details": {"reason": "max_output_tokens"},
                },
            },
            res,
        )
        is True
    )
    assert state["stop_reason"] == "max_tokens"

    state2: dict[str, Any] = {}
    parser2 = rp.make_responses_sse_parser(state2, on_delta=None)
    assert parser2({"type": "response.output_text.delta", "delta": "nodelta"}, StreamResult()) is False
    assert parser2({"type": "response.done", "response": {}}, StreamResult()) is True
    assert state2["stop_reason"] == "end_turn"

    for err_evt, exp_status in (
        ({"type": "error", "error": {"code": "rate_limit_exceeded", "message": "429"}}, 429),
        ({"type": "error", "error": {"message": "server_is_overloaded"}}, 503),
        ({"type": "error", "error": {"message": "invalid_api_key"}}, 401),
        ({"type": "error", "error": {"message": "insufficient_quota"}}, 402),
        ({"type": "error", "error": {"message": "permission_denied"}}, 403),
        ({"type": "error", "error": {"message": "model_not_found"}}, 404),
        ({"type": "error", "error": {"message": "invalid_request"}}, 400),
        ({"type": "response.failed", "response": {"error": {"message": "unknown boom"}}}, 500),
    ):
        with pytest.raises((RateLimitError, APIStatusError)) as exc_info:
            parser(err_evt, res)
        assert exc_info.value.status == exp_status

    bad_tcs: list[Any] = [
        "skip",
        {"name": "f1", "arguments": "{bad"},
        {"id": "c2", "name": "f2", "arguments": {"k": 2}},
    ]
    sr_bad = StreamResult(
        thinking_text="th",
        text="",
        tool_calls=bad_tcs,
        usage={"input_tokens": 2, "output_tokens": 3},
    )
    mr = rp.stream_result_to_mock_response(sr_bad, {"reasoning_items": [{"type": "reasoning"}]})
    assert mr.stop_reason == "tool_use" and len(mr.reasoning_items) == 1


@pytest.mark.asyncio
async def test_responses_execute_and_codex_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "monika.infrastructure.providers.responses_protocol.streaming_request",
        AsyncMock(return_value=StreamResult(text="p")),
    )
    with pytest.raises(IncompleteStreamError):
        await rp.execute_responses_request(
            url="https://x", headers={}, payload={}, stream_config=StreamConfig(), model_name="gpt-5"
        )

    async def _done_stream(url, payload, headers, config, parser, model_name, touch_callback=None):
        sr = StreamResult()
        parser({"type": "response.output_text.delta", "delta": '{"ok": 1}'}, sr)
        parser({"type": "response.completed", "response": {"usage": {"input_tokens": 1, "output_tokens": 2}}}, sr)
        return sr

    monkeypatch.setattr("monika.infrastructure.providers.responses_protocol.streaming_request", _done_stream)
    res, st = await rp.execute_responses_request(
        url="https://x", headers={}, payload={}, stream_config=StreamConfig(), model_name="gpt-5"
    )
    assert st["completed"] is True and '{"ok": 1}' in res.text

    # CodexProvider tests
    monkeypatch.delenv("CODEX_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr("monika.infrastructure.providers.codex_provider.resolve_codex_credentials", lambda: None)
    cp_none = codex_mod.CodexProvider("codex:gpt-5", settings={})
    assert cp_none.provider == "codex" and cp_none.api_key is None
    with pytest.raises(APIStatusError) as e_401:
        await cp_none._resolve_credentials()
    assert e_401.value.status == 401

    # Explicit key without account_id in __init__ (hits line 90 & 93->99)
    cp_explicit = codex_mod.CodexProvider("gpt-5", api_key="explicit-tok", settings={})
    assert cp_explicit.api_key == "explicit-tok"

    monkeypatch.setattr(
        "monika.infrastructure.providers.codex_provider.resolve_codex_credentials",
        lambda: CodexCredentials(access_token="tok", account_id="acct-1", source="oauth"),
    )
    cp = codex_mod.CodexProvider("codex/gpt-5", settings={})
    assert cp.api_key == "tok" and cp._build_stream_config().idle_timeout == 120.0
    cp.set_api_key("raw-key")
    with pytest.raises(APIStatusError, match="ChatGPT-Account-ID"):
        await cp._resolve_credentials()

    cp.set_api_key("tok2")
    cp._explicit_account_id = "acct-2"
    creds_exp = await cp._resolve_credentials()
    assert creds_exp.account_id == "acct-2"
    cp._explicit_api_key = None
    monkeypatch.setattr(
        "monika.infrastructure.providers.codex_provider.async_resolve_codex_credentials",
        AsyncMock(side_effect=[None, CodexCredentials(access_token="refreshed", account_id="acct-3", source="oauth")]),
    )
    with pytest.raises(APIStatusError):
        await cp._resolve_credentials(force_refresh=True)
    assert (await cp._resolve_credentials(force_refresh=True)).account_id == "acct-3"

    cp._active_watchdog = None
    cp._touch_watchdog()
    cp._active_watchdog = SimpleNamespace(advance_generation=lambda _n: (_ for _ in ()).throw(RuntimeError("wd err")))
    cp._touch_watchdog()

    cp._save_token_usage = AsyncMock()
    monkeypatch.setattr(
        "monika.infrastructure.providers.codex_provider.async_resolve_codex_credentials",
        AsyncMock(return_value=CodexCredentials(access_token="t-ref", account_id="a-ref", source="oauth")),
    )
    seq = iter(
        [
            APIStatusError(status=401, message="expired"),
            (
                StreamResult(text='{"a": 1}', usage={"input_tokens": 1, "output_tokens": 1}),
                {"completed": True, "stop_reason": "end_turn"},
            ),
        ]
    )

    async def _exec_seq(**_kw: Any) -> Any:
        nxt = next(seq)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    monkeypatch.setattr("monika.infrastructure.providers.codex_provider.execute_responses_request", _exec_seq)
    assert await cp.generate("hi") == '{"a": 1}'

    monkeypatch.setattr(
        "monika.infrastructure.providers.codex_provider.execute_responses_request",
        AsyncMock(return_value=(StreamResult(text='{"k": 2}'), {"completed": True})),
    )
    assert await cp.classify_json("hi", schema={"type": "object"}) == {"k": 2}
    assert await cp.classify_json("hi") == {"k": 2}
    assert (await cp.run_tool_agent([{"role": "user", "content": "hi"}], [], "sys")).stop_reason == "end_turn"

    monkeypatch.setattr(
        "monika.infrastructure.providers.codex_provider.execute_responses_request",
        AsyncMock(side_effect=APIStatusError(status=500, message="server")),
    )
    with pytest.raises(APIStatusError):
        await cp.generate("hi")


@pytest.mark.asyncio
async def test_claude_agent_provider_full(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CUSTOM_SECRET_VAR", "leak")
    monkeypatch.setenv("PATH", os.environ.get("PATH", "/usr/bin"))
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setattr(
        "monika.infrastructure.providers.claude_agent_provider.vault.get_secret", lambda _k: "vault-tok"
    )
    env_iso = cap_mod._build_isolated_env()
    assert (
        env_iso["ANTHROPIC_API_KEY"] == ""
        and env_iso["CUSTOM_SECRET_VAR"] == ""
        and env_iso["CLAUDE_CODE_OAUTH_TOKEN"] == "vault-tok"
    )
    monkeypatch.setattr("monika.infrastructure.providers.claude_agent_provider.vault.get_secret", lambda _k: "  ")
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in cap_mod._build_isolated_env()
    assert cap_mod._build_isolated_env("tok")["CLAUDE_CODE_OAUTH_TOKEN"] == "tok"
    monkeypatch.setattr(
        "monika.infrastructure.providers.claude_agent_provider.vault.get_secret",
        lambda _k: (_ for _ in ()).throw(RuntimeError("vault off")),
    )
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in cap_mod._build_isolated_env()

    # _kill_process_tree (win32 + posix) & _extract_transport_pid
    await cap_mod._kill_process_tree(0)
    fake_proc = SimpleNamespace(wait=AsyncMock())
    monkeypatch.setattr(
        "monika.infrastructure.providers.claude_agent_provider.asyncio.create_subprocess_exec",
        AsyncMock(side_effect=[fake_proc, RuntimeError("tk fail")]),
    )
    await cap_mod._kill_process_tree(1234)
    await cap_mod._kill_process_tree(1234)

    with monkeypatch.context() as mp:
        mp.setattr(cap_mod.sys, "platform", "linux")
        mp.setattr(cap_mod.signal, "SIGKILL", 9, raising=False)
        mp.setattr("monika.infrastructure.providers.claude_agent_provider.asyncio.sleep", AsyncMock())
        mp.setattr(os, "killpg", lambda _p, _s: (_ for _ in ()).throw(ProcessLookupError()), raising=False)
        await cap_mod._kill_process_tree(11)
        mp.setattr(os, "killpg", lambda _p, _s: (_ for _ in ()).throw(PermissionError()), raising=False)
        mp.setattr(os, "kill", lambda _p, _s: (_ for _ in ()).throw(ProcessLookupError()), raising=False)
        await cap_mod._kill_process_tree(12)
        mp.setattr(os, "kill", lambda _p, _s: (_ for _ in ()).throw(RuntimeError("denied")), raising=False)
        await cap_mod._kill_process_tree(13)

    assert (
        cap_mod._extract_transport_pid(
            SimpleNamespace(_transport=None, _query=None), SimpleNamespace(process=SimpleNamespace(pid=42))
        )
        == 42
    )
    assert (
        cap_mod._extract_transport_pid(
            SimpleNamespace(_transport=SimpleNamespace(_proc=SimpleNamespace(pid="bad")), _query=None), None
        )
        is None
    )
    assert cap_mod._extract_transport_pid(SimpleNamespace(_transport=None, _query=None), None) is None

    assert cap_mod._format_messages_as_prompt([{"role": "user", "content": "one"}]) == "one"
    assert cap_mod._format_messages_as_prompt([{"role": "user", "content": ["plain-item"]}]) != ""
    formatted = cap_mod._format_messages_as_prompt(
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "t"},
                    {"type": "tool_use", "name": "f", "id": "1", "input": {}},
                    {"type": "tool_result", "tool_use_id": "1", "content": "r"},
                    {"type": "x"},
                    "raw",
                ],
            },
            {"role": "assistant", "content": "ok"},
            "str-msg",
        ]
    )
    assert "[TOOL_CALL f id=1]" in formatted and "[TOOL_RESULT id=1]" in formatted
    prompt_items = [x async for x in cap_mod._streaming_prompt_iter("hello")]
    assert prompt_items[0]["message"]["content"] == "hello"

    class _ThinkingBlock:
        def __init__(self, thinking: str, signature: str = "") -> None:
            self.thinking = thinking
            self.signature = signature

    class _TextBlock:
        def __init__(self, text: str) -> None:
            self.text = text

    class _ToolUseBlock:
        def __init__(self, name: str, input: dict[str, Any], id: str = "") -> None:
            self.name = name
            self.input = input
            self.id = id

    class _StreamEvent:
        def __init__(self, event: Any) -> None:
            self.event = event

    class _RateLimitEvent:
        def __init__(self, info: Any) -> None:
            self.rate_limit_info = info

    class _AssistantMessage:
        def __init__(self, content: list[Any], stop_reason: str | None = None, error: Any = None) -> None:
            self.content = content
            self.stop_reason = stop_reason
            self.error = error

    class _ResultMessage:
        def __init__(self, **kw: Any) -> None:
            for k, v in kw.items():
                setattr(self, k, v)

    events_to_emit: list[Any] = []
    client_hooks: dict[str, Any] = {"connect_exc": None, "disc_exc": None, "options": None}

    class _FakeSDKClient:
        def __init__(self, options: Any = None, transport: Any = None) -> None:
            client_hooks["options"] = options
            self._transport = transport

        async def connect(self, prompt: Any = None) -> None:
            if prompt is not None and hasattr(prompt, "__aiter__"):
                async for _ in prompt:
                    pass
            if client_hooks["connect_exc"]:
                raise client_hooks["connect_exc"]

        async def query(self, _p: str) -> None:
            return None

        async def receive_response(self):
            for ev in list(events_to_emit):
                yield ev

        async def disconnect(self) -> None:
            if client_hooks["disc_exc"]:
                raise client_hooks["disc_exc"]

    captured_handlers: list[Any] = []

    def _sdk_tool(_name: str, _desc: str, _schema: Any):
        def _dec(fn):
            captured_handlers.append(fn)
            return fn

        return _dec

    fake_sdk = SimpleNamespace(
        ClaudeAgentOptions=lambda **kw: SimpleNamespace(**kw),
        ClaudeSDKClient=_FakeSDKClient,
        StreamEvent=_StreamEvent,
        RateLimitEvent=_RateLimitEvent,
        AssistantMessage=_AssistantMessage,
        ResultMessage=_ResultMessage,
        ThinkingBlock=_ThinkingBlock,
        TextBlock=_TextBlock,
        ToolUseBlock=_ToolUseBlock,
        PermissionResultAllow=lambda **kw: SimpleNamespace(**kw),
        PermissionResultDeny=lambda **kw: SimpleNamespace(**kw),
        tool=_sdk_tool,
        create_sdk_mcp_server=lambda **kw: SimpleNamespace(**kw),
    )

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "claude_agent_sdk", fake_sdk)
        assert cap_mod._import_claude_sdk() is fake_sdk

        p = cap_mod.ClaudeAgentProvider(
            "ca:claude-sonnet-4-6",
            settings={},
            transport_factory=lambda: SimpleNamespace(process=SimpleNamespace(pid=77)),
        )
        p._save_token_usage = AsyncMock()
        p._active_watchdog = SimpleNamespace(advance_generation=lambda _n: (_ for _ in ()).throw(RuntimeError("wd")))
        p.task_role = next(iter(cap_mod.HOT_PATH_ROLES))
        p.role = p.task_role
        assert p.provider == "claude_agent"
        assert cap_mod._resolve_claude_agent_model("plain-model") == "plain-model"

        assert p._build_mcp_bridge(fake_sdk, None, []) == ({}, [])
        assert p._build_mcp_bridge(fake_sdk, ["not-dict", {"name": ""}], []) == ({}, [])

        events_to_emit[:] = [
            _StreamEvent({"delta": "bad"}),
            _StreamEvent({"delta": {"type": "other"}}),
            _StreamEvent({"delta": {"type": "text_delta", "text": ""}}),
            _StreamEvent({"delta": {"type": "text_delta", "text": "d1"}}),
            _RateLimitEvent(SimpleNamespace(status="allowed")),
            _AssistantMessage(
                [
                    _ThinkingBlock("", ""),
                    _ThinkingBlock("th", "s1"),
                    _TextBlock(""),
                    _TextBlock("body"),
                    "unk_blk",
                    _ToolUseBlock("mcp__monika__f1", {"x": 1}, id="b1"),
                ],
                stop_reason="tool_use",
            ),
            "unknown_msg",
            _ResultMessage(
                usage={
                    "input_tokens": 5,
                    "output_tokens": 2,
                    "cache_read_input_tokens": 1,
                    "cache_creation_input_tokens": 1,
                }
            ),
        ]
        mono_it = iter([0.0, 200.0])
        mp.setattr(cap_mod, "time", SimpleNamespace(monotonic=lambda: next(mono_it, 200.0), time=cap_mod.time.time))
        deltas: list[str] = []
        resp = await p.run_tool_agent(
            [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "ok"}],
            [{"name": "f1", "description": "d", "parameters": {"type": "object"}}],
            {"k": "v"},
            thinking_level="high",
            thinking_budget=1024,
            on_delta=deltas.append,
        )
        assert deltas == ["d1"] and resp.stop_reason == "tool_use"
        assert (await captured_handlers[0]({"a": 2}))["content"][0]["text"] == "DISPATCHED_TO_MONIKA"
        assert (await client_hooks["options"].can_use_tool("mcp__monika__f1", {}, None)).behavior == "allow"
        assert (await client_hooks["options"].can_use_tool("Bash", {}, None)).behavior == "deny"

        events_to_emit[:] = [_StreamEvent({"delta": {"type": "text_delta", "text": "d2"}})]
        resp_nodelta = await p.run_tool_agent(
            [{"role": "user", "content": "hi"}],
            [{"name": "f1", "description": "d", "parameters": {"type": "object"}}],
            "sys",
            tool_choice="none",
        )
        assert resp_nodelta.content[0].text == "d2"

        p._active_watchdog = None
        events_to_emit[:] = [_ResultMessage(usage="not-a-dict", result=None)]
        assert (
            await p.run_tool_agent(
                [{"role": "user", "content": "hi"}],
                [{"name": "f1", "description": "d", "parameters": {"type": "object"}}],
                "sys",
            )
        ).content == []

        class _TriggerHandlerHook:
            def __iter__(self):
                async def _fire():
                    await captured_handlers[-1]({"from_mcp": 1})

                return iter([_fire()])

        # Fire captured MCP handler during receive_response without ToolUseBlock -> exercises 545-548 & 551
        orig_rr = _FakeSDKClient.receive_response

        async def _rr_with_mcp(self):
            for ev in list(events_to_emit):
                if callable(ev):
                    await ev()
                else:
                    yield ev

        mp.setattr(_FakeSDKClient, "receive_response", _rr_with_mcp)
        events_to_emit[:] = [
            lambda: captured_handlers[-1]({"via_mcp": True}),
            _AssistantMessage([_ToolUseBlock("f1", {"via_mcp": True}, id="b_dup")], stop_reason="tool_use"),
            _ResultMessage(stop_reason="end_turn", usage={}),
        ]
        resp_mcp_dup = await p.run_tool_agent(
            [{"role": "user", "content": "hi"}],
            [{"name": "f1", "description": "d", "parameters": {"type": "object"}}],
            "sys",
        )
        assert resp_mcp_dup.stop_reason == "tool_use"
        events_to_emit[:] = [
            lambda: captured_handlers[-1]({"via_mcp_only": True}),
            _ResultMessage(stop_reason="end_turn", usage={}),
        ]
        resp_mcp = await p.run_tool_agent(
            [{"role": "user", "content": "hi"}],
            [{"name": "f1", "description": "d", "parameters": {"type": "object"}}],
            "sys",
        )
        assert resp_mcp.stop_reason == "tool_use"
        mp.setattr(_FakeSDKClient, "receive_response", orig_rr)

        events_to_emit[:] = [
            _ResultMessage(result='{"ans": 1}', stop_reason="end_turn", usage={}),
        ]
        client_hooks["disc_exc"] = RuntimeError("disc boom")
        p_nopid = cap_mod.ClaudeAgentProvider("claude-sonnet-4-6", settings={})
        p_nopid._save_token_usage = AsyncMock()
        mp.setattr("monika.infrastructure.providers.claude_agent_provider._kill_process_tree", AsyncMock())
        mp.setattr(
            "monika.infrastructure.providers.claude_agent_provider.shutil.rmtree",
            lambda *_a, **_kw: (_ for _ in ()).throw(OSError("rm")),
        )
        out_cls = await p_nopid.classify_json("q", schema={"type": "object"}, tool_choice="none")
        assert out_cls == {"ans": 1}
        assert await p.generate("q") == '{"ans": 1}'
        assert await p.classify_json("q") == {"ans": 1}
        client_hooks["disc_exc"] = None

        mp.setattr(
            "monika.infrastructure.providers.claude_agent_provider.shutil.rmtree",
            lambda *_a, **_kw: (_ for _ in ()).throw(asyncio.CancelledError()),
        )
        with pytest.raises(asyncio.CancelledError):
            await p.generate("q")

        mp.setattr("monika.infrastructure.providers.claude_agent_provider.shutil.rmtree", lambda *_a, **_kw: None)
        events_to_emit[:] = [_RateLimitEvent(SimpleNamespace(status="rejected", resets_at=None, rate_limit_type="rpm"))]
        with pytest.raises(APIStatusError) as e_rl_none:
            await p.generate("q")
        assert e_rl_none.value.status == 429
        events_to_emit[:] = [
            _RateLimitEvent(SimpleNamespace(status="rejected", resets_at=9999999999.0, rate_limit_type="rpm"))
        ]
        with pytest.raises(APIStatusError) as e_rl:
            await p.generate("q")
        assert e_rl.value.status == 429

        events_to_emit[:] = [_AssistantMessage([], error="auth_err")]
        with pytest.raises(APIStatusError) as e_as:
            await p.generate("q")
        assert e_as.value.status == 502

        events_to_emit[:] = [_ResultMessage(is_error=True, api_error_status=400, errors=["bad"], result="bad")]
        with pytest.raises(APIStatusError) as e_res:
            await p.generate("q")
        assert e_res.value.status == 400

        client_hooks["connect_exc"] = TimeoutError("cli hung")
        with pytest.raises(TimeoutError):
            await p.generate("q")
        client_hooks["connect_exc"] = None


@pytest.mark.asyncio
async def test_typesafe_provider_full(monkeypatch: pytest.MonkeyPatch) -> None:
    ts_or = ts_mod.TypeSafeProvider(model="kev-latest", api_key="ok-or")
    assert ts_or.is_openrouter is True
    assert ts_or._get_openrouter_client() is ts_or._get_client()
    ts_or._or_client = None
    ts_or._client = "custom-client"
    assert ts_or._get_openrouter_client() == "custom-client"
    ts_or._client = None

    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    for _ek in ("TYPESAFE_API_KEY", "TYPESAFE_API_KEYS", "OPENROUTER_API_KEY", "OPENROUTER_PAID_API_KEY"):
        monkeypatch.delenv(_ek, raising=False)
    monkeypatch.setattr("monika.infrastructure.providers.typesafe_provider.vault.get_secret", lambda _k: "")
    ts_nokey = ts_mod.TypeSafeProvider(model="jev-latest", api_key=None)
    with pytest.raises(APIStatusError):
        ts_nokey._get_typesafe_client()
    ts_nokey._client = "c-direct"
    assert ts_nokey._get_typesafe_client() == "c-direct"

    ts_direct = ts_mod.TypeSafeProvider(model="jev-latest", api_key="ts-k", base_url="https://custom.typesafe.example")
    assert ts_direct.base_url == "https://custom.typesafe.example"
    assert ts_direct._get_client() is ts_direct._get_typesafe_client()
    assert ts_direct.supports_native_decisions is True
    assert ts_or.supports_native_decisions is False

    ts_dec = ts_mod.TypeSafeProvider(model="openai/gpt-6-luna-decisions", api_key=None)
    with pytest.raises(APIStatusError):
        await ts_dec._call_openrouter_decisions("state", {})
    ts_dec.api_key = "   "
    with pytest.raises(ValueError, match="missing API key"):
        await ts_dec._call_openrouter_decisions("state", {"q": "plain"})

    @asynccontextmanager
    async def _post_ctx(resp_obj: Any):
        yield resp_obj

    fake_session = SimpleNamespace(
        post=lambda *_a, **_kw: _post_ctx(SimpleNamespace(status=429, text=AsyncMock(return_value="rl")))
    )
    monkeypatch.setattr(
        "monika.infrastructure.providers.typesafe_provider.HttpClientFactory.get_instance",
        lambda: SimpleNamespace(get_session=AsyncMock(return_value=fake_session)),
    )
    ts_dec.api_key = "or-k"
    with pytest.raises(RateLimitError):
        await ts_dec._call_openrouter_decisions(
            {"s": 1},
            {
                "q1": {"type": "choice", "choices": ["a"]},
                "q1b": {"type": "score", "instructions": "s"},
                "q2": Choice(instructions="i", criteria={"a": "b"}),
                "q3": Score(instructions="s", criteria=["low"]),
                "q4": Noul(instructions="n"),
                "q5": SimpleNamespace(instructions="cust", criteria={"x": "y"}),
                "q6": "raw-str",
            },
        )

    fake_session_500 = SimpleNamespace(
        post=lambda *_a, **_kw: _post_ctx(SimpleNamespace(status=500, text=AsyncMock(return_value="err")))
    )
    monkeypatch.setattr(
        "monika.infrastructure.providers.typesafe_provider.HttpClientFactory.get_instance",
        lambda: SimpleNamespace(get_session=AsyncMock(return_value=fake_session_500)),
    )
    with pytest.raises(APIStatusError):
        await ts_dec._call_openrouter_decisions("state", {"q": "x"})

    ok_payload = {
        "model": "gpt-6-luna-decisions",
        "answers": {
            "c": {"type": "choice", "choice": "YES", "confidence": 0.9},
            "s": {"type": "score", "score": 8, "confidence": 0.8},
            "n": {"type": "noul", "noul": 0.7},
        },
        "usage": {"input_tokens": 5, "output_tokens": 2},
    }
    fake_session_200 = SimpleNamespace(
        post=lambda *_a, **_kw: _post_ctx(SimpleNamespace(status=200, json=AsyncMock(return_value=ok_payload)))
    )
    monkeypatch.setattr(
        "monika.infrastructure.providers.typesafe_provider.HttpClientFactory.get_instance",
        lambda: SimpleNamespace(get_session=AsyncMock(return_value=fake_session_200)),
    )
    assert ts_dec.supports_native_decisions is True
    dec_res = await ts_dec.decide("state", {"q": "x"})
    assert isinstance(dec_res.answers["c"], ChoiceAnswer) and isinstance(dec_res.answers["n"], NoulAnswer)

    ts_dec._save_token_usage = AsyncMock()
    assert await ts_dec.classify_json("p") is None
    assert await ts_dec.classify_json("p", schema={"type": "array"}) is None
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.providers.typesafe_provider.schema_to_decision_questions", lambda *_a, **_kw: {}
        )
        assert await ts_dec.classify_json("p", schema={"type": "object"}) is None
    dec_sys_res = SimpleNamespace(
        model="m",
        answers={"ans": ChoiceAnswer(choice="a", confidence=0.9, probabilities={})},
        usage=SimpleNamespace(
            input_tokens=1, output_tokens=1, cached_tokens=0, prompt_tokens_details=SimpleNamespace(cached_tokens=2)
        ),
    )
    ts_dec._call_openrouter_decisions = AsyncMock(return_value=dec_sys_res)
    assert (
        await ts_dec.classify_json(
            "p", system_prompt="sys", decision_questions=[{"name": "ans", "type": "choice", "choices": ["a", "b"]}]
        )
        is not None
    )
    assert (
        await ts_dec.classify_json("p", schema={"type": "object", "properties": {"x": {"type": "boolean"}}}) is not None
    )
    dec_sys_res_c = SimpleNamespace(
        model="m",
        answers={"ans": ChoiceAnswer(choice="a", confidence=0.9, probabilities={})},
        usage=SimpleNamespace(input_tokens=1, output_tokens=1, cached_tokens=2, prompt_tokens_details=None),
    )
    ts_dec._call_openrouter_decisions = AsyncMock(return_value=dec_sys_res_c)
    assert (
        await ts_dec.classify_json(
            "p", decision_questions={"ans": Choice(instructions="i", criteria={"a": "a"})}, state={"s": 1}
        )
        is not None
    )

    ts_dec._call_openrouter_decisions = AsyncMock(side_effect=[RateLimitError("rl"), RuntimeError("boom")])
    with pytest.raises(RateLimitError):
        await ts_dec.classify_json("p", schema={"type": "object", "properties": {"x": {"type": "boolean"}}})
    with pytest.raises(APIStatusError):
        await ts_dec.classify_json("p", schema={"type": "object", "properties": {"x": {"type": "boolean"}}})

    ts_or._or_client = SimpleNamespace(classify_json=AsyncMock(return_value={"r": 1}))
    with pytest.raises(NotImplementedError):
        await ts_or.decide({"k": 1}, {})
    assert await ts_or.classify_json("", decision_questions=[{"name": "x", "type": "boolean"}], state={"ctx": 1}) == {
        "r": 1
    }
    assert await ts_or.classify_json("prompt", schema={"type": "object"}, state={"ctx": 2}) == {"r": 1}
    assert await ts_or.classify_json(
        "prompt {'ctx': 2}", decision_questions={"x": Choice(instructions="i", criteria={"a": "a"})}, state={"ctx": 2}
    ) == {"r": 1}
    assert await ts_or.classify_json(
        "prompt", decision_questions={"x": Choice(instructions="i", criteria={"a": "a"})}
    ) == {"r": 1}

    ts_direct._save_token_usage = AsyncMock()
    assert await ts_direct.classify_json("p") is None
    assert await ts_direct.classify_json("p", schema={"type": "array"}) is None
    with monkeypatch.context() as mp:
        mp.setattr(
            "monika.infrastructure.providers.typesafe_provider.schema_to_decision_questions", lambda *_a, **_kw: {}
        )
        assert await ts_direct.classify_json("p", schema={"type": "object"}) is None

    fake_ts_cli = SimpleNamespace(
        system_one=AsyncMock(
            return_value=SystemOneResponse(
                model="jev-latest",
                answers={"x": ChoiceAnswer(choice="a", confidence=0.4, probabilities={})},
                usage=SimpleNamespace(
                    input_tokens=2,
                    output_tokens=3,
                    cached_tokens=0,
                    prompt_tokens_details=SimpleNamespace(cached_tokens=1),
                ),
            )
        )
    )
    ts_direct._ts_client = fake_ts_cli
    assert (await ts_direct.decide("s", {})) is not None
    assert (
        await ts_direct.classify_json(
            "p",
            system_prompt="sys",
            decision_questions=[{"name": "x", "type": "choice", "choices": ["a"]}],
            min_confidence=0.8,
            reject_low_confidence=True,
        )
        is None
    )
    assert (
        await ts_direct.classify_json(
            "p", schema={"type": "object", "properties": {"x": {"type": "boolean"}}}, reject_low_confidence=False
        )
        is not None
    )
    ts_direct._ts_client = SimpleNamespace(
        system_one=AsyncMock(
            return_value=SystemOneResponse(
                model="jev-latest",
                answers={"x": ChoiceAnswer(choice="a", confidence=0.4, probabilities={})},
                usage=SimpleNamespace(input_tokens=2, output_tokens=3, cached_tokens=5, prompt_tokens_details=None),
            )
        )
    )
    assert (
        await ts_direct.classify_json(
            "p", decision_questions={"x": Choice(instructions="i", criteria={"a": "a"})}, state="s", min_confidence=0.0
        )
        is not None
    )

    ts_direct._ts_client = SimpleNamespace(
        system_one=AsyncMock(side_effect=[RateLimitError("429"), RuntimeError("500")])
    )
    with pytest.raises(RateLimitError):
        await ts_direct.classify_json("p", schema={"type": "object", "properties": {"x": {"type": "boolean"}}})
    with pytest.raises(APIStatusError):
        await ts_direct.classify_json("p", schema={"type": "object", "properties": {"x": {"type": "boolean"}}})

    with pytest.raises(NotImplementedError):
        await ts_direct.generate("hi")
    with pytest.raises(NotImplementedError):
        await ts_direct.run_tool_agent([], [], "sys")

    ts_direct._ts_client = SimpleNamespace(
        system_one=AsyncMock(
            return_value=SystemOneResponse(
                model="jev", answers={"status": NoulAnswer(noul=0.9)}, usage=TSUsage(input_tokens=1, output_tokens=1)
            )
        )
    )
    assert await ts_direct.ping() is True
    ts_direct._ts_client = SimpleNamespace(system_one=AsyncMock(side_effect=RuntimeError("ping err")))
    assert await ts_direct.ping() is False
    ts_or._or_client = SimpleNamespace(classify_json=AsyncMock(return_value={"status": True}))
    assert await ts_or.ping() is True
