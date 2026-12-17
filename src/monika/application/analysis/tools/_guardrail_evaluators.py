# ==============================================================================
# File: analysis/tools/_guardrail_evaluators.py
# ==============================================================================

"""
Internal guardrail classes (CategoryTurnCapGuard, DenialCircuitBreakerGuard,
ReadBeforeMutateGuard, PlanModeGuard) and ToolGuardrailController evaluation helpers.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from monika.core.security.tool_classification import unwrap_deferred_tool_call

if TYPE_CHECKING:
    from monika.application.analysis.tools.tool_guardrails import (
        GuardrailVerdict,
        ToolGuardrailController,
    )

logger = logging.getLogger("TradingAgent.ToolGuardrails")


def _verdict(
    *,
    allowed: bool,
    guard_name: str,
    reason: str,
    action: str = "allow",
    suggested_fix: Optional[str] = None,
    modified_args: Optional[Dict[str, Any]] = None,
) -> GuardrailVerdict:
    from monika.application.analysis.tools.tool_guardrails import GuardrailVerdict

    return GuardrailVerdict(
        allowed=allowed,
        guard_name=guard_name,
        reason=reason,
        action=action,
        suggested_fix=suggested_fix,
        modified_args=modified_args,
    )


class CategoryTurnCapGuard:
    """Membatasi frekuensi pemanggilan tool per kategori dalam satu giliran."""

    def __init__(self, caps: Optional[Dict[str, int]] = None):
        self.caps = caps or {
            "macro": 15,
            "news": 15,
            "sentiment": 15,
            "technical": 25,
            "order": 10,
        }
        self._category_counts: Dict[str, int] = {k: 0 for k in self.caps}

    def _get_category(self, tool_name: str) -> Optional[str]:
        from monika.application.analysis.tools.tool_guardrails import TOOL_CATEGORIES

        for cat, tools in TOOL_CATEGORIES.items():
            if tool_name in tools:
                return cat
        return None

    def evaluate(self, tool_name: str) -> GuardrailVerdict:
        cat = self._get_category(tool_name)
        if cat and cat in self.caps:
            current = self._category_counts.get(cat, 0)
            max_allowed = self.caps[cat]
            if current >= max_allowed:
                return _verdict(
                    allowed=False,
                    guard_name="CategoryTurnCapGuard",
                    reason=f"Turn quota exceeded for '{cat}' tools ({current}/{max_allowed}). Proceed to synthesis.",
                    action="suppress",
                )
        return _verdict(allowed=True, guard_name="CategoryTurnCapGuard", reason="OK")

    def record_call(self, tool_name: str) -> None:
        cat = self._get_category(tool_name)
        if cat and cat in self._category_counts:
            self._category_counts[cat] = self._category_counts.get(cat, 0) + 1

    def reset(self) -> None:
        for k in self._category_counts:
            self._category_counts[k] = 0


class DenialCircuitBreakerGuard:
    """
    Tracks consecutive rejections or guardrail denials within a cycle.
    If the agent triggers threshold (default: 3) consecutive rejections without an advancing successful step,
    it trips the circuit breaker to force a WAIT decision and prevent oscillation.
    """

    def __init__(self, threshold: int = 3):
        self.threshold = threshold
        self._consecutive_denials: int = 0
        self._is_tripped: bool = False

    def evaluate(self, tool_name: str, args: Optional[Dict[str, Any]] = None, stage_name: str = "") -> GuardrailVerdict:
        if self._is_tripped:
            from monika.core.primitives.constants import ASSET_SUBMISSION_TOOLS, FUNDAMENTAL_SUBMISSION_TOOLS

            if tool_name in FUNDAMENTAL_SUBMISSION_TOOLS:
                return _verdict(
                    allowed=True,
                    guard_name="DenialCircuitBreakerGuard",
                    reason="Terminal fundamental submission allowed to conclude cycle",
                )
            if tool_name in ASSET_SUBMISSION_TOOLS:
                decision = str((args or {}).get("decision", "")).strip().lower()
                if decision == "wait":
                    return _verdict(
                        allowed=True,
                        guard_name="DenialCircuitBreakerGuard",
                        reason="Terminal WAIT submission allowed to conclude cycle safely",
                    )
            stage_low = (stage_name or "").lower()
            is_fundamental_stage = "fundamental" in stage_low or "stage1" in stage_low or "stage_1" in stage_low
            fix_msg = (
                "Conclude analysis cycle and call 'submit_fundamental_brief'."
                if is_fundamental_stage
                else "Conclude analysis cycle and submit WAIT verdict."
            )
            tail_msg = (
                "Finalize analysis by calling 'submit_fundamental_brief'."
                if is_fundamental_stage
                else "Finalize analysis with WAIT verdict."
            )
            return _verdict(
                allowed=False,
                guard_name="DenialCircuitBreakerGuard",
                reason=(
                    f"Circuit breaker tripped after {self.threshold} consecutive denials/rejections. "
                    f"Further tool calls for '{tool_name}' are blocked. {tail_msg}"
                ),
                action="reject",
                suggested_fix=fix_msg,
            )
        return _verdict(allowed=True, guard_name="DenialCircuitBreakerGuard", reason="OK")

    def record_denial(self) -> bool:
        """Record a denial/rejection event. Returns True if breaker just tripped."""
        self._consecutive_denials += 1
        if self._consecutive_denials >= self.threshold:
            self._is_tripped = True
            logger.warning(
                f"[DenialCircuitBreakerGuard] Tripped: {self._consecutive_denials} consecutive rejections reached."
            )
            return True
        return False

    def record_success(self) -> None:
        """Reset consecutive denials upon successful action."""
        self._consecutive_denials = 0

    def reset(self) -> None:
        self._consecutive_denials = 0
        self._is_tripped = False


_HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]{4,}")
_LINE_COL_RE = re.compile(r"(?:\bline\s+\d+|:\d+(?::\d+)?\b)")
_NUM_NOISE_RE = re.compile(r"\b\d+(?:\.\d+)?s\b")
_WS_RE = re.compile(r"\s+")


class TransientToolErrorBudget:
    """Soft per-signature retry budget preventing session lockout during legitimate debugging."""

    def __init__(self, max_identical_errors: int = 2):
        self.max_identical_errors = max(1, int(max_identical_errors))
        self._error_counts: Dict[str, int] = {}
        self._error_sig_counts: Dict[Tuple[str, str], int] = {}
        self._max_repeated_error_sig_count: int = 0

    @property
    def max_repeated_error_signature_count(self) -> int:
        return self._max_repeated_error_sig_count

    @staticmethod
    def _sig(tool_name: str, args: Optional[Dict[str, Any]]) -> str:
        raw = json.dumps({"t": tool_name, "a": args or {}}, sort_keys=True, default=str)
        return raw[:400]

    @staticmethod
    def extract_target_key(tool_name: str, args: Optional[Dict[str, Any]]) -> str:
        """Canonicalize failing target (filepath, shell command, or tool name) across cycles."""
        t_clean = (tool_name or "").strip().lower()
        arg_map = args if isinstance(args, dict) else {}
        if t_clean in ("terminal", "execute_code", "run_saved_script", "terminal_interactive_send"):
            cmd = str(arg_map.get("command") or arg_map.get("cmd") or arg_map.get("input_text") or t_clean).strip()
            return f"{t_clean}:{_WS_RE.sub(' ', cmd)[:140]}"
        for key in ("path", "filepath", "file_path", "target_path", "target_file", "file", "symbol"):
            val = arg_map.get(key)
            if isinstance(val, str) and val.strip():
                norm = os.path.normcase(os.path.normpath(val.strip())).replace("\\", "/")
                return f"{t_clean}:{norm[:140]}"
        return t_clean

    @staticmethod
    def normalize_error_signature(error_output: Any) -> str:
        """Normalize volatile error text (memory addresses, line offsets, timings) into a stable signature."""
        txt = ""
        if isinstance(error_output, dict):
            txt = str(
                error_output.get("stderr") or error_output.get("error") or error_output.get("message") or error_output
            )
        else:
            raw = str(error_output or "")
            stripped = raw.strip()
            if stripped.startswith("{"):
                try:
                    parsed = json.loads(stripped)
                except ValueError, TypeError:
                    parsed = None
                if isinstance(parsed, dict):
                    txt = str(parsed.get("stderr") or parsed.get("error") or parsed.get("message") or raw)
                else:
                    txt = raw
            else:
                txt = raw
        lines = [ln.strip() for ln in txt.splitlines() if ln.strip() and not ln.strip().startswith("[SELF-DIAGNOSIS")]
        core = "\n".join(lines[-4:]) if lines else txt
        core = _HEX_ADDR_RE.sub("0xADDR", core)
        core = _LINE_COL_RE.sub(":LINE", core)
        core = _NUM_NOISE_RE.sub("Ns", core)
        return _WS_RE.sub(" ", core).strip().lower()[:180]

    def record_error(self, tool_name: str, args: Optional[Dict[str, Any]] = None) -> tuple[int, Optional[str]]:
        """Record a non-security transient/debug tool failure and emit diagnostic guidance on repeats."""
        key = self._sig(tool_name, args)
        count = self._error_counts.get(key, 0) + 1
        self._error_counts[key] = count
        if count >= self.max_identical_errors:
            return (
                count,
                f"[TransientToolErrorBudget] Tool '{tool_name}' failed {count}x with identical inputs; "
                "switch diagnostic approach, inspect runtime state, or alter parameters.",
            )
        return count, None

    def record_error_signature(
        self,
        tool_name: str,
        args: Optional[Dict[str, Any]],
        error_output: Any,
    ) -> tuple[int, Optional[str]]:
        """Track `(target_key, normalized_error_signature)` across edit/test cycles."""
        target_key = self.extract_target_key(tool_name, args)
        err_sig = self.normalize_error_signature(error_output)
        if not err_sig:
            return 0, None
        sig_key = (target_key, err_sig)
        count = self._error_sig_counts.get(sig_key, 0) + 1
        self._error_sig_counts[sig_key] = count
        if count > self._max_repeated_error_sig_count:
            self._max_repeated_error_sig_count = count
        if count >= 3:
            return (
                count,
                f"Identical failure repeated {count}x on target '{target_key}' ({err_sig[:100]}). "
                "Stop making incremental tweaks: diagnose root cause, re-read failing code/tests, or pivot strategy.",
            )
        return count, None

    def clear_target_error_signatures(self, tool_name: str, args: Optional[Dict[str, Any]] = None) -> None:
        """Reset error-signature streaks once the failing command/target succeeds."""
        target_key = self.extract_target_key(tool_name, args)
        removed = False
        for key in [k for k in self._error_sig_counts if k[0] == target_key]:
            del self._error_sig_counts[key]
            removed = True
        if removed:
            self._max_repeated_error_sig_count = max(self._error_sig_counts.values(), default=0)

    def count_for(self, tool_name: str, args: Optional[Dict[str, Any]] = None) -> int:
        return self._error_counts.get(self._sig(tool_name, args), 0)

    def reset(self) -> None:
        self._error_counts.clear()
        self._error_sig_counts.clear()
        self._max_repeated_error_sig_count = 0


class ReadBeforeMutateGuard:
    """
    Enforces that existing files must be observed/read before being modified in the current session.
    Eliminates ungrounded code and configuration mutation hallucinations.
    """

    MUTATION_TOOLS: Set[str] = {
        "write_file",
        "patch_file",
        "edit_file",
        "modify_file",
        "patch_source_file",
        "write_source_file",
        "apply_file_patch",
        "create_file",
        "patch",
    }

    READ_TOOLS: Set[str] = {
        "read_file",
        "view_file",
        "get_source_code",
        "read_source_file",
        "inspect_file",
    }

    def __init__(self):
        self.observed_paths: Set[str] = set()

    def record_read(self, path: str) -> None:
        """Record path read and sync with FilePatchEngine observation tracker."""
        if not path:
            return
        norm = os.path.normcase(os.path.abspath(str(path)))
        self.observed_paths.add(norm)
        try:
            from monika.application.analysis.tools.file_patch_engine import record_file_observation

            record_file_observation(norm)
        except Exception as exc:
            logger.debug("Record file observation skipped for guardrail: %s", exc)

    def evaluate(self, tool_name: str, args: Dict[str, Any]) -> GuardrailVerdict:
        if tool_name not in self.MUTATION_TOOLS:
            return _verdict(allowed=True, guard_name="ReadBeforeMutateGuard", reason="OK")

        target_paths: List[str] = []
        if tool_name == "apply_file_patch":
            patch_text = str(args.get("patch_text") or "")
            if not patch_text.strip():
                return _verdict(
                    allowed=False,
                    guard_name="ReadBeforeMutateGuard",
                    reason="Mechanical Invariant Rejection: Tool 'apply_file_patch' requires non-empty 'patch_text'.",
                    action="reject",
                    suggested_fix="Provide valid unified patch text.",
                )
            from monika.application.analysis.tools.file_patch_engine import V4APatchParser

            try:
                parsed_ops = V4APatchParser.parse(patch_text)
                target_paths = [op.path for op in parsed_ops if op.path]
                if not target_paths:
                    return _verdict(
                        allowed=False,
                        guard_name="ReadBeforeMutateGuard",
                        reason="Mechanical Invariant Rejection: No target file paths found in patch_text.",
                        action="reject",
                        suggested_fix="Ensure patch header contains valid file paths.",
                    )
            except Exception as e:
                return _verdict(
                    allowed=False,
                    guard_name="ReadBeforeMutateGuard",
                    reason=f"Mechanical Invariant Rejection: Invalid patch format ({e}).",
                    action="reject",
                    suggested_fix="Ensure patch adheres to unified patch format.",
                )
        else:
            raw_path = (
                args.get("path")
                or args.get("Path")
                or args.get("file_path")
                or args.get("filepath")
                or args.get("target_file")
                or args.get("filename")
                or args.get("file")
            )
            if not raw_path or not str(raw_path).strip():
                return _verdict(
                    allowed=False,
                    guard_name="ReadBeforeMutateGuard",
                    reason=f"Mechanical Invariant Rejection: Tool '{tool_name}' requires a valid target file path parameter.",
                    action="reject",
                    suggested_fix=f"Specify target file path in arguments for '{tool_name}'.",
                )
            target_paths = [str(raw_path).strip()]

        for tp in target_paths:
            norm = os.path.normcase(os.path.abspath(tp))
            if not os.path.exists(norm):
                continue

            if norm not in self.observed_paths:
                return _verdict(
                    allowed=False,
                    guard_name="ReadBeforeMutateGuard",
                    reason=(
                        f"[READ-BEFORE-MUTATE VIOLATION]: File '{tp}' exists on disk but has not been read "
                        f"in this session. You must call read_file or view_file before editing it."
                    ),
                    action="reject",
                    suggested_fix=f"Call read_file on '{tp}' first to verify existing content before modifying.",
                )

        return _verdict(allowed=True, guard_name="ReadBeforeMutateGuard", reason="OK")

    def validate_mutation(self, tool_name: str, args: Dict[str, Any]) -> GuardrailVerdict:
        """Alias for evaluate to provide direct, expressive guard checking."""
        return self.evaluate(tool_name, args)

    def reset(self) -> None:
        self.observed_paths.clear()


class PlanModeGuard:
    """
    Enforces that only exploration, read-only inspection, and analytical calculation tools
    execute when Plan Mode is active.
    """

    def __init__(self):
        self.is_plan_mode: bool = False

    def evaluate(
        self, tool_name: str, args: Dict[str, Any], context: Optional[Dict[str, Any]] = None
    ) -> GuardrailVerdict:
        from monika.core.security.tool_classification import (
            PLAN_MODE_EXTRA_TOOLS,
            PLAN_MODE_READONLY_TOOLS,
            is_in_plan_mode,
        )

        ctx_plan = is_in_plan_mode(context)
        if ctx_plan is False and not self.is_plan_mode:
            return _verdict(allowed=True, guard_name="PlanModeGuard", reason="Plan Mode disabled in context")
        effective_plan = self.is_plan_mode or (ctx_plan is True)
        if not effective_plan:
            return _verdict(allowed=True, guard_name="PlanModeGuard", reason="Plan Mode inactive")

        eff_tool, _ = unwrap_deferred_tool_call(tool_name, args)
        if eff_tool in PLAN_MODE_EXTRA_TOOLS or eff_tool in PLAN_MODE_READONLY_TOOLS:
            return _verdict(
                allowed=True, guard_name="PlanModeGuard", reason="Plan Mode control or read-only tool allowed"
            )

        if any(
            eff_tool.startswith(p)
            for p in (
                "get_",
                "fetch_",
                "list_",
                "inspect_",
                "search_",
                "view_",
                "read_",
                "check_",
                "git_status",
                "git_diff",
                "git_log",
            )
        ):
            return _verdict(allowed=True, guard_name="PlanModeGuard", reason="Read-only tool allowed in Plan Mode")

        if any(
            eff_tool.startswith(p)
            for p in (
                "calculate_",
                "calc_",
                "eval_",
                "simulate_",
                "validate_",
                "estimate_",
                "derive_",
            )
        ):
            return _verdict(
                allowed=True, guard_name="PlanModeGuard", reason="Analytical calculation tool allowed in Plan Mode"
            )

        return _verdict(
            allowed=False,
            guard_name="PlanModeGuard",
            reason=(
                f"Plan Mode Violation: Tool '{eff_tool}' performs system mutations or executes actions with side-effects. "
                f"While Plan Mode is active, only exploration, read-only inspection, and analytical calculations are permitted. "
                f"Please formulate your plan, call 'propose_plan', and obtain user approval to exit plan mode before executing mutations."
            ),
            action="reject",
            suggested_fix="Formulate plan or request plan mode exit before calling mutation tools.",
        )


def validate_controller_tool_call(
    controller: ToolGuardrailController,
    tool_name: str,
    args: Dict[str, Any],
    context: Optional[Dict[str, Any]] = None,
) -> GuardrailVerdict:
    """Sequential validation of tool call across all guards on ToolGuardrailController."""
    from monika.application.analysis.tools.tool_guardrails import (
        DATABASE_IMMUTABLE_TABLES,
        ToolCallSignature,
    )

    eff_name, eff_args = unwrap_deferred_tool_call(tool_name, args)
    stage_name = str((context or {}).get("stage_name") or "") if isinstance(context, dict) else ""
    v_breaker = controller.denial_breaker.evaluate(eff_name, args=eff_args, stage_name=stage_name)
    if not v_breaker.allowed:
        logger.warning(f"[Guardrails] BLOCKED by {v_breaker.guard_name}: {v_breaker.reason}")
        return v_breaker

    v_plan = controller.plan_mode.evaluate(eff_name, eff_args, context)
    if not v_plan.allowed:
        logger.warning(f"[Guardrails] BLOCKED by {v_plan.guard_name}: {v_plan.reason}")
        return v_plan

    if eff_name in ("inspect_database_schema", "read_database_records"):
        if context is None or not context.get("is_admin", False):
            return _verdict(
                allowed=False,
                guard_name="AdminOnlyGuard",
                reason=f"Tool '{eff_name}' is strictly restricted to Admin.",
                action="reject",
            )

    if eff_name == "propose_action":
        action_type = eff_args.get("action_type")
        params = eff_args.get("params") or {}
        if action_type == "db_mutation":
            if context is None or not context.get("is_admin", False):
                return _verdict(
                    allowed=False,
                    guard_name="AdminOnlyGuard",
                    reason="Database mutation proposals are strictly restricted to Admin.",
                    action="reject",
                )
            table_name = str(params.get("table_name", "")).strip().lower()
            op = str(params.get("operation", "")).strip().lower()
            if table_name in DATABASE_IMMUTABLE_TABLES:
                return _verdict(
                    allowed=False,
                    guard_name="ImmutableTableGuard",
                    reason=f"Table '{table_name}' is an immutable audit trail and cannot be modified or deleted.",
                    action="reject",
                )
            if op not in ("insert", "update", "delete"):
                return _verdict(
                    allowed=False,
                    guard_name="ValidOperationGuard",
                    reason=f"Unsupported database operation '{op}'. Supported: insert, update, delete.",
                    action="reject",
                )
            if op in ("update", "delete") and not params.get("target_id"):
                return _verdict(
                    allowed=False,
                    guard_name="TargetIdRequiredGuard",
                    reason=f"Operation '{op}' on table '{table_name}' requires explicit 'target_id'.",
                    action="reject",
                )

    v_risk = controller.monotonic_risk.evaluate(eff_name, eff_args, context)
    if not v_risk.allowed:
        logger.warning(f"[Guardrails] BLOCKED by {v_risk.guard_name}: {v_risk.reason}")
        return v_risk

    v_cap = controller.category_turn_cap.evaluate(eff_name)
    if not v_cap.allowed:
        logger.warning(f"[Guardrails] BLOCKED by {v_cap.guard_name}: {v_cap.reason}")
        return v_cap

    v_read = controller.read_before_act.evaluate(eff_name, eff_args, context)
    if not v_read.allowed:
        logger.warning(f"[Guardrails] BLOCKED by {v_read.guard_name}: {v_read.reason}")
        return v_read

    v_size = controller.mandatory_sizing.evaluate(eff_name, eff_args, context)
    if not v_size.allowed:
        logger.warning(f"[Guardrails] BLOCKED by {v_size.guard_name}: {v_size.reason}")
        return v_size

    sig = ToolCallSignature.compute(eff_name, eff_args)
    v_osc = controller.anti_oscillation.evaluate(sig, eff_name)
    if not v_osc.allowed:
        logger.warning(f"[Guardrails] SUPPRESSED by {v_osc.guard_name}: {v_osc.reason}")
        return v_osc

    v_mutate = controller.read_before_mutate.evaluate(eff_name, eff_args)
    if not v_mutate.allowed:
        logger.warning(f"[Guardrails] BLOCKED by {v_mutate.guard_name}: {v_mutate.reason}")
        return v_mutate

    return _verdict(allowed=True, guard_name="AllGuards", reason="Passed all guardrails")


def record_controller_tool_call(
    controller: ToolGuardrailController,
    tool_name: str,
    args: Dict[str, Any],
    result: Any = None,
) -> None:
    """Record tool execution on ToolGuardrailController guards."""
    from monika.application.analysis.tools.tool_guardrails import ToolCallSignature

    eff_name, eff_args = unwrap_deferred_tool_call(tool_name, args)
    sig = ToolCallSignature.compute(eff_name, eff_args)
    controller.anti_oscillation.record(sig)
    controller.read_before_act.record_call(eff_name)
    controller.category_turn_cap.record_call(eff_name)

    if eff_name in controller.read_before_mutate.READ_TOOLS or eff_name in controller.read_before_mutate.MUTATION_TOOLS:
        if eff_name == "apply_file_patch":
            patch_text = str(eff_args.get("patch_text") or "")
            if patch_text.strip():
                from monika.application.analysis.tools.file_patch_engine import V4APatchParser

                try:
                    parsed_ops = V4APatchParser.parse(patch_text)
                    for op in parsed_ops:
                        if op.path:
                            controller.read_before_mutate.record_read(str(op.path))
                except Exception as exc:
                    logger.debug("Read-before-mutate patch tracking skipped: %s", exc)
        else:
            raw_path = (
                eff_args.get("path")
                or eff_args.get("Path")
                or eff_args.get("file_path")
                or eff_args.get("filepath")
                or eff_args.get("target_file")
                or eff_args.get("filename")
                or eff_args.get("file")
            )
            if raw_path:
                controller.read_before_mutate.record_read(str(raw_path))
