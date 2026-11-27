import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from monika.domain.ports.runtime_ports import (
    create_llm_client as create_client,
    get_db_session_scope,
    make_role_config,
)


@dataclass
class InvokeResult:
    model_name: str
    provider: str
    raw_output: Any
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    thinking_tokens: int = 0
    latency_s: float = 0.0
    error: Optional[str] = None
    extra: dict = field(default_factory=dict)


def _attach_usage_capture(client: Any) -> dict:
    """generate()/classify_json()/run_agent() semuanya memanggil
    self._save_token_usage(...) secara internal -- kita intercept di sini
    supaya dapat token count TANPA menulis ke TokenUsageLog produksi."""
    usage = {
        "input_tokens": 0,
        "output_tokens": 0,
        "cached_tokens": 0,
        "thinking_tokens": 0,
    }

    async def _capture(
        model_name: str,
        task_name: str,
        input_tokens: int,
        output_tokens: int,
        session: Any = None,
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
        **kwargs: Any,
    ) -> None:
        usage["input_tokens"] += input_tokens or 0
        usage["output_tokens"] += output_tokens or 0
        usage["cached_tokens"] += (cached_tokens or 0) + (kwargs.get("cached_tokens") or 0)
        usage["thinking_tokens"] += (thinking_tokens or 0) + (kwargs.get("thinking_tokens") or 0)

    client._save_token_usage = _capture
    return usage


def make_client(model_name: str, settings: dict, **role_kwargs) -> Any:
    return create_client(model_name, settings, make_role_config(**role_kwargs))


async def invoke_text(model_name, settings, system_prompt, prompt, **role_kwargs) -> InvokeResult:
    client = make_client(model_name, settings, **role_kwargs)
    usage = _attach_usage_capture(client)
    t0 = time.monotonic()
    try:
        timeout_s = float(role_kwargs.get("timeout_seconds", 120.0) or 120.0)
        async with asyncio.timeout(timeout_s):
            out = await client.generate(prompt, system=system_prompt)
        err = "Provider returned empty response (API call failed or quota exhausted)" if out is None else None
        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=out,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_tokens=usage.get("cached_tokens", 0),
            thinking_tokens=usage.get("thinking_tokens", 0),
            latency_s=time.monotonic() - t0,
            error=err,
        )
    except Exception as e:
        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=None,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_tokens=usage.get("cached_tokens", 0),
            thinking_tokens=usage.get("thinking_tokens", 0),
            latency_s=time.monotonic() - t0,
            error=str(e),
        )


async def invoke_json(model_name, settings, system_prompt, prompt, schema, **role_kwargs) -> InvokeResult:
    client = make_client(model_name, settings, **role_kwargs)
    usage = _attach_usage_capture(client)
    t0 = time.monotonic()
    try:
        timeout_s = float(role_kwargs.get("timeout_seconds", 120.0) or 120.0)
        async with asyncio.timeout(timeout_s):
            out = await client.classify_json(prompt, system_prompt=system_prompt, schema=schema)
        err = "Provider returned empty response (classification failed or quota exhausted)" if out is None else None
        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=out,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_tokens=usage.get("cached_tokens", 0),
            thinking_tokens=usage.get("thinking_tokens", 0),
            latency_s=time.monotonic() - t0,
            error=err,
        )
    except Exception as e:
        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=None,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_tokens=usage.get("cached_tokens", 0),
            thinking_tokens=usage.get("thinking_tokens", 0),
            latency_s=time.monotonic() - t0,
            error=str(e),
        )


async def invoke_agent(
    model_name, settings, session, system_prompt, user_message, tools, stage_name, **role_kwargs
) -> InvokeResult:
    client = make_client(model_name, settings, **role_kwargs)
    usage = _attach_usage_capture(client)
    t0 = time.monotonic()
    try:
        timeout_s = float(role_kwargs.get("timeout_seconds", 300.0) or 300.0)
        async with asyncio.timeout(timeout_s):
            result = await client.run_agent(
                session=session,
                system_prompt=system_prompt,
                user_message=user_message,
                tools=tools,
                stage_name=stage_name,
            )
        elapsed = time.monotonic() - t0
        in_tok = (result.get("input_tokens") if isinstance(result, dict) else None) or usage.get("input_tokens", 0)
        out_tok = (result.get("output_tokens") if isinstance(result, dict) else None) or usage.get("output_tokens", 0)
        cached_tok = (result.get("cached_tokens") if isinstance(result, dict) else None) or usage.get(
            "cached_tokens", 0
        )
        thinking_tok = (result.get("thinking_tokens") if isinstance(result, dict) else None) or usage.get(
            "thinking_tokens", 0
        )
        if not (isinstance(result, dict) and result.get("success")):
            err_msg = result.get("error", "agent run failed") if isinstance(result, dict) else "agent run failed"
            return InvokeResult(
                model_name=model_name,
                provider=client.__class__.__name__,
                raw_output=result,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cached_tokens=cached_tok,
                thinking_tokens=thinking_tok,
                latency_s=elapsed,
                error=err_msg,
            )
        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=result,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cached_tok,
            thinking_tokens=thinking_tok,
            latency_s=elapsed,
            extra={
                "tool_calls_made": result.get("tool_calls_made") if isinstance(result, dict) else None,
                "turns": result.get("turns") if isinstance(result, dict) else None,
            },
        )
    except Exception as e:
        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=None,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_tokens=usage.get("cached_tokens", 0),
            thinking_tokens=usage.get("thinking_tokens", 0),
            latency_s=time.monotonic() - t0,
            error=str(e),
        )


