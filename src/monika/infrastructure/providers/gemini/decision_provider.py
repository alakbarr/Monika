"""GeminiDecisionProvider: Native Google Gemini Decisions API (/v1beta/decisions) Decision Model client."""

from __future__ import annotations

from collections.abc import AsyncGenerator
import asyncio
import hashlib
import json
import time
from typing import Any, Optional

import aiohttp

from monika.core.primitives.decision_primitives import (
    list_to_decision_questions,
    normalize_decisions_questions,
    parse_decision_response_to_dict,
    parse_decisions_json_response,
    remap_sanitized_decision_answers,
    sanitize_decision_question_map,
    schema_to_decision_questions,
)
from monika.infrastructure.database.db import get_session
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
    GeminiRateLimiter,
    estimate_gemini_payload_tokens,
)
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError, format_api_error_summary
from monika.infrastructure.network.http_client_factory import HttpClientFactory
from monika.infrastructure.providers.gemini.auth_cooldown import (
    execute_with_gemini_lease,
    logger,
    resolve_candidate_keys,
)
from monika.infrastructure.providers.gemini.client import GeminiProvider

_LEGACY_GET_SESSION_COMPAT = get_session


def _is_valid_multimodal_blocks(value: Any) -> bool:
    """Return True when value is a non-empty list of typed content blocks for /v1beta/decisions."""
    if not (
        isinstance(value, list)
        and len(value) > 0
        and all(
            isinstance(item, dict) and isinstance(item.get("type"), str) and bool(item["type"].strip())
            for item in value
        )
    ):
        return False
    for item in value:
        item_type = str(item.get("type") or "").strip().lower()
        if "resolution" in item and item["resolution"] is not None:
            res = str(item["resolution"]).strip().lower()
            if item_type == "image":
                if res not in ("low", "medium", "high", "ultra_high"):
                    raise ValueError(
                        f"Unsupported image resolution '{item['resolution']}'; expected low/medium/high/ultra_high."
                    )
            elif res == "ultra_high":
                raise ValueError(
                    f"Unsupported resolution 'ultra_high' for media type '{item_type}'; ultra_high is image-only."
                )
    return True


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
        if len(state) >= 2:
            spaced: list[dict[str, Any]] = []
            for blk in state:
                if (
                    spaced
                    and spaced[-1].get("type") == "text"
                    and blk.get("type") == "text"
                    and not str(spaced[-1].get("text") or "").endswith("\n")
                ):
                    spaced.append({"type": "text", "text": "\n"})
                spaced.append(blk)
            return spaced
        return state
    serialized = json.dumps(state, ensure_ascii=False, sort_keys=True, default=str).strip()
    if not serialized or serialized in ("{}", "[]", '""', "null"):
        raise ValueError("GeminiDecisionProvider serialized empty input state; failing closed.")
    return serialized


