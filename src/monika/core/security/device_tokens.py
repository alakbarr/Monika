# ==============================================================================
# File: core/security/device_tokens.py
# ==============================================================================

"""Device token cryptography, OTP pairing, node identity persistence, and comment tagging."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
from pathlib import Path
import os
import re
import secrets
import socket
import threading
import time
from typing import Callable, Literal, Optional

from monika.core.paths import atomic_write_text, get_base_dir, get_node_identity_path

DEVICE_TOKEN_PREFIX = "mkd_"
OTP_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
VALID_DEPLOYMENT_MODES: tuple[str, ...] = ("local", "vps", "remote_only")
DeploymentMode = Literal["local", "vps", "remote_only"]
_DEPLOYMENT_MODE_MAP: dict[str, DeploymentMode] = {
    "local": "local",
    "vps": "vps",
    "remote_only": "remote_only",
}

_NODE_ID_RE = re.compile(r"^nd_[0-9a-f]{12}$")
_NODE_TAG_HEX_RE = re.compile(r"^[0-9a-fA-F]{4}$")
_NODE_COMMENT_PREFIX_RE = re.compile(r"^(?:N:[0-9a-fA-F]{4}\|)+")
_NODE_COMMENT_PARSE_RE = re.compile(r"(?:^|\s)N:([0-9a-fA-F]{4})\|")
_NONCE_MARKER_RE = re.compile(r"m:[0-9a-fA-F]{8,16}")


def generate_device_token() -> str:
    """Mint a cryptographically random binary-owner remote device token (`mkd_...`)."""
    return f"{DEVICE_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"


def is_device_token(candidate: Optional[str]) -> bool:
    """Return True when candidate resembles an issued `mkd_*` device token."""
    clean = (candidate or "").strip()
    return clean.startswith(DEVICE_TOKEN_PREFIX) and len(clean) > len(DEVICE_TOKEN_PREFIX) + 4


def generate_salt() -> str:
    """Return a 32-hex-char per-credential salt."""
    return secrets.token_hex(16)


def hash_device_token(token: str, salt: str) -> str:
    """Hash a raw device token with a per-device SHA-256 salt."""
    payload = f"{salt}:{token.strip()}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def verify_device_token_hash(candidate: str, salt: str, expected_hash: str) -> bool:
    """Verify a candidate device token in constant time using `hmac.compare_digest`."""
    clean = (candidate or "").strip()
    if not clean or not salt or not expected_hash or not is_device_token(clean):
        return False
    computed = hash_device_token(clean, salt)
    return hmac.compare_digest(computed, expected_hash.strip())


def generate_pairing_otp() -> str:
    """Generate an 8-character single-use pairing code formatted as `XXXX-XXXX`."""
    part1 = "".join(secrets.choice(OTP_ALPHABET) for _ in range(4))
    part2 = "".join(secrets.choice(OTP_ALPHABET) for _ in range(4))
    return f"{part1}-{part2}"


def normalize_otp(otp_code: str) -> str:
    """Normalize OTP code for comparison by removing spaces/hyphens and uppercasing."""
    return re.sub(r"[\s-]+", "", (otp_code or "").strip()).upper()


def hash_otp(otp_code: str, salt: str) -> str:
    """Hash a normalized single-use OTP code with its challenge salt."""
    norm = normalize_otp(otp_code)
    payload = f"{salt}:{norm}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def verify_otp_hash(candidate: str, salt: str, expected_hash: str) -> bool:
    """Verify a candidate OTP code against salted hash in constant time."""
    norm = normalize_otp(candidate)
    if len(norm) != 8 or not salt or not expected_hash:
        return False
    computed = hash_otp(norm, salt)
    return hmac.compare_digest(computed, expected_hash.strip())


def _resolve_default_deployment_mode(explicit_mode: Optional[str] = None) -> DeploymentMode:
    if explicit_mode:
        mapped = _DEPLOYMENT_MODE_MAP.get(explicit_mode.strip().lower())
        if mapped is not None:
            return mapped
    env_mode = _DEPLOYMENT_MODE_MAP.get(os.getenv("MONIKA_DEPLOYMENT_MODE", "").strip().lower())
    if env_mode is not None:
        return env_mode
    marker_path = get_base_dir() / ".monika_mode"
    if marker_path.is_file():
        try:
            raw_mode = _DEPLOYMENT_MODE_MAP.get(marker_path.read_text(encoding="utf-8").strip().lower())
            if raw_mode is not None:
                return raw_mode
        except OSError as exc:
            logging.getLogger(__name__).debug("Failed reading deployment mode marker %s: %s", marker_path, exc)
    return "local"


def _default_node_label(mode: DeploymentMode) -> str:
    host = (socket.gethostname() or "").strip()
    if host:
        return host[:24]
    return "VPS Node" if mode == "vps" else "Local Node"


@dataclass(frozen=True)
class NodeIdentity:
    """Stable per-node cryptographic identity persisted under `MONIKA_HOME/data/`."""

    node_id: str
    node_tag: str
    label: str
    deployment_mode: DeploymentMode
    created_at: str


def _parse_identity_payload(
    payload: object,
    *,
    override_label: Optional[str] = None,
    override_mode: Optional[str] = None,
) -> Optional[NodeIdentity]:
    if not isinstance(payload, dict):
        return None
    node_id = str(payload.get("node_id") or "").strip().lower()
    if not _NODE_ID_RE.match(node_id):
        return None
    node_tag = node_id[3:7]
    stored_mode = _DEPLOYMENT_MODE_MAP.get(str(payload.get("deployment_mode") or "").strip().lower())
    eff_mode: DeploymentMode = (
        _resolve_default_deployment_mode(override_mode)
        if override_mode
        else (stored_mode if stored_mode is not None else _resolve_default_deployment_mode())
    )
    raw_label = (override_label if override_label is not None else str(payload.get("label") or "")).strip()
    label = (raw_label or _default_node_label(eff_mode))[:24]
    created_at = str(payload.get("created_at") or "").strip() or datetime.now(timezone.utc).isoformat()
    return NodeIdentity(
        node_id=node_id,
        node_tag=node_tag,
        label=label,
        deployment_mode=eff_mode,
        created_at=created_at,
    )


def get_or_create_node_identity(
    *,
    label: Optional[str] = None,
    deployment_mode: Optional[str] = None,
    identity_path: Optional[Path] = None,
) -> NodeIdentity:
    """Load, validate, or atomically mint this host's persistent `NodeIdentity`."""
    target_path = identity_path or get_node_identity_path()
    loaded: Optional[NodeIdentity] = None
    needs_write = False

    if target_path.is_file():
        try:
            raw_json = json.loads(target_path.read_text(encoding="utf-8"))
            loaded = _parse_identity_payload(
                raw_json,
                override_label=label,
                override_mode=deployment_mode,
            )
            if loaded is None:
                needs_write = True
            elif label is not None or (deployment_mode is not None and deployment_mode in VALID_DEPLOYMENT_MODES):
                needs_write = True
        except OSError, json.JSONDecodeError, ValueError:
            needs_write = True
    else:
        needs_write = True

    if loaded is None:
        node_id = f"nd_{secrets.token_hex(6)}"
        eff_mode = _resolve_default_deployment_mode(deployment_mode)
        eff_label = ((label or "").strip() or _default_node_label(eff_mode))[:24]
        loaded = NodeIdentity(
            node_id=node_id,
            node_tag=node_id[3:7],
            label=eff_label,
            deployment_mode=eff_mode,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        needs_write = True

    if needs_write:
        serialized = json.dumps(
            {
                "node_id": loaded.node_id,
                "node_tag": loaded.node_tag,
                "label": loaded.label,
                "deployment_mode": loaded.deployment_mode,
                "created_at": loaded.created_at,
            },
            indent=2,
            sort_keys=True,
        )
        atomic_write_text(target_path, serialized)

    return loaded


def format_node_order_comment(node_tag: str, base_comment: str = "") -> str:
    """Format broker order comment with `N:<4-hex>|` tag within MT5's 31-character limit."""
    clean_tag = (node_tag or "").strip().lower()
    if not _NODE_TAG_HEX_RE.match(clean_tag):
        clean_tag = "0000"
    tag_prefix = f"N:{clean_tag}|"

    raw = (base_comment or "").strip()
    nonce_match = _NONCE_MARKER_RE.search(raw)
    if nonce_match:
        marker = nonce_match.group(0)
        without_nonce = raw.replace(marker, "").strip()
        stripped_body = _NODE_COMMENT_PREFIX_RE.sub("", without_nonce).strip()
        rem = max(0, 31 - len(marker) - 1)
        tagged_rest = f"{tag_prefix}{stripped_body}"[:rem] if rem > 0 else ""
        return f"{marker} {tagged_rest}".strip()[:31]

    stripped_body = _NODE_COMMENT_PREFIX_RE.sub("", raw).strip()
    return f"{tag_prefix}{stripped_body}"[:31]


def parse_node_tag_from_comment(comment: Optional[str]) -> Optional[str]:
    """Extract normalized 4-hex `N:<tag>|` identifier from broker order/position comment."""
    if not comment:
        return None
    match = _NODE_COMMENT_PARSE_RE.search(comment)
    return match.group(1).lower() if match else None


class PairingIpRateLimiter:
    """Per-IP OTP exchange attempt limiter (3 wrong tries -> 5 minute fail-closed lockout)."""

    def __init__(
        self,
        *,
        max_attempts: int = 3,
        lockout_seconds: float = 300.0,
        max_tracked_ips: int = 2048,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_attempts = max(1, int(max_attempts))
        self._lockout_seconds = max(1.0, float(lockout_seconds))
        self._max_tracked_ips = max(16, int(max_tracked_ips))
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._locked_until: dict[str, float] = {}

    def _evict_if_full(self, client_ip: str) -> None:
        if client_ip not in self._failures and len(self._failures) >= self._max_tracked_ips:
            oldest = next(iter(self._failures))
            self._failures.pop(oldest, None)
            self._locked_until.pop(oldest, None)

    def is_locked_out(self, client_ip: str) -> tuple[bool, float]:
        """Return `(locked, retry_after_seconds)` for the given client IP."""
        key = (client_ip or "unknown").strip() or "unknown"
        now = self._clock()
        with self._lock:
            until = self._locked_until.get(key)
            if until is None:
                return False, 0.0
            remaining = until - now
            if remaining > 0:
                return True, remaining
            self._locked_until.pop(key, None)
            self._failures.pop(key, None)
            return False, 0.0

    def record_failure(self, client_ip: str) -> tuple[bool, int]:
        """Increment failure count for `client_ip`; return `(locked_now, remaining_tries)`."""
        key = (client_ip or "unknown").strip() or "unknown"
        now = self._clock()
        with self._lock:
            until = self._locked_until.get(key)
            if until is not None and until > now:
                return True, 0
            if until is not None and until <= now:
                self._locked_until.pop(key, None)
                self._failures.pop(key, None)

            self._evict_if_full(key)
            count = self._failures.get(key, 0) + 1
            self._failures[key] = count
            if count >= self._max_attempts:
                self._locked_until[key] = now + self._lockout_seconds
                return True, 0
            return False, self._max_attempts - count

    def record_success(self, client_ip: str) -> None:
        """Reset failure tracking after a valid OTP exchange."""
        key = (client_ip or "unknown").strip() or "unknown"
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)

    def clear(self) -> None:
        """Clear all IP lockout entries."""
        with self._lock:
            self._failures.clear()
            self._locked_until.clear()


_DEFAULT_PAIRING_IP_LIMITER = PairingIpRateLimiter()


def get_pairing_ip_limiter() -> PairingIpRateLimiter:
    """Return the process-wide thread-safe pairing IP lockout limiter."""
    return _DEFAULT_PAIRING_IP_LIMITER


__all__ = [
    "DEVICE_TOKEN_PREFIX",
    "DeploymentMode",
    "NodeIdentity",
    "OTP_ALPHABET",
    "PairingIpRateLimiter",
    "VALID_DEPLOYMENT_MODES",
    "format_node_order_comment",
    "generate_device_token",
    "generate_pairing_otp",
    "generate_salt",
    "get_or_create_node_identity",
    "get_pairing_ip_limiter",
    "hash_device_token",
    "hash_otp",
    "is_device_token",
    "normalize_otp",
    "parse_node_tag_from_comment",
    "verify_device_token_hash",
    "verify_otp_hash",
]
