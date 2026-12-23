# ==============================================================================
# File: application/orchestrator/autonomous_self_healing.py
# ==============================================================================

"""
MAPE-K Autonomous Self-Healing Engine & 6-Lock Paper Strategy Vault.

Executes strictly tiered remediation with fail-closed invariants:
- Pre-DB Sliding-Window Flap Breaker (max 3/30m in memory, even during DB outage).
- Tier 0 (Deterministic zero-LLM): RepairLedger, stale interrupt cleanup, memory cache warm.
- Tier 1 (Bounded reversible non-capital): Paper-only certified strategy auto-activation
  behind the 6-Lock Vault + automatic StrategyDecayMonitor rollback.
- Tier 2 (Code/Config mutation): Isolated SubagentWorktree + WorkspaceSnapshot + HITL PendingAction.
- Tier 3 (Capital / RiskGate / Kill-Switch / Live Mode / Secrets): ALWAYS FAIL CLOSED + P0.
"""

from __future__ import annotations

import asyncio
from collections import deque
import json
import logging
from pathlib import Path
import secrets
import time
from typing import Any, Callable, Mapping, Optional

from monika.application.agent.chat.pending_actions import PendingAction
from monika.application.analysis.strategies.decay_monitor import DecayState, StrategyDecayMonitor
from monika.application.orchestrator.executive_reporting_service import ExecutiveReportingService
from monika.application.services.agent_interrupt_registry import get_agent_interrupt_registry
from monika.application.services.agent_memory_service import AgentMemoryService
from monika.core.config.custom_strategy_profiles import (
    load_custom_profiles,
    verify_profile_certification_signature,
)
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.core.config.trading_mode import resolve_trading_mode
from monika.core.container import get_container, resolve_port
from monika.core.primitives.event_bus import AutonomousIncidentEvent, EventBus, get_event_bus
from monika.core.primitives.workspace_snapshot import WorkspaceSnapshot
from monika.core.primitives.worktree import SubagentWorktree
from monika.domain.ports.agent_chat_store_port import AgentChatStorePort
from monika.domain.ports.orchestration_store_port import OrchestrationStorePort
from monika.domain.ports.orchestrator_store_port import OrchestratorStorePort
from monika.domain.risk._approval_models import _resolve_mandate_secret

logger = logging.getLogger("TradingAgent.Orchestrator.SelfHealing")

TIER3_PROTECTED_COMPONENTS: frozenset[str] = frozenset(
    {"risk_gate", "kill_switch", "live_trading", "broker_order", "secrets", "vault", "capital"}
)
TIER2_MUTATION_COMPONENTS: frozenset[str] = frozenset({"code_mutation", "config_mutation", "production_code"})


