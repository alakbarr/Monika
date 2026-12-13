"""Normalized config section resolution helpers re-exported by `monika.core.config.settings`."""

from __future__ import annotations

from collections.abc import Mapping
import os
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


def is_explicit_paper_mode(settings: Mapping[str, Any] | None) -> bool:
    """Return True only when settings explicitly specify paper_trading enabled state."""
    if not isinstance(settings, Mapping):
        return False
    tr_cfg = settings.get("trading")
    tr_pt = tr_cfg.get("paper_trading") if isinstance(tr_cfg, Mapping) else None
    if isinstance(tr_pt, bool):
        return tr_pt
    if isinstance(tr_pt, Mapping) and "enabled" in tr_pt and tr_pt.get("enabled") is not None:
        return bool(tr_pt.get("enabled"))
    root_pt = settings.get("paper_trading")
    if isinstance(root_pt, bool):
        return root_pt
    if isinstance(root_pt, Mapping) and "enabled" in root_pt and root_pt.get("enabled") is not None:
        return bool(root_pt.get("enabled"))
    return False


def is_live_broker_account_payload(account_info: object) -> bool:
    """Return True when an account dict carries live broker metadata without paper markers."""
    if not isinstance(account_info, Mapping):
        return False
    if bool(account_info.get("is_paper", False)) or account_info.get("mode") == "paper_trading":
        return False
    if account_info.get("is_paper") is False:
        return True
    return any(k in account_info for k in ("server", "login", "trade_mode", "company", "broker"))


def resolve_mt5_config(settings: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return normalized MT5 config preferring `trading.mt5` over legacy root `mt5`."""
    if not isinstance(settings, Mapping):
        return {}
    tr = settings.get("trading")
    tr_mt5 = tr.get("mt5") if isinstance(tr, Mapping) else None
    if isinstance(tr_mt5, Mapping) and tr_mt5:
        return dict(tr_mt5)
    root_mt5 = settings.get("mt5")
    return dict(root_mt5) if isinstance(root_mt5, Mapping) else {}


def resolve_mt5_magic(settings: Mapping[str, Any] | None, *, default: int | None = 20250101) -> int | None:
    """Resolve canonical MT5 EA magic number across config sections and MT5_MAGIC_NUMBER."""
    mt5_cfg = resolve_mt5_config(settings)
    exec_cfg = settings.get("execution") if isinstance(settings, Mapping) else None
    candidates: tuple[Any, ...] = (
        mt5_cfg.get("magic_number"),
        mt5_cfg.get("magic"),
        exec_cfg.get("magic_number") if isinstance(exec_cfg, Mapping) else None,
        os.getenv("MT5_MAGIC_NUMBER"),
    )
    for raw in candidates:
        if raw is None or isinstance(raw, bool):
            continue
        raw_str = str(raw).strip()
        if not raw_str:
            continue
        try:
            return int(raw_str)
        except ValueError:
            continue
    return default
