# ==============================================================================
# File: domain/risk/evaluators/base.py
# ==============================================================================

"""
Base typing and shared dependency resolution helpers for modular RiskGate check mixins.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Set, Tuple

from monika.core.config.risk_defaults import DEFAULT_ALLOW_HEDGING
from monika.domain.market.session_info import get_daily_risk_cutoff, get_trading_day_start
from monika.domain.ports import get_default_risk_data_provider


class _RiskGateMixinBase:
    """
    Type-checking and shared settings/repository resolution base class for RiskGate evaluators.
    """

    if TYPE_CHECKING:
        settings: Dict[str, Any]
        max_daily_drawdown_pct: float
        max_weekly_drawdown_pct: float
        max_portfolio_heat_pct: float
        max_concurrent: int
        max_daily_trades: int
        us_equity_max_concurrent: int
        metals_max_concurrent: int
        metals_risk_multiplier: float
        slot_decay_weights: list[float]
        correlation_limit: int
        news_window_minutes: int
        max_risk_pct: float
        dry_run: bool
        _mt5: Any
        _data_provider: Any
        _sizer: Any
        _pending_auto_unpause: Optional[Dict[str, Any]]
        flash_crash_detector: Any
        dynamic_correlation_matrix: Any

    def _get_sizer(self) -> Any:
        """Return injected PositionSizer or lazily construct one for this RiskGate."""
        sizer = getattr(self, "_sizer", None)
        if sizer is None:
            from monika.domain.risk.position_sizing import PositionSizer

            sizer = PositionSizer(getattr(self, "settings", {}) or {}, mt5_client=getattr(self, "_mt5", None))
            self._sizer = sizer
        return sizer

    def _resolve_risk_provider(self, session: Any = None) -> Any:
        """Return injected RiskRepositoryPort / data provider or resolve via domain port registry."""
        dp = getattr(self, "_data_provider", None)
        if dp is not None:
            return dp
        return get_default_risk_data_provider(settings=getattr(self, "settings", None), session=session)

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
                    logging.getLogger("monika.suppressed").debug("suppressed")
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
    "get_trading_day_start",
    "get_daily_risk_cutoff",
]
