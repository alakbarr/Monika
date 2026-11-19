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
from monika.domain.market.session_info import get_daily_risk_cutoff, get_trading_day_start
from monika.domain.models_resolver import bind_module_models, resolve_model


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
