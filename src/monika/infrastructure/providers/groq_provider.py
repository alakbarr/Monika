"""
GroqProvider — Provider untuk model Groq via OpenAI-compatible API.
Mewarisi semua logika dari OpenAIProvider karena Groq API 100% kompatibel.
"""

import asyncio
import hashlib
import logging
import threading
import time
from typing import Any, ClassVar, Optional

from monika.core.security.log_redactor import mask_credential
from monika.infrastructure.llm.rate_limiting.groq_rate_limiter import GroqRateLimiter, get_api_keys
from monika.infrastructure.llm.rate_limiting.http_retry import APIStatusError, RateLimitError
from monika.infrastructure.providers.openai_provider import OpenAIProvider, validate_provider_base_url

logger = logging.getLogger(__name__)

# NOTE: These aliases map settings.yaml names to Groq API model IDs.
# Validated at startup via run_startup_checks() in main.py.
# If Groq changes model IDs, update here and re-verify.
GROQ_MODEL_ALIASES = {
    # Active production models on Groq
    "groq-gpt-oss-120b": "openai/gpt-oss-120b",
    "groq-gpt-oss-20b": "openai/gpt-oss-20b",
    "groq-qwen3.8-27b": "qwen/qwen3.8-27b",
    "qwen3.8-27b": "qwen/qwen3.8-27b",
    # Backward compatibility / decommissioned model redirects (prevent 404s)
    "groq-compound": "qwen/qwen3.8-27b",
    "groq-compound-mini": "qwen/qwen3.8-27b",
    "groq/compound": "qwen/qwen3.8-27b",
    "groq/compound-mini": "qwen/qwen3.8-27b",
    "groq-qwen3.6-27b": "qwen/qwen3.8-27b",
    "qwen3.6-27b": "qwen/qwen3.8-27b",
    "qwen/qwen3.6-27b": "qwen/qwen3.8-27b",
    # Audio transcription models
    "whisper-large-v3": "whisper-large-v3",
}

_groq_limiter = GroqRateLimiter()


