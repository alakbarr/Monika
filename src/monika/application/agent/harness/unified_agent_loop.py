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
import os
from pathlib import Path
import re
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Union

from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.security.terminal_guard import (
    SecurityViolationError,
    assert_safe_read_path,
    assert_safe_write_path,
    is_hardline_blocked_command,
)
from monika.core.security.tool_classification import (
    FILE_WRITE_TOOLS,
    MUTATING_ACTIONS_MAP,
    is_broker_write_tool,
    is_in_plan_mode,
    is_mutating_mcp_tool,
    is_safe_read_only_terminal,
    is_tool_error_payload,
)

from monika.application.agent.harness.fs_observation_policy import ObservedStateGate
from monika.application.agent.harness.message_repair import repair_message_history
from monika.application.agent.harness.physical_deliverable_gate import (
    PhysicalDeliverableGate,
    is_substantive_verification_command,
)
from monika.application.agent.harness.pseudo_tool_parser import extract_pseudo_tool_calls
from monika.application.agent.harness.repetition_guard import detect_text_repetition
from monika.application.agent.harness.session_surface import (
    SessionSurface,
    deep_freeze_message,
)
from monika.application.agent.harness.tool_repair import (
    coerce_tool_arguments,
    deep_repair_tool_arguments,
    repair_tool_name,
)
from monika.application.agent.harness.tool_scheduler import (
    OrderedToolScheduler,
    PlannedToolCall,
    ToolCallOutcome,
    ToolCallRecovery,
    extract_media_blocks_from_tool_result,
)
from monika.application.agent.harness.action_reviewer import build_filtered_review_history
from monika.application.agent.harness.turn_failure_diagnostics import TurnFailureDiagnosticBuilder
from monika.application.agent.harness.turn_liveness import TurnLivenessWatchdog
from monika.application.agent.harness.turn_tool_pipeline import (
    UNTRUSTED_EXTERNAL_TOOLS,
    check_broker_reconciliation_lock,
    check_observed_state_write,
    emit_pre_tool_call_hook,
    record_observed_state_side_effect,
)
from monika.application.plugins.engine.hooks import PluginHook, get_plugin_manager
from monika.application.analysis.tools.session_scope import (
    bind_tool_session_id,
    reset_tool_session_id,
)
from monika.application.analysis.tools.tool_guardrails import (
    DATA_READ_TOOLS,
    TERMINAL_ACTION_TOOLS,
    ReadBeforeMutateGuard,
    ToolGuardrailController,
)
from monika.core.analytics.pricing import CanonicalUsage, cost_from_canonical, cost_usd
from monika.core.security.log_redactor import redact_sensitive_text
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner

logger = logging.getLogger("Monika.Application.Agent.UnifiedAgentLoop")

MAX_IN_STEP_RETRIES: int = 3
DEFAULT_TURN_TIMEOUT_SECONDS: float = 360.0
DEFAULT_MAX_STEPS_PER_TURN: int = 20
DEFAULT_MAX_TURN_COST_USD: Optional[float] = 1.50
DEFAULT_MAX_TURN_WALL_CLOCK_SECONDS: Optional[float] = 360.0
DEFAULT_MAX_PARALLEL_TOOL_CALLS: int = 8

