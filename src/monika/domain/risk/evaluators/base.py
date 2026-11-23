# ==============================================================================
# File: domain/risk/evaluators/base.py
# ==============================================================================

"""
Base typing and shared dependency resolution helpers for modular RiskGate evaluators.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any, Dict, Optional, Protocol

from monika.core.config.risk_defaults import DEFAULT_ALLOW_HEDGING
from monika.domain.market.session_info import get_daily_risk_cutoff, get_trading_day_start
from monika.domain.ports import get_default_risk_data_provider

if TYPE_CHECKING:
    from monika.domain.risk.position_sizing import PositionSizer


class RiskEvaluatorContext(Protocol):
    """Structural host contract shared by RiskGate and standalone evaluator instances."""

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
    _mt5: Any
    _data_provider: Any
    _sizer: Any
    _pending_auto_unpause: Optional[Dict[str, Any]]
    flash_crash_detector: Any
    dynamic_correlation_matrix: Any


class RiskEvaluatorBase:
    """Shared context/dependency resolution base class for injected RiskGate evaluators."""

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

    def __init__(
        self,
        context: RiskEvaluatorContext | None = None,
        *,
        settings: dict[str, Any] | None = None,
        mt5_client: Any = None,
        data_provider: Any = None,
    ) -> None:
        self._ctx: RiskEvaluatorContext | None = context
        if settings is not None:
            self.settings = settings
        if mt5_client is not None:
            self._mt5 = mt5_client
        if data_provider is not None:
            self._data_provider = data_provider

    def bind_context(self, context: RiskEvaluatorContext) -> None:
        """Bind a RiskGate host if this evaluator was constructed without explicit state."""
        if getattr(self, "_ctx", None) is None and not hasattr(self, "settings"):
            self._ctx = context

    def _host(self) -> RiskEvaluatorContext:
        ctx = getattr(self, "_ctx", None)
        return ctx if ctx is not None else self

    def _host_settings(self) -> dict[str, Any]:
        raw = getattr(self._host(), "settings", None)
        return raw if isinstance(raw, dict) else {}

    def _get_sizer(self) -> PositionSizer:
        """Return injected PositionSizer or lazily construct one for this RiskGate."""
        host = self._host()
        sizer = getattr(host, "_sizer", None)
        if sizer is None:
            from monika.domain.risk.position_sizing import PositionSizer

            sizer = PositionSizer(self._host_settings(), mt5_client=getattr(host, "_mt5", None))
            host._sizer = sizer
        return sizer

    def _resolve_risk_provider(self, session: Any = None) -> Any:
        """Return injected RiskRepositoryPort / data provider or resolve via domain port registry."""
        host = self._host()
        dp = getattr(host, "_data_provider", None)
        if dp is not None:
            return dp
        return get_default_risk_data_provider(settings=getattr(host, "settings", None), session=session)

    def _resolve_is_paper(self, is_paper: bool | None = None) -> bool:
        """Resolve effective paper-trading mode cleanly across nested or legacy settings shapes."""
        if is_paper is not None:
            return bool(is_paper)
        host = self._host()
        settings = getattr(host, "settings", None)
        if not isinstance(settings, dict):
            return bool(getattr(host, "dry_run", True))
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
        return bool(getattr(host, "dry_run", True))

    def _resolve_paper_initial_balance(self) -> float:
        """Resolve paper initial balance consistently from trading.paper_trading or top-level."""
        settings = getattr(self._host(), "settings", None)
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
        host = self._host()
        settings = getattr(host, "settings", None)
        if isinstance(settings, dict):
            trading_cfg = settings.get("trading", {})
            if isinstance(trading_cfg, dict) and trading_cfg.get("allow_hedging") is not None:
                return bool(trading_cfg.get("allow_hedging"))
            if settings.get("allow_hedging") is not None:
                return bool(settings.get("allow_hedging"))
        mt5_client = getattr(host, "_mt5", None)
        cached_hedge = getattr(mt5_client, "_cached_allow_hedging", None)
        if cached_hedge is not None:
            return bool(cached_hedge)
        return DEFAULT_ALLOW_HEDGING


_RiskGateMixinBase = RiskEvaluatorBase

__all__ = [
    "RiskEvaluatorBase",
    "RiskEvaluatorContext",
    "_RiskGateMixinBase",
    "get_trading_day_start",
    "get_daily_risk_cutoff",
]
