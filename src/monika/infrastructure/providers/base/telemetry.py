"""Shared provider telemetry, usage accounting, session affinity, and signature helpers."""

import hashlib
import json
import logging
from typing import Any, Dict, Optional

from monika.infrastructure.providers.base.token_flush import _get_token_usage_queue

logger = logging.getLogger("TradingAgent.LLMClient")


def infer_subsystem(task_role: Optional[str], task_name: Optional[str]) -> str:
    """Infer high-level subsystem category from role or task name."""
    txt = f"{task_role or ''} {task_name or ''}".lower()
    if "stage1" in txt or "fundamental" in txt:
        return "stage1"
    if "stage2" in txt or "per_asset" in txt or "session_trigger" in txt:
        return "stage2"
    if "debate" in txt:
        return "debate"
    if "news" in txt or "digest" in txt:
        return "news"
    if "risk" in txt or "adversarial" in txt or "adjudicat" in txt:
        return "risk_gate"
    if "specialist" in txt:
        return "specialist"
    if "telegram" in txt or "chat" in txt:
        return "telegram"
    if "reflection" in txt or "memory" in txt or "chronicle" in txt or "lesson" in txt:
        return "memory"
    return "system"


def infer_task_role(task_role: Optional[str], task_name: Optional[str], subsystem: Optional[str]) -> str:
    """Infer valid task_role from available task identifiers."""
    if task_role and str(task_role).strip() and str(task_role).strip().lower() != "unknown":
        return str(task_role).strip()
    txt = f"{task_name or ''} {subsystem or ''}".lower()
    if "fundamental" in txt or "stage1" in txt:
        return "stage1_fundamental"
    if "per_asset" in txt or "stage2" in txt:
        return "stage2_per_asset_primary"
    if "session_trigger" in txt:
        return "stage2_session_trigger"
    if "debate_bear" in txt or "bear" in txt:
        return "debate_bear"
    if "debate_bull" in txt or "bull" in txt:
        return "debate_bull"
    if "judge" in txt:
        return "debate_judge"
    if "news_class" in txt:
        return "news_classification"
    if "digest_macro" in txt or "macro_overview" in txt:
        return "news_digest_macro_overview"
    if "digest" in txt:
        return "news_digest"
    if "specialist_tech" in txt:
        return "specialist_technical"
    if "specialist_sent" in txt:
        return "specialist_sentiment"
    if "specialist_macro" in txt:
        return "specialist_macro"
    if "telegram" in txt or "chat" in txt:
        return "chat_fast"
    if "reflection" in txt:
        return "trade_reflection"
    if "risk" in txt or "portfolio" in txt:
        return "portfolio_synthesis"
    if "discovery" in txt or "strategy" in txt:
        return "strategy_discovery"
    return "default"


def build_session_affinity_headers(client_obj: Any) -> Dict[str, str]:
    """Generate session affinity headers to improve prompt cache hit rates across calls."""
    session_id = getattr(client_obj, "session_id", None) or getattr(client_obj, "_session_affinity_id", None)
    if not session_id:
        role = getattr(client_obj, "role", None) or getattr(client_obj, "task_role", "default")
        session_id = hashlib.sha256(f"tradeagent_{role}".encode("utf-8")).hexdigest()[:32]
        client_obj._session_affinity_id = session_id

    provider = str(getattr(client_obj, "provider_name", "")).lower()
    base_url = str(
        getattr(client_obj, "base_url", "") or getattr(getattr(client_obj, "client", None), "base_url", "")
    ).lower()
    if "openrouter" in provider or "openrouter" in base_url:
        return {"X-Session-ID": session_id}
    if "deepseek" in provider or "deepseek" in base_url:
        return {"X-Session-ID": session_id, "x-session-id": session_id}
    if "openai" in provider or "openai" in base_url:
        return {"X-Client-Request-ID": session_id}
    return {}


def preserve_reasoning_signatures(messages: list, target_provider: str) -> list:
    """Preserve provider-native opaque reasoning signatures while stripping incompatible ones."""
    if not messages or not isinstance(messages, list):
        return messages

    target_prov = (target_provider or "").lower()
    sanitized = []
    for msg in messages:
        if not isinstance(msg, dict):
            sanitized.append(msg)
            continue

        msg_copy = dict(msg)
        content = msg_copy.get("content")

        if msg_copy.get("role") == "assistant" and isinstance(content, list):
            filtered_content = []
            for block in content:
                if not isinstance(block, dict):
                    filtered_content.append(block)
                    continue

                block_type = block.get("type", "")
                if block_type == "redacted_thinking":
                    if "anthropic" in target_prov:
                        filtered_content.append(block)
                    continue

                if "thoughtSignature" in block and "gemini" not in target_prov:
                    block_clean = {k: v for k, v in block.items() if k != "thoughtSignature"}
                    filtered_content.append(block_clean)
                    continue

                if (block_type == "reasoning" or "encrypted_content" in block) and "codex" not in target_prov:
                    if block_type == "reasoning":
                        continue
                    block_clean = {k: v for k, v in block.items() if k != "encrypted_content"}
                    filtered_content.append(block_clean)
                    continue

                filtered_content.append(block)
            msg_copy["content"] = filtered_content

        sanitized.append(msg_copy)
    return sanitized


