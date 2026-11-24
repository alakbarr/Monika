"""GeminiInteractionsProvider: Cloud Antigravity Managed Agent via Gemini Interactions API (/v1beta/interactions)."""

from __future__ import annotations

from collections.abc import AsyncGenerator
import asyncio
import json
import time
from typing import Any, ClassVar, Optional

import aiohttp

from monika.infrastructure.database.db import get_session
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError, format_api_error_summary
from monika.infrastructure.network.http_client_factory import HttpClientFactory
from monika.infrastructure.providers.base_provider import extract_and_parse_json
from monika.infrastructure.providers.gemini.auth_cooldown import logger
from monika.infrastructure.providers.gemini.client import GeminiProvider


def _flatten_system_instruction(system: Any) -> str:
    """Normalize string or (static, dynamic) tuple system prompt into a single instruction string."""
    if isinstance(system, (tuple, list)):
        parts = [str(part).strip() for part in system if part and str(part).strip()]
        return "\n\n".join(parts)
    return str(system or "").strip()


def _extract_interactions_output_text(data: dict[str, Any]) -> Optional[str]:
    """Extract final assistant text from a completed Gemini Interactions API payload."""
    steps = data.get("steps")
    if isinstance(steps, list):
        for step in reversed(steps):
            if not isinstance(step, dict) or step.get("type") != "model_output":
                continue
            content = step.get("content")
            if isinstance(content, list):
                texts = [
                    str(block["text"])
                    for block in content
                    if isinstance(block, dict) and block.get("type") == "text" and block.get("text") is not None
                ]
                if texts:
                    return "\n".join(texts).strip()
            elif isinstance(content, str) and content.strip():
                return content.strip()

    outputs = data.get("outputs")
    if isinstance(outputs, list):
        texts = [str(item.get("text")) for item in outputs if isinstance(item, dict) and item.get("text") is not None]
        if texts:
            return "\n".join(texts).strip()

    output_text = data.get("output_text")
    if isinstance(output_text, str) and output_text.strip():
        return output_text.strip()
    return None


def _resolve_response_format(
    response_schema: Optional[dict[str, Any]],
    response_format: Any,
    system_str: str,
) -> tuple[Optional[dict[str, Any]], str]:
    """Translate Monika/OpenAI response schema hints into Interactions API response_format."""
    schema_candidate: Optional[dict[str, Any]] = None
    force_json_prompt = False

    if isinstance(response_schema, dict) and response_schema.get("properties"):
        schema_candidate = response_schema
    elif isinstance(response_format, dict):
        rf_type = str(response_format.get("type", "")).strip().lower()
        if rf_type == "json_object":
            force_json_prompt = True
        elif rf_type == "json_schema" and isinstance(response_format.get("json_schema"), dict):
            inner = response_format["json_schema"].get("schema")
            if isinstance(inner, dict) and inner.get("properties"):
                schema_candidate = inner
            else:
                force_json_prompt = True
        elif response_format.get("properties"):
            schema_candidate = response_format

    if force_json_prompt:
        json_directive = "Return ONLY a single syntactically valid JSON object without markdown prose."
        system_str = f"{system_str}\n\n{json_directive}".strip() if system_str else json_directive

    return schema_candidate, system_str


