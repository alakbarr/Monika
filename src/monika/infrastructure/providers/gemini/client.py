"""GeminiProvider async client delegating to modular Gemini helpers."""

from __future__ import annotations

import os
from typing import Any, ClassVar, Optional

from monika.infrastructure.llm.rate_limiting._payload_pacing import GEMINI_PROVIDER_KEY_COOLDOWNS
from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import (
    GeminiRateLimiter,
    canonical_gemini_model_name,
)
from monika.infrastructure.llm.rate_limiting.streaming import StreamConfig
from monika.infrastructure.providers.base_provider import (
    BaseLLMClient,
    MockResponse,
    extract_and_parse_json,
    resolve_catalog_model_spec,
    resolve_catalog_wire_model,
    resolve_provider_runtime_config,
)
from monika.infrastructure.providers.gemini.auth_cooldown import (
    build_stream_config,
    get_api_key,
    handle_rate_limit_error,
    is_forbidden_key_error,
    is_key_cooling,
    is_paid_key,
    is_transient_error,
    logger,
    mark_key_forbidden,
    set_thinking_budget_and_level,
)
from monika.infrastructure.providers.gemini.request_builder import (
    build_generate_payload,
    build_thinking_config,
    build_tool_agent_payload,
    resolve_recovery_max_tokens,
)
from monika.infrastructure.providers.gemini.tool_transport import execute_tool_agent_loop
from monika.infrastructure.providers.gemini.transport import execute_generate_loop
from monika.infrastructure.providers.gemini_protocol import (
    resolve_gemini_thinking_level,
)


