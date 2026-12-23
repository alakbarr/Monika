"""Slot failure/timeout classification, execution loop, alerts, and terminal formatting."""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any, Optional

from monika.infrastructure.llm.rate_limiting.streaming import StreamSafetyTimeoutError, StreamTimeoutError
from monika.infrastructure.providers.backend_identity import scope_for_failover_reason
from monika.infrastructure.providers.circuit_breaker import (
    HOT_PATH_ROLES,
    _UNSUPPORTED_SCHEMA_ROUTES,
    EndpointBlackhole,
    ProviderCircuitBreaker,
)
from monika.infrastructure.providers.failover.cooldown_state import (
    compute_per_model_timeout,
    proxy_logger as logger,
    try_rotate_api_key,
)
from monika.infrastructure.providers.failover.payload_adapter import compute_slot_timeout, emit_plugin_hook
from monika.infrastructure.providers.failover.slot_selector import (
    apply_slot_cooldown_backoff,
    record_slot_success,
    resolve_candidate_models,
    resolve_slot_provider_if_usable,
    sync_runtime_hot_models,
)

_MODEL_404_ALERT_LAST_TS: dict[tuple[str, str], float] = {}
_MODEL_404_DEBOUNCE_SECONDS: float = 3600.0
_VERIFICATION_ALERT_LAST_TS: dict[tuple[str, str], float] = {}
_VERIFICATION_ALERT_DEBOUNCE_SECONDS: float = 1800.0


def _schedule_debounced_live_event(wrapper: Any, event_name: str, payload: dict[str, Any]) -> None:
    """Schedule a live broadcast task safely without leaking unawaited coroutines."""
    try:
        from monika.core.streaming.live_event_hub import broadcast_live_event

        loop = asyncio.get_running_loop()
        task = loop.create_task(broadcast_live_event(event_name, payload))
        bg = getattr(wrapper, "_background_tasks", None)
        if isinstance(bg, set):
            bg.add(task)
            task.add_done_callback(bg.discard)
    except Exception:
        logger.debug("Debounced live event scheduling skipped (%s)", event_name)


def _schedule_debounced_404_alert(wrapper: Any, provider: str, model: str, detail: str) -> None:
    """Emit a rate-limited live alert when a cataloged model returns runtime 404 / NOT_FOUND."""
    key = (str(provider or "").lower(), str(model or ""))
    now_mono = time.monotonic()
    last_ts = _MODEL_404_ALERT_LAST_TS.get(key)
    if last_ts is not None and (now_mono - last_ts) < _MODEL_404_DEBOUNCE_SECONDS:
        return
    _MODEL_404_ALERT_LAST_TS[key] = now_mono
    logger.warning(
        "[ModelRuntime404] Provider '%s' returned NOT_FOUND for model '%s' (%s). "
        "Run 'monika models discover' or deprecate via UI/CLI.",
        provider,
        model,
        detail,
    )
    _schedule_debounced_live_event(
        wrapper,
        "model_runtime_404",
        {"provider": provider, "model": model, "detail": detail[:240], "task_role": wrapper.task_role},
    )


def _schedule_debounced_verification_alert(wrapper: Any, provider: str, model: str, detail: str) -> None:
    """Emit a rate-limited live alert when an upstream provider requires manual account verification."""
    key = (str(provider or "").lower(), str(getattr(wrapper, "_profile_id", "") or "default"))
    now_mono = time.monotonic()
    last_ts = _VERIFICATION_ALERT_LAST_TS.get(key)
    if last_ts is not None and (now_mono - last_ts) < _VERIFICATION_ALERT_DEBOUNCE_SECONDS:
        return
    _VERIFICATION_ALERT_LAST_TS[key] = now_mono
    logger.warning(
        "[ProviderVerificationRequired] Provider '%s' halted due to upstream verification challenge "
        "(model='%s', detail=%s). Complete manual account verification and run 'monika auth verify antigravity' "
        "(failing over to healthy fallback slots in the meantime).",
        provider,
        model,
        detail,
    )
    _schedule_debounced_live_event(
        wrapper,
        "provider_verification_required",
        {"provider": provider, "model": model, "detail": detail[:240], "task_role": wrapper.task_role},
    )


