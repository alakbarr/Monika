"""Canonical risk-contract defaults shared by code and ``settings.example.yaml``.

Keeping these values in one module prevents the prompt, validation, and execution
layers from silently drifting apart when a setting is missing.
"""

import math
from typing import Any

_RISK_ALIAS_GROUPS: tuple[tuple[str, tuple[str, ...], float, float], ...] = (
    (
        "risk_percent_per_trade",
        ("max_risk_per_trade_percent", "risk_per_trade_pct", "max_risk_per_trade_pct"),
        0.1,
        5.0,
    ),
    ("max_daily_drawdown_percent", ("daily_drawdown_limit",), 0.5, 15.0),
)


def _parse_optional_risk_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except TypeError, ValueError:
        return None


def coalesce_risk_alias_mapping(data: Any) -> Any:
    """Resolve legacy risk/drawdown alias keys fail-closed before Pydantic extra='forbid' validation."""
    if not isinstance(data, dict):
        return data
    out = dict(data)
    for canonical, aliases, min_b, max_b in _RISK_ALIAS_GROUPS:
        present_vals: list[float] = []
        if canonical in out:
            parsed_canonical = _parse_optional_risk_float(out.get(canonical))
            if parsed_canonical is not None:
                present_vals.append(parsed_canonical)
        has_alias = False
        for alias in aliases:
            if alias not in out:
                continue
            has_alias = True
            raw_alias = out.pop(alias)
            parsed_alias = _parse_optional_risk_float(raw_alias)
            if parsed_alias is not None:
                present_vals.append(parsed_alias)
            elif canonical not in out:
                out[canonical] = raw_alias
        if has_alias and len(present_vals) >= 2:
            invalid_val = next((v for v in present_vals if not math.isfinite(v) or v < min_b or v > max_b), None)
            # Enforce the stricter valid bound; never mask an out-of-range/NaN alias behind a valid sibling.
            out[canonical] = invalid_val if invalid_val is not None else min(present_vals)
        elif has_alias and present_vals and (canonical not in out or out[canonical] is None):
            out[canonical] = present_vals[0]
    return out


DEFAULT_MIN_RR_RATIO: float = 1.5
DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT: float = 4.0
DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT: float = 10.0
DEFAULT_CORE_CONFLUENCE_SCORE: int = 14
DEFAULT_MAX_CONFLUENCE_SCORE: int = 20
DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE: int = 14
DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE: float = 0.60
DEFAULT_MIN_VERIFIABLE_CONFLUENCE: int = 4
DEFAULT_AI_RISK_MULTIPLIER: float = 1.0
DEFAULT_ALLOW_HEDGING: bool = False
DEFAULT_INTRADAY_MAX_SL_ADR_PCT: float = 0.75
DEFAULT_INTRADAY_TP_MIN_ADR_PCT: float = 0.40
DEFAULT_INTRADAY_TP_MAX_ADR_PCT: float = 0.90
DEFAULT_MAX_SCORE_DISCREPANCY_ALLOWED: int = 3
DEFAULT_DEALING_RANGE_PREMIUM: float = 0.65
DEFAULT_DEALING_RANGE_DISCOUNT: float = 0.35
DEFAULT_VIX_THRESHOLDS: dict[str, int] = {
    "normal": 20,
    "caution": 25,
    "defensive": 30,
    "pause": 40,
}


def _merge_config_dicts(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = dict(base)
    for key, val in override.items():
        cur = merged.get(key)
        if isinstance(val, dict) and isinstance(cur, dict):
            merged[key] = _merge_config_dicts(cur, val)
        else:
            merged[key] = val
    return merged


def get_timesfm_config(settings: dict[str, Any] | None) -> dict[str, Any]:
    """Return normalized TimesFM configuration supporting both `timesfm` and `trading.timesfm`."""
    if not isinstance(settings, dict):
        return {}

    trading_cfg = settings.get("trading")
    trading_tfm = trading_cfg.get("timesfm") if isinstance(trading_cfg, dict) else None
    root_tfm = settings.get("timesfm")

    merged: dict[str, Any] = {}
    if isinstance(trading_tfm, dict):
        merged = _merge_config_dicts(merged, trading_tfm)
    if isinstance(root_tfm, dict):
        merged = _merge_config_dicts(merged, root_tfm)
    return merged


__all__ = [
    "DEFAULT_MIN_RR_RATIO",
    "DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT",
    "DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT",
    "DEFAULT_CORE_CONFLUENCE_SCORE",
    "DEFAULT_MAX_CONFLUENCE_SCORE",
    "DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE",
    "DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE",
    "DEFAULT_MIN_VERIFIABLE_CONFLUENCE",
    "DEFAULT_AI_RISK_MULTIPLIER",
    "DEFAULT_ALLOW_HEDGING",
    "DEFAULT_VIX_THRESHOLDS",
    "DEFAULT_INTRADAY_MAX_SL_ADR_PCT",
    "DEFAULT_INTRADAY_TP_MIN_ADR_PCT",
    "DEFAULT_INTRADAY_TP_MAX_ADR_PCT",
    "DEFAULT_MAX_SCORE_DISCREPANCY_ALLOWED",
    "DEFAULT_DEALING_RANGE_PREMIUM",
    "DEFAULT_DEALING_RANGE_DISCOUNT",
    "coalesce_risk_alias_mapping",
    "get_timesfm_config",
]
