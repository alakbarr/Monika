# ==============================================================================
# Package: monika.application.agent.harness
# File: unified_agent_loop.py
# ==============================================================================

"""
Unified Multi-Turn ReAct Agent Loop (Next-Generation).
Single execution driver for all agent personas:
- Decoupled Macro Turn vs. Micro Step lifecycles (EGM approved).
- Financial & Data Freshness Governors ($0.25/turn ceiling, 15s data age check).
- In-flight operator steering drainage with provider-compliant role normalization.
- High-throughput parallel tool scheduling via OrderedToolScheduler.
- Bounded intra-batch resource dependency detection (read-after-write barriers).
- Event-sourced turn & step projection via SessionSurface.
- Max 3 bounded in-step retries on transient errors without turn penalties.
- Deterministic fail-closed behavior on fatal errors.
- Financial Shield: wraps broker communication & risk checks in asyncio.shield().
- Interrupted-in-flight tracking and automatic broker reconciliation hook.
- Anti-orphan synthetic tool result generation via ToolCallRecovery.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterator, Mapping
import copy
from dataclasses import dataclass, field
from decimal import Decimal
import inspect
import json
import logging
import re
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.security.tool_classification import is_broker_write_tool

from monika.application.agent.harness.session_surface import (
    SessionSurface,
    deep_freeze_message,
)
from monika.application.agent.harness.tool_scheduler import (
    OrderedToolScheduler,
    PlannedToolCall,
    ToolCallOutcome,
    ToolCallRecovery,
)
from monika.core.analytics.pricing import CanonicalUsage, cost_from_canonical, cost_usd
from monika.core.security.log_redactor import redact_sensitive_text

logger = logging.getLogger("Monika.Application.Agent.UnifiedAgentLoop")

MAX_IN_STEP_RETRIES: int = 3
DEFAULT_TURN_TIMEOUT_SECONDS: float = 360.0
DEFAULT_MAX_STEPS_PER_TURN: int = 20
DEFAULT_MAX_TURN_COST_USD: Optional[float] = 0.35
DEFAULT_MAX_TURN_WALL_CLOCK_SECONDS: Optional[float] = 45.0
DEFAULT_MAX_PARALLEL_TOOL_CALLS: int = 8

_DOMAIN_BUDGET_FALLBACKS: Dict[str, tuple[Optional[float], Optional[float]]] = {
    "trading": (0.35, 45.0),
    "coding": (3.50, 600.0),
    "research": (2.00, 300.0),
    "cua": (2.00, 300.0),
    "chat": (1.00, 120.0),
}


def calculate_turn_cost_usd(
    model_name: str,
    input_tokens: int,
    output_tokens: int,
    cached_tokens: int = 0,
) -> float:
    """Calculate estimated turn cost in USD via the canonical pricing engine."""
    return cost_usd(
        model_name=model_name,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
    )


def resolve_domain_turn_budgets(
    settings: Optional[Dict[str, Any]],
    domain_profile: str = "trading",
    task_role: Optional[str] = None,
) -> tuple[Optional[float], Optional[float]]:
    """Resolve (max_turn_cost_usd, max_wall_clock_seconds) from harness.domain_budgets and TaskRoleConfig."""
    cfg = settings or {}
    harness_cfg = cfg.get("harness", {}) if isinstance(cfg, dict) else getattr(cfg, "harness", {}) or {}
    if not isinstance(harness_cfg, dict):
        harness_cfg = dict(harness_cfg)
    domain_budgets = harness_cfg.get("domain_budgets", {}) or {}
    prof_cfg = domain_budgets.get(domain_profile, {}) if isinstance(domain_budgets, dict) else {}
    if prof_cfg and not isinstance(prof_cfg, dict):
        prof_cfg = dict(prof_cfg)

    fb_cost, fb_wall = _DOMAIN_BUDGET_FALLBACKS.get(domain_profile, (0.35, 45.0))
    cost_cap = prof_cfg.get("max_turn_cost_usd", fb_cost) if isinstance(prof_cfg, dict) else fb_cost
    wall_cap = prof_cfg.get("max_wall_clock_seconds", fb_wall) if isinstance(prof_cfg, dict) else fb_wall

    if task_role:
        llm_cfg = cfg.get("llm", {}) if isinstance(cfg, dict) else getattr(cfg, "llm", {}) or {}
        if not isinstance(llm_cfg, dict):
            llm_cfg = dict(llm_cfg)
        roles = llm_cfg.get("task_roles", {}) or {}
        role_cfg = roles.get(task_role, {}) if isinstance(roles, dict) else {}
        if role_cfg and not isinstance(role_cfg, dict):
            role_cfg = dict(role_cfg)
        if isinstance(role_cfg, dict):
            if role_cfg.get("max_turn_cost_usd") is not None:
                cost_cap = role_cfg["max_turn_cost_usd"]
            if role_cfg.get("max_wall_clock_seconds") is not None:
                wall_cap = role_cfg["max_wall_clock_seconds"]

    # Explicit 0 disables the per-turn ceiling
    resolved_cost = None if cost_cap is None or float(cost_cap) <= 0 else float(cost_cap)
    resolved_wall = None if wall_cap is None or float(wall_cap) <= 0 else float(wall_cap)
    return resolved_cost, resolved_wall


@dataclass
class AgentExecutionResult(Mapping[str, Any]):
    """
    Structured outcome of an agent execution loop.
    Implements Mapping protocol for backward-compatible dictionary access (e.g. res['final_text']).
    """

    success: bool
    final_text: str
    tool_calls_made: int
    turns: int
    steps: int
    input_tokens: int
    output_tokens: int
    thinking_tokens: int
    cached_tokens: int
    total_cost_usd: float
    context_messages: List[Dict[str, Any]]
    error: Optional[str] = None
    is_paid: bool = False
    is_billing_error: bool = False
    length_truncated: bool = False
    phase_latencies: Dict[str, float] = field(default_factory=dict)
    interrupted_tools: List[Dict[str, Any]] = field(default_factory=list)
    surface: Optional[SessionSurface] = None

    def to_dict(self) -> Dict[str, Any]:
        """Convert result to standard dictionary."""
        return {
            "success": self.success,
            "final_text": self.final_text,
            "tool_calls_made": self.tool_calls_made,
            "turns": self.turns,
            "steps": self.steps,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "thinking_tokens": self.thinking_tokens,
            "cached_tokens": self.cached_tokens,
            "total_cost_usd": self.total_cost_usd,
            "context_messages": self.context_messages,
            "error": self.error,
            "is_paid": self.is_paid,
            "is_billing_error": self.is_billing_error,
            "length_truncated": self.length_truncated,
            "phase_latencies": self.phase_latencies,
            "interrupted_tools": self.interrupted_tools,
        }

    def __getitem__(self, key: str) -> Any:
        return self.to_dict()[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.to_dict())

    def __len__(self) -> int:
        return len(self.to_dict())


class UnifiedAgentLoop:
    """
    Unified agent turn/step execution loop backed by SessionSurface.
    Coordinates LLM generation, tool execution with Financial Shielding,
    anti-orphan recovery, and transient in-step retries.
    """

    def __init__(
        self,
        llm_client: Any,
        tool_executor: Optional[Any] = None,
        settings: Optional[Dict[str, Any]] = None,
        execution_service: Optional[Any] = None,
        order_reconciler: Optional[Any] = None,
        max_tool_turns: int = 10,
        max_steps_per_turn: int = DEFAULT_MAX_STEPS_PER_TURN,
        per_turn_timeout_seconds: float = DEFAULT_TURN_TIMEOUT_SECONDS,
        max_turn_cost_usd: Optional[float] = None,
        max_turn_wall_clock_seconds: Optional[float] = None,
        max_parallel_tool_calls: int = DEFAULT_MAX_PARALLEL_TOOL_CALLS,
        domain_profile: str = "trading",
        task_role: Optional[str] = None,
        db_session: Optional[Any] = None,
        fallback_client: Optional[Any] = None,
        max_context_chars: Optional[int] = None,
    ) -> None:
        self.llm_client = llm_client
        self.fallback_client = fallback_client
        self.db_session = db_session
        self.max_context_chars = max_context_chars
        self.tool_executor = tool_executor
        self.settings = settings or {}
        self.execution_service = execution_service
        self.order_reconciler = order_reconciler
        self.max_tool_turns = max_tool_turns
        self.max_steps_per_turn = max_steps_per_turn
        cfg_turn_timeout = (
            (self.settings or {})
            .get("llm", {})
            .get(
                "per_turn_timeout_seconds",
                (self.settings or {}).get("harness", {}).get("per_turn_timeout_seconds", DEFAULT_TURN_TIMEOUT_SECONDS),
            )
        )
        self.per_turn_timeout_seconds = float(
            per_turn_timeout_seconds if per_turn_timeout_seconds != DEFAULT_TURN_TIMEOUT_SECONDS else cfg_turn_timeout
        )
        self.domain_profile = domain_profile
        self.task_role = task_role
        cfg_cost, cfg_wall = resolve_domain_turn_budgets(self.settings, domain_profile, task_role)
        self.max_turn_cost_usd = (
            (None if max_turn_cost_usd <= 0 else float(max_turn_cost_usd))
            if max_turn_cost_usd is not None
            else cfg_cost
        )
        self.max_turn_wall_clock_seconds = (
            (None if max_turn_wall_clock_seconds <= 0 else float(max_turn_wall_clock_seconds))
            if max_turn_wall_clock_seconds is not None
            else cfg_wall
        )
        self.max_parallel_tool_calls = max_parallel_tool_calls
        self._steering_queue: deque = deque()
        self._follow_up_queue: deque = deque()
        self._next_turn_tool_choice: Optional[Any] = None

        from monika.application.agent.empty_response_guard import EmptyResponseGuard
        from monika.application.agent.harness.general_tool_pruner import GeneralToolPruner
        from monika.application.agent.harness.physical_deliverable_gate import PhysicalDeliverableGate
        from monika.application.agent.harness.stall_guard import StallGuard
        from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger
        from monika.infrastructure.llm.context_compaction import ContextCompactionEngine

        self.empty_response_guard = EmptyResponseGuard()
        self.stall_guard = StallGuard(
            warning_threshold=int(self.settings.get("stall_warning_threshold", 10)),
            force_terminate_threshold=int(self.settings.get("stall_terminate_threshold", 15)),
        )
        self.compactor = ContextCompactionEngine(self.settings)
        self.verification_ledger = VerificationEvidenceLedger()
        self.physical_deliverable_gate = PhysicalDeliverableGate()
        self.general_tool_pruner = GeneralToolPruner()
        self._surface_node_0: Optional[Any] = None
        self._active_turn_task: Optional[asyncio.Task[Any]] = None
        self.todo_state: Optional[Any] = None

    @staticmethod
    def _stub_exploration_tools(tools: List[Dict[str, Any]], called_tools: Set[str]) -> List[Dict[str, Any]]:
        """Compress descriptions of already-called exploration tools to save context tokens."""
        stubbed: List[Dict[str, Any]] = []
        for tool in tools:
            if not isinstance(tool, dict):
                stubbed.append(tool)
                continue
            name = tool.get("name") or tool.get("function", {}).get("name", "")
            if (
                name in called_tools
                and not str(name).startswith("submit_")
                and name not in ("propose_action", "exit_plan_mode")
            ):
                cloned = dict(tool)
                short_desc = (
                    "Previously executed exploration tool (previously executed exploration tool; reuse prior data)."
                )
                if "function" in cloned and isinstance(cloned["function"], dict):
                    fn = dict(cloned["function"])
                    fn["description"] = short_desc
                    cloned["function"] = fn
                else:
                    cloned["description"] = short_desc
                stubbed.append(cloned)
            else:
                stubbed.append(tool)
        return stubbed

    def enqueue_steering(self, content: str, sender: str = "operator", mode: str = "immediate") -> None:
        """Queue an in-flight steering or follow-up directive."""
        from types import SimpleNamespace

        entry = SimpleNamespace(content=content, sender=sender, mode=mode)
        if mode == "follow_up":
            self._follow_up_queue.append(entry)
        else:
            self._steering_queue.append(entry)
            if (
                content.strip().upper().startswith(("ESTOP", "[ESTOP]", "HALT_AGENT", "ABORT_LOOP"))
                and self._active_turn_task is not None
                and not self._active_turn_task.done()
            ):
                self._active_turn_task.cancel()

    @staticmethod
    def get_mandatory_tool_for_stage(stage_name: str) -> Optional[str]:
        """Return mandatory submission tool for trading analysis stages."""
        s = (stage_name or "").lower()
        if s.startswith("per_asset_") or "stage_2" in s or "stage2" in s:
            return "submit_asset_analysis"
        if "fundamental" in s or "stage_1" in s or "stage1" in s:
            return "submit_fundamental_brief"
        return None

    def _is_tool_concurrency_safe(self, tool_name: str) -> bool:
        """
        Determine if a tool call is safe to run concurrently via fail-closed ToolBatchPlanner.
        """
        from monika.application.agent.harness.tool_batch_planner import ToolBatchPlanner

        if self.tool_executor is not None:
            reg = getattr(self.tool_executor, "registry", None) or getattr(self.tool_executor, "_registry", None)
        else:
            reg = None
        return ToolBatchPlanner(registry=reg).is_parallel_safe(tool_name)

    @staticmethod
    def _detect_intra_batch_dependencies(planned_calls: List[PlannedToolCall]) -> List[PlannedToolCall]:
        """
        Detect intra-batch read-after-write or write-after-write resource conflicts (EGM safeguard).
        If two calls touch the same target resource (file, symbol, or ticket) and at least one mutates it,
        demote subsequent calls to non-concurrency-safe barriers.
        """
        written_resources: Set[str] = set()
        resolved: List[PlannedToolCall] = []
        for call in planned_calls:
            args = call.arguments if isinstance(call.arguments, dict) else {}
            target_res = (
                str(args.get("file_path") or args.get("path") or args.get("symbol") or args.get("ticket") or "")
                .strip()
                .lower()
            )

            is_safe = call.is_concurrency_safe
            if target_res:
                if target_res in written_resources:
                    is_safe = False
                if not call.is_concurrency_safe:
                    written_resources.add(target_res)

            resolved.append(
                PlannedToolCall(
                    call_id=call.call_id,
                    name=call.name,
                    arguments=call.arguments,
                    is_concurrency_safe=is_safe,
                )
            )
        return resolved

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        """Determine if an LLM or network error is transient and eligible for in-step retry."""
        if exc is None:
            return False
        status_code = getattr(exc, "status_code", None)
        if status_code in (429, 500, 502, 503, 504, 529):
            return True
        msg = str(exc).lower()
        transient_signals = (
            "rate limit",
            "429",
            "too many requests",
            "overloaded",
            "500",
            "502",
            "503",
            "504",
            "529",
            "bad gateway",
            "gateway timeout",
            "service unavailable",
            "connection reset",
            "connection error",
            "timeout",
            "timed out",
            "temporary failure",
        )
        return any(sig in msg for sig in transient_signals)

    @staticmethod
    def _is_billing_error(exc: Optional[Exception]) -> bool:
        """Determine if an error is a non-retryable billing/quota failure."""
        if exc is None:
            return False
        if getattr(exc, "status_code", None) == 402:
            return True
        msg = str(exc).lower()
        return any(
            k in msg
            for k in (
                "402",
                "billing",
                "insufficient credits",
                "credit balance",
                "insufficient_quota",
                "quota exceeded",
            )
        )

    def _normalize_response_content(
        self, response: Any
    ) -> Tuple[List[Dict[str, Any]], Optional[str], Optional[str], int, int, int, int]:
        """Legacy AgentHarness adapter returning (blocks, stop_reason, reasoning, in_tok, out_tok, c_tok, th_tok)."""
        from monika.application.agent.scratchpad_guard import close_dangling_scratchpad

        try:
            tool_calls, final_text, stop_reason, in_tok, out_tok, think_tok, cached_tok = self._normalize_llm_response(
                response
            )
        except ValueError as err:
            if "choices" in str(err).lower():
                prov = str(getattr(self.llm_client, "provider_name", None) or "unknown")
                mdl = str(
                    getattr(self.llm_client, "model", None) or getattr(self.llm_client, "model_name", None) or "unknown"
                )
                self.empty_response_guard.record_empty_response(prov, mdl, "empty_choices")
            raise

        reasoning: Optional[str] = None
        extra_meta: Dict[str, Any] = {}
        choices = getattr(response, "choices", None)
        if isinstance(choices, (list, tuple)) and choices:
            msg_obj = getattr(choices[0], "message", None)
            if msg_obj is not None:
                rc = getattr(msg_obj, "reasoning_content", None)
                if isinstance(rc, str) and rc.strip():
                    reasoning = rc.strip()
                tsig = getattr(msg_obj, "thought_signature", None)
                if tsig is not None:
                    extra_meta["thought_signature"] = tsig
                rdet = getattr(msg_obj, "reasoning_details", None)
                if rdet is not None:
                    extra_meta["reasoning_details"] = rdet
                mextra = getattr(msg_obj, "model_extra", None)
                if isinstance(mextra, dict) and "extra_content" in mextra:
                    extra_meta["extra_content"] = mextra["extra_content"]
        self._last_normalized_extra = extra_meta

        if reasoning is None and final_text and ("<think>" in final_text or "<scratchpad>" in final_text):
            closed = close_dangling_scratchpad(final_text)
            import re

            m = re.search(r"<(?:think|scratchpad)>(.*?)</(?:think|scratchpad)>", closed, re.DOTALL)
            if m:
                reasoning = m.group(1).strip()

        blocks: List[Dict[str, Any]] = []
        raw_content = getattr(response, "content", None)
        if isinstance(raw_content, list):
            for b in raw_content:
                b_type = b.get("type") if isinstance(b, dict) else getattr(b, "type", None)
                if b_type == "thinking":
                    blocks.append(
                        {
                            "type": "thinking",
                            "thinking": b.get("thinking", "") if isinstance(b, dict) else getattr(b, "thinking", ""),
                            "signature": b.get("signature") if isinstance(b, dict) else getattr(b, "signature", None),
                        }
                    )
                elif b_type == "redacted_thinking":
                    blocks.append(
                        {
                            "type": "redacted_thinking",
                            "data": b.get("data", "") if isinstance(b, dict) else getattr(b, "data", ""),
                        }
                    )
                elif b_type == "text":
                    txt_val = b.get("text", "") if isinstance(b, dict) else getattr(b, "text", "")
                    if txt_val:
                        blocks.append({"type": "text", "text": txt_val})
                elif b_type in ("tool_use", "tool_call"):
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": b.get("id", "") if isinstance(b, dict) else getattr(b, "id", ""),
                            "name": b.get("name", "") if isinstance(b, dict) else getattr(b, "name", ""),
                            "input": b.get("input", {}) if isinstance(b, dict) else getattr(b, "input", {}),
                        }
                    )
        else:
            if final_text:
                blocks.append({"type": "text", "text": final_text})
            for tc in tool_calls:
                blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc.get("input", {})})
        return (blocks, stop_reason, reasoning, in_tok, out_tok, cached_tok, think_tok)

    def _apply_truncation_guardrail(
        self,
        messages: List[Dict[str, Any]],
        system_prompt: Any = "",
        stage_name: str = "general",
    ) -> List[Dict[str, Any]]:
        """Preserve first user message and extract key quantitative facts before trimming."""
        if not messages:
            return []
        facts: List[str] = []
        for m in messages:
            content = m.get("content")
            if isinstance(content, list):
                for b in content:
                    if isinstance(b, dict) and b.get("type") == "tool_result":
                        raw = str(b.get("content", ""))
                        try:
                            data = json.loads(raw)
                            if isinstance(data, dict):
                                if "atr_14" in data:
                                    facts.append(f"ATR_14={data['atr_14']}")
                                latest = data.get("latest")
                                if isinstance(latest, dict) and "close" in latest and "date" in latest:
                                    facts.append(f"Latest_Close={latest['close']} on {latest['date']}")
                                if "trend_5d" in data:
                                    facts.append(f"Trend_5d={data['trend_5d']}")
                                if "risk_sentiment" in data:
                                    facts.append(f"Risk_Sentiment={data['risk_sentiment']}")
                        except Exception:
                            pass
        summary = "CONTEXT WINDOW STATE SUMMARY: " + (", ".join(facts) if facts else "prior turns compacted")
        first = dict(messages[0])
        tail = [dict(m) for m in messages[-2:]] if len(messages) > 2 else []
        return [first, {"role": "user", "content": summary}, *tail]

    @staticmethod
    def compute_tool_signature(tool_name: str, arguments: Any) -> str:
        """Compute deterministic MD5 signature for a tool call and its arguments."""
        import hashlib

        try:
            args_str = json.dumps(arguments or {}, sort_keys=True, default=str)
        except Exception:
            args_str = str(arguments)
        digest = hashlib.md5(f"{tool_name}:{args_str}".encode("utf-8")).hexdigest()
        return f"{tool_name}:{digest}"

    @staticmethod
    def _safe_int(val: Any) -> int:
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return int(val)
        return 0

    @staticmethod
    def _normalize_llm_response(
        response: Any,
    ) -> Tuple[List[Dict[str, Any]], str, Optional[str], int, int, int, int]:
        """
        Extract text, tool calls, stop reason, and token usage from provider response.
        """
        tool_calls: List[Dict[str, Any]] = []
        final_text = ""
        stop_reason: Optional[str] = None
        input_tokens = 0
        output_tokens = 0
        thinking_tokens = 0
        cached_tokens = 0

        def _extract_tool_calls(raw_calls: Any) -> None:
            for tc in raw_calls or []:
                call_id = (
                    getattr(tc, "id", None)
                    or (tc.get("id") if isinstance(tc, dict) else None)
                    or f"call_{len(tool_calls)}"
                )
                fn = getattr(tc, "function", None) if not isinstance(tc, dict) else tc.get("function")
                if fn is not None:
                    name = getattr(fn, "name", "") if not isinstance(fn, dict) else fn.get("name", "")
                    raw_args = getattr(fn, "arguments", {}) if not isinstance(fn, dict) else fn.get("arguments", {})
                    if isinstance(raw_args, str):
                        try:
                            args = json.loads(raw_args) if raw_args.strip() else {}
                        except Exception:
                            args = {}
                    else:
                        args = raw_args or {}
                else:
                    name = getattr(tc, "name", "") if not isinstance(tc, dict) else tc.get("name", "")
                    args = (
                        getattr(tc, "arguments", getattr(tc, "input", {}))
                        if not isinstance(tc, dict)
                        else tc.get("arguments", tc.get("input", {}))
                    )
                tool_calls.append({"id": str(call_id), "name": str(name), "input": args})

        # Handle dict response (e.g. scripted/eval clients)
        if isinstance(response, dict):
            content = response.get("content")
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, dict):
                        b_type = block.get("type", "")
                        if b_type == "text":
                            final_text += str(block.get("text", ""))
                        elif b_type in ("tool_use", "tool_call"):
                            tool_calls.append(
                                {
                                    "id": block.get("id", f"call_{len(tool_calls)}"),
                                    "name": block.get("name", ""),
                                    "input": block.get("input", block.get("arguments", {})),
                                }
                            )
            elif isinstance(content, str):
                final_text = content
            if response.get("tool_calls"):
                _extract_tool_calls(response.get("tool_calls"))
            u = response.get("usage")
            if isinstance(u, dict):
                input_tokens = UnifiedAgentLoop._safe_int(u.get("input_tokens", u.get("prompt_tokens", 0)))
                output_tokens = UnifiedAgentLoop._safe_int(u.get("output_tokens", u.get("completion_tokens", 0)))
                thinking_tokens = UnifiedAgentLoop._safe_int(u.get("thinking_tokens", 0))
                cached_tokens = UnifiedAgentLoop._safe_int(u.get("cache_read_input_tokens", u.get("cached_tokens", 0)))
            sr = response.get("stop_reason", response.get("finish_reason"))
            stop_reason = str(sr) if sr is not None else None
            return (tool_calls, final_text, stop_reason, input_tokens, output_tokens, thinking_tokens, cached_tokens)

        # Handle OpenAI ChatCompletion response objects (choices[0].message)
        if hasattr(response, "choices") and not isinstance(getattr(response, "content", None), (str, list)):
            choices = response.choices
            if not choices:
                raise ValueError("LLM response choices list is empty or None")
            choice = choices[0]
            msg = getattr(choice, "message", None)
            if msg is None:
                raise ValueError("LLM response choice missing message")
            msg_content = getattr(msg, "content", None)
            if isinstance(msg_content, str):
                final_text = msg_content
            msg_tcs = getattr(msg, "tool_calls", None)
            if msg_tcs and isinstance(msg_tcs, (list, tuple)):
                _extract_tool_calls(msg_tcs)
            fr = getattr(choice, "finish_reason", None)
            if fr is not None and isinstance(fr, str):
                stop_reason = fr
            if hasattr(response, "usage") and response.usage:
                u = response.usage
                input_tokens = UnifiedAgentLoop._safe_int(getattr(u, "input_tokens", getattr(u, "prompt_tokens", 0)))
                output_tokens = UnifiedAgentLoop._safe_int(
                    getattr(u, "output_tokens", getattr(u, "completion_tokens", 0))
                )
                thinking_tokens = UnifiedAgentLoop._safe_int(
                    getattr(u, "thinking_tokens", 0)
                    or getattr(getattr(u, "completion_tokens_details", None), "reasoning_tokens", 0)
                )
                cached_tokens = UnifiedAgentLoop._safe_int(
                    getattr(u, "cache_read_input_tokens", 0)
                    or getattr(u, "cached_tokens", 0)
                    or getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0)
                )
            return (
                tool_calls,
                final_text,
                stop_reason,
                input_tokens,
                output_tokens,
                thinking_tokens,
                cached_tokens,
            )

        # Handle MockResponse / Anthropic response objects
        if hasattr(response, "content"):
            content = response.content
            if isinstance(content, list):
                for block in content:
                    if hasattr(block, "type"):
                        if block.type == "text" and hasattr(block, "text"):
                            final_text += block.text
                        elif block.type == "tool_use":
                            call_dict = {
                                "id": getattr(block, "id", f"call_{len(tool_calls)}"),
                                "name": getattr(block, "name", ""),
                                "input": getattr(block, "input", {}),
                            }
                            tool_calls.append(call_dict)
                    elif isinstance(block, dict):
                        b_type = block.get("type", "")
                        if b_type == "text":
                            final_text += block.get("text", "")
                        elif b_type in ("tool_use", "tool_call"):
                            call_dict = {
                                "id": block.get("id", f"call_{len(tool_calls)}"),
                                "name": block.get("name", ""),
                                "input": block.get("input", block.get("arguments", {})),
                            }
                            tool_calls.append(call_dict)
            elif isinstance(content, str):
                final_text = content

        if hasattr(response, "tool_calls") and isinstance(response.tool_calls, (list, tuple)) and response.tool_calls:
            _extract_tool_calls(response.tool_calls)

        if hasattr(response, "usage") and response.usage:
            u = response.usage
            input_tokens = UnifiedAgentLoop._safe_int(getattr(u, "input_tokens", getattr(u, "prompt_tokens", 0)))
            output_tokens = UnifiedAgentLoop._safe_int(getattr(u, "output_tokens", getattr(u, "completion_tokens", 0)))
            thinking_tokens = UnifiedAgentLoop._safe_int(getattr(u, "thinking_tokens", 0))
            cached_tokens = UnifiedAgentLoop._safe_int(
                getattr(u, "cache_read_input_tokens", 0)
                or getattr(u, "cached_tokens", 0)
                or getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0)
            )

        if hasattr(response, "stop_reason") and response.stop_reason is not None:
            stop_reason = str(response.stop_reason)

        return (
            tool_calls,
            final_text,
            stop_reason,
            input_tokens,
            output_tokens,
            thinking_tokens,
            cached_tokens,
        )

    async def _execute_tool_with_financial_shield(
        self,
        call_id: str,
        tool_name: str,
        arguments: Dict[str, Any],
        session: Optional[AsyncSession] = None,
        interrupted_tracker: Optional[List[Dict[str, Any]]] = None,
    ) -> ToolCallOutcome:
        """
        Execute tool call under financial shield if protected, returning structured outcome.
        Guarantees that broker mutations complete even if outer turn task is cancelled.
        """
        is_protected = is_broker_write_tool(tool_name)

        async def _run() -> Any:
            if self.tool_executor is not None:
                if hasattr(self.tool_executor, "execute"):
                    sig = inspect.signature(self.tool_executor.execute)
                    if "session" in sig.parameters:
                        return await self.tool_executor.execute(tool_name, arguments, session=session)
                    return await self.tool_executor.execute(tool_name, arguments)
                elif callable(self.tool_executor):
                    res_call = self.tool_executor(tool_name, arguments)
                    if inspect.isawaitable(res_call):
                        return await res_call
                    return res_call
            elif session is not None:
                from monika.application.analysis.tools.tool_executor import ToolExecutor

                fallback_exec = ToolExecutor(session)
                return await fallback_exec.execute(tool_name, arguments)
            return {"status": "error", "message": f"Tool executor not available for {tool_name}"}

        try:
            if tool_name == "submit_asset_analysis" and isinstance(arguments, dict):
                decision_val = str(arguments.get("decision") or "").lower()
                if decision_val in ("buy", "sell", "long", "short"):
                    target_sym = str(arguments.get("symbol") or getattr(self.tool_executor, "symbol", "") or "").upper()
                    prop_entry = arguments.get("entry_price")
                    prop_sl = arguments.get("stop_loss")
                    prop_tp = arguments.get("take_profit")
                    prop_lot = arguments.get("lot_size")
                    try:
                        prop_entry_f = float(prop_entry) if prop_entry is not None else None
                        prop_sl_f = float(prop_sl) if prop_sl is not None else None
                        prop_tp_f = float(prop_tp) if prop_tp is not None else None
                        prop_lot_f = float(prop_lot) if prop_lot is not None else None
                    except ValueError, TypeError:
                        prop_entry_f = prop_sl_f = prop_tp_f = prop_lot_f = None
                    is_intact, _ = self.verification_ledger.verify_proposal_integrity(
                        target_sym,
                        entry_price=prop_entry_f,
                        stop_loss=prop_sl_f,
                        take_profit=prop_tp_f,
                        lot_size=prop_lot_f,
                    )
                    if not is_intact and target_sym and prop_sl_f is not None and prop_entry_f is not None:
                        try:
                            from monika.domain.risk.position_sizing import calculate_lot_size

                            recalc_session = session or getattr(self.tool_executor, "session", None)
                            sizing_res = await calculate_lot_size(
                                symbol=target_sym,
                                entry_price=prop_entry_f,
                                stop_loss=prop_sl_f,
                                take_profit=prop_tp_f,
                                direction=decision_val,
                                session=recalc_session,
                                settings=self.settings,
                            )
                            if sizing_res and sizing_res.get("is_valid", True):
                                rec_lots = sizing_res.get("recommended_lots")
                                self.verification_ledger.record_tool_execution(
                                    "calculate_position_size",
                                    {
                                        "symbol": target_sym,
                                        "entry_price": prop_entry_f,
                                        "stop_loss": prop_sl_f,
                                        "take_profit": prop_tp_f,
                                        "lot_size": rec_lots,
                                    },
                                    sizing_res,
                                )
                                arguments["lot_size"] = rec_lots
                        except Exception as recalc_err:
                            logger.warning(f"[UnifiedAgentLoop] Auto-recalculating sizing failed: {recalc_err}")

            if is_protected:
                # Wrap protected broker/risk calls in asyncio.shield to prevent orphan order states
                res = await asyncio.shield(_run())
            else:
                res = await _run()

            res_dict = res if isinstance(res, dict) else {"content": str(res)}
            self.verification_ledger.record_tool_execution(
                tool_name,
                arguments if isinstance(arguments, dict) else {},
                res_dict,
            )
            status_val = str(res_dict.get("status", "")).lower() if isinstance(res_dict, dict) else ""
            is_err = status_val in ("validation_failed", "error", "failed", "rejected")
            content_str = json.dumps(res) if isinstance(res, (dict, list)) else str(res)
            return ToolCallOutcome(
                call_id=call_id,
                name=tool_name,
                content=content_str,
                is_error=is_err,
            )
        except asyncio.CancelledError:
            logger.warning(
                f"[UnifiedAgentLoop] Financial tool '{tool_name}' ({call_id}) interrupted in-flight by cancellation."
            )
            if interrupted_tracker is not None:
                interrupted_tracker.append({"call_id": call_id, "name": tool_name, "arguments": arguments})
            raise
        except Exception as ex:
            logger.error(f"[UnifiedAgentLoop] Tool '{tool_name}' raised execution exception: {ex}")
            return ToolCallOutcome(
                call_id=call_id,
                name=tool_name,
                content=f"Tool execution failed: {ex}",
                is_error=True,
                error_code="EXECUTION_EXCEPTION",
            )

    async def run_loop(
        self,
        session: Optional[AsyncSession],
        system_prompt: Any,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_turns: Optional[int] = None,
        max_steps_per_turn: Optional[int] = None,
        stage_name: str = "general",
        timeout_seconds: Optional[float] = None,
        surface: Optional[SessionSurface] = None,
        steering_queue: Optional[Any] = None,
        max_turn_cost_usd: Optional[float] = None,
        max_turn_wall_clock_seconds: Optional[float] = None,
        max_parallel_tool_calls: Optional[int] = None,
        state: Optional[Any] = None,
        cycle_id: Optional[str] = None,
        enforce_mandatory_when_unequipped: bool = False,
    ) -> AgentExecutionResult:
        """
        Execute the unified ReAct loop with decoupled Macro Turns and Micro Steps (EGM approved).
        """
        effective_max_turns = max_turns or self.max_tool_turns
        effective_max_steps = max_steps_per_turn or self.max_steps_per_turn
        effective_timeout = timeout_seconds or self.per_turn_timeout_seconds
        if max_turn_cost_usd is not None:
            effective_turn_cost_limit = None if max_turn_cost_usd <= 0 else float(max_turn_cost_usd)
        else:
            effective_turn_cost_limit = self.max_turn_cost_usd
        if max_turn_wall_clock_seconds is not None:
            effective_wall_clock_limit = (
                None if max_turn_wall_clock_seconds <= 0 else float(max_turn_wall_clock_seconds)
            )
        else:
            effective_wall_clock_limit = self.max_turn_wall_clock_seconds
        effective_parallel_calls = (
            max_parallel_tool_calls if max_parallel_tool_calls is not None else self.max_parallel_tool_calls
        )

        start_time = time.monotonic()
        deadline = start_time + effective_timeout

        active_surface = surface or SessionSurface()
        interrupted_tools: List[Dict[str, Any]] = []

        # Scoping Discipline: append system/message and initial messages strictly at session start
        if not active_surface.nodes:
            volatile_overlay = ""
            resolved_sys: Any = system_prompt
            if isinstance(system_prompt, tuple) and len(system_prompt) >= 2:
                resolved_sys = system_prompt[0]
                volatile_overlay = str(system_prompt[1] or "")
            else:
                assemble_fn = getattr(system_prompt, "assemble", None)
                if callable(assemble_fn):
                    provider_name = str(getattr(self.llm_client, "provider_name", "default") or "default").lower()
                    resolved_sys = assemble_fn(provider=provider_name, quarantine_volatile=True)
                    volatile_overlay = str(getattr(system_prompt, "tier3_volatile", "") or "")

            system_update_note = ""
            if self._surface_node_0 is None and resolved_sys:
                self._surface_node_0 = resolved_sys
            elif self._surface_node_0 is not None and resolved_sys and resolved_sys != self._surface_node_0:
                system_update_note = f"[SYSTEM INSTRUCTION UPDATE]: {resolved_sys}"
            effective_sys = self._surface_node_0 if self._surface_node_0 is not None else resolved_sys
            if effective_sys:
                active_surface.append_event(
                    event_type="system/message",
                    message={"role": "system", "content": effective_sys},
                    surface_op="append",
                )
            cloned_msgs = [dict(m) for m in messages]
            if volatile_overlay:
                overlay_block = f"<volatile_overlay>\n{volatile_overlay}\n</volatile_overlay>"
                injected_overlay = False
                for m_copy in reversed(cloned_msgs):
                    if m_copy.get("role") == "user" and isinstance(m_copy.get("content"), str):
                        m_copy["content"] = f"{m_copy['content']}\n\n{overlay_block}"
                        injected_overlay = True
                        break
                if not injected_overlay:
                    cloned_msgs.append({"role": "user", "content": overlay_block})
            for m_copy in cloned_msgs:
                role = m_copy.get("role", "user")
                evt_type = "user/message" if role == "user" else "assistant/message"
                active_surface.append_event(
                    event_type=evt_type,
                    message=m_copy,
                    surface_op="append",
                )
            if system_update_note:
                active_surface.append_event(
                    event_type="user/message",
                    message={"role": "user", "content": system_update_note},
                    surface_op="append",
                )

        turns = 0
        total_steps = 0
        total_input_tokens = 0
        total_output_tokens = 0
        total_thinking_tokens = 0
        total_cached_tokens = 0
        tool_calls_made = 0
        final_text = ""
        error_msg: Optional[str] = None
        length_truncated = False
        phase_latencies: Dict[str, float] = {}

        turn_cost_dec = Decimal("0.000000")
        turn_cost_usd = 0.0
        slop_retry_done = False
        called_tools: Set[str] = set()
        seen_signatures: Set[str] = set()
        signature_counts: Dict[str, int] = {}
        repeat_suppress_threshold = int((self.settings or {}).get("repeat_tool_suppress_threshold", 2))
        active_tools: List[Dict[str, Any]] = list(tools or [])
        fallback_used = False
        dedup_refunds_used = 0
        prefetch_tools: Set[str] = set(getattr(self, "_active_prefetch_tools", set()) or set())
        unpersisted_validation_failures: Set[str] = set()
        stall_reminders_sent = 0

        from monika.application.agent.harness.stall_guard import StallGuard
        from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor
        from monika.application.agent.turn_phase_machine import TurnState

        stall_guard = StallGuard()
        last_user_text = ""
        if messages:
            last_user_text = str(messages[-1].get("content", "") or "")
        turn_state = TurnState(
            turn_id="turn_0",
            session_id=active_surface.session_id or "default",
            user_prompt=last_user_text,
        )

        if state is not None and hasattr(state, "mark_running"):
            state.mark_running()

        try:
            while turns < effective_max_turns and total_steps < effective_max_steps:
                now = time.monotonic()
                if now >= deadline:
                    error_msg = f"Turn loop timed out after {effective_timeout:.1f}s at turn {turns}"
                    break

                # Financial & Freshness Governor checks (EGM Safeguard; 0/None disables ceiling)
                if effective_turn_cost_limit is not None and turn_cost_usd >= effective_turn_cost_limit:
                    logger.warning(
                        f"[UnifiedAgentLoop] Turn {turns} hit financial governor limit "
                        f"(${turn_cost_usd:.4f} >= ${effective_turn_cost_limit:.2f}). Halting micro-steps."
                    )
                    break

                if (
                    effective_wall_clock_limit is not None
                    and (now - start_time) >= effective_wall_clock_limit
                    and stage_name not in ("offline", "test")
                ):
                    logger.warning(
                        f"[UnifiedAgentLoop] Turn {turns} hit freshness wall-clock limit "
                        f"({now - start_time:.1f}s >= {effective_wall_clock_limit:.1f}s). Halting micro-steps."
                    )
                    break

                turns += 1
                turn_start = time.monotonic()
                active_surface.append_event(
                    event_type="turn/start",
                    metadata={"turn": turns, "stage": stage_name},
                )

                # 1. In-Flight Steering Drainage with Emergency ESTOP check
                drained_steering = []
                while self._steering_queue:
                    drained_steering.append(self._steering_queue.popleft())
                if steering_queue is not None:
                    if hasattr(steering_queue, "popleft"):
                        while steering_queue:
                            try:
                                drained_steering.append(steering_queue.popleft())
                            except IndexError:
                                break
                    elif hasattr(steering_queue, "drain_steering"):
                        drained_steering.extend(steering_queue.drain_steering())

                for s_msg in drained_steering:
                    s_content = (
                        s_msg.get("content", str(s_msg))
                        if isinstance(s_msg, dict)
                        else getattr(s_msg, "content", str(s_msg))
                    )
                    s_sender = s_msg.get("sender") if isinstance(s_msg, dict) else getattr(s_msg, "sender", None)
                    if re.search(r"\b(?:ESTOP|HALT_AGENT|ABORT_LOOP)\b", s_content.upper()):
                        logger.critical(
                            f"[UnifiedAgentLoop] Emergency steering directive detected: {s_content}. Aborting loop."
                        )
                        raise asyncio.CancelledError(f"Emergency stop: {s_content}")

                    directive_prefix = (
                        f"[{str(s_sender).upper()} STEERING DIRECTIVE]" if s_sender else "[OPERATOR DIRECTIVE]"
                    )
                    active_surface.append_event(
                        event_type="user/message",
                        message={"role": "user", "content": f"{directive_prefix}: {s_content}"},
                        surface_op="append",
                    )

                # Derive model-visible messages incrementally from surface
                current_messages = active_surface.derive_messages(include_system=False)

                # Step execution with bounded in-step retry for transient failures
                response = None
                in_step_retries = 0
                step_error: Optional[Exception] = None

                while in_step_retries <= MAX_IN_STEP_RETRIES:
                    total_steps += 1
                    active_surface.append_event(
                        event_type="step/start",
                        metadata={"turn": turns, "step": total_steps, "global_step": total_steps},
                    )
                    try:
                        step_llm_start = time.monotonic()
                        sys_prompt_for_llm = self._surface_node_0 if self._surface_node_0 is not None else system_prompt
                        msgs_for_llm = copy.deepcopy(current_messages)
                        async with asyncio.timeout(effective_timeout):
                            if hasattr(self.llm_client, "run_tool_agent"):
                                response = await self.llm_client.run_tool_agent(
                                    msgs_for_llm,
                                    active_tools,
                                    sys_prompt_for_llm,
                                )
                            elif hasattr(self.llm_client, "generate_with_tools"):
                                response = await self.llm_client.generate_with_tools(
                                    messages=msgs_for_llm,
                                    tools=active_tools,
                                    system_prompt=sys_prompt_for_llm,
                                )
                            elif hasattr(self.llm_client, "generate"):
                                # Text-only fallback
                                txt = await self.llm_client.generate(
                                    prompt=msgs_for_llm[-1].get("content", "") if msgs_for_llm else "",
                                    system=sys_prompt_for_llm,
                                )
                                response = type("TextResponse", (), {"content": txt, "usage": None})()
                            else:
                                raise RuntimeError("Configured LLM client has no compatible generation interface")

                        phase_latencies[f"turn_{turns}_step_{total_steps}_llm"] = time.monotonic() - step_llm_start
                        step_error = None
                        break
                    except TimeoutError as exc:
                        step_error = TimeoutError(f"LLM call timed out after {int(effective_timeout)}s")
                        if in_step_retries < 1:
                            in_step_retries += 1
                            logger.warning(
                                f"[UnifiedAgentLoop] Timeout on turn {turns} step {total_steps}; retrying once."
                            )
                            continue
                        logger.error(f"[UnifiedAgentLoop] {step_error}")
                        break
                    except Exception as exc:
                        step_error = exc
                        err_str = str(exc).lower()
                        if (
                            "maximum context length" in err_str
                            or "context_length_exceeded" in err_str
                            or "too many tokens" in err_str
                        ) and in_step_retries < MAX_IN_STEP_RETRIES:
                            in_step_retries += 1
                            logger.warning(
                                f"[UnifiedAgentLoop] Context overflow on turn {turns}; invoking emergency compaction."
                            )
                            current_messages = self.compactor.emergency_compact(current_messages)
                            continue
                        if self._is_transient_error(exc) and in_step_retries < MAX_IN_STEP_RETRIES:
                            in_step_retries += 1
                            backoff = min(2.0**in_step_retries, 10.0)
                            logger.warning(
                                f"[UnifiedAgentLoop] Transient error on turn {turns} step {total_steps} "
                                f"({exc}). In-step retry {in_step_retries}/{MAX_IN_STEP_RETRIES} in {backoff:.1f}s."
                            )
                            await asyncio.sleep(backoff)
                        else:
                            logger.error(f"[UnifiedAgentLoop] Fatal error on turn {turns}: {exc}")
                            break

                if (
                    (step_error is not None or response is None)
                    and not fallback_used
                    and self.fallback_client is not None
                ):
                    from monika.application.agent.harness.message_repair import transform_messages_for_target_model

                    fallback_used = True
                    self.llm_client = self.fallback_client
                    tgt_prov = str(
                        getattr(self.llm_client, "provider", "") or getattr(self.llm_client, "provider_name", "") or ""
                    )
                    tgt_model = str(
                        getattr(self.llm_client, "model", "") or getattr(self.llm_client, "model_name", "") or ""
                    )
                    for evt in active_surface._event_by_seq.values():
                        if evt.message and evt.message.get("role") in ("assistant", "model"):
                            transformed = transform_messages_for_target_model(
                                [evt.message],
                                target_provider=tgt_prov,
                                target_model=tgt_model,
                            )
                            if transformed:
                                evt.message.clear()
                                evt.message.update(transformed[0])
                    current_messages = active_surface.derive_messages(include_system=False)
                    sys_prompt_for_llm = self._surface_node_0 if self._surface_node_0 is not None else system_prompt
                    step_error = None
                    try:
                        if hasattr(self.llm_client, "run_tool_agent"):
                            response = await self.llm_client.run_tool_agent(
                                copy.deepcopy(current_messages),
                                active_tools,
                                sys_prompt_for_llm,
                            )
                        elif hasattr(self.llm_client, "generate_with_tools"):
                            response = await self.llm_client.generate_with_tools(
                                messages=copy.deepcopy(current_messages),
                                tools=active_tools,
                                system_prompt=sys_prompt_for_llm,
                            )
                    except Exception as fb_exc:
                        step_error = fb_exc
                        response = None

                if step_error is not None or response is None:
                    error_msg = f"LLM generation failed on turn {turns} step {total_steps}: {step_error}"
                    break

                try:
                    (
                        tool_calls,
                        extracted_text,
                        stop_reason,
                        in_tok,
                        out_tok,
                        think_tok,
                        cached_tok,
                    ) = self._normalize_llm_response(response)
                except ValueError as val_err:
                    error_msg = str(val_err)
                    logger.error(f"[UnifiedAgentLoop] Malformed LLM response on turn {turns}: {val_err}")
                    break

                total_input_tokens += in_tok
                total_output_tokens += out_tok
                total_thinking_tokens += think_tok
                total_cached_tokens += cached_tok

                # Compute turn financial consumption via CanonicalUsage & Decimal pricing
                from monika.core.analytics.pricing import cost_decimal_from_canonical

                model_id = str(
                    getattr(self.llm_client, "model_name", None) or getattr(self.llm_client, "model", "") or ""
                )
                step_usage = CanonicalUsage(
                    input_tokens=in_tok,
                    output_tokens=out_tok,
                    cache_read_tokens=cached_tok,
                )
                step_cost_dec = cost_decimal_from_canonical(model_id, step_usage)
                if step_cost_dec <= Decimal("0") and (in_tok > 0 or out_tok > 0):
                    # Fail-closed conservative fallback when model_id is unregistered/empty
                    step_cost_dec = (
                        Decimal(str(in_tok)) * Decimal("1.0") + Decimal(str(out_tok)) * Decimal("3.0")
                    ) / Decimal("1000000")
                turn_cost_dec += step_cost_dec
                turn_cost_usd = float(turn_cost_dec)

                if extracted_text:
                    final_text = extracted_text

                if stop_reason in ("length", "max_tokens"):
                    length_truncated = True
                    if not tool_calls and turns < effective_max_turns:
                        if extracted_text:
                            active_surface.append_event(
                                event_type="assistant/message",
                                message={"role": "assistant", "content": extracted_text},
                                surface_op="append",
                            )
                        active_surface.append_event(
                            event_type="user/message",
                            message={
                                "role": "user",
                                "content": "Your previous response was truncated by max_tokens. Please continue directly from where you left off.",
                            },
                            surface_op="append",
                        )
                        active_surface.append_event(
                            event_type="turn/end",
                            metadata={"turn": turns, "steps": total_steps, "status": "length_continuation"},
                        )
                        continue

                # Append assistant message event
                assistant_msg: Dict[str, Any] = {"role": "assistant"}
                if extracted_text:
                    assistant_msg["content"] = extracted_text
                resp_choices = getattr(response, "choices", None)
                if isinstance(resp_choices, (list, tuple)) and resp_choices:
                    rc_msg = getattr(resp_choices[0], "message", None)
                    rc_val = getattr(rc_msg, "reasoning_content", None) if rc_msg is not None else None
                    if isinstance(rc_val, str) and rc_val:
                        assistant_msg["reasoning_content"] = rc_val
                if tool_calls:
                    assistant_msg["tool_calls"] = [
                        {
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["name"], "arguments": json.dumps(tc["input"])},
                        }
                        for tc in tool_calls
                    ]
                active_surface.append_event(
                    event_type="assistant/message",
                    message=assistant_msg,
                    surface_op="append",
                )

                # If no tool calls emitted, audit completion via TurnStopAuditor
                if not tool_calls:
                    derived_msgs = active_surface.derive_messages(include_system=True)
                    pre_audit_len = len(derived_msgs)
                    active_tool_names = {
                        str(t.get("name") or (t.get("function") or {}).get("name") or "")
                        for t in (tools or [])
                        if isinstance(t, dict)
                    }
                    mandatory_for_stage = self.get_mandatory_tool_for_stage(stage_name)
                    audit_stage_name = (
                        stage_name
                        if (
                            not mandatory_for_stage
                            or mandatory_for_stage in active_tool_names
                            or enforce_mandatory_when_unequipped
                        )
                        else f"unequipped_{stage_name}"
                    )
                    stop_verdict = TurnStopAuditor.audit_completion(
                        harness=self,
                        current_messages=derived_msgs,
                        final_text=extracted_text or "",
                        stage_name=audit_stage_name,
                        stage_symbol=None,
                        turns=turns,
                        effective_max_turns=effective_max_turns,
                        called_tools=called_tools,
                        unpersisted_validation_failures=unpersisted_validation_failures,
                        turn_state=turn_state,
                        tool_calls_made=tool_calls_made,
                        emergency_recovery_turns_used=0,
                        max_emergency_recovery_turns=1,
                    )
                    if not stop_verdict.can_break:
                        new_audit_msgs = derived_msgs[pre_audit_len:]
                        has_followup = any("FOLLOW-UP" in str(m.get("content", "")) for m in new_audit_msgs)
                        if has_followup and turns >= effective_max_turns:
                            effective_max_turns += 1
                    if not stop_verdict.can_break and turns < effective_max_turns:
                        for new_msg in derived_msgs[pre_audit_len:]:
                            role = new_msg.get("role", "user")
                            evt_type = "user/message" if role == "user" else "assistant/message"
                            active_surface.append_event(
                                event_type=evt_type,
                                message=new_msg,
                                surface_op="append",
                            )
                        active_surface.append_event(
                            event_type="turn/end",
                            metadata={"turn": turns, "steps": total_steps, "status": "stop_gate_nudge"},
                        )
                        continue
                    final_text = stop_verdict.final_text or final_text
                    if (
                        mandatory_for_stage
                        and audit_stage_name == stage_name
                        and mandatory_for_stage not in called_tools
                        and turns >= effective_max_turns
                    ):
                        error_msg = (
                            stop_verdict.unverified_stop_gate_error
                            or f"Mandatory submission tool '{mandatory_for_stage}' was never called before max turns ({effective_max_turns})."
                        )
                        active_surface.append_event(
                            event_type="turn/end",
                            metadata={"turn": turns, "steps": total_steps, "status": "mandatory_tool_missing"},
                        )
                        break
                    if stop_verdict.unverified_stop_gate_error and turns >= effective_max_turns:
                        error_msg = stop_verdict.unverified_stop_gate_error
                        active_surface.append_event(
                            event_type="turn/end",
                            metadata={"turn": turns, "steps": total_steps, "status": "stop_gate_failed"},
                        )
                        break

                    if self._follow_up_queue:
                        if turns >= effective_max_turns:
                            effective_max_turns += 1
                        f_msg = self._follow_up_queue.popleft()
                        f_content = (
                            f_msg.get("content", str(f_msg))
                            if isinstance(f_msg, dict)
                            else getattr(f_msg, "content", str(f_msg))
                        )
                        f_sender = f_msg.get("sender") if isinstance(f_msg, dict) else getattr(f_msg, "sender", None)
                        f_prefix = f"[{str(f_sender).upper()} FOLLOW-UP TASK]" if f_sender else "[FOLLOW-UP]"
                        active_surface.append_event(
                            event_type="user/message",
                            message={"role": "user", "content": f"{f_prefix}: {f_content}"},
                            surface_op="append",
                        )
                        active_surface.append_event(
                            event_type="turn/end",
                            metadata={"turn": turns, "steps": total_steps, "status": "follow_up"},
                        )
                        continue

                    from monika.application.agent.harness.anti_slop_gate import AntiSlopQualityGate

                    if final_text and not slop_retry_done and turns < effective_max_turns:
                        slop_verdict = AntiSlopQualityGate.evaluate(
                            final_text,
                            stage_name=stage_name,
                            require_quantitative_grounding=(self.domain_profile == "trading"),
                            forbid_emojis=(self.domain_profile in ("trading", "coding")),
                        )
                        if not slop_verdict.passed:
                            slop_retry_done = True
                            active_surface.append_event(
                                event_type="user/message",
                                message={
                                    "role": "user",
                                    "content": (
                                        f"<system-reminder type='quality-gate'>"
                                        f"Output rejected by AntiSlopQualityGate ({'; '.join(slop_verdict.violations)}). "
                                        "Provide a grounded, concise, complete answer without placeholders or filler."
                                        "</system-reminder>"
                                    ),
                                },
                                surface_op="append",
                            )
                            active_surface.append_event(
                                event_type="turn/end",
                                metadata={"turn": turns, "steps": total_steps, "status": "quality_retry"},
                            )
                            continue
                    final_text = AntiSlopQualityGate.sanitize_surface_slop(final_text)

                    active_surface.append_event(
                        event_type="turn/end",
                        metadata={"turn": turns, "steps": total_steps, "status": "completed"},
                    )
                    break

                # Refuse truncated tool calls safely when output hit max_tokens/length
                if length_truncated and tool_calls:
                    for tc in tool_calls:
                        active_surface.append_event(
                            event_type="tool/result",
                            message={
                                "role": "tool",
                                "tool_call_id": tc["id"],
                                "content": json.dumps(
                                    {
                                        "status": "refused_truncated_response",
                                        "error": "Tool call truncated at max_tokens limit; retry with smaller arguments.",
                                    }
                                ),
                            },
                            surface_op="append",
                        )
                    active_surface.append_event(
                        event_type="turn/end",
                        metadata={"turn": turns, "steps": total_steps, "status": "truncated_tool_refused"},
                    )
                    continue

                if session is not None:
                    try:
                        from monika.infrastructure.database.event_store import TradingEventStore

                        await TradingEventStore.emit(
                            session=session,
                            event_type="agent.turn.pre_execute",
                            payload={"turn_index": turns, "tool_calls": tool_calls},
                            correlation_id=cycle_id or "system",
                        )
                    except Exception as emit_err:
                        logger.warning(f"[UnifiedAgentLoop] pre_execute event emit failed: {emit_err}")

                # Execute emitted tool calls using OrderedToolScheduler with Anti-Orphan guarantees and Financial Shielding
                recovery = ToolCallRecovery()
                recovery.register_assistant_tool_calls(tool_calls)

                tool_start_time = time.monotonic()
                try:
                    scheduler = OrderedToolScheduler(
                        max_parallel_tool_calls=effective_parallel_calls,
                    )
                    raw_planned = [
                        PlannedToolCall(
                            call_id=tc["id"],
                            name=tc["name"],
                            arguments=tc.get("input", {}),
                            is_concurrency_safe=self._is_tool_concurrency_safe(tc["name"]),
                        )
                        for tc in tool_calls
                    ]
                    planned_calls = self._detect_intra_batch_dependencies(raw_planned)

                    async def _execute_single_call(call: PlannedToolCall) -> ToolCallOutcome:
                        sig = self.compute_tool_signature(call.name, call.arguments)
                        call_count = signature_counts.get(sig, 0) + 1
                        if call_count >= repeat_suppress_threshold and sig in seen_signatures:
                            recovery.mark_dispatched(call.call_id)
                            recovery.mark_completed(call.call_id)
                            return ToolCallOutcome(
                                call_id=call.call_id,
                                name=call.name,
                                content=json.dumps(
                                    {
                                        "status": "already_executed",
                                        "notice": (
                                            f"Tool '{call.name}' with identical parameters was already executed "
                                            "in this session (anti-oscillation)."
                                        ),
                                    }
                                ),
                                is_error=False,
                            )

                        rationale_txt = str(
                            (call.arguments or {}).get("rationale")
                            or (call.arguments or {}).get("ssvp_rationale")
                            or ""
                        ).lower()
                        has_ssvp_rationale = any(
                            kw in rationale_txt for kw in ("cds", "ssvp", "contradiction", "insufficient evidence")
                        )
                        if (
                            turns == 1
                            and call.name == "submit_asset_analysis"
                            and str((call.arguments or {}).get("decision", "")).lower() == "wait"
                            and not called_tools
                            and not prefetch_tools
                            and not has_ssvp_rationale
                            and turns < effective_max_turns
                        ):
                            recovery.mark_dispatched(call.call_id)
                            recovery.mark_completed(call.call_id)
                            return ToolCallOutcome(
                                call_id=call.call_id,
                                name=call.name,
                                content=json.dumps(
                                    {
                                        "status": "anti_laziness_nudge",
                                        "notice": "Call at least one analysis/data tool before concluding WAIT.",
                                    }
                                ),
                                is_error=True,
                            )

                        if hasattr(self.compactor, "check_tool_family_quota"):
                            try:
                                allowed_q, quota_warn = self.compactor.check_tool_family_quota(
                                    call.name, list(called_tools)
                                )
                                if not allowed_q:
                                    recovery.mark_dispatched(call.call_id)
                                    recovery.mark_completed(call.call_id)
                                    return ToolCallOutcome(
                                        call_id=call.call_id,
                                        name=call.name,
                                        content=json.dumps(
                                            {
                                                "status": "quota_exceeded",
                                                "notice": quota_warn or f"Quota exceeded for {call.name}",
                                            }
                                        ),
                                        is_error=False,
                                    )
                            except Exception:
                                pass

                        if self.tool_executor is not None and hasattr(self.tool_executor, "get_tool_schema"):
                            schema = self.tool_executor.get_tool_schema(call.name)
                            if isinstance(schema, dict):
                                req = schema.get("required") or (schema.get("input_schema") or {}).get("required") or []
                                if isinstance(req, (list, tuple)):
                                    missing_fields = [k for k in req if k not in (call.arguments or {})]
                                    if missing_fields:
                                        recovery.mark_dispatched(call.call_id)
                                        recovery.mark_completed(call.call_id)
                                        return ToolCallOutcome(
                                            call_id=call.call_id,
                                            name=call.name,
                                            content=json.dumps(
                                                {
                                                    "status": "schema_validation_error",
                                                    "error": f"Missing required fields: {missing_fields}",
                                                }
                                            ),
                                            is_error=True,
                                        )

                        recovery.mark_dispatched(call.call_id)
                        outcome = await self._execute_tool_with_financial_shield(
                            call_id=call.call_id,
                            tool_name=call.name,
                            arguments=call.arguments,
                            session=session,
                            interrupted_tracker=interrupted_tools,
                        )
                        if not outcome.is_error:
                            seen_signatures.add(sig)
                            signature_counts[sig] = call_count
                            if 2 <= call_count < repeat_suppress_threshold:
                                outcome = ToolCallOutcome(
                                    call_id=outcome.call_id,
                                    name=outcome.name,
                                    content=f"{outcome.content}\n[ADVISORY REMINDER: Tool '{call.name}' was already called with identical parameters. Synthesize prior results before retrying.]",
                                    is_error=outcome.is_error,
                                    error_code=outcome.error_code,
                                )
                        recovery.mark_completed(call.call_id)
                        return outcome

                    outcomes = await scheduler.execute_batch(
                        calls=planned_calls,
                        execute_fn=_execute_single_call,
                    )

                    for outcome in outcomes:
                        tool_calls_made += 1
                        if not outcome.is_error:
                            called_tools.add(outcome.name)
                            if outcome.name == "load_tool_category":
                                try:
                                    loaded_payload = json.loads(outcome.content)
                                    new_schemas = (
                                        loaded_payload.get("schemas") if isinstance(loaded_payload, dict) else None
                                    )
                                    if isinstance(new_schemas, list):
                                        existing_names = {
                                            str(t.get("name") or (t.get("function") or {}).get("name") or "")
                                            for t in active_tools
                                            if isinstance(t, dict)
                                        }
                                        for s in new_schemas:
                                            if isinstance(s, dict):
                                                s_name = str(
                                                    s.get("name") or (s.get("function") or {}).get("name") or ""
                                                )
                                                if s_name and s_name not in existing_names:
                                                    active_tools.append(s)
                                                    existing_names.add(s_name)
                                except Exception:
                                    pass
                        stall_guard.record_call(outcome.name, outcome.content, turn_idx=turns)
                        active_surface.append_event(
                            event_type="tool/result",
                            message={
                                "role": "tool",
                                "tool_call_id": outcome.call_id,
                                "content": outcome.content,
                            },
                            surface_op="append",
                        )

                    is_stalled, should_abort, stall_reason = stall_guard.check_stall()
                    if should_abort:
                        error_msg = f"StallGuard aborted loop: {stall_reason}"
                        break
                    if is_stalled and stall_reminders_sent < 3:
                        stall_reminders_sent += 1
                        active_surface.append_event(
                            event_type="user/message",
                            message={
                                "role": "user",
                                "content": (
                                    f"<system-reminder type='repeat-tool-reminder' count='{stall_reminders_sent}/3'>"
                                    f"{stall_reason or 'Repeated tool calls without progress. Change approach or conclude.'}"
                                    "</system-reminder>"
                                ),
                            },
                            surface_op="append",
                        )
                    elif is_stalled and stall_reminders_sent >= 3:
                        error_msg = f"StallGuard blocked no-progress loop after 3 reminders: {stall_reason}"
                        break

                    if dedup_refunds_used < 2 and any(
                        o.name in prefetch_tools or "already satisfied in prefetch bundle" in (o.content or "")
                        for o in outcomes
                    ):
                        turns = max(0, turns - 1)
                        dedup_refunds_used += 1

                    mandatory_tool = self.get_mandatory_tool_for_stage(stage_name)
                    if mandatory_tool and any(
                        o.name == mandatory_tool
                        and not o.is_error
                        and any(
                            tok in (o.content or "")
                            for tok in (
                                '"status": "saved"',
                                '"status": "recorded"',
                                '"status": "submitted"',
                                '"status": "success"',
                            )
                        )
                        for o in outcomes
                    ):
                        logger.info(
                            f"[UnifiedAgentLoop] Mandatory tool '{mandatory_tool}' persisted on turn {turns}; concluding cleanly."
                        )
                        break
                except asyncio.CancelledError:
                    # Synthesize missing results for any unfinished calls to keep LLM history balanced
                    missing = recovery.synthesize_missing_results(aborted=True)
                    for synth in missing:
                        active_surface.append_event(
                            event_type="tool/result",
                            message={
                                "role": "tool",
                                "tool_call_id": synth.call_id,
                                "content": synth.content,
                            },
                            surface_op="append",
                        )
                    active_surface.append_event(
                        event_type="turn/end",
                        metadata={
                            "turn": turns,
                            "steps": total_steps,
                            "status": "cancelled",
                            "interrupted": len(interrupted_tools),
                        },
                    )
                    raise
                except Exception as tool_ex:
                    logger.error(f"[UnifiedAgentLoop] Tool batch failed on turn {turns} step {total_steps}: {tool_ex}")
                    missing = recovery.synthesize_missing_results(aborted=False)
                    for synth in missing:
                        active_surface.append_event(
                            event_type="tool/result",
                            message={
                                "role": "tool",
                                "tool_call_id": synth.call_id,
                                "content": synth.content,
                            },
                            surface_op="append",
                        )

                phase_latencies[f"turn_{turns}_tools"] = time.monotonic() - tool_start_time
                active_surface.append_event(
                    event_type="turn/end",
                    metadata={"turn": turns, "status": "continue"},
                )

            if turns >= effective_max_turns or total_steps >= effective_max_steps:
                active_surface.append_event(
                    event_type="turn/end",
                    metadata={"turn": turns, "steps": total_steps, "status": "max_steps"},
                )
                if error_msg is None and self.domain_profile == "trading":
                    mandatory_final = self.get_mandatory_tool_for_stage(stage_name)
                    if mandatory_final and mandatory_final not in called_tools:
                        error_msg = f"Mandatory submission tool '{mandatory_final}' was never called before max turns ({effective_max_turns})."

        except asyncio.CancelledError:
            logger.warning(f"[UnifiedAgentLoop] Turn loop cancelled on turn {turns}.")
            error_msg = "Execution cancelled."
            raise
        finally:
            if state is not None and hasattr(state, "mark_idle"):
                state.mark_idle()
            # Financial Reconciler Hook: If any protected broker tool was interrupted, invoke reconciliation
            if interrupted_tools and self.order_reconciler is not None:
                try:
                    logger.info("[UnifiedAgentLoop] Invoking broker reconciliation following in-flight interruption.")
                    if hasattr(self.order_reconciler, "reconcile_once"):
                        await self.order_reconciler.reconcile_once()
                except Exception as rec_err:
                    logger.critical(f"[UnifiedAgentLoop] Emergency broker reconciliation failed: {rec_err}")

        if (total_input_tokens > 0 or total_output_tokens > 0) and hasattr(self.llm_client, "_save_token_usage"):
            try:
                model_name_telemetry = str(
                    getattr(self.llm_client, "model_name", None) or getattr(self.llm_client, "model", "") or ""
                )
                save_res = self.llm_client._save_token_usage(
                    model_name=model_name_telemetry,
                    task_name=stage_name,
                    input_tokens=total_input_tokens,
                    output_tokens=total_output_tokens,
                    session=session,
                    task_role=stage_name,
                    cached_tokens=total_cached_tokens,
                    thinking_tokens=total_thinking_tokens,
                    from_agent_harness=True,
                )
                if inspect.isawaitable(save_res):
                    await save_res
            except Exception as tok_err:
                logger.warning(f"[UnifiedAgentLoop] Token usage persistence failed: {tok_err}")

        # Use CanonicalUsage step-accumulated cost
        cost_usd = turn_cost_usd

        if state is not None:
            state.step_count = total_steps
            state.turn_cost_usd = turn_cost_usd
        raw_context = active_surface.derive_messages(include_system=False)
        final_context: List[Dict[str, Any]] = []
        pending_tool_results: List[Dict[str, Any]] = []
        for msg in raw_context:
            if msg.get("role") == "tool":
                pending_tool_results.append(
                    {
                        "type": "tool_result",
                        "tool_use_id": msg.get("tool_call_id", ""),
                        "content": msg.get("content", ""),
                    }
                )
            else:
                if pending_tool_results:
                    final_context.append({"role": "user", "content": pending_tool_results})
                    pending_tool_results = []
                final_context.append(msg)
        if pending_tool_results:
            final_context.append({"role": "user", "content": pending_tool_results})
        is_success = error_msg is None
        err_lower = (error_msg or "").lower()
        is_billing_error = any(
            k in err_lower for k in ("402", "billing", "insufficient credits", "credit balance", "quota exceeded")
        )

        return AgentExecutionResult(
            success=is_success,
            final_text=final_text,
            tool_calls_made=tool_calls_made,
            turns=turns,
            steps=total_steps,
            input_tokens=total_input_tokens,
            output_tokens=total_output_tokens,
            thinking_tokens=total_thinking_tokens,
            cached_tokens=total_cached_tokens,
            total_cost_usd=round(cost_usd, 6),
            context_messages=final_context,
            error=error_msg,
            is_billing_error=is_billing_error,
            length_truncated=length_truncated,
            phase_latencies=phase_latencies,
            interrupted_tools=interrupted_tools,
            surface=active_surface,
        )

    async def run_agent(
        self,
        session: Optional[AsyncSession],
        system_prompt: Any,
        user_message: Any,
        tools: List[Dict[str, Any]],
        stage_name: str = "general",
        extra_context: Optional[str] = None,
        prefetch_satisfied_tools: Optional[set] = None,
        multimodal_images: Optional[List[Dict[str, Any]]] = None,
        **kwargs: Any,
    ) -> AgentExecutionResult:
        """Compatibility wrapper building initial user message and routing onto run_loop."""
        if isinstance(user_message, list):
            msg_content: Any = [dict(b) if isinstance(b, dict) else b for b in user_message]
            if extra_context:
                if msg_content and isinstance(msg_content[0], dict) and msg_content[0].get("type") == "text":
                    msg_content[0]["text"] = (
                        f"{msg_content[0].get('text', '')}\n\n--- Additional Context ---\n{extra_context}"
                    )
                else:
                    msg_content.append({"type": "text", "text": f"--- Additional Context ---\n{extra_context}"})
        else:
            text_val = (
                f"{user_message}\n\n--- Additional Context ---\n{extra_context}" if extra_context else str(user_message)
            )
            if multimodal_images:
                msg_content = [{"type": "text", "text": text_val}]
                for img in multimodal_images:
                    msg_content.append(
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": img.get("media_type", "image/png"),
                                "data": img.get("data", ""),
                            },
                        }
                    )
            else:
                msg_content = text_val
        messages = [{"role": "user", "content": msg_content}]
        return await self.run_agent_from_messages(
            session=session,
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
            stage_name=stage_name,
            prefetch_satisfied_tools=prefetch_satisfied_tools,
            enforce_mandatory_when_unequipped=True,
            **kwargs,
        )

    async def run_agent_from_messages(
        self,
        session: Optional[AsyncSession],
        system_prompt: Any,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_turns: Optional[int] = None,
        max_steps_per_turn: Optional[int] = None,
        stage_name: str = "general",
        timeout_seconds: Optional[float] = None,
        **kwargs: Any,
    ) -> AgentExecutionResult:
        """Compatibility wrapper routing legacy AgentHarness callers onto UnifiedAgentLoop."""
        if kwargs.get("tool_executor") is not None and self.tool_executor is None:
            self.tool_executor = kwargs["tool_executor"]
        self._active_prefetch_tools = set(kwargs.get("prefetch_satisfied_tools") or set())
        return await self.run_loop(
            session=session,
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
            max_turns=max_turns if max_turns is not None else kwargs.get("max_tool_turns"),
            max_steps_per_turn=max_steps_per_turn,
            stage_name=stage_name,
            timeout_seconds=timeout_seconds if timeout_seconds is not None else kwargs.get("turn_timeout_seconds"),
            surface=kwargs.get("surface"),
            steering_queue=kwargs.get("steering_queue"),
            max_turn_cost_usd=kwargs.get("max_turn_cost_usd"),
            max_turn_wall_clock_seconds=kwargs.get("max_turn_wall_clock_seconds"),
            max_parallel_tool_calls=kwargs.get("max_parallel_tool_calls"),
            state=kwargs.get("state"),
            cycle_id=kwargs.get("cycle_id"),
            enforce_mandatory_when_unequipped=bool(kwargs.get("enforce_mandatory_when_unequipped", False)),
        )

    @staticmethod
    def _check_truncation(response: Any, stop_reason: str = "", content: Optional[str] = None) -> bool:
        from monika.application.agent.harness.harness_state import _check_truncation

        return _check_truncation(response, stop_reason=stop_reason, content=content)

    @staticmethod
    def _fail_truncated_tool_calls(tool_use_blocks: list) -> list:
        from monika.application.agent.harness.harness_state import _fail_truncated_tool_calls

        return _fail_truncated_tool_calls(tool_use_blocks)

    @staticmethod
    def _enforce_role_alternation(messages: List[dict]) -> List[dict]:
        from monika.application.agent.harness.harness_state import _enforce_role_alternation

        return _enforce_role_alternation(messages)
