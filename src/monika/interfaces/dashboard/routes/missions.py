# ==============================================================================
# File: interfaces/dashboard/routes/missions.py
# Description: Autonomous Missions & HITL Profile Approval Endpoints
# ==============================================================================

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import datetime, timezone
import logging
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from monika.application.agent.missions.mission_service import get_autonomous_mission_service
from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor
from monika.application.bootstrap import resolve_port
from monika.application.services.config_management_service import ConfigManagementService
from monika.core.config.custom_strategy_profiles import (
    load_custom_profiles,
    verify_profile_certification_signature,
)
from monika.core.config.settings import load_settings
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.core.container import ServiceContainer
from monika.domain.ports.mission_store_port import MissionStatus, MissionStorePort
from monika.domain.ports.risk_ports import get_default_evidence_store
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import (
    _CONTAINER_DEP,
    broadcast_live_event,
    resolve_dashboard_container,
)
from monika.interfaces.dashboard.schemas.missions import (
    MissionActionResponse,
    MissionApprovalActionRequest,
    MissionApprovalActionResponse,
    MissionDeliverablesResponse,
    MissionDetailResponse,
    MissionExtendRequest,
    MissionListResponse,
    MissionSteerRequest,
    MissionSteerResponse,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Missions")

missions_router = APIRouter(
    prefix="/api/v1/missions",
    tags=["Missions"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)


def _sanitize_deliverables(raw_paths: List[str]) -> List[Dict[str, Any]]:
    sanitized: List[Dict[str, Any]] = []
    for raw in raw_paths:
        text = str(raw or "").strip().replace("\\", "/")
        if not text:
            continue
        parts = [part for part in PurePosixPath(text).parts if part not in ("", ".", "..", "/")]
        if not parts:
            continue
        safe_rel = "/".join(parts)
        name = parts[-1]
        ext = Path(name).suffix.lower()
        sanitized.append({"name": name, "path": safe_rel, "extension": ext})
    return sanitized


async def _broadcast_mission_updated(mission_id: str, event: str) -> None:
    await broadcast_live_event(
        "mission_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "mission_id": mission_id,
            "event": event,
        },
    )


def _not_found(entity: str, entity_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=404, content={"status": "not_found", "message": f"{entity} '{entity_id}' not found"}
    )


def _validation_error(message: str, *, status_key: str = "validation_error") -> JSONResponse:
    return JSONResponse(status_code=422, content={"status": status_key, "message": message})


@missions_router.get("", response_model=MissionListResponse)
@require_role(Role.VIEWER)
async def list_missions(
    request: Request,
    status: Optional[str] = None,
    limit: int = 50,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """List durable autonomous missions with optional status filter."""
    statuses: Optional[List[MissionStatus]] = None
    if status is not None and status.strip():
        try:
            statuses = [MissionStatus(status.strip().upper())]
        except ValueError:
            return _validation_error(f"Invalid mission status: {status}")

    missions = await get_autonomous_mission_service().list_missions(statuses=statuses, limit=limit)
    return MissionListResponse(
        status="success",
        count=len(missions),
        missions=[m.to_dict() for m in missions],
    )


@missions_router.get("/{mission_id}", response_model=MissionDetailResponse)
@require_role(Role.VIEWER)
async def get_mission_detail(
    mission_id: str,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Return full mission telemetry, waves, Pareto frontier, pending approvals, and deliverables."""
    store = resolve_port("mission_store_port", MissionStorePort)
    mission = await store.get_mission(mission_id)
    if mission is None:
        return _not_found("Mission", mission_id)

    waves = await store.list_waves(mission_id)
    pareto = await store.list_pareto_frontier(mission_id)
    approvals = await store.list_pending_approvals(mission_id)
    deliverables = _sanitize_deliverables(mission.deliverable_paths)
    remaining = max(0, mission.budget.max_holdout_audits - mission.holdout_audit_count)

    return MissionDetailResponse(
        status="success",
        mission=mission.to_dict(),
        waves=[asdict(w) for w in waves],
        pareto_frontier=[asdict(p) for p in pareto],
        pending_approvals=[asdict(a) for a in approvals],
        deliverables=deliverables,
        remaining_holdout_audits=remaining,
    )


@missions_router.post("/{mission_id}/steer", response_model=MissionSteerResponse)
@require_role(Role.ADMIN)
async def steer_mission(
    mission_id: str,
    payload: MissionSteerRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Inject an operator steering instruction into an active mission."""
    instruction = (payload.instruction or "").strip()
    if not instruction:
        return _validation_error("Steering instruction cannot be blank")

    svc = get_autonomous_mission_service()
    if await svc.get_status(mission_id) is None:
        return _not_found("Mission", mission_id)

    event_id = await svc.steer_mission(mission_id, instruction, actor="dashboard_admin")
    await _broadcast_mission_updated(mission_id, "steered")
    return MissionSteerResponse(
        status="success",
        mission_id=mission_id,
        event_id=event_id,
        instruction=instruction,
        message="Steering instruction queued.",
    )


@missions_router.post("/{mission_id}/pause", response_model=MissionActionResponse)
@require_role(Role.ADMIN)
async def pause_mission(
    mission_id: str,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Pause a running or queued autonomous mission."""
    updated = await get_autonomous_mission_service().pause_mission(mission_id)
    if updated is None:
        return _not_found("Mission", mission_id)
    await _broadcast_mission_updated(mission_id, "paused")
    return MissionActionResponse(
        status="success",
        mission_id=mission_id,
        mission_status=updated.status.value,
        mission=updated.to_dict(),
        message="Mission paused.",
    )


@missions_router.post("/{mission_id}/resume", response_model=MissionActionResponse)
@require_role(Role.ADMIN)
async def resume_mission(
    mission_id: str,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Resume a paused autonomous mission."""
    updated = await get_autonomous_mission_service().resume_mission(mission_id)
    if updated is None:
        return _not_found("Mission", mission_id)
    await _broadcast_mission_updated(mission_id, "resumed")
    return MissionActionResponse(
        status="success",
        mission_id=mission_id,
        mission_status=updated.status.value,
        mission=updated.to_dict(),
        message="Mission resumed.",
    )


@missions_router.post("/{mission_id}/extend", response_model=MissionActionResponse)
@require_role(Role.ADMIN)
async def extend_mission(
    mission_id: str,
    payload: MissionExtendRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Extend mission wave, wall-clock, and paid cost budget ceilings."""
    updated = await get_autonomous_mission_service().extend_mission_budget(
        mission_id,
        extra_waves=payload.extra_waves,
        extra_hours=payload.extra_hours,
        extra_paid_cost_usd=payload.extra_paid_cost_usd,
    )
    if updated is None:
        return _not_found("Mission", mission_id)
    await _broadcast_mission_updated(mission_id, "extended")
    return MissionActionResponse(
        status="success",
        mission_id=mission_id,
        mission_status=updated.status.value,
        mission=updated.to_dict(),
        message="Mission budget extended.",
    )


@missions_router.post("/{mission_id}/cancel", response_model=MissionActionResponse)
@require_role(Role.ADMIN)
async def cancel_mission(
    mission_id: str,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Cancel an autonomous mission and its active runner task."""
    updated = await get_autonomous_mission_service().cancel_mission(mission_id)
    if updated is None:
        return _not_found("Mission", mission_id)
    await _broadcast_mission_updated(mission_id, "cancelled")
    return MissionActionResponse(
        status="success",
        mission_id=mission_id,
        mission_status=updated.status.value,
        mission=updated.to_dict(),
        message="Mission cancelled.",
    )


@missions_router.post("/{mission_id}/approve-profile", response_model=MissionApprovalActionResponse)
@require_role(Role.ADMIN)
async def approve_mission_profile(
    mission_id: str,
    payload: MissionApprovalActionRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Approve a pending HITL profile activation or rollback request."""
    from monika.interfaces.dashboard.routes import config as config_mod

    eff_container = container if isinstance(container, ServiceContainer) else resolve_dashboard_container()
    store = resolve_port("mission_store_port", MissionStorePort)
    approval = await store.get_approval(payload.approval_id)
    if approval is None or approval.mission_id != mission_id:
        return _not_found("Approval", payload.approval_id)
    if approval.status != "PENDING":
        return _validation_error(f"Approval '{approval.approval_id}' is already {approval.status}")

    settings_path = Path(config_mod._resolve_settings_path())
    reloaded = False

    if approval.action_type == "rollback_strategy_profile":
        try:
            _, written = await asyncio.to_thread(
                StrategyProfileService.rollback_previous_profile,
                target_path=settings_path,
                publish_reload=True,
            )
            updated_settings = await asyncio.to_thread(load_settings, str(written))
            reloaded = config_mod.reload_runtime_components(updated_settings, container=eff_container)
        except Exception as err:
            return _validation_error(f"Rollback failed: {err}")
    else:
        try:
            spec = StrategyProfileService.get_profile(approval.profile_id)
        except ValueError as err:
            return _validation_error(str(err))

        cert_ok = True
        if getattr(spec, "is_custom", False):
            custom_spec = load_custom_profiles().get(spec.profile_id)
            if custom_spec is None:
                return _validation_error(f"Custom profile '{spec.profile_id}' not found on disk")
            from monika.domain.risk._approval_models import _resolve_mandate_secret

            active_sec, prev_sec, _ = _resolve_mandate_secret()
            cert_ok, cert_msg = verify_profile_certification_signature(
                custom_spec, active_secret=active_sec, previous_secret=prev_sec
            )
            if not cert_ok:
                return _validation_error(f"Certification HMAC verification failed: {cert_msg}")

        current_settings = await asyncio.to_thread(load_settings, str(settings_path)) if settings_path.exists() else {}
        pt_cfg = (
            (current_settings.get("trading", {}).get("paper_trading")) or current_settings.get("paper_trading") or {}
        )
        is_paper = bool(pt_cfg.get("enabled", True)) if isinstance(pt_cfg, dict) else True
        is_live = not is_paper
        if is_live:
            grad_status = await ConfigManagementService.check_paper_graduation(None, current_settings)
            if not grad_status.passed:
                return _validation_error(grad_status.reason, status_key="graduation_blocked")

        decay_mon = StrategyDecayMonitor.get_instance()
        ev_store = get_default_evidence_store()
        default_sym = spec.asset_universe[0] if spec.asset_universe else "XAUUSD"
        for sid in spec.custom_strategy_ids:
            decay_mon.seed_certified_strategy(sid, live_certified=is_live)
            if ev_store is not None and hasattr(ev_store, "record_evidence"):
                ev_store.record_evidence(
                    strategy_id=sid,
                    symbol=default_sym,
                    timeframe="H1",
                    data_window_end=datetime.now(timezone.utc),
                    gross_return=float((approval.payload or {}).get("gross_return", 0.15)),
                    total_trades=int((approval.payload or {}).get("total_trades", 150)),
                )

        written = await asyncio.to_thread(
            StrategyProfileService.apply_profile,
            spec.profile_id,
            preserve_paper_trading=True,
            preserve_live_if_graduated=is_live,
            account_fr53_graduated=is_live,
            certification_verified=cert_ok,
            target_path=settings_path,
            publish_reload=True,
        )
        updated_settings = await asyncio.to_thread(load_settings, str(written))
        reloaded = config_mod.reload_runtime_components(updated_settings, container=eff_container)

    await store.resolve_approval(
        approval.approval_id,
        status="APPROVED",
        resolved_by="dashboard_admin",
        resolution_note=payload.note or "",
    )
    await _broadcast_mission_updated(mission_id, "approval_approved")
    await broadcast_live_event(
        "config_updated",
        {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "mission_id": mission_id,
            "approval_id": approval.approval_id,
            "profile_id": approval.profile_id,
            "reloaded": reloaded,
        },
    )
    return MissionApprovalActionResponse(
        status="success",
        mission_id=mission_id,
        approval_id=approval.approval_id,
        action_type=approval.action_type,
        profile_id=approval.profile_id,
        approval_status="APPROVED",
        target_mode=approval.target_mode,
        reloaded=reloaded,
        message=f"Approval '{approval.approval_id}' approved and applied.",
    )


@missions_router.post("/{mission_id}/reject-profile", response_model=MissionApprovalActionResponse)
@require_role(Role.ADMIN)
async def reject_mission_profile(
    mission_id: str,
    payload: MissionApprovalActionRequest,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """Reject a pending HITL profile activation or rollback request."""
    store = resolve_port("mission_store_port", MissionStorePort)
    approval = await store.get_approval(payload.approval_id)
    if approval is None or approval.mission_id != mission_id:
        return _not_found("Approval", payload.approval_id)
    if approval.status != "PENDING":
        return _validation_error(f"Approval '{approval.approval_id}' is already {approval.status}")

    await store.resolve_approval(
        approval.approval_id,
        status="REJECTED",
        resolved_by="dashboard_admin",
        resolution_note=payload.note or "",
    )
    await _broadcast_mission_updated(mission_id, "approval_rejected")
    return MissionApprovalActionResponse(
        status="success",
        mission_id=mission_id,
        approval_id=approval.approval_id,
        action_type=approval.action_type,
        profile_id=approval.profile_id,
        approval_status="REJECTED",
        target_mode=approval.target_mode,
        reloaded=None,
        message=f"Approval '{approval.approval_id}' rejected.",
    )


@missions_router.get("/{mission_id}/deliverables", response_model=MissionDeliverablesResponse)
@require_role(Role.VIEWER)
async def list_mission_deliverables(
    mission_id: str,
    request: Request,
    container: ServiceContainer = _CONTAINER_DEP,
) -> Any:
    """List sanitized deliverable paths and metadata for a mission."""
    store = resolve_port("mission_store_port", MissionStorePort)
    mission = await store.get_mission(mission_id)
    if mission is None:
        return _not_found("Mission", mission_id)

    deliverables = _sanitize_deliverables(mission.deliverable_paths)
    return MissionDeliverablesResponse(
        status="success",
        mission_id=mission_id,
        count=len(deliverables),
        deliverables=deliverables,
    )
