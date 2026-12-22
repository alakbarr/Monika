"""Candidate slot eligibility, credential/circuit verification, and client configuration."""

from __future__ import annotations

import asyncio
import inspect
import time
from typing import Any, Optional

from monika.infrastructure.providers.circuit_breaker import EndpointBlackhole, ProviderCircuitBreaker
from monika.infrastructure.providers.failover.cooldown_state import proxy_logger as logger


def _sync_role_cooldown_model(wrapper: Any, slot_name: str, model: str) -> None:
    """Clear slot cooldown if the slot now serves a different model after hot-swap/reload."""
    cd_models = getattr(wrapper, "_slot_cooldown_models", None)
    if not isinstance(cd_models, dict):
        return
    prev_model = cd_models.get(slot_name)
    if prev_model and prev_model != model:
        wrapper._slot_cooldowns.pop(slot_name, None)
        wrapper._slot_backoff_count.pop(slot_name, None)
        reasons = getattr(wrapper, "_slot_cooldown_reasons", None)
        if isinstance(reasons, dict):
            reasons.pop(slot_name, None)
        cd_models.pop(slot_name, None)
        if slot_name == "primary":
            wrapper._primary_cooldown_until = None


def sync_runtime_hot_models(wrapper: Any) -> None:
    """Apply hot-swapped primary and fallback models from UDMC ModelCatalogStore non-destructively."""
    from monika.core.models.store import ModelCatalogStore

    base_primary = getattr(wrapper, "_base_primary", wrapper.primary)
    base_fallbacks = list(getattr(wrapper, "_base_fallbacks", wrapper.fallbacks))
    try:
        store = ModelCatalogStore.get_instance()
        hot_primary = store.get_role_model(wrapper.task_role, "primary")

        wrapper.primary = hot_primary or base_primary
        _sync_role_cooldown_model(wrapper, "primary", wrapper.primary)

        rebuilt = list(base_fallbacks)
        for i in range(len(rebuilt)):
            slot_key = f"fallback_{i + 1}"
            hot_fb = store.get_role_model(wrapper.task_role, slot_key)
            if hot_fb:
                rebuilt[i] = hot_fb
            _sync_role_cooldown_model(wrapper, slot_key, rebuilt[i])
        wrapper.fallbacks = rebuilt
    except Exception:
        wrapper.primary = base_primary
        wrapper.fallbacks = base_fallbacks


def maybe_restore_primary(wrapper: Any) -> bool:
    """Check if primary provider cooldown has expired and restore it."""
    now = time.time()
    reasons = getattr(wrapper, "_slot_cooldown_reasons", None)
    expired = [s for s, t in wrapper._slot_cooldowns.items() if now >= t]
    for s in expired:
        wrapper._slot_cooldowns.pop(s, None)
        if isinstance(reasons, dict):
            reasons.pop(s, None)

    primary_cd = wrapper._slot_cooldowns.get("primary")
    if primary_cd is None and wrapper._primary_cooldown_until is not None:
        if now >= wrapper._primary_cooldown_until:
            wrapper._primary_cooldown_until = None
            wrapper.model = wrapper.primary
            wrapper._active_slot = "primary"
            return True
    elif primary_cd is not None:
        wrapper._primary_cooldown_until = primary_cd
        return False
    return False


