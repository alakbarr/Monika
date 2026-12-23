# ==============================================================================
# File: application/orchestrator/executive_reporting_service.py
# ==============================================================================

"""
Management-by-Exception Executive Reporting & Quiet-Hours Digest Service.

Routes alerts deterministically by severity:
- P0: Immediate delivery piercing quiet hours + live WS + orchestration room.
- P1: Single deduplicated delivery outside quiet hours (queued during quiet hours).
- P2/P3: Queued silently and consolidated into scheduled Executive Digests (2x/day default).
Shared SSOT `build_executive_briefing()` feeds digests, chat tools, and dashboard endpoints.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import threading
import time
from typing import Any, Callable, Mapping, Optional

from monika.application.analysis.strategies.decay_monitor import DecayState, StrategyDecayMonitor
from monika.application.services.agent_interrupt_registry import get_agent_interrupt_registry
from monika.core.config.trading_mode import resolve_trading_mode
from monika.core.container import get_container, resolve_port
from monika.core.streaming.live_event_hub import broadcast_live_event
from monika.domain.agents.hierarchy import MONIKA_AGENT_ID, ORCHESTRATION_GROUP_ID
from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort
from monika.domain.ports.notifier import NotifierPort, get_notifier
from monika.domain.ports.orchestration_store_port import OrchestrationStorePort

logger = logging.getLogger("TradingAgent.Orchestrator.ExecutiveReporting")


def _parse_hhmm(raw: str) -> Optional[int]:
    parts = raw.strip().split(":")
    if len(parts) != 2:
        return None
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError:
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def is_in_quiet_hours(quiet_window: str, now_utc: Optional[datetime] = None) -> bool:
    """Return True when `now_utc` falls inside a `HH:MM-HH:MM` UTC window (handles midnight wrap)."""
    clean = str(quiet_window or "").strip()
    if "-" not in clean:
        return False
    start_raw, end_raw = clean.split("-", 1)
    start_min = _parse_hhmm(start_raw)
    end_min = _parse_hhmm(end_raw)
    if start_min is None or end_min is None or start_min == end_min:
        return False
    ts = now_utc or datetime.now(timezone.utc)
    cur_min = ts.hour * 60 + ts.minute
    if start_min < end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


class ExecutiveReportingService:
    """Coordinates P0/P1 alerts, P2/P3 digest batching, and on-demand executive briefings."""

    def __init__(
        self,
        *,
        settings: Optional[Mapping[str, Any]] = None,
        p1_dedup_seconds: float = 1800.0,
        clock_fn: Callable[[], float] = time.monotonic,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        self._settings = dict(settings) if isinstance(settings, Mapping) else {}
        self._p1_dedup_s = max(60.0, float(p1_dedup_seconds))
        self._clock = clock_fn
        self._session_factory = session_factory
        self._lock = threading.Lock()
        self._p1_last_sent: dict[str, float] = {}
        self._digest_queue: list[dict[str, Any]] = []
        self._sent_digest_slots: set[str] = set()
        self._last_digest_at: Optional[str] = None

    def configure(self, *, settings: Optional[Mapping[str, Any]] = None) -> None:
        if isinstance(settings, Mapping):
            self._settings = dict(settings)

    def _orch_cfg(self, settings: Optional[Mapping[str, Any]] = None) -> Mapping[str, Any]:
        cfg = settings if isinstance(settings, Mapping) else self._settings
        raw = cfg.get("autonomous_orchestrator")
        return raw if isinstance(raw, Mapping) else {}

    def _resolve_notifier(self) -> Optional[NotifierPort]:
        if get_container().has("agent_runtime_ops_port"):
            try:
                return resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort).create_notifier()
            except Exception as exc:
                logger.debug("[ExecutiveReporting] agent_runtime_ops_port notifier fallback: %s", exc)
        return get_notifier()

    async def _send_notifier(self, severity: str, text: str) -> bool:
        notifier = self._resolve_notifier()
        if notifier is None:
            return False
        try:
            if severity == "P0":
                await asyncio.wait_for(notifier.send_critical(text), timeout=3.0)
            elif severity == "P1":
                await asyncio.wait_for(notifier.send_warning(text), timeout=3.0)
            else:
                await asyncio.wait_for(notifier.send_info(text), timeout=3.0)
            return True
        except Exception as exc:
            logger.debug("[ExecutiveReporting] Notifier dispatch skipped: %s", exc)
            return False

    async def _post_to_orchestration_room(self, content: str, *, message_type: str, metadata: dict[str, Any]) -> None:
        if not get_container().has("agent_room_store"):
            return
        from monika.application.services.agent_room_service import AgentRoomService

        try:
            await AgentRoomService.post_room_activity(
                group_id=ORCHESTRATION_GROUP_ID,
                sender_role=MONIKA_AGENT_ID,
                content=content,
                message_type=message_type,
                metadata=metadata,
                session_factory=self._session_factory,
            )
        except Exception as exc:
            logger.debug("[ExecutiveReporting] Room post skipped: %s", exc)

    async def dispatch_alert(
        self,
        *,
        severity: str,
        fingerprint: str,
        title: str,
        summary: str,
        now_utc: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Route one executive alert according to Management-by-Exception policy."""
        sev = str(severity or "P2").strip().upper()
        if sev not in ("P0", "P1", "P2", "P3"):
            sev = "P2"
        ts = now_utc or datetime.now(timezone.utc)
        quiet_win = str(self._orch_cfg().get("quiet_hours_utc", "22:00-06:00"))
        in_quiet = is_in_quiet_hours(quiet_win, ts)
        payload = {
            "severity": sev,
            "fingerprint": fingerprint,
            "title": title,
            "summary": summary[:600],
            "timestamp": ts.isoformat(),
        }

        if sev == "P0":
            formatted = f"[MONIKA P0 CRITICAL] {title}\n{summary[:600]}"
            delivered = await self._send_notifier("P0", formatted)
            await broadcast_live_event("executive_alert", payload)
            await self._post_to_orchestration_room(formatted, message_type="obstacle", metadata=payload)
            return {"action": "sent_p0", "delivered": delivered, "queued": False}

        if sev == "P1":
            now_mono = self._clock()
            with self._lock:
                prev = self._p1_last_sent.get(fingerprint, -1e9)
                if now_mono - prev < self._p1_dedup_s:
                    return {"action": "dedup_suppressed", "delivered": False, "queued": False}
                if in_quiet:
                    self._digest_queue.append(payload)
                    return {"action": "queued_quiet_hours", "delivered": False, "queued": True}
                self._p1_last_sent[fingerprint] = now_mono
            formatted = f"[MONIKA P1 ALERT] {title}\n{summary[:500]}"
            delivered = await self._send_notifier("P1", formatted)
            await broadcast_live_event("executive_alert", payload)
            await self._post_to_orchestration_room(formatted, message_type="report", metadata=payload)
            return {"action": "sent_p1", "delivered": delivered, "queued": False}

        with self._lock:
            if len(self._digest_queue) >= 100:
                self._digest_queue.pop(0)
            self._digest_queue.append(payload)
        return {"action": "queued_digest", "delivered": False, "queued": True}

    async def build_executive_briefing(
        self,
        *,
        settings: Optional[Mapping[str, Any]] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> dict[str, Any]:
        """Compile unified SSOT executive briefing for digest, tools, and dashboard."""
        tx = session_factory if session_factory is not None else self._session_factory
        reg = get_agent_interrupt_registry().status_snapshot()
        open_incidents: list[dict[str, object]] = []
        pending_proposals: list[dict[str, object]] = []
        active_directives: list[dict[str, object]] = []
        leader_lease: Optional[dict[str, object]] = None

        if get_container().has("orchestration_store"):
            orch = resolve_port("orchestration_store", OrchestrationStorePort)
            open_incidents = await orch.list_incidents(status="open", limit=20, tx_opener=tx)
            pending_proposals = await orch.list_proposals(status="pending", limit=20, tx_opener=tx)
            dirs = await orch.list_directives(limit=30, tx_opener=tx)
            active_directives = [d for d in dirs if str(d.get("status") or "") in ("pending", "running")]
            leader_lease = await orch.get_active_lease(lease_key="monika_executive_leader", tx_opener=tx)

        is_paper = resolve_trading_mode(self._settings).is_paper
        decay_mon = StrategyDecayMonitor.get_instance()
        decayed_strategies = [
            sid
            for sid in decay_mon.strategies
            if (h := decay_mon.peek_health(sid, is_paper=is_paper)) is not None
            and h.state in (DecayState.DECAYED, DecayState.DISABLED)
        ]

        with self._lock:
            queued_count = len(self._digest_queue)
            queued_preview = list(self._digest_queue[-5:])
            last_digest_at = self._last_digest_at

        running_groups = list(reg["running_groups"])
        interrupted_groups = sorted(reg["active_interrupts"].keys())
        headline = (
            f"Monika Executive Briefing: leader={'active' if leader_lease else 'standby'} | "
            f"running={len(running_groups)} | active_directives={len(active_directives)} | "
            f"open_incidents={len(open_incidents)} | pending_proposals={len(pending_proposals)}"
        )
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "headline": headline,
            "leader_lease": leader_lease,
            "running_groups": running_groups,
            "interrupted_groups": interrupted_groups,
            "active_directives_count": len(active_directives),
            "active_directives": active_directives[:10],
            "open_incidents_count": len(open_incidents),
            "open_incidents": open_incidents[:10],
            "pending_proposals_count": len(pending_proposals),
            "pending_proposals": pending_proposals[:10],
            "decayed_strategies": decayed_strategies,
            "queued_digest_items": queued_count,
            "queued_digest_preview": queued_preview,
            "last_digest_at": last_digest_at,
        }

    async def send_executive_digest(
        self,
        *,
        now_utc: Optional[datetime] = None,
        force: bool = False,
        settings: Optional[Mapping[str, Any]] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> dict[str, Any]:
        """Dispatch scheduled (or forced) Executive Digest condensing P2/P3 queue + org status."""
        ts = now_utc or datetime.now(timezone.utc)
        raw_hours = self._orch_cfg(settings).get("digest_schedule_utc_hours", [7, 19])
        sched_hours = {int(h) for h in raw_hours} if isinstance(raw_hours, list) else {7, 19}
        slot_key = ts.strftime("%Y-%m-%d:%H")

        with self._lock:
            if not force:
                if ts.hour not in sched_hours:
                    return {"sent": False, "reason": "outside_schedule"}
                if slot_key in self._sent_digest_slots:
                    return {"sent": False, "reason": "already_sent_in_slot"}
            queued = list(self._digest_queue)
            self._digest_queue.clear()
            self._sent_digest_slots.add(slot_key)
            if len(self._sent_digest_slots) > 48:
                self._sent_digest_slots = {slot_key}
            self._last_digest_at = ts.isoformat()

        briefing = await self.build_executive_briefing(settings=settings, session_factory=session_factory)
        lines = [f"[MONIKA EXECUTIVE DIGEST] {briefing['headline']}"]
        if queued:
            lines.append(f"Queued notifications ({len(queued)}):")
            for item in queued[-10:]:
                lines.append(f"- [{item['severity']}] {item['title']}: {item['summary'][:120]}")
        digest_text = "\n".join(lines)
        delivered = await self._send_notifier("P2", digest_text)
        await broadcast_live_event("executive_digest", {"briefing": briefing, "digest_text": digest_text})
        await self._post_to_orchestration_room(
            digest_text,
            message_type="report",
            metadata={"digest_slot": slot_key, "queued_count": len(queued)},
        )
        return {
            "sent": True,
            "delivered": delivered,
            "queued_flushed": len(queued),
            "slot_key": slot_key,
            "briefing": briefing,
        }


__all__ = ["ExecutiveReportingService", "is_in_quiet_hours"]
