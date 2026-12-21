# ==============================================================================
# File: application/services/dashboard_query_service.py
# ==============================================================================

"""Application facade for System Health, Diagnostics, Overview, Activity, and Edge Metrics."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
import logging
import os
from pathlib import Path
import time
from typing import Any, Callable, Dict, List, Optional

from monika.core.container import resolve_port
from monika.core.config.settings import is_placeholder_secret
from monika.core.security.kill_switch import KillSwitchCoordinator
from monika.core.serialization import safe_json_loads
from monika.domain.ports.service_dashboard_store_port import ServiceDashboardQueryStorePort
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort

logger = logging.getLogger("TradingAgent.Application.DashboardQueryService")


def _query_store() -> ServiceDashboardQueryStorePort:
    return resolve_port("service_dashboard_query_store", ServiceDashboardQueryStorePort)


def _op_store() -> ServiceOperatorStorePort:
    return resolve_port("service_operator_store", ServiceOperatorStorePort)


def parse_iso_datetime(val: Any) -> Optional[datetime]:
    """Parse raw string, date, or datetime from DB into a UTC-aware datetime object."""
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


class DashboardQueryService:
    """Encapsulates telemetry, DB, and MT5 health queries for Dashboard system & overview routes."""

    @staticmethod
    async def record_activity(
        *,
        category: str,
        description: str,
        actor: str,
        related_id: Optional[int] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        try:
            await _query_store().record_activity(
                category=category,
                description=description,
                actor=actor,
                related_id=related_id,
                tx_opener=session_factory,
            )
        except Exception as exc:
            logger.debug("Failed writing activity log: %s", exc)

    @staticmethod
    def _resolve_ea_heartbeat_path() -> Path:
        mt5_common = os.getenv("MT5_COMMON_FILES_PATH")
        if not mt5_common:
            if os.name == "nt":
                mt5_common = os.path.expandvars(r"%APPDATA%\MetaQuotes\Terminal\Common\Files")
            else:
                mt5_common = "/root/.wine/drive_c/users/root/AppData/Roaming/MetaQuotes/Terminal/Common/Files"
        return Path(mt5_common) / "ea_heartbeat.txt"

    @staticmethod
    async def get_health(*, start_time: float) -> Dict[str, Any]:
        db_ok = await _query_store().probe_engine_health()

        ea_hb_file = DashboardQueryService._resolve_ea_heartbeat_path()
        mt5_connected = False
        try:
            if ea_hb_file.exists():
                ts = int(ea_hb_file.read_text().replace("\x00", "").strip().split("|", 1)[0])
                mt5_connected = (int(time.time()) - ts) < 120
        except Exception as exc:
            logger.debug("EA heartbeat probe skipped during status check: %s", exc)

        return {
            "status": "ok" if db_ok else "degraded",
            "uptime_seconds": int(time.time() - start_time),
            "db_connected": db_ok,
            "mt5_connected": mt5_connected,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def get_health_diagnostics(
        *,
        start_time: float,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        diag = await _query_store().fetch_health_diagnostics_bundle(tx_opener=session_factory)
        db_ok = bool(diag.get("db_ok", False))

        ea_hb_file = DashboardQueryService._resolve_ea_heartbeat_path()
        heartbeat_age: Optional[int] = None
        mt5_connected = False
        try:
            if ea_hb_file.exists():
                ts = int(ea_hb_file.read_text().replace("\x00", "").strip().split("|", 1)[0])
                heartbeat_age = int(time.time()) - ts
                mt5_connected = heartbeat_age < 120
        except Exception as exc:
            logger.debug("EA heartbeat age probe skipped: %s", exc)

        api_cost_raw = diag.get("api_cost", 0.0)
        api_cost = float(api_cost_raw) if isinstance(api_cost_raw, (int, float)) else 0.0
        active_providers = DashboardQueryService._detect_active_llm_providers()

        return {
            "status": "ok" if db_ok else "degraded",
            "uptime_seconds": int(time.time() - start_time),
            "db_connected": db_ok,
            "mt5_connected": mt5_connected,
            "heartbeat_age_seconds": heartbeat_age,
            "last_scraper_run": diag.get("last_scraper"),
            "last_analysis_cycle": diag.get("last_cycle"),
            "llm_api_available": bool(active_providers),
            "active_llm_providers": active_providers,
            "llm_quota": diag.get("llm_quota") or {},
            "data_freshness": diag.get("data_freshness") or {},
            "api_cost_ytd_usd": round(api_cost, 4),
            "dead_letter_count": int(str(diag.get("dead_letter_count") or 0)),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    def _detect_active_llm_providers() -> list[str]:
        env_map: dict[str, list[str]] = {
            "gemini": ["GEMINI_API_KEYS", "GEMINI_PAID_API_KEY", "GEMINI_API_KEY"],
            "anthropic": ["ANTHROPIC_API_KEY"],
            "openai": ["OPENAI_API_KEY"],
            "openrouter": ["OPENROUTER_PAID_API_KEY", "OPENROUTER_FREE_API_KEYS", "OPENROUTER_API_KEY"],
            "deepseek": ["DEEPSEEK_API_KEY"],
            "groq": ["GROQ_API_KEY"],
            "xai": ["XAI_API_KEY"],
            "ollama": ["OLLAMA_BASE_URL"],
        }
        try:
            from monika.core.models.store import ModelCatalogStore

            snap = ModelCatalogStore.get_instance().get_snapshot()
            for pid, pspec in snap.document.providers.items():
                keys = env_map.setdefault(pid, [])
                cand_envs = [pspec.api_key_env, *pspec.fallback_api_key_envs]
                if pspec.auth_mode == "none" or pspec.kind == "local":
                    cand_envs.append(pspec.base_url_env)
                for env_name in cand_envs:
                    cleaned = str(env_name or "").strip()
                    if cleaned and cleaned not in keys:
                        keys.append(cleaned)
        except (OSError, ValueError, RuntimeError) as exc:
            logger.debug("Optional UDMC active provider env lookup skipped: %s", exc)
        return [
            prov
            for prov, env_vars in env_map.items()
            if any(not is_placeholder_secret(part) for var in env_vars for part in os.getenv(var, "").split(","))
        ]

    @staticmethod
    async def get_llm_quota_summary(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        usage = await _query_store().get_llm_quota_usage(tx_opener=session_factory)
        active_providers = DashboardQueryService._detect_active_llm_providers()
        raw_slots = usage.get("slots")
        slots_out: Dict[str, Dict[str, Any]] = {}
        if isinstance(raw_slots, dict):
            for s_name, s_val in raw_slots.items():
                if isinstance(s_val, dict):
                    s_dict = dict(s_val)
                    s_dict.setdefault(
                        "pct_used",
                        round(float(s_dict.get("used", 0)) / max(float(s_dict.get("max_rpd", 1)), 1.0) * 100, 1),
                    )
                    slots_out[str(s_name)] = s_dict
        raw_models = usage.get("models")
        models_out: Dict[str, Dict[str, Any]] = {}
        if isinstance(raw_models, dict):
            for m_name, m_val in raw_models.items():
                if isinstance(m_val, dict):
                    m_dict = dict(m_val)
                    m_dict.setdefault(
                        "pct_used",
                        round(float(m_dict.get("used", 0)) / max(float(m_dict.get("max_rpd", 1)), 1.0) * 100, 1),
                    )
                    models_out[str(m_name)] = m_dict
        raw_pool = usage.get("pool")
        pool_out: Optional[Dict[str, Any]] = dict(raw_pool) if isinstance(raw_pool, dict) and raw_pool else None
        providers_out: Dict[str, Dict[str, Any]] = {
            prov: {"configured": True, "quota_type": "rate_limited" if prov == "gemini" else "metered"}
            for prov in active_providers
        }
        return {
            "active_providers": active_providers,
            "providers": providers_out,
            "slots": slots_out,
            "models": models_out,
            "pool": pool_out,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def get_antigravity_profiles_summary() -> Dict[str, Any]:
        from monika.core.config.antigravity_spec import resolve_configured_antigravity_profiles
        from monika.core.config.settings import load_settings
        from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort

        try:
            cfg = load_settings()
        except Exception:
            cfg = {}
        configured = resolve_configured_antigravity_profiles(cfg.get("llm") if isinstance(cfg, dict) else None)

        health: Dict[str, Any] = {}
        try:
            runtime_ops = resolve_port("agent_runtime_ops_port", AgentRuntimeOpsPort)
            async with asyncio.timeout(2.0):
                raw_health = await asyncio.to_thread(runtime_ops.check_antigravity_bridge_health)
                if isinstance(raw_health, dict):
                    health = dict(raw_health)
        except Exception:
            health = {}

        raw_profiles = health.get("profiles")
        live_profiles: Dict[str, Any] = raw_profiles if isinstance(raw_profiles, dict) else {}
        items: List[Dict[str, Any]] = []
        for pid, spec in configured.items():
            live = live_profiles.get(pid) if isinstance(live_profiles.get(pid), dict) else None
            if live is not None:
                items.append(
                    {
                        "profile_id": pid,
                        "auth_method": str(live.get("auth_method") or spec.auth_method),
                        "storage_mode": str(live.get("storage_mode") or spec.storage_mode),
                        "enabled": bool(live.get("enabled", spec.enabled)),
                        "healthy": bool(live.get("healthy", False)),
                        "authenticated": bool(live.get("authenticated", False)),
                        "auth_halted": bool(live.get("auth_halted", False)),
                        "tier": live.get("tier"),
                        "active_sessions": int(live.get("active_sessions") or 0),
                        "max_concurrent": int(live.get("max_concurrent") or 2),
                        "cooldown_remaining": float(live.get("cooldown_remaining") or 0.0),
                        "message": str(live.get("message") or ""),
                    }
                )
            else:
                items.append(
                    {
                        "profile_id": pid,
                        "auth_method": spec.auth_method,
                        "storage_mode": spec.storage_mode,
                        "enabled": spec.enabled,
                        "healthy": False,
                        "authenticated": False,
                        "auth_halted": False,
                        "tier": None,
                        "active_sessions": 0,
                        "max_concurrent": 2,
                        "cooldown_remaining": 0.0,
                        "message": "Disabled" if not spec.enabled else "Bridge idle",
                    }
                )

        return {
            "bridge_running": bool(health.get("running", False)),
            "bridge_healthy": bool(health.get("healthy", False)),
            "bridge_version": str(health["version"]) if health.get("version") else None,
            "default_profile": str(health.get("default_profile") or "default"),
            "profiles": items,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def get_vix_history(
        *,
        limit: int = 30,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        return [dict(item) for item in await _query_store().list_vix_history(limit=limit, tx_opener=session_factory)]

    @staticmethod
    async def get_latest_brief(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        brief = await _query_store().get_latest_brief(tx_opener=session_factory)
        return {"brief": dict(brief) if brief else None}

    @staticmethod
    async def get_brief_history(
        *,
        limit: int = 20,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        items = [dict(item) for item in await _query_store().list_briefs(limit=limit, tx_opener=session_factory)]
        return {"total": len(items), "items": items}

    @staticmethod
    async def get_overview(
        *,
        mt5_client: Any = None,
        settings: Optional[Dict[str, Any]] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        snap = await _query_store().get_overview_db_snapshot(tx_opener=session_factory)
        pos_count = int(str(snap.get("pos_count") or 0))
        risk_obj = snap.get("risk")
        risk: Optional[Dict[str, Any]] = dict(risk_obj) if isinstance(risk_obj, dict) else None
        balance_cfg = snap.get("balance_cfg")

        balance: Optional[float] = None
        if balance_cfg:
            try:
                balance = float(str(balance_cfg))
            except ValueError, TypeError:
                balance = None
        if (balance is None or balance <= 0) and risk and risk.get("starting_balance"):
            try:
                sb = float(risk["starting_balance"])
                if sb > 0:
                    balance = sb
            except (ValueError, TypeError) as exc:
                logger.debug("Ignoring invalid risk.starting_balance %r: %s", risk["starting_balance"], exc)

        live_equity: Optional[float] = None
        broker_status = "unconfigured"
        if mt5_client and hasattr(mt5_client, "get_account_info"):
            try:
                acct = await mt5_client.get_account_info()
                if isinstance(acct, dict) and not acct.get("error") and acct.get("connected", True) is not False:
                    broker_status = "connected"
                    eq_val = float(acct.get("equity") or 0.0)
                    bal_val = float(acct.get("balance") or 0.0)
                    if eq_val > 0:
                        live_equity = round(eq_val, 2)
                    if bal_val > 0 and (balance is None or balance <= 0):
                        balance = round(bal_val, 2)
                else:
                    broker_status = "unreachable"
            except Exception as broker_err:
                broker_status = "unreachable"
                logging.getLogger(__name__).warning("Dashboard broker account query unreachable: %s", broker_err)

        daily_pnl = round(float(risk["daily_pnl"]), 2) if risk and risk.get("daily_pnl") is not None else 0.0
        current_drawdown = (
            round(float(risk["current_drawdown"]), 2) if risk and risk.get("current_drawdown") is not None else 0.0
        )
        daily_pnl_pct = round((daily_pnl / balance) * 100, 2) if (balance and balance > 0) else None
        drawdown_pct = round((current_drawdown / balance) * 100, 2) if (balance and balance > 0) else None
        account_equity = (
            live_equity
            if live_equity is not None
            else (round(balance + daily_pnl, 2) if (balance and balance > 0) else None)
        )

        eff_settings = settings
        if not eff_settings:
            try:
                from monika.core.config.settings import load_settings

                eff_settings = load_settings()
            except Exception:
                eff_settings = {}

        from monika.core.config.settings import get_paper_trading_config

        is_paper = bool(get_paper_trading_config(eff_settings).get("enabled", True))
        trading_cfg = eff_settings.get("trading", {}) if isinstance(eff_settings.get("trading"), dict) else {}

        ks_cfg = bool(snap.get("ks_cfg", False))
        local_ks = KillSwitchCoordinator.is_local_kill_active()
        kill_switch_active = ks_cfg or local_ks.is_active
        sys_paused_cfg = bool(snap.get("sys_paused_cfg", False))
        cb_paused_cfg = bool(snap.get("cb_paused_cfg", False))
        trading_paused = bool(risk.get("trading_paused", False)) if risk else False
        system_paused_active = sys_paused_cfg or cb_paused_cfg or trading_paused

        return {
            "agent_status": "halted" if kill_switch_active else ("paused" if system_paused_active else "active"),
            "broker_status": broker_status,
            "is_live": not is_paper,
            "is_paper": is_paper,
            "kill_switch": kill_switch_active,
            "system_paused": system_paused_active,
            "auto_execute": bool(trading_cfg.get("auto_execute", False)),
            "strategy_profile": trading_cfg.get("strategy_profile", "ai_only"),
            "decision_mode": trading_cfg.get("decision_mode", "ai_only"),
            "account_balance": round(balance, 2) if (balance and balance > 0) else None,
            "account_equity": account_equity,
            "open_positions_count": pos_count,
            "daily_pnl": daily_pnl,
            "daily_pnl_pct": daily_pnl_pct,
            "current_drawdown": current_drawdown,
            "drawdown_pct": drawdown_pct,
            "trading_paused": trading_paused,
            "pause_reason": risk.get("reason") if risk else None,
            "vix": snap.get("vix_close"),
            "vix_date": snap.get("vix_date"),
            "last_analysis_at": snap.get("last_analysis_at"),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def get_paper_trading_stats(*, session_factory: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        from monika.application.analytics.paper_tracker import PaperTracker

        async with _op_store().open_tx(tx_opener=session_factory) as session:
            return dict(await PaperTracker().get_statistics(session))

    @staticmethod
    async def get_activity(
        *,
        limit: int = 50,
        category: Optional[str] = None,
        offset: int = 0,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        rows = await _query_store().list_recent_activity(
            limit=limit,
            category=category,
            offset=offset,
            tx_opener=session_factory,
        )
        return [dict(r) for r in rows]

    @staticmethod
    async def get_factor_analysis(*, session_factory: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        from monika.application.analytics.analysis_tracker import compute_factor_effectiveness

        async with _op_store().open_tx(tx_opener=session_factory) as session:
            return dict(await compute_factor_effectiveness(session, days_back=60))

    @staticmethod
    async def get_edge_metrics(*, session_factory: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        store = _query_store()
        async with _op_store().open_tx(tx_opener=session_factory) as session:
            now = datetime.now(timezone.utc)
            results: Dict[str, Any] = {}
            for days in (7, 14, 30):
                since = now - timedelta(days=days)
                records = await store.list_edge_metrics_records(since=since, tx=session)
                if not records:
                    results[f"{days}d"] = {"insufficient_data": True}
                    continue
                wins = [r for r in records if r.get("exit_reason") == "tp_hit"]
                rr_values: List[float] = []
                for r in records:
                    entry = r.get("entry_price")
                    sl = r.get("stop_loss")
                    exit_px = r.get("exit_price")
                    if (
                        isinstance(entry, (int, float))
                        and isinstance(sl, (int, float))
                        and isinstance(exit_px, (int, float))
                        and r.get("exit_reason") == "tp_hit"
                    ):
                        sl_dist = abs(float(entry) - float(sl))
                        tp_dist = (
                            abs(float(exit_px) - float(entry))
                            if r.get("direction") == "buy"
                            else abs(float(entry) - float(exit_px))
                        )
                        if sl_dist > 0:
                            rr_values.append(tp_dist / sl_dist)
                win_rate = len(wins) / len(records)
                loss_rate = 1 - win_rate
                avg_rr = sum(rr_values) / len(rr_values) if rr_values else 0.0
                expectancy = (win_rate * avg_rr) - loss_rate
                hold_times: List[float] = []
                for r in records:
                    hh = r.get("holding_hours")
                    if isinstance(hh, (int, float)) and hh:
                        hold_times.append(float(hh))
                results[f"{days}d"] = {
                    "total_trades": len(records),
                    "win_rate_pct": round(win_rate * 100, 1),
                    "avg_rr_achieved": round(avg_rr, 2) if rr_values else 0.0,
                    "expectancy_per_trade_R": round(expectancy, 3),
                    "is_profitable": expectancy > 0,
                    "avg_holding_hours": round(sum(hold_times) / len(hold_times), 1) if hold_times else None,
                    "by_symbol": {},
                }
            return {
                "edge_metrics": results,
                "alert": any(
                    r.get("expectancy_per_trade_R", 0.0) < -0.1
                    for r in results.values()
                    if isinstance(r, dict) and "expectancy_per_trade_R" in r
                ),
                "timestamp": now.isoformat(),
            }

    @staticmethod
    async def get_analysis_quality_realtime(*, session_factory: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        last_7d = now - timedelta(days=7)
        raw = await _query_store().fetch_analysis_quality_raw(since=last_7d, tx_opener=session_factory)
        analyses_obj = raw.get("analyses")
        recent_analyses: list[dict[str, Any]] = (
            [dict(a) for a in analyses_obj if isinstance(a, dict)] if isinstance(analyses_obj, list) else []
        )
        reasons_obj = raw.get("closed_exit_reasons")
        exit_reasons: list[Any] = list(reasons_obj) if isinstance(reasons_obj, list) else []

        total = len(recent_analyses)
        missing_confluence = sum(1 for a in recent_analyses if a.get("confluence_score") is None)
        missing_priced_in = sum(1 for a in recent_analyses if a.get("priced_in_score") is None)
        valid_confluence = [
            float(a["confluence_score"]) for a in recent_analyses if isinstance(a.get("confluence_score"), (int, float))
        ]
        valid_priced_in = [
            float(a["priced_in_score"]) for a in recent_analyses if isinstance(a.get("priced_in_score"), (int, float))
        ]
        score_dist = {"high": 0, "medium": 0, "low": 0}
        for s in valid_confluence:
            if s >= 10:
                score_dist["high"] += 1
            elif s >= 7:
                score_dist["medium"] += 1
            else:
                score_dist["low"] += 1

        tp_hits = sum(1 for r in exit_reasons if r == "tp_hit")
        sl_hits = sum(1 for r in exit_reasons if r == "sl_hit")
        win_rate = round(tp_hits / (tp_hits + sl_hits) * 100, 1) if (tp_hits + sl_hits) > 0 else None
        return {
            "period": "7d",
            "total_actionable_analyses": total,
            "missing_confluence_score_pct": round(missing_confluence / max(total, 1) * 100, 1),
            "missing_priced_in_score_pct": round(missing_priced_in / max(total, 1) * 100, 1),
            "avg_confluence_score": round(sum(valid_confluence) / len(valid_confluence), 2)
            if valid_confluence
            else None,
            "avg_priced_in_score": round(sum(valid_priced_in) / len(valid_priced_in), 2) if valid_priced_in else None,
            "compliance_rate_pct": round((1 - missing_confluence / max(total, 1)) * 100, 1),
            "confluence_score_distribution": score_dist,
            "closed_trades_7d": len(exit_reasons),
            "win_rate_pct": win_rate,
            "alert": missing_confluence / max(total, 1) > 0.1,
        }

    @staticmethod
    async def get_ssvp_health(*, session_factory: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        calib_raw, infl_raw = await _query_store().fetch_ssvp_health_configs(tx_opener=session_factory)
        calib_data: Dict[str, Any] = safe_json_loads(calib_raw, {}, expected_type=dict)
        infl_data: Dict[str, Any] = safe_json_loads(infl_raw, {}, expected_type=dict)
        res_block = calib_data.get("result")
        is_pred = res_block.get("is_cds_predictive", True) if isinstance(res_block, dict) else True
        return {
            "calibration": calib_data,
            "inflation": infl_data,
            "status": "healthy" if is_pred else "warning",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
