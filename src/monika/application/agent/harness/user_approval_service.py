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
import fnmatch
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from monika.core.security.permission_policy import extract_candidate_target_paths
from monika.core.security.terminal_guard import is_hardline_blocked_command, is_secret_credential_file
from monika.core.security.tool_classification import MUTATING_ACTIONS_MAP, is_broker_write_tool

logger = logging.getLogger("TradingAgent.Harness.UserApproval")


class ApprovalOutcome(str, Enum):
    """Possible outcomes for a user authorization request."""

    ALLOWED_ONCE = "allowed-once"
    ALLOWED_SESSION = "allowed-session"
    ALLOWED_PATTERN = "allowed-pattern"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"


def is_allowed_approval_outcome(outcome: Any) -> bool:
    """Return True for any positive approval outcome (once, session, or pattern)."""
    if isinstance(outcome, ApprovalOutcome):
        return outcome in (
            ApprovalOutcome.ALLOWED_ONCE,
            ApprovalOutcome.ALLOWED_SESSION,
            ApprovalOutcome.ALLOWED_PATTERN,
        )
    if isinstance(outcome, bool):
        return outcome
    if isinstance(outcome, str):
        return outcome.strip().lower() in (
            "allow",
            "allowed",
            "allowed-once",
            "allowed-session",
            "allowed-pattern",
            "approved",
            "yes",
            "true",
        )
    return False


_NEVER_CACHEABLE_ACTIONS: frozenset[str] = frozenset(
    {
        "place_order",
        "close_position",
        "close_all_positions",
        "close_paper_trade",
        "modify_sl_tp",
        "modify_paper_sl_tp",
        "cancel_order",
        "bulk_breakeven",
        "secure_positions",
        "set_trailing_stop",
        "partial_close_and_breakeven",
        "activate_strategy_profile",
        "rollback_strategy_profile",
        "db_mutation",
        "update_config",
        "mcp_write",
    }
)


def is_never_cached_approval(
    action_type: str,
    tool_name: str = "",
    arguments: Optional[Mapping[str, Any]] = None,
) -> bool:
    """Return True if approval must stay single-use (broker/capital writes, secret paths, hardline shell)."""
    act_low = (action_type or "").strip().lower()
    tool_low = (tool_name or "").strip().lower()
    if (
        act_low in _NEVER_CACHEABLE_ACTIONS
        or tool_low in MUTATING_ACTIONS_MAP
        or is_broker_write_tool(tool_low)
        or is_broker_write_tool(act_low)
    ):
        return True
    args = arguments if isinstance(arguments, Mapping) else {}
    for path_str in extract_candidate_target_paths(args):
        if is_secret_credential_file(path_str) or is_secret_credential_file(Path(path_str).name):
            return True
    cmd = str(args.get("command") or args.get("cmd") or args.get("input_text") or "").strip()
    if cmd:
        blocked, _ = is_hardline_blocked_command(cmd)
        if blocked:
            return True
    return False


