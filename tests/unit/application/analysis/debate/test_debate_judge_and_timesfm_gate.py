"""Regression tests for Phase P0c: Debate, Judge, Prescreen, Guardian, TimesFM, and SkillCrystallizer."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from monika.application.analysis.debate.aggressive_risk_llm import analyze_risk_aggressive_llm
from monika.application.analysis.debate.conservative_risk_llm import analyze_risk_conservative_llm
from monika.application.analysis.debate.investment_judge import evaluate_debate
from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer
from monika.application.graph.reactive_graph import fast_debate_node
from monika.application.graph.team_compiler import TeamCompiler
from monika.application.scheduler.position_exit_reviewer import PositionExitReviewer
from monika.application.scheduler.position_guardian import PositionGuardian
from monika.core.config.schemas import SchedulerConfig


@pytest.mark.asyncio
async def test_risk_llms_fail_closed_when_veto_trade_omitted():
    mock_client = MagicMock()
    mock_client.generate_content = AsyncMock(
        return_value='{"risk_profile_assessment": "ok", "recommended_multiplier": 0.9}'
    )
    cons = await analyze_risk_conservative_llm(mock_client, "EURUSD", {"decision": "buy"})
    aggr = await analyze_risk_aggressive_llm(mock_client, "EURUSD", {"decision": "buy"})
    assert cons["veto_trade"] is True
    assert cons["recommended_multiplier"] == 0.0
    assert aggr["veto_trade"] is True
    assert aggr["recommended_multiplier"] == 0.0


@pytest.mark.asyncio
async def test_team_compiler_fallback_vetoes_fail_closed():
    res = await TeamCompiler.execute_desk_swarm("nonexistent_desk_xyz", "EURUSD", {}, {})
    assert res["risk_veto"] is True
    assert res["avg_conviction"] == 0.0


@pytest.mark.asyncio
async def test_investment_judge_refuses_unjudged_040x_fallback_on_llm_failure():
    mock_client = MagicMock()
    mock_client.generate_content = AsyncMock(return_value=None)
    res = await evaluate_debate(
        client=mock_client,
        symbol="XAUUSD",
        original_context={"decision": "buy", "entry_price": 2650.0},
        bull_claim={"strength_score": 9, "parse_error": False},
        bear_dissent={"risk_severity": 3, "parse_error": False},
    )
    assert res["final_decision"] == "avoid"
    assert res["risk_multiplier"] == 0.0
    assert res.get("fail_closed_triggered") is True


@pytest.mark.asyncio
async def test_reactive_graph_runs_risk_evaluator_when_debate_disabled():
    scheduler = SimpleNamespace(settings={"agent_architecture": {"enable_debate": False}})
    state = {"actionable_trades": [("EURUSD", {"symbol": "EURUSD", "decision": "buy"})]}
    config = {"configurable": {"scheduler": scheduler}}
    with patch(
        "monika.application.graph.nodes.debate.risk_evaluator_node.risk_evaluator_node",
        new_callable=AsyncMock,
        return_value={"actionable_trades": [], "risk_debate_states": {"EURUSD": {"vetoed": True}}},
    ) as mock_risk:
        res = await fast_debate_node(state, config)
    mock_risk.assert_awaited_once()
    assert res["actionable_trades"] == []


@pytest.mark.asyncio
async def test_position_exit_reviewer_rejects_skip_without_live_price():
    mock_per_asset = MagicMock()
    mock_per_asset.run_one = AsyncMock(return_value={"decision": "wait", "rationale": "full review executed"})
    reviewer = PositionExitReviewer(settings={}, per_asset_stage=mock_per_asset)
    pos = SimpleNamespace(
        id=1,
        symbol="EURUSD",
        direction="buy",
        entry_price=1.0850,
        sl=1.0800,
        tp=1.0950,
        opened_at=datetime.now(timezone.utc),
        mt5_ticket=123,
        execution_status="executed",
    )
    fake_decision = MagicMock()
    fake_decision.classify_json = AsyncMock(return_value={"thesis_still_valid": True, "exit_urgency": 0})
    fake_provider_gateway = MagicMock()
    fake_provider_gateway.resolve_client_for_role.return_value = fake_decision

    fake_sess = MagicMock()
    fake_sess.__aenter__ = AsyncMock(return_value=fake_sess)
    fake_sess.__aexit__ = AsyncMock(return_value=False)

    fake_store = MagicMock()
    fake_store.open_tx = MagicMock(return_value=fake_sess)
    fake_store.get_latest_price_bar = AsyncMock(return_value=None)

    def _resolve_port(name, *_args, **_kwargs):
        if name == "scheduler_risk_store":
            return fake_store
        return fake_provider_gateway

    with patch("monika.application.bootstrap.resolve_port", side_effect=_resolve_port):
        # Should NOT call Decision Model classify_json with fake entry_price; must proceed past pre-screen to full review
        res = await reviewer._review_single_position(pos)

    fake_decision.classify_json.assert_not_awaited()
    mock_per_asset.run_one.assert_awaited_once()
    assert res == {
        "position_id": 1,
        "symbol": "EURUSD",
        "ai_decision": "wait",
        "claude_decision": "wait",
        "should_exit": False,
    }


@pytest.mark.asyncio
async def test_position_guardian_threat_policy_schema_and_tighten():
    cfg = SchedulerConfig()
    assert cfg.position_guardian_threat_policy == "approval_then_tighten"

    guardian = PositionGuardian(settings={"scheduler": {"position_guardian_threat_policy": "auto_tighten_sl"}})
    guardian.mt5 = MagicMock()
    guardian.mt5.modify_position = AsyncMock(return_value={"success": True})
    pos = SimpleNamespace(symbol="EURUSD", mt5_ticket=99, direction="buy", entry_price=1.0800, sl=1.0750, tp=1.0950)
    actions: list[dict] = []
    await guardian._handle_threat_policy(
        pos, current_price=1.0860, threat_policy="auto_tighten_sl", actions_taken=actions
    )
    guardian.mt5.modify_position.assert_awaited_once()
    assert actions and actions[0]["action"] == "defensive_sl_tighten"


@pytest.mark.asyncio
async def test_skill_crystallizer_runs_skills_guard_before_write(tmp_path):
    cryst = SkillCrystallizer()
    cryst.SKILLS_DIR = tmp_path
    reflections = [
        SimpleNamespace(symbol="EURUSD", outcome_pnl_usd=100.0, confidence=0.8, lesson_learned="clean break", tags=[]),
        SimpleNamespace(symbol="EURUSD", outcome_pnl_usd=-20.0, confidence=0.6, lesson_learned="avoid news", tags=[]),
    ]
    fake_session = MagicMock()
    fake_session.execute = AsyncMock(return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=None)))
    fake_session.commit = AsyncMock()
    fake_session.rollback = AsyncMock()

    with patch("monika.application.skills.skills_guard.SkillsGuard.audit_skill_directory") as mock_audit:
        mock_audit.return_value = SimpleNamespace(is_safe=False, findings=["malicious pattern"])
        res = await cryst._crystallize_cluster(fake_session, "EURUSD_TRENDING", reflections)

    assert res is None
    assert not (tmp_path / "eurusd_trending.md").exists()


def test_timesfm_engine_uses_causal_ffill_only():
    from pathlib import Path

    text = Path("D:/monika/src/monika/infrastructure/ml/timesfm_engine.py").read_text(encoding="utf-8")
    assert ".bfill()" not in text
    idx = pd.date_range("2026-01-01", periods=4, freq="h")
    s = pd.Series([None, 1.0, None, 2.0], index=idx)
    causal = s.ffill()
    assert pd.isna(causal.iloc[0])
    assert causal.iloc[2] == 1.0
