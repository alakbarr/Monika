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
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Mapping, Optional
from urllib.parse import urlparse

from monika.core import paths as core_paths

logger = logging.getLogger("Monika.Core.Security.HttpAuth")

TRUSTED_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
LOCAL_SESSION_COOKIE_NAME = "monika_local_session"


class Role(str, Enum):
    VIEWER = "viewer"
    OPERATOR = "operator"
    ADMIN = "admin"


ROLE_HIERARCHY: dict[Role, int] = {
    Role.VIEWER: 0,
    Role.OPERATOR: 1,
    Role.ADMIN: 2,
}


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
    except OSError:
        logging.getLogger("monika.suppressed").debug("suppressed")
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
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")


class LocalAdminTokenManager:
    """Per-boot ephemeral localhost admin token stored in ``data/runtime_admin_token``.

    Only valid on genuine direct localhost connections when neither ``DASHBOARD_API_KEY``
    nor ``DASHBOARD_API_KEYS`` is configured. Never accepted over remote/forwarded hops.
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
                    except OSError:
                        logging.getLogger("monika.suppressed").debug("suppressed")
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


def resolve_role(api_key: str, is_localhost: bool = False) -> Role:
    """Resolve client API key to a Role.

    Priority:
    1. ``DASHBOARD_API_KEYS`` (``role:key`` comma-separated)
    2. ``DASHBOARD_API_KEY`` (legacy single key mapped to ``Role.ADMIN``)
    3. Unconfigured localhost per-boot ``LocalAdminTokenManager`` token -> ``Role.ADMIN``
    4. Unconfigured localhost opt-in ``MONIKA_ALLOW_LOCALHOST_VIEWER=true`` (empty key) -> ``Role.VIEWER``
    """
    clean_key = (api_key or "").strip()
    multi_keys = os.getenv("DASHBOARD_API_KEYS", "").strip()
    single_key = os.getenv("DASHBOARD_API_KEY", "").strip()

    if multi_keys and clean_key:
        for entry in multi_keys.split(","):
            entry = entry.strip()
            if not entry or ":" not in entry:
                continue
            role_part, key_part = entry.split(":", 1)
            role_part = role_part.strip().lower()
            key_part = key_part.strip()
            if key_part and secrets.compare_digest(key_part, clean_key):
                try:
                    return Role(role_part)
                except ValueError:
                    logger.warning("Unknown role '%s' in DASHBOARD_API_KEYS, defaulting to VIEWER", role_part)
                    return Role.VIEWER

    if single_key and clean_key:
        if secrets.compare_digest(single_key, clean_key):
            return Role.ADMIN

    if not multi_keys and not single_key and is_localhost:
        if clean_key and LocalAdminTokenManager.verify_token(clean_key):
            return Role.ADMIN
        if not clean_key and os.getenv("MONIKA_ALLOW_LOCALHOST_VIEWER", "false").lower() == "true":
            return Role.VIEWER

    raise PermissionError("Invalid or missing API key")


DEFAULT_TICKET_TTL_SECONDS = 30.0


@dataclass(frozen=True)
class TicketPayload:
    role: str
    user_id: str
    created_at: float
    expires_at: float
    fingerprint: str = ""


WsTicketPayload = TicketPayload


class WsTicketManager:
    """Single-use, short-lived WebSocket ticket store bound to (user_id, role)."""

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
        user_id: str = "operator",
        role: str = "viewer",
        ttl_seconds: Optional[float] = None,
        fingerprint: str = "",
    ) -> str:
        """Issue a single-use cryptographic ticket bound to user_id and role."""
        ttl = float(ttl_seconds) if ttl_seconds is not None else self.default_ttl
        ttl = max(0.01, min(ttl, 300.0))
        resolved_uid = (user_id or f"dash_{role}").strip() or f"dash_{role}"
        ticket = secrets.token_urlsafe(32)
        now = time.monotonic()
        with self._lock:
            self._evict_expired(now)
            while len(self._tickets) >= self.max_tickets:
                self._tickets.popitem(last=False)
            self._tickets[ticket] = TicketPayload(
                role=role,
                user_id=resolved_uid,
                created_at=now,
                expires_at=now + ttl,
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
        role: Role,
        user_id: Optional[str] = None,
        ttl_seconds: int = 30,
    ) -> tuple[str, int, str]:
        resolved_uid = (user_id or f"dash_{role.value}").strip() or f"dash_{role.value}"
        ttl = max(5, min(int(ttl_seconds), 60))
        ticket = self.create_ticket(user_id=resolved_uid, role=role.value, ttl_seconds=float(ttl))
        return ticket, ttl, resolved_uid

    def consume_ticket(self, ticket: str) -> Optional[tuple[Role, str]]:
        payload = self.validate_and_consume(ticket)
        if payload is None:
            return None
        try:
            role = Role(payload.role)
        except ValueError:
            role = Role.VIEWER
        return role, payload.user_id

    def clear(self) -> None:
        with self._lock:
            self._tickets.clear()


_ws_ticket_manager = WsTicketManager()


def get_ws_ticket_manager() -> WsTicketManager:
    return _ws_ticket_manager


class SafeModeManager:
    """Server-side downgrade-only RBAC session cap keyed by principal key fingerprint."""

    _lock = threading.RLock()
    _caps: dict[str, Role] = {}

    @staticmethod
    def principal_fingerprint(candidate_key: str) -> str:
        raw = (candidate_key or "").strip() or "__anon_local__"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]

    @classmethod
    def set_cap_by_fingerprint(cls, fingerprint: str, target_role: Role, *, authenticated_role: Role) -> Role:
        if target_role not in (Role.VIEWER, Role.OPERATOR):
            raise ValueError("Safe mode only supports downgrading to 'viewer' or 'operator'.")
        if ROLE_HIERARCHY.get(target_role, -1) > ROLE_HIERARCHY.get(authenticated_role, -1):
            raise PermissionError(
                f"Cannot switch to '{target_role.value}' above authenticated role '{authenticated_role.value}'."
            )
        with cls._lock:
            cls._caps[fingerprint] = target_role
        return target_role

    @classmethod
    def clear_cap_by_fingerprint(cls, fingerprint: str) -> bool:
        with cls._lock:
            return cls._caps.pop(fingerprint, None) is not None

    @classmethod
    def resolve_effective_role(cls, authenticated_role: Role, fingerprint: str) -> Role:
        with cls._lock:
            cap = cls._caps.get(fingerprint)
        if cap is None:
            return authenticated_role
        if ROLE_HIERARCHY.get(cap, 0) < ROLE_HIERARCHY.get(authenticated_role, 0):
            return cap
        return authenticated_role

    @classmethod
    def clear_for_tests(cls) -> None:
        with cls._lock:
            cls._caps.clear()


__all__ = [
    "DEFAULT_TICKET_TTL_SECONDS",
    "LOCAL_SESSION_COOKIE_NAME",
    "LocalAdminTokenManager",
    "ROLE_HIERARCHY",
    "Role",
    "SafeModeManager",
    "TRUSTED_LOOPBACK_HOSTS",
    "TicketPayload",
    "WsTicketManager",
    "WsTicketPayload",
    "get_ws_ticket_manager",
    "is_localhost_url",
    "resolve_client_locality",
    "resolve_role",
]
