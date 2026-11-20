# ==============================================================================
# File: infrastructure/providers/fallback_wrapper.py
# ==============================================================================

"""
Fallback Client Wrapper.
Tries primary model, and if it fails, cascades to fallback providers/models on failure.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import logging
import sys
import threading
import time
from typing import TYPE_CHECKING, Any, Optional

from monika.infrastructure.llm.rate_limiting.streaming import StreamSafetyTimeoutError, StreamTimeoutError
from monika.infrastructure.providers.backend_identity import (
    BackendIdentity,
    FailoverCandidateSkipper,
    scope_for_failover_reason,
)
from monika.infrastructure.providers.base_provider import BaseLLMClient, MockResponse
from monika.infrastructure.providers.circuit_breaker import (
    HOT_PATH_ROLES,
    _UNSUPPORTED_SCHEMA_ROUTES,
    EndpointBlackhole,
    ProviderCircuitBreaker,
)

if TYPE_CHECKING:
    from monika.infrastructure.providers.llm_factory import LLMFactory


class _FallbackLoggerProxy(logging.Logger):
    def __init__(self) -> None:
        super().__init__("TradingAgent.LLMFactory")

    def __getattribute__(self, name: str) -> Any:
        if name in ("__init__", "__class__"):
            return super().__getattribute__(name)
        mod = sys.modules.get("monika.infrastructure.providers.llm_factory")
        if mod is not None and hasattr(mod, "logger"):
            return getattr(mod.logger, name)
        return super().__getattribute__(name)


logger: logging.Logger = _FallbackLoggerProxy()


def _safe_clone(val: Any) -> Any:
    """Deepcopy serializable data (like messages/tools) while skipping unpicklable objects (like AsyncSession)."""
    if val is None or isinstance(val, (int, float, str, bool, bytes)):
        return val
    type_name = type(val).__name__
    if any(
        unpicklable in type_name
        for unpicklable in ("Session", "Connection", "Engine", "Client", "Socket", "Loop", "Task")
    ):
        return val
    if isinstance(val, list):
        return [_safe_clone(x) for x in val]
    if isinstance(val, dict):
        return {k: _safe_clone(v) for k, v in val.items()}
    if isinstance(val, set):
        return set(val)
    if isinstance(val, tuple):
        return tuple(_safe_clone(x) for x in val)
    try:
        return copy.deepcopy(val)
    except Exception:
        return val


class FallbackClientWrapper(BaseLLMClient):
    """
    Wrapper that tries primary model, and if it fails, tries fallback models.
    """

    _shared_state_lock: threading.RLock = threading.RLock()
    _shared_role_slot_cooldowns: dict[str, dict[str, float]] = {}
    _shared_role_backoff: dict[str, dict[str, int]] = {}

    @staticmethod
    def _resolve_budget_bucket(task_role: str) -> str:
        try:
            from monika.core.config.role_profiles import resolve_canonical_task_role
            from monika.infrastructure.database.cost_tracker import get_general_budget_roles

            canonical = resolve_canonical_task_role(task_role or "default", warn=False)
            return "general" if canonical in get_general_budget_roles() else "trading"
        except Exception:
            return "trading"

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
        self._primary_cooldown_until = self._slot_cooldowns.get("primary")
        self._active_slot: str = "primary"
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._slot_clients: dict[tuple[str, str], tuple[Any, Any]] = {}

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

        # Set attributes required by BaseLLMClient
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
    def provider_name(self) -> str:
        """Returns the provider name of the currently active model slot."""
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
        """Check if primary provider cooldown has expired and restore it."""
        now = time.time()
        expired = [s for s, t in self._slot_cooldowns.items() if now >= t]
        for s in expired:
            self._slot_cooldowns.pop(s, None)

        primary_cd = self._slot_cooldowns.get("primary")
        if primary_cd is None and self._primary_cooldown_until is not None:
            if now >= self._primary_cooldown_until:
                self._primary_cooldown_until = None
                self.model = self.primary
                self._active_slot = "primary"
                return True
        elif primary_cd is not None and now >= primary_cd:
            logger.info(
                f"[{self.task_role}][FallbackClientWrapper] Primary model '{self.primary}' "
                f"cooldown expired — restoring to primary."
            )
            self._slot_cooldowns.pop("primary", None)
            self._primary_cooldown_until = None
            self.model = self.primary
            self._active_slot = "primary"
            return True
        elif primary_cd is not None:
            self._primary_cooldown_until = primary_cd
            return False
        return False

    def set_thinking_budget(self, budget: int) -> None:
        """Sets thinking budget dynamically for wrapper and upcoming provider invocations."""
        if str(getattr(self, "thinking_level", "")).lower() in ("none", "off"):
            self.thinking_budget = 0
            self._dynamic_thinking_budget = None
            return

        from monika.infrastructure.llm.adaptive_thinking import QuantizedThinkingAllocator

        quantized = QuantizedThinkingAllocator.quantize(budget)
        self.thinking_budget = quantized
        self._dynamic_thinking_budget = quantized

    def set_active_watchdog(self, watchdog: Any) -> None:
        """Sets or clears the active turn liveness watchdog for generation heartbeat tracking."""
        self._active_watchdog = watchdog

    def _sync_runtime_hot_models(self) -> None:
        """Apply hot-swapped primary and fallback models from RuntimeModelRegistry non-destructively."""
        base_primary = getattr(self, "_base_primary", self.primary)
        base_fallbacks = list(getattr(self, "_base_fallbacks", self.fallbacks))
        try:
            from monika.infrastructure.providers.runtime_model_registry import RuntimeModelRegistry

            registry = RuntimeModelRegistry.get_instance()
            hot_primary = registry.get_role_model(self.task_role, "primary")
            self.primary = hot_primary or base_primary
            rebuilt = list(base_fallbacks)
            for i in range(len(rebuilt)):
                hot_fb = registry.get_role_model(self.task_role, f"fallback_{i + 1}")
                if hot_fb:
                    rebuilt[i] = hot_fb
            self.fallbacks = rebuilt
        except Exception:
            self.primary = base_primary
            self.fallbacks = base_fallbacks

    @staticmethod
    def _is_budget_paused_now(bypass_budget: bool, bucket: str = "trading") -> bool:
        if bypass_budget:
            return False
        try:
            from monika.infrastructure.database.cost_tracker import CostTracker

            try:
                return bool(CostTracker.is_budget_paused_cached(bucket))
            except TypeError:
                return bool(CostTracker.is_budget_paused_cached())
        except Exception as e:
            logger.warning(f"[CircuitBreaker] Cached budget check failed closed ({bucket}): {e}")
            return True

    def _identity_for_slot(
        self,
        provider: str,
        model: str,
        client: Any = None,
    ) -> BackendIdentity:
        raw_key = getattr(client, "api_key", None) or getattr(client, "_api_key", None)
        api_key = str(raw_key) if raw_key and str(raw_key) not in self._SENTINEL_API_KEYS else None
        raw_base = getattr(client, "base_url", None)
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

    def _compute_per_model_timeout(self, method_name: str, explicit_timeout: Any) -> float:
        if explicit_timeout is not None:
            return float(explicit_timeout)
        cfg_pm_timeout = (self.role_config or {}).get("per_model_timeout_seconds")
        if cfg_pm_timeout is not None:
            return float(cfg_pm_timeout)
        if method_name in ["run_agent", "run_agent_from_messages"]:
            max_turns = float((self.role_config or {}).get("max_tool_turns") or 15)
            return max(300.0, max_turns * 45.0)
        if self.task_role in HOT_PATH_ROLES:
            max_turns = float((self.role_config or {}).get("max_tool_turns") or 3)
            return max(180.0, max_turns * 45.0)
        return 360.0

    def _resolve_candidate_models(self) -> list[tuple[str, str]]:
        if self._primary_cooldown_until or "primary" in self._slot_cooldowns:
            models_to_try = [(f"fallback_{i + 1}", model) for i, model in enumerate(self.fallbacks)]
            if not models_to_try:
                models_to_try = [("primary", self.primary)]
        else:
            models_to_try = [("primary", self.primary)] + [
                (f"fallback_{i + 1}", model) for i, model in enumerate(self.fallbacks)
            ]

        now_ts = time.time()
        active_candidates = [
            (s, m) for s, m in models_to_try if not (s in self._slot_cooldowns and self._slot_cooldowns[s] > now_ts)
        ]
        if not active_candidates and models_to_try:
            earliest_slot, earliest_model = min(
                models_to_try,
                key=lambda sm: self._slot_cooldowns.get(sm[0], float("inf")),
            )
            min_diff = self._slot_cooldowns.get(earliest_slot, float("inf")) - now_ts
            if min_diff <= 60.0:
                logger.info(
                    f"[{self.task_role}] All models in cooldown — reviving near-expiry slot {earliest_slot} '{earliest_model}'"
                )
                self._slot_cooldowns.pop(earliest_slot, None)
        return models_to_try

    def _apply_slot_cooldown_backoff(self, slot_name: str, *, cooldown_seconds: Optional[float] = None) -> None:
        cnt = self._slot_backoff_count.get(slot_name, 0)
        cd_duration = cooldown_seconds if cooldown_seconds is not None else min(60.0 * (2**cnt), 1800.0)
        self._slot_cooldowns[slot_name] = time.time() + cd_duration
        self._slot_backoff_count[slot_name] = cnt + 1
        if slot_name == "primary":
            self._primary_cooldown_until = self._slot_cooldowns[slot_name]

    def _resolve_slot_provider_if_usable(
        self,
        slot_name: str,
        model: str,
        method_name: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        is_budget_paused: bool,
    ) -> tuple[Optional[str], Optional[str]]:
        """Check cooldowns, circuits, credentials, and TypeSafe constraints for a candidate slot."""
        if is_budget_paused and self.factory.is_model_paid(model, role_config=self.role_config, slot_name=slot_name):
            logger.warning(
                f"[{self.task_role}] Budget paused: Skipping paid slot {slot_name} '{model}'. Falling back to free candidate."
            )
            return None, None

        now = time.time()
        if slot_name in self._slot_cooldowns and self._slot_cooldowns[slot_name] > now:
            remaining = self._slot_cooldowns[slot_name] - now
            logger.info(f"[{self.task_role}] Skipping {slot_name} '{model}' (in cooldown for {remaining:.1f}s)")
            return None, None

        try:
            provider = self.factory._resolve_provider(model, role_config=self.role_config, slot_name=slot_name)
        except TypeError:
            provider = self.factory._resolve_provider(model)

        if provider == "typesafe" and method_name == "classify_json" and not kwargs.get("jev_questions"):
            sch = kwargs.get("schema") or (args[2] if len(args) > 2 and isinstance(args[2], dict) else None)
            if isinstance(sch, dict) and sch.get("type") == "array":
                skip_err = (
                    f"TypeSafe model '{model}' ({slot_name}) does not support top-level array schema in classify_json"
                )
                logger.debug(
                    f"[{self.task_role}] Skipping {slot_name} '{model}' — "
                    f"TypeSafe Jev does not support array schemas in classify_json"
                )
                return None, skip_err

        if not ProviderCircuitBreaker.is_provider_available(provider, model=model):
            logger.info(f"[{self.task_role}] Skipping {slot_name} '{model}' — provider '{provider}' circuit is OPEN")
            return None, None
        if ProviderCircuitBreaker.is_model_blacklisted(provider, model):
            logger.info(f"[{self.task_role}] Skipping {slot_name} '{model}' — model is blacklisted")
            return None, None
        if EndpointBlackhole.is_blackholed(model) or EndpointBlackhole.is_blackholed(provider):
            logger.info(f"[{self.task_role}] Skipping {slot_name} '{model}' — endpoint/model is blackholed")
            return None, None

        try:
            from monika.infrastructure.credentials.credential_pool import get_credential_pool

            cred_pool = get_credential_pool()
            if cred_pool:
                try:
                    avail = cred_pool.is_model_available(model, provider=provider)
                except TypeError:
                    avail = cred_pool.is_model_available(model)
                if not avail:
                    logger.info(f"[{self.task_role}] Skipping {slot_name} '{model}' — in CredentialPool model cooldown")
                    return None, None
                if (
                    provider.lower()
                    in {"openai", "anthropic", "gemini", "deepseek", "groq", "openrouter", "zai", "typesafe"}
                    and hasattr(cred_pool, "has_provider_keys")
                    and cred_pool.total_keys(provider) > 0
                    and not cred_pool.has_provider_keys(provider)
                ):
                    logger.info(
                        f"[{self.task_role}] Skipping {slot_name} '{model}' — all '{provider}' credentials disabled"
                    )
                    return None, None
        except Exception:
            pass

        identity = self._identity_for_slot(provider, model)
        should_skip_ident, skip_reason = self._candidate_skipper.should_skip(identity)
        if should_skip_ident:
            logger.info(f"[{self.task_role}] Skipping {slot_name} '{model}' — {skip_reason}")
            return None, None

        if self.max_cost_per_call is not None and self.factory.is_model_paid(
            model, role_config=self.role_config, slot_name=slot_name
        ):
            try:
                from monika.core.analytics.pricing import get_price

                p = get_price(model)
                est_in = min(4096, self.max_tokens // 2)
                est_out = min(2048, self.max_tokens // 4)
                est_cost = (est_in / 1_000_000.0) * p.input + (est_out / 1_000_000.0) * p.output
                if est_cost > (self.max_cost_per_call * 1.5):
                    skip_msg = (
                        f"Slot '{slot_name}' model '{model}' baseline cost "
                        f"(${est_cost:.4f}) exceeds max_cost_per_call (${self.max_cost_per_call:.4f})."
                    )
                    logger.warning(f"[{self.task_role}] {skip_msg} Skipping slot.")
                    return None, skip_msg
            except Exception as cost_err:
                logger.warning(f"[{self.task_role}] Cost budget estimation failed closed for {slot_name}: {cost_err}")
                return None, str(cost_err)

        return provider, None

    async def _create_and_configure_slot_client(self, slot_name: str, model: str) -> tuple[Optional[Any], str, bool]:
        cache_key = (str(slot_name), str(model))
        factory_fn = getattr(self.factory, "_create_client_instance", None)
        cached_entry = self._slot_clients.get(cache_key)
        client: Optional[Any] = None
        if cached_entry is not None and cached_entry[0] == factory_fn:
            client = cached_entry[1]
        if client is None:
            try:
                client = self.factory._create_client_instance(
                    model, self.role_config, slot_name=slot_name, task_role=self.task_role
                )
            except TypeError:
                client = self.factory._create_client_instance(model, self.role_config, slot_name=slot_name)
            if not client:
                return None, "", False
            self._slot_clients[cache_key] = (factory_fn, client)

        client.role = self.task_role
        client.task_role = self.task_role
        if getattr(self, "_active_watchdog", None) is not None:
            if hasattr(client, "set_active_watchdog"):
                client.set_active_watchdog(self._active_watchdog)
            else:
                setattr(client, "_active_watchdog", self._active_watchdog)

        from monika.core.config.role_profiles import resolve_canonical_task_role
        from monika.infrastructure.llm.adaptive_thinking import PerSymbolAdaptiveThinkingAllocator

        canonical_slot_role = resolve_canonical_task_role(self.task_role or "", warn=False)
        is_zero_role = canonical_slot_role.lower() in PerSymbolAdaptiveThinkingAllocator.ZERO_THINKING_ROLES
        is_none_thinking = (
            is_zero_role
            or str(getattr(self, "thinking_level", "")).lower() in ("none", "off")
            or str(getattr(client, "thinking_level", "")).lower() in ("none", "off")
        )
        if not is_none_thinking and self._dynamic_thinking_budget is not None:
            set_tb: Any = getattr(client, "set_thinking_budget", None)
            if callable(set_tb):
                res_tb: Any = set_tb(self._dynamic_thinking_budget)
                if inspect.isawaitable(res_tb):
                    await res_tb
            elif hasattr(client, "thinking_budget"):
                client.thinking_budget = self._dynamic_thinking_budget
        elif is_none_thinking:
            if hasattr(client, "thinking_level"):
                client.thinking_level = "none"
            set_tb = getattr(client, "set_thinking_budget", None)
            if callable(set_tb):
                res_tb = set_tb(0)
                if inspect.isawaitable(res_tb):
                    await res_tb
            elif hasattr(client, "thinking_budget"):
                client.thinking_budget = 0

        return client, canonical_slot_role, is_none_thinking

    @staticmethod
    def _adapt_non_typesafe_payload(method_name: str, safe_args: list[Any], safe_kwargs: dict[str, Any]) -> None:
        jev_q = safe_kwargs.get("jev_questions")
        if isinstance(jev_q, (dict, list)):
            from monika.core.primitives.jev_primitives import jev_questions_to_schema, list_to_jev_questions

            if isinstance(jev_q, list):
                jev_q = list_to_jev_questions(jev_q)
            if method_name == "classify_json" and not safe_kwargs.get("schema"):
                safe_kwargs["schema"] = jev_questions_to_schema(jev_q, include_reasoning_trace=True)
            elif method_name == "generate_content" and not safe_kwargs.get("response_schema"):
                safe_kwargs["response_schema"] = jev_questions_to_schema(jev_q, include_reasoning_trace=True)

            criteria_bullets = []
            for q_name, q_obj in list(jev_q.items())[:8]:
                q_desc = str(getattr(q_obj, "instructions", "") or "").strip()
                if q_desc:
                    criteria_bullets.append(f"- {q_name}: {q_desc}")
            if criteria_bullets:
                rubric_block = (
                    "=== SYSTEM-1 STRUCTURED EVALUATION RUBRIC ===\n"
                    "Cite factual evidence in `evidence_trace` FIRST, then evaluate every criterion strictly:\n"
                    + "\n".join(criteria_bullets)
                )
                sys_key = "system" if "system" in safe_kwargs else "system_prompt"
                cur_sys = safe_kwargs.get(sys_key)
                if not cur_sys or not str(cur_sys).strip():
                    safe_kwargs[sys_key] = rubric_block
                elif (
                    isinstance(cur_sys, str)
                    and "evidence_trace" not in cur_sys
                    and "STRUCTURED EVALUATION RUBRIC" not in cur_sys
                ):
                    safe_kwargs[sys_key] = (
                        f"{cur_sys.rstrip()}\n\n"
                        "[EVIDENCE ORDER]: Populate `evidence_trace` with concise factual observations BEFORE "
                        "deciding any boolean, score, or choice fields."
                    )

        if "state" in safe_kwargs:
            st_val = safe_kwargs.get("state")
            st_str = json.dumps(st_val, indent=2, sort_keys=True) if isinstance(st_val, (dict, list)) else str(st_val)
            if method_name == "classify_json":
                if safe_args and (safe_args[0] == "" or safe_args[0] is None):
                    safe_args[0] = f"Evaluate the following state context:\n{st_str}"
                elif not safe_args and safe_kwargs.get("prompt") in ("", None):
                    safe_kwargs["prompt"] = f"Evaluate the following state context:\n{st_str}"
            elif method_name == "generate_content" and safe_kwargs.get("user_message") in ("", None):
                safe_kwargs["user_message"] = f"Evaluate the following state context:\n{st_str}"

    async def _emit_plugin_hook(self, hook_name: str, **payload: Any) -> None:
        try:
            import importlib

            engine = importlib.import_module("monika.application.plugins.engine.engine").get_plugin_engine()
            if engine:
                await engine.emit_hook(hook_name, **payload)
        except Exception as h_err:
            logger.debug(f"[LLMDispatch] {hook_name} notice: {h_err}")

    def _apply_prompt_sections(self, model: str, safe_kwargs: dict[str, Any]) -> None:
        try:
            import importlib

            psr = importlib.import_module(
                "monika.application.analysis.prompt.prompt_section_registry"
            ).get_prompt_section_registry()
            ctx_info = {"task_role": self.task_role, "model": model}

            def _format_system_prompt(sys_val: Any) -> Any:
                if isinstance(sys_val, str):
                    return psr.format_full_prompt(sys_val, ctx_info)
                if isinstance(sys_val, (list, tuple)):
                    return type(sys_val)(
                        psr.format_full_prompt(s, ctx_info) if isinstance(s, str) else s for s in sys_val
                    )
                return sys_val

            if "system" in safe_kwargs:
                safe_kwargs["system"] = _format_system_prompt(safe_kwargs["system"])
            elif "system_prompt" in safe_kwargs:
                safe_kwargs["system_prompt"] = _format_system_prompt(safe_kwargs["system_prompt"])
        except Exception as ps_err:
            logger.debug(f"[LLMDispatch] prompt sections notice: {ps_err}")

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
        safe_args = [_safe_clone(a) for a in args]
        safe_kwargs = {k: _safe_clone(v) for k, v in kwargs.items()}

        from monika.infrastructure.providers.base_provider import prepare_provider_call

        wrapper_settings = getattr(self, "settings", None) or getattr(getattr(self, "factory", None), "_settings", None)
        client_tb = getattr(client, "thinking_budget", None)
        requested_tb = (
            int(client_tb) if isinstance(client_tb, (int, float)) and not isinstance(client_tb, bool) else None
        )
        client_temp = getattr(client, "temperature", 0.0)
        fallback_temp = (
            float(client_temp) if isinstance(client_temp, (int, float)) and not isinstance(client_temp, bool) else 0.0
        )
        kw_temp = safe_kwargs.get("temperature")
        raw_temp = (
            float(kw_temp) if isinstance(kw_temp, (int, float)) and not isinstance(kw_temp, bool) else fallback_temp
        )
        from monika.infrastructure.providers.capabilities import is_max_tokens_headroom_resolved

        client_base = getattr(client, "_base_max_tokens", None)
        client_max = getattr(client, "max_tokens", None)
        kw_max = safe_kwargs.get("max_tokens")
        if isinstance(kw_max, int) and not isinstance(kw_max, bool):
            raw_max = int(kw_max)
            already_resolved = is_max_tokens_headroom_resolved()
            has_explicit_max = True
        elif isinstance(client_base, int) and not isinstance(client_base, bool):
            raw_max = int(client_base)
            already_resolved = False
            has_explicit_max = True
        elif isinstance(client_max, int) and not isinstance(client_max, bool):
            raw_max = int(client_max)
            already_resolved = is_max_tokens_headroom_resolved()
            has_explicit_max = True
        else:
            raw_max = 4096
            already_resolved = False
            has_explicit_max = False
        prepared = prepare_provider_call(
            provider_name=provider,
            model_name=model,
            task_role=canonical_slot_role or self.task_role,
            requested_budget=0 if is_none_thinking else requested_tb,
            temperature=raw_temp,
            max_tokens=raw_max,
            settings=wrapper_settings,
            max_tokens_includes_thinking=already_resolved,
        )
        if has_explicit_max:
            safe_kwargs["max_tokens"] = prepared.max_tokens
        if (isinstance(kw_temp, (int, float)) and not isinstance(kw_temp, bool)) or (
            prepared.thinking_enabled and provider.lower() == "anthropic"
        ):
            safe_kwargs["temperature"] = prepared.temperature
        from monika.infrastructure.providers.capabilities import get_model_capabilities

        model_caps = get_model_capabilities(model)
        clean_mod_tb = str(model or "").strip().lower()
        is_free_tb = (
            clean_mod_tb in ("openrouter/free", "free") or ":free" in clean_mod_tb or clean_mod_tb.endswith("-free")
        )
        native_thinking_supported = bool(model_caps.supports_native_thinking) and not is_free_tb
        if prepared.thinking_enabled and prepared.thinking_budget > 0 and native_thinking_supported:
            safe_kwargs.setdefault("thinking_budget", prepared.thinking_budget)
        elif not native_thinking_supported or prepared.thinking_budget == 0:
            if isinstance(client_tb, int) and not isinstance(client_tb, bool) and client_tb != 0:
                safe_kwargs["thinking_budget"] = 0
            else:
                safe_kwargs.pop("thinking_budget", None)

        from monika.infrastructure.llm.prompt_tiers import (
            PromptCapacityTier,
            compile_system_prompt_for_capacity,
            filter_tool_schemas_for_capacity,
            resolve_prompt_capacity_tier,
        )

        clean_prov = str(provider or "").strip().lower()
        clean_mod = str(model or "").strip().lower()
        slot_tier = resolve_prompt_capacity_tier(
            model_name=model,
            provider_name=provider,
            settings=wrapper_settings,
            max_tokens=prepared.max_tokens,
        )
        is_free_model = clean_mod in ("openrouter/free", "free") or ":free" in clean_mod or clean_mod.endswith("-free")
        is_non_anchor_slot = (
            any(p in clean_prov for p in ("ollama", "groq", "vllm", "local", "deepseek")) or "deepseek" in clean_mod
        )
        if slot_tier == PromptCapacityTier.COMPACT or is_free_model or is_non_anchor_slot:

            def _compact_sys_val(val: Any) -> Any:
                if isinstance(val, str) and val.strip():
                    return compile_system_prompt_for_capacity(
                        val,
                        model_name=model,
                        provider_name=provider,
                        settings=wrapper_settings,
                        max_tokens=prepared.max_tokens,
                        tier=slot_tier,
                    )
                if isinstance(val, tuple) and val:
                    head = (
                        compile_system_prompt_for_capacity(
                            val[0],
                            model_name=model,
                            provider_name=provider,
                            settings=wrapper_settings,
                            max_tokens=prepared.max_tokens,
                            tier=slot_tier,
                        )
                        if isinstance(val[0], str) and val[0].strip()
                        else val[0]
                    )
                    tail = val[1] if len(val) > 1 else ""
                    if isinstance(tail, str) and len(tail) > 2000:
                        tail = tail[:2000]
                    return (head, tail, *val[2:])
                return val

            for sys_k in ("system", "system_prompt"):
                sys_v = safe_kwargs.get(sys_k)
                if sys_v is not None:
                    safe_kwargs[sys_k] = _compact_sys_val(sys_v)
            if method_name == "run_tool_agent" and len(safe_args) >= 3 and safe_args[2] is not None:
                safe_args[2] = _compact_sys_val(safe_args[2])
        if slot_tier == PromptCapacityTier.COMPACT:
            eff_role = canonical_slot_role or self.task_role
            if isinstance(safe_kwargs.get("tools"), list):
                safe_kwargs["tools"] = filter_tool_schemas_for_capacity(
                    safe_kwargs["tools"],
                    model_name=model,
                    provider_name=provider,
                    settings=wrapper_settings,
                    task_role=eff_role,
                )
            elif method_name == "run_tool_agent" and len(safe_args) >= 2 and isinstance(safe_args[1], list):
                safe_args[1] = filter_tool_schemas_for_capacity(
                    safe_args[1],
                    model_name=model,
                    provider_name=provider,
                    settings=wrapper_settings,
                    task_role=eff_role,
                )

        if (provider, model) in _UNSUPPORTED_SCHEMA_ROUTES and "response_format" in safe_kwargs:
            safe_kwargs.pop("response_format", None)

        target_prov = getattr(client, "provider_name", "") or provider
        preserve_fn = getattr(client, "_preserve_reasoning_signatures", None)
        if callable(preserve_fn):
            if "messages" in safe_kwargs and isinstance(safe_kwargs["messages"], list):
                safe_kwargs["messages"] = preserve_fn(safe_kwargs["messages"], target_prov)
            elif safe_args and isinstance(safe_args[0], list):
                safe_args[0] = preserve_fn(safe_args[0], target_prov)

        if provider != "typesafe":
            self._adapt_non_typesafe_payload(method_name, safe_args, safe_kwargs)

        await self._emit_plugin_hook(
            "pre_llm_call",
            task_role=self.task_role,
            model=model,
            method=method_name,
            kwargs=safe_kwargs,
        )
        self._apply_prompt_sections(model, safe_kwargs)

        try:
            sig = inspect.signature(method)
            has_var_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if not has_var_kwargs:
                safe_kwargs = {k: v for k, v in safe_kwargs.items() if k in sig.parameters}
        except Exception as sig_err:
            logger.debug(f"[LLMDispatch] signature filter notice: {sig_err}")

        return safe_args, safe_kwargs

    def _compute_slot_timeout(
        self,
        client: Any,
        method_name: str,
        model: str,
        explicit_timeout: Any,
        per_model_timeout: float,
        safe_kwargs: dict[str, Any],
    ) -> float:
        if explicit_timeout is not None:
            return per_model_timeout

        from monika.infrastructure.providers.capabilities import resolve_stale_timeout_floor

        raw_lvl = getattr(client, "thinking_level", None)
        model_thinking_level = (
            raw_lvl
            if isinstance(raw_lvl, str)
            else (self.thinking_level if isinstance(self.thinking_level, str) else None)
        )
        raw_budget = getattr(client, "thinking_budget", None)
        model_thinking_budget = (
            int(raw_budget)
            if isinstance(raw_budget, (int, float))
            else (
                int(self._dynamic_thinking_budget) if isinstance(self._dynamic_thinking_budget, (int, float)) else None
            )
        )
        caps = getattr(client, "capabilities", None)
        supports_native_thinking = getattr(caps, "supports_native_thinking", False) is True

        if method_name in ["run_agent", "run_agent_from_messages"]:
            role_turns = float((self.role_config or {}).get("max_tool_turns") or 15)
            model_floor = resolve_stale_timeout_floor(
                model_name=model,
                default_timeout=0.0,
                thinking_level=model_thinking_level,
                thinking_budget=model_thinking_budget,
                supports_native_thinking=supports_native_thinking,
            )
            is_thinking_active = (
                bool(model_thinking_level and str(model_thinking_level).lower() not in ("none", "off", ""))
                or bool(model_thinking_budget and model_thinking_budget > 0)
                or model_floor >= 180.0
            )
            stage_hint = str(safe_kwargs.get("stage_name") or "").lower()
            is_macro_fundamental = "fundamental" in stage_hint or "macro" in stage_hint or "stage1" in stage_hint
            floor_budget = (
                900.0 if (is_thinking_active and is_macro_fundamental) else (600.0 if is_thinking_active else 300.0)
            )
            if is_thinking_active:
                return max(per_model_timeout, model_floor, role_turns * 90.0, floor_budget)
            return max(per_model_timeout, role_turns * 45.0, floor_budget)

        model_floor = resolve_stale_timeout_floor(
            model_name=model,
            default_timeout=per_model_timeout,
            thinking_level=model_thinking_level,
            thinking_budget=model_thinking_budget,
            supports_native_thinking=supports_native_thinking,
        )
        is_thinking_active = (
            bool(model_thinking_level and str(model_thinking_level).lower() not in ("none", "off", ""))
            or bool(model_thinking_budget and model_thinking_budget > 0)
            or model_floor >= 180.0
        )
        return max(per_model_timeout, model_floor, 360.0 if is_thinking_active else 180.0)

    def _record_slot_success(
        self,
        client: Any,
        slot_name: str,
        model: str,
        provider: str,
        method_name: str,
        last_error: Any,
    ) -> None:
        self.model = model
        self._active_slot = slot_name
        self.thinking_level = getattr(client, "thinking_level", self.thinking_level)
        ProviderCircuitBreaker.record_provider_success(provider, model=model)
        self._candidate_skipper.record_success(self._identity_for_slot(provider, model, client))
        self._slot_backoff_count[slot_name] = 0
        self._slot_cooldowns.pop(slot_name, None)
        if slot_name == "primary":
            self._primary_cooldown_until = None
            return

        msg = (
            f"[LLMFallbackAudit] Task role '{self.task_role}' downgraded from primary '{self.primary}' "
            f"to {slot_name} '{model}' (method={method_name}, prior_error={last_error})"
        )
        logger.warning(msg)
        try:

            async def _record_fallback_log(text_msg: str) -> None:
                try:
                    from monika.infrastructure.database.db import get_session
                    from monika.infrastructure.database.models import ActivityLog

                    async with get_session() as s:
                        s.add(
                            ActivityLog(
                                category="system",
                                description=text_msg[:500],
                                actor="llm_factory",
                            )
                        )
                        await s.commit()
                except Exception as db_err:
                    logger.debug(f"Failed to record fallback log to DB: {db_err}")

            task = asyncio.create_task(_record_fallback_log(msg))
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
        except Exception:
            pass

    async def _handle_timeout_failure(
        self,
        client: Any,
        method: Any,
        method_name: str,
        slot_name: str,
        model: str,
        provider: str,
        slot_timeout: float,
        safe_args: list[Any],
        safe_kwargs: dict[str, Any],
        timeout_err: Exception,
    ) -> tuple[bool, Any, Any, dict[str, Any]]:
        if (
            getattr(client, "supports_non_streaming", True)
            and safe_kwargs.get("stream", True)
            and method_name in ["generate", "generate_content"]
            and callable(method)
        ):
            try:
                logger.info(
                    f"[{self.task_role}] Stream timeout on {slot_name}/{model}, attempting 1x non-streaming fallback..."
                )
                ns_kwargs = dict(safe_kwargs)
                ns_kwargs["stream"] = False
                ns_coro: Any = method(*safe_args, **ns_kwargs)
                ns_res = await asyncio.wait_for(ns_coro, timeout=25.0)
                if ns_res is not None:
                    self._record_slot_success(client, slot_name, model, provider, method_name, timeout_err)
                    return True, ns_res, None, {}
            except Exception as ns_err:
                logger.debug(f"Non-streaming fallback failed: {ns_err}")

        from monika.infrastructure.providers.provider_failover_classifier import FailoverReason

        reason = FailoverReason.NETWORK_TIMEOUT
        detail = (
            f" ({timeout_err})"
            if isinstance(timeout_err, (StreamTimeoutError, StreamSafetyTimeoutError))
            else f" after {slot_timeout:.0f}s"
        )
        last_error = f"Model {model} ({slot_name}) timed out in {method_name}{detail}"
        logger.warning(f"{last_error}. Trying next fallback...")
        ProviderCircuitBreaker.record_provider_failure(
            provider, is_server_or_timeout=True, reason="timeout", model=model
        )
        self._apply_slot_cooldown_backoff(slot_name)
        last_failed_dict = {
            "slot": slot_name,
            "model": model,
            "reason": reason.value,
            "detail": detail,
        }
        return False, None, last_error, last_failed_dict

    async def _handle_slot_exception(
        self,
        client: Any,
        slot_name: str,
        model: str,
        provider: str,
        method_name: str,
        kwargs: dict[str, Any],
        slot_retries: int,
        exc: Exception,
    ) -> tuple[bool, int, Any, Optional[dict[str, Any]]]:
        err_msg = str(exc).lower()
        if "response_format" in err_msg or "schema validation" in err_msg or "json_schema" in err_msg:
            _UNSUPPORTED_SCHEMA_ROUTES.add((provider, model))
            logger.warning(f"[{self.task_role}] Memoized unsupported response_format for {provider}/{model}")
            if "response_format" in kwargs and slot_retries < 1:
                slot_retries += 1
                kwargs.pop("response_format", None)
                logger.info(f"[{self.task_role}] Retrying {slot_name}/{model} in-place without response_format")
                return True, slot_retries, None, None

        from monika.infrastructure.providers.provider_failover_classifier import (
            FailoverReason,
            classify_error,
            extract_completion_ceiling,
        )

        reason, detail = classify_error(exc)
        logger.warning(
            f"[{self.task_role}] {slot_name}/{model} error: "
            f"reason={reason.value}, detail={detail}, type={type(exc).__name__}"
        )

        if reason.should_compress:
            if method_name in ["run_agent", "run_agent_from_messages", "run_tool_agent"]:
                logger.info(
                    f"[{self.task_role}] {reason.value} — propagating for upstream compaction (not failing over)"
                )
                raise exc
            logger.info(
                f"[{self.task_role}] {reason.value} in single-turn {method_name} — failing over to next fallback candidate."
            )

        if reason.is_completion_ceiling:
            ceiling = extract_completion_ceiling(exc)
            if ceiling and ceiling > 0 and slot_retries < 1:
                slot_retries += 1
                logger.info(
                    f"[{self.task_role}] Completion ceiling exceeded ({ceiling} tokens). "
                    f"Clamping max_tokens and retrying {slot_name} in-place."
                )
                if hasattr(client, "max_tokens"):
                    client.max_tokens = min(client.max_tokens, ceiling)
                if "max_tokens" in kwargs:
                    kwargs["max_tokens"] = min(kwargs["max_tokens"], ceiling)
                return True, slot_retries, None, None

        if reason.is_hard_quota_exhausted:
            logger.error(
                f"[{self.task_role}] Hard quota / credits exhausted for {provider}/{model}. "
                f"Blacklisting model for 7200s and failing over immediately."
            )
            ProviderCircuitBreaker.blacklist_model(provider, model, reason=reason.value, duration=7200.0)
            self._slot_cooldowns[slot_name] = time.time() + 7200.0
            return (
                False,
                slot_retries,
                exc,
                {
                    "slot": slot_name,
                    "model": model,
                    "reason": reason.value,
                    "detail": detail,
                },
            )

        is_hot_path = getattr(self, "task_role", "") in HOT_PATH_ROLES
        is_rate_or_auth = reason in (
            FailoverReason.RATE_LIMIT_API,
            FailoverReason.RATE_LIMIT_MODEL,
            FailoverReason.TRANSIENT_RATE_LIMIT,
            FailoverReason.UPSTREAM_RATE_LIMIT,
            FailoverReason.AUTH_TRANSIENT,
        )
        if is_rate_or_auth and self._try_rotate_api_key(client, slot_name, model, provider, exc, is_hot_path):
            return True, slot_retries, None, None

        can_failover = (
            reason.can_failover(is_hot_path=is_hot_path) if hasattr(reason, "can_failover") else reason.should_failover
        )
        if not can_failover and reason.max_retries > 0 and slot_retries < reason.max_retries:
            backoff = reason.backoff_seconds * (1.5**slot_retries)
            slot_retries += 1
            logger.info(
                f"[{self.task_role}] {reason.value} — retrying {slot_name} "
                f"after {backoff:.1f}s (attempt {slot_retries}/{reason.max_retries})"
            )
            if backoff > 0:
                await asyncio.sleep(backoff)
            return True, slot_retries, None, None

        is_server_or_timeout = reason in (
            FailoverReason.SERVER_ERROR,
            FailoverReason.NETWORK_TIMEOUT,
            FailoverReason.NETWORK_CONNECTION,
        )
        ProviderCircuitBreaker.record_provider_failure(
            provider, is_server_or_timeout=is_server_or_timeout, reason=reason.value, model=model
        )
        failure_scope = scope_for_failover_reason(reason)
        if failure_scope is not None:
            is_billing_only = reason in (FailoverReason.BILLING_EXHAUSTED, FailoverReason.HARD_QUOTA_EXHAUSTED)
            self._candidate_skipper.record_failure(
                self._identity_for_slot(provider, model, client),
                failure_scope,
                billing_only=is_billing_only,
            )
        if reason in (
            FailoverReason.AUTH_PERMANENT,
            FailoverReason.BILLING_EXHAUSTED,
            FailoverReason.HARD_QUOTA_EXHAUSTED,
            FailoverReason.MODEL_ENTITLEMENT,
            FailoverReason.MODEL_NOT_FOUND,
        ):
            cd_time = 7200.0 if reason.is_hard_quota_exhausted else 1800.0
            ProviderCircuitBreaker.blacklist_model(provider, model, reason=reason.value, duration=cd_time)

        if reason == FailoverReason.NETWORK_CONNECTION or "connection refused" in err_msg:
            EndpointBlackhole.blackhole_endpoint(model, ttl_seconds=30.0)
            EndpointBlackhole.blackhole_endpoint(provider, ttl_seconds=30.0)

        from monika.infrastructure.providers.base_provider import extract_retry_after

        retry_delay = extract_retry_after(exc)
        if retry_delay and retry_delay > 0:
            cd_duration = min(retry_delay, 1800.0)
            logger.info(
                f"[{self.task_role}] Honoring upstream Retry-After delay of {cd_duration:.1f}s for {slot_name}/{model}"
            )
            self._apply_slot_cooldown_backoff(slot_name, cooldown_seconds=cd_duration)
        else:
            self._apply_slot_cooldown_backoff(slot_name)

        if is_hot_path:
            logger.warning(
                f"[AutoFailover] HOT PATH role '{self.task_role}' automatically failing over "
                f"from {slot_name}/{model} due to {reason.value}. Zero-consent failover engaged."
            )
            self._schedule_hot_path_failover_alert(model, reason.value)

        return (
            False,
            slot_retries,
            exc,
            {
                "slot": slot_name,
                "model": model,
                "reason": reason.value,
                "detail": detail,
            },
        )

    _KEYLESS_OR_SESSION_PROVIDERS = frozenset({"antigravity", "claude_agent", "codex", "opencode", "ollama"})
    _SENTINEL_API_KEYS = frozenset({"antigravity_local_token", "ollama_no_key", "local", "dummy", "placeholder"})

    def _try_rotate_api_key(
        self,
        client: Any,
        slot_name: str,
        model: str,
        provider: str,
        exc: Exception,
        is_hot_path: bool,
    ) -> bool:
        try:
            from monika.infrastructure.credentials.credential_pool import CredentialPool
            from monika.infrastructure.providers.base_provider import extract_retry_after

            cred_pool = CredentialPool.get_instance()
            curr_key = getattr(client, "api_key", None) or getattr(client, "_api_key", None)
            prov_l = provider.lower()
            if prov_l in self._KEYLESS_OR_SESSION_PROVIDERS or (curr_key in self._SENTINEL_API_KEYS):
                if prov_l != "antigravity" or "antigravity_bridge" not in str(exc).lower():
                    pre_retry_delay = extract_retry_after(exc)
                    cred_pool.mark_model_rate_limited(provider, model, cooldown_seconds=pre_retry_delay or 60.0)
                return False

            if curr_key:
                pre_retry_delay = extract_retry_after(exc)
                cred_pool.report_rate_limit(provider, curr_key, model=model, retry_after=pre_retry_delay)
            next_key = cred_pool.get_key(provider, model=model, is_hot_path=is_hot_path)
            if next_key and next_key != curr_key:
                logger.info(
                    f"[{self.task_role}] In-flight key rotation for {provider} on {slot_name}. Retrying immediately."
                )
                if hasattr(client, "set_api_key") and callable(client.set_api_key):
                    client.set_api_key(next_key)
                else:
                    if hasattr(client, "api_key"):
                        setattr(client, "api_key", next_key)
                    if hasattr(client, "_api_key"):
                        setattr(client, "_api_key", next_key)
                    underlying = getattr(client, "client", None)
                    if underlying is not None and hasattr(underlying, "api_key"):
                        setattr(underlying, "api_key", next_key)
                return True
        except Exception as pool_err:
            logger.debug(f"Credential pool rotation pass-through: {pool_err}")
        return False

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
            except Exception:
                pass

        try:
            task = asyncio.create_task(_notify_failover_post_facto(self.task_role, failed_model, err_reason))
            self._background_tasks.add(task)
            task.add_done_callback(self._background_tasks.discard)
        except Exception:
            pass

    def _format_terminal_failure(
        self,
        method_name: str,
        is_budget_paused: bool,
        last_error: Any,
        last_failed_dict: Optional[dict[str, Any]],
    ) -> Any:
        if last_error is None:
            if is_budget_paused:
                last_error = (
                    f"AI Budget is paused and all paid candidate models were skipped "
                    f"(no eligible free fallback available or all failed) for task_role='{self.task_role}'"
                )
            else:
                last_error = "All candidate models skipped (active cooldown or provider circuits open)"

        logger.error(f"All fallback models failed for {method_name}. Last error: {last_error}")

        if method_name in ["generate", "generate_content", "classify_json", "system_one"]:
            return None
        if method_name in ["run_agent", "run_agent_from_messages"]:
            res: dict[str, Any] = {
                "success": False,
                "error": str(last_error),
                "tool_calls_made": 0,
                "turns": 0,
                "input_tokens": 0,
                "output_tokens": 0,
            }
            if isinstance(last_failed_dict, dict):
                res.update(last_failed_dict)
                res["success"] = False
                res["error"] = str(last_error)
            return res
        if method_name == "run_tool_agent":
            raise RuntimeError(f"All fallback models failed for run_tool_agent: {last_error}")

        raise RuntimeError(f"All fallback models failed. Last error: {last_error}")

    async def drain_background_tasks(self, timeout: float = 5.0) -> None:
        """Await pending post-failover logging/alert tasks cleanly on shutdown."""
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
        self._sync_runtime_hot_models()
        self._maybe_restore_primary()

        bypass_budget = kwargs.pop("_bypass_budget_check", False)
        explicit_timeout = kwargs.pop("_per_model_timeout", None)
        is_budget_paused = self._is_budget_paused_now(bypass_budget, bucket=self._budget_bucket)
        per_model_timeout = self._compute_per_model_timeout(method_name, explicit_timeout)
        models_to_try = self._resolve_candidate_models()

        last_error: Any = None
        last_failed_dict: Optional[dict[str, Any]] = None

        for slot_name, model in models_to_try:
            provider, skip_err = self._resolve_slot_provider_if_usable(
                slot_name, model, method_name, args, kwargs, is_budget_paused
            )
            if provider is None:
                if skip_err is not None:
                    last_error = skip_err
                continue

            client, canonical_slot_role, is_none_thinking = await self._create_and_configure_slot_client(
                slot_name, model
            )
            if not client:
                ProviderCircuitBreaker.record_provider_failure(
                    provider, is_server_or_timeout=False, reason="slot_client_unavailable", model=model
                )
                last_error = last_error or RuntimeError(
                    f"[{self.task_role}] Slot {slot_name} client unavailable for {provider}/{model}"
                )
                continue

            slot_retries = 0
            while True:
                method = getattr(client, method_name, None)
                if not callable(method):
                    logger.debug(f"Client {client} does not implement callable method '{method_name}'")
                    break

                slot_timeout = per_model_timeout
                safe_args: list[Any] = list(args)
                safe_kwargs: dict[str, Any] = dict(kwargs)
                try:
                    safe_args, safe_kwargs = await self._prepare_slot_call(
                        client,
                        method,
                        method_name,
                        model,
                        provider,
                        canonical_slot_role,
                        is_none_thinking,
                        args,
                        kwargs,
                    )
                    from monika.infrastructure.providers.capabilities import headroom_already_resolved

                    slot_timeout = self._compute_slot_timeout(
                        client, method_name, model, explicit_timeout, per_model_timeout, safe_kwargs
                    )
                    mark_resolved = method_name in (
                        "generate",
                        "generate_content",
                        "classify_json",
                        "run_tool_agent",
                        "run_tool_agent_stream",
                    ) and (
                        isinstance(safe_kwargs.get("max_tokens"), int)
                        and not isinstance(safe_kwargs.get("max_tokens"), bool)
                    )
                    with headroom_already_resolved(mark_resolved):
                        call_coro: Any = method(*safe_args, **safe_kwargs)
                        result = await asyncio.wait_for(call_coro, timeout=slot_timeout)

                    if (
                        method_name in ["run_agent", "run_agent_from_messages", "run_tool_agent"]
                        and isinstance(result, dict)
                        and result.get("success") is False
                    ):
                        last_failed_dict = result
                        last_error = result.get("error", "Unknown error in agent loop")
                        logger.warning(f"Model {model} ({slot_name}) failed in {method_name}: {last_error}")
                        self._apply_slot_cooldown_backoff(slot_name)
                        break

                    is_empty_res = (result is None) or (
                        method_name in ["generate", "generate_content"] and not str(result).strip()
                    )
                    if is_empty_res and method_name in ["generate", "classify_json", "generate_content"]:
                        logger.warning(f"Model {model} ({slot_name}) returned empty/None in {method_name}")
                        last_error = f"Model {model} ({slot_name}) returned empty/None response"
                        self._apply_slot_cooldown_backoff(slot_name)
                        break

                    if isinstance(result, dict):
                        result = dict(result)
                        is_jev_fallback = provider != "typesafe" and kwargs.get("jev_questions") is not None
                        if is_jev_fallback:
                            result["_is_fallback"] = True
                            result.setdefault("_confidence", None)
                            result.setdefault("_is_high_confidence", False)
                        elif slot_name != "primary":
                            result.setdefault("_is_fallback", True)
                        result["model_used"] = model

                    self._record_slot_success(client, slot_name, model, provider, method_name, last_error)
                    await self._emit_plugin_hook(
                        "post_llm_call",
                        task_role=self.task_role,
                        model=model,
                        method=method_name,
                        response=result,
                    )
                    return result

                except (asyncio.TimeoutError, StreamTimeoutError, StreamSafetyTimeoutError) as timeout_err:
                    handled, ns_res, timeout_last_err, timeout_failed = await self._handle_timeout_failure(
                        client,
                        method,
                        method_name,
                        slot_name,
                        model,
                        provider,
                        slot_timeout,
                        safe_args,
                        safe_kwargs,
                        timeout_err,
                    )
                    if handled:
                        return ns_res
                    last_error = timeout_last_err
                    last_failed_dict = timeout_failed
                    break

                except Exception as exc:
                    should_retry, slot_retries, exc_last_err, exc_failed = await self._handle_slot_exception(
                        client, slot_name, model, provider, method_name, kwargs, slot_retries, exc
                    )
                    if should_retry:
                        continue
                    last_error = exc_last_err
                    last_failed_dict = exc_failed
                    break

        return self._format_terminal_failure(method_name, is_budget_paused, last_error, last_failed_dict)

    def _get_client(self, slot_name: str = "primary") -> Optional[BaseLLMClient]:
        """Returns client instance for specified slot (defaults to active primary)."""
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
        cache_key = (str(slot_name), str(model))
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

    async def system_one(self, state: Any, questions: dict, timeout: float = 15.0, **kwargs: Any) -> Any:
        return await self._execute_with_fallback(
            "system_one", state=state, questions=questions, timeout=timeout, **kwargs
        )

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
