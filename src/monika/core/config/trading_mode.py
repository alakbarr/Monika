"""Single source of truth (SSOT) for fail-closed paper/live trading mode resolution."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
import logging
import math
from typing import Any

logger = logging.getLogger(__name__)

_DEFAULT_INITIAL_BALANCE = 10000.0
_DEFAULT_STREAK_LOSS_POLICY = "warn_and_scale"
_DEFAULT_STREAK_SCALE = 0.5
_DEFAULT_SUSPENSION_HOURS = 12
_DEFAULT_TP_METHOD = "close_price"
_DEFAULT_SL_TP_CONFLICT = "sl_wins"
_DEFAULT_MAX_HOLD_HOURS = 24.0
_DEFAULT_SPREAD_MULT = 2.0


@dataclass(frozen=True)
class TradingModeSpec:
    """Resolved paper/live execution mode and normalized paper-trading settings."""

    is_paper: bool
    initial_balance: Decimal = Decimal("10000.0")
    streak_loss_policy: str = _DEFAULT_STREAK_LOSS_POLICY
    streak_risk_scale_factor: float = _DEFAULT_STREAK_SCALE
    pause_system_on_daily_sl_limit: bool = False
    suspension_hours: int = _DEFAULT_SUSPENSION_HOURS
    tp_detection_method: str = _DEFAULT_TP_METHOD
    realistic_sl_tp_conflict: str = _DEFAULT_SL_TP_CONFLICT
    max_paper_trade_holding_hours: float = _DEFAULT_MAX_HOLD_HOURS
    spread_realistic_multiplier: float = _DEFAULT_SPREAD_MULT
    source_section: str = "default_fail_closed"
    had_conflict: bool = False
    explicit_initial_balance: Decimal | None = None
    initial_balance_invalid: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def to_config_dict(self) -> dict[str, Any]:
        """Return legacy-compatible normalized `paper_trading` configuration dictionary."""
        out = dict(self.extra)
        out.update(
            {
                "enabled": self.is_paper,
                "initial_balance": 0.0 if self.initial_balance_invalid else float(self.initial_balance),
                "streak_loss_policy": self.streak_loss_policy,
                "streak_risk_scale_factor": self.streak_risk_scale_factor,
                "pause_system_on_daily_sl_limit": self.pause_system_on_daily_sl_limit,
                "suspension_hours": self.suspension_hours,
                "tp_detection_method": self.tp_detection_method,
                "realistic_sl_tp_conflict": self.realistic_sl_tp_conflict,
                "max_paper_trade_holding_hours": self.max_paper_trade_holding_hours,
                "spread_realistic_multiplier": self.spread_realistic_multiplier,
            }
        )
        return out


def _deep_merge_maps(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, val in override.items():
        if key in merged and isinstance(merged[key], Mapping) and isinstance(val, Mapping):
            merged[key] = _deep_merge_maps(dict(merged[key]), val)
        else:
            merged[key] = dict(val) if isinstance(val, Mapping) else val
    return merged


def _parse_node(raw: Any, source_path: str) -> tuple[bool | None, bool, dict[str, Any]]:
    """Return `(explicit_enabled, is_corrupt, extra_dict)` for a paper_trading config node."""
    if raw is None:
        return None, False, {}
    if isinstance(raw, bool):
        return raw, False, {}
    if isinstance(raw, Mapping):
        data = dict(raw)
        if "enabled" not in data or data["enabled"] is None:
            return None, False, data
        enabled = data["enabled"]
        if isinstance(enabled, bool):
            return enabled, False, data
        logger.warning(
            "Invalid non-bool type (%s) for %s.enabled; failing closed to paper_trading=True",
            type(enabled).__name__,
            source_path,
        )
        return True, True, data
    logger.warning(
        "Invalid non-bool/non-mapping type (%s) for %s; failing closed to paper_trading=True",
        type(raw).__name__,
        source_path,
    )
    return True, True, {}


def _finite_float(val: Any, default: float, *, minimum: float | None = None) -> float:
    if isinstance(val, bool) or val is None:
        return default
    try:
        parsed = float(val)
    except TypeError, ValueError:
        return default
    if not math.isfinite(parsed) or (minimum is not None and parsed < minimum):
        return default
    return parsed


def _optional_positive_decimal(val: Any) -> Decimal | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        parsed = float(val)
    except TypeError, ValueError:
        return None
    if not math.isfinite(parsed) or parsed <= 0:
        return None
    return Decimal(str(parsed))


def _non_negative_int(val: Any, default: int) -> int:
    if isinstance(val, bool) or val is None:
        return default
    try:
        num = int(val)
    except TypeError, ValueError:
        return default
    return num if num >= 0 else default


def resolve_trading_mode(settings: Any, *, dry_run: bool = False) -> TradingModeSpec:
    """Resolve canonical fail-closed paper/live mode from settings.

    Fail-closed invariants:
    - ``dry_run=True`` or missing/malformed settings always resolve to ``is_paper=True``.
    - Conflicting ``paper_trading`` and ``trading.paper_trading`` enabled flags
      always fail closed to ``is_paper=True`` with ``had_conflict=True``.
    """
    if not isinstance(settings, Mapping):
        if settings is not None:
            logger.warning(
                "Invalid settings type (%s) in resolve_trading_mode; failing closed to paper_trading=True",
                type(settings).__name__,
            )
        return TradingModeSpec(is_paper=True, source_section="dry_run" if dry_run else "default_fail_closed")

    trading_cfg = settings.get("trading")
    trading_pt = trading_cfg.get("paper_trading") if isinstance(trading_cfg, Mapping) else None
    root_pt = settings.get("paper_trading")

    root_enabled, root_bad, root_map = _parse_node(root_pt, "paper_trading")
    tr_enabled, tr_bad, tr_map = _parse_node(trading_pt, "trading.paper_trading")

    merged_extra = _deep_merge_maps(root_map, tr_map)
    had_conflict = root_enabled is not None and tr_enabled is not None and root_enabled is not tr_enabled

    if dry_run:
        eff_paper = True
        source = "dry_run"
    elif root_bad or tr_bad:
        eff_paper = True
        source = "default_fail_closed"
    elif had_conflict:
        logger.error(
            "Conflicting paper_trading flags (root=%r vs trading.paper_trading=%r); "
            "failing closed to PAPER mode (enabled=True).",
            root_enabled,
            tr_enabled,
        )
        eff_paper = True
        source = "conflict_fail_closed"
    elif tr_enabled is not None:
        eff_paper = tr_enabled
        source = "trading.paper_trading"
    elif root_enabled is not None:
        eff_paper = root_enabled
        source = "paper_trading"
    else:
        eff_paper = True
        source = (
            "trading.paper_trading"
            if trading_pt is not None
            else ("paper_trading" if root_pt is not None else "default_fail_closed")
        )

    known_keys = {
        "enabled",
        "initial_balance",
        "streak_loss_policy",
        "streak_risk_scale_factor",
        "pause_system_on_daily_sl_limit",
        "suspension_hours",
        "tp_detection_method",
        "realistic_sl_tp_conflict",
        "max_paper_trade_holding_hours",
        "spread_realistic_multiplier",
    }
    extra_only = {k: v for k, v in merged_extra.items() if k not in known_keys}

    raw_policy = merged_extra.get("streak_loss_policy")
    streak_policy = (
        str(raw_policy).strip() if isinstance(raw_policy, str) and raw_policy.strip() else _DEFAULT_STREAK_LOSS_POLICY
    )
    raw_tp = merged_extra.get("tp_detection_method")
    tp_method = str(raw_tp).strip() if isinstance(raw_tp, str) and raw_tp.strip() else _DEFAULT_TP_METHOD
    raw_conflict = merged_extra.get("realistic_sl_tp_conflict")
    sl_tp_conflict = (
        str(raw_conflict).strip() if isinstance(raw_conflict, str) and raw_conflict.strip() else _DEFAULT_SL_TP_CONFLICT
    )

    raw_ib = merged_extra.get("initial_balance")
    explicit_ib = _optional_positive_decimal(raw_ib)
    initial_balance_invalid = "initial_balance" in merged_extra and raw_ib is not None and explicit_ib is None
    eff_ib = explicit_ib if explicit_ib is not None else Decimal(str(_DEFAULT_INITIAL_BALANCE))

    return TradingModeSpec(
        is_paper=eff_paper,
        initial_balance=eff_ib,
        streak_loss_policy=streak_policy,
        streak_risk_scale_factor=_finite_float(
            merged_extra.get("streak_risk_scale_factor"), _DEFAULT_STREAK_SCALE, minimum=0.0
        ),
        pause_system_on_daily_sl_limit=bool(merged_extra.get("pause_system_on_daily_sl_limit", False)),
        suspension_hours=_non_negative_int(merged_extra.get("suspension_hours"), _DEFAULT_SUSPENSION_HOURS),
        tp_detection_method=tp_method,
        realistic_sl_tp_conflict=sl_tp_conflict,
        max_paper_trade_holding_hours=_finite_float(
            merged_extra.get("max_paper_trade_holding_hours"), _DEFAULT_MAX_HOLD_HOURS, minimum=0.0
        ),
        spread_realistic_multiplier=_finite_float(
            merged_extra.get("spread_realistic_multiplier"), _DEFAULT_SPREAD_MULT, minimum=0.0
        ),
        source_section=source,
        had_conflict=had_conflict,
        explicit_initial_balance=explicit_ib,
        initial_balance_invalid=initial_balance_invalid,
        extra=extra_only,
    )


__all__ = ["TradingModeSpec", "resolve_trading_mode"]
