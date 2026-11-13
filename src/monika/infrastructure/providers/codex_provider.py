# ==============================================================================
# File: infrastructure/providers/codex_provider.py
# ==============================================================================

"""OpenAI Codex Provider Client for ChatGPT Plus/Pro/Team subscriptions.

Connects to ``https://chatgpt.com/backend-api/codex/responses`` over SSE
using the shared ``responses_protocol`` + ``streaming_request`` infrastructure.
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid
from typing import Any, Optional

from monika.infrastructure.auth.codex_device_flow import (
    DEFAULT_CODEX_BASE_URL,
    CodexCredentials,
    async_resolve_codex_credentials,
    extract_codex_account_id,
    resolve_codex_credentials,
)
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.llm.rate_limiting.streaming import StreamConfig
from monika.infrastructure.providers.base_provider import (
    BaseLLMClient,
    MockResponse,
    extract_and_parse_json,
)
from monika.infrastructure.providers.responses_protocol import (
    build_responses_payload,
    execute_responses_request,
    stream_result_to_mock_response,
)

logger = logging.getLogger("TradingAgent.Providers.Codex")


class CodexProvider(BaseLLMClient):
    """Provider for OpenAI Codex / ChatGPT Plus, Pro & Team subscriptions."""

    _allow_openai_env_fallback: bool = False
    supports_non_streaming: bool = False

    def __init__(
        self,
        model: str,
        max_tokens: int = 4096,
        api_key: Optional[str] = None,
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        base_url: Optional[str] = None,
        **kwargs: Any,
    ):
        clean_model = model[len("codex:") :] if model.lower().startswith("codex:") else model
        clean_model = clean_model[len("codex/") :] if clean_model.lower().startswith("codex/") else clean_model
        super().__init__(
            clean_model,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            provider_name="codex",
            **kwargs,
        )
        self.raw_model_name = model
        self.provider_name = "codex"
        self.kwargs = kwargs
        self.client = None
        self.session_id = str(kwargs.get("session_id") or uuid.uuid4())

        provider_cfg = (settings or {}).get("llm", {}).get("providers", {}).get("codex", {})
        resolved_base = (
            base_url or os.getenv("CODEX_BASE_URL") or provider_cfg.get("base_url") or DEFAULT_CODEX_BASE_URL
        ).rstrip("/")
        self.base_url = resolved_base
        self.responses_url = resolved_base if resolved_base.endswith("/responses") else f"{resolved_base}/responses"

        self._explicit_api_key = api_key or os.getenv("CODEX_ACCESS_TOKEN")
        self._explicit_account_id = str(kwargs.get("account_id") or "").strip()
        if self._explicit_api_key and not self._explicit_account_id:
            self._explicit_account_id = extract_codex_account_id({"access_token": self._explicit_api_key}) or ""

        self.api_key = self._explicit_api_key
        if not self.api_key:
            creds = resolve_codex_credentials()
            if creds is not None:
                self.api_key = creds.access_token
                self._explicit_account_id = creds.account_id

        if not self.api_key:
            logger.warning("No active OpenAI Codex OAuth credentials found. Run 'monika auth login codex'.")

    @property
    def provider(self) -> str:
        return "codex"

    def set_api_key(self, api_key: str) -> None:
        super().set_api_key(api_key)
        self._explicit_api_key = api_key
        self.api_key = api_key
        extracted = extract_codex_account_id({"access_token": api_key})
        if extracted:
            self._explicit_account_id = extracted

    def _build_stream_config(self) -> StreamConfig:
        provider_cfg = (self.settings or {}).get("llm", {}).get("providers", {}).get("codex", {})
        stream_cfg = provider_cfg.get("streaming", {}) if isinstance(provider_cfg, dict) else {}
        timeout_sec = float(provider_cfg.get("timeout_seconds", 360.0)) if isinstance(provider_cfg, dict) else 360.0
        return StreamConfig(
            idle_timeout=float(stream_cfg.get("idle_timeout_seconds", 120.0)),
            safety_timeout=float(stream_cfg.get("safety_timeout_seconds", max(timeout_sec, 600.0))),
            first_chunk_timeout=float(stream_cfg.get("first_chunk_timeout_seconds", 180.0)),
        )

    async def _resolve_credentials(self, *, force_refresh: bool = False) -> CodexCredentials:
        if not force_refresh and self._explicit_api_key:
            acct = self._explicit_account_id or extract_codex_account_id({"access_token": self._explicit_api_key})
            if not acct:
                raise APIStatusError(
                    status=401,
                    message="Codex credentials missing ChatGPT-Account-ID claim; failing closed.",
                    url=self.responses_url,
                )
            return CodexCredentials(access_token=self._explicit_api_key, account_id=acct, source="explicit")

        creds = await async_resolve_codex_credentials(force_refresh=force_refresh)
        if creds is None:
            raise APIStatusError(
                status=401,
                message="Codex OAuth token missing, expired, or missing ChatGPT-Account-ID. Run 'monika auth login codex'.",
                url=self.responses_url,
            )
        self.api_key = creds.access_token
        self._explicit_account_id = creds.account_id
        return creds

    def _build_headers(self, creds: CodexCredentials) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {creds.access_token}",
            "ChatGPT-Account-ID": creds.account_id,
            "originator": "codex_cli_rs",
            "User-Agent": "codex_cli_rs/0.154.0",
            "OpenAI-Beta": "responses=experimental",
            "session_id": self.session_id,
            "x-client-request-id": str(uuid.uuid4()),
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        }

    def _touch_watchdog(self) -> None:
        watchdog = getattr(self, "_active_watchdog", None)
        if watchdog is not None and hasattr(watchdog, "advance_generation"):
            try:
                watchdog.advance_generation(1)
            except Exception:
                pass

    async def _dispatch_responses(
        self,
        *,
        messages: list[Any],
        system_prompt: Any = None,
        tools: Optional[list[Any]] = None,
        tool_choice: Any = None,
        response_format: Optional[dict[str, Any]] = None,
        on_delta: Optional[Any] = None,
        task_name: str = "codex_inference",
        **kwargs: Any,
    ) -> MockResponse:
        start_ts = time.monotonic()
        payload = build_responses_payload(
            model=self.model,
            messages=messages,
            system_prompt=system_prompt,
            tools=tools,
            tool_choice=tool_choice,
            thinking_level=self.thinking_level,
            prompt_cache_key=kwargs.get("prompt_cache_key") or self.session_id,
            response_format=response_format,
            is_codex_backend=True,
        )
        stream_cfg = self._build_stream_config()

        creds = await self._resolve_credentials(force_refresh=False)
        try:
            stream_res, stream_state = await execute_responses_request(
                url=self.responses_url,
                headers=self._build_headers(creds),
                payload=payload,
                stream_config=stream_cfg,
                model_name=self.model,
                touch_callback=self._touch_watchdog,
                on_delta=on_delta,
            )
        except APIStatusError as err:
            if getattr(err, "status", None) == 401:
                creds = await self._resolve_credentials(force_refresh=True)
                stream_res, stream_state = await execute_responses_request(
                    url=self.responses_url,
                    headers=self._build_headers(creds),
                    payload=payload,
                    stream_config=stream_cfg,
                    model_name=self.model,
                    touch_callback=self._touch_watchdog,
                    on_delta=on_delta,
                )
            else:
                raise

        resp = stream_result_to_mock_response(stream_res, stream_state)
        resp.is_paid = False
        elapsed_ms = (time.monotonic() - start_ts) * 1000.0
        await self._save_token_usage(
            provider_name="codex",
            model_name=self.model,
            task_name=task_name,
            input_tokens=resp.input_tokens,
            output_tokens=resp.output_tokens,
            thinking_tokens=resp.thinking_tokens,
            cached_tokens=resp.cached_tokens,
            cost_estimate=0.0,
            is_paid=False,
            cost_source="codex_sub",
            execution_time_ms=elapsed_ms,
        )
        return resp

    @staticmethod
    def _extract_text_from_response(resp: MockResponse) -> str:
        parts = [
            str(b.text) for b in (resp.content or []) if getattr(b, "type", None) == "text" and getattr(b, "text", None)
        ]
        return "".join(parts)

    async def generate(
        self,
        prompt: str,
        system: Optional[Any] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        resp = await self._dispatch_responses(
            messages=[{"role": "user", "content": prompt}],
            system_prompt=system,
            task_name=kwargs.pop("task_name", "generate"),
            **kwargs,
        )
        return self._extract_text_from_response(resp)

    async def generate_content(
        self,
        prompt: Any,
        system: Optional[Any] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        messages = prompt if isinstance(prompt, list) else [{"role": "user", "content": prompt}]
        resp = await self._dispatch_responses(
            messages=messages,
            system_prompt=system,
            task_name=kwargs.pop("task_name", "generate_content"),
            **kwargs,
        )
        return self._extract_text_from_response(resp)

    async def generate_content_stream(
        self,
        prompt: Any,
        system: Optional[Any] = None,
        on_delta: Optional[Any] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        messages = prompt if isinstance(prompt, list) else [{"role": "user", "content": prompt}]
        resp = await self._dispatch_responses(
            messages=messages,
            system_prompt=system,
            on_delta=on_delta,
            task_name=kwargs.pop("task_name", "generate_content_stream"),
            **kwargs,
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
        rf: Optional[dict[str, Any]] = None
        if schema:
            rf = {
                "type": "json_schema",
                "json_schema": {"name": "classification", "schema": schema, "strict": True},
            }
        else:
            rf = {"type": "json_object"}
        resp = await self._dispatch_responses(
            messages=[{"role": "user", "content": prompt}],
            system_prompt=system_prompt,
            response_format=rf,
            task_name=kwargs.pop("task_name", "classify_json"),
            **kwargs,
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
        return await self._dispatch_responses(
            messages=messages,
            system_prompt=system_prompt,
            tools=tools,
            tool_choice=tool_choice,
            task_name=kwargs.pop("task_name", "run_tool_agent"),
            **kwargs,
        )

    async def run_chat_loop(
        self,
        system_prompt: str,
        conversation_history: list,
        new_user_message: str,
        tools: list,
        tool_executor: Any = None,
    ) -> dict:
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            if tool_executor is not None:
                executor = tool_executor
            else:
                import importlib

                tool_executor_cls = importlib.import_module(
                    "monika.application.analysis.tools.tool_executor"
                ).ToolExecutor
                executor = tool_executor_cls(session, settings=self.settings, model_name=self.model)

            messages: list[dict[str, Any]] = [
                {"role": m["role"], "content": m["content"]} for m in (conversation_history or [])
            ]
            messages.append({"role": "user", "content": new_user_message})

            turns = 0
            tool_calls_made = 0
            final_text = ""
            proposed_action = None

            for _ in range(max(1, int(self.max_tool_turns))):
                turns += 1
                resp = await self.run_tool_agent(messages, tools, system_prompt)
                text_out = self._extract_text_from_response(resp)
                tool_blocks = [b for b in (resp.content or []) if getattr(b, "type", None) == "tool_use"]
                if not tool_blocks:
                    final_text = text_out
                    break

                messages.append(
                    {
                        "role": "assistant",
                        "content": [{"type": getattr(b, "type", "text"), **dict(b)} for b in (resp.content or [])],
                    }
                )
                tool_results: list[dict[str, Any]] = []
                for tb in tool_blocks:
                    tool_calls_made += 1
                    tname = str(getattr(tb, "name", "") or "")
                    tinput = getattr(tb, "input", {}) or {}
                    t_out = await executor.execute(tname, tinput)
                    if isinstance(t_out, dict) and t_out.get("proposed_action"):
                        proposed_action = t_out["proposed_action"]
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": getattr(tb, "id", ""),
                            "content": t_out if isinstance(t_out, str) else json.dumps(t_out),
                        }
                    )
                messages.append({"role": "user", "content": tool_results})

            return {
                "reply": final_text,
                "tool_calls_made": tool_calls_made,
                "turns": turns,
                "proposed_action": proposed_action,
                "success": True,
                "error": None,
            }
