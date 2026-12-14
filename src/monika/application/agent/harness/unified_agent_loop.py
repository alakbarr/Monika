# ==============================================================================
# Package: monika.application.agent.harness
# File: unified_agent_loop.py
# ==============================================================================

"""
Unified Multi-Turn ReAct Agent Loop (Next-Generation) Coordinator Facade.
Delegates execution cleanly across cohesive submodules:
- TurnRunner (`turn_runner.py`): macro-turn / micro-step lifecycle, retries, & stop audits.
- ToolDispatchCoordinator (`tool_dispatch_coordinator.py`): tool safety, shielding, batching, & outcomes.
- ContextBudgetManager (`context_budget_manager.py`): budgets, capacity adaptation, thinking, & fallbacks.
- StreamRelay (`stream_relay.py`): client transport, streaming delta relay, surface seeding, & telemetry.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
import logging
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from monika.application.agent.harness.context_budget_manager import (
    DEFAULT_MAX_PARALLEL_TOOL_CALLS,
    DEFAULT_MAX_STEPS_PER_TURN,
    DEFAULT_MAX_TURN_COST_USD,
    DEFAULT_MAX_TURN_WALL_CLOCK_SECONDS,
    DEFAULT_TURN_TIMEOUT_SECONDS,
    PROTECTED_DYNAMIC_EVICTION_TOOLS,
    ContextBudgetManager,
    _DOMAIN_BUDGET_FALLBACKS,
    calculate_turn_cost_usd,
    resolve_domain_turn_budgets,
)
from monika.application.agent.harness.fs_observation_policy import ObservedStateGate
from monika.application.agent.harness.path_policy import PathPolicy
from monika.application.agent.harness.physical_deliverable_gate import PhysicalDeliverableGate
from monika.application.agent.harness.response_normalizer import ResponseNormalizer
from monika.application.agent.harness.session_surface import SessionSurface
from monika.application.agent.harness.stream_relay import StreamRelay
from monika.application.agent.harness.tool_dispatch_coordinator import ToolDispatchCoordinator
from monika.application.agent.harness.tool_scheduler import PlannedToolCall, ToolCallOutcome
from monika.application.agent.harness.turn_runner import MAX_IN_STEP_RETRIES, TurnRunner
from monika.application.analysis.tools.tool_guardrails import ToolGuardrailController

logger = logging.getLogger("Monika.Application.Agent.UnifiedAgentLoop")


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
    tool_evidence: List[Dict[str, Any]] = field(default_factory=list)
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
            "tool_evidence": self.tool_evidence,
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
    Coordinates TurnRunner, ToolDispatchCoordinator, ContextBudgetManager, and StreamRelay.
    """

    _PROTECTED_DYNAMIC_EVICTION_TOOLS: frozenset[str] = PROTECTED_DYNAMIC_EVICTION_TOOLS

    def __init__(
        self,
        llm_client: Any,
        tool_executor: Optional[Any] = None,
        settings: Optional[Dict[str, Any]] = None,
        execution_service: Optional[Any] = None,
        order_reconciler: Optional[Any] = None,
        max_tool_turns: int = 10,
        max_steps_per_turn: int = DEFAULT_MAX_STEPS_PER_TURN,
        per_turn_timeout_seconds: Optional[float] = None,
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
            per_turn_timeout_seconds if per_turn_timeout_seconds is not None else cfg_turn_timeout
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
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        self.empty_response_guard = EmptyResponseGuard()
        self.guardrail_controller = guardrail_controller or ToolGuardrailController(settings=self.settings)
        self._explicit_stall_warning = "stall_warning_threshold" in self.settings
        self._default_stall_warning_threshold = int(self.settings.get("stall_warning_threshold", 10))
        self.stall_guard = StallGuard(
            warning_threshold=self._default_stall_warning_threshold,
            force_terminate_threshold=int(self.settings.get("stall_terminate_threshold", 15)),
            novel_workspace_read_allowance=64
            if str(domain_profile or "").strip().lower() in ("coding", "devops", "research", "general", "subagent")
            else 0,
        )
        self._default_stall_guard_ref = self.stall_guard
        self.compactor: Any = resolve_port(
            "agent_runtime_ops_port", AgentRuntimeOpsPort
        ).create_context_compaction_engine(settings=self.settings, domain_profile=self.domain_profile)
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
        return ContextBudgetManager.stub_exploration_tools(tools, called_tools)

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
        return ToolDispatchCoordinator.get_mandatory_tool_for_stage(stage_name)

    @classmethod
    def _is_mandatory_stage_tool(cls, tool_name: str, stage_name: str) -> bool:
        mandatory = cls.get_mandatory_tool_for_stage(stage_name)
        return (
            tool_name == mandatory if mandatory else tool_name in ("submit_fundamental_brief", "submit_asset_analysis")
        )

    def _is_tool_concurrency_safe(self, tool_name: str) -> bool:
        return ToolDispatchCoordinator.is_tool_concurrency_safe(self.tool_executor, tool_name)

    @staticmethod
    def _detect_intra_batch_dependencies(planned_calls: List[PlannedToolCall]) -> List[PlannedToolCall]:
        return ToolDispatchCoordinator.detect_intra_batch_dependencies(planned_calls)

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        return TurnRunner.is_transient_error(exc)

    @staticmethod
    def _is_billing_error(exc: Optional[Exception]) -> bool:
        return TurnRunner.is_billing_error(exc)

    def _normalize_response_content(
        self, response: Any
    ) -> Tuple[List[Dict[str, Any]], Optional[str], Optional[str], int, int, int, int]:
        return StreamRelay.normalize_response_content(self, response)

    def _apply_truncation_guardrail(
        self, messages: List[Dict[str, Any]], system_prompt: Any = "", stage_name: str = "general"
    ) -> List[Dict[str, Any]]:
        return ContextBudgetManager.apply_truncation_guardrail(
            messages, system_prompt=system_prompt, stage_name=stage_name
        )

    @staticmethod
    def compute_tool_signature(tool_name: str, arguments: Any) -> str:
        return ToolDispatchCoordinator.compute_tool_signature(tool_name, arguments)

    @staticmethod
    def _parse_raw_arguments(raw_args: Any) -> Dict[str, Any]:
        return ResponseNormalizer.parse_raw_arguments(raw_args)

    def _adapt_surface_and_tools_for_client(self, *args: Any, **kwargs: Any) -> None:
        ContextBudgetManager.adapt_surface_and_tools_for_client(self, *args, **kwargs)

    def _try_fallback_swap(self, *args: Any, **kwargs: Any) -> bool:
        return ContextBudgetManager.try_fallback_swap(self, *args, **kwargs)

    def _prune_tools_for_recovery(self, tools: List[Dict[str, Any]], *, stage_name: str) -> List[Dict[str, Any]]:
        return ContextBudgetManager.prune_tools_for_recovery(
            tools, stage_name=stage_name, mandatory_tool_fn=self.get_mandatory_tool_for_stage
        )

    @staticmethod
    def _capture_client_thinking_state(client: Any) -> Dict[str, Any]:
        return ContextBudgetManager.capture_client_thinking_state(client)

    @staticmethod
    def _restore_client_thinking_state(client: Any, snapshot: Dict[str, Any]) -> None:
        ContextBudgetManager.restore_client_thinking_state(client, snapshot)

    @staticmethod
    def _is_auto_sync_mock(value: Any) -> bool:
        return StreamRelay.is_auto_sync_mock(value)

    @classmethod
    def _get_real_client_method(cls, client: Any, name: str) -> Optional[Any]:
        return StreamRelay.get_real_client_method(client, name)

    @classmethod
    def _get_client_str_attr(cls, client: Any, *names: str, default: str = "") -> str:
        return StreamRelay.get_client_str_attr(client, *names, default=default)

    @staticmethod
    def _build_user_message_for_generate_content(messages: List[Dict[str, Any]]) -> str:
        return StreamRelay.build_user_message_for_generate_content(messages)

    @staticmethod
    def _validate_json_against_schema(text: str, schema: Dict[str, Any]) -> Optional[str]:
        return StreamRelay.validate_json_against_schema(text, schema)

    @staticmethod
    def _resolve_registered_tool_category(tool_name: str) -> Optional[str]:
        return ContextBudgetManager.resolve_registered_tool_category(tool_name)

    def _filter_loaded_tools_for_role(self, category: str, schemas: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return ContextBudgetManager.filter_loaded_tools_for_role(self.task_role, category, schemas)

    def _cap_dynamic_tools_for_capacity(
        self, candidates: List[Dict[str, Any]], *, current_active_count: int
    ) -> List[Dict[str, Any]]:
        return ContextBudgetManager.cap_dynamic_tools_for_capacity(
            self.llm_client, self.settings, candidates, current_active_count=current_active_count
        )

    @staticmethod
    def _schema_tool_name(schema: Any) -> str:
        return ContextBudgetManager.schema_tool_name(schema)

    @classmethod
    def _is_protected_from_dynamic_eviction(cls, tool_name: str) -> bool:
        return ContextBudgetManager.is_protected_from_dynamic_eviction(tool_name)

    def _promote_dynamic_tools_with_lru(self, *args: Any, **kwargs: Any) -> List[Dict[str, Any]]:
        return ContextBudgetManager.promote_dynamic_tools_with_lru(self.llm_client, self.settings, *args, **kwargs)

    async def _invoke_generate_content(self, *args: Any, **kwargs: Any) -> Any:
        return await StreamRelay.invoke_generate_content(self, *args, **kwargs)

    def _apply_turn_thinking_budget(self, *args: Any, **kwargs: Any) -> Optional[int]:
        return ContextBudgetManager.apply_turn_thinking_budget(self, *args, **kwargs)

    async def _invoke_llm_step(
        self, messages: List[Dict[str, Any]], tools: List[Dict[str, Any]], system_prompt: Any
    ) -> Any:
        return await StreamRelay.invoke_llm_step(self, messages, tools, system_prompt)

    @staticmethod
    def _extract_target_paths(tool_name: str, arguments: Any) -> List[str]:
        return PathPolicy.extract_target_paths(tool_name, arguments)

    @staticmethod
    def _is_scoped_deliverable_write_allowed(
        tool_name: str, arguments: Dict[str, Any], guard_context: Mapping[str, Any]
    ) -> bool:
        return PathPolicy.is_scoped_deliverable_write_allowed(tool_name, arguments, guard_context)

    async def _check_safety_fortress(self, *args: Any, **kwargs: Any) -> Optional[ToolCallOutcome]:
        return await ToolDispatchCoordinator.check_safety_fortress(self, *args, **kwargs)

    @staticmethod
    def _safe_int(val: Any) -> int:
        return ResponseNormalizer.safe_int(val)

    @staticmethod
    def _normalize_llm_response(response: Any) -> Tuple[List[Dict[str, Any]], str, Optional[str], int, int, int, int]:
        return ResponseNormalizer.normalize_llm_response(response)

    async def _execute_tool_with_financial_shield(self, *args: Any, **kwargs: Any) -> ToolCallOutcome:
        return await ToolDispatchCoordinator.execute_tool_with_financial_shield(self, *args, **kwargs)

    def _seed_surface_initial_events(
        self, active_surface: SessionSurface, system_prompt: Any, messages: List[Dict[str, Any]]
    ) -> None:
        StreamRelay.seed_surface_initial_events(self, active_surface, system_prompt, messages)

    def _drain_steering_directives(self, active_surface: SessionSurface, steering_queue: Optional[Any]) -> None:
        StreamRelay.drain_steering_directives(self, active_surface, steering_queue)

    async def _execute_llm_turn_with_retries(self, *args: Any, **kwargs: Any) -> Tuple[Any, Optional[Exception], int]:
        return await TurnRunner.execute_llm_turn_with_retries(self, *args, **kwargs)

    def _append_follow_up_event(self, active_surface: SessionSurface, turns: int, total_steps: int) -> None:
        StreamRelay.append_follow_up_event(self, active_surface, turns, total_steps)

    def _evaluate_anti_slop_retry(self, *args: Any, **kwargs: Any) -> Tuple[bool, str, bool]:
        return TurnRunner.evaluate_anti_slop_retry(self, *args, **kwargs)

    async def _handle_no_tool_calls_turn(
        self, *args: Any, **kwargs: Any
    ) -> Tuple[str, str, Optional[str], int, bool, int]:
        return await TurnRunner.handle_no_tool_calls_turn(self, *args, **kwargs)

    def _process_and_append_tool_outcomes(self, *args: Any, **kwargs: Any) -> Tuple[int, int]:
        return ToolDispatchCoordinator.process_and_append_tool_outcomes(self, *args, **kwargs)

    def _record_tool_success_side_effects(self, *args: Any, **kwargs: Any) -> ToolCallOutcome:
        return ToolDispatchCoordinator.record_tool_success_side_effects(self, *args, **kwargs)

    async def _execute_planned_tool_call(self, *args: Any, **kwargs: Any) -> ToolCallOutcome:
        return await ToolDispatchCoordinator.execute_planned_tool_call(self, *args, **kwargs)

    def _maybe_extend_elastic_turns(self, *args: Any, **kwargs: Any) -> Tuple[int, int]:
        return ContextBudgetManager.maybe_extend_elastic_turns(self.todo_state, *args, **kwargs)

    @staticmethod
    def _is_cancel_requested(cancel_event: Optional[Any]) -> bool:
        if cancel_event is None:
            return False
        is_set_fn = getattr(cancel_event, "is_set", None)
        return bool(callable(is_set_fn) and is_set_fn())

    async def run_loop(
        self,
        session: Optional[Any],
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
        """Execute the unified ReAct loop with decoupled Macro Turns and Micro Steps."""
        return await TurnRunner.run_loop(
            self,
            result_cls=AgentExecutionResult,
            session=session,
            system_prompt=system_prompt,
            messages=messages,
            tools=tools,
            max_turns=max_turns,
            max_steps_per_turn=max_steps_per_turn,
            stage_name=stage_name,
            timeout_seconds=timeout_seconds,
            surface=surface,
            steering_queue=steering_queue,
            max_turn_cost_usd=max_turn_cost_usd,
            max_turn_wall_clock_seconds=max_turn_wall_clock_seconds,
            max_parallel_tool_calls=max_parallel_tool_calls,
            state=state,
            cycle_id=cycle_id,
            enforce_mandatory_when_unequipped=enforce_mandatory_when_unequipped,
            guard_context=guard_context,
            approval_callback=approval_callback,
            require_approval=require_approval,
            response_schema=response_schema,
            temperature=temperature,
            max_tokens=max_tokens,
            tool_choice=tool_choice,
            on_text_delta=on_text_delta,
            cancel_event=cancel_event,
        )

    async def run_agent(
        self,
        session: Optional[Any],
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
        session: Optional[Any],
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


__all__ = [
    "AgentExecutionResult",
    "ContextBudgetManager",
    "DEFAULT_MAX_PARALLEL_TOOL_CALLS",
    "DEFAULT_MAX_STEPS_PER_TURN",
    "DEFAULT_MAX_TURN_COST_USD",
    "DEFAULT_MAX_TURN_WALL_CLOCK_SECONDS",
    "DEFAULT_TURN_TIMEOUT_SECONDS",
    "MAX_IN_STEP_RETRIES",
    "StreamRelay",
    "ToolDispatchCoordinator",
    "TurnRunner",
    "UnifiedAgentLoop",
    "_DOMAIN_BUDGET_FALLBACKS",
    "calculate_turn_cost_usd",
    "resolve_domain_turn_budgets",
]
