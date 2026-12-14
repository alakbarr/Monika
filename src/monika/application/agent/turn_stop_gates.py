# ==============================================================================
# File: agent/turn_stop_gates.py
# ==============================================================================

"""
Turn Stop Verification Gates & Financial Risk Invariant Verification.
Enforces deterministic safety checks before allowing the agent to exit a turn loop.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
import os
from typing import Any, Dict, List, Optional, Tuple

_CODE_FILE_EXTENSIONS = frozenset(
    {
        ".py",
        ".pyi",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".rs",
        ".go",
        ".mq5",
        ".mqh",
        ".sql",
        ".sh",
        ".ps1",
        ".c",
        ".cpp",
        ".cc",
        ".h",
        ".hpp",
        ".java",
        ".rb",
    }
)

logger = logging.getLogger("TradingAgent.Agent.TurnStopGates")


@dataclass
class StopGateContext:
    """Carries mutation and proposal context during turn execution."""

    turn_id: str
    mutated_files: List[str] = field(default_factory=list)
    has_unverified_file_edits: bool = False
    proposed_actions: List[Dict[str, Any]] = field(default_factory=list)
    has_unregistered_trade_proposals: bool = False
    pending_response: Optional[str] = None
    verification_commands_run: List[str] = field(default_factory=list)


class TradingRiskStopGate:
    """
    Deterministic gate ensuring no financial proposal or trading decision
    bypasses mandatory RiskGate and ApprovalHub registration.
    """

    _TRADE_INTENT_PATTERN = re.compile(
        r"\b(?:action:\s*['\"]?(?:buy|sell)|decision:\s*['\"]?(?:buy|sell)|place_order\b|close_position\b|execute_order\b|submitting (?:buy|sell) order|enter (?:long|short) position at \d)",
        re.IGNORECASE,
    )

    @classmethod
    def evaluate(cls, text: str, context: StopGateContext) -> Tuple[bool, Optional[str]]:
        """
        Evaluates whether the final response discusses placing trades without
        registering a formal pending proposal, and verifies proposal parameter integrity.
        """
        if not text and not context.proposed_actions:
            return True, None

        if context.has_unregistered_trade_proposals or (
            cls._TRADE_INTENT_PATTERN.search(text) and not context.proposed_actions
        ):
            return False, (
                "Financial Safety Invariant: You have articulated a trading action without registering "
                "it through 'propose_action' or RiskGate validation. You must formally submit "
                "the action proposal before concluding this turn."
            )

        if context.proposed_actions:
            for act in context.proposed_actions:
                if isinstance(act, dict) and act.get("action") in ("buy", "sell"):
                    entry = act.get("entry_price") or act.get("price")
                    sl = act.get("sl") or act.get("stop_loss")
                    tp = act.get("tp") or act.get("take_profit")
                    if entry is None or sl is None:
                        return False, (
                            f"Financial Safety Invariant: Action on {act.get('symbol')} "
                            "missing required entry price or Stop Loss."
                        )
                    try:
                        e_val, sl_val = float(entry), float(sl)
                    except ValueError, TypeError:
                        return False, (
                            f"Financial Safety Invariant: Action on {act.get('symbol')} "
                            "has unparseable price/SL values."
                        )
                    if e_val <= 0 or sl_val <= 0:
                        return False, (
                            f"Financial Safety Invariant: Proposed action on {act.get('symbol')} "
                            "has non-positive entry or Stop Loss value."
                        )
                    if abs(e_val - sl_val) <= 1e-6:
                        return False, (
                            f"Financial Safety Invariant: Proposed action on {act.get('symbol')} "
                            "has invalid SL distance (0 or equal to entry price)."
                        )
                    if act.get("action") == "buy" and sl_val >= e_val:
                        return False, (
                            f"Financial Safety Invariant: BUY proposal on {act.get('symbol')} "
                            f"has SL ({sl_val}) above or at entry ({e_val})."
                        )
                    if act.get("action") == "sell" and sl_val <= e_val:
                        return False, (
                            f"Financial Safety Invariant: SELL proposal on {act.get('symbol')} "
                            f"has SL ({sl_val}) below or at entry ({e_val})."
                        )

        return True, None


class CodeVerifyStopGate:
    """
    Gate ensuring that code mutations are syntactically verified before turn completion.
    """

    @classmethod
    def evaluate(cls, context: StopGateContext) -> Tuple[bool, Optional[str]]:
        code_files = [
            str(f)
            for f in (context.mutated_files or [])
            if os.path.splitext(str(f).strip())[1].lower() in _CODE_FILE_EXTENSIONS
        ]
        if code_files and (context.has_unverified_file_edits or not context.verification_commands_run):
            files_str = ", ".join(code_files[:3])
            return False, (
                f"Verification Invariant: Code file(s) ({files_str}) were modified during this turn without passing "
                "syntax/test verification. Run a verification command via `terminal` "
                "(e.g. `python -m py_compile`, `ruff check`, or `pytest`) or `execute_code` and ensure "
                "it succeeds (exit code 0) before concluding this turn."
            )
        return True, None


def apply_stop_gates(
    final_text: str,
    context: StopGateContext,
) -> Tuple[bool, Optional[str]]:
    """
    Runs all stop gates in priority sequence. Returns (can_proceed, nudge_message).
    """
    # 1. Trading risk check has highest priority
    can_stop, msg = TradingRiskStopGate.evaluate(final_text, context)
    if not can_stop:
        logger.warning(f"[TurnStopGates] TradingRiskStopGate intercepted stop: {msg}")
        return False, msg

    # 2. Code verification check
    can_stop, msg = CodeVerifyStopGate.evaluate(context)
    if not can_stop:
        logger.warning(f"[TurnStopGates] CodeVerifyStopGate intercepted stop: {msg}")
        return False, msg

    return True, None


MAX_STOP_GATE_RETRIES = 2


def get_active_todo_state(harness: Any) -> Optional[Any]:
    """Return active non-mock TodoListState on harness when items exist."""
    todo_state = getattr(harness, "todo_state", None)
    if todo_state is None or hasattr(todo_state, "assert_called"):
        return None
    if callable(getattr(todo_state, "has_items", None)) and todo_state.has_items() is True:
        return todo_state
    return None


def _stop_gate_retry_key(gate_name: str, reason: str) -> str:
    return f"{gate_name}:{reason[:120]}"


def is_stop_gate_retry_exhausted(harness: Any, gate_name: str, reason: str) -> bool:
    """Return True when the given gate rejection reason hit MAX_STOP_GATE_RETRIES."""
    counts = getattr(harness, "_stop_gate_retry_counts", None)
    if not isinstance(counts, dict):
        return False
    return int(counts.get(_stop_gate_retry_key(gate_name, reason), 0) or 0) >= MAX_STOP_GATE_RETRIES


def record_stop_gate_retry(harness: Any, gate_name: str, reason: str) -> None:
    """Increment per-reason stop-gate retry counter stored on harness."""
    key = _stop_gate_retry_key(gate_name, reason)
    try:
        counts = getattr(harness, "_stop_gate_retry_counts", None)
        if not isinstance(counts, dict):
            counts = {}
            setattr(harness, "_stop_gate_retry_counts", counts)
        counts[key] = int(counts.get(key, 0) or 0) + 1
    except Exception as exc:
        logger.debug("Skipping stop-gate retry counter persistence: %s", exc)


def resolve_stop_gate_retry(
    harness: Any,
    *,
    gate_name: str,
    reason: str,
    stage_name: str,
    turns: int,
    effective_max_turns: int,
    turns_added: int,
    emergency_recovery_turns_used: int,
    max_emergency_recovery_turns: int,
    current_messages: List[dict],
    diag_builder: Any,
    prompt_body: Optional[str] = None,
) -> Tuple[bool, bool, int]:
    """Handle per-reason retry limit, emergency turn grant, and nudge injection for a stop gate."""
    if is_stop_gate_retry_exhausted(harness, gate_name, reason):
        logger.warning(
            "[%s][AgentHarness] %s retry limit (%d) reached; failing closed.",
            stage_name,
            gate_name,
            MAX_STOP_GATE_RETRIES,
        )
        return True, False, turns_added
    current_effective_max = effective_max_turns + turns_added
    if turns >= current_effective_max and (emergency_recovery_turns_used + turns_added) < max_emergency_recovery_turns:
        turns_added += 1
        current_effective_max += 1
    if turns < current_effective_max:
        record_stop_gate_retry(harness, gate_name, reason)
        diag = diag_builder(
            turn_number=turns,
            gate_name=gate_name,
            reason=reason,
            remaining_turns=max(1, current_effective_max - turns),
        )
        logger.info("[%s][AgentHarness] %s intercepted: %s", stage_name, gate_name, reason)
        lead = prompt_body if prompt_body is not None else reason
        current_messages.append({"role": "user", "content": f"{lead}\n\n{diag.format_directive()}"})
        return False, True, turns_added
    return False, False, turns_added
