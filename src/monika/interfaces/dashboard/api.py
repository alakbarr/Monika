# ==============================================================================
# File: logging_observability/dashboard/api.py
# ==============================================================================

"""
Dashboard API: FastAPI Backend for Observability and Control Dashboard.

Provides performance metrics, open positions, risk telemetry, and audit logs.
Modular architecture with decomposed sub-routers under routes/.
"""

import asyncio
import logging
import os
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from monika.core.security.http_auth import (
    LOCAL_SESSION_COOKIE_NAME,
    LocalAdminTokenManager,
    resolve_client_locality,
)
from monika.interfaces.dashboard.rbac import Role, require_role, resolve_role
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
    get_dashboard_dependency,
    observability_router,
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
    get_auth_role,
    get_brief,
    get_gemini_quota,
    get_health,
    get_health_diagnostics,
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

logger = logging.getLogger("TradingAgent.DashboardAPI")

_is_prod = os.getenv("ENVIRONMENT", "").lower() in ("production", "live")
_disable_docs = _is_prod or (os.getenv("DASHBOARD_DISABLE_DOCS", "false").lower() == "true")


async def _run_dashboard_startup_recovery() -> None:
    """Run non-blocking TurnJournal and RepairLedger recovery on API startup."""
    import asyncio

    try:
        from monika.application.agent.harness.turn_journal import get_turn_journal
        from monika.infrastructure.database.repair_ledger import RepairLedger
        from monika.infrastructure.database.session_db_wal import SessionDbWal

        await asyncio.to_thread(get_turn_journal().recover_pending_journals)
        await asyncio.to_thread(lambda: RepairLedger(SessionDbWal()).run_all_repairs())
    except Exception as err:
        logger.warning(f"[DashboardAPI] Startup journal/ledger recovery skipped: {err}")

    try:
        from monika.application.services.webhook_signal_service import WebhookSignalService
        from monika.interfaces.gateway.webhook_ingress import get_webhook_router

        WebhookSignalService().register_with_router(get_webhook_router())
    except Exception as wh_err:
        logger.warning(f"[DashboardAPI] WebhookSignalService wiring skipped: {wh_err}")


from contextlib import asynccontextmanager


@asynccontextmanager
async def _dashboard_lifespan(_app: FastAPI):
    await _run_dashboard_startup_recovery()
    yield


app = FastAPI(
    title="AI Trading Agent — Dashboard API",
    description="Real-time observability dashboard for the AI Trading Agent.",
    version="1.0.0",
    docs_url=None if _disable_docs else "/api/docs",
    redoc_url=None if _disable_docs else "/api/redoc",
    openapi_url=None if _disable_docs else "/openapi.json",
    lifespan=_dashboard_lifespan,
)

