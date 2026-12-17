"""Per-slot call preparation, capacity tier adaptation, signature hygiene, and timeouts."""

from __future__ import annotations

import inspect
import json
from typing import Any, Awaitable, Callable

from monika.infrastructure.providers.circuit_breaker import _UNSUPPORTED_SCHEMA_ROUTES
from monika.infrastructure.providers.failover.cooldown_state import _safe_clone, proxy_logger as logger


def adapt_generation_model_payload(method_name: str, safe_args: list[Any], safe_kwargs: dict[str, Any]) -> None:
    decision_q = safe_kwargs.get("decision_questions")
    if isinstance(decision_q, (dict, list)):
        from monika.core.primitives.decision_primitives import (
            decision_questions_to_schema,
            list_to_decision_questions,
        )

        if isinstance(decision_q, list):
            decision_q = list_to_decision_questions(decision_q)
        if method_name == "classify_json" and not safe_kwargs.get("schema"):
            safe_kwargs["schema"] = decision_questions_to_schema(
                decision_q, include_reasoning_trace=True, zero_based_score=True
            )
        elif method_name == "generate_content" and not safe_kwargs.get("response_schema"):
            safe_kwargs["response_schema"] = decision_questions_to_schema(
                decision_q, include_reasoning_trace=True, zero_based_score=True
            )

        criteria_bullets = []
        for q_name, q_obj in list(decision_q.items())[:8]:
            q_desc = str(getattr(q_obj, "instructions", "") or "").strip()
            if q_desc:
                criteria_bullets.append(f"- {q_name}: {q_desc}")
        if criteria_bullets:
            rubric_block = (
                "=== STRUCTURED DECISION EVALUATION RUBRIC ===\n"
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


async def emit_plugin_hook(hook_name: str, **payload: Any) -> None:
    try:
        from monika.domain.ports.llm_hooks import get_llm_plugin_hook_emitter

        emitter = get_llm_plugin_hook_emitter()
        if emitter is not None:
            await emitter(hook_name, **payload)
    except Exception as h_err:
        logger.debug(f"[LLMDispatch] {hook_name} notice: {h_err}")


def apply_prompt_sections(task_role: str, model: str, safe_kwargs: dict[str, Any]) -> None:
    try:
        from monika.domain.ports.llm_hooks import get_prompt_section_formatter

        formatter = get_prompt_section_formatter()
        if formatter is None:
            return
        ctx_info = {"task_role": task_role, "model": model}

        def _format_system_prompt(sys_val: Any) -> Any:
            if isinstance(sys_val, str):
                return formatter(sys_val, ctx_info)
            if isinstance(sys_val, (list, tuple)):
                return type(sys_val)(formatter(s, ctx_info) if isinstance(s, str) else s for s in sys_val)
            return sys_val

        if "system" in safe_kwargs:
            safe_kwargs["system"] = _format_system_prompt(safe_kwargs["system"])
        elif "system_prompt" in safe_kwargs:
            safe_kwargs["system_prompt"] = _format_system_prompt(safe_kwargs["system_prompt"])
    except Exception as ps_err:
        logger.debug(f"[LLMDispatch] prompt sections notice: {ps_err}")


async def prepare_slot_call(
    wrapper: Any,
    client: Any,
    method: Any,
    method_name: str,
    model: str,
    provider: str,
    canonical_slot_role: str,
    is_none_thinking: bool,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    emit_hook_fn: Callable[..., Awaitable[None]],
    apply_sections_fn: Callable[[str, dict[str, Any]], None],
) -> tuple[list[Any], dict[str, Any]]:
    safe_args = [_safe_clone(a) for a in args]
    safe_kwargs = {k: _safe_clone(v) for k, v in kwargs.items()}

    from monika.infrastructure.providers.base_provider import prepare_provider_call
    from monika.infrastructure.providers.capabilities import (
        get_model_capabilities,
        is_max_tokens_headroom_resolved,
    )

    wrapper_settings = getattr(wrapper, "settings", None) or getattr(
        getattr(wrapper, "factory", None), "_settings", None
    )
    client_tb = getattr(client, "thinking_budget", None)
    requested_tb = int(client_tb) if isinstance(client_tb, (int, float)) and not isinstance(client_tb, bool) else None
    client_temp = getattr(client, "temperature", 0.0)
    fallback_temp = (
        float(client_temp) if isinstance(client_temp, (int, float)) and not isinstance(client_temp, bool) else 0.0
    )
    kw_temp = safe_kwargs.get("temperature")
    raw_temp = float(kw_temp) if isinstance(kw_temp, (int, float)) and not isinstance(kw_temp, bool) else fallback_temp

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
        task_role=canonical_slot_role or wrapper.task_role,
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

    model_caps = get_model_capabilities(model)
    clean_mod_tb = str(model or "").strip().lower()
    is_free_tb = (
        clean_mod_tb in ("openrouter/free", "free") or ":free" in clean_mod_tb or clean_mod_tb.endswith("-free")
    )
    native_thinking_supported = bool(model_caps.supports_native_thinking) and not is_free_tb
    if prepared.thinking_enabled and prepared.thinking_budget > 0 and native_thinking_supported:
        safe_kwargs.setdefault("thinking_budget", prepared.thinking_budget)
    else:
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
        eff_role = canonical_slot_role or wrapper.task_role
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

    is_native_decision = getattr(client, "supports_native_decisions", False) is True
    if not is_native_decision:
        adapt_generation_model_payload(method_name, safe_args, safe_kwargs)

    await emit_hook_fn(
        "pre_llm_call",
        task_role=wrapper.task_role,
        model=model,
        method=method_name,
        kwargs=safe_kwargs,
    )
    apply_sections_fn(model, safe_kwargs)

    try:
        sig = inspect.signature(method)
        has_var_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if not has_var_kwargs:
            safe_kwargs = {k: v for k, v in safe_kwargs.items() if k in sig.parameters}
    except Exception as sig_err:
        logger.debug(f"[LLMDispatch] signature filter notice: {sig_err}")

    return safe_args, safe_kwargs


def compute_slot_timeout(
    wrapper: Any,
    client: Any,
    method_name: str,
    model: str,
    explicit_timeout: Any,
    per_model_timeout: float,
    safe_kwargs: dict[str, Any],
) -> float:
    if explicit_timeout is not None:
        return per_model_timeout

    from monika.core.analytics.gemini_model_families import (
        is_gemini_decision_model,
        is_gemini_interactions_agent_model,
    )

    if getattr(client, "supports_native_decisions", False) is True or is_gemini_decision_model(model):
        return min(float(per_model_timeout), 30.0)

    if is_gemini_interactions_agent_model(model):
        return max(float(per_model_timeout), 240.0)

    from monika.infrastructure.providers.capabilities import resolve_stale_timeout_floor

    raw_lvl = getattr(client, "thinking_level", None)
    model_thinking_level = (
        raw_lvl
        if isinstance(raw_lvl, str)
        else (wrapper.thinking_level if isinstance(wrapper.thinking_level, str) else None)
    )
    raw_budget = getattr(client, "thinking_budget", None)
    model_thinking_budget = (
        int(raw_budget)
        if isinstance(raw_budget, (int, float))
        else (
            int(wrapper._dynamic_thinking_budget)
            if isinstance(wrapper._dynamic_thinking_budget, (int, float))
            else None
        )
    )
    caps = getattr(client, "capabilities", None)
    supports_native_thinking = getattr(caps, "supports_native_thinking", False) is True

    if method_name in ["run_agent", "run_agent_from_messages"]:
        from monika.core.config.role_wall_clock import resolve_role_wall_clock_budget

        role_turns = float((getattr(wrapper, "role_config", None) or {}).get("max_tool_turns") or 15)
        domain_profile = str(safe_kwargs.get("domain_profile") or getattr(wrapper, "domain_profile", None) or "trading")
        _, resolved_wall = resolve_role_wall_clock_budget(
            getattr(wrapper, "settings", None),
            domain_profile=domain_profile,
            task_role=getattr(wrapper, "task_role", None),
        )
        wall_slot_floor = (resolved_wall + 240.0) if resolved_wall is not None else 0.0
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
            return max(per_model_timeout, model_floor, role_turns * 90.0, floor_budget, wall_slot_floor)
        return max(per_model_timeout, role_turns * 45.0, floor_budget, wall_slot_floor)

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


__all__ = [
    "adapt_generation_model_payload",
    "apply_prompt_sections",
    "compute_slot_timeout",
    "emit_plugin_hook",
    "prepare_slot_call",
]
