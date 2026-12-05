# ==============================================================================
# File: application/analysis/tools/handlers/mission_tools.py
# ==============================================================================

"""Tool handlers for Autonomous Multi-Wave Mission lifecycle management."""

from __future__ import annotations

from dataclasses import asdict

from monika.application.agent.missions import get_autonomous_mission_service
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool
from monika.domain.ports.mission_store_port import (
    MissionAcceptanceCriteria,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
)


def _mission_not_found(mission_id: str) -> dict[str, object]:
    return {"status": "error", "message": f"Misi '{mission_id}' tidak ditemukan."}


def _summary_card_id(mission: MissionRecord, *, created_new: bool) -> str:
    mode_txt = "baru dimulai" if created_new else "sudah aktif (dideduplikasi)"
    return (
        f"Misi {mission.mission_id} ({mode_txt}) | Status: {mission.status.value} | "
        f"Gelombang: {mission.current_wave}/{mission.budget.max_waves} | "
        f"Audit Holdout: {mission.holdout_audit_count}/{mission.budget.max_holdout_audits}"
    )


def _safe_int(val: object, default: int) -> int:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        return int(val)
    try:
        return int(str(val).strip())
    except ValueError:
        return default


def _safe_float(val: object, default: float) -> float:
    if isinstance(val, bool) or val is None:
        return default
    if isinstance(val, (int, float)):
        return float(val)
    try:
        return float(str(val).strip())
    except ValueError:
        return default


async def handle_start_autonomous_mission(
    args: dict[str, object],
    session: object = None,
    **kwargs: object,
) -> dict[str, object]:
    """Start or deduplicate an autonomous mission."""
    _ = session, kwargs
    goal = str(args.get("goal") or "").strip()
    if not goal:
        return {"status": "error", "message": "Parameter 'goal' wajib diisi."}

    raw_arch = str(args.get("archetype") or MissionArchetype.STRATEGY_DISCOVERY.value).strip().lower()
    try:
        archetype = MissionArchetype(raw_arch)
    except ValueError:
        return {"status": "error", "message": f"Archetype tidak dikenal: {raw_arch!r}."}

    raw_criteria = args.get("criteria")
    criteria = MissionAcceptanceCriteria.from_dict(raw_criteria if isinstance(raw_criteria, dict) else None)
    raw_budget = args.get("budget")
    budget = MissionBudgetPolicy.from_dict(raw_budget if isinstance(raw_budget, dict) else None)

    service = get_autonomous_mission_service()
    try:
        mission, created_new = await service.start_mission(
            goal,
            archetype=archetype,
            origin_channel=str(args.get("origin_channel") or "chat"),
            origin_chat_id=str(args.get("origin_chat_id") or "default"),
            criteria=criteria,
            budget=budget,
            auto_launch=bool(args.get("auto_launch", True)),
        )
    except RuntimeError as exc:
        return {"status": "error", "message": str(exc)}

    return {
        "status": "success",
        "mission_id": mission.mission_id,
        "deduplicated": not created_new,
        "mission": mission.to_dict(),
        "summary_card": _summary_card_id(mission, created_new=created_new),
    }


async def handle_get_mission_status(
    args: dict[str, object],
    session: object = None,
    **kwargs: object,
) -> dict[str, object]:
    """Return mission state, waves, Pareto frontier, pending approvals, and holdout budget."""
    _ = session, kwargs
    mission_id = str(args.get("mission_id") or "").strip()
    service = get_autonomous_mission_service()
    mission = await service.get_status(mission_id)
    if mission is None:
        return _mission_not_found(mission_id)

    store = service._store
    waves = await store.list_waves(mission_id, limit=10)
    pareto = await store.list_pareto_frontier(mission_id, limit=5)
    approvals = await store.list_pending_approvals(mission_id)
    remaining = max(0, mission.budget.max_holdout_audits - mission.holdout_audit_count)

    return {
        "status": "success",
        "mission": mission.to_dict(),
        "waves": [asdict(w) for w in waves],
        "pareto_frontier": [asdict(t) for t in pareto],
        "pending_approvals": [asdict(a) for a in approvals],
        "holdout_budget_remaining": remaining,
        "summary_card": _summary_card_id(mission, created_new=False),
    }


async def handle_list_missions(
    args: dict[str, object],
    session: object = None,
    **kwargs: object,
) -> dict[str, object]:
    """List durable missions with optional status filter."""
    _ = session, kwargs
    raw_statuses = args.get("statuses")
    parsed_statuses: list[MissionStatus] | None = None
    if isinstance(raw_statuses, list) and raw_statuses:
        parsed_statuses = []
        for item in raw_statuses:
            try:
                parsed_statuses.append(MissionStatus(str(item).strip().upper()))
            except ValueError:
                return {"status": "error", "message": f"Status tidak valid: {item!r}."}

    limit = max(1, _safe_int(args.get("limit"), 25))
    service = get_autonomous_mission_service()
    missions = await service.list_missions(statuses=parsed_statuses, limit=limit)
    return {
        "status": "success",
        "count": len(missions),
        "missions": [m.to_dict() for m in missions],
    }


