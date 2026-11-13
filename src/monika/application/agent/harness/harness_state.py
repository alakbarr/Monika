"""
Typed state machine and phase models for autonomous agent harness loop.
Enforces loop invariants, phase actions, and structured execution lifecycle.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Set


STEERING_PRIORITY_ORDER: Dict[str, int] = {
    "estop": 0,
    "steering": 1,
    "operator": 1,
    "cron": 2,
    "team": 3,
}


class PhaseAction(Enum):
    CONTINUE = "continue"  # Proceed to next phase or next turn
    RETRY = "retry"  # Retry current phase with backoff
    COMPACT = "compact"  # Trigger context compaction, then retry
    BREAK = "break"  # Exit loop successfully (agent completed work)
    ERROR = "error"  # Exit loop on fatal unrecoverable error


@dataclass
class SteeringMessage:
    """External steering directive or follow-up instruction injected into active harness loop."""

    content: str
    sender: str = "operator"
    timestamp: float = field(default_factory=lambda: datetime.now(timezone.utc).timestamp())
    mode: str = "immediate"  # 'immediate' (drains next turn) or 'follow_up' (drains after completion)
    source_channel: str = "steering"  # 'estop' | 'steering' | 'cron' | 'team'
    priority: Optional[int] = None

    def resolved_priority(self) -> int:
        if self.priority is not None:
            return self.priority
        return STEERING_PRIORITY_ORDER.get(self.source_channel.lower(), 1)


@dataclass
class PhaseVerdict:
    """Result of executing a single turn phase in the harness loop."""

    action: PhaseAction
    messages: Optional[List[dict]] = None
    tool_results: Optional[List[dict]] = None
    response: Optional[dict] = None
    error: Optional[Exception] = None
    nudge_text: Optional[str] = None


@dataclass
class HarnessState:
    """Complete mutable state for one execution of the AgentHarness."""

    messages: List[dict] = field(default_factory=list)
    system_prompt: Any = ""
    turn_count: int = 0
    max_turns: int = 15
    step_count: int = 0
    max_steps_per_turn: int = 20
    turn_cost_usd: float = 0.0
    max_turn_cost_usd: Optional[float] = 0.35
    max_turn_wall_clock_seconds: Optional[float] = 45.0
    domain_profile: str = "trading"
    active_phase: str = "idle"  # 'idle', 'maintenance', 'running'
    total_input_tokens: int = 0
    total_output_tokens: int = 0
    total_cached_tokens: int = 0
    total_thinking_tokens: int = 0
    total_cost_usd: float = 0.0
    tool_call_hashes: Set[str] = field(default_factory=set)
    cycle_id: str = ""
    stage_name: str = "unknown"
    is_paid: bool = False

    # Budget & resource tracking
    budget_remaining_usd: float = 1.0
    context_usage_pct: float = 0.0

    # Error tracking
    consecutive_errors: int = 0
    max_consecutive_errors: int = 3

    # Dual-queue steering & safety guards
    steering_queue: List[SteeringMessage] = field(default_factory=list)
    follow_up_queue: List[SteeringMessage] = field(default_factory=list)
    length_truncated: bool = False
    _idle_event: Optional[asyncio.Event] = field(default=None, init=False, repr=False)

    def _ensure_idle_event(self) -> asyncio.Event:
        if self._idle_event is None:
            self._idle_event = asyncio.Event()
            if self.active_phase == "idle":
                self._idle_event.set()
        return self._idle_event

    def mark_running(self) -> None:
        self.active_phase = "running"
        if self._idle_event is not None:
            self._idle_event.clear()

    def mark_idle(self) -> None:
        self.active_phase = "idle"
        if self._idle_event is not None:
            self._idle_event.set()

    async def when_idle(self, timeout: Optional[float] = None) -> bool:
        """Await until the harness transitions back to idle and queues are idle."""
        if self.active_phase == "idle" and not self.steering_queue and not self.follow_up_queue:
            return True
        ev = self._ensure_idle_event()
        if timeout is not None:
            try:
                await asyncio.wait_for(ev.wait(), timeout=timeout)
                return True
            except asyncio.TimeoutError:
                return False
        await ev.wait()
        return True

    def enqueue_steering(self, message: SteeringMessage) -> None:
        """Enqueue an incoming steering or follow-up directive in priority order (ESTOP > STEERING > CRON > TEAM)."""
        target = self.follow_up_queue if message.mode == "follow_up" else self.steering_queue
        target.append(message)
        target.sort(key=lambda m: (m.resolved_priority(), m.timestamp))

    def drain_steering(self) -> List[SteeringMessage]:
        """Drain and clear all pending immediate steering messages."""
        msgs = list(self.steering_queue)
        self.steering_queue.clear()
        return msgs

    def drain_follow_up(self) -> List[SteeringMessage]:
        """Drain and clear all pending follow-up messages."""
        msgs = list(self.follow_up_queue)
        self.follow_up_queue.clear()
        return msgs

    def record_tokens(
        self,
        input_tokens: int = 0,
        output_tokens: int = 0,
        cached_tokens: int = 0,
        thinking_tokens: int = 0,
    ) -> None:
        """Accumulate token telemetry across loop turns."""
        self.total_input_tokens += max(0, input_tokens)
        self.total_output_tokens += max(0, output_tokens)
        self.total_cached_tokens += max(0, cached_tokens)
        self.total_thinking_tokens += max(0, thinking_tokens)

    def record_error(self) -> None:
        """Increment consecutive error counter."""
        self.consecutive_errors += 1

    def reset_errors(self) -> None:
        """Reset error counter on successful turn."""
        self.consecutive_errors = 0

    def can_retry_error(self) -> bool:
        """Check if consecutive error limit has not been reached."""
        return self.consecutive_errors < self.max_consecutive_errors

    def is_turn_limit_reached(self) -> bool:
        """Check if max allowed turns have been consumed."""
        return self.turn_count >= self.max_turns


def _enforce_role_alternation(messages: List[dict]) -> List[dict]:
    """Repair message sequences to maintain strict role alternation."""
    if not messages:
        return messages

    repaired: List[dict] = []
    if messages[0].get("role") == "assistant":
        repaired.append({"role": "user", "content": "[System: Begin analysis.]"})
    repaired.append(dict(messages[0]))

    for i in range(1, len(messages)):
        curr = dict(messages[i])
        prev = repaired[-1]
        curr_role = curr.get("role")
        prev_role = prev.get("role")

        if curr_role == "assistant" and prev_role == "assistant":
            repaired.append({"role": "user", "content": "[System: Continue with your analysis.]"})
            repaired.append(curr)
        elif curr_role == "user" and prev_role == "user":
            prev_content = prev.get("content", "")
            curr_content = curr.get("content", "")
            if isinstance(prev_content, str) and isinstance(curr_content, str):
                prev["content"] = f"{prev_content}\n\n{curr_content}"
            elif isinstance(prev_content, list) and isinstance(curr_content, list):
                prev["content"] = list(prev_content) + list(curr_content)
            elif isinstance(prev_content, list) and isinstance(curr_content, str):
                prev["content"] = list(prev_content) + [{"type": "text", "text": curr_content}]
            elif isinstance(prev_content, str) and isinstance(curr_content, list):
                prev["content"] = [{"type": "text", "text": prev_content}] + list(curr_content)
            else:
                prev["content"] = f"{str(prev_content)}\n\n{str(curr_content)}"
        else:
            repaired.append(curr)

    return repaired


def _check_truncation(response: Any, stop_reason: str = "", content: Optional[str] = None) -> bool:
    """Detect if LLM response was truncated (stop_reason == 'length' or 'max_tokens' or premature cut)."""
    reasons = [stop_reason]
    for attr in ("stop_reason", "finish_reason"):
        if hasattr(response, attr):
            reasons.append(getattr(response, attr, ""))
    if hasattr(response, "choices") and response.choices:
        choice = response.choices[0]
        reasons.append(
            choice.get("finish_reason", "") if isinstance(choice, dict) else getattr(choice, "finish_reason", "")
        )
    if isinstance(response, dict):
        reasons.append(response.get("stop_reason", ""))
        reasons.append(response.get("finish_reason", ""))
        choices = response.get("choices")
        if isinstance(choices, list) and choices:
            fc = choices[0]
            reasons.append(fc.get("finish_reason", "") if isinstance(fc, dict) else getattr(fc, "finish_reason", ""))

    if any(str(r).lower() in ("length", "max_tokens") for r in reasons if r):
        return True

    if content and isinstance(content, str) and len(content.strip()) > 80:
        clean = content.strip()
        if not re.search(r'[.!?。！？}\]"\'`]\s*$', clean):
            raw_reasons = [str(r).lower() for r in reasons if r]
            if "stop" in raw_reasons or "end_turn" in raw_reasons:
                return True
    return False


def _fail_truncated_tool_calls(tool_use_blocks: list) -> list:
    """Return error results for all tool calls from a truncated response."""
    results = []
    for i, b in enumerate(tool_use_blocks):
        t_id = b.get("id") if isinstance(b, dict) else getattr(b, "id", None)
        if not t_id and isinstance(b, dict):
            t_id = b.get("tool_call_id") or b.get("tool_use_id")
        if not t_id:
            t_id = f"truncated_{i}"

        t_name = b.get("name") if isinstance(b, dict) else getattr(b, "name", None)
        if not t_name and isinstance(b, dict) and "function" in b:
            fn = b["function"]
            t_name = fn.get("name") if isinstance(fn, dict) else getattr(fn, "name", "tool")
        elif not t_name and hasattr(b, "function"):
            fn = getattr(b, "function")
            t_name = getattr(fn, "name", "tool")
        t_name = str(t_name or "tool")

        results.append(
            {
                "type": "tool_result",
                "tool_use_id": str(t_id),
                "name": t_name,
                "content": json.dumps(
                    {
                        "status": "refused_truncated_response",
                        "error": (
                            "[SYSTEM ERROR] Your previous response was truncated by the output token limit. "
                            "Tool call arguments are likely incomplete/corrupted and were NOT executed. "
                            "Reduce your reasoning length and re-issue the tool call with complete arguments. "
                            "Do NOT repeat the same call verbatim."
                        ),
                    }
                ),
                "is_error": True,
            }
        )
    return results


def prepare_turn_phase(state: HarnessState, current_messages: List[dict]) -> PhaseVerdict:
    """Pre-LLM phase: Validate turn bounds and enforce role alternation."""
    if state.is_turn_limit_reached():
        return PhaseVerdict(
            action=PhaseAction.BREAK,
            nudge_text="Maximum allowed turns reached.",
        )

    state.turn_count += 1
    role_safe = _enforce_role_alternation(current_messages)
    return PhaseVerdict(
        action=PhaseAction.CONTINUE,
        messages=role_safe,
    )


def evaluate_response_phase(
    state: HarnessState,
    response: Any,
    stop_reason: str = "",
    assistant_content: Optional[list] = None,
    final_text: str = "",
    reasoning_content: Optional[str] = None,
) -> PhaseVerdict:
    """Post-LLM phase: Check truncation, safety refusals, and response quality."""
    from monika.application.agent.harness.error_classifier import ErrorClassifier, RecoveryAction

    # 1. Truncation guard
    if _check_truncation(response, stop_reason):
        tool_blocks = [
            b
            for b in (assistant_content or [])
            if (b.get("type") if isinstance(b, dict) else getattr(b, "type", None)) == "tool_use"
        ]
        if tool_blocks:
            tool_results = _fail_truncated_tool_calls(tool_blocks)
            return PhaseVerdict(
                action=PhaseAction.CONTINUE,
                tool_results=tool_results,
                nudge_text="Truncated response with tool calls blocked.",
            )

    # 2. Structured response classification
    resp_dict = {
        "stop_reason": stop_reason,
        "content": final_text,
        "tool_calls": [
            b
            for b in (assistant_content or [])
            if (b.get("type") if isinstance(b, dict) else getattr(b, "type", None)) == "tool_use"
        ],
        "reasoning": reasoning_content or "",
    }
    issue = ErrorClassifier.classify_response(resp_dict)
    if issue:
        if issue.recovery in (RecoveryAction.INJECT_NUDGE, RecoveryAction.INJECT_CONTINUATION):
            return PhaseVerdict(
                action=PhaseAction.CONTINUE,
                nudge_text=issue.nudge_text or "[System: Please proceed.]",
            )
        elif issue.recovery == RecoveryAction.RETRY_WITH_REDUCED_EFFORT:
            return PhaseVerdict(
                action=PhaseAction.RETRY,
                nudge_text="[System: Thinking budget exhausted without answer. Conclude directly.]",
            )

    state.reset_errors()
    return PhaseVerdict(action=PhaseAction.CONTINUE)


def handle_error_phase(state: HarnessState, exc: Exception) -> PhaseVerdict:
    """Error handling phase: Classify exception and assign recovery verdict."""
    from monika.application.agent.harness.error_classifier import ErrorClassifier, RecoveryAction

    state.record_error()
    classified = ErrorClassifier.classify(exc)

    if classified.recovery == RecoveryAction.RETRY_WITH_COMPACTION:
        return PhaseVerdict(
            action=PhaseAction.COMPACT,
            error=exc,
            nudge_text=classified.message,
        )

    if classified.recovery in (RecoveryAction.RETRY_SAME, RecoveryAction.ROTATE_CREDENTIAL) and state.can_retry_error():
        return PhaseVerdict(
            action=PhaseAction.RETRY,
            error=exc,
            nudge_text=classified.message,
        )

    return PhaseVerdict(
        action=PhaseAction.ERROR,
        error=exc,
        nudge_text=classified.message,
    )
