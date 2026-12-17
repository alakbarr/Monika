"""
Dashboard API Authentication Middleware & Static Frontend Mount Helpers.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from monika.core.security.device_tokens import (
    get_or_create_node_identity,
    get_pairing_ip_limiter,
    is_device_token,
)
from monika.core.security.http_auth import (
    LOCAL_SESSION_COOKIE_NAME,
    OwnerAuthResult,
    is_trusted_native_origin,
    resolve_client_locality,
    verify_owner_credential_async,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Middleware")


async def _verify_device_token_via_port(token: str) -> Optional[str]:
    try:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.device_pairing_port import DevicePairingStorePort

        store = resolve_port("device_pairing_store", DevicePairingStorePort)
        return await store.verify_device_token(token)
    except Exception as exc:
        logger.debug("[Middleware] Fail-closed device verification unavailable: %s", exc)
        return None


async def _record_device_activity_best_effort(device_id: str, client_host: str) -> None:
    try:
        from monika.application.bootstrap import resolve_port
        from monika.domain.ports.device_pairing_port import DevicePairingStorePort

        store = resolve_port("device_pairing_store", DevicePairingStorePort)
        await store.touch_device_seen(device_id=device_id, client_ip=client_host)
    except Exception as exc:
        logger.debug("[Middleware] touch_device_seen skipped: %s", exc)


def _apply_owner_auth_state(request: Request, auth_res: OwnerAuthResult, *, is_localhost: bool) -> None:
    request.state.authenticated = auth_res.authenticated
    request.state.auth_mode = auth_res.auth_mode
    request.state.principal_id = auth_res.principal_id
    request.state.device_id = auth_res.device_id
    request.state.auth_fingerprint = auth_res.fingerprint
    request.state.is_localhost = is_localhost


async def verify_api_key_request(request: Request, call_next: Callable[[Request], Any]) -> Any:
    """Enforce IP allowlist, binary single-owner / mkd_* device auth, 409 node guard, and CSRF."""
    api_key = os.getenv("DASHBOARD_API_KEY", "").strip()
    allowed_ips_raw = os.getenv("DASHBOARD_ALLOWED_IPS", "")
    allowed_ips = [ip.strip() for ip in allowed_ips_raw.split(",") if ip.strip()]

    direct_ip = request.client.host if request.client else "unknown"
    client_host, is_localhost = resolve_client_locality(direct_ip, request.headers)
    path = request.url.path
    norm_path = path.lower()

    is_static_asset = (
        norm_path == "/"
        or norm_path.startswith("/assets/")
        or norm_path == "/favicon.ico"
        or (
            ".." not in norm_path
            and not norm_path.startswith(("/api/", "/ws/", "/v1/", "/webhooks/"))
            and norm_path.endswith((".js", ".css", ".png", ".jpg", ".svg", ".ico", ".woff", ".woff2"))
        )
    )
    is_hmac_webhook = request.method == "POST" and norm_path in (
        "/api/v1/webhooks/tradingview",
        "/webhooks/tradingview",
        "/api/v1/webhooks/ingress",
        "/webhooks/ingress",
    )
    if (
        request.method == "OPTIONS"
        or path in ("/api/ping", "/api/v1/ping", "/ping")
        or (path == "/api/v1/health" and is_localhost)
        or is_static_asset
        or is_hmac_webhook
    ):
        return await call_next(request)

    if request.query_params.get("token") or request.query_params.get("api_key"):
        return JSONResponse(
            status_code=401,
            content={"detail": "Unauthorized: Query parameter authentication (?token= / ?api_key=) is disabled."},
        )

    if allowed_ips and not is_localhost:
        ip_matched = False
        try:
            client_ip_obj = ipaddress.ip_address(client_host)
            for allowed in allowed_ips:
                try:
                    if "/" in allowed:
                        if client_ip_obj in ipaddress.ip_network(allowed, strict=False):
                            ip_matched = True
                            break
                    elif client_host == allowed:
                        ip_matched = True
                        break
                except ValueError as exc:
                    logger.debug("Skipping malformed allowed IP entry %r: %s", allowed, exc)
                    continue
        except Exception:
            ip_matched = client_host in allowed_ips

        if not ip_matched:
            return JSONResponse(
                status_code=403, content={"detail": f"Forbidden: IP address {client_host} is not authorized."}
            )

    if request.method == "POST" and norm_path == "/api/v1/remote/pair/exchange":
        locked, retry_after = get_pairing_ip_limiter().is_locked_out(client_host)
        if locked:
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": str(max(1, int(retry_after)))},
                content={"detail": "Too many invalid pairing attempts. IP temporarily locked out."},
            )
        request.state.is_localhost = is_localhost
        request.state.client_ip = client_host
        return await call_next(request)

    auth_header = request.headers.get("Authorization", "")
    bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
    header_key = (request.headers.get("X-Device-Token") or request.headers.get("X-API-Key") or bearer_key or "").strip()

    if not api_key and not is_localhost and not is_device_token(header_key):
        return JSONResponse(
            status_code=403,
            content={"detail": "Forbidden: DASHBOARD_API_KEY must be configured for remote network access."},
        )

    cookie_key = (
        (request.cookies.get(LOCAL_SESSION_COOKIE_NAME) or "").strip() if (is_localhost and not api_key) else ""
    )

    if not header_key and cookie_key and request.method in ("POST", "PUT", "DELETE", "PATCH"):
        sec_fetch_site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if sec_fetch_site and sec_fetch_site not in ("same-origin", "same-site", "none"):
            return JSONResponse(status_code=403, content={"detail": "Forbidden: Cross-site request blocked."})
        origin = (request.headers.get("Origin") or "").strip()
        if (
            origin
            and not any(origin.startswith(p) for p in ("http://localhost", "http://127.0.0.1"))
            and not is_trusted_native_origin(origin)
        ):
            return JSONResponse(status_code=403, content={"detail": "Forbidden: Untrusted origin."})

    candidate_key = header_key or cookie_key
    auth_res = await verify_owner_credential_async(
        candidate_key,
        is_localhost=is_localhost,
        configured_api_key=api_key or None,
        async_device_verifier=_verify_device_token_via_port,
    )
    _apply_owner_auth_state(request, auth_res, is_localhost=is_localhost)
    request.state.client_ip = client_host

    if header_key and not auth_res.authenticated:
        return JSONResponse(
            status_code=401,
            content={"detail": "Unauthorized: Invalid API key or local owner token"},
        )

    if auth_res.authenticated and auth_res.device_id:
        await _record_device_activity_best_effort(auth_res.device_id, client_host)

    is_auth_status = request.method == "GET" and norm_path == "/api/v1/auth/status"
    is_local_session_bootstrap = request.method == "POST" and norm_path == "/api/v1/auth/local-session"
    if is_auth_status or is_local_session_bootstrap:
        return await call_next(request)

    if not auth_res.authenticated:
        return JSONResponse(
            status_code=401,
            content={"detail": "Unauthorized: Owner authentication required"},
        )

    if (
        request.method in ("POST", "PUT", "DELETE", "PATCH")
        and norm_path.startswith("/api/v1/")
        and not norm_path.startswith("/api/v1/auth/")
    ):
        target_node_id = (request.headers.get("X-Monika-Target-Node-Id") or "").strip()
        if target_node_id:
            active_node = get_or_create_node_identity()
            if target_node_id != active_node.node_id:
                return JSONResponse(
                    status_code=409,
                    content={
                        "detail": (
                            f"Target node mismatch: request targeted '{target_node_id}', "
                            f"active node is '{active_node.node_id}'."
                        )
                    },
                )

    return await call_next(request)


def resolve_frontend_dist(base_file: Path) -> Path:
    """Resolve frontend dist path favoring root monorepo frontend/dist."""
    curr = base_file.resolve()
    repo_root = next(
        (p for p in curr.parents if (p / "pyproject.toml").exists()),
        curr.parents[4] if len(curr.parents) > 4 else curr.parent,
    )
    candidates = [repo_root / "frontend" / "dist", curr.parent / "frontend" / "dist"]
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[0]


def mount_frontend_spa(app: FastAPI, frontend_dist: Path) -> None:
    """Mount static React build with strict SPA path-traversal containment."""
    from fastapi.staticfiles import StaticFiles

    if not frontend_dist.exists():
        logger.info(
            "Frontend dist not found — run `npm run build` in frontend/ to build. API still available at /api/*"
        )
        return

    app.mount("/assets", StaticFiles(directory=str(frontend_dist / "assets")), name="assets")
    dist_resolved = frontend_dist.resolve()

    @app.get("/", include_in_schema=False)
    async def serve_index():
        return FileResponse(str(frontend_dist / "index.html"))

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404)

        def _resolve_spa_file() -> tuple[str, bool]:
            candidate = (frontend_dist / full_path).resolve()
            if candidate.is_file() and candidate.is_relative_to(dist_resolved):
                return str(candidate), True
            return str(frontend_dist / "index.html"), False

        target_file, _ = await asyncio.to_thread(_resolve_spa_file)
        return FileResponse(target_file)

    logger.info(f"React frontend served from {frontend_dist}")
