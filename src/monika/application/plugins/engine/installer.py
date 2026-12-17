# ==============================================================================
# File: harness/installer.py
# ==============================================================================

"""
Plugin Installer and Lifecycle Management Service for Monika Trading Harness.
Provides safe pip execution, atomic configuration synchronization,
community catalog curation, and unified status inspection across Web UI, TUI,
and Telegram bot surfaces.
"""

import logging
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import yaml

from monika.application.plugins.engine.engine import get_plugin_engine
from monika.core.security.supply_chain_quarantine import SupplyChainQuarantine

logger = logging.getLogger("TradingAgent.Harness.Installer")


def _resolve_config_path(filename: str) -> Path:
    from monika.core.paths import get_config_dir

    p = get_config_dir() / filename
    if p.exists():
        return p
    core_p = Path(__file__).resolve().parents[2] / "core" / "config" / filename
    if core_p.exists():
        return core_p
    return p


_INITIAL_SETTINGS_PATH = _resolve_config_path("settings.yaml")
_INITIAL_CATALOG_PATH = _resolve_config_path("plugin_catalog.yaml")
SETTINGS_PATH = _INITIAL_SETTINGS_PATH
CATALOG_PATH = _INITIAL_CATALOG_PATH


def _effective_settings_path(settings_file: Optional[Path] = None) -> Path:
    if settings_file is not None:
        return settings_file
    if SETTINGS_PATH != _INITIAL_SETTINGS_PATH:
        return SETTINGS_PATH
    return _resolve_config_path("settings.yaml")


def _effective_catalog_path(catalog_file: Optional[Path] = None) -> Path:
    if catalog_file is not None:
        return catalog_file
    if CATALOG_PATH != _INITIAL_CATALOG_PATH:
        return CATALOG_PATH
    resolved = _resolve_config_path("plugin_catalog.yaml")
    if resolved.exists():
        return resolved
    from monika.core.paths import get_config_seed_dir, get_repo_root

    for fallback in (
        get_config_seed_dir() / "plugin_catalog.yaml",
        get_repo_root() / "config" / "plugin_catalog.yaml",
    ):
        if fallback.is_file():
            return fallback
    return resolved


# Regex patterns for safe package specification
_SAFE_PACKAGE_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_\-\.]*([=><~^!]=?[a-zA-Z0-9_\-\.]+)?$")
_SAFE_GIT_URL_RE = re.compile(
    r"^(git\+)?https://(github\.com|gitlab\.com)/[a-zA-Z0-9_\-\.]*/[a-zA-Z0-9_\-\.]*(\.git)?(@[a-zA-Z0-9_\-\./]+)?$"
)
_SAFE_WHEEL_PATH_RE = re.compile(r"^([a-zA-Z]:[/\\])?[a-zA-Z0-9_\-\./\\]+\.whl$")
_DISALLOWED_TOKENS = set(";&|`$()\n\r\"'\\{}[]~!#%^?*")


