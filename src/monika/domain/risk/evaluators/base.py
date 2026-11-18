# ==============================================================================
# File: domain/risk/evaluators/base.py
# ==============================================================================

"""
Base typing and model resolution infrastructure for modular RiskGate check mixins.
Provides dynamic database model resolution, trading day cutoff helpers, and static attribute declarations.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple


from monika.core.config.risk_defaults import DEFAULT_ALLOW_HEDGING
from monika.domain.models_resolver import bind_module_models, resolve_model


def get_trading_day_start(settings: dict, now: datetime | None = None) -> datetime:
    """
    Menghitung waktu mulai hari perdagangan berdasarkan broker daily rollover.
    Default: 21:00 UTC (17:00 New York / NY Close), aware terhadap Daylight Saving Time.
    """
    if now is None:
        from monika.core.primitives.clock import now as get_clock_now

        now = get_clock_now()
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    risk_cfg = (settings or {}).get("trading", {}).get("risk", {})
    rollover_hour_cfg = risk_cfg.get("daily_rollover_utc_hour")

    # 1. Jika konfigurasi eksplisit jam 0 (midnight UTC)
    if rollover_hour_cfg is not None and int(rollover_hour_cfg) == 0:
        return now.replace(hour=0, minute=0, second=0, microsecond=0)

    # 2. Broker Timezone Dynamic Calculation (Default: America/New_York at 17:00 Close)
    broker_tz_name = risk_cfg.get("broker_timezone", "America/New_York")
    broker_rollover_hour = int(risk_cfg.get("broker_rollover_hour", 17))

    try:
        import zoneinfo

        tz = zoneinfo.ZoneInfo(broker_tz_name)
        now_tz = now.astimezone(tz)
        if now_tz.hour >= broker_rollover_hour:
            tz_start = now_tz.replace(hour=broker_rollover_hour, minute=0, second=0, microsecond=0)
        else:
            tz_start = (now_tz - timedelta(days=1)).replace(
                hour=broker_rollover_hour, minute=0, second=0, microsecond=0
            )
        return tz_start.astimezone(UTC)
    except Exception:
        rollover_hour = int(rollover_hour_cfg if rollover_hour_cfg is not None else 21)
        if now.hour >= rollover_hour:
            return now.replace(hour=rollover_hour, minute=0, second=0, microsecond=0)
        else:
            yesterday = now - timedelta(days=1)
            return yesterday.replace(hour=rollover_hour, minute=0, second=0, microsecond=0)


def get_daily_risk_cutoff(now: datetime, risk_cfg: dict) -> datetime:
    """Helper alias untuk get_trading_day_start dengan parameter (now, risk_cfg)."""
    return get_trading_day_start({"trading": {"risk": risk_cfg}}, now)


class _RiskGateMixinBase:
    """
    Type-checking and shared settings resolution base class for RiskGate evaluators.
    """

    if TYPE_CHECKING:
        settings: Dict[str, Any]
        max_daily_drawdown_pct: float
        max_concurrent: int
        correlation_limit: int
        news_window_minutes: int
        max_risk_pct: float
        _mt5: Any
        flash_crash_detector: Any
        dynamic_correlation_matrix: Any

    def _resolve_is_paper(self, is_paper: bool | None = None) -> bool:
        """Resolve effective paper-trading mode cleanly across nested or legacy settings shapes."""
        if is_paper is not None:
            return bool(is_paper)
        settings = getattr(self, "settings", None)
        if not isinstance(settings, dict):
            return bool(getattr(self, "dry_run", True))
        trading_cfg = settings.get("trading", {})
        pt_cfg = (
            trading_cfg.get("paper_trading")
            if isinstance(trading_cfg, dict) and "paper_trading" in trading_cfg
            else settings.get("paper_trading")
        )
        if isinstance(pt_cfg, dict) and "enabled" in pt_cfg:
            return bool(pt_cfg.get("enabled", True))
        if isinstance(pt_cfg, bool):
            return pt_cfg
        return bool(getattr(self, "dry_run", True))

    def _resolve_paper_initial_balance(self) -> float:
        """Resolve paper initial balance consistently from trading.paper_trading or top-level."""
        settings = getattr(self, "settings", None)
        if not isinstance(settings, dict):
            return 10000.0
        trading_cfg = settings.get("trading", {})
        for raw_pt in (
            trading_cfg.get("paper_trading") if isinstance(trading_cfg, dict) else None,
            settings.get("paper_trading"),
        ):
            if isinstance(raw_pt, dict) and raw_pt.get("initial_balance") is not None:
                try:
                    return float(raw_pt["initial_balance"])
                except TypeError, ValueError:
                    pass
        return 10000.0

    def _is_hedging_allowed(self) -> bool:
        """Return False unless account or settings explicitly enable simultaneous opposite positions."""
        settings = getattr(self, "settings", None)
        if isinstance(settings, dict):
            trading_cfg = settings.get("trading", {})
            if isinstance(trading_cfg, dict) and trading_cfg.get("allow_hedging") is not None:
                return bool(trading_cfg.get("allow_hedging"))
            if settings.get("allow_hedging") is not None:
                return bool(settings.get("allow_hedging"))
        mt5_client = getattr(self, "_mt5", None)
        cached_hedge = getattr(mt5_client, "_cached_allow_hedging", None)
        if cached_hedge is not None:
            return bool(cached_hedge)
        return DEFAULT_ALLOW_HEDGING


__all__ = [
    "_RiskGateMixinBase",
    "bind_module_models",
    "resolve_model",
    "get_trading_day_start",
    "get_daily_risk_cutoff",
]