class AutonomousSelfHealingEngine:
    """Tiered self-healing orchestrator obeying Mechanical Fortress fail-closed boundaries."""

    def __init__(
        self,
        *,
        reporting: Optional[ExecutiveReportingService] = None,
        settings: Optional[Mapping[str, Any]] = None,
        max_flaps_per_window: int = 3,
        flap_window_seconds: float = 1800.0,
        min_rr_floor: float = 1.50,
        clock_fn: Callable[[], float] = time.monotonic,
        bus: Optional[EventBus] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._reporting = reporting or ExecutiveReportingService(settings=settings, session_factory=session_factory)
        self._settings = dict(settings) if isinstance(settings, Mapping) else {}
        self._max_flaps = max(1, int(max_flaps_per_window))
        self._flap_window_s = max(60.0, float(flap_window_seconds))
        self._min_rr_floor = float(min_rr_floor)
        self._clock = clock_fn
        self._bus = bus
        self._session_factory = session_factory
        self._flap_timestamps: dict[str, deque[float]] = {}
        self._subscribed = False
        self._active_paper_profile: Optional[str] = None
        self._active_paper_strategy_ids: list[str] = []

    def configure(self, *, settings: Optional[Mapping[str, Any]] = None) -> None:
        if isinstance(settings, Mapping):
            self._settings = dict(settings)
            self._reporting.configure(settings=self._settings)

    def _orch_cfg(self, settings: Optional[Mapping[str, Any]] = None) -> Mapping[str, Any]:
        cfg = settings if isinstance(settings, Mapping) else self._settings
        raw = cfg.get("autonomous_orchestrator")
        return raw if isinstance(raw, Mapping) else {}

    def _allow_remediation_or_trip_flap(self, fingerprint: str) -> bool:
        """Pre-DB sliding-window circuit breaker preventing infinite repair storms."""
        now = self._clock()
        bucket = self._flap_timestamps.setdefault(fingerprint, deque())
        while bucket and (now - bucket[0]) > self._flap_window_s:
            bucket.popleft()
        if len(bucket) >= self._max_flaps:
            return False
        bucket.append(now)
        return True

    async def _persist_incident(
        self,
        *,
        fingerprint: str,
        severity: str,
        tier: int,
        component: str,
        summary: str,
        status: str,
        actions_taken: list[str],
        resolution_notes: Optional[str] = None,
    ) -> Optional[dict[str, object]]:
        if not get_container().has("orchestration_store"):
            return None
        orch = resolve_port("orchestration_store", OrchestrationStorePort)
        row, _ = await orch.create_or_update_incident(
            incident_id=f"inc_{secrets.token_hex(6)}",
            fingerprint=fingerprint,
            severity=severity,
            tier=tier,
            component=component,
            summary=summary,
            status=status,
            actions_taken_json=json.dumps(actions_taken),
            resolution_notes=resolution_notes,
            tx_opener=self._session_factory,
        )
        return row

    async def _stage_hitl_pending_action(self, action: PendingAction) -> bool:
        if not get_container().has("agent_chat_store"):
            return False
        chat_store = resolve_port("agent_chat_store", AgentChatStorePort)
        async with chat_store.open_tx() as tx:
            await chat_store.upsert_pending_action(
                tx=tx,
                action_id=action.action_id,
                payload_json=json.dumps(action.to_dict()),
                description=action.description,
            )
        return True

    async def _run_tier0(self, *, component: str, fingerprint: str) -> list[str]:
        actions: list[str] = []
        low = component.strip().lower()
        if any(k in low for k in ("repair_ledger", "wal", "db", "storage", "sqlite")) and get_container().has(
            "orchestrator_store"
        ):
            orch_store = resolve_port("orchestrator_store", OrchestratorStorePort)
            res = await asyncio.to_thread(orch_store.run_startup_repair_ledger)
            actions.append(f"repair_ledger:total={res.get('total_repairs', 0)}")
        if "interrupt" in low or "stale_task" in low or "stale_lease" in low:
            reg = get_agent_interrupt_registry()
            snap = reg.status_snapshot()
            for gid in list(snap["active_interrupts"].keys()):
                if gid not in snap["running_groups"]:
                    reg.clear_interrupt(gid)
                    actions.append(f"cleared_stale_interrupt:{gid}")
        await AgentMemoryService.warm_cache(session_factory=self._session_factory)
        actions.append(f"warmed_agent_memory:{fingerprint[:32]}")
        return actions

    def _run_tier2_isolated_stage(self, *, base_dir: Optional[Path], label: str) -> dict[str, str]:
        wt = SubagentWorktree(
            subagent_id=f"heal_{secrets.token_hex(4)}",
            base_dir=base_dir,
            use_git=True,
            auto_cleanup=False,
        )
        wt_path = wt.setup()
        snap = WorkspaceSnapshot(wt_path)
        snap_id = snap.capture_snapshot(label=label)
        return {
            "worktree_dir": str(wt_path),
            "branch": wt.branch_name,
            "snapshot_id": snap_id or "",
        }

    async def remediate_incident(
        self,
        *,
        fingerprint: str,
        component: str,
        summary: str,
        severity: str = "P1",
        tier: int = 1,
        base_dir: Optional[Path] = None,
    ) -> dict[str, Any]:
        """Classify and execute fail-closed tiered remediation for an operational incident."""
        comp_low = str(component or "").strip().lower()
        effective_tier = 3 if any(k in comp_low for k in TIER3_PROTECTED_COMPONENTS) else int(tier)
        if effective_tier == 3:
            actions = ["fail_closed_tier3_blocked"]
            await self._persist_incident(
                fingerprint=fingerprint,
                severity="P0",
                tier=3,
                component=component,
                summary=summary,
                status="escalated",
                actions_taken=actions,
                resolution_notes="Protected financial/RiskGate/Live subsystem blocked for Owner HITL.",
            )
            await self._reporting.dispatch_alert(
                severity="P0",
                fingerprint=fingerprint,
                title=f"Tier-3 Escalation ({component})",
                summary=summary,
            )
            return {"status": "fail_closed_escalated", "tier": 3, "actions": actions}

        if not self._allow_remediation_or_trip_flap(fingerprint):
            actions = ["flap_breaker_tripped_escalated"]
            await self._persist_incident(
                fingerprint=fingerprint,
                severity="P0",
                tier=effective_tier,
                component=component,
                summary=summary,
                status="escalated",
                actions_taken=actions,
                resolution_notes="Exceeded max 3 remediations in 30m sliding window.",
            )
            await self._reporting.dispatch_alert(
                severity="P0",
                fingerprint=f"flap:{fingerprint}",
                title=f"Flap Breaker Tripped ({component})",
                summary=summary,
            )
            return {"status": "flap_breaker_escalated", "tier": effective_tier, "actions": actions}

        if effective_tier == 2 or any(k in comp_low for k in TIER2_MUTATION_COMPONENTS):
            staged = await asyncio.to_thread(self._run_tier2_isolated_stage, base_dir=base_dir, label=fingerprint[:40])
            pending = PendingAction(
                action_id=f"tier2_{secrets.token_hex(6)}",
                action_type="approve_tier2_patch",
                params={"component": component, "fingerprint": fingerprint, **staged},
                description=f"Approve Tier-2 isolated worktree remediation for {component}: {summary[:120]}",
            )
            staged_hitl = await self._stage_hitl_pending_action(pending)
            actions = [f"staged_worktree:{staged['branch']}", f"hitl_pending:{staged_hitl}"]
            await self._persist_incident(
                fingerprint=fingerprint,
                severity="P1",
                tier=2,
                component=component,
                summary=summary,
                status="escalated",
                actions_taken=actions,
                resolution_notes="Awaiting Owner HITL confirmation before touching production workspace.",
            )
            await self._reporting.dispatch_alert(
                severity="P1",
                fingerprint=fingerprint,
                title=f"Tier-2 Worktree Patch Ready ({component})",
                summary=f"{summary[:300]} | branch={staged['branch']}",
            )
            return {"status": "staged_hitl", "tier": 2, "actions": actions, **staged}

        actions = await self._run_tier0(component=comp_low, fingerprint=fingerprint)
        if effective_tier == 1:
            if not bool(self._orch_cfg().get("self_healing_tier1_enabled", True)):
                actions.append("tier1_disabled_escalated")
                await self._persist_incident(
                    fingerprint=fingerprint,
                    severity=severity,
                    tier=1,
                    component=component,
                    summary=summary,
                    status="escalated",
                    actions_taken=actions,
                )
                return {"status": "escalated", "tier": 1, "actions": actions}
            actions.append(f"tier1_bounded_remediation:{comp_low or 'generic'}")

        await self._persist_incident(
            fingerprint=fingerprint,
            severity=severity,
            tier=effective_tier,
            component=component,
            summary=summary,
            status="resolved",
            actions_taken=actions,
            resolution_notes="Automated bounded remediation succeeded.",
        )
        await self._reporting.dispatch_alert(
            severity="P2",
            fingerprint=fingerprint,
            title=f"Self-Healed ({component})",
            summary=", ".join(actions),
        )
        return {"status": "remediated", "tier": effective_tier, "actions": actions}

    async def auto_activate_paper_strategy(
        self,
        *,
        profile_id: str,
        settings: Optional[Mapping[str, Any]] = None,
        custom_profiles_path: Optional[Path | str] = None,
        target_settings_path: Optional[Path | str] = None,
        current_strategy_code_hashes: Optional[Mapping[str, str]] = None,
    ) -> dict[str, Any]:
        """6-Lock Vault for autonomous paper-only certified strategy activation (Live fails closed)."""
        eff_settings = dict(settings) if isinstance(settings, Mapping) else self._settings
        # Lock 1: MUST be Paper Mode and autonomous activation enabled; Live Mode ALWAYS fails closed -> HITL
        is_paper = resolve_trading_mode(eff_settings).is_paper
        if not is_paper or not bool(self._orch_cfg(eff_settings).get("paper_strategy_auto_activate_enabled", True)):
            pending = PendingAction(
                action_id=f"strat_{secrets.token_hex(6)}",
                action_type="activate_strategy_profile",
                params={"profile_id": profile_id, "reason": "Live mode or auto-activate disabled"},
                description=f"Approve activating strategy profile '{profile_id}' (auto-activate blocked).",
            )
            await self._stage_hitl_pending_action(pending)
            await self._reporting.dispatch_alert(
                severity="P0" if not is_paper else "P1",
                fingerprint=f"strat_lock1:{profile_id}",
                title=f"Strategy Activation Held for HITL ({profile_id})",
                summary="Live trading mode forbids autonomous strategy switching; staged PendingAction for Owner.",
            )
            return {"activated": False, "lock_failed": "lock1_paper_mode_required", "hitl_action_id": pending.action_id}

        # Lock 2 & Lock 3: Custom profile exists + 8-Point Proof + HMAC-SHA256 + Source Hash verification
        custom_spec = load_custom_profiles(custom_profiles_path).get(profile_id.strip().lower())
        if custom_spec is None:
            return {"activated": False, "lock_failed": "lock2_custom_profile_not_found"}
        active_sec, prev_sec, _ = _resolve_mandate_secret()
        cert_ok, cert_msg = verify_profile_certification_signature(
            custom_spec,
            active_secret=active_sec,
            previous_secret=prev_sec,
            current_strategy_code_hashes=current_strategy_code_hashes,
        )
        if not cert_ok:
            return {"activated": False, "lock_failed": "lock3_certification_hmac", "reason": cert_msg}

        # Lock 4: Minimum Risk:Reward Ratio >= 1.50
        min_rr = float(custom_spec.risk.get("min_rr_ratio", 0.0))
        if min_rr < self._min_rr_floor:
            return {"activated": False, "lock_failed": "lock4_min_rr_floor", "min_rr_ratio": min_rr}

        # Lock 5: Persist Paper-only profile safely without touching Live settings
        written = StrategyProfileService.apply_profile(
            custom_spec.profile_id,
            decision_mode_override=custom_spec.decision_mode,
            preserve_paper_trading=True,
            preserve_live_if_graduated=False,
            account_fr53_graduated=False,
            certification_verified=True,
            target_path=target_settings_path,
            publish_reload=True,
        )

        # Lock 6: Seed StrategyDecayMonitor (live_certified=False) for continuous decay auto-rollback
        decay_mon = StrategyDecayMonitor.get_instance()
        for sid in custom_spec.custom_strategy_ids:
            decay_mon.seed_certified_strategy(sid, live_certified=False, is_paper=True)
        self._active_paper_profile = custom_spec.profile_id
        self._active_paper_strategy_ids = list(custom_spec.custom_strategy_ids)
        await self._reporting.dispatch_alert(
            severity="P2",
            fingerprint=f"paper_strat_active:{custom_spec.profile_id}",
            title=f"Paper Strategy Auto-Activated ({custom_spec.profile_id})",
            summary=f"6-Lock Vault passed; seeded {len(custom_spec.custom_strategy_ids)} strategy ID(s).",
        )
        return {
            "activated": True,
            "profile_id": custom_spec.profile_id,
            "written_path": str(written),
            "seeded_strategies": list(custom_spec.custom_strategy_ids),
        }

    async def check_strategy_decay_and_rollback(
        self,
        *,
        target_settings_path: Optional[Path | str] = None,
    ) -> Optional[dict[str, Any]]:
        """Auto-rollback the paper strategy profile when any seeded strategy enters DECAYED/DISABLED."""
        if not self._active_paper_profile or not self._active_paper_strategy_ids:
            return None
        decay_mon = StrategyDecayMonitor.get_instance()
        degraded = [
            sid
            for sid in self._active_paper_strategy_ids
            if (h := decay_mon.peek_health(sid, is_paper=True)) is not None
            and h.state in (DecayState.DECAYED, DecayState.DISABLED)
        ]
        if not degraded:
            return None
        rolled_from = self._active_paper_profile
        prev_pid, written = StrategyProfileService.rollback_previous_profile(
            target_path=target_settings_path,
            publish_reload=True,
        )
        self._active_paper_profile = None
        self._active_paper_strategy_ids = []
        await self._persist_incident(
            fingerprint=f"decay_rollback:{rolled_from}",
            severity="P1",
            tier=1,
            component="strategy_decay",
            summary=f"Auto-rolled back '{rolled_from}' -> '{prev_pid}' due to strategy decay: {', '.join(degraded)}",
            status="resolved",
            actions_taken=[f"rollback_previous_profile:{prev_pid}"],
        )
        await self._reporting.dispatch_alert(
            severity="P1",
            fingerprint=f"decay_rollback:{rolled_from}",
            title=f"Paper Strategy Decay Auto-Rollback ({rolled_from})",
            summary=f"Reverted to '{prev_pid}' after decay detected in: {', '.join(degraded)}",
        )
        return {"rolled_back_from": rolled_from, "rolled_back_to": prev_pid, "degraded": degraded, "path": str(written)}

    async def _on_incident_event(self, event: AutonomousIncidentEvent) -> None:
        if event.status != "open":
            return
        await self.remediate_incident(
            fingerprint=event.fingerprint,
            component=event.component,
            summary=event.summary,
            severity=event.severity,
            tier=event.tier,
        )

    def start(self, *, bus: Optional[EventBus] = None) -> None:
        if bus is not None:
            self._bus = bus
        target_bus = self._bus or get_event_bus()
        if not self._subscribed:
            target_bus.subscribe(AutonomousIncidentEvent, self._on_incident_event, priority=4)
            self._subscribed = True

    def stop(self) -> None:
        if self._subscribed:
            target_bus = self._bus or get_event_bus()
            target_bus.unsubscribe(AutonomousIncidentEvent, self._on_incident_event)
            self._subscribed = False


__all__ = ["AutonomousSelfHealingEngine", "TIER2_MUTATION_COMPONENTS", "TIER3_PROTECTED_COMPONENTS"]
