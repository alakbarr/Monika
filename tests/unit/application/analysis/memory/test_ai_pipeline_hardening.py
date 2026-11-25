"""Regression tests for Batch 2 AI pipeline hardening: confluence SSoT, arbitration, memory, calibration, prompts."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.debate.bear_analyst import generate_bear_dissent
from monika.application.analysis.memory.progressive_loader import ProgressivePlaybookLoader
from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer
from monika.application.analysis.stages.per_asset.context_helpers import SYSTEM_PROMPT_STATIC
from monika.application.calibration.confidence_calibrator import fit_platt_scaling
from monika.application.graph.nodes.debate.debate_judge_node import debate_judge_node
from monika.application.graph.nodes.risk.quant_arbitration import run_quant_arbitration


@pytest.mark.asyncio
async def test_debate_judge_enforces_configured_min_confluence_10_on_override() -> None:
    """When auto_execute_min_confluence=10, judge WAIT->BUY override rejects cs=9 and accepts cs=10."""

    async def _run(score: int) -> dict:
        ana = SimpleNamespace(
            id=1,
            symbol="XAUUSD",
            decision="wait",
            confidence=0.80,
            confluence_score=score,
            entry_price=2600.0,
            entry_zone=None,
            stop_loss=2585.0,
            take_profit=2630.0,
            risk_multiplier=1.0,
            was_debate_modified=False,
            debate_summary=None,
            debate_bull_thesis=None,
            debate_bear_dissent=None,
            debate_verdict=None,
            debate_reason=None,
            decision_source="ai_stage2",
            rationale="Init",
        )
        fake_store = MagicMock()
        fake_store.get_asset_analysis = AsyncMock(return_value=ana)
        fake_store.emit_trading_event = AsyncMock()
        fake_store.commit_tx = AsyncMock()

        @asynccontextmanager
        async def _fake_session():
            yield SimpleNamespace()  # no .execute -> uses precomputed_confluence path

        verdict = {
            "final_decision": "buy",
            "risk_multiplier": 0.75,
            "judge_verdict": "Override wait to buy",
            "entry_price": 2600.0,
            "stop_loss": 2585.0,
            "take_profit": 2630.0,
        }
        state = {
            "cycle_id": "cyc_1",
            "actionable_trades": [("XAUUSD", {"analysis_id": 1, "decision": "wait"})],
            "precomputed_confluence": {"XAUUSD": {"buy_score": score}},
            "debate_states": {
                "XAUUSD": {
                    "original_context": {"decision": "wait", "entry_price": 2600.0},
                    "verified_bull_claim": {"bull_thesis": "Strong trend", "cited_facts": ["a", "b"]},
                    "bear_dissent": {"bear_dissent": "Minor risk", "cited_facts": ["c", "d"]},
                    "fact_sheet": {"specialist_consensus": {"unanimous_agreement": False}},
                }
            },
            "investment_verdicts": {},
        }
        scheduler = SimpleNamespace(
            settings={
                "trading": {"auto_execute_min_confluence": 10},
                "agent_architecture": {"enable_debate": True},
            }
        )
        with (
            patch(
                "monika.application.bootstrap.resolve_port",
                return_value=fake_store,
            ),
            patch(
                "monika.application.graph.nodes.debate.debate_judge_node.get_session",
                _fake_session,
            ),
            patch(
                "monika.application.graph.nodes.debate.debate_judge_node.get_client_for_task",
                return_value=MagicMock(),
            ),
            patch(
                "monika.application.graph.nodes.debate.debate_judge_node.evaluate_debate",
                AsyncMock(return_value=verdict),
            ),
        ):
            res = await debate_judge_node(state, config={"configurable": {"scheduler": scheduler}})
        return {"res": res, "ana": ana}

    blocked = await _run(9)
    assert blocked["ana"].decision == "wait"
    assert blocked["res"]["investment_verdicts"]["XAUUSD"]["final_decision"] == "wait"

    allowed = await _run(10)
    assert allowed["ana"].decision == "buy"
    assert allowed["res"]["investment_verdicts"]["XAUUSD"]["final_decision"] == "buy"


@pytest.mark.asyncio
async def test_quant_arbitration_lowercases_decision_sets_price_and_attaches_scorecard() -> None:
    """run_quant_arbitration lowercases SELL->sell, fills price_at_analysis, and attaches scorecard on concordant."""
    ana = SimpleNamespace(
        id=42,
        symbol="XAUUSD",
        decision="SELL",
        confidence=0.80,
        confluence_score=None,
        entry_price=2610.0,
        stop_loss=2625.0,
        take_profit=2580.0,
        price_at_analysis=None,
        risk_multiplier=1.0,
        decision_source="ai_stage2",
        arbitration_reason="",
        source_strategy_id=None,
    )
    fake_store = MagicMock()
    fake_store.get_latest_vix_close = AsyncMock(return_value=18.0)
    fake_store.get_asset_analysis = AsyncMock(return_value=ana)
    fake_store.commit_tx = AsyncMock()

    @asynccontextmanager
    async def _fake_session():
        yield MagicMock()

    arb_res = SimpleNamespace(
        decision="SELL",
        confidence=0.85,
        risk_multiplier=1.0,
        selected_source="concordant",
        arbitration_reason="Concordant quant confirmation",
        source_strategy_id="metals_donchian_trend",
        entry_price=2610.0,
        stop_loss=2625.0,
        take_profit=2580.0,
        meta={"evidence_status": "validated"},
    )
    mock_arb = MagicMock()
    mock_arb.arbitrate = AsyncMock(return_value=arb_res)
    scheduler = SimpleNamespace(settings={"trading": {"decision_mode": "hybrid"}})
    actionable = [
        (
            "XAUUSD",
            {
                "analysis_id": 42,
                "decision": "SELL",
                "confidence": 0.80,
                "entry_price": 2610.0,
                "stop_loss": 2625.0,
                "take_profit": 2580.0,
                "success": True,
            },
        )
    ]

    with (
        patch("monika.application.bootstrap.resolve_port", return_value=fake_store),
        patch("monika.application.graph.nodes.risk.quant_arbitration.get_session", _fake_session),
        patch("monika.application.analysis.arbitration.signal_arbitrator.SignalArbitrator", return_value=mock_arb),
        patch(
            "monika.application.analysis.calculators.technical_regime_calculator.classify_market_regime",
            AsyncMock(return_value={"regime": "TREND"}),
        ),
        patch(
            "monika.application.analysis.strategies.registry.StrategyRegistry.evaluate_all",
            AsyncMock(return_value=[]),
        ),
        patch(
            "monika.application.graph.nodes.risk.quant_arbitration.resolve_and_repair_levels",
            AsyncMock(return_value=None),
        ),
    ):
        filtered, _ = await run_quant_arbitration(scheduler, actionable, {}, {})

    assert len(filtered) == 1
    assert ana.decision == "sell"
    assert ana.price_at_analysis == pytest.approx(2610.0)
    assert filtered[0][1]["decision"] == "sell"
    assert filtered[0][1].get("quant_scorecard") is not None


def test_platt_calibrator_positive_base_rate_sign() -> None:
    """fit_platt_scaling initial intercept b must be positive when positive rate > 50%."""
    confs = [0.60, 0.65, 0.70, 0.72, 0.75, 0.78, 0.80, 0.82, 0.85, 0.62]
    outs = [1, 1, 1, 1, 1, 1, 1, 1, 1, 0]
    _, b0 = fit_platt_scaling(confs, outs, max_iter=0)
    assert b0 > 0.0
    a, b = fit_platt_scaling(confs, outs, max_iter=50)
    assert (a * 0.80 + b) > 0.0


def test_progressive_loader_round_robin_deprecated_filter_and_delimiter_regex(tmp_path: Path) -> None:
    """Level 0 deduplicates deprecated skills via round-robin; Level 1 uses delimiter regex & skips deprecated."""
    trading_dir = tmp_path / "trading"
    playbooks = trading_dir / "playbooks"
    cryst = tmp_path / "crystallized"
    playbooks.mkdir(parents=True)
    cryst.mkdir(parents=True)

    # Deprecated crystallized skill dir + active crystallized skill file
    dep_dir = cryst / "old_skill"
    dep_dir.mkdir()
    (dep_dir / "SKILL.md").write_text("---\nstatus: deprecated\ndescription: Old\n---\nOld body", encoding="utf-8")
    (cryst / "xauusd_edge.md").write_text(
        "---\nstatus: active\ndescription: Gold edge\n---\nActive gold crystallized", encoding="utf-8"
    )
    (cryst / "ethusd.md").write_text("---\nstatus: deprecated\n---\nDeprecated eth", encoding="utf-8")

    # Playbooks: 3 audusd files + 1 xauusd + 1 deprecated + 1 consolidation (trap for SOL) + long entries for 920-cap
    for i in range(3):
        (playbooks / f"audusd_setup_{i}.md").write_text(
            f"---\ndescription: AUD setup {i} {'x' * 95}\n---\nBody", encoding="utf-8"
        )
    (playbooks / "xauusd_london.md").write_text(
        f"---\ndescription: XAU London {'y' * 95}\n---\nXAU London body", encoding="utf-8"
    )
    (playbooks / "eurusd_old.md").write_text("---\nstatus: deprecated\n---\nOld EUR", encoding="utf-8")
    (playbooks / "consolidation.md").write_text(
        f"---\ndescription: Market consolidation {'z' * 95}\n---\nConsolidation body", encoding="utf-8"
    )
    for idx in range(7):
        (playbooks / f"z{idx}_extra.md").write_text(
            f"---\nname: Z{idx} Extended Institutional Strategy Framework Reference {'A' * 55}\ndescription: Extra symbol {idx} {'w' * 55}\n---\nExtra body",
            encoding="utf-8",
        )

    smc_dir = trading_dir / "smc-ict-playbook"
    smc_dir.mkdir()
    (smc_dir / "SKILL.md").write_text("---\nstatus: active\n---\nGeneric SMC Fallback", encoding="utf-8")

    # Exercise default base_dir initialization cleanly
    default_loader = ProgressivePlaybookLoader()
    assert default_loader.base_dir.name == "trading"

    loader = ProgressivePlaybookLoader(base_dir=str(trading_dir))

    lvl0 = loader.get_level0_index()
    assert "Old Skill" not in lvl0
    assert "Eurusd Old" not in lvl0
    assert "Xauusd Edge" in lvl0
    assert "Audusd Setup 0" in lvl0
    assert "Xauusd London" in lvl0
    assert len(lvl0) <= 1050

    lvl1_xau = loader.get_level1_playbook("XAUUSD")
    assert lvl1_xau is not None and "Active gold crystallized" in lvl1_xau

    lvl1_eth = loader.get_level1_playbook("ETHUSD")
    assert lvl1_eth is not None and "Generic SMC Fallback" in lvl1_eth

    lvl1_sol = loader.get_level1_playbook("SOL")
    assert lvl1_sol is not None and "Generic SMC Fallback" in lvl1_sol


@pytest.mark.asyncio
async def test_bear_analyst_has_no_fake_examples_and_supports_wait_in_conflict() -> None:
    """Bear analyst schema must not leak fake numbers and conflict mode allows standing aside."""
    captured: dict = {}

    async def _fake_invoke(**kwargs):
        captured.update(kwargs)
        return {"bear_dissent": "Wait", "bear_confidence": 0.4}

    with patch(
        "monika.application.analysis.debate.bear_analyst.invoke_validated_json_with_repair",
        side_effect=_fake_invoke,
    ):
        await generate_bear_dissent(
            client=MagicMock(),
            symbol="XAUUSD",
            original_context={"decision": "conflict_adjudication"},
            bull_claim={},
            fact_sheet="Spot=2600",
        )

    sys_prompt = captured.get("system_prompt", "")
    schema = captured.get("schema") or captured.get("json_schema") or {}
    schema_desc = schema.get("properties", {}).get("cited_facts", {}).get("description", "")
    assert "WAIT" in sys_prompt
    assert "2.45" not in schema_desc
    assert "28.5" not in schema_desc


def test_skill_crystallizer_and_context_helpers_rubric_consistency() -> None:
    """Crystallizer uses 10/20 threshold and context_helpers aligns SL/RR guidance."""
    md = SkillCrystallizer._render_skill_markdown(
        cluster_key="XAUUSD_TREND",
        symbol="XAUUSD",
        normalized_regime="TREND",
        timeframe="H4",
        min_rr=1.5,
        win_rate=0.72,
        win_count=9,
        sample_size=12,
        avg_conf=0.81,
        total_pnl=450.0,
        reliability_status="RELIABLE",
        rules_body="- Follow trend.",
    )
    assert "10 / 20" in md
    assert "7.5 / 14.0" not in md
    assert "1.50" in SYSTEM_PROMPT_STATIC
    assert "50-80% of 5-day ADR" in SYSTEM_PROMPT_STATIC
