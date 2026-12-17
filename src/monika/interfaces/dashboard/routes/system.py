# ==============================================================================
# File: logging_observability/dashboard/routes/system.py
# Description: System Health, Metrics, Overview & Diagnostics Endpoints
# ==============================================================================

import asyncio
import json
import logging
import os
import secrets
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from monika.interfaces.dashboard.auth import require_owner_dep
from monika.interfaces.dashboard.routes.common import _start_time, get_dashboard_dependency
from monika.interfaces.dashboard.schemas import (
    ActionStatusResponse,
    AntigravityProfilesResponse,
    AuthStatusResponse,
    BriefHistoryResponse,
    BriefRefreshResponse,
    BriefResponse,
    HealthStatusResponse,
    LLMQuotaResponse,
    LocalSessionResponse,
    PingResponse,
    SystemLogsResponse,
    VixDataPoint,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.System")
_background_tasks: set[asyncio.Task[Any]] = set()

router = APIRouter(prefix="/api/v1", tags=["System"])
system_router = router


def _parse_iso_datetime(val: Any) -> Optional[datetime]:
    """Parse raw string or datetime from DB into a UTC datetime object."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    if isinstance(val, date):
        return datetime.combine(val, datetime.min.time(), tzinfo=timezone.utc)
    if isinstance(val, str):
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None
    return None


@router.get("/ping", response_model=PingResponse, tags=["System"])
async def ping():
    return {"status": "pong", "timestamp": datetime.now(timezone.utc).isoformat()}


@router.get(
    "/metrics",
    response_class=PlainTextResponse,
    tags=["Observability"],
    dependencies=[Depends(require_owner_dep)],
)
async def get_metrics():
    """Prometheus metrics scrape endpoint."""
    from monika.core.telemetry.metrics_exporter import metrics

    uptime = int(time.time() - _start_time)
    metrics.set_gauge("agent_uptime_seconds", float(uptime))

    raw_prom = metrics.generate_prometheus_metrics()
    return PlainTextResponse(content=raw_prom, media_type="text/plain; version=0.0.4; charset=utf-8")


@router.get("/health", response_model=HealthStatusResponse, tags=["System"])
async def get_health():
    """Mengecek uptime, koneksi DB, dan status koneksi MT5 (Liveness Probe)."""
    from monika.application.services.dashboard_query_service import DashboardQueryService

    return await DashboardQueryService.get_health(start_time=_start_time)


@router.get(
    "/health/diagnostics",
    response_model=HealthStatusResponse,
    tags=["System"],
    dependencies=[Depends(require_owner_dep)],
)
async def get_health_diagnostics():
    """Diagnostik internal mendalam: kuota LLM, freshness data, heartbeat, biaya API."""
    from monika.application.services.dashboard_query_service import DashboardQueryService

    return await DashboardQueryService.get_health_diagnostics(start_time=_start_time)


@router.get(
    "/system/logs",
    response_model=SystemLogsResponse,
    tags=["System"],
    dependencies=[Depends(require_owner_dep)],
)
async def get_system_logs(
    request: Request,
    file: Optional[str] = Query(default=None, description="Log filename inside logs/"),
    level: str = Query(default="INFO", description="Minimum log severity (DEBUG, INFO, WARNING, ERROR)"),
    limit: int = Query(default=200, ge=1, le=1000),
):
    """Return read-only secret-redacted runtime log lines confined strictly to logs/."""
    from monika.application.services.log_stream_service import LogStreamService

    try:
        return await LogStreamService.read_recent_lines(filename=file, min_level=level, limit=limit)
    except (PermissionError, ValueError) as exc:
        from monika.core.security.log_redactor import redact_sensitive_text

        raise HTTPException(status_code=400, detail=redact_sensitive_text(str(exc))) from exc


@router.get(
    "/llm-quota",
    response_model=LLMQuotaResponse,
    tags=["System"],
    dependencies=[Depends(require_owner_dep)],
)
async def get_llm_quota():
    """Return provider-agnostic daily quota and rate-limit usage across active LLM providers."""
    from monika.application.services.dashboard_query_service import DashboardQueryService

    try:
        return await DashboardQueryService.get_llm_quota_summary()
    except Exception as e:
        err_id = uuid.uuid4().hex[:8]
        logger.error(f"Failed to get LLM quota [ErrorID: {err_id}]: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to get LLM quota (error_id={err_id})") from e


@router.get(
    "/antigravity/profiles",
    response_model=AntigravityProfilesResponse,
    tags=["System"],
    dependencies=[Depends(require_owner_dep)],
)
async def get_antigravity_profiles():
    """Read-only status summary of isolated Antigravity ACP profiles."""
    from monika.application.services.dashboard_query_service import DashboardQueryService

    return await DashboardQueryService.get_antigravity_profiles_summary()


@router.get(
    "/vix",
    response_model=List[VixDataPoint],
    tags=["Market Data"],
    dependencies=[Depends(require_owner_dep)],
)
async def get_vix(limit: int = Query(default=30, ge=1, le=90)):
    """Data historis VIX untuk chart sparkline."""
    from monika.application.services.dashboard_query_service import DashboardQueryService

    return await DashboardQueryService.get_vix_history(limit=limit)


@router.get(
    "/brief",
    response_model=BriefResponse,
    tags=["Analysis"],
    dependencies=[Depends(require_owner_dep)],
)
async def get_brief():
    """Ringkasan Stage 1 (Fundamental Brief) paling baru."""
    from monika.application.services.dashboard_query_service import DashboardQueryService

    return await DashboardQueryService.get_latest_brief()


@router.get(
    "/briefs",
    response_model=BriefHistoryResponse,
    tags=["Analysis"],
    dependencies=[Depends(require_owner_dep)],
)
async def list_briefs(limit: int = Query(default=20, ge=1, le=50)):
    """Archive of recent Stage 1 Global Macro Fundamental Briefs."""
    from monika.application.services.dashboard_query_service import DashboardQueryService

    return await DashboardQueryService.get_brief_history(limit=limit)


@router.post(
    "/brief/refresh",
    response_model=BriefRefreshResponse,
    tags=["Analysis"],
    dependencies=[Depends(require_owner_dep)],
)
async def refresh_brief(request: Request):
    """Manually trigger an Institutional Global Macro Brief refresh (Admin only)."""
    _ = request
    scheduler = get_dashboard_dependency("macro_brief_scheduler")
    if scheduler is None:
        agent = get_dashboard_dependency("agent")
        scheduler = getattr(agent, "macro_brief_scheduler", None) if agent is not None else None
    if scheduler is None or not hasattr(scheduler, "run_once"):
        raise HTTPException(status_code=503, detail="MacroBriefScheduler unavailable")
    res = await scheduler.run_once(forced=True, trigger="dashboard_manual")
    if not isinstance(res, dict):
        return BriefRefreshResponse(status="failed", message="Invalid scheduler response")
    if res.get("skipped"):
        return BriefRefreshResponse(
            status="skipped",
            skipped=True,
            reason=str(res.get("reason") or "skipped"),
            message=f"Brief refresh skipped ({res.get('reason') or 'skipped'})",
        )
    if res.get("success"):
        return BriefRefreshResponse(
            status="success",
            brief_id=res.get("brief_id"),
            message="Global Macro Brief refreshed successfully.",
        )
    return BriefRefreshResponse(
        status="failed",
        brief_id=res.get("brief_id"),
        message=str(res.get("error") or "Brief refresh failed"),
    )


@router.get("/auth/status", response_model=AuthStatusResponse, tags=["Auth"])
async def get_auth_status(request: Request):
    """Retrieve binary single-owner authentication status for current caller."""
    api_key_configured = bool(os.getenv("DASHBOARD_API_KEY", "").strip())
    is_localhost = bool(getattr(request.state, "is_localhost", False))
    authenticated = getattr(request.state, "authenticated", False) is True
    auth_mode = str(getattr(request.state, "auth_mode", "none") or "none")
    if not authenticated:
        auth_mode = "none"
    return {
        "authenticated": authenticated,
        "is_localhost": is_localhost,
        "auth_required": api_key_configured or not is_localhost,
        "auth_mode": auth_mode,
    }


@router.post("/auth/local-session", response_model=LocalSessionResponse, tags=["Auth"])
async def create_local_admin_session(request: Request):
    """Issue an HttpOnly; SameSite=Strict local owner session cookie when unconfigured on localhost."""
    from fastapi.responses import JSONResponse

    from monika.core.security.http_auth import (
        LOCAL_SESSION_COOKIE_NAME,
        LocalAdminTokenManager,
        resolve_client_locality,
    )

    direct_ip = request.client.host if request.client else "unknown"
    _, is_localhost = resolve_client_locality(direct_ip, request.headers)
    if not is_localhost:
        raise HTTPException(status_code=403, detail="Forbidden: Local session issuance restricted to localhost.")

    if os.getenv("DASHBOARD_API_KEY", "").strip():
        raise HTTPException(
            status_code=403,
            detail="Forbidden: Static API key authentication is enabled; authenticate via AuthModal.",
        )

    sec_fetch_site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sec_fetch_site and sec_fetch_site not in ("same-origin", "same-site", "none"):
        raise HTTPException(status_code=403, detail="Forbidden: Cross-site session request rejected.")

    origin = (request.headers.get("Origin") or "").strip()
    if origin and not any(origin.startswith(p) for p in ("http://localhost", "http://127.0.0.1")):
        raise HTTPException(status_code=403, detail="Forbidden: Untrusted origin.")

    token = LocalAdminTokenManager.get_or_create_token()
    resp = JSONResponse(
        content={"status": "ok", "mode": "local_boot_token"},
    )
    resp.set_cookie(
        key=LOCAL_SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="strict",
        secure=False,
        path="/",
    )
    return resp


@router.post(
    "/actions/shutdown",
    response_model=ActionStatusResponse,
    tags=["System"],
    dependencies=[Depends(require_owner_dep)],
)
async def shutdown_system(request: Request):
    """Gracefully request system/daemon shutdown."""
    import asyncio

    from monika.application.agent.task_registry import mark_clean_shutdown

    logger.info("Shutdown requested via /api/actions/shutdown")
    try:
        mark_clean_shutdown()
    except Exception as e:
        logger.warning(f"Could not mark clean shutdown flag: {e}")

    async def _do_shutdown():
        await asyncio.sleep(0.5)
        ev = getattr(request.app.state, "shutdown_event", None)
        if ev and hasattr(ev, "set"):
            ev.set()
        server = getattr(request.app.state, "server", None)
        if server and hasattr(server, "should_exit"):
            server.should_exit = True
        else:
            import signal

            os.kill(os.getpid(), signal.SIGINT)

    task = asyncio.create_task(_do_shutdown())
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return {"status": "shutting_down", "message": "Graceful shutdown initiated"}
