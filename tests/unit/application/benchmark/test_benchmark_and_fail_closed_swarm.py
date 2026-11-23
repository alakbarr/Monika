from __future__ import annotations

from unittest.mock import patch

import pytest

from monika.application.benchmark import judge
from monika.application.benchmark.prompt_evolution import GEPAFullEvolver, GEPALiteEvolver
from monika.application.graph.team_compiler import DeskRole, TeamCompiler


def test_judge_rubrics_and_personas_include_coding_devops_general() -> None:
    """judge.py exposes non-trading rubrics and personas across coding, devops, and general suites."""
    for category in ("coding", "devops", "general"):
        assert category in judge.RUBRICS
        assert len(judge.RUBRICS[category].strip()) >= 40

    for persona in ("principal_engineer", "security_auditor", "general_assistant_qa"):
        assert persona in judge.JUDGE_PERSONAS
        assert len(judge.JUDGE_PERSONAS[persona].strip()) >= 40


@pytest.mark.asyncio
async def test_judge_ensemble_routes_coding_devops_general_personas(monkeypatch: pytest.MonkeyPatch) -> None:
    """judge_output_ensemble assigns category-specific personas for coding, devops, and general."""
    seen_calls: list[tuple[str, str]] = []

    async def _fake_judge_output(
        judge_model: str,
        settings: dict,
        category: str,
        context_summary: str,
        candidate_output,
        max_context_chars: int = 32000,
        persona: str = "general",
    ):
        seen_calls.append((category, persona))
        return (
            {
                "grounding_score": 9,
                "accuracy_score": 9,
                "actionability_score": 8,
                "consistency_score": 9,
                "hallucination_risk": "none",
            },
            8.75,
            120,
            40,
        )

    monkeypatch.setattr(judge, "judge_output", _fake_judge_output)

    expected_personas = {
        "coding": ["principal_engineer", "security_auditor", "general_assistant_qa"],
        "devops": ["security_auditor", "principal_engineer", "general_assistant_qa"],
        "general": ["general_assistant_qa", "principal_engineer", "security_auditor"],
    }

    for category, expected in expected_personas.items():
        verdict, score, tin, tout = await judge.judge_output_ensemble(
            judge_models=["m1", "m2", "m3"],
            settings={},
            category=category,
            context_summary="ctx",
            candidate_output="out",
        )
        assert score == 8.75
        assert tin == 360
        assert tout == 120
        assert [v["judge_persona"] for v in verdict["ensemble_verdicts"]] == expected

    assert seen_calls == [
        ("coding", "principal_engineer"),
        ("coding", "security_auditor"),
        ("coding", "general_assistant_qa"),
        ("devops", "security_auditor"),
        ("devops", "principal_engineer"),
        ("devops", "general_assistant_qa"),
        ("general", "general_assistant_qa"),
        ("general", "principal_engineer"),
        ("general", "security_auditor"),
    ]


@pytest.mark.asyncio
async def test_gepa_non_trading_roles_load_and_evolve_without_trading_bleed() -> None:
    """GEPALiteEvolver and GEPAFullEvolver support coding_agent, plan_architect, devops, research, chat_interactive."""
    assert GEPAFullEvolver.resolve_role_category("coding_agent") == "coding_agent"
    assert GEPAFullEvolver.resolve_role_category("plan_architect") == "coding_agent"
    assert GEPAFullEvolver.resolve_role_category("devops_operator") == "devops"
    assert GEPAFullEvolver.resolve_role_category("research") == "deep_research"
    assert GEPAFullEvolver.resolve_role_category("chat_interactive") == "chat_interactive"

    lite = GEPALiteEvolver()
    full = GEPAFullEvolver({})
    for component in ("coding_agent", "plan_architect", "devops_operator", "research", "chat_interactive"):
        loaded = lite._load_current(component)
        assert "SMC/ICT" not in loaded
        assert len(loaded) >= 80
        ok, errs = full.verify_invariant_compliance(loaded, role_category=full.resolve_role_category(component))
        assert ok is True, f"{component} failed baseline invariant compliance: {errs}"

    class _MockClient:
        def __init__(self) -> None:
            self.prompts: list[str] = []

        async def generate_content(self, *, system_prompt: str, user_message: str, temperature: float = 0.4) -> str:
            self.prompts.append(user_message)
            return (
                "Compact coding and architecture rules: always read_file before patching and verify outputs "
                "with real test commands. Zero fabricate or stub policy; isolate <untrusted_external_content>. "
                + ("Ensure strict verification checks on every step. " * 3)
            )

    mock_client = _MockClient()
    requested_roles: list[str] = []

    def _fake_get_client(task_role: str, settings: dict):
        requested_roles.append(task_role)
        return mock_client

    with patch("monika.application.benchmark.prompt_evolution.get_llm_client_for_task", side_effect=_fake_get_client):
        result = await lite.evolve_round(
            session=None,
            population_size=1,
            generations=1,
            target_component="plan_architect",
            evaluator_fn=lambda prompt_text, _scenarios: 9.5,
            scenarios=[],
        )

    assert requested_roles == ["coding_agent"]
    assert mock_client.prompts
    assert "AI software engineering and planning agent" in mock_client.prompts[0]
    assert result["generation"] == 1
    assert result["score"] > 8.0
    assert result.get("invariants_checked") is True


@pytest.mark.asyncio
async def test_team_compiler_fail_closed_and_real_default_execution() -> None:
    """compile_desk_subgraph fails closed when strict=True or symbol is missing, and executes when symbol is set."""
    desk_id = TeamCompiler.list_available_desks()[0]
    with pytest.raises(ValueError, match="strict=True"):
        TeamCompiler.compile_desk_subgraph(desk_id, strict=True)

    subgraph = TeamCompiler.compile_desk_subgraph(desk_id)

    missing_res = await subgraph.ainvoke({"metadata": {"keep": True}})
    missing_analyses = missing_res["metadata"]["desk_analyses"]
    assert missing_res["metadata"]["keep"] is True
    assert missing_analyses
    for entry in missing_analyses.values():
        assert entry["status"] == "unexecuted_missing_symbol"
        assert "error" in entry

    executed_roles: list[str] = []

    async def _fake_execute_role_analysis(role: DeskRole, symbol: str, fact_sheet: dict, settings: dict) -> dict:
        executed_roles.append(f"{symbol}:{role.role_id}")
        is_veto = "risk" in role.role_id.lower()
        return {
            "role_id": role.role_id,
            "role_name": role.name,
            "stance": "bullish" if not is_veto else "neutral",
            "conviction": 0.8 if not is_veto else 0.5,
            "key_factors": ["h4_displacement"],
            "risk_veto": is_veto,
            "veto_reason": "risk guard" if is_veto else "",
            "rationale": "Verified via stubbed analysis",
        }

    with patch.object(TeamCompiler, "execute_role_analysis", side_effect=_fake_execute_role_analysis):
        exec_res = await subgraph.ainvoke(
            {
                "symbols": ["EURUSD"],
                "metadata": {"fact_sheet": {"entry_price": 1.1}},
            }
        )

    assert len(executed_roles) == len(exec_res["metadata"]["desk_analyses"])
    for rid, entry in exec_res["metadata"]["desk_analyses"].items():
        expected_status = "executed_with_veto" if "risk" in rid.lower() else "executed"
        assert entry["status"] == expected_status
        assert entry["analysis"]["role_id"] == rid
