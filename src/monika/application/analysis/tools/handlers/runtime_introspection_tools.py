"""
Live Runtime Self-Introspection Tool (`inspect_monika_runtime`).

Provides read-only ground-truth introspection into Monika's live runtime state:
redacted config + schema bounds, LLM models/roles/quotas/cooldowns, system health,
error/slow trace spans, plugins, MCP clients, skills, missions, and UI/chat surfaces.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from pathlib import Path
import time
from typing import Any, Dict, List, Mapping, Optional

from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.registry import register_tool
from monika.core.container import (
    ensure_infra_ports_registered,
    resolve_port,
)
from monika.core.config.model_role_compatibility import determine_model_class
from monika.core.config.schemas import TradingAgentConfig
from monika.core.config.settings import load_settings
from monika.core.paths import get_config_dir, get_repo_root
from monika.core.security.log_redactor import _redact_arg, redact_sensitive_text
from monika.domain.ports.mission_store_port import MissionStorePort
from monika.domain.ports.runtime_introspection_port import RuntimeIntrospectionPort
from monika.domain.ports.settings_vault_port import SettingsRuntimeOpsPort

logger = logging.getLogger("TradingAgent.RuntimeIntrospection")

VALID_RUNTIME_SECTIONS: tuple[str, ...] = (
    "summary",
    "config",
    "models",
    "health",
    "traces",
    "plugins",
    "mcp",
    "skills",
    "missions",
    "surfaces",
)

_SENSITIVE_KEY_SUBSTRINGS: tuple[str, ...] = (
    "secret",
    "password",
    "passwd",
    "token",
    "api_key",
    "apikey",
    "credential",
    "private_key",
    "webhook_url",
)

_START_TIME = time.time()


def _mask_config_tree(node: Any) -> Any:
    """Recursively mask credentials/secrets while preserving structure and scalar types."""
    if isinstance(node, Mapping):
        masked: Dict[str, Any] = {}
        for k, v in node.items():
            key_str = str(k)
            key_low = key_str.lower()
            if any(tok in key_low for tok in _SENSITIVE_KEY_SUBSTRINGS) and isinstance(v, str) and v.strip():
                masked[key_str] = "[REDACTED]"
            else:
                masked[key_str] = _mask_config_tree(v)
        return masked
    if isinstance(node, list):
        return [_mask_config_tree(item) for item in node]
    if isinstance(node, str):
        return redact_sensitive_text(node)
    return node


def _extract_risk_schema_bounds() -> Dict[str, Dict[str, Any]]:
    """Extract numeric min/max bounds from TradingAgentConfig -> RiskConfig schema."""
    from monika.core.config._schemas_trading import RiskConfig

    raw_props = RiskConfig.model_json_schema().get("properties", {})
    focus = (
        "risk_percent_per_trade",
        "dynamic_risk_min_pct",
        "dynamic_risk_max_pct",
        "ai_council_risk_percent_per_trade",
        "max_portfolio_heat_pct",
        "max_daily_drawdown_percent",
        "max_weekly_drawdown_percent",
        "max_concurrent_positions",
        "min_rr_ratio",
    )
    bounds: Dict[str, Dict[str, Any]] = {}
    for field_name in focus:
        prop = raw_props[field_name]
        item_bounds: Dict[str, Any] = {}
        for bound_key in ("default", "minimum", "exclusiveMinimum", "maximum", "exclusiveMaximum"):
            if bound_key in prop:
                item_bounds[bound_key] = prop[bound_key]
            for opt in prop.get("anyOf", []):
                if isinstance(opt, dict) and bound_key in opt:
                    item_bounds[bound_key] = opt[bound_key]
        bounds[field_name] = item_bounds
    return bounds


def _load_effective_settings(executor: Optional[Any]) -> Dict[str, Any]:
    if executor is not None and isinstance(getattr(executor, "settings", None), dict) and executor.settings:
        return copy.deepcopy(executor.settings)
    cfg_path = get_config_dir() / "settings.yaml"
    if cfg_path.is_file():
        return load_settings(str(cfg_path))
    return {}


def _filter_dict_by_query(data: Mapping[str, Any], query: Optional[str]) -> Dict[str, Any]:
    q = (query or "").strip().lower()
    if not q:
        return dict(data)
    out: Dict[str, Any] = {}
    for k, v in data.items():
        k_str = str(k)
        if q in k_str.lower() or q in str(v).lower():
            out[k_str] = v
    return out


def _collect_plugins_section(query: Optional[str]) -> Dict[str, Any]:
    from monika.application.plugins.engine.engine import get_plugin_engine

    q = (query or "").strip().lower()
    engine = get_plugin_engine()
    if engine is None or not isinstance(getattr(engine, "plugins", None), dict):
        return {"loaded": False, "count": 0, "plugins": []}
    items: List[Dict[str, Any]] = []
    for pid, plugin in sorted(engine.plugins.items()):
        manifest = getattr(plugin, "manifest", None)
        desc = str(getattr(manifest, "description", "") or getattr(plugin, "description", "") or "")
        enabled = bool(getattr(plugin, "enabled", True))
        if q and q not in pid.lower() and q not in desc.lower():
            continue
        items.append(
            {
                "plugin_id": str(pid),
                "enabled": enabled,
                "description": redact_sensitive_text(desc[:200]),
            }
        )
    return {"loaded": True, "count": len(items), "plugins": items}


def _collect_skills_section(query: Optional[str]) -> Dict[str, Any]:
    from monika.application.skills.skill_manager import PROTECTED_SKILLS
    from monika.application.skills.skills_hub import get_skills_hub

    q = (query or "").strip().lower()
    hub = get_skills_hub()
    raw_skills = hub.list_skills() if hasattr(hub, "list_skills") else []
    filtered: List[Dict[str, Any]] = []
    for item in raw_skills:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        desc = str(item.get("description") or "")
        cat = str(item.get("category") or "")
        if q and q not in name.lower() and q not in desc.lower() and q not in cat.lower():
            continue
        filtered.append(
            {
                "name": name,
                "category": cat,
                "protected": name.replace("-", "_") in PROTECTED_SKILLS or name in PROTECTED_SKILLS,
                "description": desc[:180],
            }
        )
    return {"count": len(filtered), "skills": filtered[:50]}


def _collect_traces_section(query: Optional[str]) -> Dict[str, Any]:
    from monika.core.telemetry.tracing.exporters import global_trace_store

    q = (query or "").strip().lower()
    spans = global_trace_store.get_spans(limit=200)
    redacted_spans = [_redact_arg(s) for s in spans]
    error_spans = [s for s in redacted_spans if str(s.get("status", "")).upper() == "ERROR"]
    slow_spans = [s for s in redacted_spans if float(s.get("duration_ms") or 0.0) >= 1000.0]
    if q:
        matched = [
            s
            for s in redacted_spans
            if q in str(s.get("name", "")).lower()
            or q in str(s.get("kind", "")).lower()
            or q in str(s.get("attributes", "")).lower()
        ]
    else:
        matched = redacted_spans[:30]
    return {
        "total_cached_spans": len(redacted_spans),
        "error_count": len(error_spans),
        "slow_count_ge_1000ms": len(slow_spans),
        "error_spans": error_spans[:15],
        "slow_spans": slow_spans[:15],
        "recent_spans": matched[:25],
    }


def _collect_surfaces_section() -> Dict[str, Any]:
    from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS

    panels_dir = get_repo_root() / "frontend" / "src" / "components" / "panels"
    panel_files: List[str] = []
    if panels_dir.is_dir():
        panel_files = sorted(f.stem for f in panels_dir.iterdir() if f.is_file() and f.suffix in (".tsx", ".ts"))
    return {
        "surfaces": [
            {"id": "dashboard_web", "description": "React Dashboard on port DASHBOARD_PORT (default 8000)"},
            {"id": "websocket_live", "endpoints": ["/ws/live", "/ws/agent-chat"]},
            {"id": "telegram_bot", "description": "Omnichannel Telegram interactive bot & alerts"},
            {"id": "cli", "description": "monika CLI (run, doctor --offline, config, chat)"},
            {"id": "cron_scheduler", "description": "Universal cron job scheduler"},
            {"id": "api_gateway", "description": "FastAPI REST gateway with RBAC + OpenAPI contract"},
        ],
        "dashboard_panels_count": len(panel_files),
        "dashboard_panels": panel_files,
        "interactive_tools_count": len(OPERATOR_INTERACTIVE_TOOLS),
    }


async def _collect_health_section() -> Dict[str, Any]:
    from monika.application.services.dashboard_query_service import DashboardQueryService

    try:
        health = await DashboardQueryService.get_health(start_time=_START_TIME)
        return dict(health) if isinstance(health, dict) else {"status": "unknown"}
    except Exception as exc:
        return {"status": "degraded", "detail": redact_sensitive_text(str(exc))}


async def _collect_missions_section(query: Optional[str]) -> Dict[str, Any]:
    q = (query or "").strip().lower()
    try:
        ensure_infra_ports_registered()
        store = resolve_port("mission_store_port", MissionStorePort)
        rows = await store.list_missions(limit=25)
    except Exception as exc:
        return {"available": False, "count": 0, "missions": [], "detail": redact_sensitive_text(str(exc))}
    out: List[Dict[str, Any]] = []
    for m in rows:
        goal = str(getattr(m, "goal", "") or "")
        status = str(getattr(m, "status", "") or "")
        if q and q not in goal.lower() and q not in status.lower():
            continue
        out.append(
            {
                "mission_id": str(getattr(m, "mission_id", "")),
                "archetype": str(getattr(m, "archetype", "")),
                "status": status,
                "current_wave": int(getattr(m, "current_wave", 0) or 0),
                "goal": goal[:160],
            }
        )
    return {"available": True, "count": len(out), "missions": out}


async def _collect_mcp_section(settings: Dict[str, Any]) -> Dict[str, Any]:
    from monika.application.services.settings_vault_service import SettingsVaultService

    cfg_path = get_config_dir() / "settings.yaml"
    try:
        ensure_infra_ports_registered()
        ops = resolve_port("settings_runtime_ops", SettingsRuntimeOpsPort)
        res = await SettingsVaultService.list_mcp_clients(
            settings_path=cfg_path,
            fallback_settings=settings,
            runtime_ops=ops,
        )
        out = dict(res)
        out["mcp_status"] = out.pop("status", "success")
        return out
    except Exception as exc:
        return {"mcp_status": "degraded", "count": 0, "servers": [], "detail": redact_sensitive_text(str(exc))}


async def _collect_models_section(settings: Dict[str, Any], query: Optional[str]) -> Dict[str, Any]:
    from monika.application.services.dashboard_query_service import DashboardQueryService

    q = (query or "").strip().lower()
    llm_cfg = settings.get("llm", {}) if isinstance(settings.get("llm"), dict) else {}
    task_roles_raw = llm_cfg.get("task_roles", {}) if isinstance(llm_cfg.get("task_roles"), dict) else {}
    catalog_raw = llm_cfg.get("model_catalog", {}) if isinstance(llm_cfg.get("model_catalog"), dict) else {}
    if not catalog_raw:
        try:
            from monika.core.models.store import ModelCatalogStore

            snap = ModelCatalogStore.get_instance().get_snapshot()
            catalog_raw = {
                mid: {
                    "provider": spec.provider,
                    "model_class": spec.capabilities.model_class,
                    "supports_tool_calling": spec.capabilities.supports_tool_calling,
                    "supports_vision": spec.capabilities.supports_vision,
                    "cost_tier": spec.cost_tier,
                }
                for mid, spec in snap.document.models.items()
                if spec.status == "active"
            }
        except OSError, ValueError, RuntimeError:
            catalog_raw = {}

    roles_summary: Dict[str, Any] = {}
    for role_name, cfg in sorted(task_roles_raw.items()):
        if not isinstance(cfg, dict):
            continue
        primary = str(cfg.get("primary") or "")
        if q and q not in str(role_name).lower() and q not in primary.lower():
            continue
        roles_summary[str(role_name)] = {
            "primary": primary,
            "provider": cfg.get("provider"),
            "thinking": cfg.get("thinking"),
            "max_tokens": cfg.get("max_tokens"),
        }

    catalog_summary: Dict[str, Any] = {}
    for model_id, entry in sorted(catalog_raw.items()):
        if not isinstance(entry, dict):
            continue
        if q and q not in str(model_id).lower():
            continue
        catalog_summary[str(model_id)] = {
            "provider": entry.get("provider"),
            "model_class": determine_model_class(str(model_id), entry),
            "supports_tool_calling": bool(entry.get("supports_tool_calling", True)),
            "supports_vision": bool(entry.get("supports_vision", False)),
            "cost_tier": entry.get("cost_tier"),
        }

    runtime_limits: Dict[str, Any] = {}
    try:
        ensure_infra_ports_registered()
        port = resolve_port("runtime_introspection_port", RuntimeIntrospectionPort)
        runtime_limits = dict(port.get_provider_cooldowns_and_quotas(settings=settings))
    except Exception as exc:
        runtime_limits = {"detail": redact_sensitive_text(str(exc))}

    try:
        quota_summary = await DashboardQueryService.get_llm_quota_summary()
    except Exception:
        quota_summary = {}

    return {
        "task_roles_count": len(roles_summary),
        "task_roles": roles_summary,
        "catalog_count": len(catalog_summary),
        "model_catalog": catalog_summary,
        "runtime_cooldowns_and_limits": runtime_limits,
        "quota_summary": quota_summary,
    }


async def handle_inspect_monika_runtime(
    args: dict,
    session: Optional[Any] = None,
    executor: Optional[Any] = None,
    **kwargs: Any,
) -> dict:
    """Inspect Monika's live configuration, LLM models/quotas, health, traces, plugins, MCP, skills, missions, surfaces."""
    section = str(args.get("section") or "summary").strip().lower()
    query = args.get("query")
    if query is not None and not isinstance(query, str):
        return {"status": "REJECTED", "error": "Parameter 'query' must be a string."}

    if section not in VALID_RUNTIME_SECTIONS:
        return {
            "status": "REJECTED",
            "error": f"Unknown runtime section '{section}'. Valid sections: {', '.join(VALID_RUNTIME_SECTIONS)}.",
        }

    settings = _load_effective_settings(executor)
    if section == "config":
        masked = _mask_config_tree(settings)
        return {
            "status": "SUCCESS",
            "section": "config",
            "config": _filter_dict_by_query(masked, query),
            "schema_bounds": {
                "trading.risk": _extract_risk_schema_bounds(),
                "top_level_sections": sorted(TradingAgentConfig.model_fields.keys()),
            },
        }
    if section == "models":
        return {"status": "SUCCESS", "section": "models", **(await _collect_models_section(settings, query))}
    if section == "health":
        return {"status": "SUCCESS", "section": "health", "health": await _collect_health_section()}
    if section == "traces":
        return {"status": "SUCCESS", "section": "traces", **_collect_traces_section(query)}
    if section == "plugins":
        return {"status": "SUCCESS", "section": "plugins", **_collect_plugins_section(query)}
    if section == "mcp":
        return {"status": "SUCCESS", "section": "mcp", **(await _collect_mcp_section(settings))}
    if section == "skills":
        return {"status": "SUCCESS", "section": "skills", **_collect_skills_section(query)}
    if section == "missions":
        return {"status": "SUCCESS", "section": "missions", **(await _collect_missions_section(query))}
    if section == "surfaces":
        return {"status": "SUCCESS", "section": "surfaces", **_collect_surfaces_section()}

    # "summary"
    from monika.core.config.settings import get_paper_trading_config

    tr_risk = (settings.get("trading") or {}).get("risk") or settings.get("risk") or {}
    task_roles = (settings.get("llm") or {}).get("task_roles") or {}
    paper_on = bool(get_paper_trading_config(settings).get("enabled", True))
    health = await _collect_health_section()
    traces = _collect_traces_section(None)
    plugins = _collect_plugins_section(None)
    skills = _collect_skills_section(None)
    surfaces = _collect_surfaces_section()
    return {
        "status": "SUCCESS",
        "section": "summary",
        "mode": "PAPER" if paper_on else "LIVE",
        "risk_snapshot": {
            "risk_percent_per_trade": tr_risk.get("risk_percent_per_trade", 1.0),
            "dynamic_risk_max_pct": tr_risk.get("dynamic_risk_max_pct", 1.0),
            "max_portfolio_heat_pct": tr_risk.get("max_portfolio_heat_pct", 4.0),
            "max_daily_drawdown_percent": tr_risk.get("max_daily_drawdown_percent", 4.0),
        },
        "chat_models": {
            tier: str((task_roles.get(role) or {}).get("primary") or "default")
            for tier, role in (("fast", "chat_fast"), ("medium", "chat_medium"), ("deep", "chat_deep"))
        },
        "health": health,
        "trace_errors": traces["error_count"],
        "trace_slow_ge_1000ms": traces["slow_count_ge_1000ms"],
        "plugins_count": plugins["count"],
        "skills_count": skills["count"],
        "dashboard_panels_count": surfaces["dashboard_panels_count"],
        "interactive_tools_count": surfaces["interactive_tools_count"],
    }


@register_tool(
    "inspect_monika_runtime",
    aliases=["inspect_runtime", "monika_runtime_info"],
    category="SYSTEM",
    parallel_safe=True,
)
class RuntimeIntrospectionHandler(ToolHandler):
    """Handler wrapper for live runtime self-introspection tool."""

    name = "inspect_monika_runtime"
    category = "SYSTEM"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs: Any) -> Any:
        return await handle_inspect_monika_runtime(args, session=session, executor=executor, **kwargs)


__all__ = ["RuntimeIntrospectionHandler", "VALID_RUNTIME_SECTIONS", "handle_inspect_monika_runtime"]
