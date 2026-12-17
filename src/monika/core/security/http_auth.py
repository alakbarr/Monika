# ==============================================================================
# Package: monika.core.security
# File: http_auth.py
# Description: Unified HTTP/WS Authentication, Locality, Per-Boot Token & Tickets
# ==============================================================================

from __future__ import annotations

import hashlib
import logging
import os
import secrets
import subprocess
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Mapping, Optional
from urllib.parse import urlparse

from monika.core import paths as core_paths

logger = logging.getLogger("Monika.Core.Security.HttpAuth")

TRUSTED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
NATIVE_TRUSTED_ORIGINS = frozenset(
    {
        "tauri://localhost",
        "http://tauri.localhost",
        "https://tauri.localhost",
        "https://appassets.androidplatform.net",
    }
)
LOCAL_SESSION_COOKIE_NAME = "monika_local_session"


def is_trusted_native_origin(origin: Optional[str]) -> bool:
    """Return True if an Origin header belongs to an embedded Tauri/Android WebView origin."""
    return (origin or "").strip() in NATIVE_TRUSTED_ORIGINS


def owner_fingerprint(candidate_token: Optional[str]) -> str:
    """Compute bounded SHA-256 fingerprint prefix for an owner credential."""
    raw = (candidate_token or "").strip()
    if not raw:
        return ""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def resolve_client_locality(
    direct_ip: Optional[str],
    headers: Optional[Mapping[str, str]] = None,
) -> tuple[str, bool]:
    """Resolve effective client IP and whether the request is genuinely direct localhost.

    Fail-closed: ANY presence of ``X-Forwarded-For`` disqualifies ``is_localhost``
    so reverse-proxied remote clients can never inherit localhost privileges.
    """
    raw_ip = (direct_ip or "").strip() or "unknown"
    forwarded = ""
    if headers is not None:
        for key, val in headers.items():
            if key.lower() == "x-forwarded-for":
                forwarded = str(val or "").strip()
                break

    if forwarded:
        if raw_ip in TRUSTED_LOOPBACK_HOSTS:
            ips = [ip.strip() for ip in forwarded.split(",") if ip.strip()]
            client_host = ips[0] if ips else raw_ip
        else:
            client_host = raw_ip
        return client_host, False

    is_localhost = raw_ip in TRUSTED_LOOPBACK_HOSTS
    return raw_ip, is_localhost


