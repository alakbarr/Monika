#!/usr/bin/env python3
"""
Audit settings YAML integrity, strict v5 schema compliance, references, and runtime keys
against config/settings.yaml (or settings.example.yaml) and config/models.seed.yaml.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

import yaml

_SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from monika.core.paths import get_repo_root

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-(?:ant-|or-v1-|proj-)?[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{30,}\b"),
    re.compile(r"\bgsk_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\btvly-[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{20,}\b"),
)


class _DuplicateKeySafeLoader(yaml.SafeLoader):
    """YAML SafeLoader that rejects duplicate keys at any mapping depth."""


def _construct_unique_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ValueError(f"Duplicate YAML key detected: {key!r}")
        mapping[key] = loader.construct_object(value_node, deep=deep)
    return mapping


_DuplicateKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


def load_yaml_no_duplicates(path: str | Path) -> dict[str, Any]:
    """Load a YAML file rejecting duplicate keys and non-dict roots."""
    raw = yaml.load(Path(path).read_text(encoding="utf-8"), Loader=_DuplicateKeySafeLoader)
    if not isinstance(raw, dict):
        raise ValueError(f"Root YAML document must be a mapping, got {type(raw).__name__}")
    return raw


def flatten_dict(d: dict[str, Any], parent_key: str = "", sep: str = ".") -> dict[str, Any]:
    items: list[tuple[str, Any]] = []
    for k, v in d.items():
        new_key = f"{parent_key}{sep}{k}" if parent_key else k
        if isinstance(v, dict):
            items.extend(flatten_dict(v, new_key, sep=sep).items())
        else:
            items.append((new_key, v))
    return dict(items)


def _check_secrets(flat: dict[str, Any], violations: list[str]) -> None:
    for key, val in flat.items():
        if not isinstance(val, str) or "${" in val:
            continue
        for pat in _SECRET_PATTERNS:
            if pat.search(val):
                violations.append(f"Hardcoded secret-like value at '{key}'")
                break


def _load_catalog_snapshot_for_audit(settings_path: str | Path) -> Any:
    from monika.core.models.store import ModelCatalogStore
    from monika.core.paths import get_models_seed_path

    s_dir = Path(settings_path).resolve().parent
    local_models = s_dir / "models.yaml"
    seed_models = get_models_seed_path()
    store = ModelCatalogStore(
        models_path=local_models if local_models.is_file() else s_dir / "nonexistent_models.yaml", seed_path=seed_models
    )
    return store.get_snapshot()


def _check_llm_and_benchmark(raw: dict[str, Any], violations: list[str], *, settings_path: str | Path) -> None:
    from monika.application.benchmark.task_specs.registry import TASKS
    from monika.core.config.role_profiles import ALL_TASK_ROLES
    from monika.core.models.resolver import is_model_compatible_with_provider, resolve_model_entry

    snap: Any = None
    local_models = Path(settings_path).resolve().parent / "models.yaml"
    if local_models.is_file():
        try:
            raw_models_doc = load_yaml_no_duplicates(local_models)
            raw_provs = raw_models_doc.get("providers") if isinstance(raw_models_doc.get("providers"), dict) else {}
            for pid, pcfg in raw_provs.items():
                if isinstance(pcfg, dict):
                    b_url = str(pcfg.get("base_url") or "")
                    if "localhost:8000" in b_url or "127.0.0.1:8000" in b_url:
                        violations.append(
                            f"Catalog provider '{pid}' base_url conflicts with Dashboard port 8000: {b_url}"
                        )
        except Exception as exc:
            violations.append(f"Model catalog parse error: {exc}")

    try:
        snap = _load_catalog_snapshot_for_audit(settings_path)
    except Exception as exc:
        detail = exc.__cause__ or exc
        violations.append(f"Model catalog integrity error: {detail}")

    if snap is not None:
        for pid, pspec in snap.provider_index.items():
            if pspec.base_url and ("localhost:8000" in pspec.base_url or "127.0.0.1:8000" in pspec.base_url):
                violations.append(
                    f"Catalog provider '{pid}' base_url conflicts with Dashboard port 8000: {pspec.base_url}"
                )

    llm = raw.get("llm")
    if isinstance(llm, dict):
        if "providers" in llm:
            violations.append("Legacy v4 'llm.providers' must not exist in settings v5 (moved to config/models.yaml)")
        if "model_catalog" in llm:
            violations.append(
                "Legacy v4 'llm.model_catalog' must not exist in settings v5 (moved to config/models.yaml)"
            )
        roles = llm.get("task_roles") if isinstance(llm.get("task_roles"), dict) else {}

        missing_roles = sorted(set(ALL_TASK_ROLES) - set(roles.keys()))
        extra_roles = sorted(set(roles.keys()) - set(ALL_TASK_ROLES))
        if missing_roles:
            violations.append(f"llm.task_roles missing canonical roles: {missing_roles}")
        if extra_roles:
            violations.append(f"llm.task_roles contains non-canonical roles: {extra_roles}")

        if snap is not None:
            for role_name, rc in roles.items():
                if not isinstance(rc, dict):
                    continue
                role_prov_map = rc.get("provider") if isinstance(rc.get("provider"), dict) else {}
                for slot, model_id in rc.items():
                    if (slot == "primary" or slot.startswith("fallback_")) and isinstance(model_id, str):
                        _, spec = resolve_model_entry(model_id, snap)
                        if spec is None:
                            violations.append(
                                f"llm.task_roles.{role_name}.{slot} references unknown model '{model_id}'"
                            )
                        elif slot in role_prov_map:
                            slot_prov = str(role_prov_map[slot])
                            if not is_model_compatible_with_provider(model_id, slot_prov, snap):
                                violations.append(
                                    f"llm.task_roles.{role_name}.provider.{slot}='{slot_prov}' "
                                    f"is incompatible with catalog model '{model_id}'"
                                )

    bench = raw.get("benchmark")
    if isinstance(bench, dict) and isinstance(bench.get("tiers"), dict):
        for tier_name, tier_cfg in bench["tiers"].items():
            if isinstance(tier_cfg, dict):
                for task_id in tier_cfg.get("target_tasks") or []:
                    if task_id not in TASKS:
                        violations.append(f"benchmark.tiers.{tier_name}.target_tasks contains unknown task '{task_id}'")


def audit_settings_integrity(
    settings_path: str | Path,
    *,
    require_paper_enabled: bool = True,
) -> list[str]:
    """Run full v5 anti-regression integrity audit on a settings YAML file. Returns list of violations."""
    from monika.core.config.migrations import CURRENT_CONFIG_VERSION, migrate_config
    from monika.core.config.schemas import CostTrackingConfig, DataRetentionDaysConfig, TradingAgentConfig

    violations: list[str] = []
    try:
        raw = load_yaml_no_duplicates(settings_path)
    except Exception as exc:
        return [f"YAML parse/duplicate-key failure: {exc}"]

    try:
        validated = TradingAgentConfig.model_validate(raw)
        if validated.model_extra:
            violations.append(f"Unexpected root model_extra keys: {sorted(validated.model_extra.keys())}")
    except Exception as exc:
        violations.append(f"TradingAgentConfig strict validation failed: {exc}")

    if isinstance(raw.get("cost_tracking"), dict):
        try:
            CostTrackingConfig.model_validate(raw["cost_tracking"])
        except Exception as exc:
            violations.append(f"CostTrackingConfig strict validation failed: {exc}")

    if isinstance(raw.get("data_retention_days"), dict):
        try:
            DataRetentionDaysConfig.model_validate(raw["data_retention_days"])
        except Exception as exc:
            violations.append(f"DataRetentionDaysConfig strict validation failed: {exc}")

    if raw.get("_config_version") != CURRENT_CONFIG_VERSION:
        violations.append(f"_config_version={raw.get('_config_version')!r} != {CURRENT_CONFIG_VERSION}")

    _, was_migrated = migrate_config(raw)
    if was_migrated:
        violations.append("migrate_config(raw) reported was_migrated=True (config is not canonical v5)")

    if isinstance(raw.get("trading"), dict) and "paper_trading" in raw["trading"]:
        violations.append("Split 'trading.paper_trading' found; consolidate under canonical root 'paper_trading'")
    if require_paper_enabled and (raw.get("paper_trading") or {}).get("enabled") is not True:
        violations.append("Root paper_trading.enabled must be true")

    dq = raw.get("data_quality")
    if isinstance(dq, dict) and isinstance(dq.get("key_data_tolerance"), dict):
        null_tols = [k for k, v in dq["key_data_tolerance"].items() if v is None]
        if null_tols:
            violations.append(f"data_quality.key_data_tolerance contains null values: {null_tols}")

    _check_llm_and_benchmark(raw, violations, settings_path=settings_path)
    _check_secrets(flatten_dict(raw), violations)
    return violations


def audit_keys(settings_path: str | Path | None = None) -> dict[str, Any]:
    base_dir = str(get_repo_root())
    if settings_path is None:
        primary = os.path.join(base_dir, "config", "settings.yaml")
        fallback = os.path.join(base_dir, "config", "settings.example.yaml")
        resolved_path = primary if os.path.exists(primary) else fallback
    else:
        resolved_path = str(settings_path)

    if not os.path.exists(resolved_path):
        print(f"settings.yaml not found at {resolved_path}")
        return {
            "settings_path": resolved_path,
            "root_keys": set(),
            "valid_keys": set(),
            "code_keys": set(),
            "missing_root": [],
        }

    with open(resolved_path, encoding="utf-8") as f:
        settings = yaml.safe_load(f) or {}

    root_keys = set(settings.keys())
    flat_settings = flatten_dict(settings)
    valid_keys = set(flat_settings.keys())
    print(
        f"Loaded {len(valid_keys)} flattened keys ({len(root_keys)} root sections) from {os.path.basename(resolved_path)}"
    )

    code_keys: set[str] = set()
    ignored_dirs = {".git", "__pycache__", "venv", ".venv", ".pytest_cache", "node_modules", "target", "runtime"}
    for root, dirs, files in os.walk(base_dir):
        dirs[:] = [d for d in dirs if d not in ignored_dirs]
        for file in files:
            if file.endswith(".py"):
                filepath = os.path.join(root, file)
                try:
                    with open(filepath, encoding="utf-8", errors="ignore") as f:
                        content = f.read()
                        matches = re.findall(
                            r'settings(?:\.get\([\'"]([a-zA-Z0-9_]+)[\'"]|\[[\'"]([a-zA-Z0-9_]+)[\'"])', content
                        )
                        for m1, m2 in matches:
                            key = m1 or m2
                            if key:
                                code_keys.add(key)
                except OSError as exc:
                    print(f"[Notice] Skipped unreadable file {filepath}: {exc}")

    missing_root = [k for k in sorted(code_keys) if k not in root_keys]
    print(f"Found {len(code_keys)} unique root keys queried in python files.")
    if missing_root:
        print(
            f"Notice: {len(missing_root)} keys queried that are not top-level sections in {os.path.basename(resolved_path)}: {missing_root[:10]}..."
        )
    else:
        print(f"All queried root settings keys found in {os.path.basename(resolved_path)}.")

    return {
        "settings_path": resolved_path,
        "root_keys": root_keys,
        "valid_keys": valid_keys,
        "code_keys": code_keys,
        "missing_root": missing_root,
    }


__all__ = ["audit_keys", "audit_settings_integrity", "flatten_dict", "load_yaml_no_duplicates"]

if __name__ == "__main__":
    audit_keys()
