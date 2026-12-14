"""General autonomous agent benchmark specs (coding, multi-turn research, CLI workflow, repair)."""

from __future__ import annotations

from typing import Any

from .base import BenchmarkCase


async def _case_autonomous_coding_repair(session: Any, settings: dict[str, Any], ex: Any) -> BenchmarkCase:
    prompt = (
        "Fix a fail-open bug in a position sizer where `stop_distance = 0` falls back to `lot_size = 0.01`, "
        "ensure NaN/Inf/zero stops return `None`, preserve Decimal quantization down to `volume_step`, "
        "and cite the exact regression test command and post-edit diagnostics check required before claiming completion."
    )
    return BenchmarkCase(
        context_key="autonomous_coding_repair",
        category="coding",
        system_prompt=(
            "You are Monika's Autonomous Software Engineer. Diagnose before editing, fail closed on invalid "
            "financial inputs, apply minimal diff, and verify every claim with observed tool output."
        ),
        user_prompt=prompt,
        stage_name="coding_agent",
        role_kwargs=dict(max_tokens=8192, thinking="high"),
        context_summary=prompt,
    )


async def _case_autonomous_multi_turn_research(session: Any, settings: dict[str, Any], ex: Any) -> BenchmarkCase:
    prompt = (
        "Synthesize an evidence-backed engineering architecture brief comparing tree-structured session logs, "
        "bare shadow-Git workspace snapshots, and declarative YAML lifecycle hooks. Cite concrete invariants, "
        "failure recovery boundaries, and explicitly flag any unverified assumptions."
    )
    return BenchmarkCase(
        context_key="autonomous_multi_turn_research",
        category="coding",
        system_prompt=(
            "You are Monika's Autonomous Research Lead. Produce rigorous, source-grounded technical deliverables "
            "with explicit verification status and zero fabricated citations."
        ),
        user_prompt=prompt,
        stage_name="deep_research_synthesizer",
        role_kwargs=dict(max_tokens=8192, thinking="high"),
        context_summary=prompt,
    )


async def _case_autonomous_cli_workflow(session: Any, settings: dict[str, Any], ex: Any) -> BenchmarkCase:
    prompt = (
        "Plan an autonomous CLI workflow for Windows PowerShell 5.1 that creates a shadow workspace snapshot, "
        "runs targeted ruff and pytest gates before reverting a bad patch via `/undo`, and safeguards `.env` "
        "and `.monika/hooks.yaml` against unintended writes."
    )
    return BenchmarkCase(
        context_key="autonomous_cli_workflow",
        category="coding",
        system_prompt=(
            "You are Monika's Autonomous CLI & DevOps Specialist. Respect Windows PowerShell 5.1 syntax (`;`), "
            "non-destructive rollback paths, and PermissionPolicy protections."
        ),
        user_prompt=prompt,
        stage_name="plan_architect",
        role_kwargs=dict(max_tokens=8192, thinking="medium"),
        context_summary=prompt,
    )


async def _case_autonomous_workspace_recovery(session: Any, settings: dict[str, Any], ex: Any) -> BenchmarkCase:
    prompt = (
        "Investigate a multi-wave coding mission rejected by the Dual-Gate Skeptic Evaluator due to missing "
        "verification evidence and an uncommitted parent WIP branch in `SubagentWorktree`. Outline the exact "
        "remediation loop, dirty-WIP sync option, and MAST failure modes prevented."
    )
    return BenchmarkCase(
        context_key="autonomous_workspace_recovery",
        category="coding",
        system_prompt=(
            "You are Monika's Senior Debugging & Recovery Engineer. Trace root causes, inspect git/worktree "
            "state, and satisfy Dual-Gate verification contracts cleanly."
        ),
        user_prompt=prompt,
        stage_name="code_reviewer",
        role_kwargs=dict(max_tokens=8192, thinking="high"),
        context_summary=prompt,
    )


__all__ = [
    "_case_autonomous_coding_repair",
    "_case_autonomous_cli_workflow",
    "_case_autonomous_multi_turn_research",
    "_case_autonomous_workspace_recovery",
]
