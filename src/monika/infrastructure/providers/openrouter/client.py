"""OpenRouterProvider implementation with multi-key rotation and shared failover execution."""

import asyncio
import hashlib
import json
import logging
import os
import sys
import threading
import time
from typing import Any, Awaitable, Callable, ClassVar, NoReturn, Optional, TypeVar

from monika.core.security.log_redactor import mask_credential
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError
from monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter import (
    OpenRouterRateLimiter,
    get_all_keys,
    get_free_keys,
    get_paid_key,
    is_free_tier_model,
)
from monika.infrastructure.providers.base_provider import (
    resolve_catalog_wire_model,
    resolve_provider_runtime_config,
)
from monika.infrastructure.providers.openai_provider import OpenAIProvider, validate_provider_base_url
from monika.infrastructure.providers.openrouter.routing import (
    apply_provider_routing,
    apply_reasoning_params,
    handle_rate_limit_error,
    is_transient_or_upstream_error,
    raise_from_openrouter_error,
)

logger = logging.getLogger("TradingAgent.OpenRouterProvider")
_openrouter_limiter = OpenRouterRateLimiter()
_FACADE_MODULE = "monika.infrastructure.providers.openrouter"
_T = TypeVar("_T")


def _facade_attr(name: str, default: Any) -> Any:
    mod = sys.modules.get(_FACADE_MODULE)
    return getattr(mod, name, default) if mod is not None else default


