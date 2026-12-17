# ==============================================================================
# File: logging_observability/dashboard/api.py
# ==============================================================================

"""
Dashboard API: FastAPI Backend for Observability and Control Dashboard.
Modular architecture with decomposed sub-routers under routes/ and auth in middleware.py.
"""

import asyncio
from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
import secrets
import socket
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
import uvicorn

from monika.core.container import get_container as get_global_container
from monika.core.primitives.async_tasks import cancel_and_await_task
from monika.core.security.http_auth import NATIVE_TRUSTED_ORIGINS
from monika.core.serialization import fast_json
from monika.interfaces.dashboard.middleware import (
    mount_frontend_spa,
    resolve_frontend_dist,
    verify_api_key_request,
)
from monika.interfaces.dashboard.auth import require_owner_dep
from monika.interfaces.dashboard.routes import (
    ClosePositionRequest,
    OverrideRiskRequest,
    TriggerCycleRequest,
    _active_websockets,
    _build_graph_state_for_cycle,
    _dependencies,
    _safe_json,
    _start_time,
    all_routers,
    broadcast_live_event,
    config_router,
    get_container,
    get_dashboard_dependency,
    observability_router,
    resolve_container_dependency,
    resolve_dashboard_container,
    set_dashboard_dependencies,
    system_router,
    tokens_router,
    trading_router,
    websocket_router,
)
from monika.interfaces.dashboard.routes import (
    _get_settings_path as _default_get_settings_path,
)
from monika.interfaces.dashboard.routes.config import (
    get_config_schema,
    get_config_settings,
    update_config_settings,
)
from monika.interfaces.dashboard.routes.observability import (
    get_cycle_trace_summary,
    get_graph_state,
    get_playbook_tree,
    get_prompt_cache_metrics,
    get_tool_latencies,
    get_trace_tree,
    get_traces,
)
from monika.interfaces.dashboard.routes.system import (
    get_auth_status,
    get_brief,
    get_health,
    get_health_diagnostics,
    get_llm_quota,
    get_metrics,
    get_vix,
    ping,
)
from monika.interfaces.dashboard.routes.tokens import (
    get_tokens_by_role,
    get_tokens_by_subsystem,
    get_tokens_by_symbol,
    get_tokens_recent,
    get_tokens_summary,
)
from monika.interfaces.dashboard.routes.trading import (
    action_approve_trade,
    action_close_position,
    action_emergency_kill,
    action_override_risk,
    action_trigger_cycle,
    get_activity,
    get_analysis,
    get_analysis_quality_realtime,
    get_debate_outcomes,
    get_decision_distribution,
    get_edge_metrics,
    get_factor_analysis,
    get_mt5_signals,
    get_orders,
    get_overview,
    get_paper_trading_stats,
    get_positions,
    get_risk,
    get_ssvp_health,
    get_trade_triggers,
)
from monika.interfaces.dashboard.routes.websocket import (
    get_session_messages,
    list_sessions,
    websocket_agent_chat,
    websocket_live_feed,
)
from monika.interfaces.dashboard.schemas import SetupSubmitResponse

logger = logging.getLogger("TradingAgent.DashboardAPI")

_is_prod = os.getenv("ENVIRONMENT", "").lower() in ("production", "live")
_disable_docs = _is_prod or (os.getenv("DASHBOARD_DISABLE_DOCS", "false").lower() == "true")


async def _run_dashboard_startup_recovery() -> None:
    """Run non-blocking TurnJournal and RepairLedger recovery on API startup."""
    from monika.application.services.onboarding_service import OnboardingService

    await OnboardingService.run_dashboard_startup_recovery()


async def _guarded_dashboard_startup_recovery() -> None:
    try:
        await _run_dashboard_startup_recovery()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("[DashboardAPI] Background startup recovery failed (non-fatal): %s", exc)


@asynccontextmanager
async def _dashboard_lifespan(_app: FastAPI):
    from monika.application.bootstrap import bootstrap_runtime, ensure_infra_ports_registered

    bootstrap_runtime()
    ensure_infra_ports_registered()
    if getattr(_app.state, "container", None) is None:
        _app.state.container = get_global_container()
    from monika.interfaces.dashboard.routes.ws.common import DashboardDeviceWsSessionAdapter

    _app.state.container.register_instance("device_ws_session_port", DashboardDeviceWsSessionAdapter())
    recovery_task = asyncio.create_task(_guarded_dashboard_startup_recovery(), name="dashboard_startup_recovery")
    _app.state.startup_recovery_task = recovery_task
    await asyncio.sleep(0)
    try:
        yield
    finally:
        if not recovery_task.done():
            recovery_task.cancel()
        await asyncio.gather(recovery_task, return_exceptions=True)