class GroqProvider(OpenAIProvider):
    """
    Provider untuk model Groq.
    Menggunakan OpenAI library karena Groq API kompatibel dengan OpenAI.
    Base URL: https://api.groq.com/openai/v1
    """

    _key_cooldowns: ClassVar[dict[str, float]] = {}
    _key_index: ClassVar[int] = 0
    _client_pool: ClassVar[dict[str, Any]] = {}
    _pool_lock: ClassVar[threading.RLock] = threading.RLock()

    def __init__(
        self,
        model: str,
        max_tokens: int = 2048,
        api_key: Optional[str] = None,
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        **kwargs,
    ):
        actual_model = GROQ_MODEL_ALIASES.get(model, model)
        self._api_keys = [api_key] if api_key else get_api_keys()
        initial_key = self._api_keys[0] if self._api_keys else None
        super().__init__(
            actual_model,
            max_tokens=max_tokens,
            api_key=initial_key,
            settings=settings,
            temperature=temperature,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            provider_name="groq",
            init_client=False,
            resolve_openai_env_key=False,
            **kwargs,
        )
        # ==============================================================================
        # ARCHITECTURAL INVARIANT (DO NOT OVERWRITE OR REMOVE):
        # Do NOT confuse context_window (input history) with max_completion_tokens (output tokens).
        # Models like groq/compound have a 128,000 token context window, but their
        # maximum completion token ceiling is strictly 8,192 tokens.
        # Forcing self.max_tokens = 32000 causes immediate HTTP 400 Bad Request errors on Groq.
        # We respect caller's smaller requests and safely clamp against model capabilities.
        # ==============================================================================
        model_ceiling = getattr(self.capabilities, "max_output_tokens", 8192) or 8192
        self.max_tokens = min(self.max_tokens, model_ceiling)
        self.provider_name = "groq"
        self.api_key = initial_key
        self.client = self._get_client_for_key(initial_key) if initial_key else None

    def set_api_key(self, api_key: str) -> None:
        """Update active API key and underlying client for GroqProvider."""
        super().set_api_key(api_key)
        self.api_key = api_key
        if hasattr(self, "_api_keys") and api_key not in self._api_keys:
            self._api_keys.append(api_key)
        self.client = self._get_client_for_key(api_key)

    def _get_api_key(self) -> Optional[str]:
        if not self._api_keys:
            return None
        now = time.time()
        for _ in range(len(self._api_keys)):
            key = self._api_keys[self.__class__._key_index % len(self._api_keys)]
            self.__class__._key_index += 1
            if self.__class__._key_cooldowns.get(key, 0) < now:
                return key
        return None

    @staticmethod
    def _pool_cache_key(api_key: str) -> str:
        try:
            loop_id = id(asyncio.get_running_loop())
        except RuntimeError:
            loop_id = 0
        key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]
        return f"{loop_id}:{key_hash}"

    def _get_client_for_key(self, api_key: Optional[str]):
        """Mengambil atau membuat AsyncOpenAI client instance per event loop & hashed API key (pooled)."""
        if not api_key:
            return None
        cache_key = self._pool_cache_key(api_key)
        with self.__class__._pool_lock:
            cached = self.__class__._client_pool.get(cache_key)
            if cached is not None:
                return cached
            try:
                from openai import AsyncOpenAI

                groq_cfg = (self.settings or {}).get("llm", {}).get("providers", {}).get("groq", {})
                timeout = float(groq_cfg.get("timeout_seconds", 360.0))
                explicit_retries = self.kwargs.get("max_retries")
                max_retries = int(explicit_retries if explicit_retries is not None else groq_cfg.get("max_retries", 0))
                base_url = validate_provider_base_url(
                    self.kwargs.get("base_url") or groq_cfg.get("base_url") or "https://api.groq.com/openai/v1"
                )
                client = AsyncOpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=max_retries)
                self.__class__._client_pool[cache_key] = client
                return client
            except ImportError:
                logger.warning("OpenAI package not installed for Groq.")
                return None

    def _make_client(self, api_key: str):
        return self._get_client_for_key(api_key)

    @classmethod
    def _is_transient_error(cls, err_str: str) -> bool:
        return any(
            k in err_str
            for k in [
                "429",
                "rate limit",
                "498",
                "502",
                "503",
                "529",
                "bad gateway",
                "service unavailable",
                "flex_tier",
                "capacity",
                "overloaded",
                "temporarily unavailable",
            ]
        )

    @classmethod
    def _handle_rate_limit_error(cls, api_key: str, error: Exception, method_name: str = "generate") -> None:
        """
        Klasifikasi presisi rate limit & error Groq API:
        - Server Overload / 498 Flex Tier / 502 / 503 (30s): Transient capacity issue, coba key lain.
        - RPD/TPD (24h): Hanya jika pesan memuat requests per day / tokens per day / daily limit.
        - RPM / TPM / Burst (parse wait time or default 65s): Default untuk seluruh HTTP 429.
        """
        err_str = str(error).lower()
        is_server_error = any(
            k in err_str
            for k in [
                "498",
                "502",
                "503",
                "529",
                "bad gateway",
                "service unavailable",
                "flex_tier",
                "capacity",
                "overloaded",
                "temporarily unavailable",
            ]
        )
        is_rpd = not is_server_error and any(
            k in err_str
            for k in [
                "requests per day",
                "rpd",
                "tokens per day",
                "tpd",
                "daily limit",
                "daily quota",
                "exceeded your daily",
            ]
        )
        if is_server_error:
            cls._key_cooldowns[api_key] = time.time() + 30.0
            logger.warning(
                f"Groq key server/capacity overload in {method_name} ({mask_credential(api_key)}). Cooldown 30s, trying next key."
            )
        elif is_rpd:
            cls._key_cooldowns[api_key] = time.time() + 86400
            logger.error(
                f"Groq key RPD exhausted in {method_name} ({mask_credential(api_key)}). Cooldown 24h, trying next key."
            )
        else:
            cooldown_sec = 65.0
            import re

            m = re.search(r"try again in ([\d\.]+)s", err_str) or re.search(r"retry after (\d+)", err_str)
            if m:
                try:
                    cooldown_sec = float(m.group(1)) + 2.0
                except ValueError, TypeError:
                    cooldown_sec = 65.0
            cls._key_cooldowns[api_key] = time.time() + cooldown_sec
            logger.warning(
                f"Groq key RPM/TPM hit in {method_name} ({mask_credential(api_key)}). Cooldown {cooldown_sec:.1f}s, trying next key."
            )

    async def generate(
        self,
        prompt: str,
        system: Optional[Any] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        if not self._api_keys:
            logger.error("No Groq API key available.")
            raise APIStatusError(status=401, message="No Groq API key available.", status_name="Unauthorized")
        last_err: Optional[Exception] = None
        for attempt in range(max(1, len(self._api_keys))):
            api_key = self._get_api_key()
            if not api_key:
                raise RateLimitError(f"All Groq API keys are currently cooled down for {self.model}", status=429)
            if not await _groq_limiter.try_acquire(self.model, api_key=api_key):
                logger.warning(f"Groq rate limit for key {mask_credential(api_key)}, trying next key")
                continue

            self.client = self._get_client_for_key(api_key)
            if not self.client:
                raise APIStatusError(
                    status=503, message="Groq OpenAI client unavailable.", status_name="Service Unavailable"
                )

            try:
                return await super().generate(prompt, system, temperature, max_tokens=max_tokens, **kwargs)
            except Exception as e:
                last_err = e
                err_str = str(e).lower()
                if self._is_transient_error(err_str):
                    self._handle_rate_limit_error(api_key, e, "generate")
                    continue
                raise
        if last_err is not None:
            raise RateLimitError(str(last_err), status=429) from last_err
        raise RateLimitError(f"Groq local rate limiter rejected all keys for {self.model}", status=429)

    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[dict]:
        if not self._api_keys:
            logger.error("No Groq API key available.")
            raise APIStatusError(status=401, message="No Groq API key available.", status_name="Unauthorized")
        last_err: Optional[Exception] = None
        for attempt in range(max(1, len(self._api_keys))):
            api_key = self._get_api_key()
            if not api_key:
                raise RateLimitError(f"All Groq API keys are currently cooled down for {self.model}", status=429)
            if not await _groq_limiter.try_acquire(self.model, api_key=api_key):
                logger.warning(f"Groq rate limit for key {mask_credential(api_key)}, trying next key")
                continue
            self.client = self._get_client_for_key(api_key)
            if not self.client:
                raise APIStatusError(
                    status=503, message="Groq OpenAI client unavailable.", status_name="Service Unavailable"
                )
            try:
                return await super().classify_json(
                    prompt, system_prompt, schema, temperature, max_tokens=max_tokens, **kwargs
                )
            except Exception as e:
                last_err = e
                err_str = str(e).lower()
                if self._is_transient_error(err_str):
                    self._handle_rate_limit_error(api_key, e, "classify_json")
                    continue
                raise
        if last_err is not None:
            raise RateLimitError(str(last_err), status=429) from last_err
        raise RateLimitError(f"Groq local rate limiter rejected all keys for {self.model}", status=429)

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: str,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ):
        if not self._api_keys:
            raise RuntimeError("Groq API key not configured (GROQ_API_KEYS missing in environment)")
        for attempt in range(max(1, len(self._api_keys))):
            api_key = self._get_api_key()
            if not api_key:
                raise RuntimeError("No Groq API key available.")
            if not await _groq_limiter.try_acquire(self.model, api_key=api_key):
                logger.warning(f"Groq rate limit for key {mask_credential(api_key)}, trying next key")
                continue
            self.client = self._get_client_for_key(api_key)
            if not self.client:
                continue
            try:
                return await super().run_tool_agent(messages, tools, system_prompt, tool_choice=tool_choice, **kwargs)
            except Exception as e:
                err_str = str(e).lower()
                if self._is_transient_error(err_str):
                    self._handle_rate_limit_error(api_key, e, "run_tool_agent")
                    continue
                raise
        raise RuntimeError(f"Groq all API keys failed or rate-limited for {self.model}")