async def invoke_chat(model_name, settings, system_prompt, history, message, tools, **role_kwargs) -> InvokeResult:
    from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
    from monika.application.analysis.tools.tool_executor import ToolExecutor

    client = make_client(model_name, settings, **role_kwargs)
    usage = _attach_usage_capture(client)
    t0 = time.monotonic()
    try:
        normalized_messages = []
        for item in history or []:
            if isinstance(item, dict):
                role = str(item.get("role") or "user")
                if role == "model":
                    role = "assistant"
                content = item.get("content")
                if content is None and isinstance(item.get("parts"), list):
                    content = " ".join(str(p) for p in item["parts"])
                normalized_messages.append({"role": role, "content": content or ""})
        normalized_messages.append({"role": "user", "content": message})

        has_unified = any(
            UnifiedAgentLoop._get_real_client_method(client, m) is not None
            for m in ("run_tool_agent", "generate_with_tools", "generate_content", "generate")
        )
        if not has_unified:
            raise RuntimeError(
                "Benchmark chat client does not implement UnifiedAgentLoop interfaces "
                "(run_tool_agent/generate_with_tools/generate_content/generate)."
            )

        if tools:
            async with get_db_session_scope() as db_session:
                tool_exec = ToolExecutor(db_session, settings=settings, model_name=model_name)
                harness = UnifiedAgentLoop(
                    llm_client=client,
                    tool_executor=tool_exec,
                    settings=settings if isinstance(settings, dict) else {},
                    max_tool_turns=max(1, int(role_kwargs.get("max_turns", 6) or 6)),
                    domain_profile=str(role_kwargs.get("domain_profile") or "trading"),
                    task_role=str(role_kwargs.get("task_role") or "chat_telegram"),
                    guard_context={"allow_broker_write": False, "benchmark": True},
                )
                loop_res = await harness.run_loop(
                    session=db_session,
                    system_prompt=system_prompt,
                    messages=normalized_messages,
                    tools=list(tools),
                    stage_name=str(role_kwargs.get("stage_name") or "benchmark_chat"),
                )
        else:
            harness = UnifiedAgentLoop(
                llm_client=client,
                tool_executor=None,
                settings=settings if isinstance(settings, dict) else {},
                max_tool_turns=max(1, int(role_kwargs.get("max_turns", 6) or 6)),
                domain_profile=str(role_kwargs.get("domain_profile") or "trading"),
                task_role=str(role_kwargs.get("task_role") or "chat_telegram"),
                guard_context={"allow_broker_write": False, "benchmark": True},
            )
            loop_res = await harness.run_loop(
                session=None,
                system_prompt=system_prompt,
                messages=normalized_messages,
                tools=[],
                stage_name=str(role_kwargs.get("stage_name") or "benchmark_chat"),
            )
        result: Any = {
            "success": bool(loop_res.get("success", False)),
            "reply": str(loop_res.get("final_text") or ""),
            "content": str(loop_res.get("final_text") or ""),
            "error": loop_res.get("error"),
            "input_tokens": int(loop_res.get("input_tokens", 0) or 0),
            "output_tokens": int(loop_res.get("output_tokens", 0) or 0),
            "cached_tokens": int(loop_res.get("cached_tokens", 0) or 0),
            "thinking_tokens": int(loop_res.get("thinking_tokens", 0) or 0),
            "tool_calls_made": int(loop_res.get("tool_calls_made", 0) or 0),
            "turns": int(loop_res.get("turns", 0) or 0),
        }

        elapsed = time.monotonic() - t0
        in_tok = (result.get("input_tokens") if isinstance(result, dict) else None) or usage.get("input_tokens", 0)
        out_tok = (result.get("output_tokens") if isinstance(result, dict) else None) or usage.get("output_tokens", 0)
        cached_tok = (result.get("cached_tokens") if isinstance(result, dict) else None) or usage.get(
            "cached_tokens", 0
        )
        thinking_tok = (result.get("thinking_tokens") if isinstance(result, dict) else None) or usage.get(
            "thinking_tokens", 0
        )
        if isinstance(result, dict) and not result.get("success", True):
            return InvokeResult(
                model_name=model_name,
                provider=client.__class__.__name__,
                raw_output=result,
                input_tokens=in_tok,
                output_tokens=out_tok,
                cached_tokens=cached_tok,
                thinking_tokens=thinking_tok,
                latency_s=elapsed,
                error=result.get("error", "chat run failed"),
            )
        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=result,
            input_tokens=in_tok,
            output_tokens=out_tok,
            cached_tokens=cached_tok,
            thinking_tokens=thinking_tok,
            latency_s=elapsed,
        )
    except Exception as e:
        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=None,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_tokens=usage.get("cached_tokens", 0),
            thinking_tokens=usage.get("thinking_tokens", 0),
            latency_s=time.monotonic() - t0,
            error=str(e),
        )


