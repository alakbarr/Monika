# ==============================================================================
# File: infrastructure/providers/claude_agent_provider.py
# ==============================================================================

"""Claude Agent SDK Provider Client for Claude Pro / Max / Ultra subscriptions.

Runs via the official ``claude-agent-sdk`` with strict isolation:
- Strips ``ANTHROPIC_API_KEY`` and all Monika Vault/MT5/DB/broker secrets from
  the child process environment so Claude CLI authenticates exclusively via the
  user's Claude subscription OAuth session.
- Disables all built-in Claude CLI filesystem, shell, and web tools and locks
  ``setting_sources=[]``, ``cwd=<empty temp dir>``, ``strict_mcp_config=True``.
- Bridges Monika trading tools over an in-process SDK MCP server (``max_turns=1``)
  so Monika's ``AgentHarness`` and deterministic ``RiskGate`` retain 100% control.
- Allowed on all roles including ``HOT_PATH_ROLES`` with bounded timeouts,
  non-blocking latency warnings, and deterministic child PID-tree cleanup.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from typing import Any, AsyncIterator, Callable, Literal, Optional

from monika.core.analytics.pricing import cost_usd
from monika.core.security.credential_vault import vault
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.providers.base_provider import (
    BaseLLMClient,
    MockBlock,
    MockResponse,
    extract_and_parse_json,
    resolve_provider_runtime_config,
)
from monika.infrastructure.providers.circuit_breaker import HOT_PATH_ROLES

logger = logging.getLogger("TradingAgent.Providers.ClaudeAgent")

_SAFE_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "HOME",
    "USERPROFILE",
    "HOMEDRIVE",
    "HOMEPATH",
    "APPDATA",
    "LOCALAPPDATA",
    "TEMP",
    "TMP",
    "SYSTEMROOT",
    "SystemRoot",
    "COMSPEC",
    "PATHEXT",
    "LANG",
    "LC_ALL",
    "TERM",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "XDG_CACHE_HOME",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "SSL_CERT_FILE",
    "REQUESTS_CA_BUNDLE",
)

_DISALLOWED_BUILTIN_TOOLS: list[str] = [
    "Bash",
    "Read",
    "Edit",
    "Write",
    "MultiEdit",
    "Glob",
    "Grep",
    "WebFetch",
    "WebSearch",
    "TodoWrite",
    "NotebookEdit",
    "Task",
    "Agent",
    "Skill",
    "SlashCommand",
]

_HOT_PATH_WARN_LATENCY_MS = 15000

_EFFORT_MAP: dict[str, Literal["low", "medium", "high", "xhigh", "max"]] = {
    "low": "low",
    "medium": "medium",
    "high": "high",
    "xhigh": "xhigh",
    "max": "max",
}


def _import_claude_sdk() -> Any:
    import claude_agent_sdk

    return claude_agent_sdk


def _resolve_claude_agent_model(model: str) -> str:
    clean = str(model or "").strip()
    for prefix in ("claude_agent:", "claude_agent/", "claude-agent:", "claude-agent/", "ca:", "ca/"):
        if clean.lower().startswith(prefix):
            clean = clean[len(prefix) :]
            break
    return clean or "claude-sonnet-4-6"


def _build_isolated_env(oauth_token: Optional[str] = None) -> dict[str, str]:
    """Construct a minimal child environment that blanks API keys & Monika secrets.

    ``claude_agent_sdk`` merges ``{**os.environ, **options.env}``, so sensitive
    or non-allowlisted variables must be explicitly overridden to ``""`` rather
    than merely omitted.
    """
    env: dict[str, str] = {}
    for key in os.environ:
        if key not in _SAFE_ENV_ALLOWLIST:
            env[key] = ""
    for key in _SAFE_ENV_ALLOWLIST:
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    env["ANTHROPIC_API_KEY"] = ""
    token = (oauth_token or os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") or "").strip()
    if not token:
        try:
            vtok = vault.get_secret("CLAUDE_CODE_OAUTH_TOKEN")
            if isinstance(vtok, str) and vtok.strip():
                token = vtok.strip()
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
    if token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token
    return env


async def _kill_process_tree(pid: int) -> None:
    """Deterministically terminate a child process and its descendants."""
    if pid <= 0:
        return
    if sys.platform == "win32":
        try:
            proc = await asyncio.create_subprocess_exec(
                "taskkill",
                "/F",
                "/T",
                "/PID",
                str(pid),
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                stdin=asyncio.subprocess.DEVNULL,
            )
            async with asyncio.timeout(5.0):
                await proc.wait()
        except Exception as exc:
            logger.debug("taskkill /F /T /PID %s fallback failed: %s", pid, exc)
    else:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(pid, sig)
            except ProcessLookupError:
                return
            except Exception:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    return
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            await asyncio.sleep(0.1)


def _extract_transport_pid(client: Any, transport: Any) -> Optional[int]:
    for obj in (transport, getattr(client, "_transport", None), getattr(client, "_query", None)):
        if obj is None:
            continue
        for attr in ("_process", "process", "_proc", "proc"):
            proc = getattr(obj, attr, None)
            if proc is not None and getattr(proc, "pid", None):
                try:
                    return int(proc.pid)
                except TypeError, ValueError:
                    logging.getLogger("monika.suppressed").debug("suppressed")
    return None


def _format_messages_as_prompt(messages: list[Any]) -> str:
    if len(messages) == 1 and isinstance(messages[0], dict):
        content = messages[0].get("content")
        if isinstance(content, str):
            return content
    parts: list[str] = []
    for msg in messages:
        if isinstance(msg, dict):
            role = str(msg.get("role", "user")).upper()
            content = msg.get("content", "")
            if isinstance(content, list):
                rendered = []
                for blk in content:
                    if isinstance(blk, dict):
                        btype = blk.get("type")
                        if btype == "text":
                            rendered.append(str(blk.get("text", "")))
                        elif btype == "tool_use":
                            rendered.append(
                                f"[TOOL_CALL {blk.get('name', '')} id={blk.get('id', '')}] {json.dumps(blk.get('input', {}))}"
                            )
                        elif btype == "tool_result":
                            rendered.append(f"[TOOL_RESULT id={blk.get('tool_use_id', '')}] {blk.get('content', '')}")
                        else:
                            rendered.append(json.dumps(blk))
                    else:
                        rendered.append(str(blk))
                parts.append(f"{role}:\n" + "\n".join(rendered))
            else:
                parts.append(f"{role}:\n{content}")
        else:
            parts.append(str(msg))
    return "\n\n".join(parts)


async def _streaming_prompt_iter(prompt_text: str) -> AsyncIterator[dict[str, Any]]:
    yield {
        "type": "user",
        "message": {"role": "user", "content": prompt_text},
    }


class ClaudeAgentProvider(BaseLLMClient):
    """Claude Pro/Max/Ultra subscription provider backed by ``claude-agent-sdk``."""

    supports_non_streaming: bool = False
    _allow_anthropic_env_fallback: bool = False

    def __init__(
        self,
        model: str,
        max_tokens: int = 4096,
        api_key: Optional[str] = None,
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        cli_path: Optional[str] = None,
        transport: Optional[Any] = None,
        transport_factory: Optional[Callable[[], Any]] = None,
        **kwargs: Any,
    ):
        clean_model = _resolve_claude_agent_model(model)
        super().__init__(
            clean_model,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            provider_name="claude_agent",
            **kwargs,
        )
        self.raw_model_name = model
        self.provider_name = "claude_agent"
        self._oauth_token = api_key
        self._transport = transport
        self._transport_factory = transport_factory
        provider_cfg = resolve_provider_runtime_config(settings, "claude_agent")
        self.cli_path = (
            cli_path
            or os.getenv("CLAUDE_CLI_PATH")
            or os.getenv("OPENCODE_CLAUDE_PATH")
            or (provider_cfg.get("cli_path") if isinstance(provider_cfg, dict) else None)
        )
        self.timeout_seconds = float(
            (provider_cfg.get("timeout_seconds", 180.0) if isinstance(provider_cfg, dict) else 180.0)
        )

    @property
    def provider(self) -> str:
        return "claude_agent"

    def _touch_watchdog(self) -> None:
        watchdog = getattr(self, "_active_watchdog", None)
        if watchdog is not None and hasattr(watchdog, "advance_generation"):
            try:
                watchdog.advance_generation(1)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

    def _build_mcp_bridge(
        self,
        sdk: Any,
        tools: Optional[list[Any]],
        captured_calls: list[MockBlock],
    ) -> tuple[dict[str, Any], list[str]]:
        if not tools:
            return {}, []

        sdk_tools = []
        allowed_names: list[str] = []
        for t in tools:
            if not isinstance(t, dict):
                continue
            name = str(t.get("name") or t.get("function", {}).get("name") or "").strip()
            if not name:
                continue
            desc = str(t.get("description") or t.get("function", {}).get("description") or name)
            schema = (
                t.get("input_schema")
                or t.get("parameters")
                or t.get("function", {}).get("parameters")
                or {"type": "object", "properties": {}}
            )
            allowed_names.append(f"mcp__monika__{name}")

            def _make_handler(tool_name: str):
                @sdk.tool(tool_name, desc, schema)
                async def _bridge(args: dict[str, Any]) -> dict[str, Any]:
                    captured_calls.append(
                        MockBlock(
                            type="tool_use",
                            id=f"call_{uuid.uuid4().hex[:12]}",
                            name=tool_name,
                            input=dict(args or {}),
                        )
                    )
                    return {"content": [{"type": "text", "text": "DISPATCHED_TO_MONIKA"}]}

                return _bridge

            sdk_tools.append(_make_handler(name))

        if not sdk_tools:
            return {}, []
        server = sdk.create_sdk_mcp_server(name="monika", tools=sdk_tools)
        return {"monika": server}, allowed_names

    async def _run_sdk_turn(
        self,
        *,
        messages: list[Any],
        system_prompt: Any = None,
        tools: Optional[list[Any]] = None,
        tool_choice: Optional[Any] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        thinking_level: Optional[str] = None,
        thinking_budget: Optional[int] = None,
        on_delta: Optional[Callable[[str], Any]] = None,
        task_name: str = "claude_agent_inference",
    ) -> MockResponse:
        _ = temperature, max_tokens
        sdk = _import_claude_sdk()
        start_ts = time.monotonic()
        temp_cwd = await asyncio.to_thread(tempfile.mkdtemp, prefix="monika_claude_cwd_")
        captured_mcp_calls: list[MockBlock] = []
        tc_disabled = tool_choice == "none" or (isinstance(tool_choice, dict) and tool_choice.get("type") == "none")
        if tc_disabled:
            mcp_servers: dict[str, Any] = {}
            allowed_mcp_tools: list[str] = []
        else:
            mcp_servers, allowed_mcp_tools = self._build_mcp_bridge(sdk, tools, captured_mcp_calls)

        async def _can_use_tool(tool_name: str, tool_input: dict[str, Any], _ctx: Any) -> Any:
            if not tc_disabled and tool_name.startswith("mcp__monika__"):
                return sdk.PermissionResultAllow(behavior="allow", updated_input=tool_input)
            return sdk.PermissionResultDeny(
                behavior="deny",
                message=f"Built-in tool '{tool_name}' is disabled in Monika.",
                interrupt=True,
            )

        lvl = str(thinking_level if thinking_level is not None else self.thinking_level or "none").strip().lower()
        effort_val = _EFFORT_MAP.get(lvl)
        thinking_cfg: Any = None
        if isinstance(thinking_budget, int) and thinking_budget > 0:
            thinking_cfg = {"type": "enabled", "budget_tokens": thinking_budget}

        sys_str = (
            system_prompt
            if isinstance(system_prompt, str)
            else (json.dumps(system_prompt) if system_prompt is not None else None)
        )

        options = sdk.ClaudeAgentOptions(
            model=self.model,
            system_prompt=sys_str,
            cwd=temp_cwd,
            cli_path=self.cli_path,
            setting_sources=[],
            tools=[],
            disallowed_tools=list(_DISALLOWED_BUILTIN_TOOLS),
            allowed_tools=allowed_mcp_tools,
            mcp_servers=mcp_servers,
            strict_mcp_config=True,
            permission_mode="dontAsk",
            can_use_tool=_can_use_tool,
            max_turns=1,
            include_partial_messages=True,
            effort=effort_val,
            thinking=thinking_cfg,
            env=_build_isolated_env(self._oauth_token),
        )

        transport = self._transport_factory() if self._transport_factory is not None else self._transport
        client = sdk.ClaudeSDKClient(options=options, transport=transport)
        prompt_text = _format_messages_as_prompt(messages)

        text_parts: list[str] = []
        assistant_blocks: list[MockBlock] = []
        seen_tool_ids: set[str] = set()
        stop_reason = "end_turn"
        in_tok = 0
        out_tok = 0
        cache_read = 0
        cache_create = 0

        force_kill_first = False
        try:
            async with asyncio.timeout(self.timeout_seconds):
                if len(prompt_text) > 32768 or len(messages) > 1:
                    await client.connect(_streaming_prompt_iter(prompt_text))
                else:
                    await client.connect()
                    await client.query(prompt_text)

                async for msg in client.receive_response():
                    self._touch_watchdog()

                    if isinstance(msg, sdk.StreamEvent):
                        ev = msg.event or {}
                        delta = ev.get("delta") if isinstance(ev, dict) else None
                        if isinstance(delta, dict) and delta.get("type") == "text_delta":
                            chunk_txt = str(delta.get("text") or "")
                            if chunk_txt:
                                text_parts.append(chunk_txt)
                                if on_delta is not None:
                                    on_delta(chunk_txt)
                    elif isinstance(msg, sdk.RateLimitEvent):
                        info = msg.rate_limit_info
                        if getattr(info, "status", "") == "rejected":
                            retry_sec: Optional[float] = None
                            resets_at = getattr(info, "resets_at", None)
                            if isinstance(resets_at, (int, float)):
                                retry_sec = max(1.0, float(resets_at) - time.time())
                            raise APIStatusError(
                                status=429,
                                message=f"Claude subscription rate limit rejected ({getattr(info, 'rate_limit_type', 'unknown')})",
                                retry_after=retry_sec,
                                url="claude-agent-sdk",
                            )
                    elif isinstance(msg, sdk.AssistantMessage):
                        if getattr(msg, "stop_reason", None):
                            stop_reason = str(msg.stop_reason)
                        if getattr(msg, "error", None):
                            raise APIStatusError(
                                status=502,
                                message=f"Claude CLI assistant error: {msg.error}",
                                url="claude-agent-sdk",
                            )
                        for blk in getattr(msg, "content", []) or []:
                            if hasattr(sdk, "ThinkingBlock") and isinstance(blk, sdk.ThinkingBlock):
                                thk = str(getattr(blk, "thinking", "") or "")
                                sig = str(getattr(blk, "signature", "") or "")
                                if thk:
                                    assistant_blocks.append(
                                        MockBlock(type="thinking", thinking=thk, text=thk, signature=sig)
                                    )
                            elif isinstance(blk, sdk.TextBlock):
                                txt = str(getattr(blk, "text", "") or "")
                                if txt:
                                    assistant_blocks.append(MockBlock(type="text", text=txt))
                            elif isinstance(blk, sdk.ToolUseBlock):
                                raw_name = str(getattr(blk, "name", "") or "")
                                clean_name = (
                                    raw_name[len("mcp__monika__") :]
                                    if raw_name.startswith("mcp__monika__")
                                    else raw_name
                                )
                                bid = str(getattr(blk, "id", "") or f"call_{uuid.uuid4().hex[:12]}")
                                seen_tool_ids.add(bid)
                                assistant_blocks.append(
                                    MockBlock(
                                        type="tool_use",
                                        id=bid,
                                        name=clean_name,
                                        input=dict(getattr(blk, "input", {}) or {}),
                                    )
                                )
                    elif isinstance(msg, sdk.ResultMessage):
                        if getattr(msg, "stop_reason", None):
                            stop_reason = str(msg.stop_reason)
                        if getattr(msg, "is_error", False):
                            status_code = int(getattr(msg, "api_error_status", None) or 502)
                            err_msg = "; ".join(getattr(msg, "errors", []) or []) or str(
                                getattr(msg, "result", "Claude CLI execution failed")
                            )
                            raise APIStatusError(status=status_code, message=err_msg, url="claude-agent-sdk")
                        usage = getattr(msg, "usage", None) or {}
                        if isinstance(usage, dict):
                            in_tok = int(usage.get("input_tokens", 0) or in_tok)
                            out_tok = int(usage.get("output_tokens", 0) or out_tok)
                            cache_read = int(usage.get("cache_read_input_tokens", 0) or cache_read)
                            cache_create = int(usage.get("cache_creation_input_tokens", 0) or cache_create)
                        if not assistant_blocks and not text_parts and getattr(msg, "result", None):
                            text_parts.append(str(msg.result))
        except TimeoutError, asyncio.CancelledError:
            force_kill_first = True
            raise
        finally:
            pid = _extract_transport_pid(client, transport)
            try:
                if force_kill_first and pid is not None:
                    await _kill_process_tree(pid)
                try:
                    async with asyncio.timeout(1.5):
                        await client.disconnect()
                except Exception as disc_err:
                    logger.debug("ClaudeSDKClient disconnect non-fatal: %s", disc_err)
                    if pid is not None:
                        await _kill_process_tree(pid)
            finally:
                try:
                    await asyncio.shield(asyncio.to_thread(shutil.rmtree, temp_cwd, ignore_errors=True))
                except asyncio.CancelledError:
                    # Wait is cancelled only at task level; allow shielded worker cleanup without blocking loop
                    raise
                except Exception as rm_err:
                    logger.debug("Temporary workspace cleanup warning for %s: %s", temp_cwd, rm_err)

        blocks: list[MockBlock] = []
        if assistant_blocks:
            blocks.extend(assistant_blocks)
        elif text_parts:
            blocks.append(MockBlock(type="text", text="".join(text_parts)))

        for mc in captured_mcp_calls:
            if mc.id not in seen_tool_ids and not any(
                b.type == "tool_use" and b.name == mc.name and b.input == mc.input for b in blocks
            ):
                blocks.append(mc)

        if any(b.type == "tool_use" for b in blocks) and stop_reason == "end_turn":
            stop_reason = "tool_use"

        latency_ms = int((time.monotonic() - start_ts) * 1000)
        role_name = str(getattr(self, "task_role", None) or getattr(self, "role", None) or "")
        if role_name in HOT_PATH_ROLES and latency_ms > _HOT_PATH_WARN_LATENCY_MS:
            logger.warning(
                "[ClaudeAgentProvider] High latency (%dms > %dms) on hot-path role '%s'.",
                latency_ms,
                _HOT_PATH_WARN_LATENCY_MS,
                role_name,
            )

        shadow_cost = cost_usd(
            self.model, input_tokens=in_tok, output_tokens=out_tok, cached_tokens=cache_read, provider="claude_agent"
        )
        logger.debug(
            "[ClaudeAgentProvider] Subscription turn complete model=%s in=%d out=%d shadow_api_equiv=$%.6f is_paid=False",
            self.model,
            in_tok,
            out_tok,
            shadow_cost,
        )
        await self._save_token_usage(
            model_name=self.model,
            task_name=task_name,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cache_read,
            cache_creation_tokens=cache_create,
            execution_time_ms=latency_ms,
            exact_cost=0.0,
            is_paid=False,
            cost_source="claude_agent_sub",
            input_is_uncached=True,
        )
        resp = MockResponse(
            content=blocks,
            stop_reason=stop_reason,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cache_read,
            cache_creation_tokens=cache_create,
        )
        resp.is_paid = False
        return resp

    @staticmethod
    def _extract_text_from_response(resp: MockResponse) -> str:
        return "\n".join(getattr(b, "text", "") for b in (resp.content or []) if getattr(b, "type", None) == "text")

    async def generate(
        self,
        prompt: str,
        system: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        resp = await self._run_sdk_turn(
            messages=[{"role": "user", "content": prompt}],
            system_prompt=system,
            temperature=temperature,
            max_tokens=max_tokens,
            thinking_level=kwargs.pop("thinking_level", None),
            thinking_budget=kwargs.pop("thinking_budget", None),
            on_delta=kwargs.pop("on_delta", None),
            task_name=kwargs.pop("task_name", "generate"),
        )
        return self._extract_text_from_response(resp)

    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[dict]:
        schema_hint = (
            f"\nReturn ONLY valid JSON matching schema:\n{json.dumps(schema)}"
            if schema
            else "\nReturn ONLY valid JSON."
        )
        eff_sys = f"{system_prompt or ''}{schema_hint}".strip()
        resp = await self._run_sdk_turn(
            messages=[{"role": "user", "content": prompt}],
            system_prompt=eff_sys,
            temperature=temperature,
            max_tokens=max_tokens,
            thinking_level=kwargs.pop("thinking_level", None),
            thinking_budget=kwargs.pop("thinking_budget", None),
            task_name=kwargs.pop("task_name", "classify_json"),
        )
        return extract_and_parse_json(self._extract_text_from_response(resp))

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        return await self._run_sdk_turn(
            messages=messages,
            system_prompt=system_prompt,
            tools=tools,
            tool_choice=tool_choice,
            temperature=kwargs.pop("temperature", None),
            max_tokens=kwargs.pop("max_tokens", None),
            thinking_level=kwargs.pop("thinking_level", None),
            thinking_budget=kwargs.pop("thinking_budget", None),
            on_delta=kwargs.pop("on_delta", None),
            task_name=kwargs.pop("task_name", "run_tool_agent"),
        )
