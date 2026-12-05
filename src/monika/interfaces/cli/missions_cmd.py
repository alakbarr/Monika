"""CLI Async Helpers for Autonomous Missions & Strategy Profile Rollback."""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

from monika.application.agent.missions.mission_service import get_autonomous_mission_service
from monika.application.bootstrap import resolve_port
from monika.application.services.config_management_service import ConfigManagementService
from monika.core.config.settings import load_settings
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.domain.ports.mission_store_port import (
    ExperimentTrialRecord,
    MissionRecord,
    MissionStatus,
    MissionStorePort,
)
from monika.interfaces.cli.subcommands.base import Subcommand
from monika.interfaces.cli.theme import get_console


async def run_missions_list(
    *,
    statuses: Sequence[MissionStatus] | None = None,
    limit: int = 25,
) -> list[MissionRecord]:
    """List autonomous missions from the durable MissionStorePort."""
    svc = get_autonomous_mission_service()
    return await svc.list_missions(statuses=statuses, limit=limit)


async def run_mission_status(mission_id: str) -> tuple[MissionRecord | None, list[ExperimentTrialRecord]]:
    """Fetch a mission record and its top Pareto frontier trials."""
    svc = get_autonomous_mission_service()
    mission = await svc.get_status(mission_id)
    if mission is None:
        return None, []
    store = resolve_port("mission_store_port", MissionStorePort)
    pareto = await store.list_pareto_frontier(mission_id)
    return mission, pareto


async def run_mission_steer(mission_id: str, instruction: str, *, actor: str = "cli") -> int:
    """Push a durable steering directive to an active mission."""
    svc = get_autonomous_mission_service()
    return await svc.steer_mission(mission_id, instruction, actor=actor)


async def run_mission_extend(
    mission_id: str,
    *,
    extra_waves: int = 12,
    extra_hours: float = 2.0,
    extra_paid_cost_usd: float = 5.0,
) -> MissionRecord | None:
    """Extend a mission's wave, wall-clock, and paid-cost budget."""
    svc = get_autonomous_mission_service()
    return await svc.extend_mission_budget(
        mission_id,
        extra_waves=extra_waves,
        extra_hours=extra_hours,
        extra_paid_cost_usd=extra_paid_cost_usd,
    )


async def run_mission_cancel(mission_id: str) -> MissionRecord | None:
    """Cancel an autonomous mission."""
    svc = get_autonomous_mission_service()
    return await svc.cancel_mission(mission_id)


async def run_profile_rollback(*, target_path: str | Path | None = None) -> tuple[str, Path, bool]:
    """Roll back to previous_strategy_profile and reload runtime components."""
    prev_pid, written = StrategyProfileService.rollback_previous_profile(
        target_path=target_path,
        publish_reload=True,
    )
    updated_settings = load_settings(str(written))
    reloaded = ConfigManagementService.reload_runtime_components(updated_settings)
    return prev_pid, written, reloaded


class MissionsSubcommand(Subcommand):
    """CLI subcommand for inspecting, steering, extending, and cancelling autonomous missions."""

    name: str = "missions"
    description: str = "Inspect, steer, extend, and cancel autonomous missions."

    def register_subparser(self, subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
        parser = subparsers.add_parser(self.name, help=self.description)
        act_sub = parser.add_subparsers(dest="missions_action")
        act_sub.add_parser("list", help="List autonomous missions.")
        st_p = act_sub.add_parser("status", help="Show mission status and Pareto frontier.")
        st_p.add_argument("mission_id", help="Mission ID")
        steer_p = act_sub.add_parser("steer", help="Send a steering directive to a running mission.")
        steer_p.add_argument("mission_id", help="Mission ID")
        steer_p.add_argument("instruction", help="Steering instruction text")
        ext_p = act_sub.add_parser("extend", help="Extend mission wave/time/cost budget.")
        ext_p.add_argument("mission_id", help="Mission ID")
        ext_p.add_argument("--waves", type=int, default=12, help="Additional waves")
        can_p = act_sub.add_parser("cancel", help="Cancel an autonomous mission.")
        can_p.add_argument("mission_id", help="Mission ID")
        return parser

    async def execute(self, args: argparse.Namespace) -> int:
        console = get_console()
        action = str(getattr(args, "missions_action", "list") or "list").strip().lower()
        if action == "list":
            missions = await run_missions_list()
            for m in missions:
                console.print(f"{m.mission_id} [{m.status.value}] wave={m.current_wave}/{m.budget.max_waves} {m.goal}")
            return 0
        mid = str(getattr(args, "mission_id", "") or "").strip()
        if action == "status":
            mission, pareto = await run_mission_status(mid)
            if mission is None:
                console.print(f"Mission '{mid}' not found.")
                return 1
            console.print(
                f"{mission.mission_id} [{mission.status.value}] score={mission.best_score:.3f} pareto={len(pareto)}"
            )
            return 0
        if action == "steer":
            ev_id = await run_mission_steer(mid, str(getattr(args, "instruction", "") or ""))
            console.print(f"Steering event #{ev_id} recorded for {mid}.")
            return 0
        if action == "extend":
            updated = await run_mission_extend(mid, extra_waves=int(getattr(args, "waves", 12)))
            if updated is None:
                console.print(f"Mission '{mid}' not found.")
                return 1
            console.print(f"Extended {updated.mission_id} to max_waves={updated.budget.max_waves}.")
            return 0
        if action == "cancel":
            cancelled = await run_mission_cancel(mid)
            if cancelled is None:
                console.print(f"Mission '{mid}' not found.")
                return 1
            console.print(f"Cancelled {cancelled.mission_id}.")
            return 0
        console.print(f"Unknown missions action: {action}")
        return 2
