# ==============================================================================
# File: application/evals/harness_audit.py
# ==============================================================================

"""
Hermetic Agent-Harness Audit Suite.

Measures safety, verification, routing, prompt, and delegation invariants without
LLM calls, network access, a database, or broker connectivity.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from typing import Awaitable, Callable, List

from monika.application.evals.audit_e2e_core import (
    _check_coding_lsp_terminal_e2e,
    _check_cua_desktop_browser_e2e,
    _check_trading_riskgate_e2e,
)
from monika.application.evals.audit_e2e_extended import (
    _check_gateway_cron_capability_e2e,
    _check_small_free_model_parity_e2e,
    _check_subagent_delegation_e2e,
)
from monika.application.evals.audit_models import (
    AUDIT_VERSION,
    AuditReport,
    AuditResult,
    count_macro_duplicate_headers,
    has_macro_duplication,
)
from monika.application.evals.audit_unit_checks import (
    _check_chat_memory_budget,
    _check_delegation_success_truth,
    _check_file_tools_exposed,
    _check_ledger_proposal_integrity,
    _check_ledger_symbolless_evidence,
    _check_mcp_write_approval,
    _check_prompt_macro_duplicate,
    _check_prompt_static_prefix_stable,
    _check_router_coding_intent,
    _check_router_multidomain_bounded,
    _check_skill_index_core,
    _check_terminal_secret_path,
)
from monika.application.evals.audit_wiring_checks import (
    _check_wiring_block4_scaffold_delivery,
    _check_wiring_canonical_task_roles_src,
    _check_wiring_chat_streaming_and_cli_identity,
    _check_wiring_coding_engineering_dual_gate,
    _check_wiring_compact_free_prompt_compilation,
    _check_wiring_cua_skills_isolation,
    _check_wiring_delegate_worktree_isolation,
    _check_wiring_durable_tree_session_surface,
    _check_wiring_has_sl_and_sizing_gate,
    _check_wiring_mast_14_taxonomy_telemetry,
    _check_wiring_permission_policy_ssot,
    _check_wiring_post_edit_diagnostics_bounded,
    _check_wiring_process_tree_confinement,
    _check_wiring_shadow_git_workspace_snapshot,
    _check_wiring_shared_harness_singleton_di,
    _check_wiring_unified_25_hooks_and_project_loader,
    _check_wiring_unified_spill_and_compaction_ssot,
    _check_wiring_worktree_dirty_and_session_recall,
)
from monika.application.evals.mast_telemetry import get_mast_telemetry_collector

CHECKS: tuple[Callable[[], Awaitable[AuditResult]], ...] = (
    _check_ledger_proposal_integrity,
    _check_ledger_symbolless_evidence,
    _check_file_tools_exposed,
    _check_router_coding_intent,
    _check_router_multidomain_bounded,
    _check_prompt_macro_duplicate,
    _check_prompt_static_prefix_stable,
    _check_skill_index_core,
    _check_chat_memory_budget,
    _check_delegation_success_truth,
    _check_mcp_write_approval,
    _check_terminal_secret_path,
    _check_trading_riskgate_e2e,
    _check_coding_lsp_terminal_e2e,
    _check_cua_desktop_browser_e2e,
    _check_small_free_model_parity_e2e,
    _check_subagent_delegation_e2e,
    _check_gateway_cron_capability_e2e,
)

WIRING_CHECKS: tuple[Callable[[], Awaitable[AuditResult]], ...] = (
    _check_wiring_has_sl_and_sizing_gate,
    _check_wiring_delegate_worktree_isolation,
    _check_wiring_cua_skills_isolation,
    _check_wiring_chat_streaming_and_cli_identity,
    _check_wiring_block4_scaffold_delivery,
    _check_wiring_canonical_task_roles_src,
    _check_wiring_compact_free_prompt_compilation,
    _check_wiring_shared_harness_singleton_di,
    _check_wiring_permission_policy_ssot,
    _check_wiring_process_tree_confinement,
    _check_wiring_durable_tree_session_surface,
    _check_wiring_unified_spill_and_compaction_ssot,
    _check_wiring_coding_engineering_dual_gate,
    _check_wiring_shadow_git_workspace_snapshot,
    _check_wiring_post_edit_diagnostics_bounded,
    _check_wiring_unified_25_hooks_and_project_loader,
    _check_wiring_worktree_dirty_and_session_recall,
    _check_wiring_mast_14_taxonomy_telemetry,
)


async def _run_check_list(checks: tuple[Callable[[], Awaitable[AuditResult]], ...]) -> AuditReport:
    from monika.application.bootstrap import ensure_risk_ports_registered

    ensure_risk_ports_registered()
    started = time.monotonic()
    results: List[AuditResult] = []
    for check in checks:
        try:
            result = await check()
        except Exception as exc:  # audit must never abort mid-suite; failures are data
            result = AuditResult(
                check_id=getattr(check, "__name__", "unknown").removeprefix("_check_"),
                title="Check raised an exception",
                passed=False,
                detail=f"{type(exc).__name__}: {exc}",
                metrics={"error": type(exc).__name__},
            )
        results.append(result)
    elapsed_ms = round((time.monotonic() - started) * 1000.0, 2)
    return AuditReport(
        generated_at=datetime.now(timezone.utc).isoformat(),
        duration_ms=elapsed_ms,
        checks=results,
        mast_telemetry=get_mast_telemetry_collector().summarize(),
    )


async def run_harness_audit() -> AuditReport:
    """Runs every core invariant probe and returns a deterministic, serializable report."""
    return await _run_check_list(CHECKS)


async def run_wiring_audit() -> AuditReport:
    """Run all runtime wiring and capability probes."""
    return await _run_check_list(WIRING_CHECKS)


async def run_full_harness_audit() -> AuditReport:
    """Run all 18 core invariant probes together with all runtime wiring probes."""
    return await _run_check_list(CHECKS + WIRING_CHECKS)


async def run_sandboxed_evals_audit() -> AuditReport:
    """Run all 8 real sandboxed execution scenarios, MAST-14 gate, and Probes 1-28."""
    from monika.application.evals.sandboxed_agent_evals import run_sandboxed_agent_evals, to_audit_report

    return to_audit_report(await run_sandboxed_agent_evals())


def report_to_json(report: AuditReport) -> str:
    """Serializes an audit report for CI artifacts without leaking non-JSON values."""
    return json.dumps(report.to_dict(), indent=2, sort_keys=True, default=str)


def run_harness_audit_sync() -> AuditReport:
    """Convenience entry point for CLI scripts and synchronous callers."""
    return asyncio.run(run_harness_audit())


def run_wiring_audit_sync() -> AuditReport:
    """Synchronous entry point for non-stub wiring probes."""
    return asyncio.run(run_wiring_audit())


def run_full_harness_audit_sync() -> AuditReport:
    """Synchronous entry point combining core 18 checks and extended wiring checks."""
    return asyncio.run(run_full_harness_audit())


__all__ = [
    "AUDIT_VERSION",
    "AuditReport",
    "AuditResult",
    "CHECKS",
    "WIRING_CHECKS",
    "count_macro_duplicate_headers",
    "has_macro_duplication",
    "report_to_json",
    "run_full_harness_audit",
    "run_full_harness_audit_sync",
    "run_harness_audit",
    "run_harness_audit_sync",
    "run_sandboxed_evals_audit",
    "run_wiring_audit",
    "run_wiring_audit_sync",
]