def resolve_candidate_models(wrapper: Any) -> list[tuple[str, str]]:
    if wrapper._primary_cooldown_until or "primary" in wrapper._slot_cooldowns:
        models_to_try = [(f"fallback_{i + 1}", model) for i, model in enumerate(wrapper.fallbacks)]
        if not models_to_try:
            models_to_try = [("primary", wrapper.primary)]
    else:
        models_to_try = [("primary", wrapper.primary)] + [
            (f"fallback_{i + 1}", model) for i, model in enumerate(wrapper.fallbacks)
        ]

    now_ts = time.time()
    active_candidates = [
        (s, m) for s, m in models_to_try if not (s in wrapper._slot_cooldowns and wrapper._slot_cooldowns[s] > now_ts)
    ]
    if not active_candidates and models_to_try:
        earliest_slot, earliest_model = min(
            models_to_try,
            key=lambda sm: wrapper._slot_cooldowns.get(sm[0], float("inf")),
        )
        min_diff = wrapper._slot_cooldowns.get(earliest_slot, float("inf")) - now_ts
        if min_diff <= 60.0:
            logger.info(
                f"[{wrapper.task_role}] All models in cooldown — reviving near-expiry slot {earliest_slot} '{earliest_model}'"
            )
            wrapper._slot_cooldowns.pop(earliest_slot, None)
    return models_to_try


def apply_slot_cooldown_backoff(
    wrapper: Any,
    slot_name: str,
    *,
    cooldown_seconds: Optional[float] = None,
    model: Optional[str] = None,
) -> None:
    cnt = wrapper._slot_backoff_count.get(slot_name, 0)
    cd_duration = cooldown_seconds if cooldown_seconds is not None else min(60.0 * (2**cnt), 1800.0)
    wrapper._slot_cooldowns[slot_name] = time.time() + cd_duration
    wrapper._slot_backoff_count[slot_name] = cnt + 1
    cd_models = getattr(wrapper, "_slot_cooldown_models", None)
    if isinstance(cd_models, dict) and model:
        cd_models[slot_name] = model
    if slot_name == "primary":
        wrapper._primary_cooldown_until = wrapper._slot_cooldowns[slot_name]


