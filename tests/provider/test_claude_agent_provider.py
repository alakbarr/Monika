# ==============================================================================
# File: tests/provider/test_claude_agent_provider.py
# ==============================================================================

"""Tests for ClaudeAgentProvider (Claude Pro/Max/Ultra via claude-agent-sdk)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from claude_agent_sdk import Transport

from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.providers.claude_agent_provider import (
    ClaudeAgentProvider,
    _build_isolated_env,
)
from monika.infrastructure.providers.provider_registry import ProviderRegistry


class _FakeClaudeTransport(Transport):
    """In-memory claude-agent-sdk Transport speaking the CLI NDJSON control protocol."""

    def __init__(self, script_fn: Any) -> None:
        self._script_fn = script_fn
        self._ready = False
        self._queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.written: list[dict[str, Any]] = []
        self.closed = False

    async def connect(self) -> None:
        self._ready = True

    async def write(self, data: str) -> None:
        for line in data.splitlines():
            line = line.strip()
            if not line:
                continue
            msg = json.loads(line)
            self.written.append(msg)
            if msg.get("type") == "control_request":
                await self._queue.put(
                    {
                        "type": "control_response",
                        "response": {
                            "subtype": "success",
                            "request_id": msg["request_id"],
                            "response": {},
                        },
                    }
                )
            elif msg.get("type") == "user":
                for out_msg in self._script_fn(msg):
                    await self._queue.put(out_msg)

    async def end_input(self) -> None:
        return None

    async def close(self) -> None:
        self.closed = True
        self._ready = False
        await self._queue.put(None)

    def is_ready(self) -> bool:
        return self._ready

    async def read_messages(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            item = await self._queue.get()
            if item is None:
                break
            yield item


def test_claude_agent_registered_in_provider_registry():
    assert ProviderRegistry.get("claude_agent") is not None
    assert ProviderRegistry.get("claude-agent") is not None
    assert ProviderRegistry.get("ca") is not None


def test_build_isolated_env_strips_api_keys_and_secrets():
    dirty_env = {
        "PATH": os.environ.get("PATH", ""),
        "ANTHROPIC_API_KEY": "sk-ant-api03-MUST-BE-STRIPPED",
        "OPENAI_API_KEY": "sk-proj-MUST-BE-STRIPPED",
        "OPENCODE_API_KEY": "oc_sk_MUST-BE-STRIPPED",
        "MT5_PASSWORD": "secret-mt5-password",
        "MONIKA_VAULT_KEY": "vault-master-key",
        "DATABASE_URL": "postgresql://user:pass@localhost/db",
        "TELEGRAM_BOT_TOKEN": "12345:secret",
        "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-sub-token",
    }
    with patch.dict(os.environ, dirty_env, clear=True):
        isolated = _build_isolated_env()
        assert not isolated.get("ANTHROPIC_API_KEY")
        assert not isolated.get("OPENAI_API_KEY")
        assert not isolated.get("OPENCODE_API_KEY")
        assert not isolated.get("MT5_PASSWORD")
        assert not isolated.get("MONIKA_VAULT_KEY")
        assert not isolated.get("DATABASE_URL")
        assert not isolated.get("TELEGRAM_BOT_TOKEN")
        assert isolated.get("CLAUDE_CODE_OAUTH_TOKEN") == "sk-ant-oat01-sub-token"


@pytest.mark.asyncio
async def test_claude_agent_sdk_transport_streaming_stop_reason_and_watchdog():
    def _script(_user_msg: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {
                "type": "stream_event",
                "uuid": "ev-1",
                "session_id": "s1",
                "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hello "}},
            },
            {
                "type": "stream_event",
                "uuid": "ev-2",
                "session_id": "s1",
                "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Monika"}},
            },
            {
                "type": "assistant",
                "session_id": "s1",
                "message": {
                    "role": "assistant",
                    "model": "claude-sonnet-4-6",
                    "stop_reason": "max_tokens",
                    "content": [{"type": "text", "text": "Hello Monika"}],
                },
            },
            {
                "type": "result",
                "subtype": "success",
                "duration_ms": 120,
                "duration_api_ms": 100,
                "is_error": False,
                "num_turns": 1,
                "session_id": "s1",
                "stop_reason": "max_tokens",
                "total_cost_usd": 0.42,
                "usage": {"input_tokens": 50, "output_tokens": 25},
                "result": "Hello Monika",
            },
        ]

    transport = _FakeClaudeTransport(_script)
    watchdog = MagicMock()
    deltas: list[str] = []

    provider = ClaudeAgentProvider(
        model="claude_agent/claude-sonnet-4-6",
        role="trading_decision",  # HOT_PATH_ROLES allowed per D4B
        transport=transport,
    )
    provider._active_watchdog = watchdog

    with patch.object(ClaudeAgentProvider, "_save_token_usage", new_callable=AsyncMock) as mock_save:
        resp_stream = await provider._run_sdk_turn(
            messages=[{"role": "user", "content": "Say hello"}],
            on_delta=deltas.append,
        )
        assert ClaudeAgentProvider._extract_text_from_response(resp_stream) == "Hello Monika"
        assert deltas == ["Hello ", "Monika"]
        assert watchdog.advance_generation.call_count >= 3
        assert transport.closed is True
        mock_save.assert_awaited_once()
        kw = mock_save.call_args.kwargs
        assert kw["is_paid"] is False
        assert kw["exact_cost"] == 0.0
        assert kw["cost_source"] == "claude_agent_sub"

    # Also verify direct _run_sdk_turn preserves stop_reason == "max_tokens"
    provider2 = ClaudeAgentProvider(model="ca/claude-opus-4-6", transport=_FakeClaudeTransport(_script))
    with patch.object(ClaudeAgentProvider, "_save_token_usage", new_callable=AsyncMock):
        resp = await provider2._run_sdk_turn(messages=[{"role": "user", "content": "hi"}])
        assert resp.stop_reason == "max_tokens"
        assert resp.is_paid is False


@pytest.mark.asyncio
async def test_claude_agent_rate_limit_event_raises_429_for_failover():
    def _rate_limit_script(_user_msg: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            {
                "type": "rate_limit_event",
                "uuid": "rl-1",
                "session_id": "s1",
                "rate_limit_info": {
                    "status": "rejected",
                    "resetsAt": int(time.time()) + 45,
                    "rateLimitType": "five_hour",
                },
            }
        ]

    provider = ClaudeAgentProvider(
        model="claude_agent/claude-sonnet-4-6",
        transport=_FakeClaudeTransport(_rate_limit_script),
    )
    with pytest.raises(APIStatusError) as exc_info:
        await provider.generate("hi")
    assert exc_info.value.status == 429
    assert exc_info.value.retry_after is not None and exc_info.value.retry_after >= 1.0


@pytest.mark.asyncio
async def test_claude_agent_subprocess_shim_isolation_and_timeout_pid_cleanup(tmp_path: Path):
    env_dump = tmp_path / "env_dump.json"
    hang_flag = tmp_path / "hang.flag"
    shim_py = tmp_path / "mock_claude.py"
    shim_py.write_text(
        f"""
