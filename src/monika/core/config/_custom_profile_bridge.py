"""Bridge helpers integrating validated custom strategy profiles into StrategyProfileService."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from monika.core.config.custom_strategy_profiles import CustomStrategyProfileSpec, load_custom_profiles

if TYPE_CHECKING:
    from monika.core.config.strategy_profiles import StrategyProfileSpec


def _normalize_profile_key(name: str) -> str:
    return (name or "").strip().lower().replace("-", "_").replace(" ", "_")


def custom_spec_to_profile_spec(
    custom: CustomStrategyProfileSpec,
    spec_cls: type[StrategyProfileSpec],
) -> StrategyProfileSpec:
    """Convert a CustomStrategyProfileSpec into a StrategyProfileSpec."""
    risk_copy = copy.deepcopy(custom.risk)
    if "max_risk_percent_per_trade" in risk_copy:
        risk_copy.setdefault("risk_percent_per_trade", risk_copy.pop("max_risk_percent_per_trade"))
    return spec_cls(
        profile_id=custom.profile_id,
        label=custom.label,
        short_name=custom.short_name,
        description=custom.description,
        decision_mode=custom.decision_mode,
        expected_trades_per_year=custom.expected_trades_per_year,
        expected_win_rate_pct=custom.expected_win_rate_pct,
        expected_cagr_pct=custom.expected_cagr_pct,
        expected_max_dd_pct=custom.expected_max_dd_pct,
        risk=risk_copy,
        strategies=copy.deepcopy(custom.strategies),
        asset_universe=list(custom.asset_universe),
        quant_universe_file=None,
        aliases=tuple(custom.aliases),
        auto_execute_min_confluence=custom.auto_execute_min_confluence,
        ai_engine=custom.ai_engine,
        is_custom=True,
        custom_strategy_ids=tuple(custom.custom_strategy_ids),
        custom_profile_certification_hmac=custom.statistical_certification.certification_hmac,
    )


def load_custom_profile_map(
    spec_cls: type[StrategyProfileSpec],
    builtin_aliases: Mapping[str, str],
) -> tuple[dict[str, StrategyProfileSpec], dict[str, str]]:
    """Load custom profiles from disk and build converted specs plus non-colliding alias map."""
    raw_custom = load_custom_profiles()
    specs: dict[str, StrategyProfileSpec] = {}
    aliases: dict[str, str] = {}
    for pid, cspec in raw_custom.items():
        converted = custom_spec_to_profile_spec(cspec, spec_cls)
        specs[pid] = converted
        norm_pid = _normalize_profile_key(pid)
        if norm_pid not in builtin_aliases:
            aliases[norm_pid] = pid
        for alias in converted.aliases:
            norm_alias = _normalize_profile_key(alias)
            if norm_alias and norm_alias not in builtin_aliases and norm_alias not in aliases:
                aliases[norm_alias] = pid
    return specs, aliases


def resolve_profile_id_with_custom(
    name: str,
    builtin_profiles: Mapping[str, StrategyProfileSpec],
    builtin_aliases: Mapping[str, str],
    spec_cls: type[StrategyProfileSpec],
) -> str:
    """Resolve built-in or custom profile ID / alias into canonical profile_id."""
    clean = _normalize_profile_key(name)
    if clean in builtin_aliases:
        return builtin_aliases[clean]
    custom_specs, custom_aliases = load_custom_profile_map(spec_cls, builtin_aliases)
    if clean in custom_aliases:
        return custom_aliases[clean]
    valid = ", ".join([*builtin_profiles.keys(), *sorted(custom_specs.keys())])
    raise ValueError(f"Unknown strategy profile '{name}'. Valid profiles: {valid}")


def get_profile_with_custom(
    name: str,
    builtin_profiles: Mapping[str, StrategyProfileSpec],
    builtin_aliases: Mapping[str, str],
    spec_cls: type[StrategyProfileSpec],
) -> StrategyProfileSpec:
    """Return StrategyProfileSpec for a built-in or custom profile ID / alias."""
    clean = _normalize_profile_key(name)
    if clean in builtin_aliases:
        return builtin_profiles[builtin_aliases[clean]]
    custom_specs, custom_aliases = load_custom_profile_map(spec_cls, builtin_aliases)
    if clean in custom_aliases:
        return custom_specs[custom_aliases[clean]]
    valid = ", ".join([*builtin_profiles.keys(), *sorted(custom_specs.keys())])
    raise ValueError(f"Unknown strategy profile '{name}'. Valid profiles: {valid}")


_BUILTIN_PROFILE_ORDER = ("penta_multi_asset", "hyper_fortress_9")


def list_profiles_with_custom(
    builtin_profiles: Mapping[str, StrategyProfileSpec],
    builtin_aliases: Mapping[str, str],
    spec_cls: type[StrategyProfileSpec],
) -> list[StrategyProfileSpec]:
    """Return ordered built-in profiles followed by sorted custom profiles."""
    builtin_ordered = [builtin_profiles[k] for k in _BUILTIN_PROFILE_ORDER]
    custom_specs, _ = load_custom_profile_map(spec_cls, builtin_aliases)
    return [*builtin_ordered, *[custom_specs[k] for k in sorted(custom_specs)]]


def get_custom_graduation_strategy_ids(active_prof: str, decision_mode: str) -> list[str]:
    """Return graduation strategy IDs for an active custom profile."""
    if decision_mode == "ai_only":
        return []
    custom_spec = load_custom_profiles().get(active_prof)
    if custom_spec is None:
        return []
    ids: list[str] = []
    for sid, scfg in custom_spec.strategies.items():
        if isinstance(scfg, dict) and scfg.get("enabled", False):
            ids.append(sid)
    ids.extend(custom_spec.custom_strategy_ids)
    return ids


def record_previous_profile_if_changed(
    existing: Mapping[str, Any],
    patch_trading: dict[str, Any],
    merged_trading: dict[str, Any],
    new_profile_id: str,
) -> None:
    """Record previous_strategy_profile and previous_decision_mode before overwriting."""
    from monika.core.config._profile_mode_preserve import (
        normalize_decision_mode,
        record_previous_decision_mode,
    )

    existing_trading = existing.get("trading")
    if isinstance(existing_trading, Mapping):
        prev_raw = existing_trading.get("strategy_profile")
        if isinstance(prev_raw, str):
            prev_clean = prev_raw.strip().lower()
            if prev_clean and prev_clean != new_profile_id:
                patch_trading["previous_strategy_profile"] = prev_clean
                merged_trading["previous_strategy_profile"] = prev_clean

    prev_dm = record_previous_decision_mode(
        existing,
        merged_trading,
        new_mode=normalize_decision_mode(patch_trading.get("decision_mode")),
    )
    if prev_dm is not None:
        patch_trading["previous_decision_mode"] = prev_dm


def apply_mode_aware_paper_preservation(
    existing: Mapping[str, Any],
    patch: dict[str, Any],
    merged: dict[str, Any],
    merged_trading: dict[str, Any],
    *,
    is_custom: bool,
    preserve_paper_trading: bool,
    preserve_live_if_graduated: bool,
    account_fr53_graduated: bool,
    certification_verified: bool,
) -> None:
    """Enforce fail-closed canonical root paper_trading preservation when applying a profile."""
    if not preserve_paper_trading:
        return

    raw_pt = existing.get("paper_trading")
    if raw_pt is not None and not isinstance(raw_pt, Mapping):
        merged["paper_trading"] = raw_pt
        return

    from monika.core.config.trading_mode import resolve_trading_mode

    mode_spec = resolve_trading_mode(existing)
    existing_is_live = not mode_spec.is_paper
    canonical_pt = mode_spec.to_config_dict()

    merged_trading.pop("paper_trading", None)
    patch_trading = patch.get("trading")
    if isinstance(patch_trading, dict):
        patch_trading.pop("paper_trading", None)

    if existing_is_live:
        keep_live = (not is_custom) or (
            preserve_live_if_graduated and account_fr53_graduated and certification_verified
        )
        if not keep_live:
            forced_paper = {**canonical_pt, "enabled": True}
            merged["paper_trading"] = forced_paper
            patch["paper_trading"] = copy.deepcopy(forced_paper)
            return

    merged["paper_trading"] = copy.deepcopy(canonical_pt)
    if existing.get("paper_trading") is None:
        patch["paper_trading"] = copy.deepcopy(canonical_pt)


def read_previous_profile_for_rollback(resolved_path: Path) -> str:
    """Read trading.previous_strategy_profile from settings YAML or raise ValueError fail-closed."""
    import yaml

    if not resolved_path.exists():
        raise ValueError(f"Settings file not found for rollback: {resolved_path}")
    with open(resolved_path, encoding="utf-8") as f:
        loaded = yaml.safe_load(f)
    if not isinstance(loaded, dict):
        raise ValueError("No previous strategy profile recorded for rollback")
    trading = loaded.get("trading")
    if not isinstance(trading, dict):
        raise ValueError("No previous strategy profile recorded for rollback")
    prev = trading.get("previous_strategy_profile")
    if not isinstance(prev, str) or not prev.strip():
        raise ValueError("No previous strategy profile recorded for rollback")
    return prev.strip().lower()


def read_previous_decision_mode_for_rollback(resolved_path: Path) -> str | None:
    """Read decision_mode to restore on rollback from settings YAML, or None when absent."""
    import yaml

    from monika.core.config._profile_mode_preserve import resolve_rollback_decision_mode

    if not resolved_path.exists():
        return None
    with open(resolved_path, encoding="utf-8") as f:
        loaded = yaml.safe_load(f)
    if not isinstance(loaded, Mapping):
        return None
    return resolve_rollback_decision_mode(loaded)
