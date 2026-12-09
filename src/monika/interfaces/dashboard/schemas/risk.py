# ==============================================================================
# File: interfaces/dashboard/schemas/risk.py
# Description: Risk State, Scorecard, Correlation Matrix & Override Schemas
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import ResponseSchema


class RiskStateResponse(ResponseSchema):
    date: Optional[str] = None
    account_balance: Optional[float] = None
    account_equity: Optional[float] = None
    daily_pnl: float = 0.0
    daily_pnl_pct: float = 0.0
    current_drawdown: float = 0.0
    trading_paused: bool = Field(default=True)
    reason: Optional[str] = None
    margin_used: Optional[float] = None
    margin_free: Optional[float] = None
    margin_level_pct: Optional[float] = None
    margin_usage_pct: Optional[float] = None
    total_open_risk_pct: Optional[float] = None
    consecutive_losses: int = 0
    max_consecutive_losses: int = 3
    max_risk_pct: Optional[float] = None
    max_daily_drawdown_pct: Optional[float] = None
    max_positions: Optional[int] = None
    is_paper: bool = True
    strategy_profile: Optional[str] = None
    avg_spread_pips: Optional[float] = None
    avg_rr_ratio: Optional[float] = None
    is_weekend: bool = False


class RiskScorecardResponse(ResponseSchema):
    symbol: str = "EURUSD"
    account_equity: Optional[float] = None
    total_checks: int = 0
    passed_count: int = 0
    failed_count: int = 0
    pass_rate_pct: float = 0.0
    checks_passed: List[str] = Field(default_factory=list)
    checks_failed: List[str] = Field(default_factory=list)
    checks: Dict[str, Any] = Field(default_factory=dict)
    timestamp: Optional[str] = None


class CorrelationMatrixResponse(ResponseSchema):
    symbols: List[str] = Field(default_factory=list)
    matrix: Dict[str, Dict[str, float]] = Field(default_factory=dict)
    portfolio_heat: float = 0.0
    status: str = "normal"
    correlated_pairs: List[Dict[str, Any]] = Field(default_factory=list)
    timestamp: str


class RiskOverrideResponse(ResponseSchema):
    status: str = "success"
    message: str = ""
    updated: Dict[str, Any] = Field(default_factory=dict)
    current_overrides: Dict[str, Any] = Field(default_factory=dict)
    effective_config: Dict[str, Any] = Field(default_factory=dict)
