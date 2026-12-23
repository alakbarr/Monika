"""SSOT helpers for decision_mode preservation and dual-track HF9 telemetry."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

DecisionModeLiteral = Literal["ai_only", "hybrid", "quant_profile"]

HF9_SLEEVE_IDS: tuple[str, ...] = (
    "connors_rsi2_equity",
    "index_ibs_pullback",
    "metals_donchian_trend",
    "london_gold_breakout",
    "equity_intraday_gap_fade",
    "equity_gap_fade_bear_short",
    "fx_yield_carry_jpy",
    "crypto_asymmetric_trend",
)


def normalize_decision_mode(raw: Any) -> DecisionModeLiteral | None:
    """Return canonical decision_mode literal or None when absent/invalid."""
    if not isinstance(raw, str):
        return None
    clean = raw.strip().lower()
    if clean == "quant_profile":
        return "quant_profile"
    if clean == "hybrid":
        return "hybrid"
    if clean == "ai_only":
        return "ai_only"
    return None


def _trading_map(settings: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if not isinstance(settings, Mapping):
        return {}
    trading = settings.get("trading")
    return trading if isinstance(trading, Mapping) else {}


def resolve_preserved_decision_mode(
    existing: Mapping[str, Any] | None,
    *,
    explicit_mode: Any = None,
) -> DecisionModeLiteral | None:
    """Honor explicit_mode when valid; otherwise preserve existing active decision_mode."""
    explicit = normalize_decision_mode(explicit_mode)
    if explicit is not None:
        return explicit
    return normalize_decision_mode(_trading_map(existing).get("decision_mode"))


def record_previous_decision_mode(
    existing: Mapping[str, Any] | None,
    target_trading: dict[str, Any],
    *,
    new_mode: DecisionModeLiteral | None,
) -> DecisionModeLiteral | None:
    """Record trading.previous_decision_mode on target_trading when decision_mode changes."""
    prev_dm = normalize_decision_mode(_trading_map(existing).get("decision_mode"))
    if prev_dm is not None and new_mode is not None and prev_dm != new_mode:
        target_trading["previous_decision_mode"] = prev_dm
        return prev_dm
    return None


def resolve_rollback_decision_mode(existing: Mapping[str, Any] | None) -> DecisionModeLiteral | None:
    """Return decision_mode to restore on profile rollback (previous_decision_mode or active)."""
    trading = _trading_map(existing)
    return normalize_decision_mode(trading.get("previous_decision_mode")) or normalize_decision_mode(
        trading.get("decision_mode")
    )


def extract_dual_track_budgets(settings: Mapping[str, Any] | None) -> dict[str, Any]:
    """Extract canonical dual-track budgets with calibrated HF9 defaults."""
    trading = _trading_map(settings)
    raw_risk = trading.get("risk")
    risk = raw_risk if isinstance(raw_risk, Mapping) else {}
    return {
        "strategy_profile": str(trading.get("strategy_profile") or "penta_multi_asset"),
        "decision_mode": normalize_decision_mode(trading.get("decision_mode")) or "hybrid",
        "quant_max_concurrent": risk.get("quant_max_concurrent", 24),
        "quant_daily_new_entry_heat_pct": risk.get("quant_daily_new_entry_heat_pct", 6.5),
        "quant_max_daily_trades": risk.get("quant_max_daily_trades", 30),
        "ai_council_max_concurrent": risk.get("ai_council_max_concurrent", 4),
        "ai_daily_new_entry_heat_pct": risk.get("ai_daily_new_entry_heat_pct", 2.0),
        "ai_max_daily_trades": risk.get("ai_max_daily_trades", 5),
        "max_single_trade_risk_pct": risk.get("max_single_trade_risk_pct", 1.85),
    }


def format_dual_track_budget_line(settings: Mapping[str, Any] | None) -> str:
    """Format concise single-line dual-track hard budget summary for operator telemetry."""
    b = extract_dual_track_budgets(settings)
    return (
        f"Quant: {b['quant_max_concurrent']} slots / {b['quant_daily_new_entry_heat_pct']}% daily heat / "
        f"{b['quant_max_daily_trades']} trades | "
        f"AI: {b['ai_council_max_concurrent']} slots / {b['ai_daily_new_entry_heat_pct']}% daily heat / "
        f"{b['ai_max_daily_trades']} trades | "
        f"Max Single Risk: {b['max_single_trade_risk_pct']}%"
    )