_allowed_origins = [
    o.strip() for o in os.getenv("DASHBOARD_ALLOWED_ORIGINS", "").split(",") if o.strip() and o.strip() != "*"
] or [
    "http://localhost:5173",
    "http://localhost:4173",
    "http://localhost:3000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:4173",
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
    api_key = os.getenv("DASHBOARD_API_KEY", "").strip()
    multi_keys = os.getenv("DASHBOARD_API_KEYS", "").strip()
    allowed_ips_raw = os.getenv("DASHBOARD_ALLOWED_IPS", "")
    allowed_ips = [ip.strip() for ip in allowed_ips_raw.split(",") if ip.strip()]

    direct_ip = request.client.host if request.client else "unknown"
    client_host, is_localhost = resolve_client_locality(direct_ip, request.headers)
    path = request.url.path
    norm_path = path.lower()

    # Always allow CORS preflight and health pings without auth hurdles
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
    if (
        request.method == "OPTIONS"
        or path in ("/api/ping", "/api/v1/ping", "/ping")
        or (path == "/api/v1/health" and is_localhost)
        or is_static_asset
    ):
        return await call_next(request)

    if request.query_params.get("token") or request.query_params.get("api_key"):
        return JSONResponse(
            status_code=401,
            content={"detail": "Unauthorized: Query parameter authentication (?token= / ?api_key=) is disabled."},
        )

    if allowed_ips and not is_localhost:
        import ipaddress

        ip_matched = False
        try:
            client_ip_obj = ipaddress.ip_address(client_host)
            for allowed in allowed_ips:
                try:
                    if "/" in allowed:
                        net = ipaddress.ip_network(allowed, strict=False)
                        if client_ip_obj in net:
                            ip_matched = True
                            break
                    elif client_host == allowed:
                        ip_matched = True
                        break
                except Exception:
                    if client_host == allowed:
                        ip_matched = True
                        break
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
            # Anti-CSRF guard for cookie-authenticated state-changing requests
            if not header_key and cookie_key and request.method in ("POST", "PUT", "DELETE", "PATCH"):
                sec_fetch_site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
                if sec_fetch_site and sec_fetch_site not in ("same-origin", "same-site", "none"):
                    return JSONResponse(status_code=403, content={"detail": "Forbidden: Cross-site request blocked."})
                origin = (request.headers.get("Origin") or "").strip()
                if origin and not any(origin.startswith(p) for p in ("http://localhost", "http://127.0.0.1")):
                    return JSONResponse(status_code=403, content={"detail": "Forbidden: Untrusted origin."})
            try:
                role = resolve_role(candidate_key, is_localhost=True)
                request.state.role = role
                request.state.is_localhost = True
                return await call_next(request)
            except PermissionError:
                if header_key:
                    return JSONResponse(status_code=401, content={"detail": "Unauthorized: Invalid local admin token"})
        request.state.role = Role.VIEWER
        request.state.is_localhost = True
        return await call_next(request)

    try:
        role = resolve_role(header_key, is_localhost=is_localhost)
        request.state.role = role
        request.state.is_localhost = is_localhost
    except PermissionError:
        return JSONResponse(status_code=401, content={"detail": "Unauthorized: Invalid or missing API key in headers"})

    return await call_next(request)


# ---------------------------------------------------------------------------
# Global Exception Handlers (Sanitize Internal Stack Traces)
# ---------------------------------------------------------------------------


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    if isinstance(exc, StarletteHTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail},
            headers=getattr(exc, "headers", None),
        )
    if isinstance(exc, RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={"detail": exc.errors()},
        )
    error_id = secrets.token_hex(8)
    logger.error(
        f"[DashboardAPI] Unhandled exception [ErrorID: {error_id}] on {request.method} {request.url.path}: {exc}",
        exc_info=True,
    )
    return JSONResponse(
        status_code=500,
        content={
            "detail": "Internal server error",
            "error_id": error_id,
        },
    )


# ---------------------------------------------------------------------------
# Mount Modular Routers & Unified Gateway Ingress
# ---------------------------------------------------------------------------

for router in all_routers:
    app.include_router(router)

from monika.interfaces.gateway.api_server import gateway_router

app.include_router(gateway_router)


# ---------------------------------------------------------------------------
# Backward Compatibility Helpers
# ---------------------------------------------------------------------------


def _get_settings_path() -> str:
    """Resolve path to settings.yaml (kept at top-level for test monkeypatching)."""
    return _default_get_settings_path()


# ---------------------------------------------------------------------------
# Setup & Onboarding Wizard Routes
# ---------------------------------------------------------------------------

_SETUP_HTML_PATH = Path(__file__).parent / "static_setup.html"


@app.get("/setup", include_in_schema=False)
async def serve_setup_page():
    """Serve standalone Web Setup Wizard page."""
    if _SETUP_HTML_PATH.exists():
        return FileResponse(str(_SETUP_HTML_PATH))
    from fastapi import HTTPException

    raise HTTPException(status_code=404, detail="Setup page template not found")