def get_kill_list(catalog_file: Optional[Path] = None) -> List[Dict[str, str]]:
    """
    Returns list of revoked/blacklisted packages from plugin_catalog.yaml.
    """
    cat_path = _effective_catalog_path(catalog_file)
    if not cat_path.exists():
        return []
    try:
        with open(cat_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
            return data.get("kill_list", [])
    except Exception as ex:
        logger.warning(f"[Harness.Installer] Failed to read kill_list: {ex}")
        return []


def _normalize_pep503(name: str) -> str:
    """Normalize a Python package name per PEP 503 ([-_.]+ -> -)."""
    return re.sub(r"[-_.]+", "-", name).strip().lower()


def is_package_revoked(package_or_id: str, catalog_file: Optional[Path] = None) -> Tuple[bool, str]:
    """
    Checks if a package name or plugin ID is on the security kill list.
    """
    if not package_or_id:
        return False, ""
    raw_clean = package_or_id.strip().lower()
    # Extract base name before version specifiers or URL/wheel path segments
    base_part = re.split(r"[=><~^!@]", raw_clean, maxsplit=1)[0]
    if "/" in base_part or "\\" in base_part:
        base_part = Path(base_part).name
    if base_part.endswith(".whl"):
        base_part = base_part.split("-", 1)[0]
    if base_part.endswith(".git"):
        base_part = base_part[:-4]
    norm_clean = _normalize_pep503(base_part)

    for item in get_kill_list(catalog_file):
        item_id = _normalize_pep503(str(item.get("id", "")))
        item_pkg = _normalize_pep503(str(item.get("package", "")))
        reason = item.get("reason", "Package revoked by security policy.")
        if (item_id and norm_clean == item_id) or (
            item_pkg and (norm_clean == item_pkg or norm_clean.startswith(item_pkg))
        ):
            return True, f"Security Violation: '{package_or_id}' is revoked ({reason})"
    return False, ""


def _extract_pkg_name_and_version(spec_clean: str) -> Tuple[str, str]:
    """Extract package identifier and version string for supply-chain quarantine checks."""
    if _SAFE_GIT_URL_RE.match(spec_clean):
        without_ref, _, ref = spec_clean.rpartition("@")
        target = without_ref if "@" in spec_clean else spec_clean
        repo_name = Path(target.split("/")[-1]).name
        if repo_name.endswith(".git"):
            repo_name = repo_name[:-4]
        return repo_name or spec_clean, ref or "0.0.0"

    if _SAFE_WHEEL_PATH_RE.match(spec_clean):
        stem = Path(spec_clean).stem
        parts = stem.split("-")
        name = parts[0] if parts else stem
        ver = parts[1] if len(parts) > 1 else "0.0.0"
        return name, ver

    parts = re.split(r"([=><~^!]=?)", spec_clean, maxsplit=1)
    name = parts[0].strip()
    ver = parts[2].strip() if len(parts) >= 3 else "0.0.0"
    return name, ver


def _load_catalog_allowlist() -> Dict[str, Dict[str, Any]]:
    """Load official plugin_catalog.yaml allowlist if present (supports both dict and list schemas)."""
    import yaml
    from monika.core.paths import get_repo_root

    for candidate in (
        get_repo_root() / "config" / "plugin_catalog.yaml",
        Path(__file__).resolve().parent.parent / "plugin_catalog.yaml",
    ):
        if candidate.is_file():
            try:
                data = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
                plugins = data.get("plugins") if isinstance(data, dict) else {}
                if isinstance(plugins, dict):
                    return {str(k).lower(): v for k, v in plugins.items() if isinstance(v, dict)}
                if isinstance(plugins, list):
                    allowlist: Dict[str, Dict[str, Any]] = {}
                    for item in plugins:
                        if isinstance(item, dict):
                            pid = str(item.get("id") or "").strip().lower()
                            pkg = str(item.get("package") or "").strip().lower()
                            if pid:
                                allowlist[pid] = item
                            if pkg:
                                allowlist[pkg] = item
                                allowlist[_normalize_pep503(pkg)] = item
                    return allowlist
            except Exception as exc:
                logger.warning(f"[Harness.Installer] Failed loading plugin catalog {candidate}: {exc}")
    return {}


def validate_package_spec(
    spec: str,
    *,
    release_date: Any = None,
    expected_sha256: Optional[str] = None,
    package_bytes: Optional[bytes] = None,
    require_catalog: bool = True,
    require_integrity: bool = True,
    settings: Optional[Dict[str, Any]] = None,
) -> Tuple[bool, str]:
    """
    Validate that a package specification string is safe for execution via pip.
    Guards against arbitrary Git/wheel RCE, kill_list packages, typosquatting, hash mismatch, and quarantine.
    """
    if not spec or not isinstance(spec, str):
        return False, "Package specification cannot be empty."

    spec_clean = spec.strip()
    if not spec_clean:
        return False, "Package specification cannot be empty."

    # Reject dangerous shell control characters
    for ch in spec_clean:
        if ch in _DISALLOWED_TOKENS:
            return False, f"Package specification contains forbidden character: '{ch}'"

    # Extract base package name for kill_list check
    base_pkg = re.split(r"[=><~^!@]", spec_clean)[0].strip()
    revoked, revoke_reason = is_package_revoked(base_pkg)
    if revoked:
        return False, revoke_reason

    # Disallow arbitrary Git URLs and arbitrary local wheels unless catalog-pinned with SHA-256
    is_git_or_wheel = bool(_SAFE_GIT_URL_RE.match(spec_clean) or _SAFE_WHEEL_PATH_RE.match(spec_clean))
    if is_git_or_wheel and not expected_sha256:
        return False, (
            f"Refusing arbitrary Git/wheel package '{spec_clean}' without catalog pin and expected_sha256 (fail-closed)."
        )

    is_allowed_format = bool(_SAFE_PACKAGE_RE.match(spec_clean) or is_git_or_wheel)
    if not is_allowed_format:
        return False, (
            f"Invalid package specification: '{spec_clean}'. "
            "Allowed formats: standard package name (e.g. monika-plugin-deepseek) or catalog-pinned package."
        )

    pkg_name, pkg_ver = _extract_pkg_name_and_version(spec_clean)
    quarantine = SupplyChainQuarantine(settings=settings)
    typo_match = quarantine.check_typosquatting(pkg_name)
    if typo_match is not None:
        target_lib, score = typo_match
        return False, (
            f"Supply chain security violation (TYPOSQUAT_SUSPECT): '{pkg_name}' is {score:.2%} "
            f"similar to institutional core library '{target_lib}'."
        )

    catalog = _load_catalog_allowlist()
    if require_catalog:
        entry = catalog.get(pkg_name.lower()) or catalog.get(_normalize_pep503(pkg_name))
        if not entry:
            return False, f"Package '{pkg_name}' is not in the official plugin_catalog.yaml allowlist."
        expected_sha256 = expected_sha256 or entry.get("sha256")
        release_date = release_date or entry.get("release_date")
        if not expected_sha256:
            return False, f"Catalog entry for '{pkg_name}' lacks mandatory sha256 pin."

    resolved_bytes = package_bytes
    if resolved_bytes is None and expected_sha256 and _SAFE_WHEEL_PATH_RE.match(spec_clean):
        whl_path = Path(spec_clean)
        if whl_path.is_file():
            resolved_bytes = whl_path.read_bytes()

    verdict = quarantine.evaluate_package(
        pkg_name,
        pkg_ver,
        release_date=release_date,
        package_bytes=resolved_bytes,
        expected_sha256=expected_sha256,
        require_integrity=require_integrity,
    )
    if not verdict.allowed:
        return False, f"Security Violation ({verdict.status}): {verdict.reason}"

    return True, ""


def run_pip_install(
    spec: str,
    timeout_sec: int = 180,
    *,
    expected_sha256: Optional[str] = None,
) -> Tuple[bool, str]:
    """
    Execute pip install for the given package specification inside Monika's virtualenv.
    Enforces catalog allowlist + SHA-256 verification.
    """
    is_valid, err_msg = validate_package_spec(
        spec,
        expected_sha256=expected_sha256,
        require_catalog=True,
    )
    if not is_valid:
        return False, err_msg

    spec_clean = spec.strip()
    cmd = [sys.executable, "-m", "pip", "install", spec_clean]
    logger.info(f"[Harness.Installer] Running pip install: {' '.join(cmd)}")

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        combined = f"{out}\n{err}".strip()

        if proc.returncode == 0:
            logger.info(f"[Harness.Installer] Successfully installed '{spec_clean}'")
            # Trigger discovery on running engine if available
            engine = get_plugin_engine()
            if engine:
                try:
                    engine.discover_entrypoints()
                except Exception as ex:
                    logger.debug(f"[Harness.Installer] Post-install discovery notice: {ex}")
            return True, combined
        else:
            logger.error(f"[Harness.Installer] Failed to install '{spec_clean}' (code {proc.returncode}): {err}")
            return False, combined

    except subprocess.TimeoutExpired:
        logger.error(f"[Harness.Installer] pip install '{spec_clean}' timed out after {timeout_sec}s")
        return False, f"Installation timed out after {timeout_sec} seconds."
    except Exception as ex:
        logger.error(f"[Harness.Installer] Subprocess execution error: {ex}", exc_info=True)
        return False, str(ex)


def run_pip_uninstall(package_name: str, timeout_sec: int = 60) -> Tuple[bool, str]:
    """
    Execute pip uninstall for a specified third-party plugin package.
    """
    if not package_name or not isinstance(package_name, str):
        return False, "Package name cannot be empty."

    pkg_clean = package_name.strip()
    if not re.match(r"^[a-zA-Z0-9][a-zA-Z0-9_\-\.]*$", pkg_clean):
        return False, f"Invalid package name format for uninstall: '{pkg_clean}'"

    cmd = [sys.executable, "-m", "pip", "uninstall", "-y", pkg_clean]
    logger.info(f"[Harness.Installer] Running pip uninstall: {' '.join(cmd)}")

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        combined = f"{out}\n{err}".strip()

        if proc.returncode == 0:
            logger.info(f"[Harness.Installer] Successfully uninstalled '{pkg_clean}'")
            return True, combined
        else:
            logger.warning(f"[Harness.Installer] pip uninstall '{pkg_clean}' returned code {proc.returncode}")
            return False, combined

    except subprocess.TimeoutExpired:
        return False, f"Uninstallation timed out after {timeout_sec} seconds."
    except Exception as ex:
        return False, str(ex)


def get_community_catalog(catalog_file: Optional[Path] = None) -> List[Dict[str, Any]]:
    """
    Returns the curated catalog of official and verified community plugins
    available for 1-click installation from plugin_catalog.yaml.
    """
    cat_path = _effective_catalog_path(catalog_file)
    if cat_path.exists():
        try:
            with open(cat_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}
                plugins = data.get("plugins", [])
                if isinstance(plugins, list) and plugins:
                    return plugins
        except Exception as ex:
            logger.warning(f"[Harness.Installer] Failed to read plugin catalog from {cat_path}: {ex}")

    return [
        {
            "id": "telegram_extended",
            "name": "Telegram Extended Controls",
            "package": "monika-plugin-telegram-extended",
            "category": "notifications",
            "version": "1.0.0",
            "author": "Monika Core Team",
            "description": "Interactive inline charts, order slips, and instant confirmation callback controls for Telegram.",
            "default_enabled": True,
        },
        {
            "id": "crypto_ccxt",
            "name": "CCXT Universal Crypto Broker",
            "package": "monika-plugin-crypto-ccxt",
            "category": "broker",
            "version": "1.2.0",
            "author": "Community / QuantLab",
            "description": "Spot and perpetual futures execution across Binance, Bybit, OKX, and Deribit via CCXT.",
            "default_enabled": False,
        },
        {
            "id": "deepseek_reasoner",
            "name": "DeepSeek R1 / V3 Provider",
            "package": "monika-plugin-deepseek",
            "category": "analysis_pipeline",
            "version": "1.1.0",
            "author": "DeepSeek / Quant",
            "description": "High-speed reasoning LLM provider adapter for Stage 1 macro and Stage 2 asset debate.",
            "default_enabled": False,
        },
        {
            "id": "calendar_pro",
            "name": "Economic Calendar Pro",
            "package": "monika-plugin-economic-calendar-pro",
            "category": "data_sources",
            "version": "1.0.4",
            "author": "Forex Live Feeds",
            "description": "Sub-second low latency macroeconomic release scraper and calendar event socket.",
            "default_enabled": False,
        },
        {
            "id": "kelly_sizing",
            "name": "Fractional Kelly Criterion Sizing",
            "package": "monika-plugin-kelly-sizing",
            "category": "risk_rules",
            "version": "1.0.1",
            "author": "Quant Risk Systems",
            "description": "Dynamic volatility-adjusted fractional Kelly sizing plugin for RiskGate.",
            "default_enabled": False,
        },
        {
            "id": "discord_alerts",
            "name": "Discord Multi-Channel Webhook",
            "package": "monika-plugin-discord-alerts",
            "category": "notifications",
            "version": "1.0.0",
            "author": "Monika Community",
            "description": "Broadcasts trade signals, risk breaches, and daily performance slips to Discord channels.",
            "default_enabled": False,
        },
    ]


def toggle_plugin_state(
    plugin_id: str,
    category: str,
    enabled: bool,
    settings_file: Optional[Path] = None,
) -> Tuple[bool, str]:
    """
    Atomically toggle a plugin's active state in settings.yaml and notify PluginEngine.
    """
    if enabled:
        revoked, revoke_reason = is_package_revoked(plugin_id)
        if revoked:
            logger.warning(f"[Harness.Installer] Refusing to enable revoked plugin '{plugin_id}': {revoke_reason}")
            return False, f"Aktivasi plugin ditolak karena kebijakan keamanan: {revoke_reason}"

    path = _effective_settings_path(settings_file)
    if not path.exists():
        return False, f"Settings configuration file not found at: {path}"

    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = yaml.safe_load(f) or {}

        plugins_sec = cfg.setdefault("plugins", {})
        cat_norm = category.lower().strip().replace(" ", "_").replace("-", "_")
        ap_was_unset = not plugins_sec.get("analysis_pipeline", {}).get("active")
        br_was_unset = not plugins_sec.get("broker", {}).get("active")

        # Route to appropriate section in settings.yaml
        if cat_norm in ("analysis_pipeline", "analysis_pipelines"):
            ap = plugins_sec.setdefault("analysis_pipeline", {})
            avail = ap.setdefault("available", {})
            item = avail.setdefault(plugin_id, {})
            item["enabled"] = enabled
            if enabled and not ap.get("active"):
                ap["active"] = plugin_id
        elif cat_norm in ("broker", "brokers"):
            br = plugins_sec.setdefault("broker", {})
            avail = br.setdefault("available", {})
            item = avail.setdefault(plugin_id, {})
            item["enabled"] = enabled
            if enabled and not br.get("active"):
                br["active"] = plugin_id
        elif cat_norm in ("risk_rules", "risk_rule"):
            rr = plugins_sec.setdefault("risk_rules", {})
            mr = rr.setdefault("modular_rules", {})
            item = mr.setdefault(plugin_id, {})
            item["enabled"] = enabled
        elif cat_norm in ("schedulers", "scheduler", "task"):
            sc = plugins_sec.setdefault("schedulers", {})
            item = sc.setdefault(plugin_id, {})
            item["enabled"] = enabled
        elif cat_norm in ("data_sources", "data_source", "scraper", "scrapers"):
            ds = plugins_sec.setdefault("data_sources", {})
            item = ds.setdefault(plugin_id, {})
            item["enabled"] = enabled
        elif cat_norm in ("notifications", "notification", "alert", "alerts"):
            nt = plugins_sec.setdefault("notifications", {})
            item = nt.setdefault(plugin_id, {})
            item["enabled"] = enabled
        else:
            custom = plugins_sec.setdefault("custom", {})
            item = custom.setdefault(plugin_id, {})
            item["enabled"] = enabled

        # Update in-place to strictly preserve comments, formatting, and AST
        try:
            from monika.core.config.atomic_writer import AtomicConfigWriter

            update_delta: Dict[str, Any] = {}
            if cat_norm in ("analysis_pipeline", "analysis_pipelines"):
                delta: Dict[str, Any] = {"available": {plugin_id: {"enabled": enabled}}}
                if enabled and ap_was_unset:
                    delta["active"] = plugin_id
                update_delta = {"analysis_pipeline": delta}
            elif cat_norm in ("broker", "brokers"):
                delta: Dict[str, Any] = {"available": {plugin_id: {"enabled": enabled}}}
                if enabled and br_was_unset:
                    delta["active"] = plugin_id
                update_delta = {"broker": delta}

            elif cat_norm in ("risk_rules", "risk_rule"):
                update_delta = {"risk_rules": {"modular_rules": {plugin_id: {"enabled": enabled}}}}
            elif cat_norm in ("schedulers", "scheduler", "task"):
                update_delta = {"schedulers": {plugin_id: {"enabled": enabled}}}
            elif cat_norm in ("data_sources", "data_source", "scraper", "scrapers"):
                update_delta = {"data_sources": {plugin_id: {"enabled": enabled}}}
            elif cat_norm in ("notifications", "notification", "alert", "alerts"):
                update_delta = {"notifications": {plugin_id: {"enabled": enabled}}}
            else:
                update_delta = {"custom": {plugin_id: {"enabled": enabled}}}

            AtomicConfigWriter.update_in_place(path, {"plugins": update_delta}, create_backup=True)
        except Exception as write_err:
            logger.debug(f"[Harness.Installer] update_in_place fallback to write: {write_err}")
            from monika.core.config.atomic_writer import AtomicConfigWriter

            AtomicConfigWriter.write(path, cfg, create_backup=True)

        # Notify in-memory engine
        engine = get_plugin_engine()
        if engine:
            engine.set_plugin_enabled(plugin_id, enabled)

        action_str = "diaktifkan" if enabled else "dinonaktifkan"
        msg = f"Plugin '{plugin_id}' ({category}) berhasil {action_str}."
        logger.info(f"[Harness.Installer] {msg}")
        return True, msg

    except Exception as ex:
        logger.error(f"[Harness.Installer] Failed to toggle plugin state: {ex}", exc_info=True)
        return False, f"Gagal memperbarui konfigurasi plugin: {ex}"


def list_all_plugins_status(settings_file: Optional[Path] = None) -> List[Dict[str, Any]]:
    """
    Returns unified status of all registered plugins by aggregating
    PluginEngine runtime instances and settings.yaml configuration.
    """
    results: Dict[str, Dict[str, Any]] = {}
    path = _effective_settings_path(settings_file)
    settings_plugins: Dict[str, Any] = {}

    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw_cfg = yaml.safe_load(f) or {}
                settings_plugins = raw_cfg.get("plugins", {})
        except Exception as e:
            logger.debug(f"[Harness.Installer] Error reading settings.yaml: {e}")

    # 1. Inspect live PluginEngine if running
    engine = get_plugin_engine()
    if engine and engine.plugins:
        for pid, p in engine.plugins.items():
            cat = p.metadata.category.value if hasattr(p.metadata.category, "value") else str(p.metadata.category)
            origin = p.metadata.origin.value if hasattr(p.metadata.origin, "value") else str(p.metadata.origin)
            status = p.status if hasattr(p, "status") and p.status else ("ACTIVE" if p.is_enabled else "DISABLED")

            results[pid] = {
                "id": pid,
                "name": p.metadata.name,
                "category": cat,
                "version": p.metadata.version,
                "origin": origin,
                "enabled": p.is_enabled,
                "status": status,
                "status_message": getattr(p, "status_message", ""),
                "description": p.metadata.description,
                "author": p.metadata.author or "Monika Harness",
                "can_uninstall": (origin == "pip_package"),
                "can_toggle": not p.metadata.is_core,
            }

    # 2. Inspect settings.yaml plugins to discover any not yet in engine
    # Analysis pipelines
    ap_cfg = settings_plugins.get("analysis_pipeline", {})
    active_ap = ap_cfg.get("active", "macro_to_asset")
    for ap_id, ap_data in ap_cfg.get("available", {}).items():
        if ap_id not in results:
            en = ap_data.get("enabled", True) if isinstance(ap_data, dict) else bool(ap_data)
            results[ap_id] = {
                "id": ap_id,
                "name": ap_id.replace("_", " ").title(),
                "category": "analysis_pipeline",
                "version": "1.0.0",
                "origin": "builtin",
                "enabled": en,
                "status": "ACTIVE" if (en and active_ap == ap_id) else "DISABLED",
                "status_message": "Active pipeline" if (active_ap == ap_id) else "Standby pipeline",
                "description": ap_data.get("description", "") if isinstance(ap_data, dict) else "",
                "author": "Monika Core",
                "can_uninstall": False,
                "can_toggle": True,
            }

    # Brokers
    br_cfg = settings_plugins.get("broker", {})
    active_br = br_cfg.get("active", "paper_trading")
    for br_id, br_data in br_cfg.get("available", {}).items():
        if br_id not in results:
            en = br_data.get("enabled", True) if isinstance(br_data, dict) else bool(br_data)
            results[br_id] = {
                "id": br_id,
                "name": br_id.replace("_", " ").title(),
                "category": "broker",
                "version": "1.0.0",
                "origin": "builtin",
                "enabled": en,
                "status": "ACTIVE" if (en and active_br == br_id) else "DISABLED",
                "status_message": "Active broker" if (active_br == br_id) else "Standby broker",
                "description": br_data.get("description", "") if isinstance(br_data, dict) else "",
                "author": "Monika Core",
                "can_uninstall": False,
                "can_toggle": True,
            }

    # Schedulers
    for sid, sdata in settings_plugins.get("schedulers", {}).items():
        if sid not in results:
            en = sdata.get("enabled", True) if isinstance(sdata, dict) else bool(sdata)
            results[sid] = {
                "id": sid,
                "name": sid.replace("_", " ").title(),
                "category": "scheduler",
                "version": "1.0.0",
                "origin": "builtin",
                "enabled": en,
                "status": "ACTIVE" if en else "DISABLED",
                "status_message": "",
                "description": f"Background scheduler task: {sid}",
                "author": "Monika Core",
                "can_uninstall": False,
                "can_toggle": True,
            }

    # Risk Rules
    rr_cfg = settings_plugins.get("risk_rules", {}).get("modular_rules", {})
    for rid, rdata in rr_cfg.items():
        if rid not in results:
            en = rdata.get("enabled", True) if isinstance(rdata, dict) else bool(rdata)
            results[rid] = {
                "id": rid,
                "name": rid.replace("_", " ").title(),
                "category": "risk_rule",
                "version": "1.0.0",
                "origin": "builtin",
                "enabled": en,
                "status": "ACTIVE" if en else "DISABLED",
                "status_message": "",
                "description": f"Modular risk rule: {rid}",
                "author": "Monika Core",
                "can_uninstall": False,
                "can_toggle": True,
            }

    # Data Sources
    for ds_id, ds_data in settings_plugins.get("data_sources", {}).items():
        if ds_id not in results:
            en = ds_data.get("enabled", True) if isinstance(ds_data, dict) else bool(ds_data)
            results[ds_id] = {
                "id": ds_id,
                "name": ds_id.title(),
                "category": "data_source",
                "version": "1.0.0",
                "origin": "builtin",
                "enabled": en,
                "status": "ACTIVE" if en else "DISABLED",
                "status_message": "",
                "description": f"Market & macroeconomic scraper: {ds_id}",
                "author": "Monika Core",
                "can_uninstall": False,
                "can_toggle": True,
            }

    # Notifications
    for nt_id, nt_data in settings_plugins.get("notifications", {}).items():
        if nt_id not in results:
            en = nt_data.get("enabled", True) if isinstance(nt_data, dict) else bool(nt_data)
            results[nt_id] = {
                "id": nt_id,
                "name": nt_id.title(),
                "category": "notification",
                "version": "1.0.0",
                "origin": "builtin",
                "enabled": en,
                "status": "ACTIVE" if en else "DISABLED",
                "status_message": "",
                "description": f"Event and trade notification adapter: {nt_id}",
                "author": "Monika Core",
                "can_uninstall": False,
                "can_toggle": True,
            }

    # Return sorted by category then name
    return sorted(list(results.values()), key=lambda x: (x["category"], x["name"]))
