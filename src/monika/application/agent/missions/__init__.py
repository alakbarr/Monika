"""Autonomous multi-wave mission engine package (lazy LLM executor import for cold-start safety)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from monika.application.agent.missions.mission_acceptance_verifier import (
    VerificationResult,
    verify_coding_or_contract_mission,
    verify_deliverable_mission,
    verify_general_checklist_mission,
    verify_strategy_8_point_proof,
)
from monika.application.agent.missions.mission_evaluator import (
    EVALUATOR_READONLY_TOOLS,
    MissionEvaluationVerdict,
    MissionEvaluator,
)
from monika.application.agent.missions.mission_runner import (
    MAX_HYDRATED_CONTEXT_CHARS,
    EstopCheckFn,
    MissionCapabilityPack,
    MissionRunner,
    NotifyFn,
    SnapshotCaptureFn,
    SnapshotDiffFn,
    SnapshotRollbackFn,
    WaveExecutionOutcome,
    WaveExecutorFn,
    build_hydrated_wave_context,
)
from monika.application.agent.missions.mission_service import (
    AutonomousMissionService,
    clear_autonomous_mission_service,
    get_autonomous_mission_service,
)
from monika.application.agent.missions.omnichannel_notifier import dispatch_mission_notification

if TYPE_CHECKING:
    from monika.application.agent.missions.llm_wave_executor import ClientResolverFn, LlmMissionWaveExecutor


def __getattr__(name: str) -> Any:
    if name in {"ClientResolverFn", "LlmMissionWaveExecutor"}:
        from monika.application.agent.missions import llm_wave_executor

        return getattr(llm_wave_executor, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AutonomousMissionService",
    "ClientResolverFn",
    "EVALUATOR_READONLY_TOOLS",
    "EstopCheckFn",
    "LlmMissionWaveExecutor",
    "MAX_HYDRATED_CONTEXT_CHARS",
    "MissionCapabilityPack",
    "MissionEvaluationVerdict",
    "MissionEvaluator",
    "MissionRunner",
    "NotifyFn",
    "SnapshotCaptureFn",
    "SnapshotDiffFn",
    "SnapshotRollbackFn",
    "VerificationResult",
    "WaveExecutionOutcome",
    "WaveExecutorFn",
    "build_hydrated_wave_context",
    "clear_autonomous_mission_service",
    "dispatch_mission_notification",
    "get_autonomous_mission_service",
    "verify_coding_or_contract_mission",
    "verify_deliverable_mission",
    "verify_general_checklist_mission",
    "verify_strategy_8_point_proof",
]
