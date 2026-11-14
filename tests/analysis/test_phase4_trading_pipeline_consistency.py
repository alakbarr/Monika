"""Phase 4 regression tests for trading pipeline consistency across team compiler, debate, Stage 1/2, news digest, and adversarial check."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.harness.unified_agent_loop import AgentExecutionResult
from monika.application.analysis.debate.debate_orchestrator import DebateOrchestrator
from monika.application.analysis.prefetch.news_digest import NewsDigestProcessor
from monika.application.analysis.stages.fundamental_stage import (
    FundamentalStage,
    _classify_stage1_with_prompt,
    _compile_stage1_subrole_prompt,
)
from monika.application.analysis.stages.per_asset.runner_mixins.single_asset_helpers import handle_billing_fallback
from monika.application.analysis.stages.per_asset.specialist_pipeline import SpecialistPipelineMixin
from monika.application.analysis.validators.adversarial_check import run_adversarial_check
from monika.application.graph.team_compiler import DeskRole, TeamCompiler
from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager
from tests.conftest import create_mock_async_session


class _DummySpecialistRunner(SpecialistPipelineMixin):
    def __init__(self, settings: dict) -> None:
        self.settings = settings
        self.client = None
        self.secondary_client = None
        self.telegram_notifier = None
        self._specialist_weights_cache = {"weights": None, "ts": None}
        self._market_context_snapshot = {}


@pytest.mark.asyncio
async def test_team_compiler_scales_timeout_and_resolves_ssot_max_tokens() -> None:
    """Desk roles with tools scale timeout across max_turns and resolve SSoT max_tokens >= 2048."""
    role = DeskRole(
        role_id="bull_specialist",
        name="Bull Desk",
        system_prompt="Analyze EURUSD trend and structure.",
        required_tools=["get_technical_indicators"],
    )

    fake_client = MagicMock()
    fake_client.model_name = "claude-sonnet-4-6"
    fake_client.provider_name = "anthropic"
    fake_client.thinking_level = "high"
    fake_client.generate_content = AsyncMock(return_value="{}")

    captured_timeout: list[float] = []
    captured_loop_kwargs: list[dict] = []

    class _FakeTimeoutCtx:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    def _capture_timeout(delay: float):
        captured_timeout.append(delay)
        return _FakeTimeoutCtx()

    async def _fake_run_loop(self, **kwargs):
        captured_loop_kwargs.append(kwargs)
        return AgentExecutionResult(
            success=True,
            final_text=json.dumps(
                {
                    "stance": "bullish",
                    "conviction": 0.78,
                    "key_factors": ["H4 demand block holding at 1.0850"],
                    "risk_veto": False,
                    "veto_reason": "",
                    "rationale": "Orderflow and H4 structure aligned bullish.",
                }
            ),
            tool_calls_made=0,
            turns=1,
            steps=1,
            input_tokens=100,
            output_tokens=60,
            thinking_tokens=0,
            cached_tokens=0,
            total_cost_usd=0.0,
            context_messages=[],
        )

    settings = {
        "llm": {
            "task_roles": {
                "debate_bull": {"primary": "claude-sonnet-4-6", "max_tokens": 4096, "thinking_level": "high"}
            }
        }
    }

    with (
        patch("monika.application.graph.team_compiler.get_client_for_task", return_value=fake_client),
        patch("monika.application.graph.team_compiler.resolve_debate_timeout", return_value=20.0),
        patch("monika.application.graph.team_compiler.asyncio.timeout", side_effect=_capture_timeout),
        patch("monika.application.graph.team_compiler.UnifiedAgentLoop.run_loop", new=_fake_run_loop),
    ):
        result = await TeamCompiler.execute_role_analysis(
            role=role,
            symbol="EURUSD",
            fact_sheet={"empirical_market_grounding": "EURUSD spot 1.0850, ATR 0.0040"},
            settings=settings,
        )

    assert result["stance"] == "bullish"
    assert len(captured_timeout) == 1
    assert captured_timeout[0] >= 20.0 * 3 + 5.0
    assert len(captured_loop_kwargs) == 1
    assert captured_loop_kwargs[0]["max_turns"] == 3
    assert captured_loop_kwargs[0]["max_tokens"] >= 4096


@pytest.mark.asyncio
async def test_debate_orchestrator_triggers_round2_rebuttal_and_grounding_on_high_divergence() -> None:
    """High disagreement triggers Round 2 rebuttals + _is_grounded and passes rebuttals to evaluate_debate."""
    orchestrator = DebateOrchestrator(settings={"agent_architecture": {"debate_rounds": 2}})
    fake_bull = MagicMock()
    fake_bear = MagicMock()
    fake_judge = MagicMock()
    judge_calls: list[dict] = []

    async def _fake_judge(**kwargs):
        judge_calls.append(kwargs)
        return {
            "final_decision": "BUY",
            "confidence": 0.72,
            "confluence_score": 8.0,
            "risk_multiplier": 0.75,
            "synthesis_rationale": "Bull rebuttal grounded at 1.0850 outweighed ungrounded bear dissent.",
        }

    with (
        patch(
            "monika.application.analysis.debate.debate_orchestrator.get_client_for_task",
            side_effect=lambda role, *_a, **_kw: {
                "debate_bull": fake_bull,
                "debate_bear": fake_bear,
                "debate_judge": fake_judge,
            }.get(role),
        ),
        patch(
            "monika.application.analysis.debate.debate_orchestrator.generate_bull_advocacy",
            AsyncMock(
                return_value={
                    "bull_thesis": "H4 demand holding above 1.0850 with ATR 0.0040.",
                    "strength_score": 9,
                    "evidence_cited": ["Spot 1.0850", "ATR 0.0040"],
                }
            ),
        ),
        patch(
            "monika.application.analysis.debate.debate_orchestrator.generate_bear_dissent",
            AsyncMock(
                return_value={
                    "bear_dissent": "Major resistance overhead at 1.0920 blocks upside momentum.",
                    "risk_severity": 9,
                    "evidence_cited": ["1.0920 resistance"],
                }
            ),
        ),
        patch(
            "monika.application.analysis.debate.debate_orchestrator.generate_bull_rebuttal",
            AsyncMock(
                return_value={
                    "rebuttal_thesis": "Demand buffer at 1.0850 remains intact above 1.0810 SL.",
                    "rebuttal_strength": 8,
                    "rebuttal_evidence": ["1.0850", "1.0810"],
                }
            ),
        ),
        patch(
            "monika.application.analysis.debate.debate_orchestrator.generate_bear_rebuttal",
            AsyncMock(
                return_value={
                    "rebuttal_thesis": "Generic vague macro caution without numbers.",
                    "rebuttal_strength": 8,
                    "rebuttal_evidence": ["Macro caution"],
                }
            ),
        ),
        patch(
            "monika.application.analysis.debate.debate_orchestrator.evaluate_debate",
            side_effect=_fake_judge,
        ),
    ):
        outcome = await orchestrator.run_symbol_debate(
            symbol="EURUSD",
            market_data={
                "decision": "BUY",
                "current_price": 1.0850,
                "raw_data": {
                    "get_price_history_H4": {"bars": [{"close": 1.0850}]},
                    "get_vix": {"current": 18.0},
                },
            },
            session=None,
        )

    assert "bull_rebuttal" in outcome
    assert "bear_rebuttal" in outcome
    assert len(judge_calls) == 1
    assert judge_calls[0]["bull_rebuttal"] is not None
    assert judge_calls[0]["bull_rebuttal"]["bear_rebuttal"].get("ungrounded_penalty") is True
    assert judge_calls[0]["bull_rebuttal"]["bear_rebuttal"]["rebuttal_strength"] <= 4.0
    assert outcome["bear_rebuttal"].get("ungrounded_penalty") is True
    roles = [entry["role"] for entry in outcome["transcript"]]
    assert "bull_rebuttal" in roles
    assert "bear_rebuttal" in roles

    ungrounded_judge_calls: list[dict] = []

    async def _fake_ungrounded_judge(**kwargs):
        ungrounded_judge_calls.append(kwargs)
        return {
            "final_decision": "BUY",
            "confidence": 0.70,
            "confluence_score": 7.0,
            "risk_multiplier": 0.85,
            "synthesis_rationale": "Ungrounded bear dissent was capped.",
        }

    with (
        patch(
            "monika.application.analysis.debate.debate_orchestrator.get_client_for_task",
            side_effect=lambda role, *_a, **_kw: {
                "debate_bull": fake_bull,
                "debate_bear": fake_bear,
                "debate_judge": fake_judge,
            }.get(role),
        ),
        patch(
            "monika.application.analysis.debate.debate_orchestrator.generate_bull_advocacy",
            AsyncMock(
                return_value={
                    "bull_thesis": "H4 demand holding above 1.0850 with ATR 0.0040.",
                    "strength_score": 9,
                    "evidence_cited": ["1.0850", "0.0040"],
                }
            ),
        ),
        patch(
            "monika.application.analysis.debate.debate_orchestrator.generate_bear_dissent",
            AsyncMock(
                return_value={
                    "bear_dissent": "Generic vague macro worry without numbers.",
                    "risk_severity": 8,
                    "evidence_cited": ["Macro caution"],
                }
            ),
        ),
        patch(
            "monika.application.analysis.debate.debate_orchestrator.evaluate_debate",
            side_effect=_fake_ungrounded_judge,
        ),
    ):
        await orchestrator.run_symbol_debate(
            symbol="EURUSD",
            market_data={
                "decision": "BUY",
                "current_price": 1.0850,
                "raw_data": {"get_price_history_H4": {"bars": [{"close": 1.0850}]}},
            },
            session=None,
        )

    assert len(ungrounded_judge_calls) == 1
    assert ungrounded_judge_calls[0]["bear_dissent"].get("ungrounded_penalty") is True
    assert ungrounded_judge_calls[0]["bear_dissent"]["risk_severity"] <= 4.0


@pytest.mark.asyncio
async def test_fundamental_stage_compiles_subrole_prompts_and_honors_toggle() -> None:
    """Stage 1 shadow/escalation helpers pass compiled system_prompt and explicit task_role."""
    compact_client = SimpleNamespace(
        model="qwen/qwen-2.5-7b-instruct:free",
        provider_name="openrouter",
        classify_json=AsyncMock(return_value={"currency_bias": {"USD": "bullish"}, "rationale": "Yields higher"}),
    )
    large_base_prompt = CacheBreakpointManager.pad_system_prompt_to_threshold(
        "STAGE 1 BASE SYSTEM RULES",
        task_role="stage1_fundamental",
        force=True,
    )
    compact_compiled = _compile_stage1_subrole_prompt(
        (large_base_prompt, "dynamic note"),
        "stage1_escalation",
        compact_client,
        {},
    )
    assert isinstance(compact_compiled, tuple)
    assert len(compact_compiled[0]) < len(large_base_prompt)

    await _classify_stage1_with_prompt(
        compact_client,
        prompt="Assess bias",
        system_prompt=compact_compiled[0],
        schema={"type": "object"},
        jev_questions=[],
        task_role="stage1_shadow_check",
    )
    call_kwargs = compact_client.classify_json.call_args.kwargs
    assert call_kwargs["task_role"] == "stage1_shadow_check"
    assert isinstance(call_kwargs["system_prompt"], str) and len(call_kwargs["system_prompt"]) > 0

    roles_requested: list[str] = []

    def _track_get_client(role: str, *_args, **_kwargs):
        roles_requested.append(role)
        m = MagicMock()
        m.model = "gemini-3.5-flash"
        m.max_tokens = 4096
        m.max_tool_turns = 5
        m.run_agent = AsyncMock(return_value={"success": True, "tool_calls_made": 1, "turns": 1})
        m.classify_json = AsyncMock(return_value={})
        return m

    mock_session = create_mock_async_session()
    mock_result = MagicMock()
    mock_brief = MagicMock()
    mock_brief.id = 77
    mock_brief.confidence = 0.85
    mock_brief.structured_json = json.dumps({"currency_bias": {"USD": "bullish"}, "confidence": 0.85})
    mock_brief.content_markdown = "Brief"
    mock_result.scalar_one_or_none.return_value = mock_brief
    mock_result.scalars.return_value.all.return_value = []
    mock_session.execute = AsyncMock(return_value=mock_result)

    with (
        patch(
            "monika.application.analysis.stages.fundamental_stage.get_client_for_task", side_effect=_track_get_client
        ),
        patch(
            "monika.application.analysis.prefetch.stage1_prefetcher.Stage1DataBundler.prefetch_all_data",
            AsyncMock(return_value=("{}", set())),
        ),
        patch(
            "monika.application.analysis.stages.fundamental_stage.verify_fundamental_brief",
            AsyncMock(return_value={"internally_consistent": True, "counter_thesis_is_substantive": True}),
        ),
        patch("monika.application.analysis.memory.reflector.get_client_for_task", side_effect=_track_get_client),
        patch("monika.application.analysis.memory.chronicle_writer.get_client_for_task", side_effect=_track_get_client),
    ):
        stage = FundamentalStage({"trading": {"stage1_self_consistency_enabled": False}})
        stage._log = AsyncMock()
        await stage.run(mock_session)

    assert "stage1_shadow_check" not in roles_requested


@pytest.mark.asyncio
async def test_handle_billing_fallback_recompiles_prompt_for_compact_fallback_client() -> None:
    """Billing fallback recompiles system_prompt for the fallback client capacity tier."""
    padded_prompt = CacheBreakpointManager.pad_system_prompt_to_threshold(
        "STAGE 2 ANALYST CORE RULES",
        task_role="stage2_per_asset_primary",
        force=True,
    )
    assert len(padded_prompt) >= 4000

    fallback_client = MagicMock()
    fallback_client.model = "qwen/qwen-2.5-7b-instruct:free"
    fallback_client.provider_name = "openrouter"
    fallback_client.run_agent_from_messages = AsyncMock(return_value={"success": True})

    active_client = MagicMock()
    active_client.max_tool_turns = 5

    runner = MagicMock()
    runner.consent_callback = AsyncMock(return_value=True)
    runner.is_fallback_always_approved = lambda: True
    runner.settings = {
        "llm": {
            "task_roles": {
                "stage2_per_asset_primary": {
                    "primary": "claude-sonnet-4-6",
                    "billing_fallback": "qwen/qwen-2.5-7b-instruct:free",
                }
            }
        }
    }

    with patch(
        "monika.application.analysis.stages.per_asset.runner_mixins.single_asset_helpers._get_create_client",
        return_value=MagicMock(return_value=fallback_client),
    ):
        res = await handle_billing_fallback(
            runner=runner,
            session=create_mock_async_session(),
            symbol="EURUSD",
            result={"is_billing_error": True, "context_messages": []},
            active_client=active_client,
            system_prompt=padded_prompt,
            user_message="Analyze EURUSD",
            dynamic_tools=[],
        )

    assert res["success"] is True
    fb_kwargs = fallback_client.run_agent_from_messages.call_args.kwargs
    assert len(fb_kwargs["system_prompt"]) < len(padded_prompt)
    assert "STAGE 2 ANALYST CORE RULES" in fb_kwargs["system_prompt"]


@pytest.mark.asyncio
async def test_specialist_pipeline_passes_canonical_task_role_for_each_specialist() -> None:
    """Specialist calls pass canonical specialist_{technical,sentiment,macro} task_role to generate_content."""
    clients = {}
    for role_name in ("specialist_technical", "specialist_sentiment", "specialist_macro"):
        c = MagicMock()
        c.model = "gemini-3.5-flash-lite"
        c.provider_name = "gemini"
        c.role = None
        c.task_role = None
        c.max_tokens = 4096
        c.thinking_level = "none"
        c.thinking_budget = 0
        c.capabilities = SimpleNamespace(supports_native_thinking=False)
        c.generate_content = AsyncMock(
            return_value=json.dumps(
                {
                    "directional_bias": "bullish",
                    "confidence": "HIGH",
                    "key_evidence": ["H4 MSS confirmed"],
                    "invalidation_condition": "Close below 1.0800",
                    "analysis": "Aligned bullish structure.",
                }
            )
        )
        clients[role_name] = c

    runner = _DummySpecialistRunner(settings={"trading": {"risk": {"min_rr_ratio": 1.5}}})
    mock_session = create_mock_async_session()

    with (
        patch(
            "monika.application.analysis.stages.per_asset.specialist_pipeline.get_client_for_task",
            side_effect=lambda role_name, *_a, **_kw: clients.get(role_name),
        ),
        patch(
            "monika.application.analysis.stages.per_asset.specialist_pipeline.compute_specialist_reliability",
            new=AsyncMock(return_value={"specialists": {}}),
            create=True,
        ),
    ):
        await runner._execute_specialist_debate_pipeline(
            session=mock_session,
            symbol="EURUSD",
            raw_bundle_data={
                "market_chronicle": "USD CPI muted",
                "cot_positioning": {},
                "news_digest": "Macro calm",
                "get_technical_indicators_H4": {"rsi": 55.0},
            },
        )

    for role_name, client in clients.items():
        assert client.generate_content.called
        assert client.generate_content.call_args.kwargs.get("task_role") == role_name


@pytest.mark.asyncio
async def test_news_digest_reconcile_compiles_system_prompt_and_task_role() -> None:
    """Material contradiction reconciliation compiles a system prompt and passes task_role + max_tokens."""
    processor = NewsDigestProcessor({})
    processor._macro_synth = MagicMock()
    processor._macro_synth.model = "gemini-3.5-flash"
    processor._macro_synth.provider_name = "gemini"
    processor._macro_synth.generate = AsyncMock(
        return_value="Original digest updated cleanly. [RECONCILED: 1 material contradictions resolved]"
    )

    reconciled = await processor._reconcile_digest_contradictions(
        "Original digest text",
        [
            {
                "section_a": "Macro",
                "claim_a": "USD strengthening",
                "section_b": "USD Nuances",
                "claim_b": "USD bearish",
                "severity": "material",
            }
        ],
    )

    assert reconciled is not None
    gen_kwargs = processor._macro_synth.generate.call_args.kwargs
    assert isinstance(gen_kwargs.get("system"), str) and len(gen_kwargs["system"]) > 100
    assert gen_kwargs.get("task_role") == "news_digest_macro_overview"
    assert isinstance(gen_kwargs.get("max_tokens"), int) and gen_kwargs["max_tokens"] >= 2048


@pytest.mark.asyncio
async def test_adversarial_check_busts_cache_when_fact_sheet_changes() -> None:
    """Changing metadata_json.fact_sheet must compute a distinct cache_key and bypass stale cache."""
    seen_keys: list[str] = []

    class _EmptyCacheResult:
        def scalar_one_or_none(self):
            return None

    async def _recording_execute(stmt):
        for param in stmt.compile().params.values():
            if isinstance(param, str) and param.startswith("adv_cache_"):
                seen_keys.append(param)
        return _EmptyCacheResult()

    mock_session = create_mock_async_session()
    mock_session.execute = AsyncMock(side_effect=_recording_execute)

    mock_client = MagicMock()
    mock_client.model = "gemini-3.5-flash-lite"
    mock_client.provider_name = "gemini"
    mock_client.generate_content = AsyncMock(
        return_value=json.dumps(
            {
                "strongest_counter_argument": "None critical",
                "hard_block": False,
                "hard_block_reason": "",
                "recommend_block": False,
                "block_reason": "",
                "overall_quality": "high",
                "approve": True,
            }
        )
    )

    analysis_a = SimpleNamespace(
        id=501,
        symbol="EURUSD",
        decision="buy",
        stop_loss=1.0800,
        take_profit=1.0950,
        price_at_analysis=1.0850,
        entry_price=1.0850,
        confluence_score=8,
        priced_in_score=4,
        invalidation_price=1.0790,
        invalidation_direction="below",
        rationale="H4 breakout verified",
        entry_zone="market",
        invalidation="Close below 1.0790",
        metadata_json={"fact_sheet": {"DXY": 103.5, "VIX": 16.0}},
    )
    analysis_b = SimpleNamespace(
        **{**analysis_a.__dict__, "metadata_json": {"fact_sheet": {"DXY": 109.8, "VIX": 38.5}}}
    )

    with (
        patch(
            "monika.application.analysis.debate.fact_sheet.build_fact_sheet",
            AsyncMock(side_effect=[{"DXY": 103.5, "VIX": 16.0}, {"DXY": 109.8, "VIX": 38.5}]),
        ),
        patch(
            "monika.application.analysis.validators.adversarial_check.get_client_for_task",
            return_value=mock_client,
        ),
        patch(
            "monika.application.analysis.validators.adversarial_check.SystemConfig.upsert",
            new_callable=AsyncMock,
        ),
    ):
        await run_adversarial_check(mock_session, analysis_a, {})
        await run_adversarial_check(mock_session, analysis_b, {})

    assert len(seen_keys) == 2
    assert seen_keys[0] != seen_keys[1]
