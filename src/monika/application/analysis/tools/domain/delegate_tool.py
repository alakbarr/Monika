# ==============================================================================
# File: analysis/tools/domain/delegate_tool.py
# ==============================================================================

"""
Subagent Delegation Tool for Autonomous Parallel Problem Solving.
Allows lead reasoning agents to dispatch specialized subtasks to independent subagents
with isolated git worktrees, streaming live transcripts, and strict financial guards.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import uuid
from pathlib import Path
from collections import OrderedDict
import time
from typing import Any, Dict, Literal, Optional, Set

from pydantic import BaseModel, Field

from monika.application.agent.harness.harness_state import SteeringMessage, push_steering_message
from monika.application.agent.team.team_messaging import TeamMessageType, get_team_messaging_router
from monika.application.analysis.subagent.isolated_harness import _subagent_depth
from monika.application.analysis.subagent.spawner_models import SubagentResult, SubagentSpec
from monika.application.analysis.subagent.spawner_worker import SubagentWorker
from monika.application.analysis.tools.session_scope import bind_workspace_cwd, reset_workspace_cwd
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.config.role_profiles import (
    ROLE_CAPABILITY_PROFILES,
    get_role_capability_profile,
    resolve_canonical_task_role,
)
from monika.core.primitives.worktree import SubagentWorktree
from monika.core.security.permission_policy import resolve_autonomy_mode
from monika.core.security.tool_classification import is_broker_write_tool
from monika.core.telemetry.delegation_live_log import LiveTranscriptWriter

logger = logging.getLogger("TradingAgent.Tools.Delegate")

# Global tracking registry for active/recent subagent tasks (bounded to 128)
MAX_TRACKED_SUBAGENTS = 128
_ACTIVE_SUBAGENTS: OrderedDict[str, Dict[str, Any]] = OrderedDict()
_BACKGROUND_TASKS: Set[asyncio.Task[Any]] = set()

SANDBOXED_QUANT_SUBAGENT_TOOLS: frozenset[str] = frozenset(
    {
        "run_strategy_backtest",
        "run_custom_strategy_backtest",
        "evaluate_strategy_portfolio",
        "run_walk_forward_validation",
        "run_monte_carlo_simulation",
        "list_custom_strategies",
        "list_strategy_profiles",
        "list_strategy_indicators",
        "inspect_historical_data_coverage",
        "audit_mt5_execution_quality",
        "run_behavioral_discipline_audit",
        "evaluate_prop_firm_readiness",
        "scan_watchlist_setups",
    }
)


def _prune_active_subagents() -> None:
    """Enforce bounded registry of active/recent subagent tasks."""
    now = time.time()
    expired = [
        s_id
        for s_id, data in _ACTIVE_SUBAGENTS.items()
        if data.get("status") in ("completed", "failed") and (now - float(data.get("completed_at", now))) > 3600.0
    ]
    for s_id in expired:
        _ACTIVE_SUBAGENTS.pop(s_id, None)

    while len(_ACTIVE_SUBAGENTS) >= MAX_TRACKED_SUBAGENTS:
        _ACTIVE_SUBAGENTS.popitem(last=False)


def _resolve_delegate_role_profile(role_name: str) -> tuple[str, str, str]:
    """Map user-facing subagent role label to `(canonical_task_role, domain_profile, toolset_name)`."""
    raw = (role_name or "general_assistant").strip().lower()
    canonical = resolve_canonical_task_role(raw, warn=False)
    if canonical in ROLE_CAPABILITY_PROFILES:
        prof = get_role_capability_profile(canonical)
        if prof.domain_profile == "coding":
            return canonical, "coding", "DEVELOPER"
        if prof.domain_profile == "cua":
            return canonical, "cua", "DEVELOPER"
        if prof.domain_profile == "research":
            return canonical, "research", "RESEARCH"
        return canonical, prof.domain_profile, "TRADING"

    if any(k in raw for k in ("audit", "review")):
        return "code_reviewer", "coding", "DEVELOPER"
    if any(k in raw for k in ("plan", "architect")):
        return "plan_architect", "coding", "DEVELOPER"
    if any(k in raw for k in ("repo", "explore", "codebase")):
        return "repo_researcher", "coding", "DEVELOPER"
    if any(k in raw for k in ("code", "dev", "test", "refactor", "debug")):
        return "coding_agent", "coding", "DEVELOPER"
    if any(k in raw for k in ("cua", "desktop", "browser", "gui")):
        return "cua_desktop_operator", "cua", "DEVELOPER"
    if any(k in raw for k in ("macro", "geopolit")):
        return "specialist_macro", "trading", "TRADING"
    if any(k in raw for k in ("quant", "research", "literature", "web")):
        return "deep_research", "research", "RESEARCH"
    return "deep_research", "research", "RESEARCH"


class _RegistrySubagentToolExecutor:
    """Minimal safe ToolExecutor backed by UnifiedToolRegistry (broker writes always disabled)."""

    def __init__(
        self,
        context: Optional[Any] = None,
        *,
        workspace_cwd: Optional[str | Path] = None,
        session_id: Optional[str] = None,
    ) -> None:
        self._context = context
        self._workspace_cwd = str(workspace_cwd) if workspace_cwd else None
        self._session_id = session_id

    def get_tool_schema(self, tool_name: str) -> Optional[Dict[str, Any]]:
        entry = unified_tool_registry.get_tool(tool_name)
        return entry.get_openai_schema() if entry is not None else None

    async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> str:
        if is_broker_write_tool(tool_name):
            return f"[BLOCKED] Broker-write tool '{tool_name}' is forbidden in delegated subagents."
        exec_ctx: Any = self._context
        if self._workspace_cwd or self._session_id:
            base = dict(self._context) if isinstance(self._context, dict) else {}
            if self._context is not None and not isinstance(self._context, dict):
                base["parent_context"] = self._context
            if self._workspace_cwd:
                base.setdefault("workspace_cwd", self._workspace_cwd)
            if self._session_id:
                base.setdefault("session_id", self._session_id)
            exec_ctx = base
        return await unified_tool_registry.dispatch(
            tool_name,
            arguments,
            context=exec_ctx,
            session=session,
        )

    async def execute_tool(self, tool_name: str, arguments: Dict[str, Any]) -> str:
        return await self.execute(tool_name, arguments)


class _WorkspaceBoundExecutor:
    """Wrap an injected ToolExecutor so file and shell calls run inside the assigned worktree."""

    _TERMINAL_TOOLS = frozenset({"terminal", "run_command", "bash", "shell", "execute_command"})

    def __init__(self, inner: Any, workspace_cwd: Path) -> None:
        self._inner = inner
        self._workspace_cwd = Path(workspace_cwd).resolve()

    def get_tool_schema(self, tool_name: str) -> Optional[Dict[str, Any]]:
        getter = getattr(self._inner, "get_tool_schema", None)
        schema = getter(tool_name) if callable(getter) else None
        return schema if isinstance(schema, dict) else None

    async def execute(self, tool_name: str, arguments: Dict[str, Any], session: Any = None) -> Any:
        if is_broker_write_tool(tool_name):
            return f"[BLOCKED] Broker-write tool '{tool_name}' is forbidden in delegated subagents."

        args = dict(arguments or {})
        cwd_str = str(self._workspace_cwd)
        if tool_name in self._TERMINAL_TOOLS and not any(
            k in args for k in ("cwd", "working_dir", "working_directory")
        ):
            args["cwd"] = cwd_str
        else:
            for key in ("cwd", "working_dir", "working_directory"):
                raw_val = args.get(key)
                if isinstance(raw_val, str) and raw_val.strip() and not Path(raw_val).is_absolute():
                    args[key] = str((self._workspace_cwd / raw_val).resolve())

        tok = bind_workspace_cwd(self._workspace_cwd)
        try:
            exec_fn = getattr(self._inner, "execute", None) or getattr(self._inner, "execute_tool", None)
            if exec_fn is None:
                raise AttributeError(f"Wrapped executor {type(self._inner).__name__} lacks execute/execute_tool")
            sig = inspect.signature(exec_fn)
            params = sig.parameters
            accepts_session = "session" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            )
            if accepts_session:
                return await exec_fn(tool_name, args, session=session)
            return await exec_fn(tool_name, args)
        finally:
            reset_workspace_cwd(tok)

    async def execute_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        return await self.execute(tool_name, arguments)


class DelegateTaskInput(BaseModel):
    """
    Input schema for delegating a specialized task to an autonomous subagent,
    or querying/steering active subagents.
    """

    task: str = Field(..., description="The detailed instruction and objective for the subagent.")
    role: str = Field(
        default="general_assistant",
        description="Specialized role of the subagent (e.g. 'quant_researcher', 'code_auditor', 'test_engineer', 'macro_analyst').",
    )
    action: str = Field(
        default="spawn",
        description="Action to perform: 'spawn', 'status', 'steer', 'send_message', 'cancel', or 'list'.",
    )
    subagent_id: Optional[str] = Field(
        default=None,
        description="Target subagent ID when action is 'status', 'steer', 'send_message', or 'cancel'.",
    )
    steer_message: Optional[str] = Field(
        default=None,
        description="Guidance or mid-flight message when action is 'steer' or 'send_message'.",
    )
    context: Optional[str] = Field(
        default=None, description="Additional context, documents, or data payloads necessary for the subagent."
    )
    isolated_worktree: bool = Field(
        default=True, description="Whether to isolate file operations within a dedicated git worktree."
    )
    include_dirty_base: bool = Field(
        default=False,
        description="Overlay uncommitted parent WIP edits/files into the isolated worktree when True.",
    )
    timeout_seconds: Optional[float] = Field(
        default=120.0,
        ge=10.0,
        le=600.0,
        description="Execution timeout in seconds (10-600s; omitted uses reasoning-aware worker default).",
    )
    session_id: Optional[str] = Field(default=None, description="Parent session ID to correlate subagent lineage.")
    background: bool = Field(
        default=False,
        description="Run spawned subagent in background and emit a reactive steering wakeup on completion.",
    )
    fork_parent_context: bool = Field(
        default=False,
        description="Inherit parent completed conversation prefix via extract_completed_turn_prefix() for KV-cache sharing.",
    )
    model_tier: Literal["auto", "fast", "balanced", "deep"] = Field(
        default="auto",
        description="Optional LLM tier override: 'auto', 'fast', 'balanced', or 'deep'.",
    )


async def _call_worktree_op(mgr: Any, async_name: str, sync_name: str, *args: Any, **kwargs: Any) -> Any:
    """Call non-blocking async SubagentWorktree method when available, safely supporting sync test stubs."""
    async_fn = getattr(mgr, async_name, None)
    if inspect.iscoroutinefunction(async_fn):
        return await async_fn(*args, **kwargs)
    sync_fn = getattr(mgr, sync_name)
    res = sync_fn(*args, **kwargs)
    return await res if inspect.isawaitable(res) else res


def _resolve_delegate_parent_context(
    context: Optional[Any], isolated_worktree: bool
) -> tuple[str, bool, Optional[list[Dict[str, Any]]], Any]:
    """Resolve `(autonomy_mode, is_interactive, parent_messages, steering_target)` via PermissionPolicy."""
    harness_ref = (
        getattr(context, "_active_harness_ref", None) if context is not None and not isinstance(context, dict) else None
    )
    surface_ref = (
        getattr(context, "_active_surface_ref", None) if context is not None and not isinstance(context, dict) else None
    )
    if isinstance(context, dict):
        guard_ctx = dict(context.get("guard_context") or {})
        for key in ("interface", "interactive_chat", "task_role", "autonomy_mode", "workspace_cwd", "mission_id"):
            if key in context and key not in guard_ctx:
                guard_ctx[key] = context[key]
        raw_msgs = context.get("parent_messages") or context.get("messages")
        steer_target = context.get("steering_queue") or context.get("harness")
    elif context is not None:
        raw_guard = (
            getattr(harness_ref, "guard_context", None)
            if harness_ref is not None
            else getattr(context, "guard_context", None)
        )
        guard_ctx = dict(raw_guard) if isinstance(raw_guard, dict) else {}
        for attr in ("interface", "interactive_chat", "task_role", "autonomy_mode", "workspace_cwd", "mission_id"):
            val = getattr(context, attr, None)
            if val is not None and attr not in guard_ctx:
                guard_ctx[attr] = val
        raw_msgs = (
            surface_ref.derive_messages(include_system=True)
            if surface_ref is not None and hasattr(surface_ref, "derive_messages")
            else (getattr(context, "parent_messages", None) or getattr(context, "messages", None))
        )
        steer_target = getattr(context, "steering_queue", None) or harness_ref
    else:
        guard_ctx = {}
        raw_msgs = None
        steer_target = None

    is_interactive = bool(
        guard_ctx.get("interactive_chat") or str(guard_ctx.get("task_role") or "").startswith("chat_")
    )
    eff_iface = str(guard_ctx.get("interface") or ("telegram" if is_interactive else "")).strip() or None
    default_mode = (
        "supervised"
        if is_interactive
        else ("autonomous_workspace" if (isolated_worktree or context is None) else "supervised")
    )
    resolved_mode = resolve_autonomy_mode(guard_context=guard_ctx, interface=eff_iface, default_mode=default_mode)
    parent_msgs = [dict(m) for m in raw_msgs if isinstance(m, dict)] if isinstance(raw_msgs, (list, tuple)) else None
    return resolved_mode, is_interactive, parent_msgs, steer_target


@unified_tool_registry.register(
    name="delegate_task",
    category="MULTI_AGENT",
    input_model=DelegateTaskInput,
    timeout_seconds=660.0,
    input_examples=[
        {
            "action": "spawn",
            "role": "code_auditor",
            "task": "Audit RiskGate decimal guards and report findings",
            "isolated_worktree": True,
            "background": True,
        },
        {
            "action": "send_message",
            "subagent_id": "sub_1234",
            "steer_message": "Focus only on src/monika/domain/risk/risk_gate.py",
        },
        {"action": "status", "subagent_id": "sub_1234"},
    ],
)
async def handle_delegate_task(
    params: DelegateTaskInput,
    context: Optional[Any] = None,
) -> str:
    """
    Execute subagent lifecycle actions: spawn, steer, status, cancel, or list.
    """
    action = params.action.lower()

    # 1. Action: LIST
    if action == "list":
        if not _ACTIVE_SUBAGENTS:
            return "[SUBAGENT REGISTRY]\nNo active or recent subagents found."
        lines = [f"[SUBAGENT REGISTRY ({len(_ACTIVE_SUBAGENTS)} tracked)]"]
        for s_id, data in _ACTIVE_SUBAGENTS.items():
            task_str = str(data.get("task") or "")
            lines.append(
                f"• ID: {s_id} | Role: {data.get('role')} | Status: {data.get('status')} | Task: {task_str[:50]}..."
            )
        return "\n".join(lines)

    # 2. Action: STATUS
    if action == "status":
        if not params.subagent_id or params.subagent_id not in _ACTIVE_SUBAGENTS:
            return f"[SUBAGENT ERROR]\nSubagent ID '{params.subagent_id}' not found."
        rec = _ACTIVE_SUBAGENTS[params.subagent_id]
        return (
            f"[SUBAGENT STATUS]\n"
            f"ID: {params.subagent_id}\n"
            f"Role: {rec.get('role')}\n"
            f"Status: {rec.get('status')}\n"
            f"Task: {rec.get('task')}\n"
            f"Steer Notes: {rec.get('steer_notes', [])}\n"
            f"Result: {rec.get('result', 'Pending')}"
        )

    # 3. Action: CANCEL
    if action == "cancel":
        if not params.subagent_id or params.subagent_id not in _ACTIVE_SUBAGENTS:
            return f"[SUBAGENT ERROR]\nSubagent ID '{params.subagent_id}' not found."
        rec = _ACTIVE_SUBAGENTS[params.subagent_id]
        rec["status"] = "cancelled"
        task_fut = rec.get("async_task")
        if task_fut and not task_fut.done():
            task_fut.cancel()
        return f"[SUBAGENT CANCELLED]\nSubagent '{params.subagent_id}' has been cancelled."

    # 4. Action: STEER
    if action == "steer":
        if not params.subagent_id or params.subagent_id not in _ACTIVE_SUBAGENTS:
            return f"[SUBAGENT ERROR]\nSubagent ID '{params.subagent_id}' not found."
        rec = _ACTIVE_SUBAGENTS[params.subagent_id]
        steer_text = params.steer_message or params.task
        rec.setdefault("steer_notes", []).append(steer_text)
        worker_ref = rec.get("worker")
        delivered_live = bool(worker_ref is not None and hasattr(worker_ref, "steer") and worker_ref.steer(steer_text))
        live_w = rec.get("live_writer")
        if live_w:
            live_w.emit_event("steer", f"Mid-flight steer guidance received: {steer_text}")
        delivery_tag = "live_harness" if delivered_live else "queued"
        return (
            f"[SUBAGENT STEERED]\nInjected guidance ({delivery_tag}) into subagent '{params.subagent_id}': {steer_text}"
        )

    # 4b. Action: SEND_MESSAGE (async router -> steering_queue + inbox delivery)
    if action == "send_message":
        target_id = str(params.subagent_id or "all").strip()
        msg_text = str(params.steer_message or params.task or "").strip()
        if not msg_text:
            return "[SUBAGENT ERROR]\nNon-empty steer_message or task content is required for send_message."
        router = get_team_messaging_router()
        msg_type = TeamMessageType.BROADCAST if target_id in ("*", "all") else TeamMessageType.DIRECT
        sent = await router.send_message(
            sender_agent_id=str(params.session_id or "lead"),
            recipient_agent_id=target_id,
            content=msg_text,
            message_type=msg_type,
        )
        rec = _ACTIVE_SUBAGENTS.get(target_id)
        if rec is not None:
            w_ref = rec.get("worker")
            if w_ref is not None and hasattr(w_ref, "steer"):
                w_ref.steer(msg_text, sender=sent.sender_agent_id)
        return f"[SUBAGENT MESSAGE SENT]\nMessage ID: {sent.id}\nRecipient: {target_id}\nContent: {msg_text}"

    # 5. Action: SPAWN
    from monika.application.analysis.subagent.isolated_harness import TreeBudgetTracker

    coordinator = TreeBudgetTracker.get_instance().coordinator
    current_depth = _subagent_depth.get()
    if current_depth >= coordinator.max_depth:
        err_msg = f"Maximum subagent delegation depth ({coordinator.max_depth}) reached."
        logger.warning(f"[DelegateTool] Blocked spawn at depth={current_depth}: {err_msg}")
        return f"[SUBAGENT ERROR]\nError: {err_msg}"

    subagent_id = f"sub_{uuid.uuid4().hex[:8]}"
    logger.info(f"[DelegateTool] Spawning subagent '{subagent_id}' (role: {params.role}, depth: {current_depth + 1})")

    live_writer = LiveTranscriptWriter(subagent_id=subagent_id)
    live_writer.emit_event(
        "start",
        f"Subagent spawned with role '{params.role}'",
        {"role": params.role, "task": params.task, "parent_session": params.session_id},
    )

    _prune_active_subagents()
    sub_rec: Dict[str, Any] = {
        "role": params.role,
        "task": params.task,
        "status": "running",
        "live_writer": live_writer,
        "steer_notes": [],
        "background": bool(params.background),
    }
    _ACTIVE_SUBAGENTS[subagent_id] = sub_rec

    parent_mode, is_interactive_parent, parent_msgs, steer_target = _resolve_delegate_parent_context(
        context, params.isolated_worktree
    )
    resolved_task_role, resolved_domain, toolset_name = _resolve_delegate_role_profile(params.role)
    toolset_names = (
        ("TRADING", "RESEARCH")
        if toolset_name in ("TRADING", "RESEARCH") and resolved_domain in ("trading", "research")
        else (toolset_name,)
    )
    from monika.core.security.tool_classification import (
        FILE_WRITE_TOOLS,
        HITL_TOOL_EXECUTION_ALLOWLIST,
        MUTATING_ACTIONS_MAP,
        is_mutating_mcp_tool,
    )

    is_quant_research_role = str(params.role or "").strip().lower() in ("strategy_research", "quant_research")
    raw_scoped: list[Dict[str, Any]] = []
    seen_tool_names: set[str] = set()
    for ts_name in toolset_names:
        for t in unified_tool_registry.get_toolset(ts_name, format="openai"):
            t_name = str((t.get("function") or {}).get("name", t.get("name", ""))).strip()
            if not t_name or t_name in seen_tool_names:
                continue
            if is_broker_write_tool(t_name):
                continue
            if is_quant_research_role and t_name == "audit_candidate_on_sealed_holdout":
                continue
            if current_depth + 1 >= coordinator.max_depth and t_name == "delegate_task":
                continue
            if parent_mode != "autonomous_workspace":
                if parent_mode == "supervised" and is_quant_research_role and t_name in SANDBOXED_QUANT_SUBAGENT_TOOLS:
                    pass
                elif (
                    t_name in FILE_WRITE_TOOLS
                    or t_name in MUTATING_ACTIONS_MAP
                    or t_name in HITL_TOOL_EXECUTION_ALLOWLIST
                    or t_name in ("terminal", "computer_use", "execute_code", "execute_analysis_code")
                    or is_mutating_mcp_tool(t_name)
                ):
                    continue
            seen_tool_names.add(t_name)
            raw_scoped.append(t)
    scoped_tools = raw_scoped
    injected_executor = (
        context.get("tool_executor")
        if isinstance(context, dict)
        else (getattr(context, "tool_executor", None) if context is not None else None)
    )

    async def _run_spawn_lifecycle() -> str:
        worktree_mgr: Optional[SubagentWorktree] = None
        worktree_path: Optional[Path] = None
        diff_summary = ""
        try:
            if params.isolated_worktree:
                if params.include_dirty_base:
                    worktree_mgr = SubagentWorktree(subagent_id=subagent_id, use_git=True, include_dirty_base=True)
                else:
                    worktree_mgr = SubagentWorktree(subagent_id=subagent_id, use_git=True)
                worktree_path = await _call_worktree_op(worktree_mgr, "asetup", "setup")
                dirty_warn = str(getattr(worktree_mgr, "dirty_base_warning", "") or "")
                dirty_synced = bool(getattr(worktree_mgr, "dirty_sync_applied", False))
                live_writer.emit_event(
                    "worktree_setup",
                    f"Isolated workspace established at {worktree_path}",
                    {
                        "worktree_dir": str(worktree_path),
                        "dirty_base_warning": dirty_warn,
                        "dirty_sync_applied": dirty_synced,
                    },
                )

            prompt_lines = [f"=== SUBAGENT TASK EXECUTION (Role: {params.role}) ===", f"Task: {params.task}"]
            if params.context:
                prompt_lines.append(f"Context:\n{params.context}")
            if worktree_path:
                prompt_lines.append(f"Working Directory: {worktree_path}")
            if (
                worktree_mgr is not None
                and getattr(worktree_mgr, "dirty_base_warning", "")
                and not getattr(worktree_mgr, "dirty_sync_applied", False)
            ):
                prompt_lines.append(f"Worktree Notice: {getattr(worktree_mgr, 'dirty_base_warning', '')}")
            full_prompt = "\n\n".join(prompt_lines)
            live_writer.emit_event("thought", "Beginning task execution in isolated environment")

            if injected_executor is not None and worktree_path is not None:
                effective_executor: Any = _WorkspaceBoundExecutor(injected_executor, worktree_path)
            elif injected_executor is not None:
                effective_executor = injected_executor
            else:
                effective_executor = _RegistrySubagentToolExecutor(
                    context=context, workspace_cwd=worktree_path, session_id=subagent_id
                )

            from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt

            compiled_prompt = compile_four_block_prompt(
                task_role=resolved_task_role,
                domain_profile=resolved_domain,
                role_directive=(
                    f"You are an autonomous Monika subagent operating in role '{params.role}' "
                    f"(canonical profile '{resolved_task_role}'). Execute the delegated task thoroughly "
                    "using verified tool calls and concrete workspace evidence."
                ),
                negative_constraints=(
                    "Never invoke broker-write tools or bypass RiskGate.",
                    "Never report unverified file edits, skipped checks, or fabricated outputs.",
                ),
                task_prompt=full_prompt,
                workspace_cwd=worktree_path,
            )

            spec_metadata: Dict[str, Any] = {
                "is_subagent": True,
                "interactive_chat_parent": is_interactive_parent,
                "autonomy_mode": parent_mode,
            }
            if worktree_path is not None:
                spec_metadata["workspace_cwd"] = str(worktree_path)
            spec = SubagentSpec(
                worker_id=subagent_id,
                role=params.role,
                system_prompt=compiled_prompt.system_prompt,
                query=full_prompt,
                tools=scoped_tools,
                task_role=resolved_task_role,
                timeout_seconds=params.timeout_seconds,
                tool_executor=effective_executor,
                metadata=spec_metadata,
                spawn_depth=current_depth,
                coordinator=coordinator,
                parent_session_id=params.session_id,
                allow_broker_write=False,
                domain_profile=resolved_domain,
                fork_parent_context=bool(params.fork_parent_context),
                parent_messages=parent_msgs if params.fork_parent_context else None,
                model_tier=params.model_tier,
            )
            worker = SubagentWorker(spec)
            sub_rec["worker"] = worker

            is_success = True
            try:
                task_fut = asyncio.create_task(coordinator.wait_subagent(worker.run()))
                if params.background:
                    sub_rec["worker_task"] = task_fut
                else:
                    sub_rec["async_task"] = task_fut
                worker_res: SubagentResult = await task_fut
                is_success = worker_res.success
                output_content = (
                    worker_res.content
                    if worker_res.success
                    else (worker_res.error or worker_res.content or "Executed with errors.")
                )
            except asyncio.CancelledError:
                is_success = False
                output_content = f"Subagent '{subagent_id}' was cancelled."
            except Exception as w_exc:
                logger.warning(f"[DelegateTool] SubagentWorker execution failed: {w_exc}")
                is_success = False
                output_content = f"Failed to execute task '{params.task}' under role '{params.role}': {w_exc}"

            live_writer.emit_event("progress", "Analyzing directives and finalizing solution")

            landing_info: Optional[Dict[str, Any]] = None
            if worktree_mgr:
                diff_summary = await _call_worktree_op(worktree_mgr, "aget_diff", "get_diff")
                has_land = callable(getattr(worktree_mgr, "aland_changes", None)) or callable(
                    getattr(worktree_mgr, "land_changes", None)
                )
                if str(diff_summary).strip() and has_land:
                    landed = await _call_worktree_op(
                        worktree_mgr,
                        "aland_changes",
                        "land_changes",
                        apply=(is_success and parent_mode == "autonomous_workspace"),
                    )
                    if isinstance(landed, dict):
                        landing_info = landed

            status_label = "Success" if is_success else "Failed"
            result_text = (
                f"[SUBAGENT EXECUTION COMPLETE]\n"
                f"Subagent ID: {subagent_id}\n"
                f"Role: {params.role}\n"
                f"Status: {status_label}\n"
                f"Worktree: {worktree_path if worktree_path else 'Shared Root'}\n"
            )
            if landing_info and landing_info.get("status") != "no_changes":
                land_status = landing_info.get("status", "unknown")
                if landing_info.get("applied"):
                    landed_files = landing_info.get("files") or []
                    result_text += (
                        f"Worktree Landing: {land_status} ({len(landed_files)} file(s) merged to workspace)\n"
                    )
                else:
                    patch_path = landing_info.get("patch_path", "unknown")
                    detail = landing_info.get("check_output") or landing_info.get("error") or ""
                    suffix = f" — {detail}" if detail else ""
                    result_text += f"Worktree Landing: {land_status} (patch saved at {patch_path}{suffix})\n"
            if str(diff_summary).strip():
                result_text += f"\nFile Changes / Git Diff:\n{str(diff_summary).strip()}\n"
            result_text += f"\nTask Output:\n{output_content}\n"
            result_text += (
                f"\nTask Summary:\nTask '{params.task}' addressed successfully under role '{params.role}'."
                if is_success
                else f"\nTask Summary:\nTask '{params.task}' failed under role '{params.role}'."
            )

            sub_rec["status"] = "completed" if is_success else "failed"
            sub_rec["result"] = result_text
            sub_rec["completed_at"] = time.time()
            live_writer.emit_event(
                "finish" if is_success else "error",
                "Subagent task finished successfully" if is_success else "Subagent task failed",
                {"status": "success" if is_success else "failed"},
            )
            return result_text

        except Exception as exc:
            err_msg = f"Subagent '{subagent_id}' execution failed: {exc}"
            logger.error(f"[DelegateTool] {err_msg}")
            sub_rec["status"] = "failed"
            sub_rec["error"] = err_msg
            live_writer.emit_event("error", err_msg, {"exception": str(exc)})
            return f"[SUBAGENT ERROR]\nSubagent ID: {subagent_id}\nError: {err_msg}"

        finally:
            if worktree_mgr and params.isolated_worktree:
                await _call_worktree_op(worktree_mgr, "acleanup", "cleanup")
            live_writer.close()

    if params.background:
        router = get_team_messaging_router()
        await router.register_agent(subagent_id)
        if steer_target is not None:
            router.attach_steering_queue(str(params.session_id or "lead"), steer_target)

        async def _bg_wrapper() -> str:
            try:
                res_txt = await _run_spawn_lifecycle()
                push_steering_message(
                    steer_target,
                    SteeringMessage(
                        content=f"[SUBAGENT BACKGROUND COMPLETED id={subagent_id} role={params.role}]\n{res_txt[:1500]}",
                        sender=subagent_id,
                        mode="immediate",
                        source_channel="team",
                    ),
                )
                return res_txt
            finally:
                await router.unregister_agent(subagent_id)

        bg_task = asyncio.create_task(_bg_wrapper(), name=f"delegate-bg-{subagent_id}")
        _BACKGROUND_TASKS.add(bg_task)
        bg_task.add_done_callback(_BACKGROUND_TASKS.discard)
        sub_rec["async_task"] = bg_task
        await asyncio.sleep(0)
        return (
            f"[SUBAGENT BACKGROUND SPAWNED]\n"
            f"Subagent ID: {subagent_id}\n"
            f"Role: {params.role}\n"
            f"Status: running\n"
            f"Monitor with delegate_task(action='status', subagent_id='{subagent_id}') or await reactive completion wakeup."
        )

    return await _run_spawn_lifecycle()
