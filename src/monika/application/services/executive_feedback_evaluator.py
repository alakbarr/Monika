# ==============================================================================
# File: application/services/executive_feedback_evaluator.py
# ==============================================================================

"""
Closed-Loop Executive Feedback Evaluator for Monika Main Agent.

Stage A runs a zero-cost deterministic rubric over agent reports, obstacles, and proposals.
Stage B invokes Monika (`chat_medium`) whenever an obstacle, directive deliverable,
rubric anomaly, proactive proposal, or periodic sample triggers deeper review — persisting
bounded coaching notes (<=5 active per agent) in `AgentMemoryService(category='monika_feedback')`,
recording `AgentFeedbackRecord`, triggering self-healing on remediation verdicts, and running
bounded revision loops (`max_revision_loops`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import threading
from typing import Any, Callable, Optional

from monika.application.services.agent_memory_service import AgentMemoryService
from monika.core.container import get_container, resolve_port
from monika.core.primitives.event_bus import (
    AgentDirectiveCompletedEvent,
    AgentDirectiveIssuedEvent,
    AgentFeedbackIssuedEvent,
    AgentObstacleReportedEvent,
    AutonomousIncidentEvent,
    EventBus,
    get_event_bus,
)
from monika.core.security.prompt_injection_scanner import PromptInjectionScanner
from monika.domain.agents.hierarchy import MONIKA_AGENT_ID, normalize_agent_id
from monika.domain.ports.agent_chat_runtime_port import AgentChatRuntimePort
from monika.domain.ports.orchestration_store_port import OrchestrationStorePort

logger = logging.getLogger("TradingAgent.Services.ExecutiveFeedback")

MAX_COACHING_NOTES_PER_AGENT = 5
VALID_VERDICTS = frozenset(
    {"APPROVED", "COACHING_FEEDBACK", "NEEDS_REVISION", "OBSTACLE_REMEDIATION", "ESCALATE_TO_OWNER"}
)


def _slugify(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_]+", "_", str(text or "general").strip().lower()).strip("_")
    return (clean or "general")[:48]


def _extract_json_block(raw: str) -> Optional[dict[str, Any]]:
    text = (raw or "").strip()
    if not text:
        return None
    fenced = re.search(r"\{[\s\S]*\}", text)
    candidate = fenced.group(0) if fenced else text
    try:
        parsed = json.loads(candidate)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


class ExecutiveFeedbackEvaluator:
    """Closed-loop evaluator coupling agent deliverables/obstacles with Monika coaching & remediation."""

    def __init__(
        self,
        *,
        sample_every: int = 5,
        max_revision_loops: int = 2,
        settings: Optional[dict[str, Any]] = None,
        bus: Optional[EventBus] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._sample_every = max(1, int(sample_every))
        self._max_revision_loops = max(0, int(max_revision_loops))
        self._settings = settings or {}
        self._bus = bus
        self._session_factory = session_factory
        self._seen_count = 0
        self._lock = threading.Lock()
        self._subscribed = False

    @property
    def is_started(self) -> bool:
        return self._subscribed

    def _orchestration_store(self) -> Optional[OrchestrationStorePort]:
        if not get_container().has("orchestration_store"):
            return None
        return resolve_port("orchestration_store", OrchestrationStorePort)

    async def _persist_coaching_bounded(
        self,
        *,
        agent_id: str,
        topic: str,
        coaching_rule: str,
    ) -> Optional[str]:
        norm_agent = normalize_agent_id(agent_id)
        if norm_agent is None:
            return None
        scan = PromptInjectionScanner.scan(coaching_rule)
        if not scan.is_safe:
            logger.warning("[ExecutiveFeedback] Coaching rule rejected by PromptInjectionScanner for %s", norm_agent)
            return None
        key = f"coaching_{_slugify(topic)}"
        await AgentMemoryService.upsert_memory(
            agent_id=norm_agent,
            category="monika_feedback",
            key=key,
            value=coaching_rule.strip()[:1000],
            source="monika_feedback",
            confidence=0.95,
            session_factory=self._session_factory,
        )
        active_coaching = await AgentMemoryService.list_memories(
            agent_id=norm_agent,
            category="monika_feedback",
            include_inactive=False,
            session_factory=self._session_factory,
        )
        if len(active_coaching) > MAX_COACHING_NOTES_PER_AGENT:
            for stale in active_coaching[MAX_COACHING_NOTES_PER_AGENT:]:
                mem_id = stale.get("id")
                if isinstance(mem_id, int):
                    await AgentMemoryService.update_memory(
                        memory_id=mem_id,
                        agent_id=norm_agent,
                        is_active=False,
                        session_factory=self._session_factory,
                    )
        await AgentMemoryService.list_memories(agent_id=norm_agent, session_factory=self._session_factory)
        return key

    def _stage_a_needs_llm(
        self,
        *,
        status: str,
        summary: str,
        directive_id: Optional[str],
        proposal_id: Optional[str],
    ) -> bool:
        low_status = (status or "").strip().lower()
        if low_status in ("failed", "error", "obstacle", "timeout", "blocked"):
            return True
        if directive_id or proposal_id:
            return True
        if len((summary or "").strip()) < 10:
            return True
        with self._lock:
            self._seen_count += 1
            count = self._seen_count
        return (count % self._sample_every) == 0

    async def _run_stage_b_review(
        self,
        *,
        group_id: str,
        target_role: str,
        status: str,
        summary: str,
        directive_id: Optional[str],
        revision_count: int,
    ) -> dict[str, str]:
        fallback_verdict = (
            "OBSTACLE_REMEDIATION"
            if (status or "").strip().lower() in ("failed", "error", "obstacle", "timeout", "blocked")
            else ("NEEDS_REVISION" if len((summary or "").strip()) < 10 else "APPROVED")
        )
        fallback = {
            "verdict": fallback_verdict,
            "feedback_summary": (
                f"Monika deterministic fallback review on `{target_role}` ({status}): {summary[:240]}"
            ),
            "coaching_topic": "obstacle_recovery" if fallback_verdict == "OBSTACLE_REMEDIATION" else "clarity",
            "coaching_rule": (
                f"When encountering {status}, emit concrete root-cause telemetry and fallback diagnostics."
                if fallback_verdict == "OBSTACLE_REMEDIATION"
                else ""
            ),
            "revision_instruction": (
                "Re-submit with concrete quantitative metrics and evidence."
                if fallback_verdict == "NEEDS_REVISION"
                else ""
            ),
        }

        if not get_container().has("agent_chat_runtime_port"):
            return fallback

        try:
            runtime = resolve_port("agent_chat_runtime_port", AgentChatRuntimePort)
            client = runtime.get_client_for_task("chat_medium", settings=self._settings)
            sys_prompt = (
                "You are Monika, Executive Orchestrator auditing an internal agent report/obstacle. "
                "Respond ONLY with valid JSON: "
                '{"verdict":"APPROVED|COACHING_FEEDBACK|NEEDS_REVISION|OBSTACLE_REMEDIATION|ESCALATE_TO_OWNER",'
                '"feedback_summary":"concise actionable review",'
                '"coaching_topic":"short_snake_key",'
                '"coaching_rule":"durable instruction for future turns or empty",'
                '"revision_instruction":"concrete fix instruction if NEEDS_REVISION else empty"}'
            )
            usr_prompt = (
                f"Group: {group_id} | Role: {target_role} | Status: {status} | "
                f"Directive: {directive_id or 'none'} (rev={revision_count}/{self._max_revision_loops})\n"
                f"Submission:\n{summary[:2000]}"
            )
            from monika.application.services.agent_orchestration_hub import invoke_text_llm_client

            async with asyncio.timeout(25.0):
                raw = await invoke_text_llm_client(client, system_prompt=sys_prompt, user_prompt=usr_prompt)
            text = str(getattr(raw, "content", raw) if not isinstance(raw, str) else raw)
            parsed = _extract_json_block(text)
            if not parsed:
                return fallback
            verdict = str(parsed.get("verdict") or fallback_verdict).strip().upper()
            if verdict not in VALID_VERDICTS:
                verdict = fallback_verdict
            return {
                "verdict": verdict,
                "feedback_summary": str(parsed.get("feedback_summary") or fallback["feedback_summary"]).strip()[:1000],
                "coaching_topic": str(parsed.get("coaching_topic") or "execution_rigor").strip()[:64],
                "coaching_rule": str(parsed.get("coaching_rule") or "").strip()[:800],
                "revision_instruction": str(parsed.get("revision_instruction") or "").strip()[:800],
            }
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("[ExecutiveFeedback] Stage-B LLM review fell back for %s: %s", target_role, exc)
            return fallback

    async def evaluate_submission(
        self,
        *,
        group_id: str,
        target_role: str,
        status: str,
        summary: str,
        sender_role: str = "",
        message_type: str = "report",
        eval_mode: str = "async",
        directive_id: Optional[str] = None,
        proposal_id: Optional[str] = None,
        report_id: Optional[int] = None,
        revision_count: int = 0,
    ) -> Optional[dict[str, Any]]:
        """Evaluate agent submission closed-loop with self-trigger & synchronous caller immunity."""
        clean_sender = (sender_role or target_role).strip().lower()
        if clean_sender == MONIKA_AGENT_ID or (message_type or "").strip().lower() == "feedback":
            return None
        if (eval_mode or "").strip().lower() == "caller_handles":
            return None

        needs_llm = self._stage_a_needs_llm(
            status=status,
            summary=summary,
            directive_id=directive_id,
            proposal_id=proposal_id,
        )
        store = self._orchestration_store()
        bus = self._bus or get_event_bus()
        feedback_id = f"fb_{secrets.token_hex(6)}"

        if not needs_llm:
            fb_summary = f"Stage-A rubric approved `{target_role}` output."
            if store is not None:
                await store.record_feedback(
                    feedback_id=feedback_id,
                    group_id=group_id,
                    target_role=target_role,
                    verdict="APPROVED",
                    feedback_summary=fb_summary,
                    eval_source="deterministic",
                    directive_id=directive_id,
                    report_id=report_id,
                    tx_opener=self._session_factory,
                )
            await bus.publish(
                AgentFeedbackIssuedEvent(
                    feedback_id=feedback_id,
                    group_id=group_id,
                    target_role=target_role,
                    verdict="APPROVED",
                    feedback_summary=fb_summary,
                )
            )
            return {
                "feedback_id": feedback_id,
                "verdict": "APPROVED",
                "eval_source": "deterministic",
                "feedback_summary": fb_summary,
                "memory_key": None,
            }

        review = await self._run_stage_b_review(
            group_id=group_id,
            target_role=target_role,
            status=status,
            summary=summary,
            directive_id=directive_id,
            revision_count=revision_count,
        )
        verdict = review["verdict"]
        if verdict == "NEEDS_REVISION" and revision_count >= self._max_revision_loops:
            verdict = "ESCALATE_TO_OWNER"
            review["feedback_summary"] = (
                f"[Escalated after {revision_count} revision(s)] {review['feedback_summary']}"
            )[:1000]

        mem_key: Optional[str] = None
        if review["coaching_rule"] and get_container().has("agent_memory_store"):
            mem_key = await self._persist_coaching_bounded(
                agent_id=target_role,
                topic=review["coaching_topic"],
                coaching_rule=review["coaching_rule"],
            )

        if store is not None:
            await store.record_feedback(
                feedback_id=feedback_id,
                group_id=group_id,
                target_role=target_role,
                verdict=verdict,
                feedback_summary=review["feedback_summary"],
                eval_source="llm",
                directive_id=directive_id,
                report_id=report_id,
                memory_key=mem_key,
                tx_opener=self._session_factory,
            )
            if verdict == "NEEDS_REVISION":
                rev_id = f"dir_{secrets.token_hex(6)}"
                rev_obj = review["revision_instruction"] or review["feedback_summary"]
                await store.create_directive(
                    directive_id=rev_id,
                    group_id=group_id,
                    target_role=target_role,
                    issuer_role=MONIKA_AGENT_ID,
                    objective=f"[REVISION {revision_count + 1}] {rev_obj}",
                    idempotency_key=f"rev:{directive_id or feedback_id}:{revision_count + 1}",
                    revision_count=revision_count + 1,
                    parent_directive_id=directive_id,
                    eval_mode="async",
                    tx_opener=self._session_factory,
                )
                await bus.publish(
                    AgentDirectiveIssuedEvent(
                        directive_id=rev_id,
                        group_id=group_id,
                        target_role=target_role,
                        issuer_role=MONIKA_AGENT_ID,
                        objective=rev_obj,
                        priority=1,
                    )
                )

        if get_container().has("agent_room_store"):
            from monika.application.services.agent_room_service import AgentRoomService

            try:
                await AgentRoomService.post_room_activity(
                    group_id=group_id,
                    sender_role=MONIKA_AGENT_ID,
                    target_role=target_role,
                    content=f"[MONIKA FEEDBACK — {verdict}] {review['feedback_summary']}",
                    message_type="feedback",
                    metadata={"feedback_id": feedback_id, "verdict": verdict, "memory_key": mem_key},
                    session_factory=self._session_factory,
                )
            except Exception as exc:
                logger.debug("[ExecutiveFeedback] Room post skipped: %s", exc)

        if verdict == "OBSTACLE_REMEDIATION":
            inc_id = f"inc_{secrets.token_hex(6)}"
            fp = f"obstacle:{group_id}:{target_role}"
            if store is not None:
                await store.create_or_update_incident(
                    incident_id=inc_id,
                    fingerprint=fp,
                    severity="P1",
                    tier=1,
                    component=f"{group_id}/{target_role}",
                    summary=review["feedback_summary"],
                    status="open",
                    tx_opener=self._session_factory,
                )
            await bus.publish(
                AutonomousIncidentEvent(
                    incident_id=inc_id,
                    fingerprint=fp,
                    severity="P1",
                    tier=1,
                    component=f"{group_id}/{target_role}",
                    summary=review["feedback_summary"],
                    status="open",
                )
            )

        await bus.publish(
            AgentFeedbackIssuedEvent(
                feedback_id=feedback_id,
                group_id=group_id,
                target_role=target_role,
                verdict=verdict,
                feedback_summary=review["feedback_summary"],
                memory_key=mem_key,
            )
        )
        return {
            "feedback_id": feedback_id,
            "verdict": verdict,
            "eval_source": "llm",
            "feedback_summary": review["feedback_summary"],
            "memory_key": mem_key,
        }

    async def _on_directive_completed(self, event: AgentDirectiveCompletedEvent) -> None:
        await self.evaluate_submission(
            group_id=event.group_id,
            target_role=event.target_role,
            status=event.status,
            summary=event.summary,
            eval_mode=event.eval_mode,
            directive_id=event.directive_id,
            revision_count=event.revision_count,
        )

    async def _on_obstacle_reported(self, event: AgentObstacleReportedEvent) -> None:
        await self.evaluate_submission(
            group_id=event.group_id,
            target_role=event.agent_role,
            status="obstacle",
            summary=event.error_summary,
            directive_id=event.directive_id,
        )

    def start(self, *, bus: Optional[EventBus] = None) -> None:
        """Subscribe evaluator handlers to EventBus lifecycle events."""
        if bus is not None:
            self._bus = bus
        target_bus = self._bus or get_event_bus()
        if not self._subscribed:
            target_bus.subscribe(AgentDirectiveCompletedEvent, self._on_directive_completed, priority=4)
            target_bus.subscribe(AgentObstacleReportedEvent, self._on_obstacle_reported, priority=4)
            self._subscribed = True

    def stop(self) -> None:
        """Unsubscribe evaluator handlers cleanly."""
        if self._subscribed:
            target_bus = self._bus or get_event_bus()
            target_bus.unsubscribe(AgentDirectiveCompletedEvent, self._on_directive_completed)
            target_bus.unsubscribe(AgentObstacleReportedEvent, self._on_obstacle_reported)
            self._subscribed = False


_EVALUATOR_LOCK = threading.Lock()
_EVALUATOR_INSTANCE: Optional[ExecutiveFeedbackEvaluator] = None


def get_executive_feedback_evaluator() -> ExecutiveFeedbackEvaluator:
    """Return process-wide ExecutiveFeedbackEvaluator singleton."""
    global _EVALUATOR_INSTANCE
    with _EVALUATOR_LOCK:
        if _EVALUATOR_INSTANCE is None:
            _EVALUATOR_INSTANCE = ExecutiveFeedbackEvaluator()
        return _EVALUATOR_INSTANCE


def reset_executive_feedback_evaluator() -> None:
    """Reset shared evaluator instance for clean test isolation."""
    global _EVALUATOR_INSTANCE
    with _EVALUATOR_LOCK:
        _EVALUATOR_INSTANCE = None


__all__ = [
    "ExecutiveFeedbackEvaluator",
    "MAX_COACHING_NOTES_PER_AGENT",
    "VALID_VERDICTS",
    "get_executive_feedback_evaluator",
    "reset_executive_feedback_evaluator",
]