@dataclass
class ApprovalAuditRecord:
    """Historical audit entry for authorization requests."""

    timestamp_utc: float
    action_type: str
    description: str
    outcome: ApprovalOutcome
    details: Dict[str, Any] = field(default_factory=dict)
    reason: Optional[str] = None
    justification: Optional[str] = None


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
        self._session_grants: Dict[str, Dict[str, float]] = {}
        self._pattern_grants: Dict[str, List[tuple[str, float]]] = {}
        self._symbol_session_stores: Dict[str, Dict[str, datetime]] = {}

    def get_symbol_grant_store(self, scope_key: str) -> Dict[str, datetime]:
        """Return SSoT symbol session-approval mapping for a chat/channel scope."""
        return self._symbol_session_stores.setdefault(scope_key, {})

    def is_symbol_session_approved(self, scope_key: str, symbol: str) -> bool:
        """Check whether `symbol` has a valid non-expired session grant under `scope_key`."""
        if not symbol:
            return False
        sym_clean = symbol.strip().upper().replace("/", "")
        store = self._symbol_session_stores.get(scope_key)
        if not store:
            return False
        expiry = store.get(sym_clean)
        if expiry is None:
            return False
        if datetime.now(timezone.utc) > expiry:
            del store[sym_clean]
            return False
        return True

    def grant_symbol_session_approval(self, scope_key: str, symbol: str, *, ttl_hours: int = 4) -> datetime:
        """Grant a bounded-TTL session approval for non-capital actions on `symbol`."""
        sym_clean = symbol.strip().upper().replace("/", "")
        expiry = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)
        store = self.get_symbol_grant_store(scope_key)
        store[sym_clean] = expiry
        return expiry

    def clear_symbol_session_store(self, scope_key: str) -> None:
        """Clear all symbol session approvals associated with `scope_key`."""
        store = self._symbol_session_stores.get(scope_key)
        if store is not None:
            store.clear()

    def clear_session_grants(self, session_id: Optional[str] = None) -> None:
        """Clear cached session and pattern approval grants for `session_id` or all sessions."""
        if session_id is None:
            self._session_grants.clear()
            self._pattern_grants.clear()
        else:
            self._session_grants.pop(session_id, None)
            self._pattern_grants.pop(session_id, None)

    def grant_session_approval(
        self,
        session_id: str,
        action_type: str,
        *,
        tool_name: str = "",
        arguments: Optional[Mapping[str, Any]] = None,
        ttl_seconds: float = 14400.0,
    ) -> bool:
        """Cache a session-level approval grant unless action is broker-write or secret-sensitive."""
        if not session_id or is_never_cached_approval(action_type, tool_name, arguments):
            return False
        expires_at = time.time() + max(1.0, float(ttl_seconds))
        bucket = self._session_grants.setdefault(session_id, {})
        bucket[(action_type or tool_name).strip().lower()] = expires_at
        return True

    def grant_pattern_approval(
        self,
        session_id: str,
        pattern: str,
        *,
        action_type: str = "",
        tool_name: str = "",
        arguments: Optional[Mapping[str, Any]] = None,
        ttl_seconds: float = 14400.0,
    ) -> bool:
        """Cache a wildcard pattern approval grant unless action is broker-write or secret-sensitive."""
        clean_pat = str(pattern or "").strip().lower()
        if not session_id or not clean_pat or is_never_cached_approval(action_type, tool_name, arguments):
            return False
        expires_at = time.time() + max(1.0, float(ttl_seconds))
        entries = self._pattern_grants.setdefault(session_id, [])
        entries[:] = [(p, exp) for p, exp in entries if p != clean_pat]
        entries.append((clean_pat, expires_at))
        return True

    def has_session_or_pattern_grant(
        self,
        session_id: str,
        action_type: str,
        *,
        tool_name: str = "",
        arguments: Optional[Mapping[str, Any]] = None,
    ) -> Optional[ApprovalOutcome]:
        """Return ALLOWED_SESSION or ALLOWED_PATTERN if a valid non-expired grant matches."""
        if not session_id or is_never_cached_approval(action_type, tool_name, arguments):
            return None
        now = time.time()
        sess_bucket = self._session_grants.get(session_id)
        key = (action_type or tool_name).strip().lower()
        if sess_bucket and key in sess_bucket:
            if sess_bucket[key] > now:
                return ApprovalOutcome.ALLOWED_SESSION
            del sess_bucket[key]
        patterns = self._pattern_grants.get(session_id)
        if patterns:
            patterns[:] = [(p, exp) for p, exp in patterns if exp > now]
            cand_tool = (tool_name or action_type).strip().lower()
            args_dict = dict(arguments or {})
            cmd_or_path = (
                str(args_dict.get("command") or args_dict.get("path") or args_dict.get("file_path") or "")
                .strip()
                .lower()
            )
            full_sig = f"{cand_tool}({cmd_or_path})" if cmd_or_path else cand_tool
            for pat, _exp in patterns:
                if fnmatch.fnmatchcase(full_sig, pat) or fnmatch.fnmatchcase(cand_tool, pat):
                    return ApprovalOutcome.ALLOWED_PATTERN
        return None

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
        justification: Optional[str] = None,
    ) -> ApprovalOutcome:
        """
        Requests explicit operator authorization.
        Fails closed (UNAVAILABLE) if no answerer is present, times out, or encounters an exception.
        """
        payload_details = details or {}
        eff_just = justification or (
            str(payload_details.get("justification")) if payload_details.get("justification") else None
        )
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
                await self._record_audit(action_type, description, hub_outcome, payload_details, justification=eff_just)
                return hub_outcome

            logger.warning(
                f"[UserApprovalService] Approval requested for '{action_type}' but no answerer is available. Failing closed."
            )
            outcome = ApprovalOutcome.UNAVAILABLE
            await self._record_audit(
                action_type,
                description,
                outcome,
                payload_details,
                reason="No answerer registered",
                justification=eff_just,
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

        await self._record_audit(action_type, description, outcome, payload_details, justification=eff_just)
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
            if not hub or not hub.has_active_listeners:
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
        justification: Optional[str] = None,
    ) -> None:
        """Records an authorization decision to memory audit history."""
        rec = ApprovalAuditRecord(
            timestamp_utc=time.time(),
            action_type=action_type,
            description=description,
            outcome=outcome,
            details=details,
            reason=reason,
            justification=justification,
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