def is_localhost_url(url: Optional[str]) -> bool:
    """Return True only when URL explicitly targets loopback host."""
    if not url:
        return False
    try:
        parsed = urlparse(url)
        host = (parsed.hostname or "").strip().lower()
        return host in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def _restrict_file_permissions(path: Path) -> None:
    """Restrict token file permissions to current user only (POSIX 0600 / Windows ACL)."""
    try:
        os.chmod(path, 0o600)
    except OSError as exc:
        logger.debug("POSIX chmod failed on token path %s: %s", path, exc)
    if os.name == "nt":
        username = os.environ.get("USERNAME") or os.environ.get("USER") or ""
        if username:
            try:
                subprocess.run(
                    [
                        "icacls",
                        str(path),
                        "/inheritance:r",
                        "/grant:r",
                        f"{username}:(F)",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3.0,
                    check=False,
                )
            except Exception as exc:
                logger.warning("Windows icacls ACL hardening failed for %s: %s", path, exc)


class LocalAdminTokenManager:
    """Per-boot ephemeral localhost owner token stored in ``data/runtime_admin_token``.

    Only valid on genuine direct localhost connections when ``DASHBOARD_API_KEY``
    is not configured. Never accepted over remote/forwarded hops.
    """

    _lock = threading.Lock()
    _boot_token: Optional[str] = None
    _boot_path: Optional[Path] = None

    @classmethod
    def get_token_path(cls) -> Path:
        return core_paths.get_data_dir() / "runtime_admin_token"

    @classmethod
    def get_or_create_token(cls) -> str:
        with cls._lock:
            token_path = cls.get_token_path()
            if cls._boot_token and cls._boot_path == token_path and token_path.exists():
                return cls._boot_token

            token = secrets.token_urlsafe(32)
            token_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = token_path.with_suffix(".tmp")
            try:
                fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(token)
                    fh.flush()
                    os.fsync(fh.fileno())
                try:
                    os.replace(tmp_path, token_path)
                except PermissionError:
                    _restrict_file_permissions(token_path)
                    os.replace(tmp_path, token_path)
                _restrict_file_permissions(token_path)
            finally:
                if tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError as exc:
                        logger.debug("Non-fatal temp token unlink failed for %s: %s", tmp_path, exc)
            cls._boot_token = token
            cls._boot_path = token_path
            return token

    @classmethod
    def read_token(cls) -> Optional[str]:
        with cls._lock:
            if cls._boot_token and cls._boot_path == cls.get_token_path():
                return cls._boot_token
            token_path = cls.get_token_path()
            try:
                if token_path.exists():
                    raw = token_path.read_text(encoding="utf-8").strip()
                    return raw or None
            except OSError:
                return None
            return None

    @classmethod
    def verify_token(cls, candidate: str) -> bool:
        clean = (candidate or "").strip()
        if not clean:
            return False
        with cls._lock:
            active = cls._boot_token
            token_path = cls.get_token_path()
            if active and secrets.compare_digest(active, clean):
                return True
            try:
                if token_path.exists():
                    disk_tok = token_path.read_text(encoding="utf-8").strip()
                    if disk_tok and secrets.compare_digest(disk_tok, clean):
                        return True
            except OSError:
                return False
            return False

    @classmethod
    def reset_for_tests(cls) -> None:
        with cls._lock:
            cls._boot_token = None
            cls._boot_path = None


@dataclass(frozen=True)
class OwnerAuthResult:
    """Fail-closed binary authentication result for single-owner access."""

    authenticated: bool
    auth_mode: Literal["api_key", "device_token", "local_session", "none"]
    principal_id: str = "owner"
    device_id: Optional[str] = None
    fingerprint: str = ""


def _match_api_key(clean_token: str, clean_api_key: str) -> Optional[OwnerAuthResult]:
    if clean_api_key and secrets.compare_digest(clean_api_key, clean_token):
        return OwnerAuthResult(
            authenticated=True,
            auth_mode="api_key",
            principal_id="owner",
            fingerprint=owner_fingerprint(clean_token),
        )
    return None


def _match_local_session(
    clean_token: str,
    *,
    clean_api_key: str,
    is_localhost: bool,
    local_token_verifier: Optional[Callable[[str], bool]],
) -> Optional[OwnerAuthResult]:
    if not clean_api_key and is_localhost:
        verifier = local_token_verifier or LocalAdminTokenManager.verify_token
        if verifier(clean_token):
            return OwnerAuthResult(
                authenticated=True,
                auth_mode="local_session",
                principal_id="owner",
                fingerprint=owner_fingerprint(clean_token),
            )
    return None


def verify_owner_credential(
    candidate_token: Optional[str],
    *,
    is_localhost: bool,
    configured_api_key: Optional[str],
    local_token_verifier: Optional[Callable[[str], bool]] = None,
    device_verifier: Optional[Callable[[str], Optional[str]]] = None,
) -> OwnerAuthResult:
    """Fail-closed binary owner auth: API key, mkd_* device token, or local boot token."""
    clean_token = (candidate_token or "").strip()
    clean_api_key = (configured_api_key or "").strip()
    if not clean_token:
        return OwnerAuthResult(authenticated=False, auth_mode="none")

    api_res = _match_api_key(clean_token, clean_api_key)
    if api_res is not None:
        return api_res

    if device_verifier is not None and clean_token.startswith("mkd_"):
        dev_id = device_verifier(clean_token)
        if dev_id:
            return OwnerAuthResult(
                authenticated=True,
                auth_mode="device_token",
                principal_id="owner",
                device_id=dev_id,
                fingerprint=owner_fingerprint(clean_token),
            )

    local_res = _match_local_session(
        clean_token,
        clean_api_key=clean_api_key,
        is_localhost=is_localhost,
        local_token_verifier=local_token_verifier,
    )
    if local_res is not None:
        return local_res

    return OwnerAuthResult(authenticated=False, auth_mode="none")


async def verify_owner_credential_async(
    candidate_token: Optional[str],
    *,
    is_localhost: bool,
    configured_api_key: Optional[str],
    local_token_verifier: Optional[Callable[[str], bool]] = None,
    async_device_verifier: Optional[Callable[[str], Awaitable[Optional[str]]]] = None,
) -> OwnerAuthResult:
    """Async variant of binary owner auth supporting DB-backed `mkd_*` device verification."""
    clean_token = (candidate_token or "").strip()
    clean_api_key = (configured_api_key or "").strip()
    if not clean_token:
        return OwnerAuthResult(authenticated=False, auth_mode="none")

    api_res = _match_api_key(clean_token, clean_api_key)
    if api_res is not None:
        return api_res

    if async_device_verifier is not None and clean_token.startswith("mkd_"):
        dev_id = await async_device_verifier(clean_token)
        if dev_id:
            return OwnerAuthResult(
                authenticated=True,
                auth_mode="device_token",
                principal_id="owner",
                device_id=dev_id,
                fingerprint=owner_fingerprint(clean_token),
            )

    local_res = _match_local_session(
        clean_token,
        clean_api_key=clean_api_key,
        is_localhost=is_localhost,
        local_token_verifier=local_token_verifier,
    )
    if local_res is not None:
        return local_res

    return OwnerAuthResult(authenticated=False, auth_mode="none")


DEFAULT_TICKET_TTL_SECONDS = 60.0


@dataclass(frozen=True)
class TicketPayload:
    user_id: str
    created_at: float
    expires_at: float
    device_id: Optional[str] = None
    fingerprint: str = ""


WsTicketPayload = TicketPayload


class WsTicketManager:
    """Single-use, short-lived WebSocket ticket store bound to authenticated owner identity."""

    MAX_TICKETS = 1000
    DEFAULT_TTL_SECONDS = DEFAULT_TICKET_TTL_SECONDS

    def __init__(
        self,
        default_ttl: float = DEFAULT_TICKET_TTL_SECONDS,
        max_tickets: int = MAX_TICKETS,
    ) -> None:
        self.default_ttl = float(default_ttl)
        self.max_tickets = max(1, int(max_tickets))
        self._lock = threading.Lock()
        self._tickets: OrderedDict[str, TicketPayload] = OrderedDict()

    def _evict_expired(self, now: float) -> None:
        expired = [k for k, v in self._tickets.items() if now > v.expires_at]
        for k in expired:
            self._tickets.pop(k, None)

    def create_ticket(
        self,
        user_id: str = "owner",
        ttl_seconds: Optional[float] = None,
        device_id: Optional[str] = None,
        fingerprint: str = "",
    ) -> str:
        """Issue a single-use cryptographic ticket bound to owner/device identity."""
        ttl = float(ttl_seconds) if ttl_seconds is not None else self.default_ttl
        ttl = max(0.01, min(ttl, 300.0))
        resolved_uid = (user_id or "owner").strip() or "owner"
        ticket = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._evict_expired(now)
            while len(self._tickets) >= self.max_tickets:
                self._tickets.popitem(last=False)
            self._tickets[ticket] = TicketPayload(
                user_id=resolved_uid,
                created_at=now,
                expires_at=now + ttl,
                device_id=device_id,
                fingerprint=fingerprint,
            )
        return ticket

    def validate_and_consume(self, ticket_id: str) -> Optional[TicketPayload]:
        """Validate and atomically consume a ticket (single-use invariant)."""
        clean = (ticket_id or "").strip()
        if not clean:
            return None
        now = time.monotonic()
        with self._lock:
            self._evict_expired(now)
            payload = self._tickets.pop(clean, None)
            if payload is None or now > payload.expires_at:
                return None
            return payload

    def active_ticket_count(self) -> int:
        now = time.monotonic()
        with self._lock:
            self._evict_expired(now)
            return len(self._tickets)

    def issue_ticket(
        self,
        user_id: Optional[str] = None,
        ttl_seconds: int = 60,
        *,
        device_id: Optional[str] = None,
        fingerprint: str = "",
    ) -> tuple[str, int, str]:
        resolved_uid = (user_id or "owner").strip() or "owner"
        ttl = max(5, min(int(ttl_seconds), 60))
        ticket = self.create_ticket(
            user_id=resolved_uid,
            ttl_seconds=float(ttl),
            device_id=device_id,
            fingerprint=fingerprint,
        )
        return ticket, ttl, resolved_uid

    def consume_ticket(self, ticket: str) -> Optional[str]:
        payload = self.validate_and_consume(ticket)
        if payload is None:
            return None
        return payload.user_id

    def clear(self) -> None:
        with self._lock:
            self._tickets.clear()


_ws_ticket_manager = WsTicketManager()


def get_ws_ticket_manager() -> WsTicketManager:
    return _ws_ticket_manager


__all__ = [
    "DEFAULT_TICKET_TTL_SECONDS",
    "LOCAL_SESSION_COOKIE_NAME",
    "LocalAdminTokenManager",
    "NATIVE_TRUSTED_ORIGINS",
    "OwnerAuthResult",
    "TRUSTED_LOOPBACK_HOSTS",
    "TicketPayload",
    "WsTicketManager",
    "WsTicketPayload",
    "get_ws_ticket_manager",
    "is_localhost_url",
    "is_trusted_native_origin",
    "owner_fingerprint",
    "resolve_client_locality",
    "verify_owner_credential",
    "verify_owner_credential_async",
]
