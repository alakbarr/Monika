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
import hashlib
import hmac
import inspect
import json
import logging
import math
import secrets
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from enum import Enum
from typing import Any, Union

from monika.domain.risk.approval_transport import ApprovalTransport, canonical_json

logger = logging.getLogger(__name__)

DEFAULT_APPROVAL_TTL = 300.0  # 5 minutes
DEFAULT_MAX_REQUESTS = 500
DEFAULT_MAX_STEER_HISTORY = 200
DEFAULT_MANDATE_TTL = 30.0 * 86400.0  # 30 days in seconds

_SECRET_LOCK = threading.RLock()
_EPHEMERAL_FALLBACK_SECRET: bytes = secrets.token_bytes(32)
_CONFIGURED_MANDATE_SECRET: bytes | None = None
_PREVIOUS_MANDATE_SECRET: bytes | None = None
_ACTIVE_KEY_ID: str = "k1"


def _to_secret_bytes(secret: str | bytes) -> bytes:
    if isinstance(secret, (bytes, bytearray)):
        if len(secret) == 0:
            raise ValueError("Mandate secret must not be empty.")
        return bytes(secret)
    stripped = str(secret).strip()
    if not stripped:
        raise ValueError("Mandate secret must not be empty.")
    return stripped.encode("utf-8")


def configure_mandate_secret(
    secret: str | bytes | None,
    *,
    previous_secret: str | bytes | None = None,
    key_id: str = "k1",
) -> None:
    """Configure process mandate/transport HMAC secret from bootstrap layer."""
    global _CONFIGURED_MANDATE_SECRET, _PREVIOUS_MANDATE_SECRET, _ACTIVE_KEY_ID
    with _SECRET_LOCK:
        _CONFIGURED_MANDATE_SECRET = _to_secret_bytes(secret) if secret is not None else None
        _PREVIOUS_MANDATE_SECRET = _to_secret_bytes(previous_secret) if previous_secret is not None else None
        _ACTIVE_KEY_ID = key_id or "k1"


def _resolve_mandate_secret(explicit_secret: str | bytes | None = None) -> tuple[bytes, bytes | None, str]:
    if explicit_secret is not None:
        return _to_secret_bytes(explicit_secret), None, _ACTIVE_KEY_ID
    with _SECRET_LOCK:
        active = _CONFIGURED_MANDATE_SECRET if _CONFIGURED_MANDATE_SECRET is not None else _EPHEMERAL_FALLBACK_SECRET
        return active, _PREVIOUS_MANDATE_SECRET, _ACTIVE_KEY_ID


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


@dataclass
class ApprovalRequest:
    token: str
    level: int = 1
    action_type: str = ""
    description: str = ""
    details: dict[str, Any] = field(default_factory=dict)
    requested_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    status: Union[ApprovalStatus, str] = ApprovalStatus.PENDING
    decided_by: str | None = None
    decided_at: float | None = None
    decision_reason: str | None = None
    symbol: str = "ALL"
    request_type: str = "trade_proposal"
    request_digest: str | None = None
    decision_digest: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.status, str):
            status_lower = self.status.lower()
            for s in ApprovalStatus:
                if s.value == status_lower:
                    self.status = s
                    break
        if self.expires_at == 0.0:
            self.expires_at = self.requested_at + DEFAULT_APPROVAL_TTL

    @property
    def request_id(self) -> str:
        return self.token

    @request_id.setter
    def request_id(self, val: str) -> None:
        self.token = val

    @property
    def action(self) -> str:
        return self.action_type

    @action.setter
    def action(self, val: str) -> None:
        self.action_type = val

    @property
    def created_at(self) -> float:
        return self.requested_at

    @property
    def operator(self) -> str | None:
        return self.decided_by

    @operator.setter
    def operator(self, val: str | None) -> None:
        self.decided_by = val

    @property
    def rejection_reason(self) -> str | None:
        return self.decision_reason

    @rejection_reason.setter
    def rejection_reason(self, val: str | None) -> None:
        self.decision_reason = val

    @property
    def is_expired(self) -> bool:
        return time.time() > self.expires_at


