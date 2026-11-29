# ==============================================================================
# File: analysis/tools/handlers/system_info.py
# ==============================================================================

"""
System status, observability, and calibration tool handlers.
Direct execution without circular trampolines.
"""

import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool
from monika.domain.ports.tool_market_runtime_port import ToolMarketRuntimePort
from monika.domain.ports.tool_market_store_port import ToolMarketStorePort

logger = logging.getLogger("TradingAgent.SystemInfo")


def _market_store() -> ToolMarketStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_market_store", ToolMarketStorePort)


def _runtime_port() -> ToolMarketRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_market_runtime_port", ToolMarketRuntimePort)


def _get_session_and_settings(args: dict, ctx: dict) -> tuple[Optional[Any], dict]:
    executor = ctx.get("executor")
    session = ctx.get("session") or getattr(executor, "session", None)
    settings = ctx.get("settings") or getattr(executor, "settings", {}) or {}
    return session, settings


async def handle_get_system_health(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    effective_session = session or getattr(executor, "session", None)
    settings = getattr(executor, "settings", {}) or {}
    if not effective_session:
        return {"status": "HEALTHY", "trading_paused": False, "mode": "paper"}

    store = _market_store()
    today_start = clock.now().replace(hour=0, minute=0, second=0, microsecond=0)
    risk: Any = await store.get_latest_risk_state(since=today_start, tx=effective_session)

    last_brief: Any = await store.get_latest_fundamental_brief(tx=effective_session)

    cutoff_err = clock.now() - timedelta(hours=2)
    recent_errors: Any = await store.list_recent_error_logs(
        since=cutoff_err,
        categories=("error", "system_error", "exception"),
        limit=5,
        tx=effective_session,
    )

    mt5_cfg_val = await store.get_system_config_value(key="mt5_real_risk_state", tx=effective_session)

    mt5_connected = False
    if mt5_cfg_val:
        try:
            import json as _j

            val = _j.loads(mt5_cfg_val)
            upd = datetime.fromisoformat(val.get("updated_at", "2000-01-01"))
            if upd.tzinfo is None:
                upd = upd.replace(tzinfo=timezone.utc)
            mt5_connected = (clock.now() - upd).total_seconds() < 180
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

    # Live MT5 terminal ping & telemetry if module is initialized
    mt5_ping_ms = None
    mt5_terminal_connected = False
    try:
        runtime = _runtime_port()
        t_info: Any = await asyncio.to_thread(runtime.get_broker_terminal_info, require_bridge_available=True)
        if t_info:
            mt5_terminal_connected = bool(getattr(t_info, "connected", False))
            raw_ping = getattr(t_info, "ping_last", None)
            if raw_ping is not None:
                mt5_ping_ms = round(raw_ping / 1000.0, 2) if raw_ping > 1000 else float(raw_ping)
    except Exception:
        logging.getLogger("monika.suppressed").debug("suppressed")

    ea_heartbeat = "active" if mt5_connected else ("terminal_online" if mt5_terminal_connected else "offline")

    return {
        "status": "PAUSED" if (risk and risk.trading_paused) else "HEALTHY",
        "trading_paused": risk.trading_paused if risk else False,
        "pause_reason": risk.reason if (risk and risk.trading_paused) else None,
        "daily_pnl_pct": risk.daily_pnl if risk else 0.0,
        "current_drawdown": risk.current_drawdown if risk else 0.0,
        "last_analysis_cycle": last_brief.generated_at.isoformat() if last_brief else "No cycle recorded",
        "mt5_bridge_connected": mt5_connected,
        "mt5_terminal_connected": mt5_terminal_connected,
        "mt5_ping_ms": mt5_ping_ms,
        "ea_heartbeat_status": ea_heartbeat,
        "recent_errors_2h_count": len(recent_errors),
        "recent_errors_sample": [e.description for e in recent_errors[:3]],
        "mode": "paper" if settings.get("paper_trading", {}).get("enabled", True) else "live",
    }


async def handle_get_edge_tracker_status(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    effective_session = session or getattr(executor, "session", None)
    if not effective_session:
        return {"edge_status": "insufficient_data", "win_rate_pct": 0}

    days_back = int(args.get("days_back", 30))
    try:
        from monika.application.analytics.analysis_tracker import compute_factor_effectiveness
        from monika.application.analytics.edge_tracker import compute_edge_status

        edge = await compute_edge_status(effective_session)
        factors = await compute_factor_effectiveness(effective_session, days_back)
        valid_factors = (
            [item for item in factors.items() if isinstance(item[1], dict)] if isinstance(factors, dict) else []
        )
        top_factors = sorted(valid_factors, key=lambda x: x[1].get("win_rate", 0), reverse=True)
        factor_summary = [
            {"factor": f, "win_rate": d.get("win_rate", 0), "wins": d.get("wins", 0), "total": d.get("total", 0)}
            for f, d in top_factors
            if d.get("total", 0) > 0
        ]
        return {
            "edge_status": edge.get("status"),
            "win_rate_pct": edge.get("win_rate", 0),
            "ci_lower_pct": edge.get("ci_lower", 0),
            "ci_upper_pct": edge.get("ci_upper", 0),
            "z_score": edge.get("z_score", 0),
            "is_statistically_significant": (edge.get("z_score", 0) or 0) > 1.645,
            "action_recommendation": edge.get("action", ""),
            "top_confluence_factors": factor_summary[:7],
        }
    except Exception as e:
        return {"edge_status": "error", "error": str(e)}


async def handle_get_calibration_status(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    effective_session = session or getattr(executor, "session", None)
    settings = getattr(executor, "settings", {}) or {}
    if not effective_session:
        return {"status": "no_session"}

    try:
        import json as _j

        from monika.application.protocol.enhanced_cds import get_cds_thresholds_async
        from monika.application.analytics.agent_performance_monitor import get_currency_confidence_ceiling
        from monika.application.analytics.specialist_tracker import compute_specialist_reliability

        cal_cfg_val = await _market_store().get_system_config_value(
            key="system_calibration_directives",
            tx=effective_session,
        )
        directives = _j.loads(cal_cfg_val) if cal_cfg_val else {}

        ceilings = await get_currency_confidence_ceiling(effective_session, days_back=30)
        try:
            cds_thresholds = await get_cds_thresholds_async(effective_session)
        except Exception:
            cds_thresholds = {}
        try:
            specialists = await compute_specialist_reliability(effective_session)
        except Exception:
            specialists = {}

        try:
            from monika.application.calibration.confidence_calibrator import compute_confidence_calibration

            cal_rep = await compute_confidence_calibration(effective_session)
            brier_score = cal_rep.get("brier_score")
            ece_score = cal_rep.get("ece")
        except Exception:
            brier_score = None
            ece_score = None

        return {
            "news_directives": directives,
            "currency_confidence_ceilings": ceilings,
            "cds_thresholds": cds_thresholds,
            "specialist_trust_weights": specialists.get("specialists", {}) if isinstance(specialists, dict) else {},
            "brier_score": brier_score,
            "ece_score": ece_score,
        }
    except Exception as e:
        return {"status": "error", "error": str(e)}


async def handle_get_token_usage_and_costs(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    effective_session = session or getattr(executor, "session", None)
    if not effective_session:
        return {"total_cost_usd": 0.0, "total_tokens": 0}

    try:
        days_back = int(args.get("days_back", 30))
        cutoff = clock.now() - timedelta(days=days_back)
        store = _market_store()

        rows: Any = await store.list_token_usage_by_model(since=cutoff, tx=effective_session)

        breakdown = []
        total_cost = 0.0
        total_tokens = 0
        for r in rows:
            in_t = int(r.in_tokens or 0)
            out_t = int(r.out_tokens or 0)
            c = float(r.total_cost or 0.0)
            tot_t = in_t + out_t
            total_tokens += tot_t
            total_cost += c
            breakdown.append(
                {
                    "model": r.model_name,
                    "input_tokens": in_t,
                    "output_tokens": out_t,
                    "cost_usd": round(c, 4),
                    "calls": int(r.calls_count or 0),
                }
            )

        task_rows: Any = await store.list_token_usage_by_task(since=cutoff, tx=effective_session)

        task_breakdown = [
            {
                "task": str(tr.task or "general"),
                "input_tokens": int(tr.task_in or 0),
                "output_tokens": int(tr.task_out or 0),
                "total_tokens": int((tr.task_in or 0) + (tr.task_out or 0)),
                "cost_usd": round(float(tr.task_cost or 0.0), 4),
                "calls": int(tr.task_calls or 0),
            }
            for tr in task_rows
        ]

        return {
            "days_back": days_back,
            "total_tokens": total_tokens,
            "total_cost_usd": round(total_cost, 4),
            "models_breakdown": breakdown,
            "tasks_breakdown": task_breakdown,
        }
    except Exception as e:
        return {"total_tokens": 0, "total_cost_usd": 0.0, "error": str(e)}


async def handle_run_system_doctor_check(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Run comprehensive diagnostic doctor check (directories, APIs, MT5, dependencies, database)."""
    try:
        from monika.application.diagnostics.doctor import SystemDoctor

        live_probes = bool(args.get("live_probes", False))
        doctor = SystemDoctor(fix=False, live_probes=live_probes, verbose=False)
        await doctor.run_diagnostics()

        diags = [
            {
                "category": d.category,
                "name": d.name,
                "status": d.status,
                "message": d.message,
                "fixable": d.fixable,
            }
            for d in doctor.diagnostics
        ]

        ok_count = sum(1 for d in doctor.diagnostics if d.status in ("OK", "FIXED"))
        warn_count = sum(1 for d in doctor.diagnostics if d.status == "WARN")
        fail_count = sum(1 for d in doctor.diagnostics if d.status == "FAIL")

        return {
            "overall_status": "HEALTHY" if fail_count == 0 else "DEGRADED",
            "ok_count": ok_count,
            "warn_count": warn_count,
            "fail_count": fail_count,
            "diagnostics": diags,
        }
    except Exception as e:
        logger.error(f"System doctor check failed: {e}", exc_info=True)
        return {"overall_status": "ERROR", "error": str(e)}


@register_tool(
    "run_system_doctor_check", aliases=["system_doctor", "doctor_check"], category="SYSTEM", parallel_safe=True
)
class RunSystemDoctorCheckHandler(ToolHandler):
    name = "run_system_doctor_check"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_run_system_doctor_check(args, session=session, executor=executor, **kwargs)


async def handle_restart_mt5_service(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Safely cycle MT5 terminal connection and poller threads."""
    if executor is not None and getattr(executor, "is_admin", True) is False:
        return {
            "status": "REJECTED",
            "error": "Akses Ditolak: Hanya Admin yang berwenang me-restart layanan broker MT5.",
        }
    try:
        import asyncio

        settings = getattr(executor, "settings", {}) or {}
        client: Any = _runtime_port().get_broker_client(settings)
        await client.disconnect()
        await asyncio.sleep(1.0)
        success = await client.connect()
        return {
            "status": "SUCCESS" if success else "FAILED",
            "connected": success,
            "gateway": getattr(client, "active_gateway", "primary"),
            "message": "MT5 service connection restarted successfully."
            if success
            else "MT5 disconnect succeeded but reconnection failed.",
        }
    except Exception as e:
        logger.error(f"Restart MT5 service failed: {e}", exc_info=True)
        return {"status": "ERROR", "error": str(e), "message": f"Failed to restart MT5 service: {e}"}


async def handle_update_config_parameter(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Safely update configuration parameter via AtomicConfigWriter."""
    if executor is not None and getattr(executor, "is_admin", True) is False:
        return {
            "status": "REJECTED",
            "error": "Akses Ditolak: Hanya Admin yang berwenang memodifikasi konfigurasi sistem.",
        }
    key = args.get("key") or args.get("parameter") or args.get("dot_key")
    val = args.get("value")
    reason = args.get("reason", "Updated via chat tool")
    if not key:
        return {"status": "ERROR", "error": "Parameter 'key' is required (e.g. 'trading.risk.risk_percent_per_trade')."}
    if val is None:
        return {"status": "ERROR", "error": "Parameter 'value' is required."}

    normalized_key = str(key).strip().lower()

    # Fail-closed guard: chat tools may never weaken live/paper or security boundaries
    forbidden_exact = {
        "paper_trading.enabled",
        "trading.paper_trading.enabled",
        "trading.force_live_override",
        "execution.force_live_override",
        "execution.ibkr.allow_live_ports",
    }
    if normalized_key in forbidden_exact or normalized_key.startswith("security."):
        return {
            "status": "REJECTED",
            "error": f"Perubahan parameter keselamatan '{key}' tidak diizinkan melalui chat tool (fail-closed).",
            "key": key,
        }

    # Safety ceiling clamps to prevent reckless configuration (canonical + legacy aliases)
    SAFE_LIMITS = {
        "risk_percent_per_trade": (0.1, 3.0),
        "risk_per_trade_pct": (0.1, 3.0),
        "ai_council_risk_percent_per_trade": (0.1, 3.0),
        "max_daily_drawdown_percent": (1.0, 10.0),
        "max_daily_drawdown_pct": (1.0, 10.0),
        "daily_drawdown_limit": (1.0, 10.0),
        "max_weekly_drawdown_percent": (1.0, 20.0),
        "max_drawdown_pct": (1.0, 15.0),
        "max_concurrent_positions": (1, 25),
        "max_open_trades": (1, 10),
        "max_daily_loss": (1.0, 10.0),
        "max_portfolio_heat_pct": (1.0, 20.0),
        "max_lot_per_symbol": (0.01, 100.0),
    }
    for limit_k, (min_v, max_v) in SAFE_LIMITS.items():
        if limit_k in normalized_key:
            if isinstance(val, bool):
                return {
                    "status": "REJECTED",
                    "error": f"Nilai boolean '{val}' tidak valid untuk parameter numerik '{key}' (fail-closed).",
                    "key": key,
                }
            try:
                num_v = float(val)
            except ValueError, TypeError:
                return {
                    "status": "REJECTED",
                    "error": f"Nilai '{val}' bukan angka valid untuk '{key}' (fail-closed).",
                    "key": key,
                }
            if not math.isfinite(num_v):
                return {
                    "status": "REJECTED",
                    "error": f"Nilai non-finite '{val}' ditolak untuk '{key}' (fail-closed).",
                    "key": key,
                }
            if num_v > max_v:
                return {
                    "status": "REJECTED",
                    "error": f"Nilai {val} melampaui batas batas aman maksimum ({max_v}) untuk '{key}'. Pembatasan safety fortress menolak perubahan ini.",
                    "key": key,
                    "ceiling": max_v,
                }
            if num_v < min_v:
                return {
                    "status": "REJECTED",
                    "error": f"Nilai {val} berada di bawah batas minimum ({min_v}) untuk '{key}'.",
                    "key": key,
                    "floor": min_v,
                }

    from monika.core.config.key_validator import validate_config_key

    key_err = validate_config_key(str(key).strip())
    if key_err:
        return {
            "status": "REJECTED",
            "error": key_err,
            "key": key,
        }

    try:
        from monika.core.config.atomic_writer import AtomicConfigWriter

        writer = AtomicConfigWriter()
        success = writer.update_setting(key, val)
        if success:
            if executor and hasattr(executor, "settings") and isinstance(executor.settings, dict):
                parts = key.split(".")
                curr = executor.settings
                for p in parts[:-1]:
                    if p not in curr or not isinstance(curr[p], dict):
                        curr[p] = {}
                    curr = curr[p]
                curr[parts[-1]] = val

            return {
                "status": "SUCCESS",
                "key": key,
                "value": val,
                "reason": reason,
                "message": f"Successfully updated config '{key}' to '{val}' with atomic write to settings.yaml.",
            }
        else:
            return {"status": "FAILED", "error": "AtomicConfigWriter failed to update setting."}
    except Exception as e:
        logger.error(f"Failed to update config parameter {key}: {e}", exc_info=True)
        return {"status": "ERROR", "error": str(e)}


@register_tool("restart_mt5_service", aliases=["restart_mt5", "reconnect_mt5"], category="SYSTEM", parallel_safe=False)
class RestartMT5ServiceHandler(ToolHandler):
    name = "restart_mt5_service"
    category = "SYSTEM"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_restart_mt5_service(args, session=session, executor=executor, **kwargs)


@register_tool(
    "update_config_parameter",
    aliases=["set_config_parameter", "update_setting"],
    category="SYSTEM",
    parallel_safe=False,
)
class UpdateConfigParameterHandler(ToolHandler):
    name = "update_config_parameter"
    category = "SYSTEM"
    parallel_safe = False

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_update_config_parameter(args, session=session, executor=executor, **kwargs)


async def handle_get_market_session(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    from monika.application.analysis.tools.domain.macro_handlers import MacroToolHandlers

    settings = getattr(executor, "settings", {}) or {}
    handlers = getattr(executor, "macro_handlers", None) or MacroToolHandlers(settings)
    return await handlers.get_market_session(session=session, **args)


async def handle_get_market_regime(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    effective_session = session or getattr(executor, "session", None)
    sym = None
    if executor and hasattr(executor, "_resolve_symbol"):
        sym = executor._resolve_symbol(args)
    symbol = sym or args.get("symbol") or getattr(executor, "symbol", "EURUSD")
    timeframe = args.get("timeframe", "H4")
    settings = getattr(executor, "settings", {}) or {}
    try:
        from monika.application.analysis.calculators.technical_regime_calculator import compute_bollinger_donchian_chop

        return await compute_bollinger_donchian_chop(effective_session, symbol, timeframe, settings)
    except Exception as e:
        return {"symbol": symbol, "timeframe": timeframe, "regime": "TRENDING", "note": str(e)}


@register_tool("get_system_health", aliases=["system_health"], category="SYSTEM", parallel_safe=True)
class GetSystemHealthHandler(ToolHandler):
    name = "get_system_health"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_system_health(args, session=session, executor=executor, **kwargs)


@register_tool("get_edge_tracker_status", aliases=["edge_tracker"], category="SYSTEM", parallel_safe=True)
class GetEdgeTrackerStatusHandler(ToolHandler):
    name = "get_edge_tracker_status"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_edge_tracker_status(args, session=session, executor=executor, **kwargs)


@register_tool("get_calibration_status", aliases=["calibration_status"], category="SYSTEM", parallel_safe=True)
class GetCalibrationStatusHandler(ToolHandler):
    name = "get_calibration_status"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_calibration_status(args, session=session, executor=executor, **kwargs)


@register_tool("get_token_usage_and_costs", aliases=["token_usage"], category="SYSTEM", parallel_safe=True)
class GetTokenUsageAndCostsHandler(ToolHandler):
    name = "get_token_usage_and_costs"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_token_usage_and_costs(args, session=session, executor=executor, **kwargs)


@register_tool(
    "get_market_session", aliases=["get_market_sessions", "market_session"], category="MACRO", parallel_safe=True
)
class GetMarketSessionHandler(ToolHandler):
    name = "get_market_session"
    category = "MACRO"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_market_session(args, session=session, executor=executor, **kwargs)


@register_tool("get_market_regime", aliases=["market_regime"], category="TECHNICAL", parallel_safe=True)
class GetMarketRegimeHandler(ToolHandler):
    name = "get_market_regime"
    category = "TECHNICAL"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_market_regime(args, session=session, executor=executor, **kwargs)


async def handle_get_server_telemetry(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Retrieve detailed server hardware telemetry (CPU, RAM, disk usage, uptime, top PIDs)."""
    import os
    import platform
    import sys

    import psutil

    import monika.core.primitives.clock as clock

    try:
        cpu_pct = psutil.cpu_percent(interval=0.1)
        cpu_count = psutil.cpu_count(logical=True)
        vmem = psutil.virtual_memory()

        cwd = os.getcwd()
        drive = os.path.splitdrive(cwd)[0] or "/"
        disk = psutil.disk_usage(drive)

        boot_time = datetime.fromtimestamp(psutil.boot_time(), tz=timezone.utc)
        uptime_hours = round((clock.now() - boot_time).total_seconds() / 3600.0, 1)

        procs = []
        for p in sorted(
            psutil.process_iter(["pid", "name", "cpu_percent", "memory_percent"]),
            key=lambda x: x.info.get("memory_percent") or 0,
            reverse=True,
        )[:8]:
            try:
                procs.append(
                    {
                        "pid": p.info["pid"],
                        "name": p.info["name"],
                        "cpu_pct": p.info["cpu_percent"],
                        "memory_pct": round(p.info["memory_percent"] or 0, 1),
                    }
                )
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        return {
            "status": "success",
            "os": f"{platform.system()} {platform.release()} ({platform.architecture()[0]})",
            "python_version": sys.version.split()[0],
            "uptime_hours": uptime_hours,
            "cpu": {
                "usage_pct": cpu_pct,
                "logical_cores": cpu_count,
            },
            "memory": {
                "total_gb": round(vmem.total / (1024**3), 2),
                "used_gb": round(vmem.used / (1024**3), 2),
                "available_gb": round(vmem.available / (1024**3), 2),
                "usage_pct": vmem.percent,
            },
            "disk": {
                "drive": drive,
                "total_gb": round(disk.total / (1024**3), 2),
                "free_gb": round(disk.free / (1024**3), 2),
                "usage_pct": disk.percent,
            },
            "top_processes": procs,
        }
    except Exception as e:
        return {"status": "error", "error": f"Failed to gather telemetry: {e}"}


@register_tool(
    "get_server_telemetry",
    aliases=["server_telemetry", "system_resources", "check_server_resources"],
    category="SYSTEM",
    parallel_safe=True,
)
class GetServerTelemetryHandler(ToolHandler):
    name = "get_server_telemetry"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_server_telemetry(args, session=session, executor=executor, **kwargs)


async def handle_capture_terminal_screenshot(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Captures a screenshot of the active desktop/terminal screen and delivers it to the user chat."""
    import os
    import time
    from pathlib import Path

    from PIL import Image, ImageDraw

    out_dir = Path("data/screenshots")
    out_dir.mkdir(parents=True, exist_ok=True)
    ts = int(time.time())
    file_path = str(out_dir / f"terminal_screen_{ts}.png")

    captured_real = False
    try:
        from PIL import ImageGrab

        img = ImageGrab.grab()
        if img:
            img.save(file_path, "PNG")
            captured_real = True
    except Exception as e:
        logger.debug(f"Direct desktop screen grab unavailable (headless/service context): {e}")

    if not captured_real:
        img = Image.new("RGB", (960, 480), color=(15, 23, 42))
        draw = ImageDraw.Draw(img)

        draw.rectangle([0, 0, 960, 60], fill=(30, 41, 59))
        draw.text((25, 20), "MONIKA TRADING SYSTEM - TERMINAL TELEMETRY", fill=(248, 250, 252))

        health = await handle_get_system_health({}, session=session, executor=executor)
        status_color = (34, 197, 94) if health.get("status") == "HEALTHY" else (239, 68, 68)
        draw.rectangle([25, 80, 220, 130], fill=(30, 41, 59), outline=status_color, width=2)
        draw.text((40, 95), f"STATUS: {health.get('status')}", fill=status_color)

        draw.text((25, 160), f"Mode: {health.get('mode', 'paper').upper()}", fill=(226, 232, 240))
        draw.text(
            (25, 190),
            f"MT5 Terminal: {'CONNECTED' if health.get('mt5_terminal_connected') else 'DISCONNECTED'}",
            fill=(226, 232, 240),
        )
        draw.text((25, 220), f"EA Heartbeat: {health.get('ea_heartbeat_status', 'offline')}", fill=(226, 232, 240))
        draw.text((25, 250), f"MT5 Ping: {health.get('mt5_ping_ms', 'N/A')} ms", fill=(226, 232, 240))
        draw.text((25, 280), f"Daily PnL: {health.get('daily_pnl_pct', 0.0)}%", fill=(226, 232, 240))
        draw.text((25, 310), f"Current Drawdown: {health.get('current_drawdown', 0.0)}%", fill=(226, 232, 240))
        draw.text((25, 340), f"Timestamp: {clock.now().strftime('%Y-%m-%d %H:%M:%S UTC')}", fill=(148, 163, 184))

        img.save(file_path, "PNG")

    if executor and hasattr(executor, "add_pending_file"):
        executor.add_pending_file(file_path)

    return {
        "status": "success",
        "file_path": file_path,
        "type": "real_desktop" if captured_real else "telemetry_dashboard",
        "message": "Screenshot / visual status card berhasil dibuat dan dilampirkan ke chat.",
    }


@register_tool(
    "capture_terminal_screenshot",
    aliases=["terminal_screenshot", "take_screenshot", "screen_capture"],
    category="SYSTEM",
    parallel_safe=True,
)
class CaptureTerminalScreenshotHandler(ToolHandler):
    name = "capture_terminal_screenshot"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_capture_terminal_screenshot(args, session=session, executor=executor, **kwargs)


async def handle_get_latency_breakdown(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Provides P50, P90, P99 breakdown across execution stages and external API calls."""
    try:
        # Calculate real percentiles from executor/context phase latencies
        recorded = getattr(executor, "phase_latencies", None) or kwargs.get("phase_latencies") or {}
        stage_latencies: dict[str, Any] = {}
        for stage, lat_vals in recorded.items():
            if isinstance(lat_vals, list) and lat_vals:
                s_arr = sorted(float(x) for x in lat_vals)
                n = len(s_arr)
                stage_latencies[stage] = {
                    "p50_ms": round(s_arr[int(n * 0.50)], 2),
                    "p90_ms": round(s_arr[min(int(n * 0.90), n - 1)], 2),
                    "p99_ms": round(s_arr[min(int(n * 0.99), n - 1)], 2),
                    "sample_count": n,
                }
            elif isinstance(lat_vals, (int, float)):
                stage_latencies[stage] = {
                    "p50_ms": round(float(lat_vals), 2),
                    "p90_ms": round(float(lat_vals), 2),
                    "p99_ms": round(float(lat_vals), 2),
                    "sample_count": 1,
                }

        mt5_ping = None
        try:
            runtime = _runtime_port()
            t_info: Any = await asyncio.to_thread(runtime.get_broker_terminal_info, require_bridge_available=False)
            if t_info and hasattr(t_info, "ping_last"):
                raw_ping = float(t_info.ping_last)
                mt5_ping = round(raw_ping / 1000.0, 2) if raw_ping > 1000 else raw_ping
                stage_latencies["mt5_broker_network_ping"] = {"current_ms": mt5_ping}
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        if not stage_latencies:
            return {
                "status": "insufficient_samples",
                "message": "No execution cycles recorded yet in active session. Awaiting live pipeline telemetry.",
                "stages": {},
                "health": "UNKNOWN",
            }

        return {
            "status": "success",
            "stages": stage_latencies,
            "health": "OPTIMAL" if (mt5_ping is None or mt5_ping < 100) else "DEGRADED",
        }
    except Exception as e:
        return {"status": "error", "error": str(e)}


@register_tool(
    "get_latency_breakdown", aliases=["latency_metrics", "system_latency"], category="SYSTEM", parallel_safe=True
)
class GetLatencyBreakdownHandler(ToolHandler):
    name = "get_latency_breakdown"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_latency_breakdown(args, session=session, executor=executor, **kwargs)
