"""Hot-reload & initialization wiring for daily new-entry heat cap and CPPI governor on RiskGate."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from typing import Any

from monika.domain.risk import defaults as _rd


def init_heat_and_cppi_attrs(gate: Any, risk_cfg: dict[str, Any]) -> None:
    """Attach canonical risk limits, daily new-entry heat cap, and CPPI attrs to RiskGate."""
    gate.max_daily_drawdown_pct = float(
        risk_cfg.get("max_daily_drawdown_percent", _rd.DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT)
    )
    raw_weekly = risk_cfg.get("max_weekly_drawdown_percent", risk_cfg.get("max_weekly_drawdown_pct"))
    gate.max_weekly_drawdown_pct = float(
        raw_weekly if raw_weekly is not None else _rd.DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT
    )
    gate.max_portfolio_heat_pct = float(risk_cfg.get("max_portfolio_heat_pct", _rd.DEFAULT_MAX_PORTFOLIO_HEAT_PCT))
    gate.max_concurrent = int(risk_cfg.get("max_concurrent_positions", _rd.DEFAULT_MAX_CONCURRENT_POSITIONS))
    gate.max_daily_trades = int(risk_cfg.get("max_daily_trades", _rd.DEFAULT_MAX_DAILY_TRADES))
    gate.us_equity_max_concurrent = int(risk_cfg.get("us_equity_max_concurrent", _rd.DEFAULT_US_EQUITY_MAX_CONCURRENT))
    gate.metals_max_concurrent = int(risk_cfg.get("metals_max_concurrent", _rd.DEFAULT_METALS_MAX_CONCURRENT))
    gate.metals_risk_multiplier = float(risk_cfg.get("metals_risk_multiplier", _rd.DEFAULT_METALS_RISK_MULTIPLIER))
    gate.slot_decay_weights = list(risk_cfg.get("slot_decay_weights", []) or [])
    gate.correlation_limit = int(risk_cfg.get("correlation_limit", _rd.DEFAULT_CORRELATION_LIMIT))
    gate.news_window_minutes = int(risk_cfg.get("news_window_minutes", _rd.DEFAULT_NEWS_WINDOW_MINUTES))
    gate.max_risk_pct = _rd.resolve_risk_pct_per_trade(risk_cfg)
    raw_daily_heat = risk_cfg.get("max_daily_new_entry_heat_pct")
    if raw_daily_heat is not None:
        try:
            val = float(raw_daily_heat)
            gate.max_daily_new_entry_heat_pct = val if (math.isfinite(val) and val > 0.0) else None
        except TypeError, ValueError:
            gate.max_daily_new_entry_heat_pct = None
    else:
        gate.max_daily_new_entry_heat_pct = None


def apply_heat_and_cppi_parameter_update(gate: Any, cfg: dict[str, Any]) -> None:
    """Apply hot-reload updates for `max_daily_new_entry_heat_pct` and `cppi_governor`."""
    if "max_daily_new_entry_heat_pct" in cfg:
        raw_val = cfg["max_daily_new_entry_heat_pct"]
        gate.max_daily_new_entry_heat_pct = float(raw_val) if raw_val is not None else None
        if isinstance(gate.settings, dict):
            gate.settings.setdefault("trading", {}).setdefault("risk", {})["max_daily_new_entry_heat_pct"] = (
                gate.max_daily_new_entry_heat_pct
            )
    if "cppi_governor" in cfg and isinstance(cfg["cppi_governor"], dict) and isinstance(gate.settings, dict):
        risk_section = gate.settings.setdefault("trading", {}).setdefault("risk", {})
        existing = risk_section.get("cppi_governor")
        if isinstance(existing, dict):
            existing.update(cfg["cppi_governor"])
        else:
            risk_section["cppi_governor"] = dict(cfg["cppi_governor"])


async def check_behavioral_quarantine(
    gate: Any, session: Any, *, as_of: Any | None = None, is_backtest: bool = False
) -> tuple[bool, str]:
    """Verify no active unexpired behavioral quarantine preference blocks entries."""
    if is_backtest or session is None:
        return True, "OK"
    provider = gate.data_provider()
    if provider is None or not hasattr(provider, "list_user_preferences_by_prefix"):
        return True, "OK"
    rows = await provider.list_user_preferences_by_prefix("quarantine_", tx=session)
    now_utc = as_of if isinstance(as_of, datetime) else datetime.now(timezone.utc)
    if now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=timezone.utc)
    for row in rows or []:
        if not isinstance(row, dict):
            return False, "Malformed behavioral quarantine preference (fail-closed)"
        raw_val = row.get("value")
        try:
            val = json.loads(raw_val) if isinstance(raw_val, str) else raw_val
        except TypeError, ValueError, json.JSONDecodeError:
            return False, "Malformed behavioral quarantine preference (fail-closed)"
        if not isinstance(val, dict) or not val.get("cooldown_until"):
            return False, "Malformed behavioral quarantine preference (fail-closed)"
        try:
            dt = datetime.fromisoformat(str(val["cooldown_until"]).replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        except TypeError, ValueError:
            return False, "Malformed behavioral quarantine preference (fail-closed)"
        if now_utc < dt:
            alert_type = val.get("alert_type") or row.get("key") or "quarantine"
            return False, f"Behavioral quarantine active ({alert_type}) until {dt.isoformat()}"
    return True, "OK"


__all__ = [
    "apply_heat_and_cppi_parameter_update",
    "check_behavioral_quarantine",
    "init_heat_and_cppi_attrs",
]