def resolve_slot_provider_if_usable(
    wrapper: Any,
    slot_name: str,
    model: str,
    method_name: str,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    is_budget_paused: bool,
) -> tuple[Optional[str], Optional[str]]:
    """Check cooldowns, circuits, credentials, and TypeSafe constraints for a candidate slot."""
    if is_budget_paused and wrapper.factory.is_model_paid(model, role_config=wrapper.role_config, slot_name=slot_name):
        logger.warning(
            f"[{wrapper.task_role}] Budget paused: Skipping paid slot {slot_name} '{model}'. Falling back to free candidate."
        )
        return None, None

    _sync_role_cooldown_model(wrapper, slot_name, model)
    now = time.time()
    if slot_name in wrapper._slot_cooldowns and wrapper._slot_cooldowns[slot_name] > now:
        remaining = wrapper._slot_cooldowns[slot_name] - now
        logger.info(f"[{wrapper.task_role}] Skipping {slot_name} '{model}' (in cooldown for {remaining:.1f}s)")
        return None, None

    try:
        provider = wrapper.factory._resolve_provider(model, role_config=wrapper.role_config, slot_name=slot_name)
    except TypeError:
        provider = wrapper.factory._resolve_provider(model)

    from monika.core.analytics.gemini_model_families import (
        is_gemini_decision_model,
        is_gemini_interactions_agent_model,
    )
    from monika.infrastructure.providers.capabilities import (
        get_model_capabilities,
        is_openrouter_native_decision_model,
    )

    slot_caps = get_model_capabilities(model)
    is_decision_only_adapter = (
        provider == "typesafe"
        or is_gemini_decision_model(model)
        or (slot_caps.supports_native_decisions and not slot_caps.supports_tool_choice)
    )
    if is_decision_only_adapter:
        if method_name not in ("classify_json", "decide", "generate_content"):
            skip_err = f"Decision model '{model}' ({slot_name}) does not support '{method_name}' (decision-only engine)"
            logger.debug(f"[{wrapper.task_role}] Skipping {slot_name} '{model}' — {skip_err}")
            return None, skip_err
        lowered_model = str(model or "").lower()
        is_native_decide_model = is_gemini_decision_model(model) or (
            slot_caps.supports_native_decisions
            and (not lowered_model.startswith("openrouter/") or is_openrouter_native_decision_model(lowered_model))
        )
        if method_name == "decide" and not is_native_decide_model:
            skip_err = f"Model '{model}' ({slot_name}) does not support native decide()"
            logger.debug(f"[{wrapper.task_role}] Skipping {slot_name} '{model}' — {skip_err}")
            return None, skip_err
        if method_name == "generate_content" and not (
            kwargs.get("decision_questions") or kwargs.get("response_schema")
        ):
            skip_err = f"Decision model '{model}' ({slot_name}) requires decision_questions or response_schema for generate_content"
            logger.debug(f"[{wrapper.task_role}] Skipping {slot_name} '{model}' — {skip_err}")
            return None, skip_err
        if method_name == "classify_json" and not kwargs.get("decision_questions"):
            sch = kwargs.get("schema") or (args[2] if len(args) > 2 and isinstance(args[2], dict) else None)
            if isinstance(sch, dict) and sch.get("type") == "array":
                skip_err = (
                    f"Decision model '{model}' ({slot_name}) does not support top-level array schema in classify_json"
                )
                logger.debug(f"[{wrapper.task_role}] Skipping {slot_name} '{model}' — {skip_err}")
                return None, skip_err
            if not isinstance(sch, dict):
                skip_err = f"Decision model '{model}' ({slot_name}) does not support schemaless classify_json"
                logger.debug(f"[{wrapper.task_role}] Skipping {slot_name} '{model}' — {skip_err}")
                return None, skip_err

    if provider == "gemini" and is_gemini_interactions_agent_model(model):
        if method_name in ("run_tool_agent", "run_agent", "run_agent_from_messages", "decide"):
            skip_err = f"Cloud Antigravity Interactions model '{model}' ({slot_name}) does not support '{method_name}'"
            logger.debug(f"[{wrapper.task_role}] Skipping {slot_name} '{model}' — {skip_err}")
            return None, skip_err

    eff_task_role = str(kwargs.get("task_role") or wrapper.task_role)
    if not ProviderCircuitBreaker.is_provider_available(provider, model=model, task_role=eff_task_role):
        logger.info(f"[{eff_task_role}] Skipping {slot_name} '{model}' — provider '{provider}' circuit is OPEN")
        return None, None
    if ProviderCircuitBreaker.is_model_blacklisted(provider, model, task_role=eff_task_role):
        logger.info(f"[{eff_task_role}] Skipping {slot_name} '{model}' — model is blacklisted")
        return None, None
    if EndpointBlackhole.is_blackholed(model) or EndpointBlackhole.is_blackholed(provider):
        logger.info(f"[{wrapper.task_role}] Skipping {slot_name} '{model}' — endpoint/model is blackholed")
        return None, None

    try:
        from monika.infrastructure.credentials.credential_pool import get_credential_pool

        cred_pool = get_credential_pool()
        if cred_pool:
            total_prov_keys = cred_pool.total_keys(provider) if hasattr(cred_pool, "total_keys") else 0
            keyless_cds = getattr(cred_pool, "_keyless_model_cooldowns", {})
            keyless_until = float(keyless_cds.get((provider.lower(), model), 0.0) or 0.0)
            if keyless_until > time.time():
                logger.info(f"[{wrapper.task_role}] Skipping {slot_name} '{model}' — in keyless cooldown")
                return None, None
            if total_prov_keys > 0:
                if provider.lower() == "gemini":
                    try:
                        is_paid_slot = bool(
                            wrapper.factory.is_model_paid(model, role_config=wrapper.role_config, slot_name=slot_name)
                        )
                    except Exception:
                        is_paid_slot = False
                    slot_tier = "paid" if is_paid_slot else "free"
                    try:
                        avail = cred_pool.is_model_available(model, provider=provider, tier=slot_tier)
                    except TypeError:
                        avail = cred_pool.is_model_available(model, provider=provider)
                else:
                    try:
                        avail = cred_pool.is_model_available(model, provider=provider)
                    except TypeError:
                        avail = cred_pool.is_model_available(model)
                if not avail:
                    logger.info(
                        f"[{wrapper.task_role}] Skipping {slot_name} '{model}' — in CredentialPool model cooldown"
                    )
                    return None, None
            if (
                provider.lower()
                in {"openai", "anthropic", "gemini", "deepseek", "groq", "openrouter", "zai", "typesafe"}
                and hasattr(cred_pool, "has_provider_keys")
                and cred_pool.total_keys(provider) > 0
                and not cred_pool.has_provider_keys(provider)
            ):
                logger.info(
                    f"[{wrapper.task_role}] Skipping {slot_name} '{model}' — all '{provider}' credentials disabled"
                )
                return None, None
    except Exception as exc:
        logger.debug("Slot preflight credential check skipped: %s", exc)

    identity = wrapper._identity_for_slot(provider, model)
    should_skip_ident, skip_reason = wrapper._candidate_skipper.should_skip(identity)
    if should_skip_ident:
        logger.info(f"[{wrapper.task_role}] Skipping {slot_name} '{model}' — {skip_reason}")
        return None, None

    if wrapper.max_cost_per_call is not None and wrapper.factory.is_model_paid(
        model, role_config=wrapper.role_config, slot_name=slot_name
    ):
        try:
            from monika.core.analytics.pricing import get_price

            p = get_price(model)
            est_in = min(4096, wrapper.max_tokens // 2)
            est_out = min(2048, wrapper.max_tokens // 4)
            est_cost = (est_in / 1_000_000.0) * p.input + (est_out / 1_000_000.0) * p.output
            if est_cost > wrapper.max_cost_per_call:
                skip_msg = (
                    f"Slot '{slot_name}' model '{model}' baseline cost "
                    f"(${est_cost:.4f}) exceeds max_cost_per_call (${wrapper.max_cost_per_call:.4f})."
                )
                logger.warning(f"[{wrapper.task_role}] {skip_msg} Skipping slot.")
                return None, skip_msg
        except Exception as cost_err:
            logger.warning(f"[{wrapper.task_role}] Cost budget estimation failed closed for {slot_name}: {cost_err}")
            return None, str(cost_err)

    return provider, None


async def create_and_configure_slot_client(wrapper: Any, slot_name: str, model: str) -> tuple[Optional[Any], str, bool]:
    from monika.core.models.store import ModelCatalogStore

    snap = ModelCatalogStore.get_instance().get_snapshot()
    cache_key = (str(slot_name), str(model), snap.active_version, snap.settings_version)
    factory_fn = getattr(wrapper.factory, "_create_client_instance", None)
    cached_entry = wrapper._slot_clients.get(cache_key)
    client: Optional[Any] = None
    if cached_entry is not None and cached_entry[0] == factory_fn:
        client = cached_entry[1]
    if client is None:
        try:
            client = wrapper.factory._create_client_instance(
                model, wrapper.role_config, slot_name=slot_name, task_role=wrapper.task_role
            )
        except TypeError:
            client = wrapper.factory._create_client_instance(model, wrapper.role_config, slot_name=slot_name)
        if not client:
            return None, "", False
        wrapper._slot_clients[cache_key] = (factory_fn, client)

    client.role = wrapper.task_role
    client.task_role = wrapper.task_role
    if hasattr(wrapper, "_active_watchdog"):
        active_wd = getattr(wrapper, "_active_watchdog", None)
        if hasattr(client, "set_active_watchdog"):
            client.set_active_watchdog(active_wd)
        else:
            setattr(client, "_active_watchdog", active_wd)

    from monika.core.config.role_profiles import resolve_canonical_task_role
    from monika.infrastructure.llm.adaptive_thinking import PerSymbolAdaptiveThinkingAllocator

    canonical_slot_role = resolve_canonical_task_role(wrapper.task_role or "", warn=False)
    is_zero_role = canonical_slot_role.lower() in PerSymbolAdaptiveThinkingAllocator.ZERO_THINKING_ROLES
    is_none_thinking = (
        is_zero_role
        or str(getattr(wrapper, "thinking_level", "")).lower() in ("none", "off")
        or str(getattr(client, "thinking_level", "")).lower() in ("none", "off")
    )
    if not is_none_thinking and wrapper._dynamic_thinking_budget is not None:
        set_tb: Any = getattr(client, "set_thinking_budget", None)
        if callable(set_tb):
            res_tb: Any = set_tb(wrapper._dynamic_thinking_budget)
            if inspect.isawaitable(res_tb):
                await res_tb
        elif hasattr(client, "thinking_budget"):
            client.thinking_budget = wrapper._dynamic_thinking_budget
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


def record_slot_success(
    wrapper: Any,
    client: Any,
    slot_name: str,
    model: str,
    provider: str,
    method_name: str,
    last_error: Any,
    prior_errors: Optional[list[str]] = None,
    *,
    task_role: Optional[str] = None,
) -> None:
    eff_task_role = str(task_role or wrapper.task_role)
    wrapper.model = model
    wrapper._active_slot = slot_name
    wrapper.thinking_level = getattr(client, "thinking_level", wrapper.thinking_level)
    ProviderCircuitBreaker.record_provider_success(provider, model=model, task_role=eff_task_role)
    wrapper._candidate_skipper.record_success(wrapper._identity_for_slot(provider, model, client))
    wrapper._slot_backoff_count[slot_name] = 0
    wrapper._slot_cooldowns.pop(slot_name, None)
    reasons = getattr(wrapper, "_slot_cooldown_reasons", None)
    if isinstance(reasons, dict):
        reasons.pop(slot_name, None)
    if slot_name == "primary":
        wrapper._primary_cooldown_until = None
        return

    unique_errs = list(dict.fromkeys(str(e).strip()[:160] for e in (prior_errors or ()) if str(e).strip()))
    if unique_errs:
        prior_error_summary: str = " | ".join(unique_errs[:3])
    elif last_error is not None and str(last_error).strip():
        prior_error_summary = str(last_error).strip()[:160]
    else:
        prior_error_summary = f"primary/{wrapper.primary}: skipped (active cooldown/unavailable)"
    msg = (
        f"[LLMFallbackAudit] Task role '{wrapper.task_role}' downgraded from primary '{wrapper.primary}' "
        f"to {slot_name} '{model}' (method={method_name}, prior_error={prior_error_summary})"
    )
    logger.warning(msg)

    audit_db_ts = getattr(wrapper, "_last_fallback_audit_db_ts", None)
    now_mono = time.monotonic()
    should_persist_db = True
    if isinstance(audit_db_ts, dict):
        audit_key = (slot_name, model)
        prev_ts = float(audit_db_ts.get(audit_key, 0.0) or 0.0)
        if prev_ts > 0.0 and (now_mono - prev_ts) < 60.0:
            should_persist_db = False
        else:
            audit_db_ts[audit_key] = now_mono
    if not should_persist_db:
        return
    try:

        async def _record_fallback_log(text_msg: str) -> None:
            try:
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.models import ActivityLog

                async with get_session() as s:
                    s.add(ActivityLog(category="system", description=text_msg[:500], actor="llm_factory"))
                    await s.commit()
            except Exception as db_err:
                logger.debug(f"Failed to record fallback log to DB: {db_err}")

        task = asyncio.create_task(_record_fallback_log(msg))
        wrapper._background_tasks.add(task)
        task.add_done_callback(wrapper._background_tasks.discard)
    except Exception as exc:
        logger.debug("Failed scheduling background primary-restore task: %s", exc)


__all__ = [
    "apply_slot_cooldown_backoff",
    "create_and_configure_slot_client",
    "maybe_restore_primary",
    "record_slot_success",
    "resolve_candidate_models",
    "resolve_slot_provider_if_usable",
    "sync_runtime_hot_models",
]
