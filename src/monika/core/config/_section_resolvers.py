"""Normalized config section resolution helpers re-exported by `monika.core.config.settings`."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _merge_maps(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, Mapping) and isinstance(out.get(k), Mapping):
            out[k] = _merge_maps(dict(out[k]), v)
        else:
            out[k] = dict(v) if isinstance(v, Mapping) else v
    return out


def get_analysis_config(settings: Mapping[str, Any] | None) -> dict[str, Any]:
    """Merge legacy `claude` section (base) with canonical `analysis` section (override)."""
    if not isinstance(settings, Mapping):
        return {}
    legacy_claude = settings.get("claude")
    analysis_sec = settings.get("analysis")
    merged: dict[str, Any] = {}
    if isinstance(legacy_claude, Mapping):
        merged = _merge_maps(merged, legacy_claude)
    if isinstance(analysis_sec, Mapping):
        merged = _merge_maps(merged, analysis_sec)
    return merged


def get_edge_strategy_config(settings: Mapping[str, Any] | None, strategy_id: str) -> dict[str, Any]:
    """Resolve per-strategy config merging legacy `edge_strategy.<id>` under canonical `edge_strategy.strategies.<id>`."""
    if not isinstance(settings, Mapping):
        return {}
    trading_sec = settings.get("trading")
    if not isinstance(trading_sec, Mapping):
        return {}
    edge_root = trading_sec.get("edge_strategy")
    if not isinstance(edge_root, Mapping):
        return {}
    merged: dict[str, Any] = {}
    legacy = edge_root.get(strategy_id)
    if isinstance(legacy, Mapping):
        merged = _merge_maps(merged, legacy)
    nested = edge_root.get("strategies")
    if isinstance(nested, Mapping):
        strat_override = nested.get(strategy_id)
        if isinstance(strat_override, Mapping):
            merged = _merge_maps(merged, strat_override)
    return merged


def get_security_config(settings: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return normalized `security` config with fail-closed defaults."""
    defaults: dict[str, Any] = {
        "quarantine_days": 30,
        "prompt_injection_threshold": 0.85,
        "ssrf_allowed_ports": [80, 443],
        "denial_breaker_threshold": 5,
        "audit_logging": True,
    }
    if not isinstance(settings, Mapping):
        return defaults
    sec = settings.get("security")
    if isinstance(sec, Mapping):
        return _merge_maps(defaults, sec)
    return defaults