async def log_tool_call_record(
    client_obj: Any, session: Any, stage_name: str, tool_name: str, tool_input: dict, result: dict
) -> None:
    """Save tool call audit trail to ActivityLog using isolated session."""
    del session
    try:
        from datetime import datetime, timezone

        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import ActivityLog

        actor_name = getattr(client_obj, "role", getattr(client_obj, "model", "llm"))
        entry = ActivityLog(
            timestamp=datetime.now(timezone.utc),
            category="analysis",
            description=(
                f"[{stage_name}] {tool_name}({json.dumps(tool_input, ensure_ascii=False, default=str)[:200]}) "
                f"-> {json.dumps(result, ensure_ascii=False, default=str)[:300]}"
            ),
            actor=actor_name,
        )
        async with get_session() as log_session:
            log_session.add(entry)
            await log_session.commit()
    except Exception as e:
        logger.debug(f"Failed to log tool call: {e}")


def _emit_role_execution_observed(
    *,
    task_role: Optional[str],
    subsystem: Optional[str],
    model_name: str,
    status: str,
    execution_time_ms: Optional[int],
    symbol: Optional[str],
    cycle_id: Optional[str],
    error: Optional[str] = None,
) -> None:
    if not task_role:
        return
    try:
        from monika.core.primitives.event_bus import RoleExecutionObservedEvent, get_event_bus

        bus = get_event_bus()
        if not bus.get_subscribers(RoleExecutionObservedEvent):
            return
        bus.publish_nowait(
            RoleExecutionObservedEvent(
                task_role=str(task_role),
                subsystem=str(subsystem or ""),
                model_name=str(model_name or ""),
                status=str(status or "success"),
                execution_time_ms=execution_time_ms,
                symbol=symbol,
                cycle_id=cycle_id,
                error=error,
            )
        )
    except Exception as exc:
        logger.debug("RoleExecutionObservedEvent emit skipped: %s", exc)