async def handle_timeout_failure(
    wrapper: Any,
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
    eff_task_role = str(safe_kwargs.get("task_role") or wrapper.task_role)
    if (
        getattr(client, "supports_non_streaming", True)
        and provider.lower() != "gemini"
        and safe_kwargs.get("stream", True)
        and method_name in ["generate", "generate_content"]
        and callable(method)
    ):
        try:
            logger.info(
                f"[{eff_task_role}] Stream timeout on {slot_name}/{model}, attempting 1x non-streaming fallback..."
            )
            ns_kwargs = dict(safe_kwargs)
            ns_kwargs["stream"] = False
            ns_coro: Any = method(*safe_args, **ns_kwargs)
            ns_res = await asyncio.wait_for(ns_coro, timeout=25.0)
            if ns_res is not None:
                record_slot_success(
                    wrapper,
                    client,
                    slot_name,
                    model,
                    provider,
                    method_name,
                    timeout_err,
                    task_role=eff_task_role,
                )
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
        provider, is_server_or_timeout=True, reason="timeout", model=model, task_role=eff_task_role
    )
    apply_slot_cooldown_backoff(wrapper, slot_name, model=model)
    last_failed_dict = {
        "slot": slot_name,
        "model": model,
        "reason": reason.value,
        "detail": detail,
    }
    return False, None, last_error, last_failed_dict


def _record_slot_circuit_and_blacklist(
    wrapper: Any,
    client: Any,
    provider: str,
    model: str,
    reason: Any,
    exc: Exception,
    detail: str,
    eff_task_role: str,
) -> bool:
    """Update lane-isolated circuit breaker, skipper, and model blacklist; return ``is_pool_exhausted``."""
    from monika.infrastructure.providers.provider_failover_classifier import FailoverReason

    is_server_or_timeout = reason in (
        FailoverReason.SERVER_ERROR,
        FailoverReason.NETWORK_TIMEOUT,
        FailoverReason.NETWORK_CONNECTION,
    )
    is_pool_exhausted = bool(getattr(exc, "all_keys_exhausted", False))
    if not is_pool_exhausted:
        ProviderCircuitBreaker.record_provider_failure(
            provider,
            is_server_or_timeout=is_server_or_timeout,
            reason=reason.value,
            model=model,
            task_role=eff_task_role,
        )
    failure_scope = scope_for_failover_reason(reason)
    if failure_scope is not None:
        is_billing_only = reason in (
            FailoverReason.BILLING,
            FailoverReason.BILLING_EXHAUSTED,
            FailoverReason.BILLING_EXHAUSTION,
            FailoverReason.HARD_QUOTA_EXHAUSTED,
        )
        wrapper._candidate_skipper.record_failure(
            wrapper._identity_for_slot(provider, model, client),
            failure_scope,
            billing_only=is_billing_only,
        )
    if reason in (
        FailoverReason.AUTH_PERMANENT,
        FailoverReason.BILLING,
        FailoverReason.BILLING_EXHAUSTED,
        FailoverReason.BILLING_EXHAUSTION,
        FailoverReason.HARD_QUOTA_EXHAUSTED,
        FailoverReason.MODEL_ENTITLEMENT,
        FailoverReason.MODEL_NOT_FOUND,
    ):
        cd_time = 7200.0 if reason.is_hard_quota_exhausted else 1800.0
        ProviderCircuitBreaker.blacklist_model(
            provider, model, reason=reason.value, duration=cd_time, task_role=eff_task_role
        )
        if reason == FailoverReason.MODEL_NOT_FOUND:
            _schedule_debounced_404_alert(wrapper, provider, model, detail)
        elif reason == FailoverReason.AUTH_PERMANENT and (
            "validation_required" in detail.lower() or "verification" in detail.lower()
        ):
            _schedule_debounced_verification_alert(wrapper, provider, model, detail)
    return is_pool_exhausted


