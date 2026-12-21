"""
TypeSafe Decision Provider: Native Decision-Making Engine Adapter.

Integrates TypeSafe's Jev model family (jev-latest, jev-1.13) into Monika's
multi-provider LLM fabric. Unlike generative models, native decision models evaluate unstructured state
against typed questions (Choice, Score, Noul) returning deterministic decisions and
calibrated probabilities in sub-100ms without prose hallucinations.
"""

import asyncio
import logging
import os
import time
from typing import TYPE_CHECKING, Any, Optional, Union

if TYPE_CHECKING:
    from typesafe_sdk import AsyncTypeSafeClient
    from monika.infrastructure.providers.openrouter import OpenRouterProvider

from monika.core.primitives.decision_primitives import (
    list_to_decision_questions,
    normalize_decisions_questions,
    parse_decision_response_to_dict,
    parse_decisions_json_response,
    schema_to_decision_questions,
)
from monika.core.security.credential_vault import vault
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.network.http_client_factory import HttpClientFactory
from monika.infrastructure.providers.base_provider import BaseLLMClient
from monika.infrastructure.providers.capabilities import (
    is_openrouter_native_decision_model,
    normalize_decision_model_alias,
)
from monika.infrastructure.providers.openai_provider import validate_provider_base_url

logger = logging.getLogger("TradingAgent.TypeSafeProvider")


