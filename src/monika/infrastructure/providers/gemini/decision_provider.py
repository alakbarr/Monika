"""GeminiDecisionProvider: Native Google Gemini Decisions API (/v1beta/decisions) System One client."""

from __future__ import annotations

from collections.abc import AsyncGenerator
import asyncio
import json
import time
from typing import Any, Optional

import aiohttp

from monika.core.primitives.jev_primitives import (
    list_to_jev_questions,
    normalize_decisions_questions,
    parse_decisions_json_response,
    parse_jev_response_to_dict,
    schema_to_jev_questions,
)
from monika.infrastructure.database.db import get_session
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError, format_api_error_summary
from monika.infrastructure.network.http_client_factory import HttpClientFactory
from monika.infrastructure.providers.gemini.auth_cooldown import logger
from monika.infrastructure.providers.gemini.client import GeminiProvider


def _is_valid_multimodal_blocks(value: Any) -> bool:
    """Return True when value is a non-empty list of typed content blocks for /v1beta/decisions."""
    return (
        isinstance(value, list)
        and len(value) > 0
        and all(
            isinstance(item, dict) and isinstance(item.get("type"), str) and bool(item["type"].strip())
            for item in value
        )
    )


def _normalize_decision_input(state: Any) -> str | list[dict[str, Any]]:
    """Serialize state into the strict wire format accepted by POST /v1beta/decisions."""
    if state is None:
        raise ValueError("GeminiDecisionProvider requires non-empty input state; failing closed.")
    if isinstance(state, str):
        cleaned = state.strip()
        if not cleaned:
            raise ValueError("GeminiDecisionProvider requires non-empty input string; failing closed.")
        return cleaned
    if _is_valid_multimodal_blocks(state):
        return state
    serialized = json.dumps(state, ensure_ascii=False, sort_keys=True, default=str).strip()
    if not serialized or serialized in ("{}", "[]", '""', "null"):
        raise ValueError("GeminiDecisionProvider serialized empty input state; failing closed.")
    return serialized


