"""
Configuration key canonicalization, validation, and 4-way coupled risk guard.
"""

from __future__ import annotations

import difflib
import math
from typing import Any, Mapping, Optional

from monika.core.config.schemas import TradingAgentConfig

KNOWN_TOP_LEVEL_KEYS: set[str] = set(TradingAgentConfig.model_fields.keys()) | {
    "app_name",
    "environment",
    "trading",
    "risk",
    "execution",
    "paper_trading",
    "scheduler",
    "indicators",
    "llm",
    "database",
    "telegram",
    "scraping",
    "data_quality",
    "plugins",
    "_config_version",
}

_RISK_SUBKEY_ALIASES: dict[str, str] = {
    "risk_per_trade": "risk_percent_per_trade",
    "risk_per_trade_pct": "risk_percent_per_trade",
    "max_daily_drawdown_pct": "max_daily_drawdown_percent",
    "max_daily_loss": "max_daily_drawdown_percent",
    "max_open_trades": "max_concurrent_positions",
}

DYNAMIC_KEYS: set[str] = {
    "trading.symbols",
    "trading.lot_size",
    "trading.asset_universe",
    "trading.restricted_assets",
    "trading.quant_universe",
    "trading.quant_universe_file",
    "trading.strategy_profile",
    "trading.decision_mode",
    "trading.previous_decision_mode",
    "trading.macro_conditional_rebuttal_enabled",
    "trading.ai_engine",
    "trading.allow_hedging",
    "trading.auto_execute",
    "trading.cost_mode",
    "trading.risk.daily_drawdown_limit",
    "trading.risk.max_daily_drawdown_percent",
    "trading.risk.max_weekly_drawdown_percent",
    "trading.risk.max_concurrent_positions",
    "trading.risk.max_portfolio_heat_pct",
    "trading.risk.risk_percent_per_trade",
    "trading.risk.max_risk_amount_usd",
    "trading.risk.dynamic_risk_scaling",
    "trading.risk.dynamic_risk_min_pct",
    "trading.risk.dynamic_risk_max_pct",
    "trading.risk.us_equity_max_concurrent",
    "trading.risk.index_ibs_max_concurrent",
    "trading.risk.ai_council_max_concurrent",
    "trading.risk.ai_council_risk_percent_per_trade",
    "trading.risk.ai_council_use_judge_tier_sizing",
    "trading.risk.quant_max_concurrent",
    "trading.risk.quant_daily_new_entry_heat_pct",
    "trading.risk.ai_daily_new_entry_heat_pct",
    "trading.risk.quant_max_daily_trades",
    "trading.risk.ai_max_daily_trades",
    "trading.risk.max_single_trade_risk_pct",
    "trading.risk.metals_max_concurrent",
    "trading.risk.metals_trend_max_concurrent",
    "trading.risk.crypto_max_concurrent",
    "trading.risk.metals_risk_multiplier",
    "trading.risk.ai_risk_multiplier",
    "trading.risk.slot_decay_weights",
    "trading.risk.selective_vix_shield",
    "trading.risk.max_usd_exposure",
    "trading.risk.max_jpy_exposure",
    "trading.risk.min_rr_ratio",
    "trading.risk.strategy_min_rr_overrides",
    "trading.risk.max_spread_to_tp_ratio",
    "trading.risk.group_position_limits",
    "trading.risk.index_overlap_policy",
    "trading.risk.sleeve_vol_parity_multipliers",
    "trading.risk.group_slot_decay_weights",
    "risk.daily_drawdown_limit",
    "risk.max_daily_drawdown_percent",
    "risk.max_weekly_drawdown_percent",
    "risk.max_concurrent_positions",
    "risk.max_portfolio_heat_pct",
    "risk.risk_percent_per_trade",
    "risk.max_risk_amount_usd",
    "risk.dynamic_risk_scaling",
    "risk.dynamic_risk_max_pct",
    "risk.us_equity_max_concurrent",
    "risk.index_ibs_max_concurrent",
    "risk.ai_council_max_concurrent",
    "risk.ai_council_risk_percent_per_trade",
    "risk.ai_council_use_judge_tier_sizing",
    "risk.quant_max_concurrent",
    "risk.quant_daily_new_entry_heat_pct",
    "risk.ai_daily_new_entry_heat_pct",
    "risk.quant_max_daily_trades",
    "risk.ai_max_daily_trades",
    "risk.max_single_trade_risk_pct",
    "risk.metals_max_concurrent",
    "risk.metals_trend_max_concurrent",
    "risk.crypto_max_concurrent",
    "risk.metals_risk_multiplier",
    "risk.ai_risk_multiplier",
    "risk.slot_decay_weights",
    "risk.selective_vix_shield",
    "risk.max_usd_exposure",
    "risk.max_jpy_exposure",
    "risk.min_rr_ratio",
    "risk.strategy_min_rr_overrides",
    "risk.max_spread_to_tp_ratio",
    "risk.group_position_limits",
    "risk.index_overlap_policy",
    "risk.sleeve_vol_parity_multipliers",
    "risk.group_slot_decay_weights",
    "scheduler.cycle_interval_hours",
    "scheduler.news_check_minutes",
    "scheduler.trigger_check_minutes",
    "scheduler.cron_expression",
}