_DOMAIN_BUDGET_FALLBACKS: Dict[str, tuple[Optional[float], Optional[float]]] = {
    "trading": (1.50, 180.0),
    "coding": (3.50, 600.0),
    "research": (2.00, 300.0),
    "cua": (2.00, 300.0),
    "chat": (1.00, 120.0),
    "subagent": (1.00, 180.0),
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
    proposed_actions: List[Dict[str, Any]] = field(default_factory=list)
    surface: Optional[SessionSurface] = None
    termination_reason: str = "completed"

    @property
    def proposed_action(self) -> Optional[Dict[str, Any]]:
        """Return the latest proposed action payload if any interactive action was proposed."""
        return self.proposed_actions[-1] if self.proposed_actions else None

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
            "termination_reason": self.termination_reason,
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
        guardrail_controller: Optional[Any] = None,
        guard_context: Optional[Dict[str, Any]] = None,
        approval_callback: Optional[Callable[[str, str, Dict[str, Any]], Any]] = None,
        require_approval: Optional[bool] = None,
        fs_observation_gate: Optional[Any] = None,
        journal: Optional[Any] = None,
    ) -> None:
        self.llm_client = llm_client
        self.fallback_client = fallback_client
        self.db_session = db_session
        self.max_context_chars = max_context_chars
        self.tool_executor = tool_executor
        self.settings = settings or {}
        self.guard_context: Dict[str, Any] = dict(guard_context or {})
        self.approval_callback = approval_callback
        self.require_approval = require_approval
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
        from monika.application.agent.harness.stall_guard import StallGuard
        from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger
        from monika.infrastructure.llm.context_compaction import ContextCompactionEngine

        self.empty_response_guard = EmptyResponseGuard()
        self.guardrail_controller = guardrail_controller or ToolGuardrailController(settings=self.settings)
        self.stall_guard = StallGuard(
            warning_threshold=int(self.settings.get("stall_warning_threshold", 10)),
            force_terminate_threshold=int(self.settings.get("stall_terminate_threshold", 15)),
        )
        self.compactor = ContextCompactionEngine(self.settings, domain_profile=self.domain_profile)
        self.verification_ledger = VerificationEvidenceLedger()
        self.physical_deliverable_gate = PhysicalDeliverableGate()
        self.general_tool_pruner = GeneralToolPruner()
        self.fs_observation_gate = fs_observation_gate if fs_observation_gate is not None else ObservedStateGate()
        if journal is not None:
            self.journal: Optional[Any] = journal
        else:
            from monika.application.agent.harness import turn_journal as _tj_mod

            self.journal = getattr(_tj_mod, "_GLOBAL_JOURNAL", None)
        if (self.settings or {}).get("harness", {}).get("unified_loop_enabled") is False:
            logger.warning(
                "[UnifiedAgentLoop] Config key 'harness.unified_loop_enabled=false' is deprecated and ignored; "
                "UnifiedAgentLoop is always active."
            )
        self._surface_node_0: Optional[Any] = None
        self._active_surface: Optional[SessionSurface] = None
        self._active_tools_ref: Optional[List[Dict[str, Any]]] = None
        self._fallback_used: bool = False
        self._active_turn_task: Optional[asyncio.Task[Any]] = None
        self.todo_state: Optional[Any] = None

    @staticmethod
    def _stub_exploration_tools(tools: List[Dict[str, Any]], called_tools: Set[str]) -> List[Dict[str, Any]]:
        """Compress descriptions of already-called exploration tools to save context tokens."""
        non_stubbed = {
            "propose_action",
            "exit_plan_mode",
            "read_file",
            "edit_file",
            "write_file",
            "patch_source_file",
            "apply_file_patch",
            "file_tools",
            "run_command",
            "run_terminal_command",
            "execute_code",
            "calculate_position_size",
            "validate_trade_risk",
            "load_tool_category",
        }
        stubbed: List[Dict[str, Any]] = []
        for tool in tools:
            if not isinstance(tool, dict):
                stubbed.append(tool)
                continue
            name = tool.get("name") or tool.get("function", {}).get("name", "")
            if name in called_tools and not str(name).startswith("submit_") and name not in non_stubbed:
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

    @classmethod
    def _is_mandatory_stage_tool(cls, tool_name: str, stage_name: str) -> bool:
        """Return True if tool_name is the mandatory submission tool for the active stage."""
        mandatory = cls.get_mandatory_tool_for_stage(stage_name)
        if mandatory:
            return tool_name == mandatory
        return tool_name in ("submit_fundamental_brief", "submit_asset_analysis")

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
                prov = self._get_client_str_attr(self.llm_client, "provider_name", "provider", default="unknown")
                mdl = self._get_client_str_attr(self.llm_client, "model", "model_name", default="unknown")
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
    def _parse_raw_arguments(raw_args: Any) -> Dict[str, Any]:
        """Parse raw tool arguments, attempting safe repair before failing closed."""
        if isinstance(raw_args, dict):
            return raw_args
        if raw_args is None:
            return {}
        if isinstance(raw_args, str):
            stripped = raw_args.strip()
            if not stripped:
                return {}
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, dict):
                    return parsed
                return {
                    "__raw_args__": raw_args,
                    "__parse_error__": f"Expected JSON object arguments, got {type(parsed).__name__}",
                }
            except Exception as parse_err:
                from monika.application.agent.harness.tool_repair import repair_tool_arguments

                repaired = repair_tool_arguments(raw_args)
                if isinstance(repaired, dict) and repaired:
                    return repaired
                return {"__raw_args__": raw_args, "__parse_error__": str(parse_err)}
        try:
            return dict(raw_args)
        except Exception as conv_err:
            return {"__raw_args__": str(raw_args), "__parse_error__": str(conv_err)}

    def _adapt_surface_and_tools_for_client(
        self,
        *,
        stage_name: str,
        target_client: Any,
        active_tools: Optional[List[Dict[str, Any]]] = None,
    ) -> None:
        """Recompile system prompt and prune active tools to match swapped client capacity."""
        from monika.infrastructure.llm.prompt_tiers import (
            PromptCapacityTier,
            compile_system_prompt_for_capacity,
            filter_tool_schemas_for_capacity,
            resolve_prompt_capacity_tier,
        )

        tgt_prov = self._get_client_str_attr(target_client, "provider", "provider_name", default="")
        tgt_model = self._get_client_str_attr(target_client, "model", "model_name", default="")
        target_tier = resolve_prompt_capacity_tier(
            model_name=tgt_model,
            provider_name=tgt_prov,
            settings=self.settings,
        )

        if isinstance(self._surface_node_0, str) and self._surface_node_0.strip():
            self._surface_node_0 = compile_system_prompt_for_capacity(
                self._surface_node_0,
                model_name=tgt_model,
                provider_name=tgt_prov,
                settings=self.settings,
                tier=target_tier,
            )

        if self._active_surface is not None:
            for evt in self._active_surface._event_by_seq.values():
                if evt.event_type == "system/message" and isinstance(evt.message, dict):
                    sys_txt = evt.message.get("content")
                    if isinstance(sys_txt, str) and sys_txt.strip():
                        compacted = compile_system_prompt_for_capacity(
                            sys_txt,
                            model_name=tgt_model,
                            provider_name=tgt_prov,
                            settings=self.settings,
                            tier=target_tier,
                        )
                        evt.message["content"] = compacted
                        if self._surface_node_0 is None:
                            self._surface_node_0 = compacted

        tools_target = active_tools if active_tools is not None else getattr(self, "_active_tools_ref", None)
        if isinstance(tools_target, list) and tools_target:
            pruned = filter_tool_schemas_for_capacity(
                tools_target,
                model_name=tgt_model,
                provider_name=tgt_prov,
                settings=self.settings,
                task_role=self.task_role or stage_name,
                domain_profile=self.domain_profile,
            )
            if len(pruned) != len(tools_target) or pruned != tools_target:
                tools_target[:] = pruned

    def _try_fallback_swap(
        self,
        stage_name: str,
        exc: Optional[Exception] = None,
        active_tools: Optional[List[Dict[str, Any]]] = None,
    ) -> bool:
        """Swap primary client to configured fallback_client or next FallbackClientWrapper slot."""
        if self._fallback_used:
            return False

        target_client: Any = None
        if self.fallback_client is not None and self.llm_client is not self.fallback_client:
            target_client = self.fallback_client
        else:
            fallbacks = getattr(self.llm_client, "fallbacks", None)
            get_slot_client = getattr(self.llm_client, "_get_client", None)
            if isinstance(fallbacks, (list, tuple)) and fallbacks and callable(get_slot_client):
                active_slot = str(getattr(self.llm_client, "_active_slot", "primary") or "primary")
                if active_slot == "primary":
                    next_slot = "fallback_1"
                elif active_slot.startswith("fallback_"):
                    try:
                        next_idx = int(active_slot.split("_", 1)[1]) + 1
                        next_slot = f"fallback_{next_idx}" if next_idx <= len(fallbacks) else ""
                    except ValueError:
                        next_slot = ""
                else:
                    next_slot = ""
                if next_slot:
                    candidate = get_slot_client(next_slot)
                    if candidate is not None and candidate is not self.llm_client:
                        target_client = candidate

        if target_client is None or self.llm_client is target_client:
            return False

        from monika.application.agent.harness.message_repair import transform_messages_for_target_model

        self._fallback_used = True
        self.llm_client = target_client
        tgt_prov = self._get_client_str_attr(self.llm_client, "provider", "provider_name", default="")
        tgt_model = self._get_client_str_attr(self.llm_client, "model", "model_name", default="")
        if self._active_surface is not None:
            for evt in self._active_surface._event_by_seq.values():
                if evt.message and evt.message.get("role") in ("assistant", "model"):
                    transformed = transform_messages_for_target_model(
                        [evt.message],
                        target_provider=tgt_prov,
                        target_model=tgt_model,
                    )
                    if transformed:
                        evt.message.clear()
                        evt.message.update(transformed[0])
        self._adapt_surface_and_tools_for_client(
            stage_name=stage_name,
            target_client=target_client,
            active_tools=active_tools,
        )
        logger.warning(
            f"[UnifiedAgentLoop] Stage '{stage_name}' swapped to fallback client "
            f"(provider={tgt_prov or 'unknown'}, model={tgt_model or 'unknown'}): {exc}"
        )
        return True

    def _prune_tools_for_recovery(self, tools: List[Dict[str, Any]], *, stage_name: str) -> List[Dict[str, Any]]:
        """Keep mandatory and core read tools when EmptyResponseGuard requests recovery pruning."""
        if len(tools) <= 1:
            return list(tools)
        mandatory = self.get_mandatory_tool_for_stage(stage_name)
        target_cap = max(1, min(3, len(tools) - 1))

        def _tname(tool_def: Dict[str, Any]) -> str:
            return str(tool_def.get("name") or (tool_def.get("function") or {}).get("name") or "")

        selected: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        if mandatory:
            for t in tools:
                n = _tname(t)
                if n == mandatory and n not in seen:
                    selected.append(t)
                    seen.add(n)
                    break
        for t in tools:
            if len(selected) >= target_cap:
                break
            n = _tname(t)
            if not n or n in seen:
                continue
            if n in DATA_READ_TOOLS or n.startswith(("get_", "read_", "fetch_")):
                selected.append(t)
                seen.add(n)
        if not selected:
            selected.append(tools[0])
        return selected

    @staticmethod
    def _capture_client_thinking_state(client: Any) -> Dict[str, Any]:
        """Snapshot mutable thinking attributes on client so run_loop restores them on exit."""
        return {
            "has_budget": hasattr(client, "thinking_budget"),
            "thinking_budget": getattr(client, "thinking_budget", None),
            "has_level": hasattr(client, "thinking_level"),
            "thinking_level": getattr(client, "thinking_level", None),
            "has_resolved": hasattr(client, "resolved_thinking_level"),
            "resolved_thinking_level": getattr(client, "resolved_thinking_level", None),
        }

    @staticmethod
    def _restore_client_thinking_state(client: Any, snapshot: Dict[str, Any]) -> None:
        """Restore thinking attributes saved at loop entry."""
        if client is None or not snapshot:
            return
        if snapshot.get("has_budget"):
            client.thinking_budget = snapshot["thinking_budget"]
        if snapshot.get("has_level"):
            client.thinking_level = snapshot["thinking_level"]
        if snapshot.get("has_resolved"):
            client.resolved_thinking_level = snapshot["resolved_thinking_level"]

    @staticmethod
    def _is_auto_sync_mock(value: Any) -> bool:
        """Return True when value is a plain sync MagicMock (not AsyncMock)."""
        cls_name = getattr(getattr(value, "__class__", None), "__name__", "")
        return "MagicMock" in cls_name and "AsyncMock" not in cls_name

    @classmethod
    def _get_real_client_method(cls, client: Any, name: str) -> Optional[Any]:
        """Return callable client method while skipping unconfigured auto-created Mock/AsyncMock attributes."""
        if client is None:
            return None
        cls_name = getattr(getattr(client, "__class__", None), "__name__", "")
        direct = getattr(client, "__dict__", {})
        if "Mock" in cls_name:
            children = getattr(client, "_mock_children", {})
            if name not in direct and name not in children:
                return None

        fn = getattr(client, name, None)
        if fn is None or not callable(fn):
            return None
        fn_cls = getattr(getattr(fn, "__class__", None), "__name__", "")
        if "Mock" in fn_cls and name not in direct:
            if getattr(fn, "side_effect", None) is None and getattr(fn, "_mock_return_value", None) is None:
                return None
        if cls._is_auto_sync_mock(fn) and name not in direct:
            return None
        return fn

    @classmethod
    def _get_client_str_attr(cls, client: Any, *names: str, default: str = "") -> str:
        """Read a string attribute from client without stringifying MagicMock placeholders."""
        if client is None:
            return default
        for name in names:
            val = getattr(client, name, None)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return default

    @staticmethod
    def _build_user_message_for_generate_content(messages: List[Dict[str, Any]]) -> str:
        """Serialize message history cleanly for string-based generate/generate_content calls."""
        if not messages:
            return ""
        non_system = [m for m in messages if str(m.get("role", "")).lower() != "system"]
        target_msgs = non_system or messages
        if len(target_msgs) == 1:
            raw_content = target_msgs[0].get("content", "")
            if isinstance(raw_content, str):
                return raw_content
        rendered_parts: List[str] = []
        for msg in target_msgs:
            role = str(msg.get("role", "user")).upper()
            content = msg.get("content", "")
            if isinstance(content, list):
                chunk_texts: List[str] = []
                for block in content:
                    if isinstance(block, dict):
                        if block.get("type") == "text":
                            chunk_texts.append(str(block.get("text", "")))
                        elif block.get("type") == "tool_result":
                            chunk_texts.append(f"[TOOL_RESULT]: {block.get('content', '')}")
                        else:
                            chunk_texts.append(str(block))
                    else:
                        chunk_texts.append(str(block))
                text_body = "\n".join(t for t in chunk_texts if t)
            else:
                text_body = str(content or "")
            if text_body:
                rendered_parts.append(f"[{role}]: {text_body}" if len(target_msgs) > 1 else text_body)
        return "\n\n".join(rendered_parts)

    @staticmethod
    def _validate_json_against_schema(text: str, schema: Dict[str, Any]) -> Optional[str]:
        """Validate response text as JSON matching schema; returns error string or None if valid."""
        clean = (text or "").strip()
        if not clean:
            return "Empty response text for required JSON schema."
        if clean.startswith("```"):
            lines = clean.splitlines()
            if lines and lines[0].startswith("```"):
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            clean = "\n".join(lines).strip()
        try:
            parsed = json.loads(clean)
        except Exception as exc:
            return f"Invalid JSON output: {exc}"
        try:
            import jsonschema

            jsonschema.validate(instance=parsed, schema=schema)
        except ImportError:
            req = schema.get("required") or []
            if isinstance(parsed, dict) and isinstance(req, (list, tuple)):
                missing = [k for k in req if k not in parsed]
                if missing:
                    return f"Missing required fields: {missing}"
        except Exception as ve:
            return str(getattr(ve, "message", ve))
        return None

    @staticmethod
    def _resolve_registered_tool_category(tool_name: str) -> Optional[str]:
        """Resolve canonical ToolCategory for known registered tools; returns None for ad-hoc mock tools."""
        t_clean = (tool_name or "").strip()
        if not t_clean:
            return None
        from monika.core.security.tool_classification import CORE_META_TOOLS, normalize_tool_category

        if t_clean.lower() in CORE_META_TOOLS:
            return "CORE"
        try:
            from monika.application.analysis.tools.unified_registry import unified_tool_registry

            unified_tool_registry._ensure_builtins_loaded()
            canon_name = unified_tool_registry.resolve_name(t_clean)
            entry = unified_tool_registry.get_tool(canon_name or t_clean)
            if entry is not None and entry.category:
                return normalize_tool_category(entry.category, tool_name=entry.name)
        except Exception:
            pass
        try:
            from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry

            t_lower = t_clean.lower()
            for cat_name, cat_tools in ProgressiveToolRegistry.CATEGORY_MAP.items():
                if any(tn.lower() == t_lower for tn in cat_tools):
                    return normalize_tool_category(cat_name, tool_name=t_clean)
        except Exception:
            pass
        return None

    def _filter_loaded_tools_for_role(self, category: str, schemas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Filter dynamically loaded category schemas against restricted RoleCapabilityProfile."""
        if not self.task_role:
            return schemas
        try:
            from monika.core.config.role_profiles import ROLE_CAPABILITY_PROFILES, resolve_canonical_task_role
            from monika.core.security.tool_classification import is_tool_category_allowed, normalize_tool_category

            canon_role = resolve_canonical_task_role(self.task_role, warn=False)
            profile = ROLE_CAPABILITY_PROFILES.get(canon_role)
            if profile is not None:
                cat_upper = (category or "").strip().upper()
                if cat_upper and cat_upper != "DYNAMIC":
                    if not is_tool_category_allowed(cat_upper, profile.allowed_tool_categories):
                        logger.warning(
                            f"[UnifiedAgentLoop] Role '{canon_role}' blocked from loading disallowed tool category '{normalize_tool_category(cat_upper)}'."
                        )
                        return []
                filtered: List[Dict[str, Any]] = []
                for schema in schemas:
                    s_name = self._schema_tool_name(schema)
                    tool_cat = self._resolve_registered_tool_category(s_name) or "GENERAL"
                    if not is_tool_category_allowed(tool_cat, profile.allowed_tool_categories, tool_name=s_name):
                        continue
                    filtered.append(schema)
                return filtered
        except Exception as exc:
            logger.debug(f"[UnifiedAgentLoop] Role tool filter skipped for '{category}': {exc}")
        return schemas

    def _cap_dynamic_tools_for_capacity(
        self, candidates: List[Dict[str, Any]], *, current_active_count: int
    ) -> List[Dict[str, Any]]:
        """Respect PromptCapacityTier budget when injecting dynamically loaded schemas into active_tools."""
        if not candidates:
            return []
        try:
            from monika.infrastructure.llm.prompt_tiers import (
                PromptCapacityTier,
                _STRICT_EIGHT_TOOL_TAG_RE,
                resolve_adaptive_compact_tool_budget,
                resolve_prompt_capacity_tier,
            )

            model_name_cap = self._get_client_str_attr(self.llm_client, "model", default="")
            provider_name_cap = self._get_client_str_attr(self.llm_client, "provider", default="")
            tier = resolve_prompt_capacity_tier(
                model_name=model_name_cap,
                provider_name=provider_name_cap,
                settings=self.settings,
            )
            if tier == PromptCapacityTier.COMPACT or bool(_STRICT_EIGHT_TOOL_TAG_RE.search(model_name_cap.lower())):
                explicit_cfg = (
                    (self.settings or {}).get("max_compact_tools") if isinstance(self.settings, dict) else None
                )
                max_compact = resolve_adaptive_compact_tool_budget(
                    model_name=model_name_cap,
                    provider_name=provider_name_cap,
                    settings=self.settings,
                    explicit_cap=int(explicit_cfg) if explicit_cfg is not None else None,
                )
                slots_left = max(0, max_compact - current_active_count)
                return candidates[:slots_left]
        except Exception as exc:
            logger.debug(f"[UnifiedAgentLoop] Dynamic tool capacity cap skipped: {exc}")
        return candidates

    _PROTECTED_DYNAMIC_EVICTION_TOOLS: frozenset[str] = frozenset(
        {
            "load_tool_category",
            "search_tools",
            "describe_tool",
            "read_file",
            "propose_action",
            "present_deliverables",
            "calculate_position_size",
        }
    )

    @staticmethod
    def _schema_tool_name(schema: Any) -> str:
        """Return canonical tool name from OpenAI or flat tool schema dicts."""
        if not isinstance(schema, dict):
            return ""
        return str(schema.get("name") or (schema.get("function") or {}).get("name") or "")

    @classmethod
    def _is_protected_from_dynamic_eviction(cls, tool_name: str) -> bool:
        """Identify core discovery, read, and terminal submission tools never evicted under LRU."""
        if not tool_name:
            return True
        return tool_name in cls._PROTECTED_DYNAMIC_EVICTION_TOOLS or tool_name.startswith("submit_")

    def _promote_dynamic_tools_with_lru(
        self,
        active_tools: List[Dict[str, Any]],
        active_tool_name_set: Set[str],
        candidates: List[Dict[str, Any]],
        dynamic_promoted_lru: deque[str],
    ) -> List[Dict[str, Any]]:
        """Promote newly loaded schemas into active_tools, evicting oldest LRU tools under COMPACT caps."""
        if not candidates:
            return []

        deduped_candidates: List[Dict[str, Any]] = []
        seen_names: Set[str] = set()
        for item in candidates:
            t_name = self._schema_tool_name(item)
            if t_name and t_name not in active_tool_name_set and t_name not in seen_names:
                seen_names.add(t_name)
                deduped_candidates.append(item)

        if not deduped_candidates:
            return []

        max_cap: Optional[int] = None
        try:
            from monika.infrastructure.llm.prompt_tiers import (
                PromptCapacityTier,
                _STRICT_EIGHT_TOOL_TAG_RE,
                resolve_adaptive_compact_tool_budget,
                resolve_prompt_capacity_tier,
            )

            model_name_cap = self._get_client_str_attr(self.llm_client, "model", default="")
            provider_name_cap = self._get_client_str_attr(self.llm_client, "provider", default="")
            tier = resolve_prompt_capacity_tier(
                model_name=model_name_cap,
                provider_name=provider_name_cap,
                settings=self.settings,
            )
            if tier == PromptCapacityTier.COMPACT or bool(_STRICT_EIGHT_TOOL_TAG_RE.search(model_name_cap.lower())):
                explicit_cfg = (
                    (self.settings or {}).get("max_compact_tools") if isinstance(self.settings, dict) else None
                )
                max_cap = resolve_adaptive_compact_tool_budget(
                    model_name=model_name_cap,
                    provider_name=provider_name_cap,
                    settings=self.settings,
                    explicit_cap=int(explicit_cfg) if explicit_cfg is not None else None,
                )
        except Exception as exc:
            logger.debug(f"[UnifiedAgentLoop] Dynamic LRU tier resolution skipped: {exc}")

        if max_cap is None:
            for item in deduped_candidates:
                t_name = self._schema_tool_name(item)
                active_tools.append(item)
                active_tool_name_set.add(t_name)
                if t_name in dynamic_promoted_lru:
                    dynamic_promoted_lru.remove(t_name)
                dynamic_promoted_lru.append(t_name)
            return deduped_candidates

        def _remove_active_tool(evict_name: str) -> bool:
            for idx in range(len(active_tools) - 1, -1, -1):
                if self._schema_tool_name(active_tools[idx]) == evict_name:
                    active_tools.pop(idx)
                    active_tool_name_set.discard(evict_name)
                    return True
            return False

        promoted: List[Dict[str, Any]] = []
        for item in deduped_candidates:
            t_name = self._schema_tool_name(item)
            if len(active_tools) >= max_cap:
                evicted = False
                # 1. Evict oldest previously promoted dynamic tool first (never evict items from current batch)
                for _ in range(len(dynamic_promoted_lru)):
                    oldest = dynamic_promoted_lru.popleft()
                    if oldest in seen_names or self._is_protected_from_dynamic_eviction(oldest):
                        dynamic_promoted_lru.append(oldest)
                        continue
                    if _remove_active_tool(oldest):
                        evicted = True
                        break
                # 2. If still full, evict least-protected tail tool from initial active set
                if not evicted:
                    for idx in range(len(active_tools) - 1, -1, -1):
                        cand_name = self._schema_tool_name(active_tools[idx])
                        if self._is_protected_from_dynamic_eviction(cand_name):
                            continue
                        if cand_name in seen_names:
                            continue
                        active_tools.pop(idx)
                        active_tool_name_set.discard(cand_name)
                        evicted = True
                        break
                if not evicted:
                    break

            active_tools.append(item)
            active_tool_name_set.add(t_name)
            if t_name in dynamic_promoted_lru:
                dynamic_promoted_lru.remove(t_name)
            dynamic_promoted_lru.append(t_name)
            promoted.append(item)

        return promoted

    async def _invoke_generate_content(
        self,
        gen_content_fn: Any,
        messages: List[Dict[str, Any]],
        system_prompt: Any,
        response_schema: Optional[Dict[str, Any]],
    ) -> Any:
        """Invoke schema-capable generate_content with signature-safe optional parameters."""
        user_msg = self._build_user_message_for_generate_content(messages)
        sys_str = system_prompt if isinstance(system_prompt, str) else str(system_prompt or "")
        kw: Dict[str, Any] = {}
        temp_val = getattr(self, "_active_temperature", None)
        max_tok_val = getattr(self, "_active_max_tokens", None)
        try:
            params = inspect.signature(gen_content_fn).parameters
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        except ValueError, TypeError:
            params = {}
            has_var_kw = False
        if response_schema is not None and ("response_schema" in params or has_var_kw):
            kw["response_schema"] = response_schema
        if temp_val is not None and ("temperature" in params or has_var_kw):
            kw["temperature"] = temp_val
        if max_tok_val is not None and ("max_tokens" in params or has_var_kw):
            kw["max_tokens"] = max_tok_val
        txt = await gen_content_fn(system_prompt=sys_str, user_message=user_msg, **kw)
        if isinstance(txt, str) or txt is None:
            return type("TextResponse", (), {"content": txt or "", "usage": None})()
        return txt

    def _apply_turn_thinking_budget(
        self,
        *,
        turns: int,
        called_tools: Set[str],
        base_thinking_level: str,
        escalation_steps: int,
        touched_snapshots: Dict[int, Tuple[Any, Dict[str, Any]]],
    ) -> Optional[int]:
        """Compute and apply turn-phase adaptive thinking budget with answer-headroom clamping."""
        client = self.llm_client
        set_fn = self._get_real_client_method(client, "set_thinking_budget")
        if client is None or set_fn is None:
            return None

        lvl_clean = (base_thinking_level or "none").strip().lower()
        if lvl_clean in ("none", "off") and escalation_steps <= 0:
            return None

        if id(client) not in touched_snapshots:
            touched_snapshots[id(client)] = (client, self._capture_client_thinking_state(client))

        from monika.infrastructure.llm.adaptive_thinking import (
            clamp_thinking_budget_to_answer_room,
            resolve_turn_thinking_budget,
        )
        from monika.infrastructure.providers.capabilities import resolve_effective_max_tokens

        eff_base = (
            "none"
            if lvl_clean in ("none", "off") and not escalation_steps
            else ("medium" if lvl_clean in ("none", "off") else lvl_clean)
        )
        raw_budget = resolve_turn_thinking_budget(
            turn=turns,
            called_tools=called_tools,
            base_thinking=eff_base,
            is_agentic=True,
            domain_profile=self.domain_profile,
            task_role=self.task_role,
        )
        if raw_budget <= 0:
            set_fn(0)
            return 0
        if escalation_steps > 0:
            ladder = (1024, 4096, 10000, 16000)
            idx = min(len(ladder) - 1, next((i for i, v in enumerate(ladder) if v >= raw_budget), 0) + escalation_steps)
            raw_budget = max(raw_budget, ladder[idx])

        prov_name = self._get_client_str_attr(client, "provider_name", "provider", default="")
        model_name = self._get_client_str_attr(client, "model_name", "model", default="")
        if self.task_role:
            from monika.core.config.role_profiles import get_role_capability_profile

            min_reserve = get_role_capability_profile(self.task_role).min_answer_tokens
        else:
            min_reserve = 2048 if self.domain_profile in ("coding", "research", "cua") else 1024
        active_max = getattr(self, "_active_max_tokens", None)
        base_client_max = getattr(client, "_base_max_tokens", None)
        has_active_max = isinstance(active_max, int) and not isinstance(active_max, bool)
        has_base_client_max = isinstance(base_client_max, int) and not isinstance(base_client_max, bool)
        raw_req_max = (
            active_max
            if has_active_max
            else (base_client_max if has_base_client_max else getattr(client, "max_tokens", None))
        )
        req_max_tok = raw_req_max if isinstance(raw_req_max, int) and not isinstance(raw_req_max, bool) else None
        client_tb = getattr(client, "thinking_budget", 0)
        includes_thinking = bool(
            not has_active_max
            and not has_base_client_max
            and req_max_tok is not None
            and isinstance(client_tb, int)
            and not isinstance(client_tb, bool)
            and client_tb > 0
        )
        max_tok = resolve_effective_max_tokens(
            model_name=model_name,
            provider_name=prov_name,
            requested_max_tokens=req_max_tok,
            thinking_budget=raw_budget,
            thinking_level=eff_base,
            settings=self.settings,
            min_answer_headroom=min_reserve,
            max_tokens_includes_thinking=includes_thinking,
        )
        clamped = clamp_thinking_budget_to_answer_room(raw_budget, max_tok, min_answer_tokens=min_reserve)
        if clamped > 0 or lvl_clean not in ("none", "off"):
            set_fn(clamped)
            return clamped
        return None

    async def _invoke_llm_step(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        system_prompt: Any,
    ) -> Any:
        """Invoke the active LLM client while forwarding next-turn tool_choice, max_tokens, and schema."""
        tool_choice = self._next_turn_tool_choice
        active_max_tokens = getattr(self, "_active_max_tokens", None)
        active_temperature = getattr(self, "_active_temperature", None)

        def _optional_llm_kwargs(method: Any) -> Dict[str, Any]:
            extra: Dict[str, Any] = {}
            try:
                params = inspect.signature(method).parameters
                has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
                if tool_choice is not None and ("tool_choice" in params or has_var_kw):
                    extra["tool_choice"] = tool_choice
                if (
                    isinstance(active_max_tokens, int)
                    and not isinstance(active_max_tokens, bool)
                    and active_max_tokens > 0
                    and ("max_tokens" in params or has_var_kw)
                ):
                    extra["max_tokens"] = active_max_tokens
                if isinstance(active_temperature, (int, float)) and ("temperature" in params or has_var_kw):
                    extra["temperature"] = float(active_temperature)
                return extra
            except ValueError, TypeError:
                return {}

        response_schema = getattr(self, "_active_response_schema", None)
        delta_cb = getattr(self, "_active_on_text_delta", None)
        if (
            getattr(self, "_prefer_native_stream", False)
            and delta_cb is not None
            and not tools
            and response_schema is None
        ):
            stream_content_fn = self._get_real_client_method(self.llm_client, "generate_content_stream")
            stream_fn = self._get_real_client_method(self.llm_client, "generate_stream")
            if stream_content_fn is not None or stream_fn is not None:
                sys_str = (
                    system_prompt
                    if isinstance(system_prompt, str)
                    else str(getattr(system_prompt, "system_prompt", system_prompt) or "")
                )
                # Preserve caller's original conversation_history split before consecutive-user repair merging
                surface_msgs = (
                    self._active_surface.derive_messages(include_system=False)
                    if self._active_surface is not None
                    else []
                )
                stream_source = surface_msgs or messages
                hist_msgs = [dict(m) for m in stream_source[:-1]] if len(stream_source) > 1 else []
                last_user_msg = (
                    self._build_user_message_for_generate_content([stream_source[-1]]) if stream_source else ""
                )

                async def _collect_stream(async_iter: Any) -> Any:
                    chunks: List[str] = []
                    captured_usage: Any = None
                    async for raw_chunk in async_iter:
                        chunk_usage = getattr(raw_chunk, "usage", None)
                        if chunk_usage is None:
                            chunk_usage = getattr(raw_chunk, "usage_metadata", None)
                        if chunk_usage is not None:
                            captured_usage = chunk_usage
                        text_chunk = (
                            raw_chunk if isinstance(raw_chunk, str) else getattr(raw_chunk, "text", str(raw_chunk))
                        )
                        if text_chunk:
                            chunks.append(text_chunk)
                            self._active_streamed_deltas = True
                            cb_res = delta_cb(text_chunk)
                            if inspect.isawaitable(cb_res):
                                await cb_res
                    if captured_usage is None:
                        captured_usage = getattr(self.llm_client, "_last_usage", None)
                    return type("TextResponse", (), {"content": "".join(chunks), "usage": captured_usage})()

                if stream_content_fn is not None:
                    extra_kw = _optional_llm_kwargs(stream_content_fn)
                    return await _collect_stream(
                        stream_content_fn(
                            system_prompt=sys_str,
                            user_message=last_user_msg,
                            conversation_history=hist_msgs or None,
                            **extra_kw,
                        )
                    )
                if stream_fn is not None:
                    extra_kw = _optional_llm_kwargs(stream_fn)
                    return await _collect_stream(
                        stream_fn(
                            self._build_user_message_for_generate_content(stream_source),
                            system=sys_str,
                            **extra_kw,
                        )
                    )

        run_tool_fn = self._get_real_client_method(self.llm_client, "run_tool_agent")
        if run_tool_fn is not None:
            extra_kw = _optional_llm_kwargs(run_tool_fn)
            return await run_tool_fn(messages, tools, system_prompt, **extra_kw)

        gen_tools_fn = self._get_real_client_method(self.llm_client, "generate_with_tools")
        gen_content_fn = self._get_real_client_method(self.llm_client, "generate_content")
        gen_fn = self._get_real_client_method(self.llm_client, "generate")

        if response_schema is not None and not tools and gen_content_fn is not None:
            return await self._invoke_generate_content(gen_content_fn, messages, system_prompt, response_schema)

        if gen_tools_fn is not None:
            extra_kw = _optional_llm_kwargs(gen_tools_fn)
            return await gen_tools_fn(
                messages=messages,
                tools=tools,
                system_prompt=system_prompt,
                **extra_kw,
            )

        if response_schema is not None and gen_content_fn is not None:
            return await self._invoke_generate_content(gen_content_fn, messages, system_prompt, response_schema)

        if gen_fn is not None:
            txt = await gen_fn(
                prompt=self._build_user_message_for_generate_content(messages),
                system=system_prompt,
            )
            if isinstance(txt, str) or txt is None:
                return type("TextResponse", (), {"content": txt or "", "usage": None})()
            return txt

        if gen_content_fn is not None:
            return await self._invoke_generate_content(gen_content_fn, messages, system_prompt, response_schema)

        raise RuntimeError("Configured LLM client has no compatible generation interface")

    @staticmethod
    def _extract_target_paths(tool_name: str, arguments: Any) -> List[str]:
        """Extract filesystem path arguments for safety validation and deliverable tracking."""
        if not isinstance(arguments, dict):
            return []
        if tool_name == "apply_file_patch":
            patch_text = str(arguments.get("patch_text") or "")
            if not patch_text.strip():
                return []
            try:
                from monika.application.analysis.tools.file_patch_engine import V4APatchParser

                extracted: List[str] = []
                for op in V4APatchParser.parse(patch_text):
                    if op.path:
                        extracted.append(str(op.path))
                    if op.new_path:
                        extracted.append(str(op.new_path))
                return extracted
            except Exception:
                return []
        raw_path = (
            arguments.get("path")
            or arguments.get("Path")
            or arguments.get("file_path")
            or arguments.get("filepath")
            or arguments.get("target_file")
            or arguments.get("filename")
            or arguments.get("file")
        )
        return [str(raw_path).strip()] if raw_path and str(raw_path).strip() else []

    @staticmethod
    def _is_scoped_deliverable_write_allowed(
        tool_name: str,
        arguments: Dict[str, Any],
        guard_context: Mapping[str, Any],
    ) -> bool:
        """Allow deliverable writes under reports/, deliverables/, or data/reports/ when not running in cron."""
        if (
            bool(guard_context.get("autonomous_cron"))
            or bool(guard_context.get("is_cron"))
            or "cron" in str(guard_context.get("trigger_source") or "").strip().lower()
            or "cron" in str(guard_context.get("stage_name") or "").strip().lower()
        ):
            return False

        target_paths = UnifiedAgentLoop._extract_target_paths(tool_name, arguments)
        if not target_paths:
            return False

        from monika.core.security.terminal_guard import _resolve_repo_root

        env_root = os.environ.get("MONIKA_WRITE_SAFE_ROOT")
        candidate_roots = (
            [Path(env_root).resolve()] if env_root else [Path.cwd().resolve(), _resolve_repo_root().resolve()]
        )
        seen_roots: List[Path] = []
        for root in candidate_roots:
            if root not in seen_roots:
                seen_roots.append(root)

        for raw_tp in target_paths:
            try:
                resolved_str = assert_safe_write_path(raw_tp)
            except SecurityViolationError:
                return False
            resolved = Path(resolved_str).resolve()
            matched_deliverable = False
            for base_root in seen_roots:
                try:
                    rel = resolved.relative_to(base_root)
                except ValueError:
                    continue
                parts = rel.parts
                if not parts or any(part.startswith(".") for part in parts):
                    continue
                first = parts[0].lower()
                if first in ("reports", "deliverables") and len(parts) >= 2:
                    matched_deliverable = True
                    break
                if len(parts) >= 3 and first == "data" and parts[1].lower() == "reports":
                    matched_deliverable = True
                    break
            if not matched_deliverable:
                return False
        return True

    async def _check_safety_fortress(
        self,
        call_id: str,
        tool_name: str,
        arguments: Dict[str, Any],
        effective_approval_cb: Optional[Callable[[str, str, Dict[str, Any]], Any]],
        effective_require_approval: Optional[bool],
        session_id: str,
        guard_context: Optional[Dict[str, Any]] = None,
    ) -> Optional[ToolCallOutcome]:
        """Enforce hardline security blocklist, path safety, and fail-closed operator approval."""
        from monika.application.agent.harness.user_approval_service import (
            ApprovalOutcome,
            get_user_approval_service,
        )

        effective_guard_ctx = guard_context if guard_context is not None else self.guard_context
        t_lower = (tool_name or "").strip().lower()
        scoped_deliverable_allowed = False
        is_interactive_proposal = (
            tool_name == "propose_action"
            and effective_guard_ctx.get("interactive_chat") is True
            and is_in_plan_mode(effective_guard_ctx) is not True
        )

        # RoleCapabilityProfile fail-closed gate for configured task roles
        if self.task_role:
            from monika.core.config.role_profiles import (
                ROLE_CAPABILITY_PROFILES,
                get_role_capability_profile,
                resolve_canonical_task_role,
            )

            canonical_role = resolve_canonical_task_role(self.task_role, warn=False)
            if canonical_role in ROLE_CAPABILITY_PROFILES:
                from monika.core.security.tool_classification import is_tool_category_allowed

                cap_profile = get_role_capability_profile(canonical_role)
                if not cap_profile.allowed_tool_categories:
                    return ToolCallOutcome(
                        call_id=call_id,
                        name=tool_name,
                        content=json.dumps(
                            {
                                "status": "blocked_by_role_capability",
                                "role": canonical_role,
                                "error": f"Role '{canonical_role}' does not permit tool execution (allowed_tool_categories is empty).",
                            }
                        ),
                        is_error=True,
                        error_code="ROLE_CAPABILITY_DENIED",
                    )
                resolved_cat = self._resolve_registered_tool_category(tool_name) or "GENERAL"
                if not is_interactive_proposal and not is_tool_category_allowed(
                    resolved_cat, cap_profile.allowed_tool_categories, tool_name=tool_name
                ):
                    return ToolCallOutcome(
                        call_id=call_id,
                        name=tool_name,
                        content=json.dumps(
                            {
                                "status": "blocked_by_role_capability",
                                "role": canonical_role,
                                "tool": tool_name,
                                "category": resolved_cat,
                                "error": f"Role '{canonical_role}' is not permitted to invoke tool '{tool_name}' in category '{resolved_cat}'.",
                            }
                        ),
                        is_error=True,
                        error_code="ROLE_CAPABILITY_DENIED",
                    )
                if t_lower == "computer_use" and not cap_profile.allow_cua:
                    return ToolCallOutcome(
                        call_id=call_id,
                        name=tool_name,
                        content=json.dumps(
                            {
                                "status": "blocked_by_role_capability",
                                "role": canonical_role,
                                "error": f"Role '{canonical_role}' does not have CUA capability (allow_cua=False).",
                            }
                        ),
                        is_error=True,
                        error_code="ROLE_CAPABILITY_DENIED",
                    )
                if tool_name in FILE_WRITE_TOOLS and not cap_profile.allow_filesystem_write:
                    scoped_deliverable_allowed = (
                        cap_profile.allow_deliverable_write
                        and self._is_scoped_deliverable_write_allowed(
                            tool_name,
                            arguments or {},
                            effective_guard_ctx,
                        )
                    )
                    if not scoped_deliverable_allowed:
                        return ToolCallOutcome(
                            call_id=call_id,
                            name=tool_name,
                            content=json.dumps(
                                {
                                    "status": "blocked_by_role_capability",
                                    "role": canonical_role,
                                    "error": f"Role '{canonical_role}' does not have filesystem write capability (allow_filesystem_write=False).",
                                }
                            ),
                            is_error=True,
                            error_code="ROLE_CAPABILITY_DENIED",
                        )
                if t_lower in MUTATING_ACTIONS_MAP and not cap_profile.allow_broker_write:
                    return ToolCallOutcome(
                        call_id=call_id,
                        name=tool_name,
                        content=json.dumps(
                            {
                                "status": "blocked_by_role_capability",
                                "role": canonical_role,
                                "error": f"LLM role '{canonical_role}' cannot execute direct broker or config/service mutations (allow_broker_write=False).",
                            }
                        ),
                        is_error=True,
                        error_code="ROLE_CAPABILITY_DENIED",
                    )

        is_interactive_proposal = (
            tool_name == "propose_action"
            and effective_guard_ctx.get("interactive_chat") is True
            and is_in_plan_mode(effective_guard_ctx) is not True
        )
        if (
            effective_guard_ctx.get("allow_broker_write") is False
            and is_broker_write_tool(tool_name)
            and not is_interactive_proposal
        ):
            return ToolCallOutcome(
                call_id=call_id,
                name=tool_name,
                content=json.dumps(
                    {
                        "status": "blocked_by_role_capability",
                        "role": self.task_role or "subagent",
                        "error": "Direct broker mutation blocked by fail-closed subagent policy (allow_broker_write=False).",
                    }
                ),
                is_error=True,
                error_code="ROLE_CAPABILITY_DENIED",
            )

        if tool_name == "terminal":
            cmd = str((arguments or {}).get("command", "")).strip()
            blocked, reason = is_hardline_blocked_command(cmd)
            if blocked:
                return ToolCallOutcome(
                    call_id=call_id,
                    name=tool_name,
                    content=json.dumps({"status": "blocked_by_safety_fortress", "error": reason}),
                    is_error=True,
                    error_code="SECURITY_BLOCKLIST",
                )

        if tool_name in FILE_WRITE_TOOLS or tool_name in ReadBeforeMutateGuard.MUTATION_TOOLS:
            for tp in self._extract_target_paths(tool_name, arguments):
                try:
                    assert_safe_write_path(tp)
                except SecurityViolationError as sec_err:
                    return ToolCallOutcome(
                        call_id=call_id,
                        name=tool_name,
                        content=json.dumps({"status": "blocked_by_safety_fortress", "error": str(sec_err)}),
                        is_error=True,
                        error_code="SECURITY_PATH_VIOLATION",
                    )

        if tool_name in ReadBeforeMutateGuard.READ_TOOLS:
            for tp in self._extract_target_paths(tool_name, arguments):
                try:
                    assert_safe_read_path(tp)
                except SecurityViolationError as sec_err:
                    return ToolCallOutcome(
                        call_id=call_id,
                        name=tool_name,
                        content=json.dumps({"status": "blocked_by_safety_fortress", "error": str(sec_err)}),
                        is_error=True,
                        error_code="SECURITY_PATH_VIOLATION",
                    )

        if effective_require_approval is False:
            return None

        action_type: Optional[str] = None
        action_desc = ""
        if tool_name == "terminal":
            cmd = str((arguments or {}).get("command", "")).strip()
            if not is_safe_read_only_terminal(cmd):
                action_type = "execute_terminal_command"
                action_desc = f"Execute mutating terminal command: {cmd}"
        elif tool_name == "computer_use":
            gui_action = str((arguments or {}).get("action", "")).lower().strip()
            if gui_action != "screenshot":
                action_type = "desktop_gui_action"
                action_desc = f"Desktop GUI action '{gui_action}'"
        elif is_mutating_mcp_tool(tool_name):
            action_type = "mcp_write"
            action_desc = f"MCP write tool '{tool_name}'"
        elif (
            effective_require_approval is True
            or (
                effective_require_approval is None
                and self.domain_profile == "chat"
                and not (tool_name in FILE_WRITE_TOOLS and scoped_deliverable_allowed)
            )
            or (
                tool_name == "exit_plan_mode"
                and (
                    effective_guard_ctx.get("interactive_chat") is True
                    or effective_guard_ctx.get("gateway_api") is True
                    or effective_guard_ctx.get("require_operator_approval") is True
                    or effective_approval_cb is not None
                )
            )
        ):
            if tool_name in FILE_WRITE_TOOLS:
                action_type = "file_write"
                action_desc = f"File write tool '{tool_name}'"
            elif tool_name == "exit_plan_mode":
                action_type = "exit_plan_mode"
                action_desc = "Exit Plan Mode and enable workspace mutations"
            elif tool_name in MUTATING_ACTIONS_MAP:
                action_type = MUTATING_ACTIONS_MAP[tool_name]
                action_desc = f"Mutating tool '{tool_name}' ({action_type})"

        if action_type is None:
            return None

        surface_msgs = (
            self._active_surface.to_model_messages() if getattr(self, "_active_surface", None) is not None else []
        )
        filtered_review = build_filtered_review_history(
            messages=surface_msgs,
            pending_tool_name=tool_name,
            pending_args=arguments or {},
        )
        details = {
            "tool_name": tool_name,
            "args": arguments or {},
            "session_id": session_id,
            "filtered_review_history": filtered_review,
        }
        approved = False
        if effective_approval_cb is not None:
            try:
                cb_res = effective_approval_cb(action_type, action_desc, details)
                if inspect.isawaitable(cb_res):
                    cb_res = await cb_res
                if isinstance(cb_res, bool):
                    approved = cb_res
                elif cb_res == ApprovalOutcome.ALLOWED_ONCE:
                    approved = True
                elif isinstance(cb_res, str):
                    approved = cb_res.strip().lower() in ("allow", "allowed", "allowed-once", "approved", "yes", "true")
            except Exception as cb_err:
                logger.warning(f"[SafetyFortress] Approval callback error for '{tool_name}' (failing closed): {cb_err}")
                approved = False
        else:
            outcome = await get_user_approval_service().request_approval(
                action_type=action_type,
                description=action_desc,
                details=details,
            )
            approved = outcome == ApprovalOutcome.ALLOWED_ONCE

        if not approved:
            return ToolCallOutcome(
                call_id=call_id,
                name=tool_name,
                content=json.dumps(
                    {
                        "status": "blocked_by_safety_fortress",
                        "action_type": action_type,
                        "error": f"Tool '{tool_name}' requires operator authorization and was denied/unavailable.",
                    }
                ),
                is_error=True,
                error_code="APPROVAL_REQUIRED",
            )
        return None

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

        def _attach_thought_sig(call_dict: Dict[str, Any], src: Any) -> Dict[str, Any]:
            ts = (
                src.get("thoughtSignature") or src.get("thought_signature")
                if isinstance(src, dict)
                else getattr(src, "thoughtSignature", None) or getattr(src, "thought_signature", None)
            )
            if isinstance(ts, str) and ts:
                call_dict["thoughtSignature"] = ts
            return call_dict

        def _extract_tool_calls(raw_calls: Any) -> None:
            for tc in raw_calls or []:
                call_id = (
                    getattr(tc, "id", None)
                    or (tc.get("id") if isinstance(tc, dict) else None)
                    or f"call_{len(tool_calls)}"
                )
                fn = getattr(tc, "function", None) if not isinstance(tc, dict) else tc.get("function")
                if fn is not None:
                    raw_name = getattr(fn, "name", "") if not isinstance(fn, dict) else fn.get("name", "")
                    name = repair_tool_name(str(raw_name))
                    raw_args = getattr(fn, "arguments", {}) if not isinstance(fn, dict) else fn.get("arguments", {})
                    args = UnifiedAgentLoop._parse_raw_arguments(raw_args)
                else:
                    raw_name = getattr(tc, "name", "") if not isinstance(tc, dict) else tc.get("name", "")
                    name = repair_tool_name(str(raw_name))
                    raw_args = (
                        getattr(tc, "arguments", getattr(tc, "input", {}))
                        if not isinstance(tc, dict)
                        else tc.get("arguments", tc.get("input", {}))
                    )
                    args = UnifiedAgentLoop._parse_raw_arguments(raw_args)
                tool_calls.append(_attach_thought_sig({"id": str(call_id), "name": str(name), "input": args}, tc))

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
                            raw_block_args = block.get("input", block.get("arguments", {}))
                            tool_calls.append(
                                _attach_thought_sig(
                                    {
                                        "id": block.get("id", f"call_{len(tool_calls)}"),
                                        "name": repair_tool_name(str(block.get("name", ""))),
                                        "input": UnifiedAgentLoop._parse_raw_arguments(raw_block_args),
                                    },
                                    block,
                                )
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
                            raw_block_args = getattr(block, "input", getattr(block, "arguments", {}))
                            call_dict = _attach_thought_sig(
                                {
                                    "id": getattr(block, "id", f"call_{len(tool_calls)}"),
                                    "name": repair_tool_name(str(getattr(block, "name", ""))),
                                    "input": UnifiedAgentLoop._parse_raw_arguments(raw_block_args),
                                },
                                block,
                            )
                            tool_calls.append(call_dict)
                    elif isinstance(block, dict):
                        b_type = block.get("type", "")
                        if b_type == "text":
                            final_text += block.get("text", "")
                        elif b_type in ("tool_use", "tool_call"):
                            raw_block_args = block.get("input", block.get("arguments", {}))
                            call_dict = _attach_thought_sig(
                                {
                                    "id": block.get("id", f"call_{len(tool_calls)}"),
                                    "name": repair_tool_name(str(block.get("name", ""))),
                                    "input": UnifiedAgentLoop._parse_raw_arguments(raw_block_args),
                                },
                                block,
                            )
                            tool_calls.append(call_dict)
            elif isinstance(content, str):
                final_text = content

        if hasattr(response, "tool_calls") and isinstance(response.tool_calls, (list, tuple)) and response.tool_calls:
            _extract_tool_calls(response.tool_calls)

        if hasattr(response, "usage") and response.usage:
            u = response.usage
            if isinstance(u, dict):
                input_tokens = UnifiedAgentLoop._safe_int(
                    u.get("input_tokens", u.get("prompt_tokens", u.get("prompt_token_count", 0)))
                )
                output_tokens = UnifiedAgentLoop._safe_int(
                    u.get("output_tokens", u.get("completion_tokens", u.get("candidates_token_count", 0)))
                )
                thinking_tokens = UnifiedAgentLoop._safe_int(u.get("thinking_tokens", u.get("thoughts_token_count", 0)))
                cached_tokens = UnifiedAgentLoop._safe_int(
                    u.get("cache_read_input_tokens", u.get("cached_tokens", u.get("cached_content_token_count", 0)))
                )
            else:
                input_tokens = UnifiedAgentLoop._safe_int(getattr(u, "input_tokens", getattr(u, "prompt_tokens", 0)))
                output_tokens = UnifiedAgentLoop._safe_int(
                    getattr(u, "output_tokens", getattr(u, "completion_tokens", 0))
                )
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
        loop_executor: Optional[Any] = None,
    ) -> ToolCallOutcome:
        """
        Execute tool call under financial shield if protected, returning structured outcome.
        Guarantees that broker mutations complete even if outer turn task is cancelled.
        """
        is_protected = is_broker_write_tool(tool_name)
        active_exec = loop_executor if loop_executor is not None else self.tool_executor

        async def _run() -> Any:
            if active_exec is not None:
                if hasattr(active_exec, "execute"):
                    sig = inspect.signature(active_exec.execute)
                    if "session" in sig.parameters:
                        return await active_exec.execute(tool_name, arguments, session=session)
                    return await active_exec.execute(tool_name, arguments)
                elif callable(active_exec):
                    res_call = active_exec(tool_name, arguments)
                    if inspect.isawaitable(res_call):
                        return await res_call
                    return res_call
            elif session is not None:
                from monika.application.analysis.tools.tool_executor import ToolExecutor

                fallback_exec = ToolExecutor(session)
                return await fallback_exec.execute(tool_name, arguments)
            elif tool_name == "propose_action":
                from monika.application.analysis.tools.handlers.position_mgmt import handle_propose_action

                return await handle_propose_action(
                    arguments if isinstance(arguments, dict) else {},
                    session=None,
                )
            return {"status": "error", "message": f"Tool executor not available for {tool_name}"}

        try:
            if tool_name == "submit_asset_analysis" and isinstance(arguments, dict):
                decision_val = str(arguments.get("decision") or "").lower()
                if decision_val in ("buy", "sell", "long", "short"):
                    target_sym = str(arguments.get("symbol") or getattr(active_exec, "symbol", "") or "").upper()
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
                    if not is_intact and target_sym:
                        logger.warning(
                            f"[UnifiedAgentLoop] Proposal for {target_sym} submitted without verified calculate_position_size evidence in ledger."
                        )

            if is_protected:
                # Wrap protected broker/risk calls in asyncio.shield to prevent orphan order states
                res = await asyncio.shield(_run())
            else:
                res = await _run()

            is_err = is_tool_error_payload(res)
            cleaned_res, media_blocks = extract_media_blocks_from_tool_result(res, tool_name=tool_name)
            res_dict = cleaned_res if isinstance(cleaned_res, dict) else {"content": str(cleaned_res)}
            if not is_err:
                self.verification_ledger.record_tool_execution(
                    tool_name,
                    arguments if isinstance(arguments, dict) else {},
                    res_dict,
                )
            content_str = json.dumps(cleaned_res) if isinstance(cleaned_res, (dict, list)) else str(cleaned_res)
            return ToolCallOutcome(
                call_id=call_id,
                name=tool_name,
                content=content_str,
                is_error=is_err,
                media_blocks=media_blocks,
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

    def _seed_surface_initial_events(
        self,
        active_surface: SessionSurface,
        system_prompt: Any,
        messages: List[Dict[str, Any]],
    ) -> None:
        """Seed system prompt and initial conversation messages onto a fresh SessionSurface."""
        volatile_overlay = ""
        self_check_tail = ""
        resolved_sys: Any = system_prompt
        if isinstance(system_prompt, tuple) and len(system_prompt) >= 2:
            resolved_sys = system_prompt[0]
            volatile_overlay = str(system_prompt[1] or "")
            self_check_tail = str(getattr(system_prompt, "self_check_suffix", "") or "").strip()
        else:
            assemble_fn = getattr(system_prompt, "assemble", None)
            if callable(assemble_fn):
                provider_name = self._get_client_str_attr(
                    self.llm_client, "provider_name", "provider", default="default"
                ).lower()
                resolved_sys = assemble_fn(provider=provider_name, quarantine_volatile=True)
                volatile_overlay = str(getattr(system_prompt, "tier3_volatile", "") or "")
            else:
                compiled_sys = getattr(system_prompt, "system_prompt", None)
                if isinstance(compiled_sys, str) and hasattr(system_prompt, "cache_prefix_sha256"):
                    resolved_sys = compiled_sys
                    volatile_overlay = str(getattr(system_prompt, "block3_volatile_user", "") or "")
                    self_check_tail = str(
                        getattr(system_prompt, "self_check_suffix", "")
                        or getattr(system_prompt, "block4_scaffold", "")
                        or ""
                    ).strip()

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
            overlay_needle = volatile_overlay.strip()
            already_present = any(
                isinstance(m_copy.get("content"), str)
                and (
                    "<volatile_overlay>" in m_copy["content"]
                    or (bool(overlay_needle) and overlay_needle in m_copy["content"])
                )
                for m_copy in cloned_msgs
            )
            if not already_present:
                overlay_block = f"<volatile_overlay>\n{volatile_overlay}\n</volatile_overlay>"
                injected_overlay = False
                for m_copy in reversed(cloned_msgs):
                    if m_copy.get("role") == "user" and isinstance(m_copy.get("content"), str):
                        m_copy["content"] = f"{m_copy['content']}\n\n{overlay_block}"
                        injected_overlay = True
                        break
                if not injected_overlay:
                    cloned_msgs.append({"role": "user", "content": overlay_block})
        if self_check_tail:
            injected_check = False
            for m_copy in reversed(cloned_msgs):
                if m_copy.get("role") == "user" and isinstance(m_copy.get("content"), str):
                    if self_check_tail[:40] not in m_copy["content"]:
                        m_copy["content"] = f"{m_copy['content']}\n\n{self_check_tail}"
                    injected_check = True
                    break
            if not injected_check:
                cloned_msgs.append({"role": "user", "content": self_check_tail})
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

    def _drain_steering_directives(
        self,
        active_surface: SessionSurface,
        steering_queue: Optional[Any],
    ) -> None:
        """Drain queued in-flight steering messages and abort cleanly on ESTOP directives."""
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
                s_msg.get("content", str(s_msg)) if isinstance(s_msg, dict) else getattr(s_msg, "content", str(s_msg))
            )
            s_sender = s_msg.get("sender") if isinstance(s_msg, dict) else getattr(s_msg, "sender", None)
            if re.search(r"\b(?:ESTOP|HALT_AGENT|ABORT_LOOP)\b", s_content.upper()):
                logger.critical(
                    f"[UnifiedAgentLoop] Emergency steering directive detected: {s_content}. Aborting loop."
                )
                raise asyncio.CancelledError(f"Emergency stop: {s_content}")

            directive_prefix = f"[{str(s_sender).upper()} STEERING DIRECTIVE]" if s_sender else "[OPERATOR DIRECTIVE]"
            active_surface.append_event(
                event_type="user/message",
                message={"role": "user", "content": f"{directive_prefix}: {s_content}"},
                surface_op="append",
            )

    async def _execute_llm_turn_with_retries(
        self,
        active_surface: SessionSurface,
        current_messages: List[Dict[str, Any]],
        active_tools: List[Dict[str, Any]],
        system_prompt: Any,
        turns: int,
        total_steps: int,
        effective_timeout: float,
        stage_name: str,
        phase_latencies: Dict[str, float],
    ) -> Tuple[Any, Optional[Exception], int]:
        """Run an LLM step with bounded retries, emergency compaction, and fallback swap."""
        response = None
        in_step_retries = 0
        step_error: Optional[Exception] = None
        msgs_for_step = repair_message_history(list(current_messages))
        plugin_mgr = get_plugin_manager()
        try:
            await plugin_mgr.emit(
                PluginHook.PRE_LLM_CALL,
                stage_name=stage_name,
                turn=turns,
                messages=msgs_for_step,
                tools=active_tools,
            )

            while in_step_retries <= MAX_IN_STEP_RETRIES:
                total_steps += 1
                active_surface.append_event(
                    event_type="step/start",
                    metadata={"turn": turns, "step": total_steps, "global_step": total_steps},
                )
                try:
                    step_llm_start = time.monotonic()
                    sys_prompt_for_llm = self._surface_node_0 if self._surface_node_0 is not None else system_prompt
                    msgs_for_llm = copy.deepcopy(msgs_for_step)
                    async with asyncio.timeout(effective_timeout):
                        response = await self._invoke_llm_step(
                            msgs_for_llm,
                            active_tools,
                            sys_prompt_for_llm,
                        )

                    phase_latencies[f"turn_{turns}_step_{total_steps}_llm"] = time.monotonic() - step_llm_start
                    step_error = None
                    break
                except TimeoutError:
                    step_error = TimeoutError(f"LLM call timed out after {int(effective_timeout)}s")
                    if in_step_retries < 1:
                        in_step_retries += 1
                        logger.warning(f"[UnifiedAgentLoop] Timeout on turn {turns} step {total_steps}; retrying once.")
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
                        msgs_for_step = repair_message_history(
                            self.compactor.emergency_compact(msgs_for_step, domain_profile=self.domain_profile)
                        )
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

            if (step_error is not None or response is None) and not self._fallback_used:
                if self._try_fallback_swap(stage_name, step_error, active_tools=active_tools):
                    msgs_for_fb = repair_message_history(active_surface.derive_messages(include_system=False))
                    sys_prompt_for_llm = self._surface_node_0 if self._surface_node_0 is not None else system_prompt
                    step_error = None
                    try:
                        async with asyncio.timeout(max(0.05, float(effective_timeout))):
                            response = await self._invoke_llm_step(
                                copy.deepcopy(msgs_for_fb),
                                active_tools,
                                sys_prompt_for_llm,
                            )
                    except TimeoutError:
                        step_error = TimeoutError(f"Fallback LLM call timed out after {effective_timeout:.2f}s")
                        response = None
                    except Exception as fb_exc:
                        step_error = fb_exc
                        response = None

            return response, step_error, total_steps
        finally:
            self._next_turn_tool_choice = None

    def _append_follow_up_event(
        self,
        active_surface: SessionSurface,
        turns: int,
        total_steps: int,
    ) -> None:
        """Pop one queued follow-up item and append it onto the surface for continuation."""
        f_msg = self._follow_up_queue.popleft()
        f_content = (
            f_msg.get("content", str(f_msg)) if isinstance(f_msg, dict) else getattr(f_msg, "content", str(f_msg))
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

    def _evaluate_anti_slop_retry(
        self,
        active_surface: SessionSurface,
        final_text: str,
        stage_name: str,
        turns: int,
        total_steps: int,
        effective_max_turns: int,
        slop_retry_done: bool,
        min_chars: int = 0,
    ) -> Tuple[bool, str, bool]:
        """Run AntiSlopQualityGate once and either request a retry or sanitize the final text."""
        from monika.application.agent.harness.anti_slop_gate import AntiSlopQualityGate

        meets_len = bool(final_text) and len(final_text.strip()) >= min_chars
        if meets_len and not slop_retry_done and turns < effective_max_turns:
            has_schema = getattr(self, "_active_response_schema", None) is not None
            slop_verdict = AntiSlopQualityGate.evaluate(
                final_text,
                stage_name=stage_name,
                require_quantitative_grounding=(self.domain_profile == "trading" and not has_schema),
                forbid_emojis=(self.domain_profile in ("trading", "coding")),
            )
            if not slop_verdict.passed:
                active_surface.append_event(
                    event_type="user/message",
                    message={
                        "role": "user",
                        "content": (
                            "<system-reminder type='quality-gate'>"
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
                return True, final_text, True
        sanitized = (
            AntiSlopQualityGate.sanitize_surface_slop(final_text) if (min_chars == 0 or meets_len) else final_text
        )
        return False, sanitized, slop_retry_done

    async def _handle_no_tool_calls_turn(
        self,
        active_surface: SessionSurface,
        active_tools: List[Dict[str, Any]],
        stage_name: str,
        enforce_mandatory_when_unequipped: bool,
        extracted_text: str,
        final_text: str,
        turns: int,
        total_steps: int,
        effective_max_turns: int,
        called_tools: Set[str],
        unpersisted_validation_failures: Set[str],
        turn_state: Any,
        tool_calls_made: int,
        slop_retry_done: bool,
        emergency_recovery_turns_used: int = 0,
    ) -> Tuple[str, str, Optional[str], int, bool, int]:
        """Audit completion via TurnStopAuditor, follow-up queue, and AntiSlopQualityGate."""
        from monika.application.agent.harness.turn_stop_auditor import TurnStopAuditor

        derived_msgs = active_surface.derive_messages(include_system=True)
        pre_audit_len = len(derived_msgs)
        active_tool_names = {
            str(t.get("name") or (t.get("function") or {}).get("name") or "")
            for t in active_tools
            if isinstance(t, dict)
        }
        mandatory_for_stage = self.get_mandatory_tool_for_stage(stage_name)
        audit_stage_name = (
            stage_name
            if (
                not mandatory_for_stage or mandatory_for_stage in active_tool_names or enforce_mandatory_when_unequipped
            )
            else f"unequipped_{stage_name}"
        )
        stop_verdict = await TurnStopAuditor.audit_completion_async(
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
            emergency_recovery_turns_used=emergency_recovery_turns_used,
            max_emergency_recovery_turns=min(3, max(1, effective_max_turns - emergency_recovery_turns_used)),
            slop_retry_done=slop_retry_done,
        )
        new_slop_done = slop_retry_done or bool(getattr(stop_verdict, "slop_retried", False))
        added_recovery = int(getattr(stop_verdict, "emergency_recovery_turns_added", 0) or 0)
        new_recovery_used = emergency_recovery_turns_used + added_recovery
        if not stop_verdict.can_break:
            new_audit_msgs = derived_msgs[pre_audit_len:]
            if added_recovery > 0:
                effective_max_turns += added_recovery
            elif any("FOLLOW-UP" in str(m.get("content", "")) for m in new_audit_msgs) and turns >= effective_max_turns:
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
            return "continue", final_text, None, effective_max_turns, new_slop_done, new_recovery_used

        updated_final = stop_verdict.final_text or final_text
        if (
            mandatory_for_stage
            and audit_stage_name == stage_name
            and mandatory_for_stage not in called_tools
            and turns >= effective_max_turns
        ):
            err = (
                stop_verdict.unverified_stop_gate_error
                or f"Mandatory submission tool '{mandatory_for_stage}' was never called before max turns ({effective_max_turns})."
            )
            active_surface.append_event(
                event_type="turn/end",
                metadata={"turn": turns, "steps": total_steps, "status": "mandatory_tool_missing"},
            )
            return "break", updated_final, err, effective_max_turns, new_slop_done, new_recovery_used

        if stop_verdict.unverified_stop_gate_error and turns >= effective_max_turns:
            active_surface.append_event(
                event_type="turn/end",
                metadata={"turn": turns, "steps": total_steps, "status": "stop_gate_failed"},
            )
            return (
                "break",
                updated_final,
                stop_verdict.unverified_stop_gate_error,
                effective_max_turns,
                new_slop_done,
                new_recovery_used,
            )

        if self._follow_up_queue:
            if turns >= effective_max_turns:
                effective_max_turns += 1
            self._append_follow_up_event(active_surface, turns, total_steps)
            return "continue", updated_final, None, effective_max_turns, new_slop_done, new_recovery_used

        active_surface.append_event(
            event_type="turn/end",
            metadata={"turn": turns, "steps": total_steps, "status": "completed"},
        )
        return "break", updated_final, None, effective_max_turns, new_slop_done, new_recovery_used

    def _process_and_append_tool_outcomes(
        self,
        *,
        outcomes: List[ToolCallOutcome],
        active_surface: SessionSurface,
        active_tools: List[Dict[str, Any]],
        active_tool_name_set: Set[str],
        dynamic_tool_schemas: Dict[str, Dict[str, Any]],
        dynamic_promoted_lru: deque[str],
        called_tools: Set[str],
        unpersisted_validation_failures: Set[str],
        mandatory_tool: Optional[str],
        turns: int,
        call_args_by_id: Dict[str, Any],
        max_tool_result_chars: int,
        tool_calls_made: int,
        escalation_steps: int,
    ) -> Tuple[int, int]:
        """Process tool outcomes, append tool/result events, and forward multimodal image blocks."""
        turn_media_blocks: List[Dict[str, Any]] = []
        turn_media_sources: List[str] = []
        for outcome in outcomes:
            tool_calls_made += 1
            if outcome.is_error:
                escalation_steps += 1
            if not outcome.is_error:
                called_tools.add(outcome.name)
                if outcome.name in dynamic_promoted_lru:
                    dynamic_promoted_lru.remove(outcome.name)
                    dynamic_promoted_lru.append(outcome.name)
                if outcome.name == mandatory_tool:
                    unpersisted_validation_failures.discard(outcome.name)
                if outcome.name == "load_tool_category":
                    try:
                        loaded_payload = json.loads(outcome.content)
                        new_schemas = loaded_payload.get("schemas") if isinstance(loaded_payload, dict) else None
                        loaded_cat = (
                            str(loaded_payload.get("category", "dynamic"))
                            if isinstance(loaded_payload, dict)
                            else "dynamic"
                        )
                        if isinstance(new_schemas, list):
                            allowed_schemas = self._filter_loaded_tools_for_role(loaded_cat, new_schemas)
                            newly_registered: List[Dict[str, Any]] = []
                            for s in allowed_schemas:
                                if isinstance(s, dict):
                                    s_name = self._schema_tool_name(s)
                                    if s_name and s_name not in active_tool_name_set:
                                        dynamic_tool_schemas[s_name] = s
                                        newly_registered.append(s)
                            if newly_registered:
                                newly_registered.sort(key=lambda item: self._schema_tool_name(item))
                                native_additions = self._promote_dynamic_tools_with_lru(
                                    active_tools,
                                    active_tool_name_set,
                                    newly_registered,
                                    dynamic_promoted_lru,
                                )
                                promoted_for_prompt = native_additions or newly_registered
                                active_surface.append_event(
                                    event_type="user/message",
                                    message={
                                        "role": "user",
                                        "content": (
                                            f'<loaded_tool_schemas category="{loaded_cat}">\n'
                                            f"{json.dumps(promoted_for_prompt)}\n"
                                            "</loaded_tool_schemas>"
                                        ),
                                    },
                                    surface_op="append",
                                )
                    except Exception:
                        pass
            self.stall_guard.record_call(
                outcome.name,
                outcome.content,
                turn_idx=turns,
                tool_args=call_args_by_id.get(outcome.call_id),
            )
            pruned_content = self.general_tool_pruner.prune_by_tool_type(
                outcome.name,
                outcome.content,
                max_chars=max_tool_result_chars,
            )
            if outcome.name in UNTRUSTED_EXTERNAL_TOOLS and "<untrusted_external_content" not in pruned_content:
                try:
                    pruned_content = PromptInjectionScanner.sanitize_or_block(pruned_content, source=outcome.name)
                except Exception as ex:
                    logger.warning(f"Prompt injection scanner failed for '{outcome.name}': {ex}. Quarantining content.")
                    pruned_content = (
                        f"[SECURITY WARNING: External content from '{outcome.name}' "
                        "quarantined due to safety scanner exception]"
                    )
                pruned_content = (
                    f'<untrusted_external_content source="{outcome.name}">\n'
                    f"{pruned_content}\n"
                    "</untrusted_external_content>"
                )
            active_surface.append_event(
                event_type="tool/result",
                message={
                    "role": "tool",
                    "tool_call_id": outcome.call_id,
                    "content": pruned_content,
                },
                surface_op="append",
            )
            if outcome.media_blocks:
                turn_media_blocks.extend(outcome.media_blocks)
                turn_media_sources.append(outcome.name)

        if turn_media_blocks:
            sources_label = ", ".join(dict.fromkeys(turn_media_sources))
            active_surface.append_event(
                event_type="user/message",
                message={
                    "role": "user",
                    "content": [
                        {"type": "text", "text": f"[Visual tool output attached from {sources_label}]"},
                        *turn_media_blocks,
                    ],
                },
                surface_op="append",
            )
        return tool_calls_made, escalation_steps

    def _record_tool_success_side_effects(
        self,
        outcome: ToolCallOutcome,
        call: PlannedToolCall,
        turn_state: Any,
        seen_signatures: Set[str],
        signature_counts: Dict[str, int],
        sig: str,
        call_count: int,
        repeat_suppress_threshold: int,
    ) -> ToolCallOutcome:
        """Update guardrail tracking, stop-gate context, and duplicate advisories on tool success."""
        call_args = call.arguments if isinstance(call.arguments, dict) else {}
        self.guardrail_controller.record_tool_call(call.name, call_args)
        self.guardrail_controller.record_success()
        is_mutating_file_tool = (
            call.name in FILE_WRITE_TOOLS
            or call.name in ReadBeforeMutateGuard.MUTATION_TOOLS
            or (
                call.name == "file_tools"
                and str(call_args.get("action") or "").lower()
                in ("write", "edit", "patch", "replace", "delete", "append", "mkdir", "move", "rename")
            )
        )
        res_obj: object = None
        if outcome.content:
            try:
                res_obj = json.loads(outcome.content)
            except ValueError, TypeError:
                res_obj = None

        obs_mutated = record_observed_state_side_effect(
            getattr(self, "fs_observation_gate", None),
            call.name,
            call_args,
            res_obj,
            outcome.is_error,
            session_id=getattr(turn_state, "session_id", None),
        )
        if obs_mutated or is_mutating_file_tool:
            mutated_paths = list(obs_mutated)
            for p_extra in self._extract_target_paths(call.name, call.arguments):
                if p_extra not in mutated_paths:
                    mutated_paths.append(p_extra)
            for mp in mutated_paths:
                if mp not in turn_state.stop_gate_context.mutated_files:
                    turn_state.stop_gate_context.mutated_files.append(mp)
            if mutated_paths:
                turn_state.stop_gate_context.has_unverified_file_edits = True

        if is_substantive_verification_command(call.name, call_args):
            rc_ok = not isinstance(res_obj, dict) or (
                res_obj.get("returncode", 0) == 0
                and res_obj.get("exit_code", 0) == 0
                and res_obj.get("passed", True) is not False
                and str(res_obj.get("status") or "").lower() not in ("failed", "error", "blocked")
            )
            if rc_ok:
                turn_state.stop_gate_context.verification_commands_run.append(call.name)
                turn_state.stop_gate_context.has_unverified_file_edits = False

        if call.name in ("propose_action", "propose_trade") or (
            call.name == "submit_asset_analysis"
            and (
                str(call_args.get("decision") or "").lower() in ("buy", "sell", "long", "short")
                or (
                    isinstance(res_obj, dict)
                    and str(res_obj.get("decision") or "").lower() in ("buy", "sell", "long", "short")
                )
            )
        ):
            turn_state.stop_gate_context.proposed_actions.append(call_args)
            turn_state.stop_gate_context.has_unregistered_trade_proposals = False

        seen_signatures.add(sig)
        signature_counts[sig] = call_count
        if 2 <= call_count < repeat_suppress_threshold:
            return ToolCallOutcome(
                call_id=outcome.call_id,
                name=outcome.name,
                content=(
                    f"{outcome.content}\n[ADVISORY REMINDER: Tool '{call.name}' was already called with identical "
                    "parameters. Synthesize prior results before retrying.]"
                ),
                is_error=outcome.is_error,
                error_code=outcome.error_code,
            )
        return outcome

    async def _execute_planned_tool_call(
        self,
        call: PlannedToolCall,
        recovery: ToolCallRecovery,
        session: Optional[AsyncSession],
        turns: int,
        effective_max_turns: int,
        effective_approval_cb: Optional[Callable[[str, str, Dict[str, Any]], Any]],
        effective_require_approval: Optional[bool],
        raw_sess_id: str,
        called_tools: Set[str],
        prefetch_tools: Set[str],
        unpersisted_validation_failures: Set[str],
        merged_guard_ctx: Dict[str, Any],
        seen_signatures: Set[str],
        signature_counts: Dict[str, int],
        repeat_suppress_threshold: int,
        turn_state: Any,
        interrupted_tools: List[Dict[str, Any]],
        dynamic_tool_schemas: Optional[Dict[str, Dict[str, Any]]] = None,
        assistant_text: str = "",
        target_symbol: Optional[str] = None,
        loop_executor: Optional[Any] = None,
    ) -> ToolCallOutcome:
        """Validate, safety-check, execute, and record outcomes for a single PlannedToolCall."""
        if isinstance(call.arguments, dict) and "__parse_error__" in call.arguments:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            if self._is_mandatory_stage_tool(call.name, str(merged_guard_ctx.get("stage_name", "general"))):
                unpersisted_validation_failures.add(call.name)
            else:
                self.guardrail_controller.record_denial()
            return ToolCallOutcome(
                call_id=call.call_id,
                name=call.name,
                content=json.dumps(
                    {
                        "status": "invalid_tool_arguments",
                        "error": f"Malformed JSON arguments for '{call.name}': {call.arguments.get('__parse_error__')}",
                    }
                ),
                is_error=True,
                error_code="INVALID_TOOL_ARGS",
            )

        args_dict = call.arguments if isinstance(call.arguments, dict) else {}
        safety_block = await self._check_safety_fortress(
            call_id=call.call_id,
            tool_name=call.name,
            arguments=args_dict,
            effective_approval_cb=effective_approval_cb,
            effective_require_approval=effective_require_approval,
            session_id=raw_sess_id,
            guard_context=merged_guard_ctx,
        )
        if safety_block is not None:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            self.guardrail_controller.record_denial()
            return safety_block

        sig = self.compute_tool_signature(call.name, call.arguments)
        call_count = signature_counts.get(sig, 0) + 1
        effective_repeat_threshold = (
            max(repeat_suppress_threshold, 4) if call.name in TERMINAL_ACTION_TOOLS else repeat_suppress_threshold
        )
        if call_count >= effective_repeat_threshold and sig in seen_signatures:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            return ToolCallOutcome(
                call_id=call.call_id,
                name=call.name,
                content=json.dumps(
                    {
                        "status": "already_executed",
                        "notice": (
                            f"Tool '{call.name}' with identical parameters was already executed in this session (anti-oscillation)."
                        ),
                    }
                ),
                is_error=False,
            )

        rationale_txt = str(args_dict.get("rationale") or args_dict.get("ssvp_rationale") or "").lower()
        has_ssvp_rationale = any(
            kw in rationale_txt for kw in ("cds", "ssvp", "contradiction", "insufficient evidence")
        )
        if (
            turns == 1
            and call.name == "submit_asset_analysis"
            and str(args_dict.get("decision", "")).lower() == "wait"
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

        guard_verdict = self.guardrail_controller.validate_tool_call(call.name, args_dict, context=merged_guard_ctx)
        if not guard_verdict.allowed:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            if guard_verdict.guard_name == "AntiOscillationGuard":
                return ToolCallOutcome(
                    call_id=call.call_id,
                    name=call.name,
                    content=json.dumps(
                        {
                            "status": "already_executed",
                            "guard": guard_verdict.guard_name,
                            "notice": guard_verdict.reason,
                        }
                    ),
                    is_error=False,
                )
            if guard_verdict.action in ("reject", "nudge"):
                if self._is_mandatory_stage_tool(call.name, str(merged_guard_ctx.get("stage_name", "general"))):
                    unpersisted_validation_failures.add(call.name)
                else:
                    self.guardrail_controller.record_denial()
            return ToolCallOutcome(
                call_id=call.call_id,
                name=call.name,
                content=json.dumps(
                    {
                        "status": f"guardrail_{guard_verdict.action}",
                        "guard": guard_verdict.guard_name,
                        "error": guard_verdict.reason,
                        "suggested_fix": guard_verdict.suggested_fix,
                    }
                ),
                is_error=guard_verdict.action in ("reject", "nudge"),
                error_code="GUARDRAIL_BLOCKED",
            )

        if hasattr(self.compactor, "check_tool_family_quota"):
            try:
                allowed_q, quota_warn = self.compactor.check_tool_family_quota(call.name, list(called_tools))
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

        schema: Any = None
        active_exec = loop_executor if loop_executor is not None else self.tool_executor
        if active_exec is not None and hasattr(active_exec, "get_tool_schema"):
            schema = active_exec.get_tool_schema(call.name)
            if inspect.isawaitable(schema):
                schema = await schema
        if not isinstance(schema, dict) and dynamic_tool_schemas:
            schema = dynamic_tool_schemas.get(call.name)
        if isinstance(schema, dict):
            raw_inner = schema.get("input_schema")
            if not isinstance(raw_inner, dict):
                fn_block = schema.get("function")
                raw_inner = fn_block.get("parameters") if isinstance(fn_block, dict) else None
            if not isinstance(raw_inner, dict):
                params_block = schema.get("parameters")
                raw_inner = params_block if isinstance(params_block, dict) else None
            input_schema: Dict[str, Any] = raw_inner if isinstance(raw_inner, dict) else schema
            coerce_tool_arguments(args_dict, input_schema, default_symbol=target_symbol)
            schema_err: Optional[str] = None
            try:
                import jsonschema

                jsonschema.validate(instance=args_dict, schema=input_schema)
            except ImportError:
                req = input_schema.get("required") or []
                if isinstance(req, (list, tuple)):
                    missing_fields = [k for k in req if k not in args_dict]
                    if missing_fields:
                        schema_err = f"Missing required fields: {missing_fields}"
            except Exception as ve:
                schema_err = str(getattr(ve, "message", ve))

            if schema_err:
                healed = deep_repair_tool_arguments(
                    call.name,
                    args_dict,
                    input_schema,
                    schema_err,
                    assistant_text=assistant_text,
                    default_symbol=target_symbol,
                )
                if healed:
                    schema_err = None

            if schema_err:
                diag = TurnFailureDiagnosticBuilder.from_schema_validation_error(
                    turn_number=turns,
                    tool_name=call.name,
                    tool_input=args_dict,
                    error_msg=schema_err,
                    schema=input_schema,
                )
                recovery.mark_dispatched(call.call_id)
                recovery.mark_completed(call.call_id)
                if self._is_mandatory_stage_tool(call.name, str(merged_guard_ctx.get("stage_name", "general"))):
                    unpersisted_validation_failures.add(call.name)
                else:
                    self.guardrail_controller.record_denial()
                return ToolCallOutcome(
                    call_id=call.call_id,
                    name=call.name,
                    content=json.dumps(
                        {
                            "status": "schema_validation_error",
                            "error": f"Invalid arguments for '{call.name}': {schema_err}",
                            "expected_schema": diag.expected_schema_summary,
                            "diagnostic_directive": diag.format_directive(),
                        }
                    ),
                    is_error=True,
                    error_code="SCHEMA_VALIDATION_ERROR",
                )

        stage_ctx = str(merged_guard_ctx.get("stage_name", "general"))
        obs_block = check_observed_state_write(
            getattr(self, "fs_observation_gate", None),
            call.name,
            args_dict,
            stage_name=stage_ctx,
            session_id=raw_sess_id,
        )
        if obs_block is not None:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            self.guardrail_controller.record_denial()
            return ToolCallOutcome(
                call_id=call.call_id,
                name=call.name,
                content=json.dumps(obs_block),
                is_error=True,
                error_code=str(obs_block.get("code") or "FS_UNREAD"),
            )

        journal = getattr(self, "journal", None)
        recon_block = check_broker_reconciliation_lock(journal, call.name, raw_sess_id, stage_name=stage_ctx)
        if recon_block is not None:
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            self.guardrail_controller.record_denial()
            return ToolCallOutcome(
                call_id=call.call_id,
                name=call.name,
                content=json.dumps(recon_block),
                is_error=True,
                error_code="BROKER_RECONCILIATION_REQUIRED",
            )

        if journal is not None:
            journal.record_tool_dispatched(turn_state.turn_id, raw_sess_id, call.call_id, call.name, args_dict)

        hook_block = await emit_pre_tool_call_hook(call.name, args_dict, stage_name=stage_ctx)
        if hook_block is not None:
            if journal is not None:
                journal.record_tool_completed(
                    turn_state.turn_id, raw_sess_id, call.call_id, call.name, True, hook_block
                )
            recovery.mark_dispatched(call.call_id)
            recovery.mark_completed(call.call_id)
            self.guardrail_controller.record_denial()
            return ToolCallOutcome(
                call_id=call.call_id,
                name=call.name,
                content=json.dumps(hook_block),
                is_error=True,
                error_code="PRE_TOOL_CALL_ABORT",
            )

        recovery.mark_dispatched(call.call_id)
        outcome = await self._execute_tool_with_financial_shield(
            call_id=call.call_id,
            tool_name=call.name,
            arguments=args_dict,
            session=session,
            interrupted_tracker=interrupted_tools,
            loop_executor=loop_executor,
        )
        if journal is not None:
            parsed_out: Any = outcome.content
            if outcome.content:
                try:
                    parsed_out = json.loads(outcome.content)
                except ValueError, TypeError:
                    parsed_out = outcome.content
            journal.record_tool_completed(
                turn_state.turn_id,
                raw_sess_id,
                call.call_id,
                call.name,
                outcome.is_error,
                parsed_out,
            )
        if not outcome.is_error:
            outcome = self._record_tool_success_side_effects(
                outcome=outcome,
                call=call,
                turn_state=turn_state,
                seen_signatures=seen_signatures,
                signature_counts=signature_counts,
                sig=sig,
                call_count=call_count,
                repeat_suppress_threshold=effective_repeat_threshold,
            )
        else:
            if self._is_mandatory_stage_tool(call.name, stage_ctx):
                unpersisted_validation_failures.add(call.name)
            else:
                self.guardrail_controller.record_denial()
        recovery.mark_completed(call.call_id)

        if outcome.presentation_card is None:
            try:
                from monika.application.analysis.tools.tool_presentation import (
                    build_presentation_card,
                    wrap_presentation_card,
                )

                card = build_presentation_card(call.name, args_dict, outcome.content)
                if card is not None:
                    outcome = ToolCallOutcome(
                        call_id=outcome.call_id,
                        name=outcome.name,
                        content=outcome.content,
                        is_error=outcome.is_error,
                        error_code=outcome.error_code,
                        additional_contexts=outcome.additional_contexts,
                        media_blocks=outcome.media_blocks,
                        presentation_card=wrap_presentation_card(card),
                    )
            except Exception:
                pass

        return outcome

    def _maybe_extend_elastic_turns(
        self,
        *,
        is_stalled: bool,
        base_max_turns: int,
        turns: int,
        effective_max_turns: int,
        elastic_max_turns_ceiling: int,
        max_total_steps: int,
        unpersisted_validation_failures: Set[str],
        has_unverified_edits: bool = False,
    ) -> Tuple[int, int]:
        """Extend turn horizon by +2 when making non-stalled progress near the turn boundary."""
        if (
            is_stalled
            or base_max_turns < 4
            or turns < effective_max_turns - 1
            or effective_max_turns >= elastic_max_turns_ceiling
        ):
            return effective_max_turns, max_total_steps
        has_pending_todos = bool(
            self.todo_state and self.todo_state.has_items() and not self.todo_state.audit_completion()[0]
        )
        if unpersisted_validation_failures or has_unverified_edits or has_pending_todos:
            new_turns = min(effective_max_turns + 2, elastic_max_turns_ceiling)
            return new_turns, max(max_total_steps, new_turns * 3)
        return effective_max_turns, max_total_steps

    @staticmethod
    def _is_cancel_requested(cancel_event: Optional[Any]) -> bool:
        """Return True if an optional threading.Event / asyncio.Event cancellation token is set."""
        if cancel_event is None:
            return False
        is_set_fn = getattr(cancel_event, "is_set", None)
        return bool(callable(is_set_fn) and is_set_fn())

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
        guard_context: Optional[Dict[str, Any]] = None,
        approval_callback: Optional[Callable[[str, str, Dict[str, Any]], Any]] = None,
        require_approval: Optional[bool] = None,
        response_schema: Optional[Dict[str, Any]] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        tool_choice: Optional[Any] = None,
        on_text_delta: Optional[Callable[[str], Any]] = None,
        cancel_event: Optional[Any] = None,
    ) -> AgentExecutionResult:
        """
        Execute the unified ReAct loop with decoupled Macro Turns and Micro Steps (EGM approved).
        """
        effective_max_turns = max_turns or self.max_tool_turns
        base_max_turns = effective_max_turns
        elastic_max_turns_ceiling = min(base_max_turns + 8, 60)
        effective_max_steps = max_steps_per_turn or self.max_steps_per_turn
        max_total_steps = max(effective_max_steps * 3, effective_max_turns * 3, 60)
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
        effective_approval_cb = approval_callback if approval_callback is not None else self.approval_callback
        effective_require_approval = require_approval if require_approval is not None else self.require_approval

        start_time = time.monotonic()
        deadline = start_time + effective_timeout

        active_surface = surface or SessionSurface()
        self._active_surface = active_surface
        self._fallback_used = False
        self._next_turn_tool_choice = tool_choice
        self._active_response_schema = response_schema
        self._active_temperature = temperature
        self._active_max_tokens = max_tokens
        self._active_on_text_delta = on_text_delta
        self._active_streamed_deltas = False
        streamed_already = False
        is_fresh_surface = not active_surface.nodes
        interrupted_tools: List[Dict[str, Any]] = []

        raw_sess_id = (
            active_surface.session_id
            or (
                str(getattr(session, "session_id", ""))
                if session is not None and getattr(session, "session_id", None)
                else ""
            )
            or cycle_id
            or f"loop_{id(active_surface)}"
        )
        tool_session_token = bind_tool_session_id(raw_sess_id)

        # Scoping Discipline: append system/message and initial messages strictly at session start
        if not active_surface.nodes:
            self._seed_surface_initial_events(active_surface, system_prompt, messages)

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
        phase2_schema_synthesized = False
        loop_completed_cleanly = False
        termination_reason = "completed"
        called_tools: Set[str] = set()
        seen_signatures: Set[str] = set()
        signature_counts: Dict[str, int] = {}
        repeat_suppress_threshold = int((self.settings or {}).get("repeat_tool_suppress_threshold", 2))
        active_tools: List[Dict[str, Any]] = list(tools or [])
        self._active_tools_ref = active_tools
        dedup_refunds_used = 0
        prefetch_tools: Set[str] = set(getattr(self, "_active_prefetch_tools", set()) or set())
        if not prefetch_tools and self.tool_executor is not None:
            exec_prefetch = getattr(self.tool_executor, "prefetch_satisfied_tools", None)
            if exec_prefetch:
                prefetch_tools.update(exec_prefetch)
        unpersisted_validation_failures: Set[str] = set()
        stall_reminders_sent = 0
        empty_attempts = 0
        emergency_recovery_turns_used = 0
        caller_temperature = temperature
        empty_recovery_temp_override: Optional[float] = None
        empty_recovery_prune_tools: bool = False
        repetition_strikes = 0
        escalation_steps = 0
        dynamic_tool_schemas: Dict[str, Dict[str, Any]] = {}
        dynamic_promoted_lru: deque[str] = deque()
        touched_thinking_snapshots: Dict[int, Tuple[Any, Dict[str, Any]]] = {}
        base_thinking_level = self._get_client_str_attr(self.llm_client, "thinking_level", default="none").lower()
        max_tool_result_chars = int((self.settings or {}).get("max_tool_result_chars", 8000))

        merged_guard_ctx: Dict[str, Any] = dict(self.guard_context)
        if guard_context:
            merged_guard_ctx.update(guard_context)
        merged_guard_ctx.setdefault("stage_name", stage_name)
        merged_guard_ctx.setdefault("task_role", self.task_role or stage_name)
        merged_guard_ctx.setdefault("domain_profile", self.domain_profile)
        raw_target_symbol = merged_guard_ctx.get("symbol") or getattr(self.tool_executor, "symbol", None)
        target_symbol_ctx = (
            str(raw_target_symbol)
            if isinstance(raw_target_symbol, str) and raw_target_symbol and not raw_target_symbol.startswith("<")
            else None
        )
        active_tool_name_set = {
            str(t.get("name") or (t.get("function") or {}).get("name") or "")
            for t in active_tools
            if isinstance(t, dict)
        }
        has_read_tools = any(
            (
                t_name in DATA_READ_TOOLS
                or t_name.startswith(("get_", "read_", "query_", "fetch_", "search_"))
                or t_name == "load_tool_category"
            )
            and t_name not in TERMINAL_ACTION_TOOLS
            for t_name in active_tool_name_set
        )
        merged_guard_ctx.setdefault("has_read_tools_available", has_read_tools)
        if prefetch_tools:
            merged_guard_ctx["prefetch_satisfied_tools"] = set(prefetch_tools)

        loop_executor = self.tool_executor
        if loop_executor is None and session is not None:
            from monika.application.analysis.tools.tool_executor import ToolExecutor

            model_hint = self._get_client_str_attr(self.llm_client, "model_name", "model", default="") or None
            loop_executor = ToolExecutor(
                session,
                self.settings,
                model_name=model_hint,
                prefetch_satisfied_tools=set(prefetch_tools) if prefetch_tools else None,
                symbol=target_symbol_ctx,
            )
            if getattr(self, "verification_ledger", None) is not None:
                loop_executor.verification_ledger = self.verification_ledger

        from monika.core.analytics.pricing import is_free_tier

        entry_model_id = self._get_client_str_attr(self.llm_client, "model_name", "model", default="")
        entry_prov_name = self._get_client_str_attr(self.llm_client, "provider_name", "provider", default="")
        has_free_pool = bool(getattr(self.llm_client, "free_api_keys", None))
        is_currently_free_tier = (
            is_free_tier(
                entry_model_id,
                provider=entry_prov_name,
                is_direct_free_tier=(True if has_free_pool else None),
            )
            if (entry_model_id or has_free_pool)
            else False
        )

        from monika.application.agent.turn_phase_machine import TurnState

        if is_fresh_surface:
            if hasattr(self.stall_guard, "reset"):
                self.stall_guard.reset()
            self.empty_response_guard.reset()
        last_user_text = ""
        if messages:
            last_user_text = str(messages[-1].get("content", "") or "")
        turn_state = TurnState(
            turn_id="turn_0",
            session_id=raw_sess_id,
            user_prompt=last_user_text,
        )

        if self.domain_profile in ("coding", "cua", "general", "chat") or any(
            kw in stage_name.lower() for kw in ("code", "coding", "cua", "general", "chat", "fix", "patch", "build")
        ):
            try:
                await self.physical_deliverable_gate.capture_git_snapshot_async()
            except Exception as snap_err:
                logger.debug(f"[UnifiedAgentLoop] Async git snapshot capture skipped: {snap_err}")

        if state is not None and hasattr(state, "mark_running"):
            state.mark_running()

        liveness_watchdog = TurnLivenessWatchdog(
            turn_id=raw_sess_id,
            timeout_seconds=effective_timeout,
            stall_timeout_seconds=float((self.settings or {}).get("turn_stall_timeout_seconds", 60.0)),
            check_interval_seconds=float((self.settings or {}).get("turn_liveness_check_interval", 5.0)),
            cancel_event=cancel_event if isinstance(cancel_event, asyncio.Event) else None,
            abort_on_hang=False,
        )
        liveness_watchdog.start()

        try:
            while turns < effective_max_turns and total_steps < max_total_steps:
                liveness_watchdog.record_activity(f"turn_{turns}_step_{total_steps}")
                if self._is_cancel_requested(cancel_event):
                    termination_reason = "cancelled"
                    error_msg = "Execution cancelled by cancel_event."
                    break
                now = time.monotonic()
                if now >= deadline:
                    termination_reason = "timeout"
                    error_msg = f"Turn loop timed out after {effective_timeout:.1f}s at turn {turns}"
                    break

                # Financial & Freshness Governor checks (EGM Safeguard; 0/None disables ceiling; free tier bypasses USD cap)
                if (
                    effective_turn_cost_limit is not None
                    and not is_currently_free_tier
                    and turn_cost_usd >= effective_turn_cost_limit
                ):
                    termination_reason = "cost_governor"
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
                    termination_reason = "wall_clock_governor"
                    logger.warning(
                        f"[UnifiedAgentLoop] Turn {turns} hit freshness wall-clock limit "
                        f"({now - start_time:.1f}s >= {effective_wall_clock_limit:.1f}s). Halting micro-steps."
                    )
                    break

                turns += 1
                turn_state.turn_id = f"turn_{turns}"
                turn_start = time.monotonic()
                active_surface.append_event(
                    event_type="turn/start",
                    metadata={"turn": turns, "stage": stage_name},
                )

                # 1. In-Flight Steering Drainage with Emergency ESTOP check
                self._drain_steering_directives(active_surface, steering_queue)

                # Derive model-visible messages incrementally from surface
                current_messages = active_surface.derive_messages(include_system=False)

                self._apply_turn_thinking_budget(
                    turns=turns,
                    called_tools=called_tools,
                    base_thinking_level=base_thinking_level,
                    escalation_steps=escalation_steps,
                    touched_snapshots=touched_thinking_snapshots,
                )

                # Step execution with bounded in-step retry for transient failures
                self._active_temperature = (
                    empty_recovery_temp_override if empty_recovery_temp_override is not None else caller_temperature
                )
                turn_tools = (
                    self._prune_tools_for_recovery(active_tools, stage_name=stage_name)
                    if empty_recovery_prune_tools and active_tools
                    else active_tools
                )
                response, step_error, total_steps = await self._execute_llm_turn_with_retries(
                    active_surface=active_surface,
                    current_messages=current_messages,
                    active_tools=turn_tools,
                    system_prompt=system_prompt,
                    turns=turns,
                    total_steps=total_steps,
                    effective_timeout=effective_timeout,
                    stage_name=stage_name,
                    phase_latencies=phase_latencies,
                )

                if step_error is not None or response is None:
                    termination_reason = "step_error"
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
                    termination_reason = "malformed_response"
                    error_msg = str(val_err)
                    logger.error(f"[UnifiedAgentLoop] Malformed LLM response on turn {turns}: {val_err}")
                    break

                total_input_tokens += in_tok
                total_output_tokens += out_tok
                total_thinking_tokens += think_tok
                total_cached_tokens += cached_tok

                if (stop_reason or "").strip().lower() in ("error", "failed", "provider_error"):
                    termination_reason = "provider_error"
                    error_msg = extracted_text or f"Provider returned terminal error stop_reason={stop_reason!r}"
                    logger.error(
                        f"[UnifiedAgentLoop] Failing closed on provider error stop_reason={stop_reason!r}: {error_msg}"
                    )
                    break

                # Compute turn financial consumption via CanonicalUsage & Decimal pricing
                from monika.core.analytics.pricing import cost_decimal_from_canonical

                model_id = self._get_client_str_attr(self.llm_client, "model_name", "model", default="")
                step_prov = self._get_client_str_attr(self.llm_client, "provider_name", "provider", default="")
                resp_is_paid = getattr(response, "is_paid", None)
                if resp_is_paid is True:
                    is_currently_free_tier = False
                elif resp_is_paid is False:
                    is_currently_free_tier = is_free_tier(
                        model_id or entry_model_id,
                        provider=step_prov or entry_prov_name,
                        is_direct_free_tier=True,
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
                if not is_currently_free_tier:
                    turn_cost_dec += step_cost_dec
                    turn_cost_usd = float(turn_cost_dec)

                if not tool_calls and extracted_text:
                    mandatory_tool = self.get_mandatory_tool_for_stage(stage_name)
                    avail_pseudo_names = active_tool_name_set | set(dynamic_tool_schemas.keys())
                    pseudo_calls = extract_pseudo_tool_calls(
                        extracted_text,
                        available_tool_names=avail_pseudo_names or None,
                        mandatory_tool=mandatory_tool,
                    )
                    if pseudo_calls:
                        tool_calls = [
                            {
                                "id": str(pc.get("id") or f"call_pseudo_{idx}"),
                                "name": repair_tool_name(str(pc.get("name") or "")),
                                "input": pc.get("input", {}) if isinstance(pc.get("input"), dict) else {},
                            }
                            for idx, pc in enumerate(pseudo_calls)
                        ]

                prov_name = self._get_client_str_attr(self.llm_client, "provider_name", "provider", default="unknown")
                model_str = model_id or "unknown"
                if not tool_calls and extracted_text:
                    is_rep, rep_snippet = detect_text_repetition(extracted_text)
                    if is_rep:
                        repetition_strikes += 1
                        escalation_steps += 1
                        logger.warning(
                            f"[UnifiedAgentLoop] Degenerate repetition detected on turn {turns} "
                            f"(strike {repetition_strikes}, snippet={rep_snippet!r})."
                        )
                        active_surface.append_event(
                            event_type="assistant/message",
                            message={
                                "role": "assistant",
                                "content": "[Repetitive narrative truncated by RepetitionGuard.]",
                            },
                            surface_op="append",
                        )
                        if repetition_strikes >= 2:
                            self._try_fallback_swap(
                                stage_name,
                                RuntimeError(f"Repetition loop: {rep_snippet}"),
                                active_tools=active_tools,
                            )
                        if repetition_strikes >= 3 or turns >= effective_max_turns:
                            termination_reason = "repetition_guard"
                            error_msg = f"RepetitionGuard halted repeated generation loop ({rep_snippet})"
                            break
                        active_surface.append_event(
                            event_type="user/message",
                            message={
                                "role": "user",
                                "content": (
                                    "<system-reminder type='repetition-guard'>"
                                    "Degenerate repetition loop detected and pruned. Stop repeating text. "
                                    "Use your existing observations and either call a required tool or return a concise final answer now."
                                    "</system-reminder>"
                                ),
                            },
                            surface_op="append",
                        )
                        active_surface.append_event(
                            event_type="turn/end",
                            metadata={"turn": turns, "steps": total_steps, "status": "repetition_recovery"},
                        )
                        continue

                if not tool_calls and self.empty_response_guard.is_empty_response(extracted_text, out_tok):
                    self.empty_response_guard.record_empty_response(prov_name, model_str, stop_reason or "empty")
                    empty_attempts += 1
                    escalation_steps += 1
                    eligible, retry_reason = self.empty_response_guard.evaluate_retry_eligibility(
                        provider=prov_name,
                        model=model_str,
                        finish_reason=stop_reason or "empty",
                        current_attempt=empty_attempts - 1,
                        estimated_input_cost_usd=float(step_cost_dec),
                    )
                    ladder_action = self.empty_response_guard.get_recovery_ladder_action(
                        provider=prov_name,
                        model=model_str,
                        attempt=empty_attempts,
                        raw_response=extracted_text,
                        task_role=self.task_role or stage_name,
                    )
                    if not eligible or ladder_action.step >= 6:
                        self._try_fallback_swap(stage_name, RuntimeError(retry_reason), active_tools=active_tools)
                    if turns < effective_max_turns:
                        if ladder_action.temperature_override is not None:
                            empty_recovery_temp_override = float(ladder_action.temperature_override)
                        if ladder_action.prune_tools:
                            empty_recovery_prune_tools = True
                        logger.warning(
                            f"[UnifiedAgentLoop] Empty response recovery step {ladder_action.step} "
                            f"({ladder_action.action_type}) on turn {turns}: {retry_reason}"
                        )
                        active_surface.append_event(
                            event_type="user/message",
                            message={
                                "role": "user",
                                "content": f"<system-reminder type='empty-recovery'>{ladder_action.instruction}</system-reminder>",
                            },
                            surface_op="append",
                        )
                        active_surface.append_event(
                            event_type="turn/end",
                            metadata={"turn": turns, "steps": total_steps, "status": "empty_recovery"},
                        )
                        continue
                elif extracted_text or tool_calls:
                    self.empty_response_guard.record_successful_response(prov_name, model_str)
                    empty_recovery_temp_override = None
                    empty_recovery_prune_tools = False
                    self._active_temperature = caller_temperature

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
                    serialized_tcs: List[Dict[str, Any]] = []
                    for tc in tool_calls:
                        tc_entry: Dict[str, Any] = {
                            "id": tc["id"],
                            "type": "function",
                            "function": {"name": tc["name"], "arguments": json.dumps(tc["input"])},
                        }
                        if isinstance(tc.get("thoughtSignature"), str) and tc["thoughtSignature"]:
                            tc_entry["thoughtSignature"] = tc["thoughtSignature"]
                        serialized_tcs.append(tc_entry)
                    assistant_msg["tool_calls"] = serialized_tcs
                active_surface.append_event(
                    event_type="assistant/message",
                    message=assistant_msg,
                    surface_op="append",
                )

                # If no tool calls emitted, synthesize Phase-2 schema output if bound, then audit completion
                if not tool_calls:
                    if self._active_response_schema is not None and active_tools and not phase2_schema_synthesized:
                        schema_err = self._validate_json_against_schema(
                            extracted_text or "", self._active_response_schema
                        )
                        if schema_err is not None:
                            phase2_schema_synthesized = True
                            gen_content_fn = self._get_real_client_method(self.llm_client, "generate_content")
                            if gen_content_fn is not None:
                                sys_prompt_for_llm = (
                                    self._surface_node_0 if self._surface_node_0 is not None else system_prompt
                                )
                                synth_msgs = active_surface.derive_messages(include_system=False) + [
                                    {
                                        "role": "user",
                                        "content": (
                                            "Synthesize all verified tool observations above strictly as valid JSON "
                                            "matching the required response schema."
                                        ),
                                    }
                                ]
                                async with asyncio.timeout(effective_timeout):
                                    synth_resp = await self._invoke_generate_content(
                                        gen_content_fn,
                                        synth_msgs,
                                        sys_prompt_for_llm,
                                        self._active_response_schema,
                                    )
                                _, synth_text, _, s_in, s_out, s_think, s_cache = self._normalize_llm_response(
                                    synth_resp
                                )
                                total_input_tokens += s_in
                                total_output_tokens += s_out
                                total_thinking_tokens += s_think
                                total_cached_tokens += s_cache
                                if synth_text:
                                    extracted_text = synth_text
                                    final_text = synth_text
                                    active_surface.append_event(
                                        event_type="assistant/message",
                                        message={"role": "assistant", "content": synth_text},
                                        surface_op="append",
                                    )
                            elif turns < effective_max_turns:
                                active_surface.append_event(
                                    event_type="user/message",
                                    message={
                                        "role": "user",
                                        "content": (
                                            f"Schema validation failed ({schema_err}). "
                                            "Return ONLY valid JSON conforming strictly to the required response schema."
                                        ),
                                    },
                                    surface_op="append",
                                )
                                active_surface.append_event(
                                    event_type="turn/end",
                                    metadata={"turn": turns, "steps": total_steps, "status": "schema_repair"},
                                )
                                continue

                    (
                        action,
                        final_text,
                        audit_err,
                        effective_max_turns,
                        slop_retry_done,
                        emergency_recovery_turns_used,
                    ) = await self._handle_no_tool_calls_turn(
                        active_surface=active_surface,
                        active_tools=active_tools,
                        stage_name=stage_name,
                        enforce_mandatory_when_unequipped=enforce_mandatory_when_unequipped,
                        extracted_text=extracted_text or "",
                        final_text=final_text,
                        turns=turns,
                        total_steps=total_steps,
                        effective_max_turns=effective_max_turns,
                        called_tools=called_tools,
                        unpersisted_validation_failures=unpersisted_validation_failures,
                        turn_state=turn_state,
                        tool_calls_made=tool_calls_made,
                        slop_retry_done=slop_retry_done,
                        emergency_recovery_turns_used=emergency_recovery_turns_used,
                    )
                    if audit_err is not None:
                        error_msg = audit_err
                        termination_reason = "stop_gate_failed"
                    if action == "continue":
                        continue
                    if audit_err is None:
                        loop_completed_cleanly = True
                        termination_reason = "completed"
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

                if self._is_cancel_requested(cancel_event):
                    termination_reason = "cancelled"
                    error_msg = "Execution cancelled by cancel_event."
                    for synth in recovery.synthesize_missing_results(aborted=True):
                        active_surface.append_event(
                            event_type="tool/result",
                            message={"role": "tool", "tool_call_id": synth.call_id, "content": synth.content},
                            surface_op="append",
                        )
                    break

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
                        if self._is_cancel_requested(cancel_event):
                            return ToolCallOutcome(
                                call_id=call.call_id,
                                name=call.name,
                                content=json.dumps({"status": "cancelled", "error": "Execution cancelled."}),
                                is_error=True,
                                error_code="CANCELLED",
                            )
                        return await self._execute_planned_tool_call(
                            call=call,
                            recovery=recovery,
                            session=session,
                            turns=turns,
                            effective_max_turns=effective_max_turns,
                            effective_approval_cb=effective_approval_cb,
                            effective_require_approval=effective_require_approval,
                            raw_sess_id=raw_sess_id,
                            called_tools=called_tools,
                            prefetch_tools=prefetch_tools,
                            unpersisted_validation_failures=unpersisted_validation_failures,
                            merged_guard_ctx=merged_guard_ctx,
                            seen_signatures=seen_signatures,
                            signature_counts=signature_counts,
                            repeat_suppress_threshold=repeat_suppress_threshold,
                            turn_state=turn_state,
                            interrupted_tools=interrupted_tools,
                            dynamic_tool_schemas=dynamic_tool_schemas,
                            assistant_text=extracted_text or "",
                            target_symbol=target_symbol_ctx,
                            loop_executor=loop_executor,
                        )

                    outcomes = await scheduler.execute_batch(
                        calls=planned_calls,
                        execute_fn=_execute_single_call,
                    )

                    call_args_by_id = {c.call_id: c.arguments for c in raw_planned}
                    mandatory_tool = self.get_mandatory_tool_for_stage(stage_name)
                    tool_calls_made, escalation_steps = self._process_and_append_tool_outcomes(
                        outcomes=outcomes,
                        active_surface=active_surface,
                        active_tools=active_tools,
                        active_tool_name_set=active_tool_name_set,
                        dynamic_tool_schemas=dynamic_tool_schemas,
                        dynamic_promoted_lru=dynamic_promoted_lru,
                        called_tools=called_tools,
                        unpersisted_validation_failures=unpersisted_validation_failures,
                        mandatory_tool=mandatory_tool,
                        turns=turns,
                        call_args_by_id=call_args_by_id,
                        max_tool_result_chars=max_tool_result_chars,
                        tool_calls_made=tool_calls_made,
                        escalation_steps=escalation_steps,
                    )

                    is_stalled, should_abort, stall_reason = self.stall_guard.check_stall()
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

                    effective_max_turns, max_total_steps = self._maybe_extend_elastic_turns(
                        is_stalled=is_stalled,
                        base_max_turns=base_max_turns,
                        turns=turns,
                        effective_max_turns=effective_max_turns,
                        elastic_max_turns_ceiling=elastic_max_turns_ceiling,
                        max_total_steps=max_total_steps,
                        unpersisted_validation_failures=unpersisted_validation_failures,
                        has_unverified_edits=bool(turn_state.stop_gate_context.has_unverified_file_edits),
                    )

                    if dedup_refunds_used < 2 and any(
                        o.name in prefetch_tools or "already satisfied in prefetch bundle" in (o.content or "")
                        for o in outcomes
                    ):
                        turns = max(0, turns - 1)
                        dedup_refunds_used += 1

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
                        if self._follow_up_queue:
                            if turns >= effective_max_turns:
                                effective_max_turns += 1
                            self._append_follow_up_event(active_surface, turns, total_steps)
                            continue
                        if self.todo_state and self.todo_state.has_items():
                            all_done, todo_audit_msg = self.todo_state.audit_completion()
                            if not all_done and turns < effective_max_turns:
                                active_surface.append_event(
                                    event_type="user/message",
                                    message={
                                        "role": "user",
                                        "content": (
                                            f"[CRITICAL TODO AUDIT]: You have unfinished items in your TODO list:\n"
                                            f"{todo_audit_msg}\nPlease complete or resolve them before finalizing."
                                        ),
                                    },
                                    surface_op="append",
                                )
                                active_surface.append_event(
                                    event_type="turn/end",
                                    metadata={"turn": turns, "steps": total_steps, "status": "todo_audit"},
                                )
                                continue
                        should_retry, final_text, slop_retry_done = self._evaluate_anti_slop_retry(
                            active_surface=active_surface,
                            final_text=final_text,
                            stage_name=stage_name,
                            turns=turns,
                            total_steps=total_steps,
                            effective_max_turns=effective_max_turns,
                            slop_retry_done=slop_retry_done,
                            min_chars=160,
                        )
                        if should_retry:
                            continue
                        logger.info(
                            f"[UnifiedAgentLoop] Mandatory tool '{mandatory_tool}' persisted on turn {turns}; concluding cleanly."
                        )
                        active_surface.append_event(
                            event_type="turn/end",
                            metadata={"turn": turns, "steps": total_steps, "status": "completed"},
                        )
                        loop_completed_cleanly = True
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

            if total_steps >= max_total_steps:
                if termination_reason == "completed":
                    termination_reason = "max_total_steps"
                active_surface.append_event(
                    event_type="turn/end",
                    metadata={"turn": turns, "steps": total_steps, "status": "max_steps"},
                )
            elif turns >= effective_max_turns and not loop_completed_cleanly:
                if termination_reason == "completed":
                    termination_reason = "max_turns"
                active_surface.append_event(
                    event_type="turn/end",
                    metadata={"turn": turns, "steps": total_steps, "status": "max_turns"},
                )

            if not loop_completed_cleanly and error_msg is None:
                if self.domain_profile == "trading":
                    mandatory_final = self.get_mandatory_tool_for_stage(stage_name)
                    if mandatory_final and mandatory_final not in called_tools:
                        termination_reason = "mandatory_tool_missing"
                        error_msg = (
                            f"Mandatory submission tool '{mandatory_final}' was never called before max turns "
                            f"({effective_max_turns})."
                        )
                if error_msg is None and turn_state.stop_gate_context.has_unverified_file_edits:
                    if termination_reason == "completed":
                        termination_reason = "unverified_file_edits"
                    error_msg = (
                        f"Task reached turn/step limit ({turns}/{effective_max_turns}) with unverified file edits "
                        "pending verification."
                    )
                if (
                    error_msg is None
                    and self.todo_state is not None
                    and self.todo_state.has_items()
                    and not self.todo_state.audit_completion()[0]
                ):
                    if termination_reason == "completed":
                        termination_reason = "unfinished_todos"
                    error_msg = (
                        f"Task reached turn/step limit ({turns}/{effective_max_turns}) with unfinished TODO items."
                    )
                if error_msg is None and (turns >= effective_max_turns or total_steps >= max_total_steps):
                    if termination_reason == "completed":
                        termination_reason = "max_total_steps" if total_steps >= max_total_steps else "max_turns"
                    error_msg = (
                        f"Agent loop exhausted max turns/steps ({turns}/{effective_max_turns}, "
                        f"steps={total_steps}/{max_total_steps}) without completing cleanly."
                    )

        except asyncio.CancelledError:
            logger.warning(f"[UnifiedAgentLoop] Turn loop cancelled on turn {turns}.")
            termination_reason = "cancelled"
            error_msg = "Execution cancelled."
            raise
        finally:
            liveness_watchdog.stop()
            streamed_already = bool(getattr(self, "_active_streamed_deltas", False))
            self._active_tools_ref = None
            self._active_response_schema = None
            self._active_temperature = None
            self._active_max_tokens = None
            self._active_on_text_delta = None
            self._active_streamed_deltas = False
            for cl_obj, snap in touched_thinking_snapshots.values():
                self._restore_client_thinking_state(cl_obj, snap)
            reset_tool_session_id(tool_session_token)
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

        save_usage_fn = self._get_real_client_method(self.llm_client, "_save_token_usage")
        if (total_input_tokens > 0 or total_output_tokens > 0) and save_usage_fn is not None:
            try:
                model_name_telemetry = self._get_client_str_attr(self.llm_client, "model_name", "model", default="")
                save_res = save_usage_fn(
                    model_name=model_name_telemetry,
                    task_name=stage_name,
                    input_tokens=total_input_tokens,
                    output_tokens=total_output_tokens,
                    session=session,
                    task_role=self.task_role or stage_name,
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

        streamed_already = streamed_already or bool(getattr(self, "_active_streamed_deltas", False))
        self._active_on_text_delta = None
        self._active_streamed_deltas = False

        if on_text_delta is not None and final_text and not streamed_already:
            try:
                delta_res = on_text_delta(final_text)
                if inspect.isawaitable(delta_res):
                    await delta_res
            except Exception as delta_err:
                logger.debug(f"[UnifiedAgentLoop] on_text_delta callback error (non-fatal): {delta_err}")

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
            proposed_actions=list(turn_state.stop_gate_context.proposed_actions),
            surface=active_surface,
            termination_reason=termination_reason,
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
        has_override_exec = "tool_executor" in kwargs and kwargs["tool_executor"] is not None
        prev_executor = self.tool_executor
        prev_prefetch = getattr(self, "_active_prefetch_tools", set())
        if has_override_exec:
            self.tool_executor = kwargs["tool_executor"]
        self._active_prefetch_tools = set(kwargs.get("prefetch_satisfied_tools") or set())
        try:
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
                guard_context=kwargs.get("guard_context"),
                approval_callback=kwargs.get("approval_callback"),
                require_approval=kwargs.get("require_approval"),
                response_schema=kwargs.get("response_schema"),
                temperature=kwargs.get("temperature"),
                max_tokens=kwargs.get("max_tokens"),
            )
        finally:
            self.tool_executor = prev_executor
            self._active_prefetch_tools = prev_prefetch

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
