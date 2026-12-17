"""FallbackClientWrapper orchestrating primary-to-fallback model failover."""

from __future__ import annotations

import asyncio
import threading
from typing import TYPE_CHECKING, Any, Optional

from monika.infrastructure.providers.backend_identity import BackendIdentity, FailoverCandidateSkipper
from monika.infrastructure.providers.base_provider import BaseLLMClient, MockResponse
from monika.infrastructure.providers.failover.cooldown_state import (
    _FallbackLoggerProxy,
    _KEYLESS_OR_SESSION_PROVIDERS,
    _SENTINEL_API_KEYS,
    _safe_clone,
    is_budget_paused_now,
    proxy_logger as logger,
    resolve_budget_bucket,
)
from monika.infrastructure.providers.failover.payload_adapter import (
    apply_prompt_sections,
    emit_plugin_hook,
    prepare_slot_call,
)
from monika.infrastructure.providers.failover.slot_runner import execute_with_fallback
from monika.infrastructure.providers.failover.slot_selector import (
    create_and_configure_slot_client,
    maybe_restore_primary,
)

if TYPE_CHECKING:
    from monika.infrastructure.providers.llm_factory import LLMFactory


class FallbackClientWrapper(BaseLLMClient):
    """Wrapper that tries primary model, and if it fails, tries fallback models."""

    _shared_state_lock: threading.RLock = threading.RLock()
    _shared_role_slot_cooldowns: dict[str, dict[str, float]] = {}
    _shared_role_backoff: dict[str, dict[str, int]] = {}
    _shared_role_cooldown_reasons: dict[str, dict[str, str]] = {}
    _shared_role_slot_cooldown_models: dict[str, dict[str, str]] = {}
    _KEYLESS_OR_SESSION_PROVIDERS = _KEYLESS_OR_SESSION_PROVIDERS
    _SENTINEL_API_KEYS = _SENTINEL_API_KEYS

    @staticmethod
    def _resolve_budget_bucket(task_role: str) -> str:
        return resolve_budget_bucket(task_role)

    def __init__(
        self, factory: LLMFactory, primary: str, fallbacks: list[str], role_config: dict, task_role: str = "default"
    ):
        self.factory = factory
        self._base_primary = primary
        self._base_fallbacks: tuple[str, ...] = tuple(fallbacks)
        self.primary = primary
        self.fallbacks = list(fallbacks)
        self.role_config = role_config
        self.task_role = task_role
        self._budget_bucket = self._resolve_budget_bucket(task_role)
        self._candidate_skipper = FailoverCandidateSkipper(ttl_seconds=300.0)
        self.max_cost_per_call = (
            float(role_config["max_cost_per_call"]) if role_config.get("max_cost_per_call") is not None else None
        )
        with self._shared_state_lock:
            if self.task_role not in self._shared_role_slot_cooldowns:
                self._shared_role_slot_cooldowns[self.task_role] = {}
            self._slot_cooldowns: dict[str, float] = self._shared_role_slot_cooldowns[self.task_role]

            if self.task_role not in self._shared_role_backoff:
                self._shared_role_backoff[self.task_role] = {}
            self._slot_backoff_count: dict[str, int] = self._shared_role_backoff[self.task_role]

            if self.task_role not in self._shared_role_cooldown_reasons:
                self._shared_role_cooldown_reasons[self.task_role] = {}
            self._slot_cooldown_reasons: dict[str, str] = self._shared_role_cooldown_reasons[self.task_role]

            if self.task_role not in self._shared_role_slot_cooldown_models:
                self._shared_role_slot_cooldown_models[self.task_role] = {}
            self._slot_cooldown_models: dict[str, str] = self._shared_role_slot_cooldown_models[self.task_role]
        self._primary_cooldown_until = self._slot_cooldowns.get("primary")
        self._last_fallback_audit_db_ts: dict[tuple[str, str], float] = {}
        self._active_slot: str = "primary"
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._slot_clients: dict[tuple[str, str, int, int], tuple[Any, Any]] = {}

        try:
            primary_provider = factory._resolve_provider(primary, role_config=role_config, slot_name="primary")
        except TypeError:
            primary_provider = factory._resolve_provider(primary)
        primary_thinking = factory._resolve_thinking_level(primary, role_config, primary_provider, slot_name="primary")

        from monika.infrastructure.providers.capabilities import resolve_effective_role_params

        role_params = resolve_effective_role_params(
            task_role=task_role,
            model_name=primary,
            provider_name=primary_provider,
            role_config=role_config,
            thinking_level=primary_thinking,
            settings=factory._settings,
        )

        super().__init__(
            model=primary,
            max_tokens=role_params.effective_max_tokens,
            max_tool_turns=role_config.get("max_tool_turns", 15),
            thinking_level=role_params.thinking_level,
            settings=factory._settings,
            temperature=float(role_config.get("temperature", 0.0)),
            role=task_role,
            base_max_tokens=role_params.raw_max_tokens,
        )

        self._dynamic_thinking_budget = None
        self.thinking_budget = role_params.thinking_budget

    @property
    def supports_native_decisions(self) -> bool:
        """Return True when the configured primary slot is a native Decision Model engine."""
        from monika.core.analytics.gemini_model_families import is_gemini_decision_model
        from monika.infrastructure.providers.capabilities import (
            get_model_capabilities,
            is_openrouter_native_decision_model,
        )

        target_model = self.primary or self.model
        if is_gemini_decision_model(target_model):
            return True
        lowered = str(target_model or "").lower()
        if lowered.startswith("openrouter/"):
            return is_openrouter_native_decision_model(lowered)
        return bool(get_model_capabilities(target_model).supports_native_decisions)

    @property
    def supports_vision(self) -> bool:
        """Return True when the currently active/primary model supports image/PDF vision inputs."""
        from monika.infrastructure.providers.capabilities import get_model_capabilities

        target_model = self.model or self.primary
        return bool(get_model_capabilities(target_model).supports_vision)

    @property
    def provider_name(self) -> str:
        """Return the provider name of the currently active model slot."""
        try:
            active_model = self.model or self.primary
            active_slot: Optional[str] = getattr(self, "_active_slot", None)
            if active_slot == "primary" and active_model != self.primary:
                active_slot = None
            elif active_slot and active_slot.startswith("fallback_") and hasattr(self, "fallbacks"):
                try:
                    fb_idx = int(active_slot.split("_", 1)[1]) - 1
                    if not (0 <= fb_idx < len(self.fallbacks) and self.fallbacks[fb_idx] == active_model):
                        active_slot = None
                except ValueError, IndexError:
                    active_slot = None
            if active_slot is None:
                if active_model == self.primary:
                    active_slot = "primary"
                elif hasattr(self, "fallbacks"):
                    for idx, fb_mod in enumerate(self.fallbacks):
                        if fb_mod == active_model:
                            active_slot = f"fallback_{idx + 1}"
                            break
            try:
                return self.factory._resolve_provider(
                    active_model, role_config=getattr(self, "role_config", None), slot_name=active_slot
                )
            except TypeError:
                return self.factory._resolve_provider(active_model)
        except Exception:
            return getattr(self, "_provider_name", "") or ""

    @provider_name.setter
    def provider_name(self, value: str) -> None:
        self._provider_name = value

    def _maybe_restore_primary(self) -> bool:
        return maybe_restore_primary(self)

    def set_thinking_budget(self, budget: int) -> None:
        if str(getattr(self, "thinking_level", "")).lower() in ("none", "off"):
            self.thinking_budget = 0
            self._dynamic_thinking_budget = None
            return

        from monika.infrastructure.llm.adaptive_thinking import QuantizedThinkingAllocator

        quantized = QuantizedThinkingAllocator.quantize(budget)
        self.thinking_budget = quantized
        self._dynamic_thinking_budget = quantized

    def set_active_watchdog(self, watchdog: Any) -> None:
        self._active_watchdog = watchdog
        for entry in list(getattr(self, "_slot_clients", {}).values()):
            slot_client: Any = entry[1] if isinstance(entry, tuple) and len(entry) > 1 else entry
            if slot_client is None:
                continue
            set_wd_fn = getattr(slot_client, "set_active_watchdog", None)
            if callable(set_wd_fn):
                set_wd_fn(watchdog)
            else:
                setattr(slot_client, "_active_watchdog", watchdog)

    @staticmethod
    def _is_budget_paused_now(bypass_budget: bool, bucket: str = "trading") -> bool:
        return is_budget_paused_now(bypass_budget, bucket=bucket)

    def _identity_for_slot(self, provider: str, model: str, client: Any = None) -> BackendIdentity:
        from monika.core.config.antigravity_spec import is_antigravity_provider, parse_antigravity_provider_spec
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        if is_antigravity_provider(provider):
            _, prof_id = parse_antigravity_provider_spec(provider)
            eff_profile = prof_id or getattr(client, "profile_id", None) or "default"
            ag_spec = snap.provider_index.get("antigravity")
            raw_base = (
                getattr(client, "base_url", None)
                or (ag_spec.base_url if ag_spec else None)
                or (
                    (getattr(self, "settings", None) or {})
                    .get("llm", {})
                    .get("providers", {})
                    .get("antigravity", {})
                    .get("base_url")
                )
            )
            scoped_endpoint = (
                f"{str(raw_base).rstrip('/')}#profile={eff_profile}"
                if raw_base
                else f"antigravity#profile={eff_profile}"
            )
            return BackendIdentity.create(
                provider=provider,
                model_name=model,
                api_key=f"antigravity-profile:{eff_profile}",
                endpoint_url=scoped_endpoint,
            )

        raw_key = getattr(client, "api_key", None) or getattr(client, "_api_key", None)
        api_key = str(raw_key) if raw_key and str(raw_key) not in self._SENTINEL_API_KEYS else None
        raw_base = getattr(client, "base_url", None)
        if not raw_base:
            norm_p = "ninerouter" if provider in ("9router", "nine_router", "9r") else provider.split("@", 1)[0].lower()
            pspec = snap.provider_index.get(norm_p)
            if pspec is not None and pspec.base_url:
                raw_base = pspec.base_url
        if not raw_base:
            prov_cfg = (getattr(self, "settings", None) or {}).get("llm", {}).get("providers", {}).get(provider, {})
            if isinstance(prov_cfg, dict):
                raw_base = prov_cfg.get("base_url")
        return BackendIdentity.create(
            provider=provider,
            model_name=model,
            api_key=api_key,
            endpoint_url=str(raw_base) if raw_base else None,
        )

    async def _create_and_configure_slot_client(self, slot_name: str, model: str) -> tuple[Optional[Any], str, bool]:
        return await create_and_configure_slot_client(self, slot_name, model)

    async def _emit_plugin_hook(self, hook_name: str, **payload: Any) -> None:
        await emit_plugin_hook(hook_name, **payload)

    def _apply_prompt_sections(self, model: str, safe_kwargs: dict[str, Any]) -> None:
        apply_prompt_sections(self.task_role, model, safe_kwargs)

    async def _prepare_slot_call(
        self,
        client: Any,
        method: Any,
        method_name: str,
        model: str,
        provider: str,
        canonical_slot_role: str,
        is_none_thinking: bool,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> tuple[list[Any], dict[str, Any]]:
        return await prepare_slot_call(
            self,
            client,
            method,
            method_name,
            model,
            provider,
            canonical_slot_role,
            is_none_thinking,
            args,
            kwargs,
            self._emit_plugin_hook,
            self._apply_prompt_sections,
        )

    def _schedule_hot_path_failover_alert(self, failed_model: str, err_reason: str) -> None:
        async def _notify_failover_post_facto(role: str, model_id: str, reason_val: str) -> None:
            try:
                from monika.infrastructure.notifications.telegram_notifier import get_notifier

                await get_notifier().send_alert(
                    f"[PERINGATAN] *HOT PATH Auto-Failover*\n"
                    f"Role: `{role}`\n"
                    f"Failed: `{model_id}`\n"
                    f"Reason: `{reason_val}`\n"
                    f"Switching to next candidate in fallback chain."
                )
            except Exception as exc:
                logger.debug("Failover alert notification skipped: %s", exc)

        try:
            task = asyncio.create_task(_notify_failover_post_facto(self.task_role, failed_model, err_reason))
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
        except Exception as exc:
            logger.debug("Failed scheduling failover notification task: %s", exc)

    async def drain_background_tasks(self, timeout: float = 5.0) -> None:
        pending = [t for t in self._background_tasks if not t.done()]
        if not pending:
            return
        try:
            async with asyncio.timeout(timeout):
                await asyncio.gather(*pending, return_exceptions=True)
        except TimeoutError:
            for t in pending:
                if not t.done():
                    t.cancel()

    async def _execute_with_fallback(self, method_name: str, *args: Any, **kwargs: Any) -> Any:
        return await execute_with_fallback(self, method_name, *args, **kwargs)

    def _get_client(self, slot_name: str = "primary") -> Optional[BaseLLMClient]:
        if slot_name == "primary":
            model = self.primary
        elif slot_name.startswith("fallback_"):
            try:
                fb_idx = int(slot_name.split("_", 1)[1]) - 1
                model = (
                    self.fallbacks[fb_idx]
                    if 0 <= fb_idx < len(self.fallbacks)
                    else (self.fallbacks[0] if self.fallbacks else self.primary)
                )
            except ValueError, IndexError:
                model = self.fallbacks[0] if self.fallbacks else self.primary
        else:
            model = self.fallbacks[0] if self.fallbacks else self.primary
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        cache_key = (str(slot_name), str(model), snap.active_version, snap.settings_version)
        factory_fn = getattr(self.factory, "_create_client_instance", None)
        cached_entry = self._slot_clients.get(cache_key)
        if cached_entry is not None and cached_entry[0] == factory_fn:
            return cached_entry[1]
        try:
            client = self.factory._create_client_instance(
                model, self.role_config, slot_name=slot_name, task_role=self.task_role
            )
        except TypeError:
            client = self.factory._create_client_instance(model, self.role_config, slot_name=slot_name)
        if client is not None:
            self._slot_clients[cache_key] = (factory_fn, client)
        return client

    async def generate(
        self,
        prompt: str,
        system: str = "",
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs,
    ) -> Optional[str]:
        call_kwargs = dict(system=system, temperature=temperature, **kwargs)
        if max_tokens is not None:
            call_kwargs["max_tokens"] = max_tokens
        return await self._execute_with_fallback("generate", prompt, **call_kwargs)

    async def generate_content(
        self,
        system_prompt: str = "",
        user_message: str = "",
        response_schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs,
    ) -> Optional[str]:
        call_kwargs = dict(
            system_prompt=system_prompt,
            user_message=user_message,
            response_schema=response_schema,
            temperature=temperature,
            **kwargs,
        )
        if max_tokens is not None:
            call_kwargs["max_tokens"] = max_tokens
        return await self._execute_with_fallback("generate_content", **call_kwargs)

    async def classify_json(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        schema: Optional[dict] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **kwargs,
    ) -> Optional[dict]:
        call_kwargs = dict(system_prompt=system_prompt, schema=schema, temperature=temperature, **kwargs)
        if max_tokens is not None:
            call_kwargs["max_tokens"] = max_tokens
        return await self._execute_with_fallback("classify_json", prompt, **call_kwargs)

    async def decide(self, state: Any, questions: dict, timeout: Optional[float] = None, **kwargs: Any) -> Any:
        call_kwargs = dict(kwargs)
        if timeout is not None:
            call_kwargs["timeout"] = timeout
        return await self._execute_with_fallback("decide", state=state, questions=questions, **call_kwargs)

    async def run_tool_agent(
        self, messages: list, tools: list, system_prompt: Any, tool_choice: Optional[Any] = None, **kwargs
    ) -> MockResponse:
        return await self._execute_with_fallback(
            "run_tool_agent", messages, tools, system_prompt, tool_choice=tool_choice, **kwargs
        )

    async def run_agent(
        self,
        session,
        system_prompt: str | tuple[str, str] | Any,
        user_message: str,
        tools: list,
        stage_name: str = "unknown",
        extra_context: Optional[str] = None,
        prefetch_satisfied_tools: Optional[set] = None,
        **kwargs,
    ) -> dict:
        return await self._execute_with_fallback(
            "run_agent",
            session,
            system_prompt,
            user_message,
            tools,
            stage_name=stage_name,
            extra_context=extra_context,
            prefetch_satisfied_tools=prefetch_satisfied_tools,
            **kwargs,
        )

    async def run_agent_from_messages(
        self,
        session,
        system_prompt: str | tuple[str, str] | Any,
        messages: list,
        tools: list,
        max_tool_turns: int = 15,
        stage_name: str = "unknown",
        prefetch_satisfied_tools: Optional[set] = None,
        **kwargs,
    ) -> dict:
        return await self._execute_with_fallback(
            "run_agent_from_messages",
            session,
            system_prompt,
            messages,
            tools,
            max_tool_turns=max_tool_turns,
            stage_name=stage_name,
            prefetch_satisfied_tools=prefetch_satisfied_tools,
            **kwargs,
        )


__all__ = ["FallbackClientWrapper", "_FallbackLoggerProxy", "_safe_clone", "logger"]