class SafeORJSONResponse(JSONResponse):
    """High-throughput ORJSON response backed by fast_json.dumps_bytes (NaN/Decimal/datetime safe)."""

    def render(self, content: Any) -> bytes:
        return fast_json.dumps_bytes(content)


app = FastAPI(
    title="AI Trading Agent — Dashboard API",
    description="Real-time observability dashboard for the AI Trading Agent.",
    version="1.0.0",
    docs_url=None if _disable_docs else "/api/docs",
    redoc_url=None if _disable_docs else "/api/redoc",
    openapi_url=None if _disable_docs else "/openapi.json",
    default_response_class=SafeORJSONResponse,
    lifespan=_dashboard_lifespan,
)
from monika.interfaces.dashboard.routes.ws.common import DashboardDeviceWsSessionAdapter

app.state.container = get_global_container()
app.state.container.register_instance("device_ws_session_port", DashboardDeviceWsSessionAdapter())

_allowed_origins = [
    o.strip() for o in os.getenv("DASHBOARD_ALLOWED_ORIGINS", "").split(",") if o.strip() and o.strip() != "*"
] or [
    "http://localhost:5173",
    "http://localhost:4173",
    "http://localhost:3000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:4173",
    *sorted(NATIVE_TRUSTED_ORIGINS),
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


@app.middleware("http")
async def verify_api_key(request: Request, call_next):
    return await verify_api_key_request(request, call_next)


def _sanitize_http_detail(detail: Any) -> Any:
    """Redact potential secret tokens or sensitive values before emitting HTTP error details."""
    from monika.core.security.log_redactor import redact_sensitive_text

    if isinstance(detail, str):
        return redact_sensitive_text(detail)
    if isinstance(detail, dict):
        return {k: _sanitize_http_detail(v) for k, v in detail.items()}
    if isinstance(detail, list):
        return [_sanitize_http_detail(v) for v in detail]
    return detail


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    return SafeORJSONResponse(
        status_code=exc.status_code,
        content={"detail": _sanitize_http_detail(exc.detail)},
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    if isinstance(exc, StarletteHTTPException):
        return await http_exception_handler(request, exc)
    if isinstance(exc, RequestValidationError):
        return SafeORJSONResponse(status_code=422, content={"detail": _sanitize_http_detail(exc.errors())})
    error_id = secrets.token_hex(8)
    logger.error(
        f"[DashboardAPI] Unhandled exception [ErrorID: {error_id}] on {request.method} {request.url.path}: {exc}",
        exc_info=True,
    )
    return SafeORJSONResponse(status_code=500, content={"detail": "Internal server error", "error_id": error_id})


for router in all_routers:
    app.include_router(router)


def _get_settings_path() -> str:
    """Resolve path to settings.yaml (kept at top-level for test monkeypatching)."""
    return _default_get_settings_path()


_SETUP_HTML_PATH = Path(__file__).parent / "static_setup.html"


@app.get("/setup", include_in_schema=False)
async def serve_setup_page(request: Request):
    """Redirect to Onboarding Hub SPA when built, else serve standalone Web Setup Wizard."""
    force_legacy = str(request.query_params.get("legacy", "")).strip().lower() in ("1", "true", "yes")
    if not force_legacy and (_FRONTEND_DIST / "index.html").is_file():
        return RedirectResponse(url="/?onboarding=1", status_code=307)
    if _SETUP_HTML_PATH.exists():
        return FileResponse(str(_SETUP_HTML_PATH))
    raise HTTPException(status_code=404, detail="Setup page template not found")


@app.post("/api/v1/setup/submit", response_model=SetupSubmitResponse, dependencies=[Depends(require_owner_dep)])
async def submit_setup_configuration(request: Request):
    """Receive and persist configuration submitted from Web Onboarding Wizard."""
    try:
        data = await request.json()
    except Exception:
        return SafeORJSONResponse(status_code=400, content={"status": "error", "message": "Invalid JSON payload"})

    try:
        from monika.application.services.config_management_service import PaperGraduationGateError
        from monika.application.services.onboarding_service import OnboardingService

        settings_path = _get_settings_path()
        try:
            return await OnboardingService.submit_web_setup(data, settings_path=settings_path)
        except PaperGraduationGateError as grad_err:
            return SafeORJSONResponse(
                status_code=403,
                content={
                    "status": "graduation_blocked",
                    "message": str(grad_err),
                    "closed_trades": grad_err.closed_trades,
                    "win_rate_pct": grad_err.win_rate_pct,
                },
            )
    except Exception as e:
        logger.error(f"Error saving setup configuration: {e}", exc_info=True)
        return SafeORJSONResponse(status_code=500, content={"status": "error", "message": str(e)})


_FRONTEND_DIST = resolve_frontend_dist(Path(__file__))
mount_frontend_spa(app, _FRONTEND_DIST)


def _validate_bind_host(bind_host: str) -> str:
    clean = bind_host.strip()
    if clean in ("", "0.0.0.0", "::", "*"):
        raise ValueError(f"Forbidden wildcard/empty dashboard bind host rejected fail-closed: {bind_host!r}")
    return clean


def _close_sockets_quietly(sockets: list[socket.socket]) -> None:
    """Close bound server sockets best-effort during cleanup or bind-failure rollback."""
    for s in sockets:
        try:
            s.close()
        except OSError as exc:
            logger.debug("Socket close failed during dashboard port cleanup: %s", exc)


def _build_dual_bind_sockets(primary_host: str, port: int) -> list[socket.socket]:
    """Bind primary loopback + optional DASHBOARD_EXTRA_BIND_HOSTS sockets for dual-socket Uvicorn (G49)."""
    extra_raw = os.getenv("DASHBOARD_EXTRA_BIND_HOSTS", "").strip()
    if not extra_raw:
        return []
    hosts: list[str] = [_validate_bind_host(primary_host)]
    for raw_h in extra_raw.split(","):
        if raw_h.strip():
            cand = _validate_bind_host(raw_h)
            if cand not in hosts:
                hosts.append(cand)
    bound: list[socket.socket] = []
    try:
        for h in hosts:
            family = socket.AF_INET6 if ":" in h else socket.AF_INET
            sock = socket.socket(family, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((h, port))
            sock.listen(128)
            sock.setblocking(False)
            bound.append(sock)
    except Exception:
        _close_sockets_quietly(bound)
        raise
    return bound


def run_dashboard(host: Optional[str] = None, port: Optional[int] = None, reload: bool = False):
    """Start API server from main script (sync mode)."""
    _host = _validate_bind_host(host or os.getenv("DASHBOARD_HOST", "127.0.0.1"))
    _port = port or int(os.getenv("DASHBOARD_PORT", 8000))
    logger.info(f"Starting Dashboard API on http://{_host}:{_port}")
    target_app = "monika.interfaces.dashboard.api:app" if reload else app
    uvicorn.run(target_app, host=_host, port=_port, reload=reload, log_level="warning")


async def run_dashboard_async(
    host: Optional[str] = None,
    port: Optional[int] = None,
    shutdown_event: Optional[asyncio.Event] = None,
    sockets: Optional[list[socket.socket]] = None,
):
    """Start API server inside active event loop (async mode), supporting multi-socket binds."""
    _host = _validate_bind_host(host or os.getenv("DASHBOARD_HOST", "127.0.0.1"))
    _port = port or int(os.getenv("DASHBOARD_PORT", 8000))
    owned_sockets = _build_dual_bind_sockets(_host, _port) if sockets is None else []
    active_sockets = list(sockets) if sockets is not None else owned_sockets
    config = uvicorn.Config(app=app, host=_host, port=_port, log_level="warning", loop="asyncio")
    server = uvicorn.Server(config)
    setattr(server, "install_signal_handlers", lambda: None)
    app.state.server = server
    app.state.shutdown_event = shutdown_event

    async def _serve_target() -> None:
        if active_sockets:
            await server.serve(sockets=active_sockets)
        else:
            await server.serve()

    try:
        if shutdown_event is not None:

            async def _sync_exit() -> None:
                await shutdown_event.wait()
                server.should_exit = True

            exit_task = asyncio.create_task(_sync_exit())
            try:
                await _serve_target()
            finally:
                await cancel_and_await_task(exit_task, name="dashboard.uvicorn_exit_sync", logger=logger)
        else:
            await _serve_target()
    except (SystemExit, OSError, Exception) as e:
        if shutdown_event and shutdown_event.is_set():
            return
        logger.warning(f"Uvicorn server exited on port {_port} ({type(e).__name__}): {e}")
        raise OSError(f"Failed to run dashboard server on port {_port}: {e}") from None
    finally:
        _close_sockets_quietly(owned_sockets)


if __name__ == "__main__":
    run_dashboard()
