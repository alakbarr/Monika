"""
Canonical internal endpoint resolution for Monika CLI, TUI, and desktop helpers.

Kept lightweight (stdlib only) so CLI `--help` startup stays within latency budget
and free of heavy configuration/schema imports.
"""

from __future__ import annotations

import os

DEFAULT_DASHBOARD_PORT = 8000


def resolve_dashboard_api_url() -> str:
    """Resolve dashboard HTTP base URL from env vars with DASHBOARD_PORT fallback."""
    explicit = (
        os.environ.get("MONIKA_API_URL") or os.environ.get("TRADEAGENT_API_URL") or os.environ.get("DASHBOARD_URL")
    )
    if explicit:
        return explicit.strip().rstrip("/")
    raw_port = (os.environ.get("DASHBOARD_PORT") or "").strip()
    try:
        port = int(raw_port) if raw_port else DEFAULT_DASHBOARD_PORT
        if not (1 <= port <= 65535):
            port = DEFAULT_DASHBOARD_PORT
    except ValueError:
        port = DEFAULT_DASHBOARD_PORT
    return f"http://127.0.0.1:{port}"


__all__ = ["DEFAULT_DASHBOARD_PORT", "resolve_dashboard_api_url"]
