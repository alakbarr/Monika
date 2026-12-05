# ==============================================================================
# File: analysis/tools/domain/monika_api_tool.py
# ==============================================================================

"""
Safe Exhaustive 3-Class FastAPI Gateway Tool (`monika_api`).

Exposes in-process OpenAPI discovery (`action='discover'`) and strict default-deny
ASGI endpoint invocation (`action='call'`) with NFKC + double-encoding rejection,
segment-aware HARD_DENIED isolation, Admin + HITL gating on allowed mutations,
and mandatory secret redaction on responses.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.container import get_container
from monika.core.security.api_route_policy import (
    API_CLASS_MUTATE_HITL,
    API_CLASS_READ_SAFE,
    canonicalize_api_request_path,
    classify_api_route,
    validate_api_mutation_body,
)
from monika.core.security.log_redactor import _redact_arg, redact_sensitive_text
from monika.core.security.tool_classification import ToolCapability
from monika.domain.ports.monika_api_port import MonikaApiGatewayPort

logger = logging.getLogger("TradingAgent.Tools.MonikaApi")


class MonikaApiInput(BaseModel):
    """Input schema for unified Monika REST API discovery and execution."""

    action: Literal["discover", "call"] = Field(
        "call",
        description="Operation mode: 'discover' to list permitted endpoints from live OpenAPI, or 'call' to invoke a route.",
    )
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = Field(
        "GET",
        description="HTTP method (for action='call'). Only READ_SAFE GET and HITL+Admin MUTATE_HITL_ALLOW routes are permitted.",
    )
    path: str = Field(
        "",
        description="Target API path (e.g. '/api/v1/health' or '/api/v1/trades/history').",
    )
    query: Optional[Dict[str, Any]] = Field(None, description="Optional query string parameters.")
    body: Any = Field(None, description="Optional JSON request payload for mutating methods.")
    headers: Optional[Dict[str, str]] = Field(None, description="Optional HTTP request headers.")
    search: Optional[str] = Field(
        None,
        description="Optional substring filter when action='discover' (e.g. 'risk', 'config', 'traces').",
    )
    include_mutating: bool = Field(
        False,
        description="When action='discover', include MUTATE_HITL_ALLOW endpoints (never exposes HARD_DENIED endpoints).",
    )


def _caller_is_admin(context: Optional[Any]) -> bool:
    if context is None:
        return True
    return getattr(context, "is_admin", True) is not False


def _discover_routes(
    port: MonikaApiGatewayPort,
    *,
    search: Optional[str],
    include_mutating: bool,
    is_admin: bool,
) -> Dict[str, Any]:
    spec = port.get_openapi_spec()
    paths_map = spec.get("paths") if isinstance(spec, dict) else None
    if not isinstance(paths_map, dict):
        return {"status": "ERROR", "error": "OpenAPI paths unavailable from FastAPI app.", "endpoints": []}

    q = (search or "").strip().lower()
    allowed_endpoints: List[Dict[str, Any]] = []
    denied_count = 0

    for api_path, ops in sorted(paths_map.items()):
        if not isinstance(ops, dict):
            continue
        for raw_method, op in sorted(ops.items()):
            method_up = str(raw_method).upper()
            if method_up not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                continue
            decision = classify_api_route(method_up, str(api_path))
            if decision.policy_class not in (API_CLASS_READ_SAFE, API_CLASS_MUTATE_HITL):
                denied_count += 1
                continue
            if decision.policy_class == API_CLASS_MUTATE_HITL and not (include_mutating and is_admin):
                continue
            summary = str(op.get("summary") or "") if isinstance(op, dict) else ""
            if q and q not in str(api_path).lower() and q not in summary.lower() and q not in method_up.lower():
                continue
            allowed_endpoints.append(
                {
                    "method": method_up,
                    "path": str(api_path),
                    "policy_class": decision.policy_class,
                    "requires_hitl": decision.requires_hitl,
                    "summary": summary[:160],
                }
            )

    return {
        "status": "SUCCESS",
        "action": "discover",
        "count": len(allowed_endpoints),
        "hard_denied_filtered": denied_count,
        "endpoints": allowed_endpoints[:100],
    }


async def invoke_monika_api(
    params: MonikaApiInput,
    context: Optional[Any] = None,
    port_override: Optional[MonikaApiGatewayPort] = None,
) -> Dict[str, Any]:
    """Execute Monika API discovery or fail-closed 3-class gateway call."""
    raw_port = port_override if port_override is not None else get_container().get_port("monika_api_gateway_port")
    port: Optional[MonikaApiGatewayPort] = raw_port if isinstance(raw_port, MonikaApiGatewayPort) else None
    if port is None:
        return {
            "status": "ERROR",
            "error": "MonikaApiGatewayPort is not registered. Start or initialize FastAPI runtime wiring first.",
        }

    is_admin = _caller_is_admin(context)
    if params.action == "discover":
        return _discover_routes(
            port,
            search=params.search,
            include_mutating=params.include_mutating,
            is_admin=is_admin,
        )

    ok_path, canonical_path, path_err = canonicalize_api_request_path(
        params.path,
        headers=params.headers,
        query=params.query,
    )
    if not ok_path:
        return {"status": "DENIED", "reason_code": "invalid_or_obfuscated_path", "error": path_err}

    decision = classify_api_route(params.method, canonical_path)
    if not decision.allowed:
        return {
            "status": "DENIED",
            "reason_code": decision.policy_class.lower(),
            "policy_class": decision.policy_class,
            "path": canonical_path,
            "method": params.method,
            "error": decision.reason,
        }

    if decision.requires_admin and not is_admin:
        return {
            "status": "DENIED",
            "reason_code": "rbac_admin_required",
            "policy_class": decision.policy_class,
            "error": f"Endpoint '{params.method} {canonical_path}' requires Admin role.",
        }

    if decision.policy_class == API_CLASS_MUTATE_HITL:
        body_err = validate_api_mutation_body(canonical_path, params.body)
        if body_err:
            return {
                "status": "DENIED",
                "reason_code": "safety_body_guard",
                "policy_class": decision.policy_class,
                "error": body_err,
            }

    inv = await port.invoke(
        method=params.method,
        path=canonical_path,
        query=params.query,
        body=params.body,
        headers=params.headers,
    )
    redacted_body = _redact_arg(inv.body) if inv.body is not None else None
    result: Dict[str, Any] = {
        "status": "SUCCESS" if inv.ok else "ERROR",
        "http_status": inv.status_code,
        "policy_class": decision.policy_class,
        "method": params.method,
        "path": canonical_path,
        "data": redacted_body,
    }
    if inv.error:
        result["error"] = redact_sensitive_text(inv.error)
    return result


@unified_tool_registry.register(
    name="monika_api",
    category="GENERAL",
    input_model=MonikaApiInput,
    capability=ToolCapability.READ,
    parallel_safe=True,
)
async def handle_monika_api(
    params: MonikaApiInput,
    context: Optional[Any] = None,
) -> str:
    """Inspect live OpenAPI endpoints or execute policy-approved REST calls against Monika's API."""
    res = await invoke_monika_api(params, context=context)
    return json.dumps(res, ensure_ascii=False, indent=2, default=str)


__all__ = ["MonikaApiInput", "handle_monika_api", "invoke_monika_api"]
