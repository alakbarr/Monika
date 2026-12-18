# ==============================================================================
# File: application/diagnostics/_doctor_runtime_probes.py
# ==============================================================================

"""Six offline-safe SystemDoctor diagnostic probes (Contract 3 pure Application)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, Optional

from monika.core.config.model_role_compatibility import validate_model_role_compatibility
from monika.core.paths import get_data_dir, get_repo_root
from monika.core.primitives.constants import AI_MAGIC_NUMBER
from monika.core.telemetry.tracing.exporters import global_trace_store

logger = logging.getLogger("Monika.Core.Telemetry.Doctor")


def _effective_doctor_catalog(llm_cfg: Dict[str, Any]) -> Dict[str, Any]:
    explicit = llm_cfg.get("model_catalog") if isinstance(llm_cfg, dict) else None
    if isinstance(explicit, dict) and explicit:
        return explicit
    try:
        from monika.core.models.store import ModelCatalogStore

        snap = ModelCatalogStore.get_instance().get_snapshot()
        return {
            mid: {
                "provider": spec.provider,
                "model_class": spec.capabilities.model_class,
                "supports_tool_calling": spec.capabilities.supports_tool_calling,
            }
            for mid, spec in snap.document.models.items()
        }
    except OSError, ValueError, RuntimeError:
        return {}


def _probe_llm_provider_health(doctor: Any, settings: Dict[str, Any]) -> None:
    llm_cfg = settings.get("llm") if isinstance(settings, dict) else None
    if not isinstance(llm_cfg, dict) or not llm_cfg:
        doctor._record("LLM", "Provider-Health", "WARN", "Section llm missing in settings.")
        return
    roles = llm_cfg.get("task_roles")
    if not isinstance(roles, dict) or not roles:
        doctor._record("LLM", "Provider-Health", "WARN", "No llm.task_roles mapped.")
        return
    catalog = _effective_doctor_catalog(llm_cfg)
    cat_len = len(catalog) if isinstance(catalog, dict) else 0
    has_cat = cat_len > 0
    doctor._record(
        "LLM",
        "Provider-Health",
        "OK" if has_cat else "WARN",
        f"Mapped {len(roles)} task roles against {cat_len} cataloged models (offline).",
    )


def _probe_model_role_compatibility(doctor: Any, settings: Dict[str, Any]) -> None:
    llm_cfg = settings.get("llm") if isinstance(settings, dict) else {}
    roles = llm_cfg.get("task_roles") if isinstance(llm_cfg, dict) else {}
    if not isinstance(roles, dict) or not roles:
        doctor._record("LLM", "Model-Role-Parity", "INFO", "Skipped role-compatibility check (empty roles/catalog).")
        return
    catalog = _effective_doctor_catalog(llm_cfg) if isinstance(llm_cfg, dict) else {}
    if not isinstance(catalog, dict) or not catalog:
        doctor._record("LLM", "Model-Role-Parity", "INFO", "Skipped role-compatibility check (empty roles/catalog).")
        return
    mismatches: list[str] = []
    for role_name, role_spec in roles.items():
        if not isinstance(role_spec, dict):
            continue
        primary = str(role_spec.get("primary") or "").strip()
        if not primary:
            continue
        res = validate_model_role_compatibility(primary, str(role_name), settings=settings, allow_uncataloged=False)
        if not res.ok:
            mismatches.append(f"{role_name}={primary} ({res.reason_code})")
    if mismatches:
        doctor._record(
            "LLM",
            "Model-Role-Parity",
            "FAIL",
            f"Incompatible model-role mapping(s): {'; '.join(mismatches[:5])}",
        )
    else:
        doctor._record(
            "LLM", "Model-Role-Parity", "OK", f"All {len(roles)} task roles compatible with llm.model_catalog."
        )


def _probe_skill_integrity(doctor: Any) -> None:
    try:
        from monika.application.skills.unified_runtime import get_skills_runtime

        rt = get_skills_runtime()
        catalog = rt.get_skill_catalog()
        doctor._record("Skills", "Skill-Integrity", "OK", f"Skills runtime loaded {len(catalog)} skill(s) cleanly.")
    except Exception as exc:
        doctor._record("Skills", "Skill-Integrity", "WARN", f"Skill catalog probe error: {exc}")


def _probe_plugin_and_mcp_health(doctor: Any, settings: Dict[str, Any]) -> None:
    try:
        from monika.application.plugins.engine.hooks import get_plugin_manager

        mgr = get_plugin_manager()
        hook_count = sum(len(v) for v in mgr._hooks.values())
        mcp_cfg = settings.get("mcp") if isinstance(settings, dict) else None
        client_cfg = mcp_cfg.get("client") if isinstance(mcp_cfg, dict) else None
        srv_map = (
            client_cfg.get("servers")
            if isinstance(client_cfg, dict) and client_cfg.get("servers") is not None
            else (mcp_cfg.get("servers") if isinstance(mcp_cfg, dict) else {})
        )
        srv_count = len(srv_map) if isinstance(srv_map, dict) else 0
        doctor._record(
            "Extensions",
            "Plugins-MCP",
            "OK",
            f"Plugins hooks={hook_count}, registered_tools={len(mgr.registered_tools)}, configured_mcp_servers={srv_count}.",
        )
    except Exception as exc:
        doctor._record("Extensions", "Plugins-MCP", "WARN", f"Plugin/MCP probe warning: {exc}")


def _probe_mission_and_cron_health(doctor: Any) -> None:
    try:
        from monika.core.container import resolve_port
        from monika.domain.ports.diagnostics_runtime_port import DiagnosticsRuntimePort

        diag = resolve_port("diagnostics_runtime_port", DiagnosticsRuntimePort).probe_mission_and_cron_health(
            data_dir=get_data_dir()
        )
        if diag.error:
            doctor._record("Autonomy", "Missions-Cron", "WARN", f"Missions store probe error: {diag.error}")
            return
        if not diag.initialized:
            doctor._record("Autonomy", "Missions-Cron", "INFO", "No local mission/cron stores initialized yet.")
            return
        doctor._record(
            "Autonomy",
            "Missions-Cron",
            "OK",
            f"Missions/Cron stores healthy (active running={diag.running_missions}, cron={diag.active_cron_jobs}).",
        )
    except Exception as exc:
        doctor._record("Autonomy", "Missions-Cron", "WARN", f"Missions store probe error: {exc}")


def _resolve_ea_heartbeat_path(settings: Dict[str, Any]) -> Optional[Path]:
    from monika.core.config.settings import resolve_mt5_config
    from monika.core.paths import get_default_mt5_common_dir

    mt5_cfg = resolve_mt5_config(settings)
    common = mt5_cfg.get("common_path") if isinstance(mt5_cfg, dict) else None
    if isinstance(common, str) and common.strip():
        return Path(common.strip()) / "ea_heartbeat.txt"
    sys_cand = get_default_mt5_common_dir() / "ea_heartbeat.txt"
    if sys_cand.exists():
        return sys_cand
    repo_cand = get_repo_root() / "data" / "mt5_common" / "ea_heartbeat.txt"
    return repo_cand if repo_cand.exists() else None


def _probe_ea_magic_and_error_spans(doctor: Any, settings: Dict[str, Any]) -> None:
    hb_path = _resolve_ea_heartbeat_path(settings)
    if hb_path is None or not hb_path.exists():
        doctor._record("MT5", "EA-Magic-Parity", "INFO", "EA heartbeat file absent (offline/unmounted).")
    else:
        try:
            raw = hb_path.read_text(encoding="utf-8").strip()
        except UnicodeError, OSError:
            raw = ""
        if "|magic=" in raw:
            try:
                ea_magic = int(raw.split("|magic=", 1)[1].strip())
            except ValueError:
                ea_magic = -1
            if ea_magic == AI_MAGIC_NUMBER:
                doctor._record("MT5", "EA-Magic-Parity", "OK", f"EA heartbeat magic matches ({AI_MAGIC_NUMBER}).")
            else:
                doctor._record(
                    "MT5",
                    "EA-Magic-Parity",
                    "FAIL",
                    f"EA heartbeat magic mismatch: expected {AI_MAGIC_NUMBER}, got {ea_magic}.",
                )
        else:
            doctor._record("MT5", "EA-Magic-Parity", "WARN", "EA heartbeat present without magic tag.")

    recent_errs = global_trace_store.search_spans(kind="tool", status="ERROR", limit=25)
    err_n = len(recent_errs)
    status = "WARN" if err_n >= 10 else "OK"
    doctor._record(
        "Telemetry", "Recent-Tool-Errors", status, f"Observed {err_n} recent ERROR tool spans in trace store."
    )


def run_extended_offline_probes(doctor: Any, settings: Optional[Dict[str, Any]]) -> None:
    """Run all 6 extended offline-safe diagnostic probes for SystemDoctor."""
    eff = settings if isinstance(settings, dict) else {}
    _probe_llm_provider_health(doctor, eff)
    _probe_model_role_compatibility(doctor, eff)
    _probe_skill_integrity(doctor)
    _probe_plugin_and_mcp_health(doctor, eff)
    _probe_mission_and_cron_health(doctor)
    _probe_ea_magic_and_error_spans(doctor, eff)


__all__ = ["run_extended_offline_probes"]
