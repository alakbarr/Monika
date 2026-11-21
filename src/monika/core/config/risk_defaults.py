"""Canonical risk-contract defaults shared by code and ``settings.example.yaml``.

Keeping these values in one module prevents the prompt, validation, and execution
layers from silently drifting apart when a setting is missing.
"""

from typing import Any

DEFAULT_MIN_RR_RATIO: float = 1.5
DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT: float = 4.0
DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT: float = 15.0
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
    "get_timesfm_config",
]