def canonicalize_config_key(key: str) -> str:
    """Resolve legacy shorthand config keys (e.g. ``risk.*``) onto canonical YAML roots (``trading.risk.*``)."""
    clean = (key or "").strip() if isinstance(key, str) else ""
    if not clean:
        return ""
    lowered = clean.lower()
    if lowered.startswith("risk."):
        sub = clean[len("risk.") :]
        sub_head, sep, sub_tail = sub.partition(".")
        mapped_head = _RISK_SUBKEY_ALIASES.get(sub_head.lower(), sub_head)
        return f"trading.risk.{mapped_head}{sep}{sub_tail}"
    if lowered.startswith("trading.risk."):
        sub = clean[len("trading.risk.") :]
        sub_head, sep, sub_tail = sub.partition(".")
        mapped_head = _RISK_SUBKEY_ALIASES.get(sub_head.lower(), sub_head)
        return f"trading.risk.{mapped_head}{sep}{sub_tail}"
    return clean


def cast_config_scalar(value: Any) -> Any:
    """Coerce string scalars into native bool/int/float values identically to AtomicConfigWriter."""
    if isinstance(value, str):
        stripped = value.strip()
        lowered = stripped.lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
        try:
            return int(stripped)
        except ValueError:
            try:
                num = float(stripped)
                return num
            except ValueError:
                return value
    return value


def validate_config_key(key: str, known_keys: set[str] | None = None) -> str | None:
    """
    Validate dot-separated configuration keys.
    Returns None if valid or recognized open structure; returns error string with close suggestions if typo detected.
    """
    if not key or not isinstance(key, str):
        return "Configuration key cannot be empty."

    canonical = canonicalize_config_key(key)
    if key in DYNAMIC_KEYS or canonical in DYNAMIC_KEYS:
        return None

    candidates = known_keys or KNOWN_TOP_LEVEL_KEYS
    parts = key.split(".")
    top_level = parts[0].strip()

    if top_level not in candidates:
        matches = difflib.get_close_matches(top_level, candidates, n=3, cutoff=0.55)
        msg = f"Unknown configuration section '{top_level}'."
        if matches:
            msg += f" Did you mean: {', '.join(matches)}?"
        return msg

    return None


