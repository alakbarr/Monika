"""
Dashboard API Authentication Middleware & Static Frontend Mount Helpers.
"""

from __future__ import annotations

import ipaddress
import logging
import os
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from monika.core.security.http_auth import LOCAL_SESSION_COOKIE_NAME, SafeModeManager, resolve_client_locality
from monika.interfaces.dashboard.rbac import Role, resolve_role

logger = logging.getLogger("TradingAgent.DashboardAPI.Middleware")


def _apply_safe_mode_state(request: Request, auth_role: Role, raw_key: str, *, is_localhost: bool) -> None:
    fp = SafeModeManager.principal_fingerprint(raw_key)
    eff_role = SafeModeManager.resolve_effective_role(auth_role, fp)
    request.state.authenticated_role = auth_role
    request.state.role = eff_role
    request.state.auth_fingerprint = fp
    request.state.safe_mode = eff_role != auth_role
    request.state.is_localhost = is_localhost


async def verify_api_key_request(request: Request, call_next: Callable[[Request], Any]) -> Any:
    """Enforce IP allowlist, API key / Bearer / local cookie auth, and CSRF guards."""
    api_key = os.getenv("DASHBOARD_API_KEY", "").strip()
    multi_keys = os.getenv("DASHBOARD_API_KEYS", "").strip()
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
                except Exception:
                    continue
        except Exception:
            ip_matched = client_host in allowed_ips

        if not ip_matched:
            return JSONResponse(
                status_code=403, content={"detail": f"Forbidden: IP address {client_host} is not authorized."}
            )

    auth_header = request.headers.get("Authorization", "")
    bearer_key = auth_header.replace("Bearer ", "").strip() if auth_header.startswith("Bearer ") else ""
    header_key = (request.headers.get("X-API-Key") or bearer_key or "").strip()

    if not api_key and not multi_keys:
        if not is_localhost:
            return JSONResponse(
                status_code=403,
                content={"detail": "Forbidden: DASHBOARD_API_KEY must be configured for remote network access."},
            )
        cookie_key = (request.cookies.get(LOCAL_SESSION_COOKIE_NAME) or "").strip()
        candidate_key = header_key or cookie_key
        if candidate_key:
            if not header_key and cookie_key and request.method in ("POST", "PUT", "DELETE", "PATCH"):
                sec_fetch_site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
                if sec_fetch_site and sec_fetch_site not in ("same-origin", "same-site", "none"):
                    return JSONResponse(status_code=403, content={"detail": "Forbidden: Cross-site request blocked."})
                origin = (request.headers.get("Origin") or "").strip()
                if origin and not any(origin.startswith(p) for p in ("http://localhost", "http://127.0.0.1")):
                    return JSONResponse(status_code=403, content={"detail": "Forbidden: Untrusted origin."})
            try:
                auth_role = resolve_role(candidate_key, is_localhost=True)
                _apply_safe_mode_state(request, auth_role, candidate_key, is_localhost=True)
                return await call_next(request)
            except PermissionError:
                if header_key:
                    return JSONResponse(status_code=401, content={"detail": "Unauthorized: Invalid local admin token"})
        _apply_safe_mode_state(request, Role.VIEWER, "", is_localhost=True)
        return await call_next(request)

    try:
        auth_role = resolve_role(header_key, is_localhost=is_localhost)
        _apply_safe_mode_state(request, auth_role, header_key, is_localhost=is_localhost)
    except PermissionError:
        return JSONResponse(status_code=401, content={"detail": "Unauthorized: Invalid or missing API key in headers"})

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

    @app.get("/", include_in_schema=False)
    async def serve_index():
        return FileResponse(str(frontend_dist / "index.html"))

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa(full_path: str):
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404)
        file_path = (frontend_dist / full_path).resolve()
        dist_resolved = frontend_dist.resolve()
        if file_path.is_file() and file_path.is_relative_to(dist_resolved):
            return FileResponse(str(file_path))
        return FileResponse(str(frontend_dist / "index.html"))

    logger.info(f"React frontend served from {frontend_dist}")