class GeminiDecisionProvider(GeminiProvider):
    """Native System One client for Google Gemini Decision 1 (`POST /v1beta/decisions`)."""

    DECISIONS_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
    supports_native_decisions: bool = True
    supports_non_streaming: bool = False

    def __init__(
        self,
        model: str = "gemini-decision-1",
        max_tokens: int = 2048,
        max_tool_turns: int = 1,
        thinking_level: str = "none",
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        confidence_threshold: float = 0.70,
        **kwargs: Any,
    ):
        tier_override = kwargs.pop("gemini_tier", None) or kwargs.pop("tier", None) or "free"
        super().__init__(
            model=model,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level="none",
            settings=settings,
            temperature=temperature,
            gemini_tier=tier_override,
            **kwargs,
        )
        self.thinking_level = "none"
        self.thinking_budget = 0
        self.confidence_threshold = float(confidence_threshold)

    async def system_one(
        self,
        state: Any,
        questions: dict[str, Any] | list[dict[str, Any]],
        timeout: float = 15.0,
        **kwargs: Any,
    ) -> Any:
        """Execute a native closed-set System One evaluation via POST /v1beta/decisions."""
        t0 = time.perf_counter()
        q_map = list_to_jev_questions(questions) if isinstance(questions, list) else questions
        if not isinstance(q_map, dict) or not q_map:
            raise ValueError("GeminiDecisionProvider requires non-empty typed questions; failing closed.")

        normalized_input = _normalize_decision_input(state)
        normalized_q = normalize_decisions_questions(q_map, fold_noul_criteria=True, strict=True)
        payload = {
            "model": self.resolved_model,
            "input": normalized_input,
            "questions": normalized_q,
        }

        task_name = str(kwargs.get("task_name") or getattr(self, "role", None) or "system_one")
        resolved_role = kwargs.get("task_role") or getattr(self, "role", None)
        db_session = kwargs.get("session")
        eff_timeout = max(1.0, float(timeout or 15.0))

        num_free = len(self.free_api_keys) if self.free_api_keys else 0
        max_attempts = min(max(num_free + 2, 2), 6)
        http_session = await HttpClientFactory.get_instance().get_session()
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
                    self._handle_rate_limit_error(api_key, last_err, "system_one", model_name=self.model)
                    continue

            headers = {
                "x-goog-api-key": api_key,
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
            req_timeout = aiohttp.ClientTimeout(total=eff_timeout, connect=min(10.0, eff_timeout))
            try:
                async with asyncio.timeout(eff_timeout):
                    async with http_session.post(
                        self.DECISIONS_URL,
                        headers=headers,
                        json=payload,
                        timeout=req_timeout,
                    ) as resp:
                        raw_text = await resp.text()
                        if resp.status == 200:
                            data = json.loads(raw_text) if raw_text.strip() else {}
                            parsed = parse_decisions_json_response(data, default_model=self.resolved_model)
                            latency_ms = int((time.perf_counter() - t0) * 1000)
                            is_paid = self._is_paid_key(api_key)
                            is_free = not is_paid
                            in_tok = int(getattr(parsed.usage, "input_tokens", 0) or 0)
                            await self._save_token_usage(
                                model_name=self.model,
                                task_name=task_name,
                                input_tokens=in_tok,
                                output_tokens=0,
                                cached_tokens=0,
                                thinking_tokens=0,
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
                            return parsed

                        if resp.status == 429:
                            err = RateLimitError(
                                f"Gemini Decisions API rate limited (429): {format_api_error_summary(429, raw_text)}",
                                body=raw_text,
                                status=429,
                            )
                            last_err = err
                            self._sticky_session_key = None
                            self._handle_rate_limit_error(api_key, err, "system_one", model_name=self.model)
                            continue

                        err = APIStatusError(
                            status=resp.status,
                            message=f"Gemini Decisions API failed ({resp.status}): {format_api_error_summary(resp.status, raw_text)}",
                            body=raw_text,
                            url=self.DECISIONS_URL,
                        )
                        if self._is_forbidden_key_error(err):
                            last_err = err
                            self._mark_key_forbidden(api_key, err, method_name="system_one")
                            continue
                        if self._is_transient_error(err):
                            last_err = err
                            self._handle_rate_limit_error(api_key, err, "system_one", model_name=self.model)
                            continue
                        raise err

            except asyncio.CancelledError:
                raise
            except RateLimitError, APIStatusError:
                raise
            except TimeoutError as exc:
                last_err = exc
                logger.warning(f"Gemini Decisions API timed out for {self.model} after {eff_timeout:.1f}s")
                raise
            except Exception as exc:
                last_err = exc
                if self._is_forbidden_key_error(exc):
                    self._mark_key_forbidden(api_key, exc, method_name="system_one")
                    continue
                if self._is_transient_error(exc):
                    self._handle_rate_limit_error(api_key, exc, "system_one", model_name=self.model)
                    continue
                raise APIStatusError(
                    status=int(getattr(exc, "status", None) or getattr(exc, "status_code", None) or 502),
                    message=f"Gemini Decisions API error for {self.model}: {exc}",
                ) from exc

        if isinstance(last_err, (RateLimitError, APIStatusError)):
            raise last_err
        raise APIStatusError(
            status=502,
            message=f"Gemini Decisions API exhausted key rotation for {self.model}: {last_err}",
            status_name="Bad Gateway",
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
        """Execute native System One classification and return standard Monika dict payload."""
        jev_questions = kwargs.get("jev_questions")
        if isinstance(jev_questions, list):
            jev_questions = list_to_jev_questions(jev_questions)
        elif not jev_questions:
            if not schema:
                logger.debug(f"[{self.model}] Neither jev_questions nor schema provided to classify_json — skipping.")
                return None
            if isinstance(schema, dict) and str(schema.get("type", "")).lower() == "array":
                logger.debug(f"[{self.model}] Decision model does not support top-level array schema — skipping.")
                return None
            jev_questions = schema_to_jev_questions(schema, base_prompt=prompt)

        if not jev_questions:
            return None

        state = kwargs.get("state")
        if state is None:
            if system_prompt and prompt:
                state = f"System Context:\n{system_prompt}\n\nTask:\n{prompt}"
            else:
                state = prompt or system_prompt or ""

        response = await self.system_one(
            state=state,
            questions=jev_questions,
            timeout=float(kwargs.get("timeout", 15.0) or 15.0),
            task_name=kwargs.get("task_name", getattr(self, "role", None) or "classify_json"),
            task_role=kwargs.get("task_role") or getattr(self, "role", None),
            session=kwargs.get("session"),
        )
        result = parse_jev_response_to_dict(
            response,
            schema=schema,
            default_confidence_threshold=self.confidence_threshold,
        )
        min_conf = kwargs.get("min_confidence", self.confidence_threshold)
        if min_conf and float(result.get("_confidence", 1.0)) < float(min_conf):
            if kwargs.get("reject_low_confidence", False):
                logger.info(
                    f"[{self.model}] Decision confidence {result.get('_confidence', 0):.2f} "
                    f"below required {float(min_conf):.2f} — escalating to fallback chain"
                )
                return None
        return result

    async def generate_content(
        self,
        system_prompt: str = "",
        user_message: str = "",
        response_schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        """Support callers (e.g. risk_gate_*) invoking generate_content with jev_questions or schema."""
        if kwargs.get("jev_questions") is not None or response_schema is not None:
            res = await self.classify_json(
                prompt=user_message,
                system_prompt=system_prompt,
                schema=response_schema,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
            return json.dumps(res) if res is not None else None
        raise NotImplementedError(
            f"Model '{self.model}' (Gemini Decision 1) requires jev_questions or response_schema."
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
        raise NotImplementedError(
            f"Model '{self.model}' (Gemini Decision 1) is a pure decision engine and does not support free-text generate()."
        )

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        raise NotImplementedError(f"Model '{self.model}' (Gemini Decision 1) does not support tool-calling loops.")

    async def run_agent(self, *args: Any, **kwargs: Any) -> dict:
        raise NotImplementedError(f"Model '{self.model}' (Gemini Decision 1) does not support run_agent().")

    async def run_agent_from_messages(self, *args: Any, **kwargs: Any) -> dict:
        raise NotImplementedError(
            f"Model '{self.model}' (Gemini Decision 1) does not support run_agent_from_messages()."
        )

    def generate_content_stream(
        self,
        system_prompt: str = "",
        user_message: str = "",
        conversation_history: Optional[list] = None,
        **kwargs: Any,
    ) -> AsyncGenerator[str, Any]:
        raise NotImplementedError(f"Model '{self.model}' (Gemini Decision 1) does not support streaming.")


__all__ = ["GeminiDecisionProvider"]