@dataclass
class BoundedMandate:
    """
    Institutional Bounded Mandate Contract.
    Enforces a strict TTL operator authorization window, symbol scope,
    and portfolio risk boundaries with keyed HMAC-SHA256 tamper-evidence.
    """

    mandate_id: str
    operator: str
    authorized_symbols: list[str] = field(default_factory=lambda: ["ALL"])
    max_risk_per_trade_pct: float = 2.0
    max_daily_drawdown_pct: float = 5.0
    max_open_positions: int = 5
    max_leverage: float = 30.0
    issued_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    status: str = "active"  # UI display state; runtime expiry/revocation evaluated against immutable fields
    signature: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    nonce: str = field(default_factory=lambda: secrets.token_hex(8))
    key_id: str = "k1"

    def __post_init__(self) -> None:
        if self.expires_at == 0.0:
            self.expires_at = self.issued_at + DEFAULT_MANDATE_TTL
        if not self.signature:
            self.signature = self.compute_signature()

    def _canonical_signed_bytes(self) -> bytes:
        payload = {
            "mandate_id": self.mandate_id,
            "operator": self.operator,
            "authorized_symbols": sorted(str(s) for s in self.authorized_symbols),
            "max_risk_per_trade_pct": float(self.max_risk_per_trade_pct),
            "max_daily_drawdown_pct": float(self.max_daily_drawdown_pct),
            "max_open_positions": int(self.max_open_positions),
            "max_leverage": float(self.max_leverage),
            "issued_at": round(float(self.issued_at), 3),
            "expires_at": round(float(self.expires_at), 3),
            "status": str(self.status),
            "nonce": str(self.nonce),
            "key_id": str(self.key_id),
        }
        return canonical_json(payload).encode("utf-8")

    def compute_signature(self, secret: str | bytes | None = None) -> str:
        resolved_bytes, _, _ = _resolve_mandate_secret(secret)
        return hmac.new(resolved_bytes, self._canonical_signed_bytes(), hashlib.sha256).hexdigest()

    def verify_integrity(self, secret: str | bytes | None = None) -> bool:
        if not self.signature:
            return False
        primary_bytes, prev_bytes, _ = _resolve_mandate_secret(secret)
        raw = self._canonical_signed_bytes()
        expected = hmac.new(primary_bytes, raw, hashlib.sha256).hexdigest()
        if hmac.compare_digest(self.signature, expected):
            return True
        if secret is None and prev_bytes is not None:
            expected_prev = hmac.new(prev_bytes, raw, hashlib.sha256).hexdigest()
            if hmac.compare_digest(self.signature, expected_prev):
                return True
        return False

    @property
    def is_expired(self) -> bool:
        return time.time() >= self.expires_at

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> BoundedMandate:
        return cls(
            mandate_id=str(data["mandate_id"]),
            operator=str(data["operator"]),
            authorized_symbols=list(data.get("authorized_symbols", ["ALL"])),
            max_risk_per_trade_pct=float(data.get("max_risk_per_trade_pct", 2.0)),
            max_daily_drawdown_pct=float(data.get("max_daily_drawdown_pct", 5.0)),
            max_open_positions=int(data.get("max_open_positions", 5)),
            max_leverage=float(data.get("max_leverage", 30.0)),
            issued_at=float(data["issued_at"]),
            expires_at=float(data["expires_at"]),
            status=str(data.get("status", "active")),
            signature=str(data.get("signature", "")),
            metadata=dict(data.get("metadata") or {}),
            nonce=str(data.get("nonce") or ""),
            key_id=str(data.get("key_id") or "k1"),
        )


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

    def bind_mandate_repository(self, repo: Any) -> None:
        """Attach persistence repository so mandate issue/revoke survives restarts."""
        with self._state_lock:
            self._mandate_repo = repo

    def _schedule_mandate_persist(self) -> None:
        repo = self._mandate_repo
        if repo is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(self.persist_mandate_state(repo))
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
        payload = canonical_json(sorted(revoked_ids)).encode("utf-8")
        return hmac.new(secret, payload, hashlib.sha256).hexdigest()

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

            if req.request_digest:
                req_payload = ApprovalTransport.create_request(
                    token=req.token,
                    action_type=req.action_type,
                    level=req.level,
                    description=req.description,
                    details=req.details,
                    requested_at=req.requested_at,
                    expires_at=req.expires_at,
                    secret=sec,
                    key_id=kid,
                )
                dec_payload = ApprovalTransport.create_decision(
                    request=req_payload,
                    approved=True,
                    decided_by=operator,
                    decided_at=now,
                    reason=req.decision_reason,
                    secret=sec,
                    previous_secret=prev_sec,
                    key_id=kid,
                )
                req.decision_digest = dec_payload.decision_digest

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

            if req.request_digest:
                req_payload = ApprovalTransport.create_request(
                    token=req.token,
                    action_type=req.action_type,
                    level=req.level,
                    description=req.description,
                    details=req.details,
                    requested_at=req.requested_at,
                    expires_at=req.expires_at,
                    secret=sec,
                    key_id=kid,
                )
                dec_payload = ApprovalTransport.create_decision(
                    request=req_payload,
                    approved=False,
                    decided_by=operator,
                    decided_at=now,
                    reason=req.decision_reason,
                    secret=sec,
                    previous_secret=prev_sec,
                    key_id=kid,
                )
                req.decision_digest = dec_payload.decision_digest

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

            if req.request_digest:
                req_payload = ApprovalTransport.create_request(
                    token=req.token,
                    action_type=req.action_type,
                    level=req.level,
                    description=req.description,
                    details=req.details,
                    requested_at=req.requested_at,
                    expires_at=req.expires_at,
                    secret=sec,
                    key_id=kid,
                )
                dec_payload = ApprovalTransport.create_decision(
                    request=req_payload,
                    approved=approved,
                    decided_by=user_id,
                    decided_at=now,
                    reason=req.decision_reason,
                    secret=sec,
                    previous_secret=prev_sec,
                    key_id=kid,
                )
                req.decision_digest = dec_payload.decision_digest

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
            if not req:
                return False, f"Approval request '{token}' not found."
            if not req.request_digest:
                return False, "Request has no cryptographic request_digest."
            if not req.decision_digest:
                return False, "Request has not been decided or has no decision_digest."

            req_payload = ApprovalTransport.create_request(
                token=req.token,
                action_type=req.action_type,
                level=req.level,
                description=req.description,
                details=req.details,
                requested_at=req.requested_at,
                expires_at=req.expires_at,
                secret=sec,
                key_id=kid,
            )
            dec_payload = ApprovalTransport.create_decision(
                request=req_payload,
                approved=(req.status == ApprovalStatus.APPROVED),
                decided_by=req.decided_by or "unknown",
                decided_at=req.decided_at if req.decided_at is not None else req.requested_at,
                reason=req.decision_reason,
                secret=sec,
                previous_secret=prev_sec,
                key_id=kid,
            )
            if not req_payload.verify_integrity(secret=sec, previous_secret=prev_sec):
                return False, "Request payload integrity check failed."
            if not hmac.compare_digest(req_payload.request_digest, req.request_digest):
                return False, "Request digest binding mismatch."
            if not hmac.compare_digest(dec_payload.decision_digest, req.decision_digest):
                return False, "Decision digest binding mismatch."
            return ApprovalTransport.verify_binding(
                req_payload,
                dec_payload,
                now=req.decided_at,
                secret=sec,
                previous_secret=prev_sec,
            )

    def format_card_markdown(self, token: str) -> str:
        """Renders GitHub-style alert markdown card for human review."""
        with self._state_lock:
            req = self._requests.get(token)
        if not req:
            return f"Approval request `{token}` not found."

        urgency_badge = "CRITICAL ACTION" if req.level >= 3 else "HIGH RISK ACTION"
        digest_tag = f"`{req.request_digest[:12]}...`" if req.request_digest else "`unsigned`"
        lines = [
            f"### [HITL GATE] {urgency_badge} (Level {req.level})",
            f"**Action**: `{req.action_type}`",
            f"**Symbol**: `{req.symbol}`",
            f"**Description**: {req.description}",
            f"**Token**: `{req.token}`",
            f"**Digest**: {digest_tag}",
            f"**Expires**: <t:{int(req.expires_at)}:R>",
            "",
            "**Operation Details:**",
            "```json",
            json.dumps(req.details, indent=2),
            "```",
            "",
            f"*Reply with `/approve {req.token}` or `/reject {req.token}`*",
        ]
        return "\n".join(lines)

    def format_telegram_inline_keyboard(self, token: str) -> list[list[dict[str, str]]]:
        """Generates inline keyboard markup buttons for Telegram bot."""
        return [
            [
                {"text": "Approve", "callback_data": f"appr_yes:{token}"},
                {"text": "Reject", "callback_data": f"appr_no:{token}"},
            ]
        ]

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
        """
        Issues a cryptographic Bounded Mandate Contract with immutable signed fields
        and a strict operator-configurable TTL.
        """
        now = time.time()
        ttl_seconds = float(ttl_days) * 86400.0
        mandate_id = f"mandate_{int(now)}_{secrets.token_hex(8)}"
        symbols = list(authorized_symbols) if authorized_symbols is not None else ["ALL"]
        sec, _, kid = self._effective_secrets(secret)

        mandate = BoundedMandate(
            mandate_id=mandate_id,
            operator=operator,
            authorized_symbols=symbols,
            max_risk_per_trade_pct=max_risk_pct,
            max_daily_drawdown_pct=max_daily_dd_pct,
            max_open_positions=max_open_positions,
            max_leverage=max_leverage,
            issued_at=now,
            expires_at=now + ttl_seconds,
            status="active",
            metadata=metadata or {},
            key_id=kid,
        )
        mandate.signature = mandate.compute_signature(sec)
        with self._state_lock:
            self._mandates[mandate_id] = mandate
            self._active_mandate_id = mandate_id
            self._store_load_failed = False
        self._schedule_mandate_persist()

        logger.info(
            "[ApprovalHub] Issued Bounded Mandate '%s' by %s (symbols=%s, max_risk=%.2f%%, TTL=%.1fd, sig=%s).",
            mandate_id,
            operator,
            symbols,
            max_risk_pct,
            ttl_days,
            mandate.signature[:12],
        )
        return mandate

    def has_mandate_policy(self) -> bool:
        """True if any mandate exists, was revoked, or store failed to load cleanly."""
        with self._state_lock:
            return bool(
                self._mandates or self._active_mandate_id or self._revoked_mandate_ids or self._store_load_failed
            )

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
        """
        Validates trade execution against the active Bounded Mandate Contract.
        Evaluates expiry dynamically against immutable `expires_at` and signed revocation list.
        """
        if not math.isfinite(float(risk_pct)) or float(risk_pct) < 0.0:
            return False, f"Invalid non-finite risk_pct={risk_pct!r} (fail-closed)."
        if not math.isfinite(float(leverage)) or float(leverage) <= 0.0:
            return False, f"Invalid non-finite leverage={leverage!r} (fail-closed)."
        if current_daily_drawdown_pct is not None and (
            not math.isfinite(float(current_daily_drawdown_pct)) or float(current_daily_drawdown_pct) < 0.0
        ):
            return False, f"Invalid non-finite daily drawdown {current_daily_drawdown_pct!r} (fail-closed)."

        sec, _, _ = self._effective_secrets(secret)
        with self._state_lock:
            if self._store_load_failed:
                return False, "Mandate store load/integrity failed; trading blocked (fail-closed)."

            target_id = mandate_id or self._active_mandate_id
            if not target_id or target_id not in self._mandates:
                if self._revoked_mandate_ids:
                    last_rev = sorted(self._revoked_mandate_ids)[-1]
                    return (
                        False,
                        f"Operator mandate '{last_rev}' has been revoked. Re-authorization required.",
                    )
                revoked_list = [m for m in self._mandates.values() if m.status == "revoked"]
                if revoked_list:
                    return (
                        False,
                        f"Operator mandate '{revoked_list[-1].mandate_id}' has been revoked. Re-authorization required.",
                    )
                return False, "No active operator mandate found. Re-authorization required."

            mandate = self._mandates[target_id]
            if target_id in self._revoked_mandate_ids or mandate.status == "revoked":
                return False, f"Operator mandate '{target_id}' has been revoked. Re-authorization required."

            if not mandate.verify_integrity(secret if secret is not None else sec):
                return False, f"Operator mandate '{target_id}' cryptographic integrity check failed."

            if mandate.status != "active":
                return False, f"Operator mandate '{target_id}' status is '{mandate.status}', not active."

            check_time = as_of if as_of is not None else time.time()
            if check_time >= mandate.expires_at:
                mandate.status = "expired"
                mandate.signature = mandate.compute_signature(sec)
                self._schedule_mandate_persist()
                return False, (
                    f"Operator mandate '{target_id}' expired (30-day TTL exceeded). Re-authorization required."
                )

            auth_upper = [str(s).upper() for s in mandate.authorized_symbols]
            if "ALL" not in auth_upper and symbol.upper() not in auth_upper:
                return (
                    False,
                    f"Symbol '{symbol}' not authorized under mandate '{target_id}'. Allowed: {mandate.authorized_symbols}.",
                )

            if risk_pct > mandate.max_risk_per_trade_pct:
                return False, (
                    f"Proposed risk {risk_pct:.2f}% exceeds mandate limit {mandate.max_risk_per_trade_pct:.2f}%."
                )

            if (
                current_daily_drawdown_pct is not None
                and float(current_daily_drawdown_pct) >= mandate.max_daily_drawdown_pct
            ):
                return False, (
                    f"Daily drawdown {current_daily_drawdown_pct:.2f}% breaches mandate ceiling "
                    f"{mandate.max_daily_drawdown_pct:.2f}%."
                )

            try:
                current_pos_count = int(current_positions or 0)
            except Exception:
                return False, f"Invalid open position count {current_positions!r} (fail-closed)."

            if current_pos_count >= mandate.max_open_positions:
                return False, (
                    f"Active open positions ({current_pos_count}) reach/exceed "
                    f"mandate ceiling ({mandate.max_open_positions})."
                )

            if leverage > mandate.max_leverage:
                return False, f"Leverage {leverage:.1f}x exceeds mandate ceiling {mandate.max_leverage:.1f}x."

        return True, f"Trade complies with Bounded Mandate '{target_id}'."

    def revoke_mandate(self, mandate_id: str, operator: str = "admin", reason: str = "") -> tuple[bool, str]:
        """Revokes an active mandate immediately and signs revocation set separately."""
        sec, _, _ = self._effective_secrets()
        with self._state_lock:
            mandate = self._mandates.get(mandate_id)
            if not mandate:
                return False, f"Mandate '{mandate_id}' not found."

            mandate.status = "revoked"
            mandate.signature = mandate.compute_signature(sec)
            self._revoked_mandate_ids.add(mandate_id)
            self._revoked_meta[mandate_id] = {
                "revoked_by": operator,
                "revocation_reason": reason or "Revoked by operator",
                "revoked_at": time.time(),
            }
            self._revocation_mac = self._compute_revocation_mac(self._revoked_mandate_ids, sec)
            if self._active_mandate_id == mandate_id:
                self._active_mandate_id = None
        self._schedule_mandate_persist()

        logger.warning("[ApprovalHub] Mandate '%s' revoked by %s: %s", mandate_id, operator, reason)
        return True, f"Mandate '{mandate_id}' successfully revoked."

    def get_active_mandate(self, mandate_id: str | None = None) -> BoundedMandate | None:
        """Retrieves active mandate, verifying non-revocation and non-expiry dynamically."""
        now = time.time()
        with self._state_lock:
            target_id = mandate_id or self._active_mandate_id
            if not target_id or target_id not in self._mandates:
                return None
            if target_id in self._revoked_mandate_ids:
                return None
            mandate = self._mandates[target_id]
            if mandate.status == "revoked":
                return None
            if now >= mandate.expires_at:
                if mandate.status != "expired":
                    mandate.status = "expired"
                    sec, _, _ = self._effective_secrets()
                    mandate.signature = mandate.compute_signature(sec)
                    self._schedule_mandate_persist()
                return None
            return mandate

    def list_mandates(self) -> list[BoundedMandate]:
        """Lists all registered mandates with dynamically evaluated expiry status."""
        now = time.time()
        with self._state_lock:
            sec, _, _ = self._effective_secrets()
            for m in self._mandates.values():
                if m.mandate_id in self._revoked_mandate_ids and m.status != "revoked":
                    m.status = "revoked"
                    m.signature = m.compute_signature(sec)
                elif m.status == "active" and now >= m.expires_at:
                    m.status = "expired"
                    m.signature = m.compute_signature(sec)
            return list(self._mandates.values())

    async def persist_mandate_state(self, repo: Any, session: Any | None = None) -> None:
        """Persist active bounded mandate + signed revocation list via SystemConfig/RiskRepository."""
        if repo is None:
            return
        sec, _, _ = self._effective_secrets()
        with self._state_lock:
            active_obj = self._mandates.get(self._active_mandate_id) if self._active_mandate_id else None
            active = active_obj.to_dict() if active_obj is not None else None
            rev_payload = {
                "revoked_ids": sorted(self._revoked_mandate_ids),
                "meta": dict(self._revoked_meta),
                "mac": self._compute_revocation_mac(self._revoked_mandate_ids, sec),
            }

        async def _write_cfg(k: str, v: str) -> None:
            if hasattr(repo, "set_system_config_value"):
                await repo.set_system_config_value(k, v, session=session)
            elif hasattr(repo, "set"):
                await repo.set(k, v)

        await _write_cfg("active_bounded_mandate", canonical_json(active) if active is not None else "null")
        await _write_cfg("revoked_mandate_ids", canonical_json(rev_payload))

    async def load_mandate_state(self, repo: Any, session: Any | None = None) -> bool:
        """Restore active bounded mandate + signed revocation list, latching fail-closed on corruption."""
        if repo is None:
            return True

        async def _read_cfg(k: str) -> Any:
            if hasattr(repo, "get_system_config_value"):
                return await repo.get_system_config_value(k, default=None, session=session)
            if hasattr(repo, "get"):
                return await repo.get(k)
            return None

        sec, prev_sec, _ = self._effective_secrets()
        try:
            raw_rev = await _read_cfg("revoked_mandate_ids")
            raw_active = await _read_cfg("active_bounded_mandate")
            rev_ids: set[str] = set()
            rev_meta: dict[str, dict[str, Any]] = {}
            if raw_rev:
                rev_obj = json.loads(raw_rev) if isinstance(raw_rev, str) else raw_rev
                if not isinstance(rev_obj, dict) or not isinstance(rev_obj.get("revoked_ids"), list):
                    raise ValueError("Corrupted revoked_mandate_ids payload")
                rev_ids = {str(x) for x in rev_obj["revoked_ids"]}
                rev_meta = dict(rev_obj.get("meta") or {})
                mac = str(rev_obj.get("mac") or "")
                expected_mac = self._compute_revocation_mac(rev_ids, sec)
                ok_mac = hmac.compare_digest(mac, expected_mac)
                if not ok_mac and prev_sec is not None:
                    ok_mac = hmac.compare_digest(mac, self._compute_revocation_mac(rev_ids, prev_sec))
                if not ok_mac:
                    raise ValueError("revoked_mandate_ids HMAC verification failed")

            loaded_mandate: BoundedMandate | None = None
            if raw_active and raw_active != "null":
                act_obj = json.loads(raw_active) if isinstance(raw_active, str) else raw_active
                if act_obj is not None:
                    if not isinstance(act_obj, dict):
                        raise ValueError("Corrupted active_bounded_mandate payload")
                    loaded_mandate = BoundedMandate.from_dict(act_obj)
                    if not loaded_mandate.verify_integrity():
                        raise ValueError("active_bounded_mandate HMAC verification failed")

            with self._state_lock:
                self._revoked_mandate_ids = rev_ids
                self._revoked_meta = rev_meta
                if loaded_mandate is not None:
                    self._mandates[loaded_mandate.mandate_id] = loaded_mandate
                    self._active_mandate_id = (
                        None if loaded_mandate.mandate_id in rev_ids else loaded_mandate.mandate_id
                    )
                self._store_load_failed = False
            return True
        except Exception as exc:
            logger.critical("[ApprovalHub] Failed verifying persisted mandate store (fail-closed): %s", exc)
            with self._state_lock:
                self._store_load_failed = True
            return False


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
    "configure_mandate_secret",
    "get_approval_hub",
]
