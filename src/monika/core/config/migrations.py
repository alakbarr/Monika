"""
Configuration schema versioning and forward-compatible migration engine.
Single Source of Truth for settings.yaml schema migrations.
"""

from __future__ import annotations

import copy
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any, Union

import yaml

logger = logging.getLogger("TradingAgent.Config.Migrations")

CURRENT_CONFIG_VERSION = 3
SUPPORT_FLOOR_VERSION = 1

DEFAULT_SUBSETS: dict[str, Any] = {
    "_config_version": CURRENT_CONFIG_VERSION,
    "execution": {
        "adapter_type": "live",
        "remote_gateway_url": "http://127.0.0.1:8080",
    },
    "paper_trading": {
        "enabled": True,
        "initial_balance": 10000.0,
        "min_trades_for_live": 50,
        "min_win_rate_for_live": 0.55,
    },
    "harness": {
        "compaction_cooldown_seconds": 120.0,
        "max_context_chars": 100000,
        "retain_recent_turns": 2,
    },
    "benchmark": {
        "max_drift_pct": 15.0,
    },
    "security": {
        "quarantine_days": 30,
        "prompt_injection_threshold": 0.85,
        "ssrf_allowed_ports": [80, 443],
        "denial_breaker_threshold": 5,
        "audit_logging": True,
    },
}

MIGRATION_REGISTRY: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}


def register_migration(version: int):
    """Decorator to register a migration function for a specific target version."""

    def decorator(fn: Callable[[dict[str, Any]], dict[str, Any]]):
        MIGRATION_REGISTRY[version] = fn
        return fn

    return decorator


def get_config_version(config: dict[str, Any]) -> int:
    """Returns the integer schema version of the config dictionary."""
    if not isinstance(config, dict):
        return 0
    return int(config.get("_config_version", 0))


def require_parseable_config(path: Union[str, Path]) -> None:
    """
    Fail-closed validation: verify that the configuration file exists and has valid YAML syntax
    before the agent initializes execution loops.
    """
    target = Path(path).resolve()
    if not target.exists():
        raise SystemExit(f"[FATAL] Configuration file not found: {target}")

    try:
        raw_text = target.read_text(encoding="utf-8")
        parsed = yaml.safe_load(raw_text)
        if not isinstance(parsed, dict):
            raise ValueError(f"Root YAML element must be a dictionary, got {type(parsed).__name__}")
    except Exception as exc:
        logger.critical(f"Fail-closed: configuration at {target} is unparseable: {exc}")
        raise SystemExit(
            f"\n[FATAL] Configuration file has syntax or parse errors: {target}\n"
            f"Details: {exc}\n"
            "Aborting startup to prevent running with unintended or corrupted defaults.\n"
        ) from exc