async def handle_slot_exception(
    wrapper: Any,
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
    raw_body = str(getattr(exc, "body", "") or "").lower()
    if "antigravity_bridge_busy" in err_msg or "antigravity_bridge_busy" in raw_body:
        is_hot_path = getattr(wrapper, "task_role", "") in HOT_PATH_ROLES
        client_thinking = str(getattr(client, "thinking_level", "none") or "none").strip().lower()
        is_zero_thinking_hot_path = is_hot_path and client_thinking in ("none", "off", "")
        if not is_zero_thinking_hot_path and slot_retries < 2:
            from monika.infrastructure.providers.base_provider import extract_retry_after

            retry_delay = extract_retry_after(exc)
            delay = min(max(float(retry_delay or 5.0), 5.0), 10.0)
            slot_retries += 1
            logger.info(
                f"[{wrapper.task_role}] antigravity_bridge_busy on {slot_name}/{model} — "
                f"retrying after {delay:.1f}s (attempt {slot_retries}/2)"
            )
            await asyncio.sleep(delay)
            return True, slot_retries, None, None
        logger.warning(
            f"[{wrapper.task_role}] antigravity_bridge_busy on {slot_name}/{model} — "
            "failing over without poisoning circuit breaker or slot cooldown."
        )
        return (
            False,
            slot_retries,
            exc,
            {
                "slot": slot_name,
                "model": model,
                "reason": "transient_rate_limit",
                "detail": "Antigravity bridge busy",
            },
        )

    if "response_format" in err_msg or "schema validation" in err_msg or "json_schema" in err_msg:
        _UNSUPPORTED_SCHEMA_ROUTES.add((provider, model))
        logger.warning(f"[{wrapper.task_role}] Memoized unsupported response_format for {provider}/{model}")
        if "response_format" in kwargs and slot_retries < 1:
            slot_retries += 1
            kwargs.pop("response_format", None)
            logger.info(f"[{wrapper.task_role}] Retrying {slot_name}/{model} in-place without response_format")
            return True, slot_retries, None, None

    from monika.infrastructure.providers.provider_failover_classifier import (
        FailoverReason,
        classify_error,
        extract_completion_ceiling,
    )

    reason, detail = classify_error(exc)
    if reason == FailoverReason.INTERNAL_CLIENT_ERROR:
        logger.error(
            f"[InternalClientBug] [{wrapper.task_role}] {slot_name}/{model} local adapter exception: "
            f"reason={reason.value}, detail={detail}, type={type(exc).__name__}",
            exc_info=exc,
        )
    else:
        logger.warning(
            f"[{wrapper.task_role}] {slot_name}/{model} error: "
            f"reason={reason.value}, detail={detail}, type={type(exc).__name__}"
        )

    if reason.should_compress:
        if method_name in ["run_agent", "run_agent_from_messages", "run_tool_agent"]:
            logger.info(
                f"[{wrapper.task_role}] {reason.value} — propagating for upstream compaction (not failing over)"
            )
            raise exc
        logger.info(
            f"[{wrapper.task_role}] {reason.value} in single-turn {method_name} — failing over to next fallback candidate."
        )

    if reason.is_completion_ceiling:
        ceiling = extract_completion_ceiling(exc)
        if ceiling and ceiling > 0 and slot_retries < 1:
            slot_retries += 1
            logger.info(
                f"[{wrapper.task_role}] Completion ceiling exceeded ({ceiling} tokens). "
                f"Clamping max_tokens and retrying {slot_name} in-place."
            )
            if hasattr(client, "max_tokens"):
                client.max_tokens = min(client.max_tokens, ceiling)
            if "max_tokens" in kwargs:
                kwargs["max_tokens"] = min(kwargs["max_tokens"], ceiling)
            return True, slot_retries, None, None

    eff_task_role = str(kwargs.get("task_role") or wrapper.task_role)
    if reason.is_hard_quota_exhausted:
        logger.error(
            f"[{eff_task_role}] Hard quota / credits exhausted for {provider}/{model}. "
            f"Blacklisting model for 7200s and failing over immediately."
        )
        ProviderCircuitBreaker.blacklist_model(
            provider, model, reason=reason.value, duration=7200.0, task_role=eff_task_role
        )
        wrapper._slot_cooldowns[slot_name] = time.time() + 7200.0
        cd_models = getattr(wrapper, "_slot_cooldown_models", None)
        if isinstance(cd_models, dict):
            cd_models[slot_name] = model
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

    is_hot_path = getattr(wrapper, "task_role", "") in HOT_PATH_ROLES
    is_rate_or_auth = reason in (
        FailoverReason.RATE_LIMIT_API,
        FailoverReason.RATE_LIMIT_MODEL,
        FailoverReason.TRANSIENT_RATE_LIMIT,
        FailoverReason.UPSTREAM_RATE_LIMIT,
        FailoverReason.AUTH_TRANSIENT,
    )
    if is_rate_or_auth and try_rotate_api_key(wrapper.task_role, client, slot_name, model, provider, exc, is_hot_path):
        return True, slot_retries, None, None

    can_failover = (
        reason.can_failover(is_hot_path=is_hot_path) if hasattr(reason, "can_failover") else reason.should_failover
    )
    if (
        not can_failover
        and reason in (FailoverReason.MODEL_OVERLOADED, FailoverReason.OVERLOADED)
        and getattr(wrapper, "fallbacks", None)
        and (provider.lower() == "gemini" or bool(getattr(exc, "model_overloaded", False)))
    ):
        can_failover = True
    if not can_failover and reason.max_retries > 0 and slot_retries < reason.max_retries:
        from monika.infrastructure.providers.base_provider import extract_retry_after

        upstream_retry = extract_retry_after(exc)
        if (
            reason in (FailoverReason.TRANSIENT_RATE_LIMIT, FailoverReason.RATE_LIMIT_API, FailoverReason.RATE_LIMIT)
            and upstream_retry is not None
            and upstream_retry > 25.0
            and getattr(wrapper, "fallbacks", None)
        ):
            logger.info(
                f"[{wrapper.task_role}] {reason.value} on {slot_name}/{model} requested "
                f"{upstream_retry:.1f}s delay (>25s) — failing over immediately instead of stalling."
            )
        else:
            backoff = reason.backoff_seconds * (1.5**slot_retries)
            if upstream_retry is not None and upstream_retry > 0:
                backoff = max(backoff, upstream_retry)
            if backoff > 0:
                backoff += random.uniform(0.25, min(2.0, max(0.5, backoff * 0.15)))
            slot_retries += 1
            logger.info(
                f"[{wrapper.task_role}] {reason.value} — retrying {slot_name} "
                f"after {backoff:.1f}s (attempt {slot_retries}/{reason.max_retries})"
            )
            if backoff > 0:
                await asyncio.sleep(backoff)
            return True, slot_retries, None, None

    is_pool_exhausted = _record_slot_circuit_and_blacklist(
        wrapper, client, provider, model, reason, exc, detail, eff_task_role
    )

    if reason == FailoverReason.NETWORK_CONNECTION or "connection refused" in err_msg:
        EndpointBlackhole.blackhole_endpoint(model, ttl_seconds=30.0)
        EndpointBlackhole.blackhole_endpoint(provider, ttl_seconds=30.0)

    from monika.infrastructure.providers.base_provider import extract_retry_after

    earliest_ready = getattr(exc, "earliest_ready_in", None)
    retry_delay = extract_retry_after(exc)
    cooldown_reason = f"{reason.value}: {str(exc).strip()[:100]}"
    reasons = getattr(wrapper, "_slot_cooldown_reasons", None)
    if isinstance(reasons, dict):
        reasons[slot_name] = cooldown_reason
    if is_pool_exhausted and earliest_ready is not None:
        cd_duration = min(max(5.0, float(earliest_ready)), 1800.0)
        apply_slot_cooldown_backoff(wrapper, slot_name, cooldown_seconds=cd_duration, model=model)
    elif retry_delay and retry_delay > 0:
        cd_duration = min(retry_delay, 1800.0)
        logger.info(
            f"[{wrapper.task_role}] Honoring upstream Retry-After delay of {cd_duration:.1f}s for {slot_name}/{model}"
        )
        apply_slot_cooldown_backoff(wrapper, slot_name, cooldown_seconds=cd_duration, model=model)
    elif provider == "antigravity" and reason == FailoverReason.SERVER_ERROR:
        apply_slot_cooldown_backoff(wrapper, slot_name, cooldown_seconds=15.0, model=model)
    else:
        apply_slot_cooldown_backoff(wrapper, slot_name, model=model)

    if is_hot_path:
        logger.warning(
            f"[AutoFailover] HOT PATH role '{wrapper.task_role}' automatically failing over "
            f"from {slot_name}/{model} due to {reason.value}. Zero-consent failover engaged."
        )
        wrapper._schedule_hot_path_failover_alert(model, reason.value)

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


def format_terminal_failure(
    task_role: str,
    method_name: str,
    is_budget_paused: bool,
    last_error: Any,
    last_failed_dict: Optional[dict[str, Any]],
) -> Any:
    if last_error is None:
        if is_budget_paused:
            last_error = (
                f"AI Budget is paused and all paid candidate models were skipped "
                f"(no eligible free fallback available or all failed) for task_role='{task_role}'"
            )
        else:
            last_error = "All candidate models skipped (active cooldown or provider circuits open)"

    logger.error(f"All fallback models failed for {method_name}. Last error: {last_error}")

    if method_name in ["generate", "generate_content", "classify_json", "decide"]:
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


def _append_prior_error(prior_errors: list[str], entry: str) -> None:
    """Append a non-empty deduplicated failure reason for fallback audit logging."""
    if entry and entry not in prior_errors:
        prior_errors.append(entry)


async def execute_with_fallback(wrapper: Any, method_name: str, *args: Any, **kwargs: Any) -> Any:
    sync_runtime_hot_models(wrapper)
    wrapper._maybe_restore_primary()

    bypass_budget = kwargs.pop("_bypass_budget_check", False)
    explicit_timeout = kwargs.pop("_per_model_timeout", None)
    eff_task_role = str(kwargs.get("task_role") or wrapper.task_role)
    if not bypass_budget and eff_task_role.strip().lower() in ("position_guardian", "decision_position_guard"):
        bypass_budget = True
    eff_bucket = (
        wrapper._resolve_budget_bucket(eff_task_role)
        if eff_task_role != wrapper.task_role and hasattr(wrapper, "_resolve_budget_bucket")
        else wrapper._budget_bucket
    )
    is_budget_paused = wrapper._is_budget_paused_now(bypass_budget, bucket=eff_bucket)
    per_model_timeout = compute_per_model_timeout(eff_task_role, wrapper.role_config, method_name, explicit_timeout)
    models_to_try = resolve_candidate_models(wrapper)

    last_error: Any = None
    last_failed_dict: Optional[dict[str, Any]] = None
    prior_errors: list[str] = []

    if all(slot_name != "primary" for slot_name, _ in models_to_try):
        cd_until = wrapper._slot_cooldowns.get("primary") or wrapper._primary_cooldown_until
        rem_s = max(0.0, float(cd_until) - time.time()) if cd_until else 0.0
        reasons = getattr(wrapper, "_slot_cooldown_reasons", None)
        last_rsn = reasons.get("primary") if isinstance(reasons, dict) else None
        cd_summary = (
            f"primary/{wrapper.primary}: in cooldown ({rem_s:.0f}s remaining; {last_rsn})"
            if last_rsn
            else f"primary/{wrapper.primary}: in cooldown ({rem_s:.0f}s remaining)"
        )
        _append_prior_error(prior_errors, cd_summary)

    for slot_name, model in models_to_try:
        provider, skip_err = resolve_slot_provider_if_usable(
            wrapper, slot_name, model, method_name, args, kwargs, is_budget_paused
        )
        if provider is None:
            if skip_err is not None:
                last_error = skip_err
                _append_prior_error(prior_errors, str(skip_err))
            else:
                _append_prior_error(prior_errors, f"{slot_name}/{model}: skipped (cooldown/circuit/unavailable)")
            continue

        client, canonical_slot_role, is_none_thinking = await wrapper._create_and_configure_slot_client(
            slot_name, model
        )
        if not client:
            ProviderCircuitBreaker.record_provider_failure(
                provider,
                is_server_or_timeout=False,
                reason="slot_client_unavailable",
                model=model,
                task_role=eff_task_role,
            )
            slot_err_msg = f"[{wrapper.task_role}] Slot {slot_name} client unavailable for {provider}/{model}"
            last_error = last_error or RuntimeError(slot_err_msg)
            _append_prior_error(prior_errors, slot_err_msg)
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
                safe_args, safe_kwargs = await wrapper._prepare_slot_call(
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

                slot_timeout = compute_slot_timeout(
                    wrapper, client, method_name, model, explicit_timeout, per_model_timeout, safe_kwargs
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
                if (
                    method_name not in ("run_agent", "run_agent_from_messages")
                    and getattr(client, "supports_transport_slot", False) is True
                ):
                    async with client.acquire_transport_slot(queue_timeout=max(slot_timeout, 600.0)):
                        with headroom_already_resolved(mark_resolved):
                            call_coro: Any = method(*safe_args, **safe_kwargs)
                            result = await asyncio.wait_for(call_coro, timeout=slot_timeout)
                else:
                    with headroom_already_resolved(mark_resolved):
                        call_coro = method(*safe_args, **safe_kwargs)
                        result = await asyncio.wait_for(call_coro, timeout=slot_timeout)

                if (
                    method_name in ["run_agent", "run_agent_from_messages", "run_tool_agent"]
                    and isinstance(result, dict)
                    and result.get("success") is False
                ):
                    last_failed_dict = result
                    last_error = result.get("error", "Unknown error in agent loop")
                    logger.warning(f"Model {model} ({slot_name}) failed in {method_name}: {last_error}")
                    _append_prior_error(prior_errors, f"{slot_name}/{model}: {last_error}")
                    apply_slot_cooldown_backoff(wrapper, slot_name)
                    break

                is_empty_res = (result is None) or (
                    method_name in ["generate", "generate_content"] and not str(result).strip()
                )
                if is_empty_res and method_name in ["generate", "classify_json", "generate_content"]:
                    logger.warning(f"Model {model} ({slot_name}) returned empty/None in {method_name}")
                    last_error = f"Model {model} ({slot_name}) returned empty/None response"
                    _append_prior_error(prior_errors, str(last_error))
                    apply_slot_cooldown_backoff(wrapper, slot_name, model=model)
                    break

                if isinstance(result, dict):
                    result = dict(result)
                    is_native_decision = getattr(client, "supports_native_decisions", False) is True
                    is_decision_fallback = (not is_native_decision) and kwargs.get("decision_questions") is not None
                    if is_decision_fallback:
                        result["_is_fallback"] = True
                        result.setdefault("_confidence", None)
                        result.setdefault("_is_high_confidence", False)
                    elif slot_name != "primary":
                        result.setdefault("_is_fallback", True)
                    result["model_used"] = model

                record_slot_success(
                    wrapper,
                    client,
                    slot_name,
                    model,
                    provider,
                    method_name,
                    last_error,
                    prior_errors=prior_errors,
                    task_role=eff_task_role,
                )
                await emit_plugin_hook(
                    "post_llm_call",
                    task_role=wrapper.task_role,
                    model=model,
                    method=method_name,
                    response=result,
                )
                return result

            except (asyncio.TimeoutError, StreamTimeoutError, StreamSafetyTimeoutError) as timeout_err:
                handled, ns_res, timeout_last_err, timeout_failed = await handle_timeout_failure(
                    wrapper,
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
                _append_prior_error(prior_errors, f"{slot_name}/{model}: {timeout_last_err}")
                break

            except Exception as exc:
                should_retry, slot_retries, exc_last_err, exc_failed = await handle_slot_exception(
                    wrapper, client, slot_name, model, provider, method_name, kwargs, slot_retries, exc
                )
                if should_retry:
                    continue
                last_error = exc_last_err
                last_failed_dict = exc_failed
                _append_prior_error(prior_errors, f"{slot_name}/{model}: {exc_last_err}")
                break

    try:
        from monika.core.primitives.event_bus import RoleExecutionObservedEvent, get_event_bus

        bus = get_event_bus()
        if bus.get_subscribers(RoleExecutionObservedEvent):
            fail_model = str(last_failed_dict.get("model") or "") if isinstance(last_failed_dict, dict) else ""
            fail_msg = str(last_error or ("budget_paused" if is_budget_paused else "all_candidates_failed"))
            bus.publish_nowait(
                RoleExecutionObservedEvent(
                    task_role=str(wrapper.task_role),
                    subsystem="llm_failover",
                    model_name=fail_model,
                    status="failed",
                    error=fail_msg[:400],
                )
            )
    except Exception as emit_err:
        logger.debug("[SlotRunner] RoleExecutionObservedEvent emit skipped: %s", emit_err)

    return format_terminal_failure(wrapper.task_role, method_name, is_budget_paused, last_error, last_failed_dict)


__all__ = [
    "execute_with_fallback",
    "format_terminal_failure",
    "handle_slot_exception",
    "handle_timeout_failure",
]
