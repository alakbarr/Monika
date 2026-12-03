"""Unit tests for deterministic multi-persona risk evaluation and portfolio decision."""

from __future__ import annotations

from monika.application.analysis.debate.deterministic_risk import (
    analyze_risk_aggressive,
    analyze_risk_conservative,
    analyze_risk_neutral,
    make_portfolio_decision_deterministic,
)


def _healthy_context() -> dict:
    return {
        "symbol": "EURUSD",
        "decision": "BUY",
        "confluence_score": 12,
        "priced_in_score": 3,
        "rr_ratio": 2.5,
        "sl_beyond_structure": True,
        "actual_risk_state": {
            "daily_pnl_pct": -0.2,
            "portfolio_heat_pct": 1.0,
            "open_positions_count": 1,
        },
        "recent_sl_streak_this_symbol": 0,
        "correlated_open_positions": 0,
    }


def test_deterministic_risk_personas_approve_healthy_setup() -> None:
    ctx = _healthy_context()
    cons = analyze_risk_conservative(ctx)
    agg = analyze_risk_aggressive(ctx, min_rr_ratio=1.5)
    neu = analyze_risk_neutral(ctx, min_rr_ratio=1.5)
    pm = make_portfolio_decision_deterministic({"conservative": cons, "aggressive": agg, "neutral": neu})

    assert cons["veto_trade"] is False
    assert agg["veto_trade"] is False
    assert neu["veto_trade"] is False
    assert pm["approval"] is True
    assert pm["recommended_risk_multiplier"] > 0.0


def test_deterministic_conservative_vetoes_daily_drawdown_breach() -> None:
    ctx = _healthy_context()
    ctx["actual_risk_state"]["daily_pnl_pct"] = -2.5
    cons = analyze_risk_conservative(ctx)
    assert cons["veto_trade"] is True
    assert cons["recommended_multiplier"] == 0.0


def test_deterministic_aggressive_vetoes_missing_structure() -> None:
    ctx = _healthy_context()
    ctx["sl_beyond_structure"] = False
    agg = analyze_risk_aggressive(ctx, min_rr_ratio=1.5)
    assert agg["veto_trade"] is True
    assert agg["recommended_multiplier"] == 0.0


def test_deterministic_neutral_vetoes_substandard_rr() -> None:
    ctx = _healthy_context()
    ctx["rr_ratio"] = 0.8
    neu = analyze_risk_neutral(ctx, min_rr_ratio=1.5)
    assert neu["veto_trade"] is True
    assert neu["recommended_multiplier"] == 0.0


def test_deterministic_portfolio_decision_fails_closed_on_veto() -> None:
    pm = make_portfolio_decision_deterministic(
        {
            "conservative": {"veto_trade": True, "recommended_multiplier": 0.0, "risk_profile_assessment": "DD breach"},
            "aggressive": {"veto_trade": False, "recommended_multiplier": 1.0},
            "neutral": {"veto_trade": False, "recommended_multiplier": 1.0},
        }
    )
    assert pm["approval"] is False
    assert pm["recommended_risk_multiplier"] == 0.0
