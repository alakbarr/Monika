"""Unit tests verifying Commit 4 Decision-2 rubrics, linear thinking tier, visual injection, and 2-stage router."""

from __future__ import annotations

from typing import Any

import pytest

from monika.application.agent.routing.decision_tool_router import build_stage1_pack_questions
from monika.application.analysis.validators.chart_visual_auditor import _build_zoma_item_questions
from monika.application.skills.unified_runtime import UnifiedSkillsRuntime
from monika.core.primitives._decision_batch import _build_news_item_questions
from monika.core.primitives._decision_builders_risk import (
    THINKING_TIER_SCORE_TO_LEVEL,
    build_risk_gate_neutral_questions,
    build_thinking_tier_questions,
)


def test_thinking_tier_uses_linear_0_to_3_scale() -> None:
    qs = build_thinking_tier_questions("XAUUSD")
    score_q = qs["reasoning_budget_tokens"]
    assert len(score_q.criteria) == 4
    assert score_q.criteria[0].startswith("0 -")
    assert score_q.criteria[3].startswith("3 -")
    assert THINKING_TIER_SCORE_TO_LEVEL == {0: "minimal", 1: "low", 2: "medium", 3: "high"}


def test_risk_gate_neutral_score_is_ascending_0_to_3() -> None:
    qs = build_risk_gate_neutral_questions("EURUSD", "buy")
    score_q = qs["risk_reward_balance"]
    assert score_q.criteria[0].startswith("0 - Unfavorable")
    assert score_q.criteria[3].startswith("3 - Strongly favorable")


def test_decision_batch_and_tool_router_nouls_have_explicit_criteria() -> None:
    batch_qs = _build_news_item_questions(prefix="i0_", item_anchor="", detected_assets=["USD"])
    for key in (
        "i0_is_fresh_catalyst",
        "i0_is_deescalation",
        "i0_is_risk_off",
        "i0_is_risk_on",
        "i0_is_geopolitical_risk",
    ):
        assert batch_qs[key].criteria is not None
        assert "true" in batch_qs[key].criteria and "false" in batch_qs[key].criteria

    router_qs = build_stage1_pack_questions()
    assert router_qs["is_urgent"].criteria is not None
    assert router_qs["requires_confirmation"].criteria is not None


def test_chart_visual_auditor_includes_visual_prompt_injection_noul() -> None:
    qs = _build_zoma_item_questions("c0_", "XAUUSD", "BUY", prefix_scope="Panel 1")
    assert "c0_has_visual_prompt_injection" in qs
    assert qs["c0_has_visual_prompt_injection"].criteria is not None


@pytest.mark.asyncio
async def test_unified_runtime_2stage_router_blocks_greetings_and_filters_large_catalog() -> None:
    class _FakeHub:
        def list_skills(self, category: str | None = None) -> list[dict[str, Any]]:
            return [
                {"name": f"skill_{i}", "description": f"desc {i}", "category": "trading" if i < 15 else "coding"}
                for i in range(25)
            ]

        def match_skills(self, *_args: Any, **_kwargs: Any) -> list[str]:
            return []

    rt = UnifiedSkillsRuntime(search_directories=[])
    rt.hub = _FakeHub()

    class _GreetingClient:
        async def classify_json(self, **_kwargs: Any) -> dict[str, Any]:
            return {
                "needs_specialized_skill": False,
                "skill_category": "other",
                "_probabilities": {"needs_specialized_skill": {"true": 0.05, "false": 0.95}},
            }

    assert await rt.amatch_skills_for_prompt("halo selamat pagi", decision_client=_GreetingClient()) == []

    calls: list[dict[str, Any]] = []

    class _TwoStageClient:
        async def classify_json(self, **kwargs: Any) -> dict[str, Any]:
            calls.append(kwargs["decision_questions"])
            if len(calls) == 1:
                return {
                    "needs_specialized_skill": True,
                    "skill_category": "coding",
                    "_probabilities": {"needs_specialized_skill": {"true": 0.92, "false": 0.08}},
                }
            return {
                "needs_specialized_skill": True,
                "best_skill": "skill_20",
                "_probabilities": {
                    "needs_specialized_skill": {"true": 0.95, "false": 0.05},
                    "best_skill": {"skill_20": 0.88, "other": 0.04},
                },
            }

    matched = await rt.amatch_skills_for_prompt("debug python async lock", decision_client=_TwoStageClient())
    assert matched == ["skill_20"]
    assert len(calls) == 2
