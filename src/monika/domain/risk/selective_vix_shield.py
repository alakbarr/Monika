"""Pure domain evaluation of the selective VIX/VIX3M term-structure risk shield."""

from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any

DEFAULT_SHIELDED_STRATEGIES: frozenset[str] = frozenset(
    {
        "connors_rsi2_equity",
        "index_ibs_pullback",
        "equity_intraday_gap_fade",
    }
)


def extract_selective_vix_shield_config(risk_cfg: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Normalize ``trading.risk.selective_vix_shield`` from dict or Pydantic model into a plain dict."""
    if not isinstance(risk_cfg, Mapping):
        return None
    raw = risk_cfg.get("selective_vix_shield")
    if raw is None:
        return None
    if hasattr(raw, "model_dump"):
        dumped = raw.model_dump()
        return dumped if isinstance(dumped, dict) else None
    if isinstance(raw, Mapping):
        return dict(raw)
    return None


def is_strategy_vix_shielded(strategy_id: str | None, cfg: Mapping[str, Any] | None) -> bool:
    """Return True only when shield is enabled and ``strategy_id`` belongs to the active shielded set."""
    if not isinstance(cfg, Mapping) or not bool(cfg.get("enabled", False)) or not strategy_id:
        return False
    raw_list = cfg.get("shielded_strategies")
    active_set = DEFAULT_SHIELDED_STRATEGIES if raw_list is None else frozenset(str(s) for s in raw_list)
    return str(strategy_id) in active_set


def evaluate_selective_vix_shield(
    *,
    strategy_id: str | None,
    vix: float | None,
    vix3m: float | None,
    trading_days_age: int | None,
    cfg: Mapping[str, Any] | None,
) -> tuple[float, str]:
    """Return ``(multiplier, reason)`` for selective VIX/VIX3M backwardation protection."""
    if not isinstance(cfg, Mapping) or not is_strategy_vix_shielded(strategy_id, cfg):
        return 1.0, "shield_exempt"
    max_stale = int(cfg.get("max_trading_days_stale", 4))
    stale_mult = float(cfg.get("stale_fallback_mult", 0.75))
    mild_ratio = float(cfg.get("mild_ratio", 1.02))
    mild_mult = float(cfg.get("mild_mult", 0.75))
    severe_ratio = float(cfg.get("severe_ratio", 1.12))
    severe_mult = float(cfg.get("severe_mult", 0.45))

    if (
        vix is None
        or vix3m is None
        or isinstance(vix, bool)
        or isinstance(vix3m, bool)
        or not math.isfinite(float(vix))
        or not math.isfinite(float(vix3m))
        or float(vix) <= 0.0
        or float(vix3m) <= 0.0
        or trading_days_age is None
        or isinstance(trading_days_age, bool)
        or trading_days_age < 0
        or trading_days_age > max_stale
    ):
        return stale_mult, "vix3m_stale_defensive"

    ratio = float(vix) / float(vix3m)
    if ratio >= severe_ratio:
        return severe_mult, "vix_severe_backwardation"
    if ratio >= mild_ratio:
        return mild_mult, "vix_mild_backwardation"
    return 1.0, "vix_contango_ok"


__all__ = [
    "DEFAULT_SHIELDED_STRATEGIES",
    "evaluate_selective_vix_shield",
    "extract_selective_vix_shield_config",
    "is_strategy_vix_shielded",
]