class GeminiInteractionsProvider(GeminiProvider):
    """Async client for Google Cloud Antigravity Managed Agent (`POST /v1beta/interactions`)."""

    INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
    supports_interactions_agent: bool = True
    supports_non_streaming: bool = False
    _CLEANUP_TASKS: ClassVar[set[asyncio.Task[Any]]] = set()

    def __init__(
        self,
        model: str = "antigravity-preview-latest",
        max_tokens: int = 65536,
        max_tool_turns: int = 1,
        thinking_level: str = "none",
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        role_config: Optional[dict[str, Any]] = None,
        **kwargs: Any,
    ):
        tier_override = kwargs.pop("gemini_tier", None) or kwargs.pop("tier", None) or "free"
        super().__init__(
            model=model,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            gemini_tier=tier_override,
            **kwargs,
        )
        self._role_config = dict(role_config or {})
        gemini_cfg = (self.settings or {}).get("llm", {}).get("providers", {}).get("gemini", {})
        inter_cfg = gemini_cfg.get("interactions", {}) if isinstance(gemini_cfg, dict) else {}
        self.default_timeout_sec = float(
            self._role_config.get("per_model_timeout_seconds") or inter_cfg.get("timeout_seconds", 240.0)
        )
        self.poll_initial_sec = max(0.5, float(inter_cfg.get("poll_interval_initial_sec", 2.0)))
        self.poll_max_sec = max(self.poll_initial_sec, float(inter_cfg.get("poll_interval_max_sec", 5.0)))
        self.agent_model: Optional[str] = inter_cfg.get("agent_model")

    async def _cancel_and_delete_interaction(self, interaction_id: str, api_key: str) -> None:
        """Best-effort remote sandbox cancel + delete cleanup on timeout or cancellation."""
        if not interaction_id or not api_key:
            return
        headers = {"x-goog-api-key": api_key, "Accept": "application/json"}
        req_timeout = aiohttp.ClientTimeout(total=5.0, connect=3.0)
        try:
            http_session = await HttpClientFactory.get_instance().get_session()
            async with asyncio.timeout(6.0):
                async with http_session.post(
                    f"{self.INTERACTIONS_URL}/{interaction_id}/cancel",
                    headers={**headers, "Content-Type": "application/json"},
                    json={},
                    timeout=req_timeout,
                ) as cancel_resp:
                    await cancel_resp.read()
                async with http_session.delete(
                    f"{self.INTERACTIONS_URL}/{interaction_id}",
                    headers=headers,
                    timeout=req_timeout,
                ) as del_resp:
                    await del_resp.read()
        except Exception as cleanup_err:
            logger.debug(f"[{self.model}] Best-effort interaction cleanup failed for {interaction_id}: {cleanup_err}")

    def _schedule_detached_cleanup(self, interaction_id: str, api_key: str) -> None:
        """Spawn a tracked detached cleanup task so CancelledError still cancels the remote sandbox."""
        try:
            task = asyncio.create_task(self._cancel_and_delete_interaction(interaction_id, api_key))
            self._CLEANUP_TASKS.add(task)
            task.add_done_callback(self._CLEANUP_TASKS.discard)
        except RuntimeError as loop_err:
            logger.debug(f"[{self.model}] Could not schedule detached interaction cleanup: {loop_err}")

    async def _create_interaction(
        self,
        payload: dict[str, Any],
        http_session: aiohttp.ClientSession,
    ) -> tuple[str, str]:
        """Submit POST /v1beta/interactions with Gemini key rotation; return (interaction_id, bound_api_key)."""
        num_free = len(self.free_api_keys) if self.free_api_keys else 0
        max_attempts = min(max(num_free + 2, 2), 6)
        last_err: Optional[Exception] = None

        for _attempt in range(max_attempts):
            api_key = self._get_api_key(sticky=False)
            if not api_key:
                raise APIStatusError(
                    status=401,
                    message=f"No eligible Gemini API key available for {self.model}.",
                    status_name="Unauthorized",
                )

            async with get_session() as rl_session:
                if not await GeminiRateLimiter(rl_session).try_acquire(self.model, api_key=api_key):
                    last_err = RateLimitError(f"Gemini {self.model} per-key quota exhausted.", status=429)
                    self._handle_rate_limit_error(api_key, last_err, "interactions_create", model_name=self.model)
                    continue

            headers = {
                "x-goog-api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            req_timeout = aiohttp.ClientTimeout(total=30.0, connect=10.0)
            try:
                async with asyncio.timeout(30.0):
                    async with http_session.post(
                        self.INTERACTIONS_URL,
                        headers=headers,
                        json=payload,
                        timeout=req_timeout,
                    ) as resp:
                        raw_text = await resp.text()
                        if resp.status in (200, 201):
                            body = json.loads(raw_text) if raw_text.strip() else {}
                            iid = str(body.get("id") or "").strip()
                            if not iid:
                                raise APIStatusError(
                                    status=502,
                                    message=f"Gemini Interactions API returned empty interaction id for {self.model}.",
                                    body=raw_text,
                                )
                            return iid, api_key

                        if resp.status == 429:
                            err = RateLimitError(
                                f"Gemini Interactions API rate limited (429): {format_api_error_summary(429, raw_text)}",
                                body=raw_text,
                                status=429,
                            )
                            last_err = err
                            self._handle_rate_limit_error(api_key, err, "interactions_create", model_name=self.model)
                            continue

                        err = APIStatusError(
                            status=resp.status,
                            message=f"Gemini Interactions API create failed ({resp.status}): {format_api_error_summary(resp.status, raw_text)}",
                            body=raw_text,
                            url=self.INTERACTIONS_URL,
                        )
                        if self._is_forbidden_key_error(err):
                            last_err = err
                            self._mark_key_forbidden(api_key, err, method_name="interactions_create")
                            continue
                        if self._is_transient_error(err):
                            last_err = err
                            self._handle_rate_limit_error(api_key, err, "interactions_create", model_name=self.model)
                            continue
                        raise err

            except asyncio.CancelledError:
                raise
            except RateLimitError, APIStatusError:
                raise
            except Exception as exc:
                last_err = exc
                if self._is_forbidden_key_error(exc):
                    self._mark_key_forbidden(api_key, exc, method_name="interactions_create")
                    continue
                if self._is_transient_error(exc):
                    self._handle_rate_limit_error(api_key, exc, "interactions_create", model_name=self.model)
                    continue
                raise APIStatusError(
                    status=int(getattr(exc, "status", None) or getattr(exc, "status_code", None) or 502),
                    message=f"Gemini Interactions API create error for {self.model}: {exc}",
                ) from exc

        if isinstance(last_err, (RateLimitError, APIStatusError)):
            raise last_err
        raise APIStatusError(
            status=502,
            message=f"Gemini Interactions API exhausted key rotation for {self.model}: {last_err}",
            status_name="Bad Gateway",
        )

    async def generate(
        self,
        prompt: str,
        system: Any = "",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        response_schema: Optional[dict] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        """Run an autonomous cloud Antigravity interaction with bounded polling and shielded cleanup."""
        if not prompt or not str(prompt).strip():
            raise ValueError(f"GeminiInteractionsProvider ({self.model}) requires a non-empty prompt; failing closed.")

        if not system and "system_prompt" in kwargs:
            system = kwargs.pop("system_prompt")
        sys_str = _flatten_system_instruction(system)
        wire_response_format, sys_str = _resolve_response_format(
            response_schema, kwargs.get("response_format"), sys_str
        )

        payload: dict[str, Any] = {
            "agent": self.resolved_model,
            "input": str(prompt),
            "environment": str(kwargs.get("environment_id") or "remote"),
            "background": True,
        }
        if sys_str:
            payload["system_instruction"] = sys_str
        if wire_response_format is not None:
            payload["response_format"] = wire_response_format

        agent_cfg = kwargs.get("agent_config")
        if isinstance(agent_cfg, dict) and agent_cfg:
            payload["agent_config"] = dict(agent_cfg)
        elif self.agent_model:
            payload["agent_config"] = {"type": "antigravity", "model": self.agent_model}

        t0 = time.perf_counter()
        eff_timeout = max(5.0, float(kwargs.get("timeout") or self.default_timeout_sec))
        task_name = str(kwargs.get("task_name") or "generate")
        resolved_role = kwargs.get("task_role") or getattr(self, "role", None)
        db_session = kwargs.get("session")

        http_session = await HttpClientFactory.get_instance().get_session()
        interaction_id, bound_api_key = await self._create_interaction(payload, http_session)

        poll_delay = self.poll_initial_sec
        transient_poll_errors = 0
        poll_headers = {"x-goog-api-key": bound_api_key, "Accept": "application/json"}
        poll_url = f"{self.INTERACTIONS_URL}/{interaction_id}"

        try:
            async with asyncio.timeout(eff_timeout):
                while True:
                    await asyncio.sleep(poll_delay)
                    poll_delay = min(self.poll_max_sec, poll_delay * 1.5)
                    req_timeout = aiohttp.ClientTimeout(total=20.0, connect=10.0)
                    try:
                        async with http_session.get(poll_url, headers=poll_headers, timeout=req_timeout) as resp:
                            raw_text = await resp.text()
                            if resp.status != 200:
                                err = APIStatusError(
                                    status=resp.status,
                                    message=f"Gemini Interactions poll failed ({resp.status}): {format_api_error_summary(resp.status, raw_text)}",
                                    body=raw_text,
                                    url=poll_url,
                                )
                                if resp.status in (429, 500, 502, 503, 504) and transient_poll_errors < 3:
                                    transient_poll_errors += 1
                                    continue
                                raise err
                            data = json.loads(raw_text) if raw_text.strip() else {}
                            transient_poll_errors = 0
                    except aiohttp.ClientError as net_err:
                        if transient_poll_errors < 3:
                            transient_poll_errors += 1
                            continue
                        raise APIStatusError(
                            status=502,
                            message=f"Gemini Interactions poll network error: {net_err}",
                        ) from net_err

                    status = str(data.get("status") or "").strip().lower()
                    if status == "completed":
                        raw_usage = data.get("usage")
                        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
                        in_tok = int(usage.get("total_input_tokens", 0) or 0)
                        out_tok = int(usage.get("total_output_tokens", 0) or 0)
                        cached_tok = int(usage.get("total_cached_tokens", 0) or 0)
                        thought_tok = int(usage.get("total_thought_tokens", 0) or 0)
                        is_paid = self._is_paid_key(bound_api_key)
                        is_free = not is_paid
                        latency_ms = int((time.perf_counter() - t0) * 1000)
                        if in_tok > 0 or out_tok > 0:
                            await self._save_token_usage(
                                model_name=self.model,
                                task_name=task_name,
                                input_tokens=in_tok,
                                output_tokens=out_tok,
                                cached_tokens=cached_tok,
                                thinking_tokens=thought_tok,
                                input_is_uncached=False,
                                task_role=resolved_role,
                                subsystem=getattr(self, "subsystem", None),
                                symbol=getattr(self, "symbol", None),
                                cycle_id=getattr(self, "cycle_id", None),
                                execution_time_ms=latency_ms,
                                session=db_session,
                                is_direct_free_tier=is_free,
                                is_paid=is_paid,
                                cost_source="gemini_paid_exact" if is_paid else "gemini_free_tier",
                                exact_cost=0.0 if is_free else None,
                            )
                        return _extract_interactions_output_text(data)

                    if status == "requires_action":
                        await asyncio.shield(self._cancel_and_delete_interaction(interaction_id, bound_api_key))
                        raise APIStatusError(
                            status=422,
                            message=f"Gemini Interactions agent '{self.model}' requested client tool action (unsupported in single-shot mode).",
                        )

                    if status in ("failed", "cancelled", "canceled"):
                        err_detail = data.get("error") or status
                        raise APIStatusError(
                            status=502,
                            message=f"Gemini Interactions agent '{self.model}' ended with status='{status}': {err_detail}",
                        )
        except TimeoutError:
            logger.warning(
                f"[{self.model}] Interaction {interaction_id} timed out after {eff_timeout:.1f}s — cancelling remote sandbox."
            )
            await asyncio.shield(self._cancel_and_delete_interaction(interaction_id, bound_api_key))
            raise
        except asyncio.CancelledError:
            self._schedule_detached_cleanup(interaction_id, bound_api_key)
            raise

    async def generate_content(
        self,
        system_prompt: str = "",
        user_message: str = "",
        response_schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        """Single-pass generate_content delegating directly to Interactions API without double sandbox spawns."""
        return await self.generate(
            prompt=user_message,
            system=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            response_schema=response_schema,
            **kwargs,
        )

    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[dict]:
        """Single-pass JSON extraction via Interactions API (never spawns a second sandbox retry)."""
        effective_prompt = (
            prompt if schema else f"{prompt}\n\nRespond with ONLY valid JSON, no markdown, no explanation."
        )
        raw = await self.generate(
            prompt=effective_prompt,
            system=system_prompt or "",
            temperature=temperature,
            max_tokens=max_tokens,
            response_schema=schema,
            **kwargs,
        )
        if not raw:
            return None
        parsed = extract_and_parse_json(raw)
        return parsed if isinstance(parsed, dict) else None

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        raise NotImplementedError(
            f"Model '{self.model}' (Cloud Antigravity Interactions API) runs in an isolated remote Linux sandbox "
            "and does not support Monika local run_tool_agent() loops."
        )

    async def run_agent(self, *args: Any, **kwargs: Any) -> dict:
        raise NotImplementedError(
            f"Model '{self.model}' (Cloud Antigravity Interactions API) does not support local run_agent()."
        )

    async def run_agent_from_messages(self, *args: Any, **kwargs: Any) -> dict:
        raise NotImplementedError(
            f"Model '{self.model}' (Cloud Antigravity Interactions API) does not support local run_agent_from_messages()."
        )

    def generate_content_stream(
        self,
        system_prompt: str = "",
        user_message: str = "",
        conversation_history: Optional[list] = None,
        **kwargs: Any,
    ) -> AsyncGenerator[str, Any]:
        raise NotImplementedError(
            f"Model '{self.model}' (Cloud Antigravity Interactions API) uses background polling and does not support SSE streaming."
        )


__all__ = ["GeminiInteractionsProvider"]
