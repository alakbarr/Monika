# ==============================================================================
# File: application/orchestrator/autonomous_executive_daemon.py
# ==============================================================================

"""
Always-On Single-Leader Autonomous Executive Daemon.

Coordinates Monika's 30s supervision loop under a monotonic fencing-token leader lease
(`monika_executive_leader`) to guarantee zero split-brain across API/Worker/Scheduler nodes:
1. Acquire/renew leader lease (standby safely if another active leader holds it).
2. Respect flexible AI budget (`autonomous` bucket pause + optional hourly cap when enforced).
3. Evaluate pending proactive Lead proposals (approve Tier 0/1 -> directive, escalate Tier 2+).
4. Detect stale running/pending directives -> bounded retry or escalate.
5. Check StrategyDecayMonitor rollback + open self-healing remediations.
6. Dispatch scheduled Executive Digest briefings cleanly.
"""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
import logging
import os
import secrets
import socket
import time
from typing import Any, Callable, Mapping, Optional

from monika.application.orchestrator.autonomous_self_healing import (
    TIER2_MUTATION_COMPONENTS,
    TIER3_PROTECTED_COMPONENTS,
    AutonomousSelfHealingEngine,
)
from monika.application.orchestrator.executive_reporting_service import ExecutiveReportingService
from monika.application.services.agent_room_service import AgentRoomService
from monika.core.container import get_container, resolve_port
from monika.core.primitives.event_bus import AgentDirectiveIssuedEvent, get_event_bus
from monika.domain.agents.hierarchy import MONIKA_AGENT_ID, get_group_spec
from monika.domain.ports.orchestration_store_port import OrchestrationStorePort
from monika.domain.ports.settings_vault_port import SettingsRuntimeOpsPort

logger = logging.getLogger("TradingAgent.Orchestrator.ExecutiveDaemon")

LEADER_LEASE_KEY = "monika_executive_leader"


def _parse_iso_dt(raw: object) -> Optional[datetime]:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


