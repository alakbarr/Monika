"""Autonomous multi-wave mission engine package."""

from __future__ import annotations

from monika.application.agent.missions.llm_wave_executor import ClientResolverFn, LlmMissionWaveExecutor
from monika.application.agent.missions.mission_acceptance_verifier import (
    VerificationResult,
    verify_deliverable_mission,
    verify_general_checklist_mission,
    verify_strategy_8_point_proof,
)
from monika.application.agent.missions.mission_runner import (
    MAX_HYDRATED_CONTEXT_CHARS,
    EstopCheckFn,
    MissionCapabilityPack,
    MissionRunner,
    NotifyFn,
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

__all__ = [
    "AutonomousMissionService",
    "ClientResolverFn",
    "EstopCheckFn",
    "LlmMissionWaveExecutor",
    "MAX_HYDRATED_CONTEXT_CHARS",
    "MissionCapabilityPack",
    "MissionRunner",
    "NotifyFn",
    "VerificationResult",
    "WaveExecutionOutcome",
    "WaveExecutorFn",
    "build_hydrated_wave_context",
    "clear_autonomous_mission_service",
    "dispatch_mission_notification",
    "get_autonomous_mission_service",
    "verify_deliverable_mission",
    "verify_general_checklist_mission",
    "verify_strategy_8_point_proof",
]
