# ==============================================================================
# File: logging_observability/dashboard/rbac.py
# ==============================================================================

"""
Role-Based Access Control (RBAC) middleware and utilities for Dashboard API.

Roles:
  - VIEWER:   GET endpoints only (read all data, zero write/action access).
  - OPERATOR: + POST trigger-cycle, approve-trade, close-position, agent chat.
  - ADMIN:    + config editor, risk override, kill switch, full control.

Configuration via environment variables:
  DASHBOARD_API_KEYS=admin:sk-admin-xxx,operator:sk-ops-yyy,viewer:sk-view-zzz

  Backward-compatibility:
  If only DASHBOARD_API_KEY is set (singular), it maps to Role.ADMIN.
"""

import inspect
import logging
from collections.abc import Awaitable
from functools import wraps
from typing import Any, Callable, Dict, Optional

from fastapi import HTTPException, Request

from monika.core.security.http_auth import (
    ROLE_HIERARCHY,
    Role,
    resolve_role,
)

logger = logging.getLogger("TradingAgent.DashboardRBAC")

# Standard endpoint mappings for role requirements
ENDPOINT_ROLES: Dict[str, Role] = {
    "GET": Role.VIEWER,
    "POST:/api/v1/actions/trigger-cycle": Role.OPERATOR,
    "POST:/api/v1/actions/approve-trade": Role.OPERATOR,
    "POST:/api/v1/actions/close-position": Role.OPERATOR,
    "POST:/api/v1/actions/override-risk": Role.ADMIN,
    "PUT:/api/v1/config/settings": Role.ADMIN,
    "POST:/api/v1/config/strategy-profile": Role.ADMIN,
    "POST:/api/v1/config/strategy-toggle": Role.ADMIN,
    "POST:/api/v1/kill": Role.ADMIN,
    "POST:/api/v1/actions/emergency-kill": Role.ADMIN,
    "POST:/api/v1/actions/pause": Role.ADMIN,
    "POST:/api/v1/actions/resume": Role.ADMIN,
    "POST:/api/v1/actions/unsuspend": Role.ADMIN,
    "POST:/api/v1/actions/shutdown": Role.ADMIN,
    # Legacy aliases preserved for backward compatibility
    "POST:/api/actions/trigger-cycle": Role.OPERATOR,
    "POST:/api/actions/approve-trade": Role.OPERATOR,
    "POST:/api/actions/close-position": Role.OPERATOR,
    "POST:/api/actions/override-risk": Role.ADMIN,
    "PUT:/api/config/settings": Role.ADMIN,
    "POST:/api/actions/kill": Role.ADMIN,
    "POST:/api/actions/emergency-kill": Role.ADMIN,
    "POST:/api/actions/pause": Role.ADMIN,
    "POST:/api/actions/resume": Role.ADMIN,
    "POST:/api/actions/unsuspend": Role.ADMIN,
}


def require_role(minimum: Role, *, allow_safe_mode_override: bool = False):
    """
    Decorator for FastAPI endpoint handlers.
    Rejects the request with HTTP 403 if the caller's role is below the minimum required role.
    When `allow_safe_mode_override=True`, permits Admin emergency kill/pause during Safe Mode.
    """

    def decorator(func: Callable) -> Callable:
        sig = inspect.signature(func)
        has_request_param = "request" in sig.parameters

        @wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            request: Optional[Request] = kwargs.get("request")
            if request is None:
                for arg in args:
                    if isinstance(arg, Request) or hasattr(arg, "state"):
                        request = arg
                        break

            if request is None:
                raise HTTPException(status_code=403, detail="Forbidden: Request context missing for RBAC validation")

            eff_role = getattr(request.state, "role", None)
            role = (
                getattr(request.state, "authenticated_role", None) or eff_role if allow_safe_mode_override else eff_role
            )
            if role is None:
                raise HTTPException(status_code=401, detail="Unauthorized: Role not found or not authenticated")

            if not isinstance(role, Role):
                try:
                    role = Role(role)
                except ValueError:
                    raise HTTPException(status_code=403, detail="Forbidden: Invalid role context")

            if ROLE_HIERARCHY.get(role, -1) < ROLE_HIERARCHY.get(minimum, 0):
                raise HTTPException(
                    status_code=403,
                    detail=f"Forbidden: Action requires '{minimum.value}' role, current role is '{role.value}'",
                )

            call_kwargs = dict(kwargs)
            if not has_request_param and "request" in call_kwargs:
                del call_kwargs["request"]

            return await func(*args, **call_kwargs)

        if not has_request_param:
            new_params = list(sig.parameters.values()) + [
                inspect.Parameter("request", inspect.Parameter.KEYWORD_ONLY, annotation=Request)
            ]
            setattr(wrapper, "__signature__", sig.replace(parameters=new_params))
            delattr(wrapper, "__wrapped__")

        return wrapper

    return decorator


def require_role_dep(minimum: Role) -> Callable[[Request], Awaitable[Role]]:
    """FastAPI router-level dependency enforcing minimum RBAC role."""

    async def _dependency(request: Request) -> Role:
        role = getattr(request.state, "role", None)
        if role is None:
            raise HTTPException(status_code=401, detail="Unauthorized: Role not found or not authenticated")
        if not isinstance(role, Role):
            try:
                role = Role(role)
            except ValueError:
                raise HTTPException(status_code=403, detail="Forbidden: Invalid role context")
        if ROLE_HIERARCHY.get(role, -1) < ROLE_HIERARCHY.get(minimum, 0):
            raise HTTPException(
                status_code=403,
                detail=f"Forbidden: Action requires '{minimum.value}' role, current role is '{role.value}'",
            )
        return role

    return _dependency


__all__ = [
    "ENDPOINT_ROLES",
    "ROLE_HIERARCHY",
    "Role",
    "require_role",
    "require_role_dep",
    "resolve_role",
]
