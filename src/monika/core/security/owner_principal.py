# ==============================================================================
# File: core/security/owner_principal.py
# ==============================================================================

"""
Unified Omnichannel Owner Principal Identity Resolution.

Maps authenticated single-owner identities across Web Dashboard (`dash_admin`,
`dash_session_*`), Telegram Admin DM/Topics (`dm:<admin_id>:1`, `<topic>:<admin_id>:1`),
and CLI (`cli*`) onto a unified `owner_principal_id` (default `"owner"`, configurable
via `security.owner_principal_id` or `MONIKA_OWNER_PRINCIPAL_ID`) so curated memory
written on one interface is seamlessly visible on all other owner interfaces.

Non-admin callers and distinct explicit user IDs remain strictly isolated so
operator/multi-user boundaries never leak private preferences across users.
"""

from __future__ import annotations

import os
import re
from typing import Any, Mapping, Optional

DEFAULT_OWNER_PRINCIPAL_ID = "owner"


def _sanitize_principal_id(raw: Optional[str]) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_.:@-]", "", str(raw or "").strip())
    return cleaned[:64]


def get_configured_owner_principal_id(settings: Optional[Mapping[str, Any]] = None) -> str:
    """Resolve the canonical configured `owner_principal_id` from settings or environment."""
    sec_cfg = settings.get("security") if isinstance(settings, Mapping) else None
    cfg_val = sec_cfg.get("owner_principal_id") if isinstance(sec_cfg, Mapping) else None
    env_val = os.getenv("MONIKA_OWNER_PRINCIPAL_ID")
    resolved = _sanitize_principal_id(cfg_val or env_val)
    return resolved or DEFAULT_OWNER_PRINCIPAL_ID


def resolve_owner_principal_id(
    raw_user_id: Any,
    *,
    settings: Optional[Mapping[str, Any]] = None,
    is_admin: bool = False,
    interface: Optional[str] = None,
    explicit_principal: Optional[str] = None,
) -> str:
    """
    Resolve canonical memory/ownership principal ID without breaking non-owner isolation.

    Returns:
      - `explicit_principal` sanitized when explicitly provided.
      - Configured `owner_principal_id` when caller is an authenticated channel owner
        (Web admin session, CLI admin, or Telegram admin matching `TELEGRAM_ADMIN_CHAT_ID`
        / admin DM or topic scope).
      - Sanitized `str(raw_user_id)` otherwise, keeping distinct callers isolated.
    """
    if explicit_principal:
        clean_explicit = _sanitize_principal_id(explicit_principal)
        if clean_explicit:
            return clean_explicit

    owner_id = get_configured_owner_principal_id(settings)
    raw_str = str(raw_user_id or "").strip()
    iface = str(interface or "").strip().lower()

    if not raw_str:
        return owner_id if is_admin else ""

    if raw_str == owner_id:
        return owner_id

    admin_tg_raw = os.getenv("TELEGRAM_ADMIN_CHAT_ID", "").strip()
    if admin_tg_raw and (
        raw_str == admin_tg_raw or raw_str.startswith(f"dm:{admin_tg_raw}:") or f":{admin_tg_raw}:1" in raw_str
    ):
        return owner_id

    if is_admin:
        if iface in ("cli", "interactive", "web", "dashboard", "websocket", "telegram") and (
            raw_str.startswith(("dash_", "cli", "dm:", "tg_topic_", "topic:", "session_"))
            or raw_str in ("admin", "local_admin", "owner", "api_client")
        ):
            return owner_id

    return _sanitize_principal_id(raw_str) or raw_str


__all__ = [
    "DEFAULT_OWNER_PRINCIPAL_ID",
    "get_configured_owner_principal_id",
    "resolve_owner_principal_id",
]
