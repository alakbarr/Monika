# ==============================================================================
# File: infrastructure/database/repositories/orchestration_repository.py
# ==============================================================================

"""SQLAlchemy implementation of `OrchestrationStorePort` for leader leases, directives, incidents, proposals & feedback."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, AsyncContextManager, Optional

from sqlalchemy import desc, select
from sqlalchemy.exc import IntegrityError

from monika.core.primitives.clock import ensure_utc
from monika.domain.ports.orchestration_store_port import OrchestrationStorePort
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.domain_models.base import _utcnow
from monika.infrastructure.database.models import (
    AgentDirective,
    AgentFeedbackRecord,
    AutonomousIncident,
    OrchestrationLease,
    ProactiveProposal,
)
from monika.infrastructure.database.repositories._common import open_repository_tx, utc_iso


def _open_tx(tx_opener: Optional[object] = None) -> AsyncContextManager[Any]:
    return open_repository_tx(tx_opener=tx_opener, default_opener=db_mod.get_write_session)


def _serialize_lease(row: OrchestrationLease) -> dict[str, object]:
    return {
        "lease_key": row.lease_key,
        "owner_id": row.owner_id,
        "fencing_token": int(row.fencing_token),
        "acquired_at": utc_iso(row.acquired_at),
        "heartbeat_at": utc_iso(row.heartbeat_at),
        "expires_at": utc_iso(row.expires_at),
        "metadata_json": row.metadata_json,
    }


def _serialize_directive(row: AgentDirective) -> dict[str, object]:
    return {
        "directive_id": row.directive_id,
        "group_id": row.group_id,
        "target_role": row.target_role,
        "issuer_role": row.issuer_role,
        "objective": row.objective,
        "status": row.status,
        "idempotency_key": row.idempotency_key,
        "fencing_token": int(row.fencing_token),
        "priority": int(row.priority),
        "hop_count": int(row.hop_count),
        "revision_count": int(row.revision_count),
        "parent_directive_id": row.parent_directive_id,
        "eval_mode": row.eval_mode,
        "result_summary": row.result_summary,
        "error_text": row.error_text,
        "metadata_json": row.metadata_json,
        "created_at": utc_iso(row.created_at),
        "updated_at": utc_iso(row.updated_at),
        "completed_at": utc_iso(row.completed_at),
    }


def _serialize_incident(row: AutonomousIncident) -> dict[str, object]:
    return {
        "incident_id": row.incident_id,
        "fingerprint": row.fingerprint,
        "severity": row.severity,
        "tier": int(row.tier),
        "component": row.component,
        "summary": row.summary,
        "status": row.status,
        "occurrence_count": int(row.occurrence_count),
        "actions_taken_json": row.actions_taken_json,
        "resolution_notes": row.resolution_notes,
        "first_seen_at": utc_iso(row.first_seen_at),
        "last_seen_at": utc_iso(row.last_seen_at),
        "resolved_at": utc_iso(row.resolved_at),
    }


def _serialize_proposal(row: ProactiveProposal) -> dict[str, object]:
    return {
        "proposal_id": row.proposal_id,
        "group_id": row.group_id,
        "proposer_role": row.proposer_role,
        "title": row.title,
        "rationale": row.rationale,
        "proposed_action_json": row.proposed_action_json,
        "priority": int(row.priority),
        "status": row.status,
        "decided_by": row.decided_by,
        "decision_notes": row.decision_notes,
        "created_at": utc_iso(row.created_at),
        "decided_at": utc_iso(row.decided_at),
    }


def _serialize_feedback(row: AgentFeedbackRecord) -> dict[str, object]:
    return {
        "feedback_id": row.feedback_id,
        "group_id": row.group_id,
        "target_role": row.target_role,
        "verdict": row.verdict,
        "feedback_summary": row.feedback_summary,
        "eval_source": row.eval_source,
        "directive_id": row.directive_id,
        "report_id": row.report_id,
        "memory_key": row.memory_key,
        "created_at": utc_iso(row.created_at),
    }


class SqlAlchemyOrchestrationRepository(OrchestrationStorePort):
    """SQLAlchemy repository implementing `OrchestrationStorePort`."""

    async def acquire_or_renew_lease(
        self,
        *,
        lease_key: str,
        owner_id: str,
        ttl_seconds: int,
        metadata_json: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> tuple[bool, int, dict[str, object]]:
        from sqlalchemy import update

        now = _utcnow()
        new_expiry = now + timedelta(seconds=max(5, int(ttl_seconds)))
        async with _open_tx(tx_opener) as session:
            bind = getattr(session, "get_bind", lambda: None)()
            is_pg = getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"
            sel = select(OrchestrationLease).where(OrchestrationLease.lease_key == lease_key)
            if is_pg:
                sel = sel.with_for_update()
            existing = (await session.execute(sel)).scalar_one_or_none()
            if existing is None:
                row = OrchestrationLease(
                    lease_key=lease_key,
                    owner_id=owner_id,
                    fencing_token=1,
                    acquired_at=now,
                    heartbeat_at=now,
                    expires_at=new_expiry,
                    metadata_json=metadata_json,
                )
                try:
                    async with session.begin_nested():
                        session.add(row)
                        await session.flush()
                    await session.commit()
                    await session.refresh(row)
                    return True, int(row.fencing_token), _serialize_lease(row)
                except IntegrityError:
                    await session.rollback()
                    raced = (
                        await session.execute(
                            select(OrchestrationLease).where(OrchestrationLease.lease_key == lease_key)
                        )
                    ).scalar_one_or_none()
                    if raced is None:
                        return False, 0, {}
                    return (
                        str(raced.owner_id) == owner_id,
                        int(raced.fencing_token),
                        _serialize_lease(raced),
                    )

            prev_token = int(existing.fencing_token)
            if str(existing.owner_id) == owner_id:
                vals: dict[str, Any] = {"heartbeat_at": now, "expires_at": new_expiry}
                if metadata_json is not None:
                    vals["metadata_json"] = metadata_json
                res = await session.execute(
                    update(OrchestrationLease)
                    .where(
                        OrchestrationLease.lease_key == lease_key,
                        OrchestrationLease.owner_id == owner_id,
                    )
                    .values(**vals)
                    .execution_options(synchronize_session=False)
                )
                if int(getattr(res, "rowcount", 0) or 0) == 1:
                    await session.commit()
                    await session.refresh(existing)
                    return True, int(existing.fencing_token), _serialize_lease(existing)
                await session.rollback()
                raced = (
                    await session.execute(select(OrchestrationLease).where(OrchestrationLease.lease_key == lease_key))
                ).scalar_one_or_none()
                return (
                    (str(raced.owner_id) == owner_id, int(raced.fencing_token), _serialize_lease(raced))
                    if raced is not None
                    else (False, 0, {})
                )

            # RC-20: Atomic CAS takeover requiring exact fencing_token & expired lease.
            cas_res = await session.execute(
                update(OrchestrationLease)
                .where(
                    OrchestrationLease.lease_key == lease_key,
                    OrchestrationLease.expires_at <= now,
                    OrchestrationLease.fencing_token == prev_token,
                )
                .values(
                    owner_id=owner_id,
                    fencing_token=prev_token + 1,
                    acquired_at=now,
                    heartbeat_at=now,
                    expires_at=new_expiry,
                    metadata_json=metadata_json,
                )
                .execution_options(synchronize_session=False)
            )
            if int(getattr(cas_res, "rowcount", 0) or 0) == 1:
                await session.commit()
                await session.refresh(existing)
                return True, int(existing.fencing_token), _serialize_lease(existing)

            await session.rollback()
            holder = (
                await session.execute(select(OrchestrationLease).where(OrchestrationLease.lease_key == lease_key))
            ).scalar_one_or_none()
            if holder is None:
                return False, 0, {}
            return False, int(holder.fencing_token), _serialize_lease(holder)

    async def release_lease(
        self,
        *,
        lease_key: str,
        owner_id: str,
        tx_opener: Optional[object] = None,
    ) -> bool:
        now = _utcnow()
        async with _open_tx(tx_opener) as session:
            row = (
                await session.execute(select(OrchestrationLease).where(OrchestrationLease.lease_key == lease_key))
            ).scalar_one_or_none()
            if row is None or str(row.owner_id) != owner_id:
                return False
            row.expires_at = now - timedelta(seconds=1)
            await session.commit()
            return True

    async def get_active_lease(
        self,
        *,
        lease_key: str,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        now = _utcnow()
        async with _open_tx(tx_opener) as session:
            row = (
                await session.execute(select(OrchestrationLease).where(OrchestrationLease.lease_key == lease_key))
            ).scalar_one_or_none()
            if row is None:
                return None
            exp_utc = ensure_utc(row.expires_at)
            if exp_utc is None or exp_utc <= now:
                return None
            return _serialize_lease(row)

    async def create_directive(
        self,
        *,
        directive_id: str,
        group_id: str,
        target_role: str,
        issuer_role: str,
        objective: str,
        idempotency_key: str,
        fencing_token: int = 0,
        priority: int = 2,
        hop_count: int = 0,
        revision_count: int = 0,
        parent_directive_id: Optional[str] = None,
        eval_mode: str = "async",
        metadata_json: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> tuple[dict[str, object], bool]:
        now = _utcnow()
        async with _open_tx(tx_opener) as session:
            existing = (
                await session.execute(select(AgentDirective).where(AgentDirective.idempotency_key == idempotency_key))
            ).scalar_one_or_none()
            if existing is not None:
                return _serialize_directive(existing), False

            row = AgentDirective(
                directive_id=directive_id,
                group_id=group_id,
                target_role=target_role,
                issuer_role=issuer_role,
                objective=objective,
                status="pending",
                idempotency_key=idempotency_key,
                fencing_token=int(fencing_token),
                priority=int(priority),
                hop_count=int(hop_count),
                revision_count=int(revision_count),
                parent_directive_id=parent_directive_id,
                eval_mode=eval_mode,
                metadata_json=metadata_json,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            try:
                await session.commit()
                await session.refresh(row)
                return _serialize_directive(row), True
            except IntegrityError:
                await session.rollback()
                raced = (
                    await session.execute(
                        select(AgentDirective).where(AgentDirective.idempotency_key == idempotency_key)
                    )
                ).scalar_one_or_none()
                if raced is not None:
                    return _serialize_directive(raced), False
                raise

    async def get_directive(
        self,
        *,
        directive_id: str,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener) as session:
            row = (
                await session.execute(select(AgentDirective).where(AgentDirective.directive_id == directive_id))
            ).scalar_one_or_none()
            return _serialize_directive(row) if row is not None else None

    async def update_directive_status(
        self,
        *,
        directive_id: str,
        status: str,
        result_summary: Optional[str] = None,
        error_text: Optional[str] = None,
        revision_count: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        now = _utcnow()
        async with _open_tx(tx_opener) as session:
            row = (
                await session.execute(select(AgentDirective).where(AgentDirective.directive_id == directive_id))
            ).scalar_one_or_none()
            if row is None:
                return None
            row.status = status
            row.updated_at = now
            if result_summary is not None:
                row.result_summary = result_summary
            if error_text is not None:
                row.error_text = error_text
            if revision_count is not None:
                row.revision_count = int(revision_count)
            if status in ("completed", "failed", "cancelled", "escalated"):
                row.completed_at = now
            await session.commit()
            await session.refresh(row)
            return _serialize_directive(row)

    async def list_directives(
        self,
        *,
        group_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        bounded = max(1, min(200, int(limit)))
        async with _open_tx(tx_opener) as session:
            stmt = select(AgentDirective)
            if group_id is not None:
                stmt = stmt.where(AgentDirective.group_id == group_id)
            if status is not None:
                stmt = stmt.where(AgentDirective.status == status)
            stmt = stmt.order_by(AgentDirective.priority.asc(), desc(AgentDirective.created_at)).limit(bounded)
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_directive(r) for r in rows]

    async def create_or_update_incident(
        self,
        *,
        incident_id: str,
        fingerprint: str,
        severity: str,
        tier: int,
        component: str,
        summary: str,
        status: str = "open",
        actions_taken_json: Optional[str] = None,
        resolution_notes: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> tuple[dict[str, object], bool]:
        now = _utcnow()
        async with _open_tx(tx_opener) as session:
            existing = (
                await session.execute(select(AutonomousIncident).where(AutonomousIncident.fingerprint == fingerprint))
            ).scalar_one_or_none()
            if existing is not None:
                existing.occurrence_count = int(existing.occurrence_count) + 1
                existing.severity = severity
                existing.tier = int(tier)
                existing.summary = summary
                existing.status = status
                existing.last_seen_at = now
                if actions_taken_json is not None:
                    existing.actions_taken_json = actions_taken_json
                if resolution_notes is not None:
                    existing.resolution_notes = resolution_notes
                existing.resolved_at = now if status == "resolved" else None
                await session.commit()
                await session.refresh(existing)
                return _serialize_incident(existing), False

            row = AutonomousIncident(
                incident_id=incident_id,
                fingerprint=fingerprint,
                severity=severity,
                tier=int(tier),
                component=component,
                summary=summary,
                status=status,
                occurrence_count=1,
                actions_taken_json=actions_taken_json,
                resolution_notes=resolution_notes,
                first_seen_at=now,
                last_seen_at=now,
                resolved_at=now if status == "resolved" else None,
            )
            session.add(row)
            try:
                await session.commit()
                await session.refresh(row)
                return _serialize_incident(row), True
            except IntegrityError:
                await session.rollback()
                raced = (
                    await session.execute(
                        select(AutonomousIncident).where(AutonomousIncident.fingerprint == fingerprint)
                    )
                ).scalar_one_or_none()
                if raced is not None:
                    return _serialize_incident(raced), False
                raise

    async def list_incidents(
        self,
        *,
        status: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        bounded = max(1, min(200, int(limit)))
        async with _open_tx(tx_opener) as session:
            stmt = select(AutonomousIncident)
            if status is not None:
                stmt = stmt.where(AutonomousIncident.status == status)
            stmt = stmt.order_by(desc(AutonomousIncident.last_seen_at)).limit(bounded)
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_incident(r) for r in rows]

    async def resolve_incident(
        self,
        *,
        incident_id: str,
        status: str = "resolved",
        resolution_notes: Optional[str] = None,
        actions_taken_json: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        now = _utcnow()
        async with _open_tx(tx_opener) as session:
            row = (
                await session.execute(select(AutonomousIncident).where(AutonomousIncident.incident_id == incident_id))
            ).scalar_one_or_none()
            if row is None:
                return None
            row.status = status
            row.last_seen_at = now
            row.resolved_at = now if status == "resolved" else row.resolved_at
            if resolution_notes is not None:
                row.resolution_notes = resolution_notes
            if actions_taken_json is not None:
                row.actions_taken_json = actions_taken_json
            await session.commit()
            await session.refresh(row)
            return _serialize_incident(row)

    async def create_proposal(
        self,
        *,
        proposal_id: str,
        group_id: str,
        proposer_role: str,
        title: str,
        rationale: str,
        proposed_action_json: Optional[str] = None,
        priority: int = 2,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        now = _utcnow()
        async with _open_tx(tx_opener) as session:
            row = ProactiveProposal(
                proposal_id=proposal_id,
                group_id=group_id,
                proposer_role=proposer_role,
                title=title,
                rationale=rationale,
                proposed_action_json=proposed_action_json,
                priority=int(priority),
                status="pending",
                created_at=now,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _serialize_proposal(row)

    async def list_proposals(
        self,
        *,
        status: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        bounded = max(1, min(200, int(limit)))
        async with _open_tx(tx_opener) as session:
            stmt = select(ProactiveProposal)
            if status is not None:
                stmt = stmt.where(ProactiveProposal.status == status)
            stmt = stmt.order_by(ProactiveProposal.priority.asc(), desc(ProactiveProposal.created_at)).limit(bounded)
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_proposal(r) for r in rows]

    async def decide_proposal(
        self,
        *,
        proposal_id: str,
        status: str,
        decided_by: str,
        decision_notes: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        now = _utcnow()
        async with _open_tx(tx_opener) as session:
            row = (
                await session.execute(select(ProactiveProposal).where(ProactiveProposal.proposal_id == proposal_id))
            ).scalar_one_or_none()
            if row is None:
                return None
            row.status = status
            row.decided_by = decided_by
            row.decision_notes = decision_notes
            row.decided_at = now
            await session.commit()
            await session.refresh(row)
            return _serialize_proposal(row)

    async def record_feedback(
        self,
        *,
        feedback_id: str,
        group_id: str,
        target_role: str,
        verdict: str,
        feedback_summary: str,
        eval_source: str = "deterministic",
        directive_id: Optional[str] = None,
        report_id: Optional[int] = None,
        memory_key: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]:
        now = _utcnow()
        async with _open_tx(tx_opener) as session:
            row = AgentFeedbackRecord(
                feedback_id=feedback_id,
                group_id=group_id,
                target_role=target_role,
                verdict=verdict,
                feedback_summary=feedback_summary,
                eval_source=eval_source,
                directive_id=directive_id,
                report_id=report_id,
                memory_key=memory_key,
                created_at=now,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _serialize_feedback(row)

    async def list_feedback(
        self,
        *,
        group_id: Optional[str] = None,
        target_role: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        bounded = max(1, min(200, int(limit)))
        async with _open_tx(tx_opener) as session:
            stmt = select(AgentFeedbackRecord)
            if group_id is not None:
                stmt = stmt.where(AgentFeedbackRecord.group_id == group_id)
            if target_role is not None:
                stmt = stmt.where(AgentFeedbackRecord.target_role == target_role)
            stmt = stmt.order_by(desc(AgentFeedbackRecord.created_at)).limit(bounded)
            rows = (await session.execute(stmt)).scalars().all()
            return [_serialize_feedback(r) for r in rows]


__all__ = ["SqlAlchemyOrchestrationRepository"]
