# ==============================================================================
# File: risk/approval_transport.py
# ==============================================================================

"""
Cryptographic Approval Transport & Tamper-Proof Binding Protocol.
Pure stdlib HMAC-SHA256 / SHA-256 digest sealing across approval requests and decisions,
preventing tampering, parameter injection, replay attacks, and cross-channel spoofing.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import Enum
from typing import Any, Union


def canonical_json(data: Any) -> str:
    """
    Serializes arbitrary data into deterministic canonical JSON format:
    - Sorted dictionary keys
    - Minimal compact separators (',', ':')
    - Standardized ISO timestamps
    - Stripped whitespace
    """

    def _default_serializer(obj: Any) -> Any:
        if isinstance(obj, datetime):
            return obj.isoformat()
        if isinstance(obj, Enum):
            return obj.value
        if hasattr(obj, "to_dict"):
            return obj.to_dict()
        if hasattr(obj, "__dict__"):
            return {k: v for k, v in obj.__dict__.items() if not k.startswith("_")}
        return str(obj)

    return json.dumps(
        data,
        default=_default_serializer,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )


def compute_sha256_digest(content: Union[str, bytes]) -> str:
    """Computes lowercase hex SHA-256 digest of utf-8 encoded content."""
    if isinstance(content, str):
        content = content.encode("utf-8")
    return hashlib.sha256(content).hexdigest()


def compute_hmac_sha256(
    content: Union[str, bytes],
    secret: bytes,
    *,
    key_id: str = "k1",
) -> str:
    """Compute keyed HMAC-SHA256 tag formatted as `<key_id>:<hex>` (or `<hex>` if key_id is empty)."""
    if not isinstance(secret, (bytes, bytearray)) or len(secret) == 0:
        raise ValueError("HMAC secret must be non-empty bytes.")
    raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
    digest = hmac.new(bytes(secret), raw, hashlib.sha256).hexdigest()
    return f"{key_id}:{digest}" if key_id else digest


def verify_hmac_sha256(
    content: Union[str, bytes],
    mac: str,
    secret: bytes,
    *,
    previous_secret: bytes | None = None,
    key_id: str | None = None,
) -> bool:
    """Constant-time verification of HMAC-SHA256 tag with optional key rotation fallback."""
    if not mac or not isinstance(secret, (bytes, bytearray)) or len(secret) == 0:
        return False
    raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
    provided_kid = ""
    provided_hex = mac
    if ":" in mac:
        provided_kid, provided_hex = mac.split(":", 1)
    if key_id is not None and provided_kid and provided_kid != key_id:
        if previous_secret is None:
            return False

    expected_primary = hmac.new(bytes(secret), raw, hashlib.sha256).hexdigest()
    if hmac.compare_digest(provided_hex, expected_primary):
        return True
    if previous_secret:
        expected_prev = hmac.new(bytes(previous_secret), raw, hashlib.sha256).hexdigest()
        if hmac.compare_digest(provided_hex, expected_prev):
            return True
    return False


@dataclass
class ApprovalRequestPayload:
    token: str
    action_type: str
    level: int
    description: str
    details: dict[str, Any]
    requested_at: float
    expires_at: float
    request_digest: str = ""
    key_id: str = "k1"

    def __post_init__(self) -> None:
        if not self.request_digest:
            self.request_digest = self.compute_digest()

    def _canonical_content(self) -> str:
        canonical_payload = {
            "token": self.token,
            "action_type": self.action_type,
            "level": self.level,
            "description": self.description,
            "details": self.details,
            "requested_at": round(self.requested_at, 4),
            "expires_at": round(self.expires_at, 4),
        }
        return canonical_json(canonical_payload)

    def compute_digest(self, secret: bytes | None = None, *, key_id: str | None = None) -> str:
        """Computes keyed HMAC-SHA256 digest when secret is supplied, else canonical SHA-256."""
        raw = self._canonical_content()
        if secret is not None:
            kid = self.key_id if key_id is None else key_id
            return compute_hmac_sha256(raw, secret, key_id=kid)
        return compute_sha256_digest(raw)

    def verify_integrity(self, secret: bytes | None = None, *, previous_secret: bytes | None = None) -> bool:
        """Verifies request_digest against payload content using constant-time comparison."""
        if secret is not None:
            return verify_hmac_sha256(
                self._canonical_content(),
                self.request_digest,
                secret,
                previous_secret=previous_secret,
            )
        return hmac.compare_digest(self.request_digest, self.compute_digest())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ApprovalDecisionPayload:
    token: str
    request_digest: str
    approved: bool
    decided_by: str
    decided_at: float
    reason: str | None = None
    decision_digest: str = ""
    key_id: str = "k1"

    def __post_init__(self) -> None:
        if not self.decision_digest:
            self.decision_digest = self.compute_digest()

    def _canonical_content(self) -> str:
        canonical_payload = {
            "token": self.token,
            "request_digest": self.request_digest,
            "approved": bool(self.approved),
            "decided_by": self.decided_by,
            "decided_at": round(self.decided_at, 4),
            "reason": self.reason or "",
        }
        return canonical_json(canonical_payload)

    def compute_digest(self, secret: bytes | None = None, *, key_id: str | None = None) -> str:
        """Computes keyed HMAC-SHA256 digest when secret is supplied, else canonical SHA-256."""
        raw = self._canonical_content()
        if secret is not None:
            kid = self.key_id if key_id is None else key_id
            return compute_hmac_sha256(raw, secret, key_id=kid)
        return compute_sha256_digest(raw)

    def verify_integrity(self, secret: bytes | None = None, *, previous_secret: bytes | None = None) -> bool:
        """Verifies decision_digest against payload content using constant-time comparison."""
        if secret is not None:
            return verify_hmac_sha256(
                self._canonical_content(),
                self.decision_digest,
                secret,
                previous_secret=previous_secret,
            )
        return hmac.compare_digest(self.decision_digest, self.compute_digest())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ApprovalTransport:
    """
    High-assurance transport protocol validator for trade executions & HITL authorizations.
    Supports keyed HMAC-SHA256 sealing + key rotation (`previous_secret`).
    """

    def __init__(
        self, secret: bytes | None = None, *, previous_secret: bytes | None = None, key_id: str = "k1"
    ) -> None:
        self._secret = secret
        self._previous_secret = previous_secret
        self._key_id = key_id

    def seal_request(self, payload: dict[str, Any]) -> str:
        """Seal an arbitrary payload dict for transport verification (ApprovalTransportProtocol)."""
        raw = canonical_json(payload)
        if self._secret is not None:
            return compute_hmac_sha256(raw, self._secret, key_id=self._key_id)
        return compute_sha256_digest(raw)

    def verify_decision(self, request_payload: dict[str, Any], token: str) -> bool:
        """Verify sealed token integrity over request payload (ApprovalTransportProtocol)."""
        raw = canonical_json(request_payload)
        if self._secret is not None:
            return verify_hmac_sha256(
                raw,
                token,
                self._secret,
                previous_secret=self._previous_secret,
            )
        return hmac.compare_digest(compute_sha256_digest(raw), token)

    @staticmethod
    def create_request(
        token: str,
        action_type: str,
        level: int,
        description: str,
        details: dict[str, Any],
        requested_at: float,
        expires_at: float,
        secret: bytes | None = None,
        key_id: str = "k1",
    ) -> ApprovalRequestPayload:
        """Creates a cryptographically sealed approval request payload."""
        req = ApprovalRequestPayload(
            token=token,
            action_type=action_type,
            level=level,
            description=description,
            details=details,
            requested_at=requested_at,
            expires_at=expires_at,
            key_id=key_id,
        )
        if secret is not None:
            req.request_digest = req.compute_digest(secret=secret, key_id=key_id)
        return req

    @staticmethod
    def create_decision(
        request: ApprovalRequestPayload,
        approved: bool,
        decided_by: str,
        decided_at: float,
        reason: str | None = None,
        secret: bytes | None = None,
        previous_secret: bytes | None = None,
        key_id: str = "k1",
    ) -> ApprovalDecisionPayload:
        """Creates an approval decision cryptographically bound to request's digest."""
        if not request.verify_integrity(secret=secret, previous_secret=previous_secret):
            raise ValueError("Cannot sign decision for an invalid/tampered request payload.")

        dec = ApprovalDecisionPayload(
            token=request.token,
            request_digest=request.request_digest,
            approved=approved,
            decided_by=decided_by,
            decided_at=decided_at,
            reason=reason,
            key_id=key_id,
        )
        if secret is not None:
            dec.decision_digest = dec.compute_digest(secret=secret, key_id=key_id)
        return dec

    @staticmethod
    def verify_binding(
        request: ApprovalRequestPayload,
        decision: ApprovalDecisionPayload,
        now: float | None = None,
        secret: bytes | None = None,
        previous_secret: bytes | None = None,
    ) -> tuple[bool, str]:
        """
        Validates cryptographic integrity and tamper-proof binding between request and decision:
        1. Request digest integrity
        2. Decision digest integrity
        3. Token match
        4. Request digest exact match inside decision
        5. Expiration boundary check
        """
        if not request.verify_integrity(secret=secret, previous_secret=previous_secret):
            return False, "Approval request digest mismatch (payload corrupted or tampered)."

        if not decision.verify_integrity(secret=secret, previous_secret=previous_secret):
            return False, "Approval decision digest mismatch (decision payload corrupted or tampered)."

        if request.token != decision.token:
            return False, f"Token mismatch: request={request.token} vs decision={decision.token}."

        if not hmac.compare_digest(decision.request_digest, request.request_digest):
            return False, (
                f"Cryptographic binding failed: decision refers to request digest {decision.request_digest}, "
                f"but request digest is {request.request_digest}."
            )

        current_time = now if now is not None else decision.decided_at
        if current_time > request.expires_at:
            return (
                False,
                f"Decision arrived after request expiry (now={current_time} > expires_at={request.expires_at}).",
            )

        return True, "Approval binding verified successfully."