@app.post("/api/v1/setup/submit")
@require_role(Role.ADMIN)
async def submit_setup_configuration(request: Request):
    """Receive and persist configuration submitted from Web Onboarding Wizard."""
    try:
        data = await request.json()
    except Exception:
        return JSONResponse(status_code=400, content={"status": "error", "message": "Invalid JSON payload"})

    try:
        from monika.application.services.config_management_service import (
            ConfigManagementService,
            PaperGraduationGateError,
        )
        from monika.core.config.atomic_writer import AtomicConfigWriter
        from monika.core.config.profile_applicator import ProfileApplicator
        from monika.core.config.env_file_manager import EnvFileManager
        from monika.core.paths import get_data_dir

        env_updates: Dict[str, str] = {}

        # 1. Database (canonical get_data_dir() outside source package)
        db_type = data.get("db_type", "sqlite")
        if db_type == "sqlite":
            data_dir = get_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            db_file = str(data_dir / "monika.db").replace("\\", "/")
            db_url = f"sqlite+aiosqlite:///{db_file}"
        else:
            db_url = data.get("db_url") or "postgresql+asyncpg://postgres:postgres@localhost:5432/monika_trading"

        env_updates["DATABASE_URL"] = db_url

        # 2. AI Keys
        gemini_keys = str(data.get("gemini_keys", "")).strip()
        if gemini_keys:
            env_updates["GEMINI_API_KEYS"] = gemini_keys
            first_key = [k.strip() for k in gemini_keys.split(",") if k.strip()][0]
            env_updates["GEMINI_API_KEY"] = first_key
            os.environ["GEMINI_API_KEYS"] = gemini_keys
            os.environ["GEMINI_API_KEY"] = first_key

        enable_9r = data.get("enable_9router", True)
        env_updates["ENABLE_9ROUTER"] = "true" if enable_9r else "false"

        for k, env_name in [
            ("openrouter_key", "OPENROUTER_API_KEY"),
            ("groq_key", "GROQ_API_KEY"),
            ("anthropic_key", "ANTHROPIC_API_KEY"),
            ("deepseek_key", "DEEPSEEK_API_KEY"),
        ]:
            val = str(data.get(k, "")).strip()
            if val:
                env_updates[env_name] = val
                os.environ[env_name] = val

        # 3. MT5 parameters
        mt5_acc = str(data.get("mt5_account", "")).strip()
        mt5_pwd = str(data.get("mt5_password", "")).strip()
        mt5_srv = str(data.get("mt5_server", "")).strip()
        mt5_pth = str(data.get("mt5_path", "")).strip()

        if mt5_acc:
            env_updates["MT5_ACCOUNT"] = mt5_acc
        if mt5_pwd:
            env_updates["MT5_PASSWORD"] = mt5_pwd
        if mt5_srv:
            env_updates["MT5_SERVER"] = mt5_srv
        if mt5_pth:
            clean_path = mt5_pth.replace("\\", "/")
            env_updates["MT5_PATH"] = clean_path

        # Write .env atomically
        EnvFileManager.update_env_values(env_updates)

        # 4. Apply 49 Task Roles according to chosen profile
        profile = data.get("profile", "low_latency_cheap")
        settings_path = _get_settings_path()

        from monika.infrastructure.auth import detect_subscription_provider_flags

        provs = ProfileApplicator.detect_available_providers(credential_probe=detect_subscription_provider_flags)
        ProfileApplicator.apply_profile_to_settings(settings_path, profile, provs)

        # 5. Paper trading setting (enforced via Paper Graduation Gate FR-5.3)
        trade_mode = str(data.get("trade_mode", "paper") or "paper").strip().lower()
        target_mode = "live" if trade_mode == "live" else "paper"
        force_override = bool(data.get("force_graduation_override", False))
        override_reason = str(data.get("override_reason") or "").strip() or None
        try:
            await ConfigManagementService.set_trading_mode(
                settings_path=settings_path,
                mode=target_mode,
                actor="web_setup_wizard",
                force_graduation_override=force_override,
                override_reason=override_reason,
            )
        except PaperGraduationGateError as grad_err:
            return JSONResponse(
                status_code=403,
                content={
                    "status": "graduation_blocked",
                    "message": str(grad_err),
                    "closed_trades": grad_err.closed_trades,
                    "win_rate_pct": grad_err.win_rate_pct,
                },
            )

        # 6. Initialize database tables
        try:
            from monika.infrastructure.database.db import init_db

            await init_db()
        except Exception as dberr:
            logger.warning(f"Database init warning during web setup: {dberr}")

        return {"status": "ok", "message": "Konfigurasi Monika berhasil disimpan.", "profile": profile, "db": db_type}

    except Exception as e:
        logger.error(f"Error saving setup configuration: {e}", exc_info=True)
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})


