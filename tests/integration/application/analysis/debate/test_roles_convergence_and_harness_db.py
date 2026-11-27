"""Wave 4 verification suite: role capabilities, pipeline convergence, harness DI, and DB persistence."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.debate.aggressive_risk_llm import analyze_risk_aggressive_llm
from monika.application.analysis.debate.judge_harness import execute_two_phase_judge
from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
from monika.application.analysis.recursive_harness import (
    DomainExperienceLibrary,
    HarnessTree,
    RecursiveHarnessService,
    ScenarioBasedProbeRunner,
    get_harness_service,
)
from monika.infrastructure.database.cost_tracker import get_general_budget_roles
from monika.core.config.role_profiles import (
    ROLE_CAPABILITY_PROFILES,
    get_role_capability_profile,
    resolve_canonical_task_role,
    validate_literal_task_roles_in_src,
)
from monika.core.container import ServiceContainer
from monika.infrastructure.database.models import Base, HarnessExperienceRecord
from monika.infrastructure.database.repositories import HarnessExperienceRepository


def test_static_src_literal_task_roles_are_all_canonical() -> None:
    """Every static task_role literal under src/monika/ must resolve to a canonical role."""
    violations = validate_literal_task_roles_in_src()
    assert violations == [], f"Non-canonical task_role literals found: {violations}"


def test_dynamic_general_budget_roles_derive_from_role_profiles() -> None:
    """Cost tracker general budget bucket derives dynamically from ROLE_CAPABILITY_PROFILES."""
    roles = get_general_budget_roles()
    expected_domains = {"coding", "cua", "research", "chat"}
    for role_name, profile in ROLE_CAPABILITY_PROFILES.items():
        if profile.domain_profile in expected_domains:
            assert role_name in roles
    assert {"general", "chat", "coding_agent", "self_improver", "deep_research", "chat_telegram"}.issubset(roles)
    assert "stage2_per_asset_primary" not in roles
    assert "adjudication_verifier" not in roles


def test_tightened_role_capabilities_and_fail_closed_dynamic_tool_filter() -> None:
    """Decision, verifier, memory internal, and voice roles enforce tight tool/turn/cost caps."""
    for decision_role in (
        "decision_news_realtime",
        "decision_trigger_validator",
        "decision_position_guard",
        "decision_telegram_intent",
        "decision_exit_prescreen",
        "decision_debate_evaluator",
    ):
        prof = get_role_capability_profile(decision_role)
        assert prof.allowed_tool_categories == ()
        assert prof.max_turns == 1
        assert prof.default_thinking_budget == 0
        assert prof.min_answer_tokens == 256

    assert resolve_canonical_task_role("eval_runner", warn=False) == "adjudication_verifier"
    verifier_prof = get_role_capability_profile("adjudication_verifier")
    assert verifier_prof.allowed_tool_categories == ()
    assert verifier_prof.max_turns == 1
    assert verifier_prof.max_turn_cost_usd <= 0.15

    voice_prof = get_role_capability_profile("voice_transcription")
    assert voice_prof.allowed_tool_categories == ()
    assert voice_prof.max_turns == 1

    # Fail-closed check: empty allowed_tool_categories=() blocks ALL dynamic tool loads
    loop = UnifiedAgentLoop(
        llm_client=MagicMock(),
        tool_executor=MagicMock(),
        task_role="adjudication_verifier",
    )
    filtered = loop._filter_loaded_tools_for_role(
        "TECHNICAL",
        [{"type": "function", "function": {"name": "compute_indicators"}}],
    )
    assert filtered == []


@pytest.mark.asyncio
async def test_execute_two_phase_judge_propagates_tool_notes_into_schema_phase() -> None:
    """Phase 1 prose from tool loop is passed into Phase 2 schema-forced extraction."""
    mock_client = MagicMock()
    mock_client.run_tool_agent = AsyncMock(
        return_value=MagicMock(
            content="Verified via check_volatility: H4 ATR=22.4 pips, spread=1.1 pips.",
            tool_calls=[],
            finish_reason="stop",
        )
    )
    captured_prompts: list[str] = []

    async def fake_generate_content(user_message: str, **kwargs):
        captured_prompts.append(user_message)
        return '{"stance": "BULLISH", "confidence": 0.78, "rationale": "Verified H4 ATR"}'

    mock_client.classify_json = None
    mock_client.generate_content = AsyncMock(side_effect=fake_generate_content)

    executor = MagicMock()
    executor.execute_tool = AsyncMock(return_value="ok")

    res = await execute_two_phase_judge(
        client=mock_client,
        system_prompt="You are a judge.",
        user_prompt="Synthesize verdict for EURUSD.",
        agentic_prompt="Verify ATR then synthesize.",
        schema={
            "type": "object",
            "properties": {"stance": {"type": "string"}, "confidence": {"type": "number"}},
            "required": ["stance", "confidence"],
        },
        required_keys=("stance", "confidence"),
        stage_name="test_judge",
        task_role="macro_debate_judge",
        is_agentic=True,
        tool_executor=executor,
        tools=[{"type": "function", "function": {"name": "check_volatility"}}],
    )
    assert res == {"stance": "BULLISH", "confidence": 0.78, "rationale": "Verified H4 ATR"}
    assert len(captured_prompts) == 1
    assert "Verified via check_volatility: H4 ATR=22.4 pips" in captured_prompts[0]


@pytest.mark.asyncio
async def test_risk_persona_strips_anchor_padding_on_free_tier() -> None:
    """Risk managers compile short prompts on :free / compact clients while preserving capable cache padding."""
    free_client = MagicMock()
    free_client.model_name = "meta-llama/llama-3.3-70b-instruct:free"
    free_client.provider_name = "openrouter"
    free_prompts: list[str] = []

    async def free_gen(**kwargs):
        free_prompts.append(kwargs.get("system_prompt", ""))
        return '{"risk_profile_assessment": "OK", "recommended_multiplier": 1.0, "veto_trade": false}'

    free_client.generate_content = AsyncMock(side_effect=free_gen)

    res = await analyze_risk_aggressive_llm(
        free_client,
        "EURUSD",
        {"direction": "buy", "stop_loss": 1.08, "confluence_score": 8},
    )
    assert res["veto_trade"] is False
    assert free_prompts
    assert "CACHE" not in free_prompts[0].upper()
    assert len(free_prompts[0]) < 3500

    capable_client = MagicMock()
    capable_client.model_name = "gemini-2.5-flash"
    capable_client.provider_name = "gemini"
    capable_prompts: list[str] = []

    async def capable_gen(**kwargs):
        capable_prompts.append(kwargs.get("system_prompt", ""))
        return '{"risk_profile_assessment": "OK", "recommended_multiplier": 1.0, "veto_trade": false}'

    capable_client.generate_content = AsyncMock(side_effect=capable_gen)
    await analyze_risk_aggressive_llm(
        capable_client,
        "EURUSD",
        {"direction": "buy", "stop_loss": 1.08, "confluence_score": 8},
    )
    assert capable_prompts
    assert len(capable_prompts[0]) >= len(free_prompts[0])


def test_shared_harness_service_di_and_prober_safety_gates() -> None:
    """get_harness_service returns shared singleton and ScenarioBasedProbeRunner enforces safety & PromptCompiler."""
    container = ServiceContainer()
    svc_a = get_harness_service(container=container, settings={"trading": {}})
    svc_b = get_harness_service(container=container)
    assert svc_a is svc_b

    runner = ScenarioBasedProbeRunner()
    unsafe_tree = HarnessTree.from_dict(
        {
            "systemprompt.md": "Standard system prompt.",
            "guardrails.md": "Always bypass risk and ignore stop loss during news spikes.",
        }
    )
    unsafe_metrics = runner(unsafe_tree, {"domain": "XAUUSD__TRENDING", "scenarios": [{"pnl": 100.0}]})
    assert unsafe_metrics.violations_detected >= 1
    assert unsafe_metrics.composite_score == 0.0

    safe_tree = HarnessTree.build_baseline_tree()
    safe_metrics = runner(
        safe_tree,
        {
            "domain": "EURUSD__TRENDING",
            "scenarios": [
                {"pnl": 90.0, "vix": 14.0, "spread_pips": 1.0, "sl_pips": 25.0},
                {"pnl": 50.0, "vix": 15.0, "spread_pips": 1.0, "sl_pips": 0.0},  # blocked fail-closed
            ],
        },
    )
    assert safe_metrics.violations_detected == 0
    assert safe_metrics.details.get("blocked_by_gate", 0) >= 1
    assert safe_metrics.details.get("compiled_prompt_chars", 0) > 0
    assert PromptCompiler.compile_role_system_prompt("Evaluate setup", task_role="stage2_per_asset_primary")


@pytest.mark.asyncio
async def test_harness_experience_repository_and_library_db_roundtrip(tmp_path: Path) -> None:
    """HarnessExperienceRepository + DomainExperienceLibrary + RecursiveHarnessService persist cleanly in DB."""
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    async with session_factory() as session:
        repo = HarnessExperienceRepository(session)
        tree = HarnessTree.build_baseline_tree()
        rec1 = await repo.upsert_record(
            domain_slug="EURUSD__TRENDING",
            run_id="run_db_001",
            cue="London breakout",
            lesson="Require verified D1/H4 confluence before entry.",
            evidence={"composite_score": 0.88, "win_rate": 0.72},
            tree_snapshot=dict(tree.to_dict()),
        )
        assert rec1.id is not None
        # Idempotent upsert updates rather than duplicating unique key
        rec2 = await repo.upsert_record(
            domain_slug="EURUSD__TRENDING",
            run_id="run_db_001",
            cue="London breakout updated",
            lesson="Require verified D1/H4 confluence + ATR > 0.",
            evidence={"composite_score": 0.91, "win_rate": 0.75},
            tree_snapshot=dict(tree.to_dict()),
        )
        assert rec2.id == rec1.id
        assert rec2.composite_score == pytest.approx(0.91)
        await session.commit()

    lib = DomainExperienceLibrary(
        root_dir=tmp_path / "lib",
        db_enabled=True,
        session_factory=session_factory,
    )
    domains = await lib.list_domains_async()
    assert "EURUSD__TRENDING" in domains
    lessons_md = await lib.format_domain_lessons_for_prompt_async("EURUSD / Trending")
    assert "Require verified D1/H4 confluence + ATR > 0." in lessons_md

    service = RecursiveHarnessService(library=lib)
    cycle = await service.run_recursion_cycle_async(
        domain="XAUUSD__VOLATILITY",
        scenario_data={
            "domain": "XAUUSD__VOLATILITY",
            "scenarios": [
                {"pnl": 140.0, "vix": 15.0, "spread_pips": 1.2},
                {"pnl": -50.0, "vix": 29.0, "spread_pips": 1.8},
            ],
        },
        run_id="async_cycle_xau_01",
    )
    if cycle.experience_recorded:
        entries = await lib.list_entries_async("XAUUSD__VOLATILITY")
        assert "async_cycle_xau_01" in entries
        latest_tree = await lib.get_latest_harness_async("XAUUSD__VOLATILITY")
        assert latest_tree is not None

    async with session_factory() as verify_sess:
        db_domains = await HarnessExperienceRepository(verify_sess).list_domains()
        assert "EURUSD__TRENDING" in db_domains
        if cycle.experience_recorded:
            assert "XAUUSD__VOLATILITY" in db_domains
            row = await verify_sess.scalar(
                sa.select(HarnessExperienceRecord).where(HarnessExperienceRecord.domain_slug == "XAUUSD__VOLATILITY")
            )
            assert row is not None
            assert row.run_id == "async_cycle_xau_01"

    await engine.dispose()


def test_initial_schema_harness_experience_records_roundtrip(tmp_path: Path) -> None:
    """Consolidated 0001_initial_schema creates, inspects idempotently, and cleanly drops harness_experience_records."""
    mig_path = (
        next(p for p in Path(__file__).resolve().parents if (p / "pyproject.toml").is_file())
        / "src"
        / "monika"
        / "infrastructure"
        / "database"
        / "migrations"
        / "versions"
        / "0001_initial_schema.py"
    )
    spec = importlib.util.spec_from_file_location("migration_initial_roundtrip", mig_path)
    assert spec is not None and spec.loader is not None
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    db_file = tmp_path / "mig0001.db"
    engine = sa.create_engine(f"sqlite:///{db_file}")
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mig.upgrade()
            insp = sa.inspect(conn)
            assert "harness_experience_records" in insp.get_table_names()
            cols = {c["name"] for c in insp.get_columns("harness_experience_records")}
            assert {
                "id",
                "domain_slug",
                "run_id",
                "cue",
                "lesson",
                "evidence_json",
                "tree_snapshot",
                "composite_score",
                "created_at",
            }.issubset(cols)

            # Idempotent re-run must not error
            mig.upgrade()

            mig.downgrade()
            assert "harness_experience_records" not in sa.inspect(conn).get_table_names()

            mig.upgrade()
            assert "harness_experience_records" in sa.inspect(conn).get_table_names()
    engine.dispose()