class TypeSafeProvider(BaseLLMClient):
    """
    BaseLLMClient adapter for TypeSafe Decision Model variants.
    Specialized for fast, typed classification, scoring, and boolean decision-making.
    """

    def __init__(
        self,
        model: str = "jev-latest",
        max_tokens: int = 2048,
        max_tool_turns: int = 1,
        thinking_level: str = "none",
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        confidence_threshold: float = 0.70,
        **kwargs: Any,
    ):
        # Normalize model aliases via SSoT helper in capabilities.py
        clean_model = normalize_decision_model_alias(model, strip_openrouter_prefix=True)

        kwargs.setdefault("provider_name", "typesafe")
        super().__init__(
            model=clean_model,
            max_tokens=max_tokens,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            **kwargs,
        )
        self.provider_name = "typesafe"

        # Base URL resolution
        raw_model_lower = (model or "").strip().lower()
        if base_url:
            raw_base = base_url
        elif (
            "openrouter" in raw_model_lower
            or raw_model_lower.startswith(("typesafe/", "google/"))
            or any(k in raw_model_lower for k in ("kev", "liquid", "luna", "mercury"))
        ):
            raw_base = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api")
        else:
            raw_base = os.getenv("TYPESAFE_BASE_URL", "https://api.typesafe.ai")
        self.base_url = validate_provider_base_url(raw_base)

        self.is_openrouter = (
            "openrouter.ai" in (self.base_url or "")
            or "openrouter" in raw_model_lower
            or raw_model_lower.startswith(("typesafe/", "google/"))
            or bool(kwargs.get("use_openrouter", False))
        )

        # API Key resolution (vault first, then env)
        if api_key:
            self.api_key = api_key
        elif self.is_openrouter:
            self.api_key = (
                vault.get_secret("OPENROUTER_API_KEY")
                or vault.get_secret("OPENROUTER_PAID_API_KEY")
                or os.getenv("OPENROUTER_API_KEY")
                or os.getenv("OPENROUTER_PAID_API_KEY")
            )
        else:
            self.api_key = vault.get_secret("TYPESAFE_API_KEY") or os.getenv("TYPESAFE_API_KEY")

        self.temperature: float = float(temperature)
        self.confidence_threshold = confidence_threshold
        self._client: Optional[Any] = None
        self._or_client: Optional[Any] = None
        self._ts_client: Optional[Any] = None

    @property
    def supports_native_decisions(self) -> bool:
        """Return True when this instance uses a native Decision Model endpoint."""
        return (not self.is_openrouter) or is_openrouter_native_decision_model(self.model)

    def _get_openrouter_client(self) -> "OpenRouterProvider":
        """Lazy initialization of OpenRouterProvider for OpenRouter-routed models."""
        if self._or_client is None:
            if self._client is not None:
                return self._client
            from monika.infrastructure.providers.openrouter import OpenRouterProvider

            or_model = normalize_decision_model_alias(self.model, route_typesafe_to_openrouter=True)

            self._or_client = OpenRouterProvider(
                model=or_model,
                max_tokens=self.max_tokens,
                max_tool_turns=self.max_tool_turns,
                thinking_level="none",
                settings=self.settings,
                temperature=self.temperature,
                api_key=self.api_key,
            )
        return self._or_client

    async def _call_openrouter_decisions(self, state: Any, questions: dict, timeout: float = 15.0) -> Any:
        """Invokes OpenRouter's native alpha decisions endpoint (/api/alpha/decisions)."""
        if not self.api_key:
            raise APIStatusError(
                status=401,
                message="OPENROUTER_API_KEY is missing for TypeSafe decisions endpoint.",
                status_name="Unauthorized",
            )

        wire_model = (
            normalize_decision_model_alias(
                self.model or "openai/gpt-6-luna-decisions",
                strip_openrouter_prefix=True,
                route_typesafe_to_openrouter=True,
            )
            or "openai/gpt-6-luna-decisions"
        )
        normalized_q = normalize_decisions_questions(
            questions,
            noul_criteria_mode="google_native" if "gemini-decision" in wire_model.lower() else "preserve",
        )

        payload = {
            "model": wire_model,
            "state": str(state) if not isinstance(state, (str, dict, list)) else state,
            "questions": normalized_q,
        }
        if not (self.api_key and str(self.api_key).strip()):
            raise ValueError("TypeSafeProvider missing API key; failing closed before outbound request.")
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = "https://openrouter.ai/api/alpha/decisions"
        session = await HttpClientFactory.get_instance().get_session()
        async with asyncio.timeout(timeout):
            async with session.post(url, headers=headers, json=payload) as resp:
                if resp.status == 429:
                    text = await resp.text()
                    raise RateLimitError(f"OpenRouter decisions API rate limited (429): {text}", body=text, status=429)
                if resp.status != 200:
                    text = await resp.text()
                    raise APIStatusError(
                        status=resp.status,
                        message=f"OpenRouter decisions API failed ({resp.status}): {text}",
                        body=text,
                        url=url,
                    )
                data = await resp.json()
                return parse_decisions_json_response(data, default_model=self.model)

    def _get_typesafe_client(self) -> "AsyncTypeSafeClient":
        """Lazy initialization of AsyncTypeSafeClient for direct TypeSafe models."""
        if self._ts_client is None:
            if self._client is not None:
                return self._client
            from typesafe_sdk import AsyncTypeSafeClient

            resolved_key = self.api_key or vault.get_secret("TYPESAFE_API_KEY") or os.getenv("TYPESAFE_API_KEY")
            if not resolved_key:
                raise APIStatusError(
                    status=401,
                    message="TYPESAFE_API_KEY not configured in vault, environment, or settings",
                    status_name="Unauthorized",
                )
            self._ts_client = AsyncTypeSafeClient(api_key=resolved_key, base_url=self.base_url)
        return self._ts_client

    def _get_client(self) -> Union["OpenRouterProvider", "AsyncTypeSafeClient"]:
        """Lazy initialization of client (OpenRouterProvider for OpenRouter, or AsyncTypeSafeClient for TypeSafe direct)."""
        if self.is_openrouter:
            return self._get_openrouter_client()
        return self._get_typesafe_client()

    async def decide(self, state: Any, questions: dict, timeout: float = 15.0, **kwargs: Any) -> Any:
        """Execute a native closed-set Decision Model evaluation via TypeSafe SDK or OpenRouter Decisions."""
        if self.is_openrouter and self.supports_native_decisions:
            return await self._call_openrouter_decisions(state=state, questions=questions, timeout=timeout)
        if self.is_openrouter:
            raise NotImplementedError(
                f"Model '{self.model}' is routed via OpenRouter JSON mode and does not support native decide(). "
                "Use classify_json() instead."
            )
        client = self._get_typesafe_client()
        # External typesafe_sdk v0.6.0 method name
        return await client.system_one(
            state=state, questions=questions, model=kwargs.get("model", self.model), timeout=timeout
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
        """
        Executes Decision Model evaluation using typed decision questions or OpenRouter completion.
        Accepts explicit `decision_questions` in kwargs or automatically translates JSON Schema.
        """
        if self.is_openrouter and self.supports_native_decisions:
            t0 = time.perf_counter()
            decision_questions = kwargs.get("decision_questions")
            if isinstance(decision_questions, list):
                decision_questions = list_to_decision_questions(decision_questions)
            elif not decision_questions:
                if not schema:
                    logger.warning(f"[{self.model}] Neither decision_questions nor schema provided to classify_json")
                    return None
                if schema.get("type") == "array":
                    return None
                decision_questions = schema_to_decision_questions(schema, base_prompt=prompt)

            if not decision_questions:
                return None

            state = kwargs.get("state")
            if state is None:
                if system_prompt:
                    state = f"System Context:\n{system_prompt}\n\nTask:\n{prompt}"
                else:
                    state = prompt

            task_name = kwargs.get("task_name", self.role or "classify_json")
            try:
                response = await self._call_openrouter_decisions(
                    state=state, questions=decision_questions, timeout=kwargs.get("timeout", 15.0)
                )
                latency_ms = int((time.perf_counter() - t0) * 1000)
                input_tokens = int(getattr(response.usage, "input_tokens", 0) or 0)
                output_tokens = int(getattr(response.usage, "output_tokens", 0) or 0)
                cached_tokens = getattr(response.usage, "cached_tokens", 0) or 0
                pt_details = getattr(response.usage, "prompt_tokens_details", None)
                if not cached_tokens and pt_details is not None:
                    cached_tokens = getattr(pt_details, "cached_tokens", 0) or 0
                await self._save_token_usage(
                    model_name=self.model,
                    task_name=task_name,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cached_tokens=cached_tokens,
                    task_role=getattr(self, "role", None) or kwargs.get("task_role"),
                    subsystem=getattr(self, "subsystem", None),
                    symbol=getattr(self, "symbol", None),
                    cycle_id=getattr(self, "cycle_id", None),
                    execution_time_ms=latency_ms,
                    session=kwargs.get("session"),
                )
                return parse_decision_response_to_dict(
                    response,
                    schema=schema,
                    default_confidence_threshold=self.confidence_threshold,
                    primary_keys=kwargs.get("primary_keys"),
                )
            except RateLimitError, APIStatusError:
                raise
            except Exception as e:
                logger.error(f"[{self.model}] OpenRouter decisions failed: {e}")
                raise APIStatusError(
                    status=int(getattr(e, "status", None) or getattr(e, "status_code", None) or 502),
                    message=f"OpenRouter decisions failed: {e}",
                ) from e

        if self.is_openrouter:
            or_client = self._get_openrouter_client()
            decision_questions = kwargs.get("decision_questions")
            if decision_questions and not schema:
                from monika.core.primitives.decision_primitives import decision_questions_to_schema

                if isinstance(decision_questions, list):
                    decision_questions = list_to_decision_questions(decision_questions)
                schema = decision_questions_to_schema(decision_questions, zero_based_score=True)
            state = kwargs.get("state")
            final_prompt = prompt
            if state and not prompt:
                final_prompt = str(state)
            elif state and prompt and str(state) not in prompt:
                final_prompt = f"{prompt}\n\nContext:\n{state}"
            return await or_client.classify_json(
                prompt=final_prompt,
                system_prompt=system_prompt,
                schema=schema,
                temperature=temperature if temperature is not None else self.temperature,
                max_tokens=max_tokens if max_tokens is not None else self.max_tokens,
                **kwargs,
            )

        t0 = time.perf_counter()
        client = self._get_typesafe_client()

        # 1. Resolve Questions: explicit decision primitives or schema-converted
        decision_questions = kwargs.get("decision_questions")
        if isinstance(decision_questions, list):
            decision_questions = list_to_decision_questions(decision_questions)
        elif not decision_questions:
            if not schema:
                logger.warning(f"[{self.model}] Neither decision_questions nor schema provided to classify_json")
                return None
            if schema.get("type") == "array":
                logger.debug(
                    f"[{self.model}] TypeSafe Decision Model does not support array schemas directly in classify_json. "
                    f"Returning None to trigger failover to next fallback."
                )
                return None
            decision_questions = schema_to_decision_questions(schema, base_prompt=prompt)

        if not decision_questions:
            logger.warning(f"[{self.model}] No questions could be resolved for schema: {schema}")
            return None

        # 2. Resolve State: explicit structured state or prompt/system text
        state = kwargs.get("state")
        if state is None:
            if system_prompt:
                state = f"System Context:\n{system_prompt}\n\nTask:\n{prompt}"
            else:
                state = prompt

        task_name = kwargs.get("task_name", self.role or "classify_json")
        session = kwargs.get("session")

        try:
            # 3. Invoke TypeSafe Decision API (External typesafe_sdk v0.6.0 method name)
            response = await client.system_one(
                state=state, questions=decision_questions, model=self.model, timeout=kwargs.get("timeout", 15.0)
            )

            latency_ms = int((time.perf_counter() - t0) * 1000)

            # 4. Token & Cost Logging
            input_tokens = int(getattr(response.usage, "input_tokens", 0) or 0)
            output_tokens = int(getattr(response.usage, "output_tokens", 0) or 0)
            cached_tokens = getattr(response.usage, "cached_tokens", 0) or 0
            pt_details = getattr(response.usage, "prompt_tokens_details", None)
            if not cached_tokens and pt_details is not None:
                cached_tokens = getattr(pt_details, "cached_tokens", 0) or 0

            await self._save_token_usage(
                model_name=self.model,
                task_name=task_name,
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                cached_tokens=cached_tokens,
                session=session,
                task_role=self.role,
                subsystem=self.subsystem,
                symbol=self.symbol,
                cycle_id=self.cycle_id,
                execution_time_ms=latency_ms,
                status="success",
            )

            # 5. Transform DecisionResponse to standard dict
            result = parse_decision_response_to_dict(
                response,
                schema=schema,
                default_confidence_threshold=self.confidence_threshold,
                primary_keys=kwargs.get("primary_keys"),
            )

            # Check confidence gating if requested
            min_conf = kwargs.get("min_confidence", self.confidence_threshold)
            if min_conf and result.get("_confidence", 1.0) < min_conf:
                if kwargs.get("reject_low_confidence", False):
                    logger.info(
                        f"[{self.model}] Decision confidence {result.get('_confidence', 0):.2f} "
                        f"below required {min_conf:.2f} — escalating to fallback chain"
                    )
                    return None

            return result

        except RateLimitError, APIStatusError:
            raise
        except Exception as e:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            logger.warning(f"[{self.model}] TypeSafe decision evaluation failed ({latency_ms}ms): {e}")
            await self._save_token_usage(
                model_name=self.model,
                task_name=task_name,
                input_tokens=0,
                output_tokens=0,
                session=session,
                task_role=self.role,
                subsystem=self.subsystem,
                symbol=self.symbol,
                cycle_id=self.cycle_id,
                execution_time_ms=latency_ms,
                status=f"error: {str(e)[:100]}",
            )
            raise APIStatusError(
                status=int(getattr(e, "status", None) or getattr(e, "status_code", None) or 502),
                message=f"TypeSafe decision evaluation failed: {e}",
            ) from e

    async def generate(
        self,
        prompt: str,
        system: str = "",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        """TypeSafe is a Decision Model adapter and does not generate free text."""
        raise NotImplementedError(
            f"Model '{self.model}' (TypeSafe) is a decision engine and does not support free-text generation. "
            "Use classify_json() for structured evaluation."
        )

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ) -> Any:
        """TypeSafe does not support tool-calling agent loops."""
        raise NotImplementedError(f"Model '{self.model}' (TypeSafe) does not support tool-calling loops.")

    async def ping(self) -> bool:
        """Pings TypeSafe or OpenRouter Decision endpoint with a minimal test evaluation."""
        try:
            from monika.core.primitives.decision_primitives import Noul

            if self.supports_native_decisions:
                res = await self.decide(
                    state="Health check",
                    questions={"status": Noul(instructions="Is system alive?")},
                    timeout=5.0,
                )
                return bool(res and res.answers)
            res = await self.classify_json(
                prompt="Health check",
                schema={"type": "object", "properties": {"status": {"type": "boolean"}}},
                timeout=5.0,
            )
            return isinstance(res, dict)
        except Exception as e:
            logger.warning(f"[{self.model}] TypeSafe ping failed: {e}")
            return False