async def save_token_usage_record(
    client_obj: Any,
    model_name: str,
    task_name: str,
    input_tokens: int,
    output_tokens: int,
    session=None,
    task_role: Optional[str] = None,
    subsystem: Optional[str] = None,
    symbol: Optional[str] = None,
    cycle_id: Optional[str] = None,
    cached_tokens: int = 0,
    cache_creation_tokens: int = 0,
    thinking_tokens: int = 0,
    execution_time_ms: Optional[int] = None,
    status: str = "success",
    slot_name: str = "primary",
    exact_cost: Optional[float] = None,
    is_direct_free_tier: Optional[bool] = None,
    is_paid: Optional[bool] = None,
    cost_source: Optional[str] = None,
    input_is_uncached: bool = False,
    thinking_is_separate: Optional[bool] = None,
    **kwargs: Any,
) -> None:
    """Persist comprehensive token usage telemetry to DB and in-cycle budgets."""
    if (
        input_tokens == 0
        and output_tokens == 0
        and cached_tokens == 0
        and cache_creation_tokens == 0
        and thinking_tokens == 0
    ):
        if str(status or "success").strip().lower() != "success":
            _emit_role_execution_observed(
                task_role=task_role or getattr(client_obj, "role", None) or getattr(client_obj, "task_role", None),
                subsystem=subsystem or getattr(client_obj, "subsystem", None),
                model_name=model_name,
                status=status,
                execution_time_ms=execution_time_ms,
                symbol=symbol or getattr(client_obj, "symbol", None),
                cycle_id=cycle_id or getattr(client_obj, "cycle_id", None),
                error=str(kwargs.get("error") or status),
            )
        return

    from monika.core.analytics.pricing import CanonicalUsage, cost_decimal_from_canonical, is_paid_model

    canon_usage = CanonicalUsage.from_counts(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cached_tokens,
        cache_creation_tokens=cache_creation_tokens,
        input_is_uncached=input_is_uncached,
    )
    normalized_total_input = (
        canon_usage.input_tokens + canon_usage.cache_read_tokens + canon_usage.cache_creation_tokens
    )
    normalized_output = canon_usage.output_tokens
    try:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import TokenUsageLog

        raw_role = (
            task_role
            or getattr(client_obj, "role", None)
            or getattr(client_obj, "task_role", None)
            or kwargs.get("task_role")
        )
        resolved_role = infer_task_role(raw_role, task_name, subsystem)
        resolved_subsystem = (
            subsystem
            or getattr(client_obj, "subsystem", None)
            or kwargs.get("subsystem")
            or infer_subsystem(resolved_role, task_name)
        )
        resolved_symbol = symbol or getattr(client_obj, "symbol", None) or kwargs.get("symbol")
        if not resolved_symbol and task_name and task_name.startswith("per_asset_"):
            resolved_symbol = task_name[len("per_asset_") :]
        resolved_cycle_id = cycle_id or getattr(client_obj, "cycle_id", None)
        if not resolved_cycle_id:
            try:
                from monika.core.telemetry.tracing.context import get_current_cycle_id

                resolved_cycle_id = get_current_cycle_id()
            except Exception as exc:
                logger.debug("Cycle ID context lookup skipped: %s", exc)

        provider_name = getattr(client_obj, "provider_name", None)
        if not provider_name:
            cls_name = (
                client_obj.__class__.__name__.replace("Provider", "")
                .replace("Client", "")
                .replace("Wrapper", "")
                .lower()
            )
            provider_name = cls_name or "llm"

        clean_thinking = max(0, int(thinking_tokens or 0))
        resolved_thinking_separate = (
            bool(thinking_is_separate)
            if thinking_is_separate is not None
            else (str(provider_name).strip().lower() == "gemini")
        )
        billable_output = normalized_output + (clean_thinking if resolved_thinking_separate else 0)
        billing_usage = (
            CanonicalUsage(
                input_tokens=canon_usage.input_tokens,
                output_tokens=billable_output,
                cache_read_tokens=canon_usage.cache_read_tokens,
                cache_creation_tokens=canon_usage.cache_creation_tokens,
                input_is_uncached=canon_usage.input_is_uncached,
            )
            if resolved_thinking_separate and clean_thinking > 0
            else canon_usage
        )

        resolved_is_paid = is_paid
        client_auth_method = getattr(client_obj, "antigravity_auth_method", None)
        from monika.core.config.antigravity_spec import (
            PAID_ANTIGRAVITY_AUTH_METHODS,
            is_antigravity_provider,
        )

        is_antigravity = (
            is_antigravity_provider(str(provider_name))
            or provider_name in ("antigravity_bridge", "agy_bridge")
            or (
                model_name
                and str(model_name)
                .lower()
                .startswith(("antigravity:", "antigravity/", "antigravity@", "agy:", "agy/", "agy@"))
            )
        )
        if resolved_is_paid is None:
            if is_antigravity:
                resolved_is_paid = client_auth_method in PAID_ANTIGRAVITY_AUTH_METHODS
            elif is_direct_free_tier is True:
                resolved_is_paid = False
            elif is_direct_free_tier is False:
                resolved_is_paid = True
            else:
                resolved_is_paid = is_paid_model(
                    model_name,
                    provider=provider_name,
                    is_direct_free_tier=is_direct_free_tier,
                )

        cost_estimate = None
        if exact_cost is not None and isinstance(exact_cost, (int, float)) and exact_cost >= 0:
            cost_estimate = round(float(exact_cost), 6)
        else:
            try:
                if resolved_is_paid is False:
                    cost_estimate = 0.0
                else:
                    dec_cost = cost_decimal_from_canonical(
                        model_name,
                        billing_usage,
                        provider=provider_name,
                        auth_method=client_auth_method,
                    )
                    cost_estimate = float(dec_cost)
            except Exception as exc:
                logger.debug("LLM call cost estimate calculation skipped: %s", exc)

        try:
            from monika.infrastructure.llm.cache_miss_detector import global_cache_miss_detector

            c_key = f"{resolved_subsystem or 'subsystem'}:{resolved_role or task_name or 'role'}:{model_name or 'model'}:{resolved_symbol or 'global'}"
            eff_prefix_hash = kwargs.get("prefix_hash")
            global_cache_miss_detector.check(
                cached_tokens=canon_usage.cache_read_tokens,
                cache_creation_tokens=canon_usage.cache_creation_tokens,
                model=model_name,
                input_tokens=normalized_total_input,
                context_key=c_key,
                prefix_hash=eff_prefix_hash,
            )
        except Exception as exc:
            logger.debug("Session token ledger logging skipped: %s", exc)

        try:
            from monika.infrastructure.llm.cycle_budget_guard import get_cycle_budget_guard

            guard = get_cycle_budget_guard(client_obj.settings)
            guard.record(
                input_tokens=normalized_total_input,
                output_tokens=normalized_output,
                thinking_tokens=thinking_tokens,
                cached_tokens=canon_usage.cache_read_tokens,
                cost_usd=cost_estimate or 0.0,
            )
        except Exception as exc:
            logger.debug("LLM tracing record skipped: %s", exc)

        try:
            from monika.infrastructure.llm.context_tracker import get_context_tracker

            tracker = get_context_tracker()
            tracker.record_usage(
                input_tokens=normalized_total_input,
                output_tokens=normalized_output,
                cached_tokens=canon_usage.cache_read_tokens,
                model=model_name,
                step=task_name or resolved_role or "general",
            )
        except Exception as exc:
            logger.debug("ContextTracker record_usage failed: %s", exc)

        try:
            from monika.core.telemetry.token_budgeter import TokenBudgetManager

            budgeter = TokenBudgetManager.get_instance(getattr(client_obj, "settings", None) or None)
            budgeter.record_usage(
                subsystem=str(resolved_subsystem or "general"),
                prompt_tokens=normalized_total_input,
                completion_tokens=billable_output,
                model=model_name,
                cached_tokens=canon_usage.cache_read_tokens,
                is_paid=bool(resolved_is_paid),
            )
        except Exception as exc:
            logger.debug("TokenBudgetManager record_usage failed: %s", exc)

        if not kwargs.get("from_agent_harness", False):
            try:
                from monika.core.telemetry.tracing.context import get_current_span_id, get_current_trace_id
                from monika.core.telemetry.tracing.tracer import get_tracer

                current_trace = get_current_trace_id()
                current_parent_span = get_current_span_id()
                if current_trace:
                    tracer = get_tracer()
                    role_label = resolved_role or task_name or model_name
                    llm_span_inst = tracer.start_span(
                        name=f"llm:{role_label}",
                        kind="llm",
                        attributes={
                            "llm.provider": provider_name,
                            "llm.model": model_name,
                            "llm.task_role": resolved_role or "unknown",
                            "input_tokens": normalized_total_input,
                            "output_tokens": normalized_output,
                            "cached_tokens": canon_usage.cache_read_tokens,
                            "thinking_tokens": thinking_tokens,
                            "cost_usd": cost_estimate or 0.0,
                            "cycle_id": resolved_cycle_id,
                            "symbol": resolved_symbol,
                        },
                        trace_id=current_trace,
                        parent_span_id=current_parent_span,
                    )
                    llm_span_inst.end()
            except Exception as tr_err:
                logger.debug(f"Direct LLM span trace recording non-fatal: {tr_err}")

        resolved_cost_source = cost_source
        if not resolved_cost_source:
            if exact_cost is not None and provider_name in ("openrouter", "openai"):
                resolved_cost_source = "openrouter_exact"
            elif is_antigravity:
                resolved_cost_source = "antigravity_paid_api" if resolved_is_paid else "antigravity_free_tier"
            elif provider_name == "gemini":
                resolved_cost_source = "gemini_paid_exact" if resolved_is_paid else "gemini_free_tier"
            elif not resolved_is_paid:
                resolved_cost_source = f"{provider_name}_free_tier"
            else:
                resolved_cost_source = f"{provider_name}_rate_card"

        log_entry = TokenUsageLog(
            provider=str(provider_name)[:64],
            model_name=str(model_name)[:160],
            task_name=task_name,
            task_role=resolved_role,
            subsystem=resolved_subsystem,
            symbol=resolved_symbol,
            cycle_id=resolved_cycle_id,
            input_tokens=normalized_total_input,
            output_tokens=normalized_output,
            thinking_tokens=clean_thinking,
            total_tokens=normalized_total_input + billable_output,
            cached_tokens=canon_usage.cache_read_tokens,
            cache_creation_tokens=canon_usage.cache_creation_tokens,
            cost_estimate=cost_estimate,
            is_paid=resolved_is_paid,
            cost_source=str(resolved_cost_source)[:64],
            execution_time_ms=execution_time_ms,
            status=status,
            slot_name=str(slot_name)[:40],
        )

        if session is not None:
            session.add(log_entry)
        else:
            try:
                q = _get_token_usage_queue()
                q.put_nowait(log_entry)
            except Exception:
                async with get_session() as s:
                    s.add(log_entry)
                    await s.commit()

        _emit_role_execution_observed(
            task_role=resolved_role,
            subsystem=resolved_subsystem,
            model_name=model_name,
            status=status,
            execution_time_ms=execution_time_ms,
            symbol=resolved_symbol,
            cycle_id=resolved_cycle_id,
            error=str(kwargs.get("error")) if str(status).lower() != "success" else None,
        )
    except Exception as e:
        logger.debug(f"Failed to log token usage: {e}")


__all__ = [
    "build_session_affinity_headers",
    "infer_subsystem",
    "infer_task_role",
    "log_tool_call_record",
    "preserve_reasoning_signatures",
    "save_token_usage_record",
]