# ---------------------------------------------------------------------------
# Static File Serving (React Frontend)
# ---------------------------------------------------------------------------


def _resolve_frontend_dist() -> Path:
    """Resolve frontend dist path favoring root monorepo frontend/dist."""
    curr = Path(__file__).resolve()
    repo_root = next(
        (p for p in curr.parents if (p / "pyproject.toml").exists()),
        curr.parents[4] if len(curr.parents) > 4 else curr.parent,
    )
    candidates = [
        repo_root / "frontend" / "dist",
        Path(__file__).parent / "frontend" / "dist",
    ]
    for cand in candidates:
        if cand.exists():
            return cand
    return candidates[0]


_FRONTEND_DIST = _resolve_frontend_dist()


def _mount_frontend():
    """Mount statis React build jika ada (fallback index.html)."""
    if _FRONTEND_DIST.exists():
        app.mount("/assets", StaticFiles(directory=str(_FRONTEND_DIST / "assets")), name="assets")

        @app.get("/", include_in_schema=False)
        async def serve_index():
            return FileResponse(str(_FRONTEND_DIST / "index.html"))

        @app.get("/{full_path:path}", include_in_schema=False)
        async def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                from fastapi import HTTPException

                raise HTTPException(status_code=404)
            file_path = (_FRONTEND_DIST / full_path).resolve()
            dist_resolved = _FRONTEND_DIST.resolve()
            if file_path.is_file() and file_path.is_relative_to(dist_resolved):
                return FileResponse(str(file_path))
            return FileResponse(str(_FRONTEND_DIST / "index.html"))

        logger.info(f"React frontend served from {_FRONTEND_DIST}")
    else:
        logger.info(
            "Frontend dist not found — run `npm run build` in frontend/ to build. API still available at /api/*"
        )


_mount_frontend()


# ---------------------------------------------------------------------------
# Dashboard Run Entrypoints
# ---------------------------------------------------------------------------


def run_dashboard(host: Optional[str] = None, port: Optional[int] = None, reload: bool = False):
    """Start API server dari script main (sync mode)."""
    _host = host or os.getenv("DASHBOARD_HOST", "127.0.0.1")
    _port = port or int(os.getenv("DASHBOARD_PORT", 8000))
    logger.info(f"Starting Dashboard API on http://{_host}:{_port}")
    target_app = "monika.interfaces.dashboard.api:app" if reload else app
    uvicorn.run(
        target_app,
        host=_host,
        port=_port,
        reload=reload,
        log_level="warning",
    )


async def run_dashboard_async(
    host: Optional[str] = None, port: Optional[int] = None, shutdown_event: Optional[asyncio.Event] = None
):
    """Start API server di event loop yang ada (async mode)."""
    _host = host or os.getenv("DASHBOARD_HOST", "127.0.0.1")
    _port = port or int(os.getenv("DASHBOARD_PORT", 8000))
    config = uvicorn.Config(
        app=app,
        host=_host,
        port=_port,
        log_level="warning",
        loop="asyncio",
    )
    server = uvicorn.Server(config)
    setattr(server, "install_signal_handlers", lambda: None)
    app.state.server = server
    app.state.shutdown_event = shutdown_event

    try:
        if shutdown_event is not None:

            async def _sync_exit():
                await shutdown_event.wait()
                server.should_exit = True

            exit_task = asyncio.create_task(_sync_exit())
            try:
                await server.serve()
            finally:
                if not exit_task.done():
                    exit_task.cancel()
        else:
            await server.serve()
    except (SystemExit, OSError, Exception) as e:
        if shutdown_event and shutdown_event.is_set():
            return
        logger.warning(f"Uvicorn server exited on port {_port} ({type(e).__name__}): {e}")
        raise OSError(f"Failed to run dashboard server on port {_port}: {e}") from None


if __name__ == "__main__":
    run_dashboard()
