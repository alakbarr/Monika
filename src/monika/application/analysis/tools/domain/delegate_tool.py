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
import logging
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.subagent.isolated_harness import _subagent_depth
from monika.application.analysis.subagent_spawner import SubagentResult, SubagentSpec, SubagentWorker
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.config.role_profiles import (
    ROLE_CAPABILITY_PROFILES,
    get_role_capability_profile,
    resolve_canonical_task_role,
)
from monika.core.primitives.worktree import SubagentWorktree
from monika.core.security.tool_classification import is_broker_write_tool
from monika.core.telemetry.delegation_live_log import LiveTranscriptWriter

logger = logging.getLogger("TradingAgent.Tools.Delegate")

# Global tracking registry for active/recent subagent tasks
_ACTIVE_SUBAGENTS: Dict[str, Dict[str, Any]] = {}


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
        default="spawn", description="Action to perform: 'spawn', 'status', 'steer', 'cancel', or 'list'."
    )
    subagent_id: Optional[str] = Field(
        default=None, description="Target subagent ID when action is 'status', 'steer', or 'cancel'."
    )
    steer_message: Optional[str] = Field(
        default=None, description="Guidance or mid-flight instruction when action is 'steer'."
    )
    context: Optional[str] = Field(
        default=None, description="Additional context, documents, or data payloads necessary for the subagent."
    )
    isolated_worktree: bool = Field(
        default=True, description="Whether to isolate file operations within a dedicated git worktree."
    )
    timeout_seconds: float = Field(
        default=120.0, ge=10.0, le=600.0, description="Execution timeout in seconds (default 120s)."
    )
    session_id: Optional[str] = Field(default=None, description="Parent session ID to correlate subagent lineage.")


@unified_tool_registry.register(
    name="delegate_task",
    category="MULTI_AGENT",
    input_model=DelegateTaskInput,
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

    _ACTIVE_SUBAGENTS[subagent_id] = {
        "role": params.role,
        "task": params.task,
        "status": "running",
        "live_writer": live_writer,
        "steer_notes": [],
    }

    worktree_mgr: Optional[SubagentWorktree] = None
    worktree_path: Optional[Path] = None
    diff_summary = ""

    try:
        if params.isolated_worktree:
            worktree_mgr = SubagentWorktree(subagent_id=subagent_id, use_git=True)
            worktree_path = worktree_mgr.setup()
            live_writer.emit_event(
                "worktree_setup",
                f"Isolated workspace established at {worktree_path}",
                {"worktree_dir": str(worktree_path)},
            )

        # Build subagent instruction
        prompt_lines = [
            f"=== SUBAGENT TASK EXECUTION (Role: {params.role}) ===",
            f"Task: {params.task}",
        ]
        if params.context:
            prompt_lines.append(f"Context:\n{params.context}")
        if worktree_path:
            prompt_lines.append(f"Working Directory: {worktree_path}")

        full_prompt = "\n\n".join(prompt_lines)
        live_writer.emit_event("thought", "Beginning task execution in isolated environment")

        resolved_task_role, resolved_domain, toolset_name = _resolve_delegate_role_profile(params.role)
        scoped_tools = [
            t
            for t in unified_tool_registry.get_toolset(toolset_name, format="openai")
            if not is_broker_write_tool(str((t.get("function") or {}).get("name", t.get("name", ""))))
            and (current_depth + 1 < coordinator.max_depth or (t.get("function") or {}).get("name") != "delegate_task")
        ]
        injected_executor = getattr(context, "tool_executor", None) if context is not None else None
        effective_executor = injected_executor or _RegistrySubagentToolExecutor(
            context=context,
            workspace_cwd=worktree_path,
            session_id=subagent_id,
        )

        # Execute using unified SubagentWorker -> UnifiedAgentLoop + SubagentCoordinator
        spec_metadata: Dict[str, Any] = {}
        if worktree_path is not None:
            spec_metadata["workspace_cwd"] = str(worktree_path)
        spec = SubagentSpec(
            worker_id=subagent_id,
            role=params.role,
            system_prompt=f"You are a specialized autonomous subagent ({params.role}) for Monika.",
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
        )
        worker = SubagentWorker(spec)
        _ACTIVE_SUBAGENTS[subagent_id]["worker"] = worker

        is_success = True
        try:
            task_fut = asyncio.create_task(coordinator.wait_subagent(worker.run()))
            _ACTIVE_SUBAGENTS[subagent_id]["async_task"] = task_fut
            worker_res: SubagentResult = await task_fut
            is_success = worker_res.success
            if worker_res.success:
                output_content = worker_res.content
            else:
                output_content = worker_res.error or worker_res.content or "Executed with errors."
        except asyncio.CancelledError:
            is_success = False
            output_content = f"Subagent '{subagent_id}' was cancelled."
        except Exception as w_exc:
            logger.warning(f"[DelegateTool] SubagentWorker execution failed: {w_exc}")
            is_success = False
            output_content = f"Failed to execute task '{params.task}' under role '{params.role}': {w_exc}"

        live_writer.emit_event("progress", "Analyzing directives and finalizing solution")

        if worktree_mgr:
            diff_summary = worktree_mgr.get_diff()

        status_label = "Success" if is_success else "Failed"
        result_text = (
            f"[SUBAGENT EXECUTION COMPLETE]\n"
            f"Subagent ID: {subagent_id}\n"
            f"Role: {params.role}\n"
            f"Status: {status_label}\n"
            f"Worktree: {worktree_path if worktree_path else 'Shared Root'}\n"
        )
        if diff_summary.strip():
            result_text += f"\nFile Changes / Git Diff:\n{diff_summary.strip()}\n"

        result_text += f"\nTask Output:\n{output_content}\n"
        if is_success:
            result_text += f"\nTask Summary:\nTask '{params.task}' addressed successfully under role '{params.role}'."
        else:
            result_text += f"\nTask Summary:\nTask '{params.task}' failed under role '{params.role}'."

        _ACTIVE_SUBAGENTS[subagent_id]["status"] = "completed" if is_success else "failed"
        _ACTIVE_SUBAGENTS[subagent_id]["result"] = result_text

        if is_success:
            live_writer.emit_event("finish", "Subagent task finished successfully", {"status": "success"})
        else:
            live_writer.emit_event("error", "Subagent task failed", {"status": "failed"})
        return result_text

    except Exception as exc:
        err_msg = f"Subagent '{subagent_id}' execution failed: {exc}"
        logger.error(f"[DelegateTool] {err_msg}")
        _ACTIVE_SUBAGENTS[subagent_id]["status"] = "failed"
        _ACTIVE_SUBAGENTS[subagent_id]["error"] = err_msg
        live_writer.emit_event("error", err_msg, {"exception": str(exc)})
        return f"[SUBAGENT ERROR]\nSubagent ID: {subagent_id}\nError: {err_msg}"

    finally:
        if worktree_mgr and params.isolated_worktree:
            worktree_mgr.cleanup()
        live_writer.close()
