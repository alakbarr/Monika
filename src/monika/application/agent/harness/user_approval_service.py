# ==============================================================================
# Package: monika.application.agent.harness
# File: user_approval_service.py
# ==============================================================================

"""
Unified Fail-Closed User Approval Service.
Provides asynchronous Human-in-the-Loop (HITL) authorization for destructive,
financial, or privileged actions across CLI, Dashboard, and Telegram surfaces:
  - Strict Fail-Closed Invariant: Missing answerers, disconnects, or timeouts always return UNAVAILABLE.
  - Outcomes: ALLOWED_ONCE, REJECTED, CANCELLED, UNAVAILABLE.
  - Integrates with domain ApprovalHub for institutional trade proposal verification.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

logger = logging.getLogger("TradingAgent.Harness.UserApproval")


class ApprovalOutcome(str, Enum):
    """Possible outcomes for a user authorization request."""

    ALLOWED_ONCE = "allowed-once"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"


@dataclass
class ApprovalAuditRecord:
    """Historical audit entry for authorization requests."""

    timestamp_utc: float
    action_type: str
    description: str
    outcome: ApprovalOutcome
    details: Dict[str, Any] = field(default_factory=dict)
    reason: Optional[str] = None


class UserApprovalService:
    """
    Coordinates interactive operator approvals across multi-surface interfaces.
    Enforces a strict fail-closed discipline: any uncertainty or communication failure
    defaults immediately to UNAVAILABLE (blocking execution).
    """

    def __init__(self, default_timeout_seconds: float = 60.0):
        self.default_timeout_seconds = default_timeout_seconds
        self._answerer: Optional[Callable[[str, str, Dict[str, Any]], Awaitable[ApprovalOutcome]]] = None
        self._scoped_answerers: Dict[str, Callable[[str, str, Dict[str, Any]], Awaitable[ApprovalOutcome]]] = {}
        self._audit_log: List[ApprovalAuditRecord] = []
        self._max_audit_records: int = 100
        self._lock = asyncio.Lock()

    def register_answerer(
        self,
        answerer_fn: Callable[[str, str, Dict[str, Any]], Awaitable[ApprovalOutcome]],
        scope: Optional[str] = None,
    ) -> None:
        """Registers an interactive human-in-the-loop answerer callback (global or scoped by session/surface)."""
        if scope:
            if len(self._scoped_answerers) >= 64:
                oldest_scope = next(iter(self._scoped_answerers))
                self._scoped_answerers.pop(oldest_scope, None)
            self._scoped_answerers[scope] = answerer_fn
            logger.info(f"[UserApprovalService] Scoped answerer registered for '{scope}'.")
        else:
            self._answerer = answerer_fn
            logger.info("[UserApprovalService] Interactive answerer registered.")

    def unregister_answerer(self, scope: Optional[str] = None) -> None:
        """Removes the active answerer callback (global or for a specific scope)."""
        if scope:
            self._scoped_answerers.pop(scope, None)
            logger.info(f"[UserApprovalService] Scoped answerer unregistered for '{scope}'.")
        else:
            self._answerer = None
            logger.info("[UserApprovalService] Interactive answerer unregistered.")

    async def request_approval(
        self,
        action_type: str,
        description: str,
        details: Optional[Dict[str, Any]] = None,
        timeout_seconds: Optional[float] = None,
    ) -> ApprovalOutcome:
        """
        Requests explicit operator authorization.
        Fails closed (UNAVAILABLE) if no answerer is present, times out, or encounters an exception.
        """
        payload_details = details or {}
        timeout = timeout_seconds or self.default_timeout_seconds

        scope_key = str(payload_details.get("session_id") or payload_details.get("surface") or "").strip()
        active_answerer = self._scoped_answerers.get(scope_key) if scope_key else None
        if active_answerer is None:
            active_answerer = self._answerer

        if active_answerer is None:
            # Check domain ApprovalHub only when a live channel listener is bound
            hub_outcome = await self._try_domain_approval_hub(
                action_type, description, payload_details, timeout_seconds=timeout
            )
            if hub_outcome is not None:
                await self._record_audit(action_type, description, hub_outcome, payload_details)
                return hub_outcome

            logger.warning(
                f"[UserApprovalService] Approval requested for '{action_type}' but no answerer is available. Failing closed."
            )
            outcome = ApprovalOutcome.UNAVAILABLE
            await self._record_audit(
                action_type, description, outcome, payload_details, reason="No answerer registered"
            )
            return outcome

        try:
            outcome = await asyncio.wait_for(
                active_answerer(action_type, description, payload_details),
                timeout=timeout,
            )
        except asyncio.TimeoutError:
            logger.warning(f"[UserApprovalService] Approval request for '{action_type}' timed out after {timeout}s.")
            outcome = ApprovalOutcome.UNAVAILABLE
        except Exception as e:
            logger.error(f"[UserApprovalService] Approval answerer failed with exception: {e}", exc_info=True)
            outcome = ApprovalOutcome.UNAVAILABLE

        await self._record_audit(action_type, description, outcome, payload_details)
        return outcome

    async def _try_domain_approval_hub(
        self,
        action_type: str,
        description: str,
        details: Dict[str, Any],
        timeout_seconds: float = 60.0,
    ) -> Optional[ApprovalOutcome]:
        """Routes approval through domain ApprovalHub ONLY when a live channel listener is bound."""
        try:
            import uuid
            from monika.domain.risk.approval_hub import ApprovalHub

            hub = ApprovalHub.get_instance()
            if not hub or not getattr(hub, "_listeners", None):
                return None

            req_id = f"appr-{uuid.uuid4().hex[:12]}"
            req = hub.create_request(
                request_id=req_id,
                action=action_type,
                description=description,
                details=details,
                level=2,
            )
            approved, _reason = await hub.await_decision(req.token, timeout_seconds=timeout_seconds)
            if approved:
                return ApprovalOutcome.ALLOWED_ONCE
            return ApprovalOutcome.REJECTED
        except Exception as exc:
            logger.exception(f"[UserApprovalService] ApprovalHub fallback failed (failing closed): {exc}")
            return ApprovalOutcome.UNAVAILABLE

    async def _record_audit(
        self,
        action_type: str,
        description: str,
        outcome: ApprovalOutcome,
        details: Dict[str, Any],
        reason: Optional[str] = None,
    ) -> None:
        """Records an authorization decision to memory audit history."""
        rec = ApprovalAuditRecord(
            timestamp_utc=time.time(),
            action_type=action_type,
            description=description,
            outcome=outcome,
            details=details,
            reason=reason,
        )
        async with self._lock:
            self._audit_log.append(rec)
            if len(self._audit_log) > self._max_audit_records:
                self._audit_log = self._audit_log[-self._max_audit_records :]

    async def get_audit_history(self, limit: int = 20) -> List[Dict[str, Any]]:
        """Returns recent authorization audit records."""
        async with self._lock:
            records = self._audit_log[-limit:]
            return [asdict(r) for r in reversed(records)]


_GLOBAL_APPROVAL_SERVICE = UserApprovalService()


def get_user_approval_service() -> UserApprovalService:
    """Return process singleton UserApprovalService."""
    return _GLOBAL_APPROVAL_SERVICE