def _as_finite_float(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except ValueError, TypeError:
        return None
    return num if math.isfinite(num) else None


def _build_effective_risk_view(effective_settings: Mapping[str, Any]) -> dict[str, Any]:
    merged_risk: dict[str, Any] = {}
    root_risk = effective_settings.get("risk")
    if isinstance(root_risk, Mapping):
        merged_risk.update(root_risk)
    trading = effective_settings.get("trading")
    if isinstance(trading, Mapping):
        trading_risk = trading.get("risk")
        if isinstance(trading_risk, Mapping):
            merged_risk.update(trading_risk)
    return merged_risk


def _assign_dot_key(target: dict[str, Any], dot_key: str, value: Any) -> None:
    parts = [p for p in dot_key.split(".") if p]
    curr = target
    for part in parts[:-1]:
        existing = curr.get(part)
        if not isinstance(existing, dict):
            existing = {}
            curr[part] = existing
        curr = existing
    if parts:
        curr[parts[-1]] = value


def detect_coupled_risk_constraints(
    effective_settings: Mapping[str, Any],
    canonical_key: str,
    proposed_value: Any,
) -> dict[str, Any]:
    """Inspect all 4 coupled risk constraints and high-risk HITL banner requirements."""
    clean_key = canonicalize_config_key(canonical_key)
    coerced_val = cast_config_scalar(proposed_value)
    requires_warning = clean_key.startswith(("trading.risk.", "paper_trading.", "execution.")) or (
        clean_key == "trading.auto_execute"
    )
    hitl_warning: Optional[str] = None
    if requires_warning:
        hitl_warning = (
            f"[HIGH-RISK CONFIG CHANGE] Mutating '{clean_key}' affects live capital exposure, "
            "execution boundaries, or paper/live isolation."
        )

    warnings: list[str] = []
    hard_conflicts: list[str] = []
    risk_view = _build_effective_risk_view(effective_settings)
    if clean_key.startswith("trading.risk."):
        leaf = clean_key[len("trading.risk.") :].split(".", 1)[0]
        risk_view[leaf] = coerced_val

    if clean_key.startswith("trading.risk."):
        risk_per_trade = _as_finite_float(risk_view.get("risk_percent_per_trade", 1.0))
        dyn_enabled = bool(risk_view.get("dynamic_risk_scaling", True))
        dyn_max = _as_finite_float(risk_view.get("dynamic_risk_max_pct", 1.0))
        dyn_min = _as_finite_float(risk_view.get("dynamic_risk_min_pct", 0.25))
        council_cap = _as_finite_float(risk_view.get("ai_council_risk_percent_per_trade"))
        heat_cap = _as_finite_float(risk_view.get("max_portfolio_heat_pct", 4.0))
        daily_dd = _as_finite_float(
            risk_view.get("max_daily_drawdown_percent", risk_view.get("daily_drawdown_limit", 4.0))
        )

        if dyn_min is not None and dyn_max is not None and dyn_min > dyn_max:
            hard_conflicts.append(f"dynamic_risk_min_pct ({dyn_min}%) cannot exceed dynamic_risk_max_pct ({dyn_max}%).")

        if risk_per_trade is not None:
            if dyn_enabled and dyn_max is not None and risk_per_trade > dyn_max:
                warnings.append(
                    f"Coupled constraint [dynamic_risk_max_pct]: base risk ({risk_per_trade:.2f}%) exceeds "
                    f"dynamic_risk_max_pct ({dyn_max:.2f}%), so dynamic risk scaling will cap sizing at "
                    f"{dyn_max:.2f}% until 'trading.risk.dynamic_risk_max_pct' is also updated."
                )
            if council_cap is not None and risk_per_trade > council_cap:
                warnings.append(
                    f"Coupled constraint [ai_council_risk_percent_per_trade]: AI Council trades remain "
                    f"capped at {council_cap:.2f}% (< {risk_per_trade:.2f}% base risk)."
                )
            if heat_cap is not None:
                if risk_per_trade > heat_cap:
                    hard_conflicts.append(
                        f"Coupled conflict [max_portfolio_heat_pct]: single-trade risk ({risk_per_trade:.2f}%) "
                        f"exceeds total portfolio heat cap ({heat_cap:.2f}%)."
                    )
                else:
                    max_slots = int(heat_cap // risk_per_trade) if risk_per_trade > 0 else 0
                    warnings.append(
                        f"Coupled budget [max_portfolio_heat_pct={heat_cap:.2f}%]: supports at most "
                        f"{max_slots} concurrent position(s) at {risk_per_trade:.2f}% risk each."
                    )
            if daily_dd is not None:
                if risk_per_trade > daily_dd:
                    hard_conflicts.append(
                        f"Coupled conflict [max_daily_drawdown_percent]: single-trade risk ({risk_per_trade:.2f}%) "
                        f"exceeds daily drawdown circuit breaker ({daily_dd:.2f}%)."
                    )
                else:
                    consec_losses = int(daily_dd // risk_per_trade) if risk_per_trade > 0 else 0
                    warnings.append(
                        f"Coupled budget [max_daily_drawdown_percent={daily_dd:.2f}%]: "
                        f"{consec_losses} consecutive full-SL hit(s) trigger daily halt."
                    )

    return {
        "canonical_key": clean_key,
        "requires_red_hitl_warning": requires_warning,
        "hitl_warning": hitl_warning,
        "warnings": warnings,
        "hard_conflicts": hard_conflicts,
        "effective_risk_snapshot": risk_view if clean_key.startswith("trading.risk.") else {},
    }


def validate_merged_config_update(
    dot_key: str,
    raw_value: Any,
    base_settings: Optional[Mapping[str, Any]] = None,
) -> dict[str, Any]:
    """Canonicalize key, validate Pydantic TradingAgentConfig delta + merged schema, and check risk coupling."""
    canonical_key = canonicalize_config_key(dot_key)
    if canonical_key in ("llm.providers", "llm.model_catalog") or canonical_key.startswith(
        ("llm.providers.", "llm.model_catalog.")
    ):
        return {
            "ok": False,
            "error": (
                f"'{canonical_key}' was retired in Config v5. Manage providers and models in config/models.yaml "
                "via 'monika models' / 'monika providers' or /api/v1/config/models."
            ),
            "canonical_key": canonical_key,
            "value": raw_value,
            "coupling": {},
        }
    key_err = validate_config_key(canonical_key)
    if key_err:
        return {
            "ok": False,
            "error": key_err,
            "canonical_key": canonical_key,
            "value": raw_value,
            "coupling": {},
        }

    coerced_val = cast_config_scalar(raw_value)
    if isinstance(coerced_val, float) and not math.isfinite(coerced_val):
        return {
            "ok": False,
            "error": f"Non-finite value '{raw_value}' rejected for '{canonical_key}'.",
            "canonical_key": canonical_key,
            "value": coerced_val,
            "coupling": {},
        }

    # Validate isolated schema delta first so unknown/extra fields or bad scalar types always fail closed
    delta_payload: dict[str, Any] = {}
    _assign_dot_key(delta_payload, canonical_key, coerced_val)
    try:
        TradingAgentConfig.model_validate(delta_payload)
    except Exception as exc:
        return {
            "ok": False,
            "error": f"Schema validation failed for '{canonical_key}': {exc}",
            "canonical_key": canonical_key,
            "value": coerced_val,
            "coupling": {},
        }

    safe_base: dict[str, Any] = dict(base_settings) if isinstance(base_settings, Mapping) else {}
    coupling = detect_coupled_risk_constraints(safe_base, canonical_key, coerced_val)
    hard_conflicts = coupling.get("hard_conflicts") or []
    if hard_conflicts:
        return {
            "ok": False,
            "error": "; ".join(str(item) for item in hard_conflicts),
            "canonical_key": canonical_key,
            "value": coerced_val,
            "coupling": coupling,
        }

    return {
        "ok": True,
        "error": None,
        "canonical_key": canonical_key,
        "value": coerced_val,
        "coupling": coupling,
    }


__all__ = [
    "DYNAMIC_KEYS",
    "KNOWN_TOP_LEVEL_KEYS",
    "canonicalize_config_key",
    "cast_config_scalar",
    "detect_coupled_risk_constraints",
    "validate_config_key",
    "validate_merged_config_update",
]