async def handle_steer_mission(
    args: dict[str, object],
    session: object = None,
    **kwargs: object,
) -> dict[str, object]:
    """Inject a mid-mission steering directive."""
    _ = session, kwargs
    mission_id = str(args.get("mission_id") or "").strip()
    instruction = str(args.get("instruction") or "").strip()
    if not mission_id or not instruction:
        return {"status": "error", "message": "Parameter 'mission_id' dan 'instruction' wajib diisi."}

    actor = str(args.get("actor") or "operator").strip() or "operator"
    service = get_autonomous_mission_service()
    event_id = await service.steer_mission(mission_id, instruction, actor=actor)
    return {
        "status": "success",
        "mission_id": mission_id,
        "event_id": event_id,
        "message": f"Arahan steering #{event_id} berhasil disuntikkan ke misi {mission_id}.",
    }


async def handle_pause_mission(
    args: dict[str, object],
    session: object = None,
    **kwargs: object,
) -> dict[str, object]:
    """Pause an active mission."""
    _ = session, kwargs
    mission_id = str(args.get("mission_id") or "").strip()
    updated = await get_autonomous_mission_service().pause_mission(mission_id)
    if updated is None:
        return _mission_not_found(mission_id)
    return {"status": "success", "mission": updated.to_dict()}


async def handle_resume_mission(
    args: dict[str, object],
    session: object = None,
    **kwargs: object,
) -> dict[str, object]:
    """Resume a paused or interrupted mission."""
    _ = session, kwargs
    mission_id = str(args.get("mission_id") or "").strip()
    auto_launch = bool(args.get("auto_launch", True))
    updated = await get_autonomous_mission_service().resume_mission(mission_id, auto_launch=auto_launch)
    if updated is None:
        return _mission_not_found(mission_id)
    return {"status": "success", "mission": updated.to_dict()}


async def handle_extend_mission_budget(
    args: dict[str, object],
    session: object = None,
    **kwargs: object,
) -> dict[str, object]:
    """Extend budget ceilings for an autonomous mission."""
    _ = session, kwargs
    mission_id = str(args.get("mission_id") or "").strip()
    updated = await get_autonomous_mission_service().extend_mission_budget(
        mission_id,
        extra_waves=_safe_int(args.get("extra_waves"), 12),
        extra_hours=_safe_float(args.get("extra_hours"), 2.0),
        extra_paid_cost_usd=_safe_float(args.get("extra_paid_cost_usd"), 5.0),
        extra_holdout_audits=_safe_int(args.get("extra_holdout_audits"), 3),
        auto_resume=bool(args.get("auto_resume", True)),
    )
    if updated is None:
        return _mission_not_found(mission_id)
    return {"status": "success", "mission": updated.to_dict()}


async def handle_cancel_mission(
    args: dict[str, object],
    session: object = None,
    **kwargs: object,
) -> dict[str, object]:
    """Cancel an autonomous mission."""
    _ = session, kwargs
    mission_id = str(args.get("mission_id") or "").strip()
    updated = await get_autonomous_mission_service().cancel_mission(mission_id)
    if updated is None:
        return _mission_not_found(mission_id)
    return {"status": "success", "mission": updated.to_dict()}


@register_tool("start_autonomous_mission", category="MISSIONS", parallel_safe=False)
class StartAutonomousMissionHandler(ToolHandler):
    name = "start_autonomous_mission"
    category = "MISSIONS"
    parallel_safe = False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        _ = executor
        return await handle_start_autonomous_mission(args, session=session, **kwargs)


@register_tool("get_mission_status", category="MISSIONS", parallel_safe=True)
class GetMissionStatusHandler(ToolHandler):
    name = "get_mission_status"
    category = "MISSIONS"
    parallel_safe = True

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        _ = executor
        return await handle_get_mission_status(args, session=session, **kwargs)


@register_tool("list_missions", category="MISSIONS", parallel_safe=True)
class ListMissionsHandler(ToolHandler):
    name = "list_missions"
    category = "MISSIONS"
    parallel_safe = True

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        _ = executor
        return await handle_list_missions(args, session=session, **kwargs)


@register_tool("steer_mission", category="MISSIONS", parallel_safe=False)
class SteerMissionHandler(ToolHandler):
    name = "steer_mission"
    category = "MISSIONS"
    parallel_safe = False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        _ = executor
        return await handle_steer_mission(args, session=session, **kwargs)


@register_tool("pause_mission", category="MISSIONS", parallel_safe=False)
class PauseMissionHandler(ToolHandler):
    name = "pause_mission"
    category = "MISSIONS"
    parallel_safe = False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        _ = executor
        return await handle_pause_mission(args, session=session, **kwargs)


@register_tool("resume_mission", category="MISSIONS", parallel_safe=False)
class ResumeMissionHandler(ToolHandler):
    name = "resume_mission"
    category = "MISSIONS"
    parallel_safe = False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        _ = executor
        return await handle_resume_mission(args, session=session, **kwargs)


@register_tool("extend_mission_budget", category="MISSIONS", parallel_safe=False)
class ExtendMissionBudgetHandler(ToolHandler):
    name = "extend_mission_budget"
    category = "MISSIONS"
    parallel_safe = False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        _ = executor
        return await handle_extend_mission_budget(args, session=session, **kwargs)


@register_tool("cancel_mission", category="MISSIONS", parallel_safe=False)
class CancelMissionHandler(ToolHandler):
    name = "cancel_mission"
    category = "MISSIONS"
    parallel_safe = False

    async def execute(
        self, args: dict[str, object], session: object = None, executor: object = None, **kwargs: object
    ) -> object:
        _ = executor
        return await handle_cancel_mission(args, session=session, **kwargs)