class OpenRouterProvider(OpenAIProvider):
    """
    Provider untuk OpenRouter API (https://openrouter.ai/api/v1).
    Mendukung routing model multi-vendor, tool calling, structured JSON outputs,
    reasoning effort, prompt caching, dan Multi-Key Rotation (Free vs Paid Tier).
    """

    _model_key_cooldowns: ClassVar[dict[tuple[str, str], float]] = {}
    _key_cooldowns: ClassVar[dict[str, float]] = {}
    _key_index: ClassVar[int] = 0
    _client_pool: ClassVar[dict[str, Any]] = {}
    _pool_lock: ClassVar[threading.RLock] = threading.RLock()

    def __init__(
        self,
        model: str,
        max_tokens: int = 2048,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        api_key: Optional[str] = None,
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        **kwargs,
    ):
        resolved_model = resolve_catalog_wire_model("openrouter", model, default_model=model)
        self.raw_model_name = model
        self.is_free = is_free_tier_model(self.raw_model_name) or is_free_tier_model(resolved_model)

        paid_key_env = get_paid_key()
        free_keys_env = get_free_keys()
        all_keys_env = get_all_keys()

        if api_key and (self.is_free or api_key not in free_keys_env):
            self._paid_key = api_key
            self._free_keys = [api_key]
            self._all_keys = [api_key]
            initial_key = api_key
        else:
            self._paid_key = paid_key_env
            self._free_keys = free_keys_env
            self._all_keys = all_keys_env
            if self.is_free:
                initial_key = self._all_keys[0] if self._all_keys else (api_key or "dummy_key")
            else:
                initial_key = self._paid_key or (self._all_keys[0] if self._all_keys else (api_key or "dummy_key"))

        super().__init__(
            model=resolved_model,
            max_tokens=max_tokens,
            api_key=initial_key,
            settings=settings,
            temperature=temperature,
            provider_name="openrouter",
            init_client=False,
            resolve_openai_env_key=False,
            **kwargs,
        )
        self.provider_name = "openrouter"
        self.model = resolved_model
        self.max_tool_turns = max_tool_turns
        self.thinking_level = thinking_level
        self.client = self._get_client_for_key(initial_key)

    @staticmethod
    def _pool_cache_key(api_key: str, base_url: str = "") -> str:
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            loop_id = 0
        url_hash = hashlib.sha256(base_url.strip().rstrip("/").encode("utf-8")).hexdigest()[:12]
        key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
        return f"{loop_id}:{url_hash}:{key_hash}"

    def _get_client_for_key(self, api_key: str):
        """Reuse cached AsyncOpenAI client instance per event loop, endpoint, and hashed API key."""
        if not api_key:
            return None
        or_cfg = resolve_provider_runtime_config(self.settings, "openrouter")
        base_url = validate_provider_base_url(
            self.kwargs.get("base_url")
            or os.getenv("OPENROUTER_BASE_URL")
            or or_cfg.get("base_url")
            or "https://openrouter.ai/api/v1"
        )
        cache_key = self._pool_cache_key(api_key, base_url)
        with self.__class__._pool_lock:
            cached = self.__class__._client_pool.get(cache_key)
            if cached is not None:
                return cached
            try:
                from openai import AsyncOpenAI

                timeout_sec = float(or_cfg.get("timeout_seconds", 360.0))
                explicit_retries = self.kwargs.get("max_retries")
                max_retries = int(explicit_retries if explicit_retries is not None else or_cfg.get("max_retries", 0))
                client = AsyncOpenAI(
                    api_key=api_key,
                    base_url=base_url,
                    timeout=timeout_sec,
                    max_retries=max_retries,
                    default_headers={
                        "HTTP-Referer": "https://monika.local",
                        "X-Title": "Monika MT5 Trading Agent",
                        "X-Session-ID": "tradeagent_live_session",
                    },
                )
                self.__class__._client_pool[cache_key] = client
                return client
            except ImportError:
                logger.warning("OpenAI package not installed. Run `pip install openai`.")
                return None

    def _is_key_in_cooldown(self, api_key: str) -> bool:
        """Check whether api_key is currently in cooldown for this model or globally."""
        now = time.time()
        if self.__class__._key_cooldowns.get(api_key, 0) > now:
            return True
        if self.__class__._model_key_cooldowns.get((api_key, self.model), 0) > now:
            return True
        if (
            getattr(self, "raw_model_name", None)
            and self.__class__._model_key_cooldowns.get((api_key, self.raw_model_name), 0) > now
        ):
            return True
        return False

    def _get_api_key(self) -> Optional[str]:
        """Select valid API key respecting free/paid tier isolation and cooldowns."""
        if not self.is_free:
            paid_key = self._paid_key or self.api_key
            if not paid_key:
                logger.error(
                    f"[OpenRouter] Paid OpenRouter model '{self.model}' requested but no paid API key configured."
                )
                return None
            if self._is_key_in_cooldown(paid_key):
                exp = max(
                    self.__class__._key_cooldowns.get(paid_key, 0),
                    self.__class__._model_key_cooldowns.get((paid_key, self.model), 0),
                    self.__class__._model_key_cooldowns.get((paid_key, getattr(self, "raw_model_name", self.model)), 0),
                )
                logger.warning(
                    f"[OpenRouter] Paid OpenRouter key for model '{self.model}' is currently in cooldown until {exp:.0f}."
                )
                return None
            return paid_key

        keys_pool = self._all_keys
        if not keys_pool:
            return self.api_key if self.api_key else None

        for _ in range(len(keys_pool)):
            key = keys_pool[self.__class__._key_index % len(keys_pool)]
            self.__class__._key_index += 1
            if not self._is_key_in_cooldown(key):
                return key

        logger.warning(
            f"[OpenRouter] All {len(keys_pool)} OpenRouter keys for free model '{self.model}' are in cooldown."
        )
        return None

    def set_thinking_budget(self, budget: int) -> None:
        """Set quantized thinking token budget and synchronize OpenRouter reasoning effort level."""
        from monika.infrastructure.llm.adaptive_thinking import QuantizedThinkingAllocator

        if budget <= 0:
            self.thinking_budget = 0
            self.thinking_level = "none"
            return

        quantized = QuantizedThinkingAllocator.quantize(budget)
        self.thinking_budget = quantized
        if quantized >= 24000:
            self.thinking_level = "max"
        elif quantized >= 13000:
            self.thinking_level = "xhigh"
        elif quantized >= 7000:
            self.thinking_level = "high"
        elif budget >= 2500 and quantized >= 2500:
            self.thinking_level = "medium"
        else:
            self.thinking_level = "low"

    def _apply_reasoning_params(
        self,
        kwargs: dict,
        *,
        thinking_level_override: Optional[str] = None,
        thinking_budget_override: Optional[int] = None,
    ) -> None:
        apply_reasoning_params(
            self,
            kwargs,
            thinking_level_override=thinking_level_override,
            thinking_budget_override=thinking_budget_override,
        )

    def _apply_provider_routing(self, kwargs: dict) -> None:
        apply_provider_routing(self, kwargs)

    @classmethod
    def reset_cooldowns(cls, api_key: Optional[str] = None, model: Optional[str] = None) -> int:
        """Reset cooldown status for all or selected key/model pairs."""
        cleared = 0
        if api_key and model:
            if (api_key, model) in cls._model_key_cooldowns:
                del cls._model_key_cooldowns[(api_key, model)]
                cleared += 1
            logger.info(f"[OpenRouter] Cooldown reset for key ({mask_credential(api_key)}) and model ({model}).")
            return cleared

        if api_key and not model:
            if api_key in cls._key_cooldowns:
                del cls._key_cooldowns[api_key]
                cleared += 1
            to_delete = [k for k in cls._model_key_cooldowns if k[0] == api_key]
            for k in to_delete:
                del cls._model_key_cooldowns[k]
                cleared += 1
            logger.info(
                f"[OpenRouter] Cooldown reset for key ({mask_credential(api_key)}) across all models ({cleared} entries)."
            )
            return cleared

        if model and not api_key:
            to_delete = [k for k in cls._model_key_cooldowns if k[1] == model]
            for k in to_delete:
                del cls._model_key_cooldowns[k]
                cleared += 1
            logger.info(f"[OpenRouter] Cooldown reset for model ({model}) across all keys ({cleared} entries).")
            return cleared

        cleared = len(cls._key_cooldowns) + len(cls._model_key_cooldowns)
        cls._key_cooldowns.clear()
        cls._model_key_cooldowns.clear()
        cls._key_index = 0
        logger.info(f"[OpenRouter] All OpenRouter key cooldowns cleared ({cleared} entries freed).")
        return cleared

    @classmethod
    def get_cooldown_status(cls) -> dict[str, float]:
        """Return remaining active cooldown seconds per key and model."""
        now = time.time()
        status: dict[str, float] = {}
        for k, exp in cls._key_cooldowns.items():
            if exp > now:
                status[f"{mask_credential(k)}:*"] = max(0.0, exp - now)
        for (k, m), exp in cls._model_key_cooldowns.items():
            if exp > now:
                status[f"{mask_credential(k)}:{m}"] = max(0.0, exp - now)
        return status

    @classmethod
    def _handle_rate_limit_error(
        cls, api_key: str, error: Exception, method_name: str, model: Optional[str] = None
    ) -> bool:
        return handle_rate_limit_error(cls, api_key, error, method_name, model=model)

    @staticmethod
    def _is_transient_or_upstream_error(err_str: str) -> bool:
        return is_transient_or_upstream_error(err_str)

    def _raise_from_openrouter_error(self, exc: Exception, err_str: str) -> NoReturn:
        raise_from_openrouter_error(exc, err_str)

    async def _execute_with_key_rotation(
        self,
        method_name: str,
        call_fn: Callable[[], Awaitable[_T]],
        *,
        log_paid_402: bool = False,
        exhausted_suffix: str = "No valid API key or available quota",
    ) -> _T:
        attempts = max(1, len(self._all_keys)) if self.is_free else 1
        last_err: Optional[Exception] = None
        limiter = _facade_attr("_openrouter_limiter", _openrouter_limiter)
        for _ in range(attempts):
            api_key = self._get_api_key()
            if not api_key:
                break
            if not await limiter.try_acquire(self.model, api_key=api_key):
                logger.warning(f"[OpenRouter] Rate limiter reject for key {mask_credential(api_key)}, trying next key")
                continue
            self.client = self._get_client_for_key(api_key)
            if not self.client:
                continue

            try:
                return await call_fn()
            except Exception as e:
                last_err = e
                err_str = str(e).lower()
                if self._is_transient_or_upstream_error(err_str):
                    should_rotate = self._handle_rate_limit_error(api_key, e, method_name, self.model)
                    if self.is_free and should_rotate:
                        continue
                    self._raise_from_openrouter_error(e, err_str)
                if "402" in err_str or "insufficient credits" in err_str:
                    if self.is_free:
                        should_rotate = self._handle_rate_limit_error(api_key, e, method_name, self.model)
                        if should_rotate:
                            continue
                    elif log_paid_402:
                        logger.warning(
                            f"[OpenRouter] 402 billing error in {method_name} on paid model '{self.model}'. Fail-fast to fallback."
                        )
                    self._raise_from_openrouter_error(e, err_str)
                raise

        if last_err is not None:
            self._raise_from_openrouter_error(last_err, str(last_err).lower())
        raise APIStatusError(
            503,
            f"[OpenRouter] {exhausted_suffix} for model '{self.model}'",
            status_name="Service Unavailable",
        )

    async def generate(
        self,
        prompt: str,
        system: Optional[Any] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        return await self._execute_with_key_rotation(
            "generate",
            lambda: super(OpenRouterProvider, self).generate(
                prompt, system, temperature, max_tokens=max_tokens, **kwargs
            ),
            log_paid_402=True,
        )

    async def generate_content(
        self,
        system_prompt: str = "",
        user_message: str = "",
        response_schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        return await self._execute_with_key_rotation(
            "generate_content",
            lambda: super(OpenRouterProvider, self).generate_content(
                system_prompt, user_message, response_schema, temperature, max_tokens, **kwargs
            ),
            log_paid_402=True,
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
        decision_questions = kwargs.get("decision_questions")
        if decision_questions and not schema:
            from monika.core.primitives.decision_primitives import (
                decision_questions_to_schema,
                list_to_decision_questions,
            )

            if isinstance(decision_questions, list):
                decision_questions = list_to_decision_questions(decision_questions)
            schema = decision_questions_to_schema(decision_questions, zero_based_score=True)
            state = kwargs.get("state")
            if not prompt and state:
                state_str = json.dumps(state, default=str)
                prompt = f"Evaluate the market/position state against the specified schema:\n{state_str}"

        return await self._execute_with_key_rotation(
            "classify_json",
            lambda: super(OpenRouterProvider, self).classify_json(
                prompt, system_prompt, schema, temperature, max_tokens=max_tokens, **kwargs
            ),
        )

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ):
        return await self._execute_with_key_rotation(
            "run_tool_agent",
            lambda: super(OpenRouterProvider, self).run_tool_agent(
                messages, tools, system_prompt, tool_choice=tool_choice, **kwargs
            ),
            exhausted_suffix="All API keys failed or rate-limited",
        )


__all__ = ["OpenRouterProvider", "_openrouter_limiter"]
