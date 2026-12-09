# ==============================================================================
# File: interfaces/dashboard/auth.py
# Description: Fail-Closed Binary Single-Owner Dependency for Dashboard Routes
# ==============================================================================

"""Binary single-owner FastAPI route authentication dependency."""

from __future__ import annotations

from fastapi import HTTPException, Request


def require_owner_dep(request: Request) -> None:
    """Reject unauthenticated requests with HTTP 401 (fail-closed)."""
    if getattr(request.state, "authenticated", False) is not True:
        raise HTTPException(status_code=401, detail="Owner authentication required")


__all__ = ["require_owner_dep"]