class AutonomousExecutiveDaemon:
    """Single-leader always-on autonomous supervision loop for Monika Main Agent."""

    def __init__(
        self,
        *,
        settings: Optional[Mapping[str, Any]] = None,
        owner_id: Optional[str] = None,
        self_healing: Optional[AutonomousSelfHealingEngine] = None,
        reporting: Optional[ExecutiveReportingService] = None,
        stale_directive_seconds: float = 900.0,
        clock_fn: Callable[[], float] = time.monotonic,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._settings = dict(settings) if isinstance(settings, Mapping) else {}
        self._owner_id = owner_id or f"{socket.gethostname()}:{os.getpid()}:{secrets.token_hex(3)}"
        self._reporting = reporting or ExecutiveReportingService(
            settings=self._settings, session_factory=session_factory
        )
        self._self_healing = self_healing or AutonomousSelfHealingEngine(
            reporting=self._reporting, settings=self._settings, session_factory=session_factory
        )
        self._stale_directive_s = max(60.0, float(stale_directive_seconds))
        self._clock = clock_fn
        self._session_factory = session_factory
        self._stop_event = asyncio.Event()
        self._is_leader = False
        self._fencing_token = 0
        self._hourly_actions: deque[float] = deque()
        self._last_tick_at: Optional[str] = None

    @property
    def owner_id(self) -> str:
        return self._owner_id

    @property
    def is_leader(self) -> bool:
        return self._is_leader

    @property
    def fencing_token(self) -> int:
        return self._fencing_token

    def configure(self, *, settings: Optional[Mapping[str, Any]] = None) -> None:
        if isinstance(settings, Mapping):
            self._settings = dict(settings)
            self._reporting.configure(settings=self._settings)
            self._self_healing.configure(settings=self._settings)

    def _orch_cfg(self) -> Mapping[str, Any]:
        raw = self._settings.get("autonomous_orchestrator")
        return raw if isinstance(raw, Mapping) else {}

    def status_snapshot(self) -> dict[str, Any]:
        """Return daemon runtime status for Executive Pulse & API introspection."""
        return {
            "owner_id": self._owner_id,
            "is_leader": self._is_leader,
            "fencing_token": self._fencing_token,
            "last_tick_at": self._last_tick_at,
            "enabled": bool(self._orch_cfg().get("enabled", True)),
        }

    def _consume_hourly_action_budget(self) -> bool:
        """Enforce optional hourly autonomous cap only when `cycle_limits_enforce` is True and cap > 0."""
        cfg = self._orch_cfg()
        if not bool(cfg.get("cycle_limits_enforce", False)):
            return True
        cap = int(cfg.get("max_autonomous_actions_per_hour", 0) or 0)
        if cap <= 0:
            return True
        now = self._clock()
        while self._hourly_actions and (now - self._hourly_actions[0]) > 3600.0:
            self._hourly_actions.popleft()
        if len(self._hourly_actions) >= cap:
            return False
        self._hourly_actions.append(now)
        return True

    async def _is_autonomous_budget_paused(self) -> bool:
        if not get_container().has("settings_runtime_ops"):
            return False
        try:
            ops = resolve_port("settings_runtime_ops", SettingsRuntimeOpsPort)
            status = await ops.get_budget_status(settings=self._settings)
            bucket = status.get("autonomous")
            return isinstance(bucket, Mapping) and bool(bucket.get("paused", False))
        except Exception as exc:
            logger.debug("[ExecutiveDaemon] Budget check note: %s", exc)
            return False

    async def _process_pending_proposals(self, orch: OrchestrationStorePort) -> int:
        processed = 0
        proposals = await orch.list_proposals(status="pending", limit=20, tx_opener=self._session_factory)
        for prop in proposals:
            pid = str(prop.get("proposal_id") or "")
            gid = str(prop.get("group_id") or "")
            proposer = str(prop.get("proposer_role") or "")
            title = str(prop.get("title") or "")
            rationale = str(prop.get("rationale") or "")
            combined_low = f"{title} {rationale} {prop.get('proposed_action_json') or ''}".lower()
            is_sensitive = any(
                tok in combined_low for tok in (*TIER3_PROTECTED_COMPONENTS, *TIER2_MUTATION_COMPONENTS, "live")
            )
            if is_sensitive:
                continue
            spec = get_group_spec(gid)
            if spec is None or not self._consume_hourly_action_budget():
                continue
            dir_id = f"dir_{secrets.token_hex(6)}"
            target = proposer if proposer in spec.members else spec.lead_role
            await orch.decide_proposal(
                proposal_id=pid,
                status="approved",
                decided_by=MONIKA_AGENT_ID,
                decision_notes="Auto-approved Tier-0/1 non-capital Lead proposal by Monika.",
                tx_opener=self._session_factory,
            )
            raw_prio = prop.get("priority")
            await orch.create_directive(
                directive_id=dir_id,
                group_id=spec.group_id,
                target_role=target,
                issuer_role=MONIKA_AGENT_ID,
                objective=f"[PROPOSAL APPROVED] {title}: {rationale[:300]}",
                idempotency_key=f"prop:{pid}",
                fencing_token=self._fencing_token,
                priority=raw_prio if isinstance(raw_prio, int) else 2,
                eval_mode="async",
                tx_opener=self._session_factory,
            )
            await get_event_bus().publish(
                AgentDirectiveIssuedEvent(
                    directive_id=dir_id,
                    group_id=spec.group_id,
                    target_role=target,
                    issuer_role=MONIKA_AGENT_ID,
                    objective=title,
                )
            )
            if get_container().has("agent_room_store"):
                await AgentRoomService.post_room_activity(
                    group_id=spec.group_id,
                    sender_role=MONIKA_AGENT_ID,
                    target_role=target,
                    content=f"[MONIKA APPROVED PROPOSAL] {title} -> Directive `{dir_id}` assigned to `{target}`.",
                    message_type="proposal",
                    metadata={"proposal_id": pid, "directive_id": dir_id},
                    session_factory=self._session_factory,
                )
            processed += 1
        return processed

    async def _supervise_stale_directives(self, orch: OrchestrationStorePort, now_utc: datetime) -> int:
        escalated = 0
        cutoff = now_utc - timedelta(seconds=self._stale_directive_s)
        max_rev = int(self._orch_cfg().get("max_revision_loops", 2) or 2)
        for status_filter in ("pending", "running"):
            rows = await orch.list_directives(status=status_filter, limit=30, tx_opener=self._session_factory)
            for row in rows:
                updated_at = _parse_iso_dt(row.get("updated_at")) or _parse_iso_dt(row.get("created_at"))
                if updated_at is None or updated_at > cutoff:
                    continue
                did = str(row.get("directive_id") or "")
                gid = str(row.get("group_id") or "")
                target = str(row.get("target_role") or "")
                raw_rev = row.get("revision_count")
                rev = raw_rev if isinstance(raw_rev, int) else 0
                if (now_utc - updated_at).total_seconds() > 86400.0:
                    await orch.update_directive_status(
                        directive_id=did,
                        status="failed",
                        error_text="Expired during extended downtime (>24h).",
                        tx_opener=self._session_factory,
                    )
                    escalated += 1
                    continue
                if rev < max_rev and self._consume_hourly_action_budget():
                    await orch.update_directive_status(
                        directive_id=did,
                        status="pending",
                        revision_count=rev + 1,
                        error_text="Stalled directive nudged by Monika Executive Daemon.",
                        tx_opener=self._session_factory,
                    )
                    if get_container().has("agent_room_store"):
                        await AgentRoomService.post_room_activity(
                            group_id=gid,
                            sender_role=MONIKA_AGENT_ID,
                            target_role=target,
                            content=f"[MONIKA NUDGE] Directive `{did}` stalled >{int(self._stale_directive_s)}s; retry #{rev + 1}.",
                            message_type="delegation",
                            session_factory=self._session_factory,
                        )
                else:
                    await orch.update_directive_status(
                        directive_id=did,
                        status="failed",
                        error_text="Exceeded max revision retries after stall.",
                        tx_opener=self._session_factory,
                    )
                    await self._self_healing.remediate_incident(
                        fingerprint=f"stalled_directive:{did}",
                        component=f"{gid}/stale_task",
                        summary=f"Directive '{did}' for '{target}' stalled beyond max retries.",
                        severity="P1",
                        tier=1,
                    )
                escalated += 1
        return escalated

    async def run_tick(self, *, now_utc: Optional[datetime] = None) -> dict[str, Any]:
        """Execute one single-leader autonomous supervision cycle."""
        ts = now_utc or datetime.now(timezone.utc)
        self._last_tick_at = ts.isoformat()
        if not bool(self._orch_cfg().get("enabled", True)):
            return {"status": "disabled"}
        if not get_container().has("orchestration_store"):
            return {"status": "store_unavailable"}

        orch = resolve_port("orchestration_store", OrchestrationStorePort)
        ttl_s = int(self._orch_cfg().get("lease_ttl_seconds", 90) or 90)
        is_leader, token, _ = await orch.acquire_or_renew_lease(
            lease_key=LEADER_LEASE_KEY,
            owner_id=self._owner_id,
            ttl_seconds=ttl_s,
            tx_opener=self._session_factory,
        )
        self._is_leader = is_leader
        self._fencing_token = token
        if not is_leader:
            return {"status": "standby", "fencing_token": token}

        rollback_res = await self._self_healing.check_strategy_decay_and_rollback()
        if await self._is_autonomous_budget_paused():
            return {"status": "budget_paused", "fencing_token": token, "decay_rollback": rollback_res}

        proposals_done = await self._process_pending_proposals(orch)
        stalled_done = await self._supervise_stale_directives(orch, ts)
        digest_res = await self._reporting.send_executive_digest(
            now_utc=ts, settings=self._settings, session_factory=self._session_factory
        )
        return {
            "status": "leader_tick_ok",
            "fencing_token": token,
            "proposals_processed": proposals_done,
            "stalled_handled": stalled_done,
            "decay_rollback": rollback_res,
            "digest_sent": bool(digest_res.get("sent", False)),
        }

    async def run_forever(self) -> None:
        """Continuous daemon loop cancelled cooperatively via `stop()` or task cancellation."""
        self._stop_event.clear()
        while not self._stop_event.is_set():
            try:
                await self.run_tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("[ExecutiveDaemon] Supervision tick failed: %s", exc)
            tick_s = max(0.05, float(self._orch_cfg().get("tick_interval_seconds", 30) or 30))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=tick_s)
            except TimeoutError:
                continue

    async def stop(self) -> None:
        """Signal shutdown and release leader lease cleanly if currently held."""
        self._stop_event.set()
        if self._is_leader and get_container().has("orchestration_store"):
            try:
                orch = resolve_port("orchestration_store", OrchestrationStorePort)
                await orch.release_lease(
                    lease_key=LEADER_LEASE_KEY,
                    owner_id=self._owner_id,
                    tx_opener=self._session_factory,
                )
            except Exception as exc:
                logger.debug("[ExecutiveDaemon] Lease release on stop note: %s", exc)
        self._is_leader = False


__all__ = ["AutonomousExecutiveDaemon", "LEADER_LEASE_KEY"]