def _cleanup_legacy_keys(settings: dict[str, Any]) -> list[str]:
    """Translate or remove deprecated YAML keys so strict Pydantic validation passes."""
    cleaned: list[str] = []

    if "token_budget" in settings:
        tb = settings.pop("token_budget")
        if isinstance(tb, dict):
            ct = settings.setdefault("cost_tracking", {})
            if isinstance(ct, dict):
                key_map = {
                    "monthly_limit_usd": "monthly_budget_usd",
                    "daily_limit_usd": "daily_budget_usd",
                    "warning_threshold_pct": "alert_threshold_pct",
                }
                for old_k, new_k in key_map.items():
                    if old_k in tb and new_k not in ct:
                        ct[new_k] = tb[old_k]
        cleaned.append("Removed deprecated 'token_budget' section (translated into 'cost_tracking')")

    if "learning_loop" in settings:
        settings.pop("learning_loop", None)
        cleaned.append("Removed deprecated 'learning_loop' section")

    exec_sec = settings.get("execution")
    if isinstance(exec_sec, dict):
        for dead_key in ("broker",):
            if dead_key in exec_sec:
                exec_sec.pop(dead_key, None)
                cleaned.append(f"Removed deprecated 'execution.{dead_key}'")

    tg_sec = settings.get("telegram")
    if isinstance(tg_sec, dict) and "notification_events" in tg_sec:
        tg_sec.pop("notification_events", None)
        cleaned.append("Removed deprecated 'telegram.notification_events'")

    harness_sec = settings.get("harness")
    if isinstance(harness_sec, dict):
        for dead_key in ("enable_legacy_turn6_tool_stubbing", "enable_prefetch_distillation"):
            if dead_key in harness_sec:
                harness_sec.pop(dead_key, None)
                cleaned.append(f"Removed deprecated 'harness.{dead_key}'")

    # Normalize legacy risk.max_drawdown_pct alias into max_daily_drawdown_percent
    risk_containers: list[tuple[str, dict[str, Any]]] = []
    if isinstance(settings.get("risk"), dict):
        risk_containers.append(("risk", settings["risk"]))
    trading_sec = settings.get("trading")
    if isinstance(trading_sec, dict) and isinstance(trading_sec.get("risk"), dict):
        risk_containers.append(("trading.risk", trading_sec["risk"]))

    for label, risk_dict in risk_containers:
        if "max_drawdown_pct" in risk_dict:
            legacy_dd = risk_dict.pop("max_drawdown_pct")
            if legacy_dd is not None and "max_daily_drawdown_percent" not in risk_dict:
                risk_dict["max_daily_drawdown_percent"] = legacy_dd
            if legacy_dd is not None and "daily_drawdown_limit" not in risk_dict:
                risk_dict["daily_drawdown_limit"] = legacy_dd
            cleaned.append(f"Migrated '{label}.max_drawdown_pct' -> '{label}.max_daily_drawdown_percent'")
        if "max_weekly_drawdown_pct" in risk_dict:
            legacy_weekly = risk_dict.pop("max_weekly_drawdown_pct")
            if legacy_weekly is not None and "max_weekly_drawdown_percent" not in risk_dict:
                risk_dict["max_weekly_drawdown_percent"] = legacy_weekly
            cleaned.append(f"Migrated '{label}.max_weekly_drawdown_pct' -> '{label}.max_weekly_drawdown_percent'")
        if "max_lot_size" in risk_dict:
            legacy_lot = risk_dict.pop("max_lot_size")
            if legacy_lot is not None and "max_lot_per_symbol" not in risk_dict:
                risk_dict["max_lot_per_symbol"] = legacy_lot
            cleaned.append(f"Migrated '{label}.max_lot_size' -> '{label}.max_lot_per_symbol'")

    llm_sec = settings.get("llm")
    if isinstance(llm_sec, dict) and isinstance(llm_sec.get("task_roles"), dict):
        from monika.core.config.role_profiles import normalize_task_roles_dict

        cleaned.extend(normalize_task_roles_dict(llm_sec["task_roles"], pop_legacy=True))

    bench_sec = settings.get("benchmark")
    if isinstance(bench_sec, dict) and isinstance(bench_sec.get("tiers"), dict):
        from monika.core.config.role_profiles import LEGACY_ROLE_ALIASES

        tiers_dict = bench_sec["tiers"]
        if "system_one" in tiers_dict:
            legacy_tier = tiers_dict.pop("system_one")
            if "decision_model" not in tiers_dict:
                tiers_dict["decision_model"] = legacy_tier
                cleaned.append("Migrated 'benchmark.tiers.system_one' -> 'benchmark.tiers.decision_model'")
            else:
                cleaned.append("Removed redundant legacy 'benchmark.tiers.system_one'")
        for tier_name, tier_cfg in tiers_dict.items():
            if isinstance(tier_cfg, dict) and isinstance(tier_cfg.get("target_tasks"), list):
                orig_tasks = tier_cfg["target_tasks"]
                new_tasks = list(dict.fromkeys(LEGACY_ROLE_ALIASES.get(str(t), str(t)) for t in orig_tasks))
                if new_tasks != orig_tasks:
                    tier_cfg["target_tasks"] = new_tasks
                    cleaned.append(f"Normalized legacy task IDs in 'benchmark.tiers.{tier_name}.target_tasks'")

    return cleaned


def _apply_v1_to_v2(cfg: dict[str, Any]) -> dict[str, Any]:
    """Applies schema updates from v1 to v2."""
    settings = copy.deepcopy(cfg)
    v2_subsets = ["execution", "paper_trading"]
    for section in v2_subsets:
        default_vals = DEFAULT_SUBSETS.get(section, {})
        if section not in settings:
            settings[section] = copy.deepcopy(default_vals)
        elif isinstance(default_vals, dict) and isinstance(settings[section], dict):
            for k, v in default_vals.items():
                if k not in settings[section]:
                    settings[section][k] = copy.deepcopy(v)
    settings["_config_version"] = 2
    return settings


