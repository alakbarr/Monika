# ==============================================================================
# File: infrastructure/providers/antigravity_provider.py
# ==============================================================================

"""
AntigravityProvider — Dedicated client for Monika's local Google Antigravity ACP bridge.

Subclasses OpenAIProvider so `is_subclass_provider` is True: upstream 429/401/403/504
and transport exceptions propagate directly to FallbackClientWrapper for deterministic
immediate failover instead of being silently swallowed or delayed by retry loops.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
import logging
import os
from typing import Any, Optional
import weakref

from monika.core.config.antigravity_spec import validate_profile_id
from monika.infrastructure.auth import antigravity_bridge as _antigravity_bridge
from monika.infrastructure.auth.antigravity_bridge import DEFAULT_ANTIGRAVITY_PROXY_URL
from monika.infrastructure.providers.base_provider import (
    resolve_catalog_wire_model,
    resolve_provider_runtime_config,
)
from monika.infrastructure.providers.circuit_breaker import HOT_PATH_ROLES
from monika.infrastructure.providers.openai_provider import OpenAIProvider

logger = logging.getLogger("TradingAgent.AntigravityProvider")

_SENTINEL_BRIDGE_TOKEN = "antigravity_local_token"
_HELD_ANTIGRAVITY_SLOTS: ContextVar[frozenset[tuple[str, str]]] = ContextVar(
    "_held_antigravity_slots", default=frozenset()
)
_PROFILE_SEMAPHORES: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str], asyncio.Semaphore]] = (
    weakref.WeakKeyDictionary()
)


class AntigravityProvider(OpenAIProvider):
    """OpenAI-compatible client targeting the local hardened Antigravity ACP bridge."""

    provider_name: str = "antigravity"
    _allow_openai_env_fallback: bool = False
    _propagate_classify_errors: bool = True
    supports_non_streaming: bool = False
    supports_transport_slot: bool = True

    def __init__(
        self,
        model: str,
        max_tokens: int = 8192,
        api_key: Optional[str] = None,
        settings: Optional[dict] = None,
        temperature: float = 0.0,
        max_tool_turns: int = 15,
        thinking_level: str = "none",
        profile_id: str = "default",
        antigravity_auth_method: str = "oauth-personal",
        **kwargs: Any,
    ):
        self.profile_id = validate_profile_id(profile_id)
        self.antigravity_auth_method = antigravity_auth_method
        self._v3_verified: bool = self.profile_id == "default"

        provider_cfg = resolve_provider_runtime_config(settings, "antigravity")
        resolved_base_url = kwargs.get("base_url") or provider_cfg.get("base_url") or DEFAULT_ANTIGRAVITY_PROXY_URL
        cleaned_key = str(api_key).strip() if api_key else ""
        self._explicit_api_key = bool(cleaned_key and cleaned_key != _SENTINEL_BRIDGE_TOKEN)
        resolved_token = (
            cleaned_key
            if self._explicit_api_key
            else (_antigravity_bridge.get_antigravity_bridge_token() or _SENTINEL_BRIDGE_TOKEN)
        )

        init_kwargs = dict(kwargs)
        init_kwargs["provider_name"] = "antigravity"
        init_kwargs["base_url"] = resolved_base_url
        init_kwargs.setdefault("max_retries", provider_cfg.get("max_retries", 0))
        existing_headers = dict(init_kwargs.get("default_headers") or {})
        existing_headers["X-Monika-Antigravity-Profile"] = self.profile_id
        init_kwargs["default_headers"] = existing_headers

        self.raw_model_name = model
        resolved_model = resolve_catalog_wire_model("antigravity", model, default_model=model)
        if resolved_model.lower().endswith("-antigravity"):
            resolved_model = resolved_model[: -len("-antigravity")]

        super().__init__(
            model=resolved_model,
            max_tokens=max_tokens,
            api_key=resolved_token,
            max_tool_turns=max_tool_turns,
            thinking_level=thinking_level,
            settings=settings,
            temperature=temperature,
            **init_kwargs,
        )
        self.provider_name = "antigravity"
        self._prompt_cache_key_supported = False
        raw_conc = provider_cfg.get("max_concurrent")
        if raw_conc is None:
            raw_conc = os.environ.get("ANTIGRAVITY_MAX_CONCURRENT", 2)
        self._max_concurrent = max(1, min(4, int(raw_conc)))
        self._timeout_seconds = float(provider_cfg.get("timeout_seconds", 600.0) or 600.0)

    @classmethod
    def get_profile_semaphore(
        cls,
        base_url: str,
        profile_id: str,
        max_concurrent: int = 2,
    ) -> asyncio.Semaphore:
        """Return an event-loop-scoped semaphore coordinating concurrent Antigravity bridge turns."""
        loop = asyncio.get_running_loop()
        limit = max(1, min(4, int(max_concurrent)))
        loop_map = _PROFILE_SEMAPHORES.setdefault(loop, {})
        key = (str(base_url or DEFAULT_ANTIGRAVITY_PROXY_URL).rstrip("/"), str(profile_id or "default"))
        sem = loop_map.get(key)
        if sem is None:
            sem = asyncio.Semaphore(limit)
            loop_map[key] = sem
        return sem

    @asynccontextmanager
    async def acquire_transport_slot(self, queue_timeout: Optional[float] = None):
        """Acquire one per-HTTP-turn bridge permit with re-entrant ContextVar guard."""
        key = (str(self._configured_base_url or DEFAULT_ANTIGRAVITY_PROXY_URL).rstrip("/"), self.profile_id)
        held = _HELD_ANTIGRAVITY_SLOTS.get()
        if key in held:
            yield
            return
        sem = self.get_profile_semaphore(key[0], key[1], self._max_concurrent)
        eff_wait = max(1.0, float(queue_timeout)) if queue_timeout is not None else max(600.0, self._timeout_seconds)
        await asyncio.wait_for(sem.acquire(), timeout=eff_wait)
        token = _HELD_ANTIGRAVITY_SLOTS.set(held | {key})
        try:
            yield
        finally:
            _HELD_ANTIGRAVITY_SLOTS.reset(token)
            sem.release()

    def _should_inject_hot_path_wait_header(self) -> bool:
        role_name = str(getattr(self, "role", "") or "")
        thinking = str(getattr(self, "thinking_level", "none") or "none").strip().lower()
        return role_name in HOT_PATH_ROLES and thinking in ("none", "off", "")

    def _get_provider_name(self) -> str:
        return "antigravity"

    def _refresh_local_bridge_token(self) -> None:
        """Pick up rotated per-boot `.bridge_token` transparently after a local bridge restart."""
        if self._explicit_api_key:
            return
        latest = _antigravity_bridge.get_antigravity_bridge_token()
        if latest and latest != self.api_key:
            self.set_api_key(latest)

    async def _ensure_v3_bridge_if_named(self) -> None:
        """Fail closed if a non-default profile encounters a stale pre-v3.0.0 bridge."""
        if self._v3_verified:
            return
        health = await asyncio.to_thread(
            _antigravity_bridge.check_antigravity_bridge_health,
            self._configured_base_url,
            1.5,
        )
        if health.get("running"):
            raw_ver = str(health.get("version") or "0.0.0")
            parts = tuple(int(p) for p in raw_ver.split(".")[:3] if p.isdigit())
            if parts < (3, 0, 0):
                raise RuntimeError(
                    f"Antigravity bridge v3.0.0+ required for isolated profile '{self.profile_id}' (found {raw_ver})"
                )
        self._v3_verified = True

    def _prepare_request_kwargs(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        """Inject bounded hot-path queue wait header (`X-Monika-Busy-Wait-Sec: 5`) for zero-thinking hot-path roles."""
        updated = dict(kwargs)
        if self._should_inject_hot_path_wait_header():
            headers = dict(updated.get("extra_headers") or {})
            headers.setdefault("X-Monika-Busy-Wait-Sec", "5")
            updated["extra_headers"] = headers
        return updated

    async def _create_chat_completion(self, kwargs: dict) -> Any:
        call_kwargs = dict(kwargs)
        if self._should_inject_hot_path_wait_header():
            headers = dict(call_kwargs.get("extra_headers") or {})
            headers.setdefault("X-Monika-Busy-Wait-Sec", "5")
            call_kwargs["extra_headers"] = headers
        async with self.acquire_transport_slot():
            return await super()._create_chat_completion(call_kwargs)

    async def generate(
        self,
        prompt: str,
        system: Optional[Any] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs: Any,
    ) -> Optional[str]:
        self._refresh_local_bridge_token()
        await self._ensure_v3_bridge_if_named()
        prepared = self._prepare_request_kwargs(kwargs)
        return await super().generate(
            prompt,
            system=system,
            temperature=temperature,
            max_tokens=max_tokens,
            **prepared,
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
        self._refresh_local_bridge_token()
        await self._ensure_v3_bridge_if_named()
        prepared = self._prepare_request_kwargs(kwargs)
        return await super().generate_content(
            system_prompt,
            user_message,
            response_schema=response_schema,
            temperature=temperature,
            max_tokens=max_tokens,
            **prepared,
        )

    async def run_tool_agent(
        self,
        messages: list,
        tools: list,
        system_prompt: str,
        tool_choice: Optional[Any] = None,
        **kwargs: Any,
    ):
        self._refresh_local_bridge_token()
        await self._ensure_v3_bridge_if_named()
        prepared = self._prepare_request_kwargs(kwargs)
        return await super().run_tool_agent(
            messages=messages,
            tools=tools,
            system_prompt=system_prompt,
            tool_choice=tool_choice,
            **prepared,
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
        self._refresh_local_bridge_token()
        await self._ensure_v3_bridge_if_named()
        prepared = self._prepare_request_kwargs(kwargs)
        return await super().classify_json(
            prompt,
            system_prompt=system_prompt,
            schema=schema,
            temperature=temperature,
            max_tokens=max_tokens,
            **prepared,
        )
