# ==============================================================================
# File: domain/ports/monika_api_port.py
# ==============================================================================

"""Pure Domain Port for unified in-process Dashboard FastAPI gateway access."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class ApiInvocationResult:
    """Typed response envelope from in-process ASGI execution."""

    status_code: int
    ok: bool
    headers: dict[str, str] = field(default_factory=dict)
    body: Any = None
    error: Optional[str] = None


@runtime_checkable
class MonikaApiGatewayPort(Protocol):
    """Domain gateway port bridging `application` tools to the FastAPI ASGI app."""

    def get_openapi_spec(self) -> dict[str, Any]:
        """Return live in-process OpenAPI 3.1 schema dict from the FastAPI app."""
        ...

    async def invoke(
        self,
        *,
        method: str,
        path: str,
        query: Optional[Mapping[str, Any]] = None,
        body: Any = None,
        headers: Optional[Mapping[str, str]] = None,
    ) -> ApiInvocationResult:
        """Execute an ASGI HTTP request against the live FastAPI app."""
        ...


__all__ = [
    "ApiInvocationResult",
    "MonikaApiGatewayPort",
]