class GeminiProvider(BaseLLMClient):
    """Async REST/SSE client for Google Gemini API."""

    BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
    _key_cooldowns: dict[Any, float] = GEMINI_PROVIDER_KEY_COOLDOWNS
    _cooling_models: dict[str, set[str]] = {}
    _key_index: ClassVar[int] = 0

    def __init__(
        self,
        model: str,
        max_tokens: int = 65536,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        **kwargs,
    ):
        super().__init__(model, max_tokens, max_tool_turns, thinking_level, settings, temperature, **kwargs)
        self.provider_name = "gemini"
        self.resolved_model = resolve_catalog_wire_model("gemini", model, default_model=model)
        self.thinking_level = thinking_level or "none"
        self.resolved_thinking_level = resolve_gemini_thinking_level(self.resolved_model, self.thinking_level)
        self.canonical_model = canonical_gemini_model_name(self.model)
        self.gemini_tier = kwargs.get("gemini_tier") or kwargs.get("tier")
        if not self.gemini_tier:
            spec = resolve_catalog_model_spec(self.model, provider_hint="gemini")
            if spec is not None:
                self.gemini_tier = "free" if spec.pricing.is_free else "paid"
            else:
                low_m = self.model.lower()
                if any(k in low_m for k in ("pro", "argon", "carbon", "neon", "ultra")):
                    self.gemini_tier = "paid"
                else:
                    self.gemini_tier = "free"

        from monika.core.security.credential_vault import vault

        passed_free_keys = kwargs.get("free_api_keys")
        if passed_free_keys is not None:
            self.free_api_keys = list(passed_free_keys)
        else:
            api_keys_raw = vault.get_secret("GEMINI_API_KEYS") or os.getenv("GEMINI_API_KEYS", "")
            self.free_api_keys = [k.strip() for k in api_keys_raw.split(",") if k.strip()]
        gem_cfg = resolve_provider_runtime_config(self.settings, "gemini")
        cfg_api_key = gem_cfg.get("api_key", "") or ""
        paid_key = vault.get_secret("GEMINI_PAID_API_KEY") or os.getenv("GEMINI_PAID_API_KEY")
        if not paid_key:
            paid_key = vault.get_secret("GEMINI_API_KEY") or os.getenv("GEMINI_API_KEY", cfg_api_key)

        self.api_key = kwargs.get("api_key") or cfg_api_key or None
        self.paid_api_key = paid_key
        if self.paid_api_key and self.paid_api_key in self.free_api_keys and len(self.free_api_keys) > 1:
            self.free_api_keys = [k for k in self.free_api_keys if k != self.paid_api_key]

        if not self.free_api_keys and not self.paid_api_key and not self.api_key:
            logger.warning("No Gemini API keys set — Gemini tasks will be skipped")

        from monika.infrastructure.providers.capabilities import EFFORT_TO_BUDGET

        self._thinking_budgets = dict(EFFORT_TO_BUDGET)
        self.thinking_budget = self._thinking_budgets.get(str(self.thinking_level).lower(), 0)

    def set_api_key(self, api_key: str) -> None:
        """Update active API key on this GeminiProvider instance."""
        super().set_api_key(api_key)
        self.api_key = api_key

    @classmethod
    def clear_cooldowns(cls) -> None:
        """Clear all active cooldowns across models and keys."""
        cls._key_cooldowns.clear()
        cls._cooling_models.clear()
        cls._key_index = 0
        GeminiRateLimiter.clear_cooldowns()

    def _is_key_cooling(self, api_key: Optional[str], now: float) -> bool:
        return is_key_cooling(self, api_key, now)

    def _is_paid_key(self, api_key: Optional[str]) -> bool:
        return is_paid_key(self, api_key)

    @classmethod
    def rotate_api_key(cls) -> None:
        """Rotate active key index to the next free API key across all Gemini subclasses."""
        GeminiProvider._key_index += 1

    def _get_api_key(self, sticky: bool = False) -> Optional[str]:
        return get_api_key(self, sticky=sticky)

    @classmethod
    def _is_forbidden_key_error(cls, error: Any) -> bool:
        return is_forbidden_key_error(error)

    def _mark_key_forbidden(self, api_key: str, error: Any, method_name: str = "generate") -> None:
        mark_key_forbidden(self, api_key, error, method_name=method_name)

    @classmethod
    def _is_transient_error(cls, error: Any) -> bool:
        return is_transient_error(error)

    @classmethod
    def _handle_rate_limit_error(
        cls, api_key: str, error: Exception, method_name: str = "generate", model_name: str = ""
    ) -> None:
        handle_rate_limit_error(cls, api_key, error, method_name=method_name, model_name=model_name)

    def _build_stream_config(self) -> StreamConfig:
        return build_stream_config(getattr(self, "settings", None), getattr(self, "thinking_level", None))

    def set_thinking_budget(self, budget: int) -> None:
        """Set thinking budget and resolve corresponding Gemini thinking level."""
        set_thinking_budget_and_level(self, budget)

    def _build_thinking_config(
        self,
        eff_max_tokens: Optional[int] = None,
        thinking_level_override: Optional[str] = None,
        thinking_budget_override: Optional[int] = None,
    ) -> Optional[dict]:
        return build_thinking_config(
            self,
            eff_max_tokens=eff_max_tokens,
            thinking_level_override=thinking_level_override,
            thinking_budget_override=thinking_budget_override,
        )

    def _resolve_recovery_max_tokens(self, requested_max: Optional[int], is_v25: bool) -> int:
        return resolve_recovery_max_tokens(self, requested_max, is_v25)

    async def generate(
        self,
        prompt: str,
        system: Any = "",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        response_schema: Optional[dict] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        if not system and "system_prompt" in kwargs:
            system = kwargs.pop("system_prompt")
        thinking_level_override = kwargs.pop("thinking_level_override", None)
        raw_blocks = kwargs.pop("blocks", None)
        raw_state = kwargs.pop("state", None)
        eff_blocks = (
            raw_blocks
            if isinstance(raw_blocks, (list, tuple))
            else (raw_state if isinstance(raw_state, (list, tuple)) else None)
        )
        payload, eff_max_tokens = build_generate_payload(
            self,
            prompt,
            system,
            temperature,
            max_tokens,
            response_schema,
            thinking_level_override=thinking_level_override,
            blocks=eff_blocks,
        )
        return await execute_generate_loop(self, payload, eff_max_tokens, max_tokens, kwargs)

    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[dict]:
        from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager
        from monika.infrastructure.llm.prompt_tiers import (
            PromptCapacityTier,
            compile_system_prompt_for_capacity,
            resolve_prompt_capacity_tier,
        )

        raw_sys = system_prompt or ""
        tier = resolve_prompt_capacity_tier(
            model_name=self.model,
            provider_name="gemini",
            settings=getattr(self, "settings", None),
            max_tokens=max_tokens,
        )
        if tier == PromptCapacityTier.COMPACT:
            eff_sys = compile_system_prompt_for_capacity(
                raw_sys,
                model_name=self.model,
                provider_name="gemini",
                settings=getattr(self, "settings", None),
                max_tokens=max_tokens,
                tier=tier,
            )
        else:
            eff_sys = CacheBreakpointManager.pad_system_prompt_to_threshold(
                raw_sys,
                model_name=self.model,
                provider_name="gemini",
                task_role=getattr(self, "task_role", None),
                settings=getattr(self, "settings", None),
            )

        base_prompt = prompt if schema else f"{prompt}\n\nRespond with ONLY valid JSON, no markdown, no explanation."
        current_prompt = base_prompt
        is_array_schema = isinstance(schema, dict) and str(schema.get("type", "")).lower() == "array"
        req_keys = (
            [str(k) for k in schema.get("required", [])]
            if isinstance(schema, dict) and isinstance(schema.get("required"), list)
            else []
        )

        call_kwargs = dict(kwargs)
        for attempt in range(2):
            override_tokens = (
                max(int(max_tokens or getattr(self, "max_tokens", 4096) or 4096), 4096) if attempt > 0 else max_tokens
            )
            if attempt > 0 and str(getattr(self, "thinking_level", "none") or "none").lower() not in ("none", "off"):
                call_kwargs.setdefault("thinking_level_override", "none")
            result = await self.generate(
                current_prompt,
                system=eff_sys,
                response_schema=schema,
                temperature=temperature,
                max_tokens=override_tokens,
                **call_kwargs,
            )
            if result is None:
                return None
            parsed = extract_and_parse_json(result) if result else None
            err_reason = ""
            if parsed is not None:
                if is_array_schema and isinstance(parsed, dict):
                    if any(isinstance(parsed.get(k), list) for k in ("items", "results", "data", "classifications")):
                        return parsed
                    err_reason = "Expected JSON array/items payload."
                elif req_keys and isinstance(parsed, dict):
                    missing = [k for k in req_keys if k not in parsed or parsed.get(k) is None]
                    if not missing:
                        return parsed
                    err_reason = f"Missing required schema keys: {missing}."
                else:
                    return parsed
            else:
                err_reason = f"Could not parse valid JSON from output: {str(result)[:200]}"
            logger.warning(f"Gemini classify_json attempt {attempt + 1} failed (schema={bool(schema)}): {err_reason}")
            if attempt == 0:
                current_prompt = (
                    f"{base_prompt}\n\n"
                    f"[TURN FAILURE DIAGNOSTIC — SELF-CORRECTION REQUIRED]\n"
                    f"Root Cause: {err_reason}\n"
                    f"Required: Return ONLY syntactically valid JSON conforming strictly to the requested schema. "
                    f"Populate short required keys FIRST and keep long narrative fields concise (<= 250 words)."
                )
        return None

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: Any,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ) -> MockResponse:
        payload, eff_max_tokens = build_tool_agent_payload(self, messages, tools, system_prompt, tool_choice, kwargs)
        return await execute_tool_agent_loop(self, payload, eff_max_tokens)


__all__ = ["GeminiProvider", "logger"]