async def invoke_custom(model_name, settings, fn, *args, **role_kwargs) -> InvokeResult:
    """Untuk task yang fungsi produksinya SUDAH menerima `client` sebagai
    parameter (bull/bear/judge analyst, risk_gate_llm, portfolio_manager)."""
    client = make_client(model_name, settings, **role_kwargs)
    usage = _attach_usage_capture(client)
    t0 = time.monotonic()
    try:
        out = await fn(client, *args)
        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=out,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_tokens=usage.get("cached_tokens", 0),
            thinking_tokens=usage.get("thinking_tokens", 0),
            latency_s=time.monotonic() - t0,
        )
    except Exception as e:
        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=None,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_tokens=usage.get("cached_tokens", 0),
            thinking_tokens=usage.get("thinking_tokens", 0),
            latency_s=time.monotonic() - t0,
            error=str(e),
        )


async def invoke_decision_model(
    model_name: str,
    settings: dict,
    state: Optional[dict],
    questions: Optional[list],
    prompt: str = "",
    schema: Optional[dict] = None,
    **role_kwargs,
) -> InvokeResult:
    """
    Invokes a fast Decision Model (<100ms target).
    Supports native Decision Models (Gemini Decision 1 / TypeSafe), or fast Generation Models in strict JSON classification mode.
    """
    import json

    role_kwargs.setdefault("max_tokens", 1024)
    role_kwargs.setdefault("temperature", 0.0)
    role_kwargs.setdefault("thinking", "none")

    client = make_client(model_name, settings, **role_kwargs)
    usage = _attach_usage_capture(client)
    t0 = time.monotonic()
    try:
        if hasattr(client, "classify_json") and (
            getattr(client, "supports_native_decisions", False) is True
            or "typesafe" in client.__class__.__name__.lower()
            or "jev" in model_name.lower()
        ):
            # Native Decision Model path
            out = await client.classify_json(
                prompt=prompt or "Evaluate state against questions",
                state=state or {},
                decision_questions=questions or [],
            )
        elif hasattr(client, "classify_json") and schema:
            # Standard classify_json with json schema
            formatted_prompt = f"STATE:\n{json.dumps(state or {}, indent=2)}\n\n{prompt}" if state else prompt
            out = await client.classify_json(
                formatted_prompt,
                schema=schema,
            )
        elif hasattr(client, "generate_content"):
            # Generation Model fallback
            sys_p = "You are an ultra-fast deterministic Decision Model evaluator. Output ONLY valid JSON."
            user_msg = (
                f"STATE:\n{json.dumps(state or {}, indent=2)}\n\n"
                f"QUESTIONS:\n{json.dumps(questions or [], indent=2)}\n\n"
                f"{prompt}"
            )
            raw = await client.generate_content(
                system_prompt=sys_p,
                user_message=user_msg,
                response_schema=schema,
                temperature=0.0,
            )
            if isinstance(raw, str):
                try:
                    out = json.loads(raw)
                except Exception:
                    out = {"raw_response": raw}
            else:
                out = raw
        else:
            # Base generate fallback
            formatted_prompt = f"STATE:\n{json.dumps(state or {}, indent=2)}\n\n{prompt}" if state else prompt
            raw_str = await client.generate(formatted_prompt, system="Output JSON only.")
            try:
                out = json.loads(raw_str or "{}")
            except Exception:
                out = {"raw_response": raw_str}

        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=out,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_tokens=usage.get("cached_tokens", 0),
            thinking_tokens=usage.get("thinking_tokens", 0),
            latency_s=time.monotonic() - t0,
        )
    except Exception as e:
        return InvokeResult(
            model_name=model_name,
            provider=client.__class__.__name__,
            raw_output=None,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            cached_tokens=usage.get("cached_tokens", 0),
            thinking_tokens=usage.get("thinking_tokens", 0),
            latency_s=time.monotonic() - t0,
            error=str(e),
        )
