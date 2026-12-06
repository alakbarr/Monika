"""Tests for P5-B rolling analyst Brier ledger and hardened InvestmentJudge fatal-flaw rules."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.analysis.debate.analyst_brier_ledger import (
    compute_analyst_brier_snapshot,
    detect_same_model_groupthink,
    inject_brier_context,
    score_closed_trades_brier,
)
from monika.application.analysis.debate.investment_judge import evaluate_debate
from monika.domain.ports.analytics_store_port import ClosedTradeWithAnalysis


def test_detect_same_model_groupthink_branches() -> None:
    assert detect_same_model_groupthink(None) is False
    assert detect_same_model_groupthink({"llm": "not-dict"}) is False
    assert detect_same_model_groupthink({"llm": {"task_roles": "not-dict"}}) is False
    assert (
        detect_same_model_groupthink(
            {"llm": {"task_roles": {"debate_bull": {"primary": "m1"}, "debate_bear": {"primary": ""}}}}
        )
        is False
    )
    assert (
        detect_same_model_groupthink(
            {
                "llm": {
                    "task_roles": {
                        "debate_bull": {"primary": "gemini-3-flash"},
                        "debate_bear": {"primary": "claude-sonnet"},
                        "debate_judge": {"primary": "gemini-3-flash"},
                    }
                }
            }
        )
        is False
    )
    assert (
        detect_same_model_groupthink(
            {
                "llm": {
                    "task_roles": {
                        "debate_bull": {"primary": "gemini-3-pro"},
                        "debate_bear": {"primary": "GEMINI-3-PRO"},
                        "debate_judge": {"primary": "gemini-3-pro"},
                    }
                }
            }
        )
        is True
    )


def test_score_closed_trades_brier_shrinkage_and_specialists() -> None:
    empty_res = score_closed_trades_brier([], prior_k=15)
    assert empty_res["bull_brier_score"] == 0.25
    assert empty_res["bear_brier_score"] == 0.25
    assert empty_res["specialist_brier_scores"] == {"technical": 0.25, "sentiment": 0.25, "macro": 0.25}

    rows = [
        ClosedTradeWithAnalysis(
            trade=SimpleNamespace(direction="buy", profit_loss=120.0, exit_reason="tp_hit", pnl_pct=1.2),
            decision="buy",
            specialist_biases_json=json.dumps(
                {"biases": {"technical": "bullish", "sentiment": "bearish", "macro": "neutral"}}
            ),
            confidence=85.0,
        ),
        ClosedTradeWithAnalysis(
            trade=SimpleNamespace(direction="sell", profit_loss=90.0, exit_reason="tp_hit", pnl_pct=0.9),
            decision="sell",
            specialist_biases_json="{bad json",
            confidence=float("nan"),
        ),
        ClosedTradeWithAnalysis(
            trade=SimpleNamespace(direction="wait", profit_loss=0.0, exit_reason="manual_close", pnl_pct=0.0),
            decision="wait",
            specialist_biases_json=json.dumps(["unexpected-list"]),
            confidence=None,
        ),
    ]
    res = score_closed_trades_brier(rows, prior_k=15)
    assert res["bull_samples"] == 2
    assert res["bear_samples"] == 2
    assert res["bull_brier_score"] != 0.25
    assert res["specialist_brier_scores"]["technical"] < 0.25
    assert res["specialist_brier_scores"]["sentiment"] > 0.25


@pytest.mark.asyncio
async def test_compute_analyst_brier_snapshot_and_inject_context() -> None:
    # No store & no container port -> falls back to shrunk neutral prior cleanly
    snap_empty = await compute_analyst_brier_snapshot(None, settings=None, store=None)
    assert snap_empty["bull_brier_score"] == 0.25
    assert snap_empty["same_model_groupthink_warning"] is False

    # Groupthink + store exception fallback
    failing_store = SimpleNamespace(list_closed_trades_with_analysis=AsyncMock(side_effect=RuntimeError("db offline")))
    gt_settings = {
        "llm": {
            "task_roles": {
                "debate_bull": {"primary": "m1"},
                "debate_bear": {"primary": "m1"},
                "debate_judge": {"primary": "m1"},
            }
        }
    }
    snap_err = await compute_analyst_brier_snapshot(object(), settings=gt_settings, store=failing_store)
    assert snap_err["bull_brier_score"] == 0.25
    assert snap_err["same_model_groupthink_warning"] is True

    # Working store with rows + container fallback resolution (lines 29-31)
    from monika.core.container import get_container

    rows = [
        ClosedTradeWithAnalysis(
            trade=SimpleNamespace(direction="buy", profit_loss=50.0, exit_reason="tp_hit", pnl_pct=0.8),
            decision="buy",
            specialist_biases_json=None,
            confidence=0.80,
        )
    ]
    ok_store = SimpleNamespace(list_closed_trades_with_analysis=AsyncMock(return_value=rows))
    container = get_container()
    orig_store = container.get_port("analytics_query_store", None)
    container.set_port("analytics_query_store", ok_store)
    try:
        snap_ok = await compute_analyst_brier_snapshot(object(), settings={}, window=10, prior_k=15, store=None)
    finally:
        container.set_port("analytics_query_store", orig_store)
    assert snap_ok["bull_samples"] == 1
    assert snap_ok["bull_brier_score"] < 0.25

    # Also test AnalyticsQueryRepository order_desc=True & limit>0 directly
    from monika.infrastructure.database.repositories.analytics_query_repository import (
        SqlAlchemyAnalyticsQueryRepository,
    )

    mock_exec_res = MagicMock()
    mock_exec_res.all.return_value = []
    fake_sess = SimpleNamespace(execute=AsyncMock(return_value=mock_exec_res))
    repo = SqlAlchemyAnalyticsQueryRepository()
    assert await repo.list_closed_trades_with_analysis(order_desc=True, limit=5, tx=fake_sess) == []

    ctx_injected = inject_brier_context(None, snap_ok)
    assert ctx_injected["bull_brier_score"] == snap_ok["bull_brier_score"]
    assert "specialist_brier_scores" in ctx_injected

    ctx_no_spec = inject_brier_context({"bull_brier_score": 0.11}, {"bear_brier_score": 0.22})
    assert ctx_no_spec["bull_brier_score"] == 0.11
    assert "specialist_brier_scores" not in ctx_no_spec


@pytest.mark.asyncio
async def test_investment_judge_fatal_flaw_10_immutable_and_invalid_brier_str() -> None:
    mock_client = MagicMock()
    mock_client.classify_json = AsyncMock(
        return_value={
            "final_decision": "buy",
            "reason": "Want to buy despite critical flaw",
            "risk_multiplier": 0.9,
            "rebuttal_verified_by_facts": True,
        }
    )

    # Severity 10 is an immutable fatal flaw even when Judge says rebuttal_verified_by_facts=True
    verdict = await evaluate_debate(
        mock_client,
        symbol="XAUUSD",
        original_context={
            "decision": "buy",
            "bull_brier_score": "invalid_float",
            "bear_brier_score": 0.20,
            "same_model_groupthink_warning": True,
        },
        bull_claim={"strength_score": 9},
        bear_dissent={"risk_severity": 10},
        bull_rebuttal={"bull_rebuttal": {"rebuttal_verified_by_facts": True}},
    )
    assert verdict["final_decision"] == "avoid"
    assert verdict["risk_multiplier"] == 0.0
    assert verdict["same_model_groupthink_warning"] is True
    assert verdict["brier_calibration"]["bull_brier"] == 0.25