class GeminiDecisionProvider(GeminiProvider):
    """Native Decision Model client for Google Gemini Decision 1 & 2 (`POST /v1beta/decisions`)."""

    DECISIONS_URL = "https://generativelanguage.googleapis.com/v1beta/decisions"
    supports_native_decisions: bool = True
    supports_non_streaming: bool = False

    def __init__(
        self,
        model: str = "gemini-decision-2",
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

    async def decide(
        self,
        state: Any,
        questions: dict[str, Any] | list[dict[str, Any]],
        timeout: float = 20.0,
        **kwargs: Any,
    ) -> Any:
        """Execute a native closed-set Decision Model evaluation via POST /v1beta/decisions."""
        t0 = time.perf_counter()
        q_map = list_to_decision_questions(questions) if isinstance(questions, list) else questions
        if not isinstance(q_map, dict) or not q_map:
            raise ValueError("GeminiDecisionProvider requires non-empty typed questions; failing closed.")

        normalized_input = _normalize_decision_input(state)
        sanitized_q, wire_to_orig = sanitize_decision_question_map(q_map)
        normalized_q = normalize_decisions_questions(sanitized_q, noul_criteria_mode="google_native", strict=True)
        payload = {
            "model": self.resolved_model,
            "input": normalized_input,
            "questions": normalized_q,
        }
        schema_fp = hashlib.sha256(
            json.dumps(normalized_q, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
        ).hexdigest()[:16]
        ens_cfg = (
            (self.settings.get("llm") or {}).get("decision_ensemble", {}) if isinstance(self.settings, dict) else {}
        )
        raw_pacing = ens_cfg.get("payload_qps_pacing_seconds", 1.5) if isinstance(ens_cfg, dict) else 1.5
        payload_pacing = max(0.0, float(raw_pacing if raw_pacing is not None else 1.5))
        raw_multi_pacing = (
            ens_cfg.get("multi_key_payload_qps_pacing_seconds", 0.25) if isinstance(ens_cfg, dict) else 0.25
        )
        multi_pacing = max(0.0, float(raw_multi_pacing if raw_multi_pacing is not None else 0.25))
        raw_min_keys = ens_cfg.get("multi_key_pacing_min_keys", 4) if isinstance(ens_cfg, dict) else 4
        min_keys_for_fast_pacing = max(1, int(raw_min_keys if raw_min_keys is not None else 4))

        task_name = str(kwargs.get("task_name") or getattr(self, "role", None) or "decision")
        resolved_role = kwargs.get("task_role") or getattr(self, "role", None)
        db_session = kwargs.get("session")
        eff_timeout = max(1.0, float(timeout or 20.0))

        rl_cls = GeminiRateLimiter
        candidate_keys, tier, preferred_key = resolve_candidate_keys(self)
        if len(candidate_keys) >= min_keys_for_fast_pacing:
            payload_pacing = min(payload_pacing, multi_pacing)
        est_tokens = estimate_gemini_payload_tokens(payload)
        http_session = await HttpClientFactory.get_instance().get_session()

        async def _attempt(api_key: str, _lease: Any) -> tuple[Any, int, int, int, int]:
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
                            parsed_raw = parse_decisions_json_response(data, default_model=self.resolved_model)
                            parsed = remap_sanitized_decision_answers(parsed_raw, wire_to_orig)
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
                            return (parsed, in_tok, 0, 0, 0)

                        resp_headers = getattr(resp, "headers", None) or {}
                        raw_ra = resp_headers.get("Retry-After") or resp_headers.get("retry-after")
                        parsed_ra: Optional[float] = None
                        if raw_ra:
                            try:
                                parsed_ra = float(raw_ra)
                            except ValueError, TypeError:
                                parsed_ra = None

                        if resp.status == 429:
                            raise RateLimitError(
                                f"Gemini Decisions API rate limited (429): {format_api_error_summary(429, raw_text)}",
                                body=raw_text,
                                retry_after=parsed_ra,
                                status=429,
                            )

                        raise APIStatusError(
                            status=resp.status,
                            message=f"Gemini Decisions API failed ({resp.status}): {format_api_error_summary(resp.status, raw_text)}",
                            body=raw_text,
                            url=self.DECISIONS_URL,
                            retry_after=parsed_ra,
                        )
            except TimeoutError:
                logger.warning(f"Gemini Decisions API timed out for {self.model} after {eff_timeout:.1f}s")
                raise

        parsed, _used_key = await execute_with_gemini_lease(
            provider_obj=self,
            model=self.model,
            candidate_keys=candidate_keys,
            tier=tier,
            estimated_tokens=est_tokens,
            task_role=resolved_role,
            method_name="decide",
            attempt_fn=_attempt,
            rate_limiter_cls=rl_cls,
            preferred_key=preferred_key,
            timeout_seconds=eff_timeout,
            payload_fingerprint=schema_fp,
            payload_pacing_seconds=payload_pacing,
        )
        return parsed

    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[dict]:
        """Execute native Decision Model classification and return standard Monika dict payload."""
        decision_questions = kwargs.get("decision_questions")
        if isinstance(decision_questions, list):
            decision_questions = list_to_decision_questions(decision_questions)
        elif not decision_questions:
            if not schema:
                logger.debug(
                    f"[{self.model}] Neither decision_questions nor schema provided to classify_json — skipping."
                )
                return None
            if isinstance(schema, dict) and str(schema.get("type", "")).lower() == "array":
                logger.debug(f"[{self.model}] Decision model does not support top-level array schema — skipping.")
                return None
            decision_questions = schema_to_decision_questions(schema, base_prompt=prompt)

        if not decision_questions:
            return None

        state = kwargs.get("state")
        if state is None:
            if system_prompt and prompt:
                state = f"System Context:\n{system_prompt}\n\nTask:\n{prompt}"
            else:
                state = prompt or system_prompt or ""

        response = await self.decide(
            state=state,
            questions=decision_questions,
            timeout=float(kwargs.get("timeout", 20.0) or 20.0),
            task_name=kwargs.get("task_name", getattr(self, "role", None) or "classify_json"),
            task_role=kwargs.get("task_role") or getattr(self, "role", None),
            session=kwargs.get("session"),
        )
        result = parse_decision_response_to_dict(
            response,
            schema=schema,
            default_confidence_threshold=self.confidence_threshold,
            primary_keys=kwargs.get("primary_keys"),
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
        """Support callers (e.g. risk_gate_*) invoking generate_content with decision_questions or schema."""
        if kwargs.get("decision_questions") is not None or response_schema is not None:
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
            f"Model '{self.model}' (Gemini Decision 1) requires decision_questions or response_schema."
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