import json, os, sys, time
from pathlib import Path
if "--version" in sys.argv:
    print("2.1.0 (Claude Code)")
    sys.exit(0)

with open({str(env_dump)!r}, "w", encoding="utf-8") as f:
    json.dump({{
        "has_anthropic_key": bool(os.environ.get("ANTHROPIC_API_KEY")),
        "has_mt5_pw": bool(os.environ.get("MT5_PASSWORD")),
        "oauth": os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"),
        "cwd": os.getcwd(),
    }}, f)

if Path({str(hang_flag)!r}).exists():
    time.sleep(60)
    sys.exit(0)

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    if msg.get("type") == "control_request":
        print(json.dumps({{
            "type": "control_response",
            "response": {{"subtype": "success", "request_id": msg["request_id"], "response": {{}}}},
        }}), flush=True)
    elif msg.get("type") == "user":
        print(json.dumps({{
            "type": "assistant",
            "session_id": "shim-1",
            "message": {{
                "role": "assistant",
                "model": "claude-sonnet-4-6",
                "stop_reason": "end_turn",
                "content": [{{"type": "text", "text": "SHIM_OK"}}],
            }},
        }}), flush=True)
        print(json.dumps({{
            "type": "result",
            "subtype": "success",
            "duration_ms": 10,
            "duration_api_ms": 10,
            "is_error": False,
            "num_turns": 1,
            "session_id": "shim-1",
            "stop_reason": "end_turn",
            "usage": {{"input_tokens": 5, "output_tokens": 2}},
            "result": "SHIM_OK",
        }}), flush=True)
        break
""",
        encoding="utf-8",
    )

    from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport

    dirty = {
        "ANTHROPIC_API_KEY": "sk-ant-MUST-NOT-LEAK",
        "MT5_PASSWORD": "mt5-secret-MUST-NOT-LEAK",
        "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-shim-token",
    }
    with (
        patch.dict(os.environ, dirty),
        patch.object(ClaudeAgentProvider, "_save_token_usage", new_callable=AsyncMock),
        patch.object(SubprocessCLITransport, "_build_command", return_value=[sys.executable, str(shim_py)]),
    ):
        provider = ClaudeAgentProvider(
            model="claude_agent/claude-sonnet-4-6",
            cli_path=sys.executable,
            settings={"llm": {"providers": {"claude_agent": {"timeout_seconds": 10.0}}}},
        )
        reply = await provider.generate("hello shim")
        assert reply == "SHIM_OK"

        dumped = json.loads(env_dump.read_text(encoding="utf-8"))
        assert dumped["has_anthropic_key"] is False
        assert dumped["has_mt5_pw"] is False
        assert dumped["oauth"] == "sk-ant-oat01-shim-token"
        assert "monika_claude_cwd_" in dumped["cwd"]

        # Verify bounded timeout kills hanging child process tree promptly without stalling
        hang_flag.write_text("1", encoding="utf-8")
        slow_provider = ClaudeAgentProvider(
            model="claude_agent/claude-sonnet-4-6",
            cli_path=sys.executable,
            settings={"llm": {"providers": {"claude_agent": {"timeout_seconds": 0.35}}}},
        )
        t0 = time.monotonic()
        with pytest.raises(TimeoutError):
            await slow_provider.generate("hang test")
        # 0.35s timeout + up to 5s SDK process terminate grace (vs 60s hang)
        assert (time.monotonic() - t0) < 8.0
