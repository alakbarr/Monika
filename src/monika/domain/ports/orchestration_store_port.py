# ==============================================================================
# File: domain/ports/orchestration_store_port.py
# ==============================================================================

"""Typed domain persistence port for the durable Autonomous Orchestration Control Plane."""

from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable


@runtime_checkable
class OrchestrationStorePort(Protocol):
    """Persistence contract for leader leases, directives, incidents, proposals, and feedback."""

    async def acquire_or_renew_lease(
        self,
        *,
        lease_key: str,
        owner_id: str,
        ttl_seconds: int,
        metadata_json: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> tuple[bool, int, dict[str, object]]:
        """Acquire an expired/vacant lease or renew held lease; returns (is_leader, fencing_token, lease_record)."""
        ...

    async def release_lease(
        self,
        *,
        lease_key: str,
        owner_id: str,
        tx_opener: Optional[object] = None,
    ) -> bool:
        """Release lease only if currently held by owner_id."""
        ...

    async def get_active_lease(
        self,
        *,
        lease_key: str,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        """Return active lease snapshot or None."""
        ...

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
        """Idempotently create a directive; returns (directive_dict, created_new)."""
        ...

    async def get_directive(
        self,
        *,
        directive_id: str,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        """Fetch one directive record by directive_id."""
        ...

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
        """Transition directive status and optionally record outcome or revision increment."""
        ...

    async def list_directives(
        self,
        *,
        group_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        """List directives filtered optionally by group_id and status."""
        ...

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
        """Create or update an incident keyed by deduplicated fingerprint; returns (incident_dict, created_new)."""
        ...

    async def list_incidents(
        self,
        *,
        status: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        """List autonomous incidents ordered most recent first."""
        ...

    async def resolve_incident(
        self,
        *,
        incident_id: str,
        status: str = "resolved",
        resolution_notes: Optional[str] = None,
        actions_taken_json: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        """Mark an incident resolved, suppressed, or escalated."""
        ...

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
        """Submit a proactive proposal from a Lead or subagent for Monika evaluation."""
        ...

    async def list_proposals(
        self,
        *,
        status: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        """List proactive proposals ordered most recent first."""
        ...

    async def decide_proposal(
        self,
        *,
        proposal_id: str,
        status: str,
        decided_by: str,
        decision_notes: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        """Record Monika/Owner decision on a proactive proposal."""
        ...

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
        """Persist Monika's closed-loop evaluation and coaching feedback record."""
        ...

    async def list_feedback(
        self,
        *,
        group_id: Optional[str] = None,
        target_role: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        """List closed-loop feedback records ordered most recent first."""
        ...


__all__ = ["OrchestrationStorePort"]
