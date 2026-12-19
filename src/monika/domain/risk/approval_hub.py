# ==============================================================================
# File: risk/approval_hub.py
# ==============================================================================

"""
Human-in-the-Loop (HITL) Interactive Approval Hub & 4-Tier Security Gate.
Pure domain coordination for interactive trade approvals, cryptographic
ApprovalTransport sealing, and Bounded Mandate Contract enforcement.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
import inspect
import logging
import secrets
import threading
import time
from typing import Any, Union

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.domain.risk._approval_models import (
    DEFAULT_APPROVAL_TTL,
    DEFAULT_MANDATE_TTL,
    DEFAULT_MAX_REQUESTS,
    DEFAULT_MAX_STEER_HISTORY,
    ApprovalRequest,
    ApprovalStatus,
    BoundedMandate,
    _resolve_mandate_secret,
    _to_secret_bytes,
    build_telegram_inline_keyboard,
    configure_mandate_secret,
    render_approval_card_markdown,
    seal_request_decision,
    verify_approval_request_binding,
)
from monika.domain.risk._mandate_manager import (
    compute_revocation_mac,
    get_active_mandate as _get_active_mandate,
    has_mandate_policy as _has_mandate_policy,
    issue_mandate as _issue_mandate,
    list_mandates as _list_mandates,
    load_mandate_state as _load_mandate_state,
    persist_mandate_state as _persist_mandate_state,
    revoke_mandate as _revoke_mandate,
    validate_mandate as _validate_mandate,
)
from monika.domain.risk.approval_transport import ApprovalTransport

logger = logging.getLogger(__name__)


class ApprovalHub(metaclass=ContainerSingletonMeta):
    """
    Coordinates interactive human approval workflows across Telegram, Web Dashboard, and API.
    Provides singleton access, thread-safe RLock state transitions, bounded memory buffers,
    and cryptographic ApprovalTransport HMAC-SHA256 verification.
    """

    _singleton_key = "singleton:approval_hub"
    _instance_lock = threading.RLock()

    @classmethod
    def get_instance(cls) -> ApprovalHub:
        return resolve_container_singleton("singleton:approval_hub", cls, lock=cls._instance_lock)

    @classmethod
    def reset_instance(cls) -> None:
        from monika.core.container import ServiceContainer

        with cls._instance_lock:
            existing = ServiceContainer.get_instance().get("singleton:approval_hub")
            if existing is not None:
                task = getattr(existing, "_drain_task", None)
                if task is not None and not task.done():
                    task.cancel()
        clear_container_singleton("singleton:approval_hub", lock=cls._instance_lock)

    def __init__(
        self,
        default_ttl: float = DEFAULT_APPROVAL_TTL,
        *,
        mandate_secret: str | bytes | None = None,
        previous_mandate_secret: str | bytes | None = None,
        key_id: str = "k1",
        max_requests: int = DEFAULT_MAX_REQUESTS,
        max_steer_history: int = DEFAULT_MAX_STEER_HISTORY,
    ):
        self.default_ttl = default_ttl
        self.max_requests = max(10, int(max_requests))
        self.max_steer_history = max(10, int(max_steer_history))
        self._explicit_secret = _to_secret_bytes(mandate_secret) if mandate_secret is not None else None
        self._explicit_prev_secret = (
            _to_secret_bytes(previous_mandate_secret) if previous_mandate_secret is not None else None
        )
        self._key_id = key_id or "k1"
        self._requests: OrderedDict[str, ApprovalRequest] = OrderedDict()
        self._mandates: dict[str, BoundedMandate] = {}
        self._revoked_mandate_ids: set[str] = set()
        self._revoked_meta: dict[str, dict[str, Any]] = {}
        self._revocation_mac: str = ""
        self._active_mandate_id: str | None = None
        self._store_load_failed: bool = False
        self._pending_futures: dict[str, asyncio.Future] = {}
        self._listeners: list[Callable[[str, dict[str, Any]], Awaitable[None]]] = []
        self._steer_history: deque[dict[str, Any]] = deque(maxlen=self.max_steer_history)
        self._state_lock = threading.RLock()
        self._mandate_repo: Any | None = None
        self._persist_tasks: set[asyncio.Task[Any]] = set()
        self._mandate_version: int = 0
        self._persisted_mandate_version: int = 0
        self._persist_lock_registry: Any | None = None
        self._drain_task: asyncio.Task[Any] | None = None

    def _get_persist_lock(self) -> Any:
        from monika.core.primitives.async_locks import LoopBoundAsyncLock

        if self._persist_lock_registry is None:
            self._persist_lock_registry = LoopBoundAsyncLock()
        return self._persist_lock_registry

    def bind_mandate_repository(self, repo: Any) -> None:
        """Attach persistence repository so mandate issue/revoke survives restarts."""
        with self._state_lock:
            self._mandate_repo = repo

    async def _drain_mandate_persist(self, repo: Any) -> None:
        """RC-07: Single serialized drain task guarantees monotonic mandate state persistence."""
        async with self._get_persist_lock():
            while True:
                with self._state_lock:
                    target_ver = self._mandate_version
                    if self._persisted_mandate_version >= target_ver:
                        return
                await self.persist_mandate_state(repo)
                with self._state_lock:
                    self._persisted_mandate_version = max(self._persisted_mandate_version, target_ver)

    def _schedule_mandate_persist(self) -> None:
        with self._state_lock:
            repo = self._mandate_repo
            if repo is None:
                return
            self._mandate_version += 1
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        with self._state_lock:
            if self._drain_task is not None and not self._drain_task.done():
                return
            task = loop.create_task(self._drain_mandate_persist(repo))
            self._drain_task = task
            self._persist_tasks.add(task)
            task.add_done_callback(self._persist_tasks.discard)

    def _effective_secrets(self, secret_override: str | bytes | None = None) -> tuple[bytes, bytes | None, str]:
        if secret_override is not None:
            return _to_secret_bytes(secret_override), None, self._key_id
        if self._explicit_secret is not None:
            return self._explicit_secret, self._explicit_prev_secret, self._key_id
        return _resolve_mandate_secret(None)

    def _evict_if_full_locked(self) -> None:
        while len(self._requests) >= self.max_requests:
            victim_key: str | None = None
            now = time.time()
            for key, candidate in self._requests.items():
                if candidate.status != ApprovalStatus.PENDING or now > candidate.expires_at:
                    victim_key = key
                    break
            if victim_key is None:
                victim_key = next(iter(self._requests))
            self._requests.pop(victim_key, None)
            self._pending_futures.pop(victim_key, None)

    def _compute_revocation_mac(self, revoked_ids: set[str], secret: bytes) -> str:
        return compute_revocation_mac(revoked_ids, secret)

    def register_listener(self, listener: Callable[[str, dict[str, Any]], Awaitable[None]]) -> None:
        """Registers a cross-surface listener callback."""
        with self._state_lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    async def _emit_event(self, event_type: str, data: dict[str, Any]) -> None:
        """Broadcasts event to all registered listeners asynchronously."""
        with self._state_lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                res = listener(event_type, data)
                if inspect.isawaitable(res):
                    await res
            except Exception as exc:
                logger.error("[ApprovalHub] Error in approval listener %s: %s", listener, exc)

    def create_request(
        self,
        request_id: str,
        symbol: str = "ALL",
        action: str = "TRADE",
        request_type: str = "trade_proposal",
        details: dict[str, Any] | None = None,
        ttl_minutes: float | None = None,
        ttl_seconds: float | None = None,
        level: int = 2,
        description: str | None = None,
    ) -> ApprovalRequest:
        """Creates and registers a cross-surface trade confirmation or intervention request."""
        now = time.time()
        if ttl_seconds is not None:
            ttl = ttl_seconds
        elif ttl_minutes is not None:
            ttl = ttl_minutes * 60.0
        else:
            ttl = self.default_ttl

        expires_at = now + ttl
        details_dict = details or {}
        desc = description or f"{action} {symbol} ({request_type})"
        sec, _, kid = self._effective_secrets()

        req_payload = ApprovalTransport.create_request(
            token=request_id,
            action_type=action,
            level=level,
            description=desc,
            details=details_dict,
            requested_at=now,
            expires_at=expires_at,
            secret=sec,
            key_id=kid,
        )

        req = ApprovalRequest(
            token=request_id,
            level=level,
            action_type=action,
            description=desc,
            details=details_dict,
            requested_at=now,
            expires_at=expires_at,
            status=ApprovalStatus.PENDING,
            symbol=symbol,
            request_type=request_type,
            request_digest=req_payload.request_digest,
        )
        with self._state_lock:
            self._evict_if_full_locked()
            self._requests[request_id] = req
        logger.info(
            "[ApprovalHub] Created approval request '%s' for %s [%s] (digest=%s, expires in %.1fs).",
            request_id,
            symbol,
            action,
            (req.request_digest or "")[:12],
            ttl,
        )
        return req

    def request_approval(
        self,
        action_type: str,
        level: int,
        description: str,
        details: dict[str, Any] | None = None,
        ttl_seconds: float | None = None,
    ) -> ApprovalRequest:
        """
        Creates a new approval request. For Level 0 and 1, automatically approves.
        For Level 2 and 3, creates an interactive 192-bit token confirmation card.
        """
        token = f"appr_{int(time.time())}_{secrets.token_urlsafe(24)}"
        now = time.time()
        ttl = ttl_seconds or self.default_ttl
        details_dict = details or {}
        sec, _, kid = self._effective_secrets()

        req_payload = ApprovalTransport.create_request(
            token=token,
            action_type=action_type,
            level=level,
            description=description,
            details=details_dict,
            requested_at=now,
            expires_at=now + ttl,
            secret=sec,
            key_id=kid,
        )
        status = ApprovalStatus.APPROVED if level <= 1 else ApprovalStatus.PENDING
        req = ApprovalRequest(
            token=token,
            level=level,
            action_type=action_type,
            description=description,
            details=details_dict,
            requested_at=now,
            expires_at=now + ttl,
            status=status,
            decided_by="system_auto_guard" if level <= 1 else None,
            decision_reason=f"Level {level} automatically authorized by risk policy." if level <= 1 else None,
            request_digest=req_payload.request_digest,
        )
        with self._state_lock:
            self._evict_if_full_locked()
            self._requests[token] = req
        if level <= 1:
            logger.info(
                "[ApprovalHub] Level %d action '%s' auto-approved (token=%s, digest=%s).",
                level,
                action_type,
                token,
                (req.request_digest or "")[:12],
            )
        else:
            logger.warning(
                "[ApprovalHub] Level %d action '%s' requires human authorization! (token=%s, digest=%s)",
                level,
                action_type,
                token,
                (req.request_digest or "")[:12],
            )
        return req

    def get_request_status(self, request_id: str) -> ApprovalStatus | str | None:
        """Public accessor returning request status without exposing internal storage."""
        with self._state_lock:
            req = self._requests.get(request_id)
            return req.status if req is not None else None

    @property
    def has_active_listeners(self) -> bool:
        """Return True if at least one live notification/HITL channel listener is registered."""
        with self._state_lock:
            return bool(self._listeners)

    def mark_expired(self, request_id: str, reason: str = "Request expired.") -> bool:
        """Public mutator marking a tracked request as expired."""
        with self._state_lock:
            req = self._requests.get(request_id)
            if req is None:
                return False
            req.status = ApprovalStatus.EXPIRED
            if not req.decision_reason:
                req.decision_reason = reason
            return True

    def mark_resolved(
        self,
        request_id: str,
        status: Union[ApprovalStatus, str],
        *,
        operator: str | None = None,
        reason: str | None = None,
    ) -> bool:
        """Public mutator used by external confirmation coordinators (e.g. TradeConfirmManager)."""
        with self._state_lock:
            req = self._requests.get(request_id)
            if req is None:
                return False
            req.status = ApprovalStatus(status.lower()) if isinstance(status, str) else status
            if operator is not None:
                req.decided_by = operator
            if reason is not None:
                req.decision_reason = reason
            req.decided_at = time.time()
            return True

    async def approve(
        self,
        request_id: str,
        operator: str = "admin",
        reason: str | None = None,
    ) -> tuple[bool, str]:
        """Approves an open request with full cross-surface synchronization."""
        sec, prev_sec, kid = self._effective_secrets()
        fut: asyncio.Future[Any] | None = None
        req_snapshot: dict[str, Any] | None = None

        with self._state_lock:
            req = self._requests.get(request_id)
            if not req:
                return False, f"Approval request '{request_id}' not found."
            if req.status != ApprovalStatus.PENDING:
                return False, f"Request '{request_id}' already resolved with status '{req.status}'."
            now = time.time()
            if now > req.expires_at:
                req.status = ApprovalStatus.EXPIRED
                req.decision_reason = "Request expired prior to approval."
                return False, f"Request '{request_id}' has expired."

            req.status = ApprovalStatus.APPROVED
            req.decided_by = operator
            req.decided_at = now
            req.decision_reason = reason or f"Approved by {operator}."

            seal_request_decision(
                req,
                approved=True,
                decided_by=operator,
                decided_at=now,
                reason=req.decision_reason,
                secret=sec,
                previous_secret=prev_sec,
                key_id=kid,
            )

            fut = self._pending_futures.pop(request_id, None)
            req_snapshot = {
                "request_id": request_id,
                "status": "approved",
                "operator": operator,
                "symbol": req.symbol,
                "details": req.details,
                "decision_digest": req.decision_digest,
                "decision_reason": req.decision_reason,
            }

        msg = f"Request '{request_id}' Approved by {operator}."
        logger.info("[ApprovalHub] %s (digest=%s)", msg, (req_snapshot["decision_digest"] or "none")[:12])

        if fut and not fut.done():
            fut.set_result((True, req_snapshot["decision_reason"]))

        await self._emit_event("approval_resolved", req_snapshot)
        return True, msg

    async def reject(
        self,
        request_id: str,
        operator: str = "admin",
        reason: str | None = None,
    ) -> tuple[bool, str]:
        """Rejects an open request with full cross-surface synchronization."""
        sec, prev_sec, kid = self._effective_secrets()
        fut: asyncio.Future[Any] | None = None
        req_snapshot: dict[str, Any] | None = None

        with self._state_lock:
            req = self._requests.get(request_id)
            if not req:
                return False, f"Approval request '{request_id}' not found."
            if req.status != ApprovalStatus.PENDING:
                return False, f"Request '{request_id}' already resolved with status '{req.status}'."
            now = time.time()
            if now > req.expires_at:
                req.status = ApprovalStatus.EXPIRED
                req.decision_reason = "Request expired prior to rejection."
                return False, f"Request '{request_id}' has expired."

            req.status = ApprovalStatus.REJECTED
            req.decided_by = operator
            req.decided_at = now
            req.decision_reason = reason or f"Rejected by {operator}."

            seal_request_decision(
                req,
                approved=False,
                decided_by=operator,
                decided_at=now,
                reason=req.decision_reason,
                secret=sec,
                previous_secret=prev_sec,
                key_id=kid,
            )

            fut = self._pending_futures.pop(request_id, None)
            req_snapshot = {
                "request_id": request_id,
                "status": "rejected",
                "operator": operator,
                "symbol": req.symbol,
                "reason": req.decision_reason,
                "details": req.details,
                "decision_digest": req.decision_digest,
            }

        msg = f"Request '{request_id}' Rejected by {operator}: {req_snapshot['reason']}"
        logger.info("[ApprovalHub] %s", msg)

        if fut and not fut.done():
            fut.set_result((False, req_snapshot["reason"]))

        await self._emit_event("approval_resolved", req_snapshot)
        return True, msg

    async def steer(self, symbol: str, instruction: str, operator: str = "admin") -> dict[str, Any]:
        """Injects a bounded dynamic steering directive for an asset or system wide."""
        payload = {
            "symbol": symbol.upper(),
            "instruction": instruction,
            "operator": operator,
            "timestamp": time.time(),
        }
        with self._state_lock:
            self._steer_history.append(payload)
        logger.info("[ApprovalHub] Dynamic steer received from %s for %s: '%s'", operator, symbol, instruction)
        await self._emit_event("steer_injected", payload)
        return payload

    def get_open_requests(self) -> list[ApprovalRequest]:
        """Returns active, non-expired pending requests."""
        now = time.time()
        with self._state_lock:
            return [
                req for req in self._requests.values() if req.status == ApprovalStatus.PENDING and now <= req.expires_at
            ]

    def get_pending_requests(self) -> list[ApprovalRequest]:
        """Alias for get_open_requests."""
        return self.get_open_requests()

    def get_request(self, request_id: str) -> ApprovalRequest | None:
        """Retrieves an approval request by its token/ID."""
        with self._state_lock:
            return self._requests.get(request_id)

    async def await_decision(
        self,
        token: str,
        timeout_seconds: float | None = None,
    ) -> tuple[bool, str]:
        """Asynchronously waits for human operator approval or rejection."""
        with self._state_lock:
            req = self._requests.get(token)
            if not req:
                return False, f"Approval token '{token}' not found."
            if req.status == ApprovalStatus.APPROVED:
                return True, req.decision_reason or "Action approved."
            if req.status == ApprovalStatus.REJECTED:
                return False, req.decision_reason or "Action rejected by operator."

            now = time.time()
            remaining_ttl = max(0.1, req.expires_at - now)
            wait_timeout = min(timeout_seconds or remaining_ttl, remaining_ttl)

            loop = asyncio.get_running_loop()
            existing_fut = self._pending_futures.get(token)
            if existing_fut is not None and not existing_fut.done():
                fut = existing_fut
            else:
                fut = loop.create_future()
                self._pending_futures[token] = fut

        try:
            return await asyncio.wait_for(fut, timeout=wait_timeout)
        except TimeoutError:
            with self._state_lock:
                self._pending_futures.pop(token, None)
                if req.status == ApprovalStatus.PENDING:
                    req.status = ApprovalStatus.EXPIRED
                    req.decision_reason = "Approval request timed out without operator response."
                reason = req.decision_reason or "Approval request timed out without operator response."
            logger.warning("[ApprovalHub] Request '%s' expired after %.2fs.", token, wait_timeout)
            return False, reason

    def decide(
        self,
        token: str,
        approved: bool,
        user_id: str,
        reason: str | None = None,
    ) -> bool:
        """Synchronously resolves a pending approval card with operator decision (thread-safe RLock)."""
        sec, prev_sec, kid = self._effective_secrets()
        fut: asyncio.Future[Any] | None = None
        dec_reason: str | None = None
        with self._state_lock:
            req = self._requests.get(token)
            if not req or req.status != ApprovalStatus.PENDING:
                return False

            now = time.time()
            if now > req.expires_at:
                req.status = ApprovalStatus.EXPIRED
                req.decision_reason = "Request expired prior to decision."
                return False

            req.decided_by = user_id
            req.decided_at = now
            if approved:
                req.status = ApprovalStatus.APPROVED
                req.decision_reason = reason or f"Approved by operator '{user_id}'."
            else:
                req.status = ApprovalStatus.REJECTED
                req.decision_reason = reason or f"Rejected by operator '{user_id}'."
            dec_reason = req.decision_reason

            seal_request_decision(
                req,
                approved=approved,
                decided_by=user_id,
                decided_at=now,
                reason=req.decision_reason,
                secret=sec,
                previous_secret=prev_sec,
                key_id=kid,
            )

            fut = self._pending_futures.pop(token, None)
            logger.info(
                "[ApprovalHub] Token '%s' marked as %s by '%s' (decision_digest=%s).",
                token,
                req.status.value if isinstance(req.status, ApprovalStatus) else str(req.status),
                user_id,
                (req.decision_digest or "none")[:12],
            )

        if fut and not fut.done():
            fut.set_result((approved, dec_reason))
        return True

    def verify_request_binding(self, token: str) -> tuple[bool, str]:
        """Validates cryptographic integrity and binding between request and decision."""
        sec, prev_sec, kid = self._effective_secrets()
        with self._state_lock:
            req = self._requests.get(token)
            return verify_approval_request_binding(
                req,
                token,
                secret=sec,
                previous_secret=prev_sec,
                key_id=kid,
            )

    def format_card_markdown(self, token: str) -> str:
        """Renders GitHub-style alert markdown card for human review."""
        with self._state_lock:
            req = self._requests.get(token)
        return render_approval_card_markdown(req, token)

    def format_telegram_inline_keyboard(self, token: str) -> list[list[dict[str, str]]]:
        """Generates inline keyboard markup buttons for Telegram bot."""
        return build_telegram_inline_keyboard(token)

    def issue_mandate(
        self,
        operator: str,
        authorized_symbols: list[str] | None = None,
        max_risk_pct: float = 2.0,
        max_daily_dd_pct: float = 5.0,
        max_open_positions: int = 5,
        max_leverage: float = 30.0,
        ttl_days: float = 30.0,
        metadata: dict[str, Any] | None = None,
        secret: str | bytes | None = None,
    ) -> BoundedMandate:
        return _issue_mandate(
            self,
            operator=operator,
            authorized_symbols=authorized_symbols,
            max_risk_pct=max_risk_pct,
            max_daily_dd_pct=max_daily_dd_pct,
            max_open_positions=max_open_positions,
            max_leverage=max_leverage,
            ttl_days=ttl_days,
            metadata=metadata,
            secret=secret,
        )

    def has_mandate_policy(self) -> bool:
        return _has_mandate_policy(self)

    def validate_mandate(
        self,
        symbol: str,
        risk_pct: float,
        current_positions: int = 0,
        leverage: float = 1.0,
        mandate_id: str | None = None,
        as_of: float | None = None,
        secret: str | bytes | None = None,
        current_daily_drawdown_pct: float | None = None,
    ) -> tuple[bool, str]:
        return _validate_mandate(
            self,
            symbol=symbol,
            risk_pct=risk_pct,
            current_positions=current_positions,
            leverage=leverage,
            mandate_id=mandate_id,
            as_of=as_of,
            secret=secret,
            current_daily_drawdown_pct=current_daily_drawdown_pct,
        )

    def revoke_mandate(self, mandate_id: str, operator: str = "admin", reason: str = "") -> tuple[bool, str]:
        return _revoke_mandate(self, mandate_id=mandate_id, operator=operator, reason=reason)

    def get_active_mandate(self, mandate_id: str | None = None) -> BoundedMandate | None:
        return _get_active_mandate(self, mandate_id=mandate_id)

    def list_mandates(self) -> list[BoundedMandate]:
        return _list_mandates(self)

    async def persist_mandate_state(self, repo: Any, session: Any | None = None) -> None:
        await _persist_mandate_state(self, repo=repo, session=session)

    async def load_mandate_state(self, repo: Any, session: Any | None = None) -> bool:
        return await _load_mandate_state(self, repo=repo, session=session)


def get_approval_hub() -> ApprovalHub:
    """Return canonical singleton ApprovalHub instance."""
    return ApprovalHub.get_instance()


__all__ = [
    "ApprovalHub",
    "ApprovalRequest",
    "ApprovalStatus",
    "BoundedMandate",
    "DEFAULT_APPROVAL_TTL",
    "DEFAULT_MANDATE_TTL",
    "DEFAULT_MAX_REQUESTS",
    "DEFAULT_MAX_STEER_HISTORY",
    "_resolve_mandate_secret",
    "_to_secret_bytes",
    "configure_mandate_secret",
    "get_approval_hub",
]
