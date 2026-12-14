"""Turn-scoped tool selection helpers for ExecutionTiersComponent."""

from __future__ import annotations

import inspect
from typing import Any, Callable, Dict, List, Optional

from monika.application.agent.chat_intent_fusion import strip_internal_routing_wrappers
from monika.core.security.permission_policy import resolve_autonomy_mode


def _resolve_turn_tool_context(
    host: Any,
    message: str,
    client: Any,
) -> tuple[str, Optional[dict[str, Any]], Optional[str], Optional[str], Optional[list[str]]]:
    clean_message = strip_internal_routing_wrappers(str(message or ""))
    cached_decision = getattr(host, "_last_intent_decision", None)
    intent_signals = (
        cached_decision[1]
        if (
            isinstance(cached_decision, tuple)
            and len(cached_decision) == 2
            and cached_decision[0] == clean_message
            and isinstance(cached_decision[1], dict)
        )
        else None
    )
    model_name = host._safe_client_str(client, "model_name", "model") if client is not None else None
    provider_name = host._safe_client_str(client, "provider_name", "provider") if client is not None else None
    prior_tools: Optional[list[str]] = None
    last_ctx_map = getattr(host, "_last_turn_context", None)
    if isinstance(last_ctx_map, dict):
        ctx_key = str(getattr(host, "_active_turn_session_key", None) or getattr(host, "user_id", "") or "")
        last_ctx = last_ctx_map.get(ctx_key)
        if isinstance(last_ctx, dict) and last_ctx.get("prior_tools"):
            prior_tools = list(last_ctx["prior_tools"])
    return clean_message, intent_signals, model_name, provider_name, prior_tools


def select_tools_for_turn(
    host: Any,
    message: str,
    *,
    domain_profile: str = "trading",
    fallback_tools: Optional[List[Dict[str, Any]]] = None,
    default_tools: List[Dict[str, Any]],
    runtime_filter: Callable[..., Any],
    client: Any = None,
) -> List[Dict[str, Any]]:
    """Route turn tools via ChatToolRouter (`<= 16` default, adaptive `<= 8` for compact models)."""
    clean_message, intent_signals, model_name, provider_name, prior_tools = _resolve_turn_tool_context(
        host, message, client
    )
    router = getattr(host, "_tool_router", None)
    if router is not None:
        return list(
            router.route_tools_for_query(
                clean_message,
                domain=domain_profile,
                model_name=model_name,
                provider_name=provider_name,
                is_admin=getattr(host, "is_admin", None),
                intent_signals=intent_signals,
                prior_tools=prior_tools,
            )
        )
    raw_fb = list(fallback_tools or default_tools)
    if model_name or provider_name:
        filtered = runtime_filter(
            raw_fb,
            model_name=model_name or "",
            provider_name=provider_name or "",
            settings=getattr(host, "settings", None),
            domain_profile=domain_profile,
        )
        return list(filtered)[:16]
    return raw_fb[:16]


async def select_tools_for_turn_async(
    host: Any,
    message: str,
    *,
    domain_profile: str = "trading",
    fallback_tools: Optional[List[Dict[str, Any]]] = None,
    default_tools: List[Dict[str, Any]],
    runtime_filter: Callable[..., Any],
    client: Any = None,
) -> List[Dict[str, Any]]:
    """Async wrapper enabling two-stage Decision Model reranking when candidates exceed turn budget."""
    router = getattr(host, "_tool_router", None)
    async_fn = getattr(router, "route_tools_for_query_async", None) if router is not None else None
    if not callable(async_fn):
        return select_tools_for_turn(
            host,
            message,
            domain_profile=domain_profile,
            fallback_tools=fallback_tools,
            default_tools=default_tools,
            runtime_filter=runtime_filter,
            client=client,
        )
    clean_message, intent_signals, model_name, provider_name, prior_tools = _resolve_turn_tool_context(
        host, message, client
    )
    dec_clients: list[Any] = []
    primary_dec = getattr(host, "_client_intent", None)
    if primary_dec is not None:
        dec_clients.append(primary_dec)
    for fb_dec in getattr(host, "_client_intent_fallbacks", None) or ():
        if fb_dec is not None:
            dec_clients.append(fb_dec)

    raw_res = async_fn(
        clean_message,
        domain=domain_profile,
        model_name=model_name,
        provider_name=provider_name,
        is_admin=getattr(host, "is_admin", None),
        intent_signals=intent_signals,
        prior_tools=prior_tools,
        decision_clients=dec_clients or None,
    )
    res = await raw_res if inspect.isawaitable(raw_res) else raw_res
    return list(res) if isinstance(res, (list, tuple)) else []


def build_tier_guard_context(
    host: Any,
    *,
    domain_profile: str,
    task_role: str,
    tool_executor: Any,
    extra_guard_context: Optional[Dict[str, Any]] = None,
) -> tuple[str, Dict[str, Any]]:
    """Build merged guard_context for interactive tiers including resolved autonomy_mode."""
    normalized_domain = (domain_profile or "trading").strip().lower()
    plan_mode = task_role == "plan_architect"
    settings = getattr(host, "settings", None)
    cua_cfg = (settings or {}).get("cua") or {}
    eff_interface = str(getattr(host, "interface", "telegram") or "telegram").strip().lower()
    guard_context: Dict[str, Any] = {
        "allow_broker_write": False,
        "domain_profile": normalized_domain,
        "task_role": task_role,
        "interface": eff_interface,
        "is_plan_mode": plan_mode,
        "plan_mode": plan_mode,
        "interactive_chat": True,
        "hitl_interceptor_active": bool(getattr(tool_executor, "_monika_hitl_instrumented", False)),
        "allow_unprompted_screenshot": bool(
            cua_cfg.get("allow_unprompted_screenshot", False) if isinstance(cua_cfg, dict) else False
        ),
        "user_id": str(getattr(host, "user_id", "")),
        "is_admin": bool(getattr(host, "is_admin", False)),
    }
    if isinstance(extra_guard_context, dict) and extra_guard_context:
        guard_context.update(extra_guard_context)
    if "autonomy_mode" not in guard_context:
        guard_context["autonomy_mode"] = resolve_autonomy_mode(
            guard_context=guard_context,
            settings=settings,
            interface=eff_interface,
        )
    return normalized_domain, guard_context
