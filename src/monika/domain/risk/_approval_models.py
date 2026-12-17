"""
Models, Secret Signing, and Transport Binding Helpers for HITL ApprovalHub.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import hashlib
import hmac
import json
import secrets
import threading
import time
from typing import Any, Union

from monika.domain.risk.approval_transport import ApprovalTransport, canonical_json
from monika.domain.risk.defaults import (
    DEFAULT_MANDATE_MAX_DAILY_DRAWDOWN_PCT,
    DEFAULT_MANDATE_MAX_LEVERAGE,
    DEFAULT_MANDATE_MAX_OPEN_POSITIONS,
    DEFAULT_MANDATE_MAX_RISK_PER_TRADE_PCT,
    DEFAULT_MANDATE_TTL_DAYS,
)

DEFAULT_APPROVAL_TTL = 300.0  # 5 minutes
DEFAULT_MAX_REQUESTS = 500
DEFAULT_MAX_STEER_HISTORY = 200
DEFAULT_MANDATE_TTL = DEFAULT_MANDATE_TTL_DAYS * 86400.0  # 30 days in seconds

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
    max_risk_per_trade_pct: float = DEFAULT_MANDATE_MAX_RISK_PER_TRADE_PCT
    max_daily_drawdown_pct: float = DEFAULT_MANDATE_MAX_DAILY_DRAWDOWN_PCT
    max_open_positions: int = DEFAULT_MANDATE_MAX_OPEN_POSITIONS
    max_leverage: float = DEFAULT_MANDATE_MAX_LEVERAGE
    issued_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    status: str = "active"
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
            max_risk_per_trade_pct=float(data.get("max_risk_per_trade_pct", DEFAULT_MANDATE_MAX_RISK_PER_TRADE_PCT)),
            max_daily_drawdown_pct=float(data.get("max_daily_drawdown_pct", DEFAULT_MANDATE_MAX_DAILY_DRAWDOWN_PCT)),
            max_open_positions=int(data.get("max_open_positions", DEFAULT_MANDATE_MAX_OPEN_POSITIONS)),
            max_leverage=float(data.get("max_leverage", DEFAULT_MANDATE_MAX_LEVERAGE)),
            issued_at=float(data["issued_at"]),
            expires_at=float(data["expires_at"]),
            status=str(data.get("status", "active")),
            signature=str(data.get("signature", "")),
            metadata=dict(data.get("metadata") or {}),
            nonce=str(data.get("nonce") or ""),
            key_id=str(data.get("key_id") or "k1"),
        )


def seal_request_decision(
    req: ApprovalRequest,
    *,
    approved: bool,
    decided_by: str,
    decided_at: float,
    reason: str | None,
    secret: bytes,
    previous_secret: bytes | None,
    key_id: str,
) -> str | None:
    """Create cryptographic decision digest if request carries a request_digest."""
    if not req.request_digest:
        return req.decision_digest
    req_payload = ApprovalTransport.create_request(
        token=req.token,
        action_type=req.action_type,
        level=req.level,
        description=req.description,
        details=req.details,
        requested_at=req.requested_at,
        expires_at=req.expires_at,
        secret=secret,
        key_id=key_id,
    )
    dec_payload = ApprovalTransport.create_decision(
        request=req_payload,
        approved=approved,
        decided_by=decided_by,
        decided_at=decided_at,
        reason=reason,
        secret=secret,
        previous_secret=previous_secret,
        key_id=key_id,
    )
    req.decision_digest = dec_payload.decision_digest
    return req.decision_digest


def verify_approval_request_binding(
    req: ApprovalRequest | None,
    token: str,
    *,
    secret: bytes,
    previous_secret: bytes | None,
    key_id: str,
) -> tuple[bool, str]:
    """Validate cryptographic integrity and binding between request and decision."""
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
        secret=secret,
        key_id=key_id,
    )
    dec_payload = ApprovalTransport.create_decision(
        request=req_payload,
        approved=(req.status == ApprovalStatus.APPROVED),
        decided_by=req.decided_by or "unknown",
        decided_at=req.decided_at if req.decided_at is not None else req.requested_at,
        reason=req.decision_reason,
        secret=secret,
        previous_secret=previous_secret,
        key_id=key_id,
    )
    if not req_payload.verify_integrity(secret=secret, previous_secret=previous_secret):
        return False, "Request payload integrity check failed."
    if not hmac.compare_digest(req_payload.request_digest, req.request_digest):
        return False, "Request digest binding mismatch."
    if not hmac.compare_digest(dec_payload.decision_digest, req.decision_digest):
        return False, "Decision digest binding mismatch."
    return ApprovalTransport.verify_binding(
        req_payload,
        dec_payload,
        now=req.decided_at,
        secret=secret,
        previous_secret=previous_secret,
    )


def render_approval_card_markdown(req: ApprovalRequest | None, token: str) -> str:
    """Render GitHub-style alert markdown card for human review."""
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


def build_telegram_inline_keyboard(token: str) -> list[list[dict[str, str]]]:
    """Generate inline keyboard markup buttons for Telegram bot."""
    return [
        [
            {"text": "Approve", "callback_data": f"appr_yes:{token}"},
            {"text": "Reject", "callback_data": f"appr_no:{token}"},
        ]
    ]