def _apply_v2_to_v3(cfg: dict[str, Any]) -> dict[str, Any]:
    """Applies schema updates from v2 to v3."""
    settings = copy.deepcopy(cfg)
    v3_subsets = ["harness", "benchmark", "security"]
    for section in v3_subsets:
        default_vals = DEFAULT_SUBSETS.get(section, {})
        if section not in settings:
            settings[section] = copy.deepcopy(default_vals)
        elif isinstance(default_vals, dict) and isinstance(settings[section], dict):
            for k, v in default_vals.items():
                if k not in settings[section]:
                    settings[section][k] = copy.deepcopy(v)
    settings["_config_version"] = 3
    return settings


MIGRATION_REGISTRY[2] = _apply_v1_to_v2
MIGRATION_REGISTRY[3] = _apply_v2_to_v3


def migrate_settings(raw_settings: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """
    Applies schema migrations to in-memory settings dictionary.

    Returns:
        (migrated_settings, list_of_applied_migrations)
    """
    settings = copy.deepcopy(raw_settings)
    applied: list[str] = []

    version = settings.get("_config_version", 1)

    if version < 2:
        v2_subsets = ["execution", "paper_trading"]
        for section in v2_subsets:
            default_vals = DEFAULT_SUBSETS.get(section, {})
            if section not in settings:
                settings[section] = copy.deepcopy(default_vals)
                applied.append(f"Added missing section '{section}' with default schema")
            elif isinstance(default_vals, dict) and isinstance(settings[section], dict):
                for k, v in default_vals.items():
                    if k not in settings[section]:
                        settings[section][k] = copy.deepcopy(v)
                        applied.append(f"Added missing key '{section}.{k}'")
        settings["_config_version"] = 2
        applied.append("Upgraded config version to 2")
        version = 2

    if version < 3:
        v3_subsets = ["harness", "benchmark", "security"]
        for section in v3_subsets:
            default_vals = DEFAULT_SUBSETS.get(section, {})
            if section not in settings:
                settings[section] = copy.deepcopy(default_vals)
                applied.append(f"Added missing section '{section}' with default schema")
            elif isinstance(default_vals, dict) and isinstance(settings[section], dict):
                for k, v in default_vals.items():
                    if k not in settings[section]:
                        settings[section][k] = copy.deepcopy(v)
                        applied.append(f"Added missing key '{section}.{k}'")
        settings["_config_version"] = 3
        applied.append("Upgraded config version to 3")
        version = 3

    applied.extend(_cleanup_legacy_keys(settings))
    return settings, applied


def migrate_config(config: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """
    Evaluates config schema version and applies sequential migrations up to CURRENT_CONFIG_VERSION.
    Returns (migrated_config_dict, was_modified).
    """
    if not isinstance(config, dict):
        return config, False

    current_ver = get_config_version(config)

    # Baseline legacy config (no _config_version) -> assign current baseline version and backfill required defaults
    if current_ver == 0:
        migrated, _ = migrate_settings(config)
        migrated["_config_version"] = CURRENT_CONFIG_VERSION
        return migrated, True

    if current_ver < SUPPORT_FLOOR_VERSION:
        raise ValueError(
            f"Config schema version {current_ver} is below minimum supported floor {SUPPORT_FLOOR_VERSION}. "
            "Please regenerate or manually update config."
        )

    if current_ver > CURRENT_CONFIG_VERSION:
        logger.warning(
            f"Config version {current_ver} is newer than software version {CURRENT_CONFIG_VERSION}. "
            "Running without schema modifications."
        )
        return config, False

    was_migrated = False
    migrated_cfg = copy.deepcopy(config)

    while current_ver < CURRENT_CONFIG_VERSION:
        next_ver = current_ver + 1
        if next_ver in MIGRATION_REGISTRY:
            logger.info(f"Applying config migration v{current_ver} -> v{next_ver}")
            migrated_cfg = MIGRATION_REGISTRY[next_ver](migrated_cfg)
        migrated_cfg["_config_version"] = next_ver
        current_ver = next_ver
        was_migrated = True

    cleaned = _cleanup_legacy_keys(migrated_cfg)
    if cleaned:
        was_migrated = True

    return migrated_cfg, was_migrated


__all__ = [
    "CURRENT_CONFIG_VERSION",
    "SUPPORT_FLOOR_VERSION",
    "register_migration",
    "get_config_version",
    "require_parseable_config",
    "migrate_config",
    "migrate_settings",
    "DEFAULT_SUBSETS",
]
