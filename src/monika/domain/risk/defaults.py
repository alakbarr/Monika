"""Domain risk-parameter defaults (SSOT for RiskGate, ApprovalHub mandates, and evaluators).

Re-exports contract defaults from ``monika.core.config.risk_defaults`` and defines
domain-specific runtime defaults so fallbacks stay synchronized in one place.
"""

from __future__ import annotations

from monika.core.config.risk_defaults import (
    DEFAULT_AI_RISK_MULTIPLIER,
    DEFAULT_ALLOW_HEDGING,
    DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE,
    DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE,
    DEFAULT_CORE_CONFLUENCE_SCORE,
    DEFAULT_MAX_CONFLUENCE_SCORE,
    DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT,
    DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT,
    DEFAULT_MIN_RR_RATIO,
    DEFAULT_VIX_THRESHOLDS,
)

DEFAULT_RISK_PER_TRADE_PCT: float = 1.0
DEFAULT_MAX_PORTFOLIO_HEAT_PCT: float = 4.0
DEFAULT_MAX_CONCURRENT_POSITIONS: int = 5
DEFAULT_MAX_DAILY_TRADES: int = 3
DEFAULT_US_EQUITY_MAX_CONCURRENT: int = 10
DEFAULT_METALS_MAX_CONCURRENT: int = 2
DEFAULT_METALS_RISK_MULTIPLIER: float = 0.85
DEFAULT_CORRELATION_LIMIT: int = 3
DEFAULT_CORRELATION_ROLLING_DAYS: int = 30
DEFAULT_CORRELATION_THRESHOLD: float = 0.65
DEFAULT_NEWS_WINDOW_MINUTES: int = 15

DEFAULT_MANDATE_MAX_RISK_PER_TRADE_PCT: float = 2.0
DEFAULT_MANDATE_MAX_DAILY_DRAWDOWN_PCT: float = 5.0
DEFAULT_MANDATE_MAX_OPEN_POSITIONS: int = 5
DEFAULT_MANDATE_MAX_LEVERAGE: float = 30.0
DEFAULT_MANDATE_TTL_DAYS: float = 30.0


def resolve_risk_pct_per_trade(risk_cfg: dict[str, object]) -> float:
    """Resolve canonical or legacy risk-per-trade percentage with fail-closed default fallback."""
    val = (
        risk_cfg.get("risk_percent_per_trade")
        or risk_cfg.get("max_risk_per_trade_percent")
        or risk_cfg.get("risk_per_trade_pct")
        or risk_cfg.get("max_risk_per_trade_pct")
        or DEFAULT_RISK_PER_TRADE_PCT
    )
    return (
        float(val) if isinstance(val, (int, float, str)) and not isinstance(val, bool) else DEFAULT_RISK_PER_TRADE_PCT
    )


__all__ = [
    "DEFAULT_AI_RISK_MULTIPLIER",
    "DEFAULT_ALLOW_HEDGING",
    "DEFAULT_AUTO_EXECUTE_MIN_CONFIDENCE",
    "DEFAULT_AUTO_EXECUTE_MIN_CONFLUENCE",
    "DEFAULT_CORE_CONFLUENCE_SCORE",
    "DEFAULT_CORRELATION_LIMIT",
    "DEFAULT_CORRELATION_ROLLING_DAYS",
    "DEFAULT_CORRELATION_THRESHOLD",
    "DEFAULT_MANDATE_MAX_DAILY_DRAWDOWN_PCT",
    "DEFAULT_MANDATE_MAX_LEVERAGE",
    "DEFAULT_MANDATE_MAX_OPEN_POSITIONS",
    "DEFAULT_MANDATE_MAX_RISK_PER_TRADE_PCT",
    "DEFAULT_MANDATE_TTL_DAYS",
    "DEFAULT_MAX_CONCURRENT_POSITIONS",
    "DEFAULT_MAX_CONFLUENCE_SCORE",
    "DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT",
    "DEFAULT_MAX_DAILY_TRADES",
    "DEFAULT_MAX_PORTFOLIO_HEAT_PCT",
    "DEFAULT_MAX_WEEKLY_DRAWDOWN_PERCENT",
    "DEFAULT_METALS_MAX_CONCURRENT",
    "DEFAULT_METALS_RISK_MULTIPLIER",
    "DEFAULT_MIN_RR_RATIO",
    "DEFAULT_NEWS_WINDOW_MINUTES",
    "DEFAULT_RISK_PER_TRADE_PCT",
    "DEFAULT_US_EQUITY_MAX_CONCURRENT",
    "DEFAULT_VIX_THRESHOLDS",
    "resolve_risk_pct_per_trade",
]
