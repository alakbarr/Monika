# ==============================================================================
# File: interfaces/dashboard/api_gateway_adapter.py
# ==============================================================================

"""In-process FastAPI ASGI Adapter backing MonikaApiGatewayPort."""

from __future__ import annotations

from typing import Any, Mapping, Optional

import httpx

from monika.core.serialization import fast_json
from monika.domain.ports.monika_api_port import ApiInvocationResult, MonikaApiGatewayPort


class InterfacesMonikaApiGatewayAdapter(MonikaApiGatewayPort):
    """Bridges `monika_api` domain calls directly to the unified FastAPI ASGI app."""

    def __init__(self, app: Any = None) -> None:
        self._explicit_app = app

    def _resolve_app(self) -> Any:
        if self._explicit_app is not None:
            return self._explicit_app
        from monika.interfaces.dashboard.api import app as dashboard_app

        return dashboard_app

    def get_openapi_spec(self) -> dict[str, Any]:
        app = self._resolve_app()
        spec = app.openapi()
        return dict(spec) if isinstance(spec, dict) else {}

    async def invoke(
        self,
        *,
        method: str,
        path: str,
        query: Optional[Mapping[str, Any]] = None,
        body: Any = None,
        headers: Optional[Mapping[str, str]] = None,
    ) -> ApiInvocationResult:
        app = self._resolve_app()
        req_headers = {str(k): str(v) for k, v in (headers or {}).items()}
        req_params = {str(k): str(v) for k, v in (query or {}).items()}
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
                req_kwargs: dict[str, Any] = {
                    "headers": req_headers,
                    "params": req_params or None,
                }
                if body is not None:
                    req_kwargs["content"] = fast_json.dumps_bytes(body)
                    req_kwargs["headers"].setdefault("Content-Type", "application/json")
                resp = await client.request(method.upper(), path, **req_kwargs)
            resp_headers = {k: v for k, v in resp.headers.items()}
            try:
                parsed_body = resp.json()
            except Exception:
                parsed_body = resp.text[:4000]
            return ApiInvocationResult(
                status_code=resp.status_code,
                ok=200 <= resp.status_code < 400,
                headers=resp_headers,
                body=parsed_body,
            )
        except Exception as exc:
            return ApiInvocationResult(
                status_code=500,
                ok=False,
                headers={},
                body=None,
                error=str(exc),
            )


__all__ = ["InterfacesMonikaApiGatewayAdapter"]
