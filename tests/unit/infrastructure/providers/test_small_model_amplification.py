"""Phase 3 regression tests: small/local/:free/flash-lite model intelligence amplification harness."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import BaseModel

from monika.application.agent.chat.coordinator import ChatAgent
from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.debate.bear_analyst import generate_bear_dissent
from monika.application.analysis.debate.bull_analyst import generate_bull_advocacy
from monika.application.analysis.prompt.prompt_assembler import (
    _resolve_stage_skill_config,
)
from monika.application.analysis.prompt.prompt_compiler import PromptCompiler
from monika.application.analysis.stages.fundamental_fallback import patch_brief
from monika.application.analysis.subagent_spawner import SubagentSpec, SubagentWorker
from monika.application.analysis.tools.tools_definitions import OPERATOR_INTERACTIVE_TOOLS
from monika.application.analysis.validators.adjudication_verifier import ADJUDICATION_VERIFY_SCHEMA
from monika.application.analysis.validators.adversarial_check import run_adversarial_check
from monika.application.analysis.validators.fundamental_verifier import VERIFIER_SCHEMA
from monika.core.config.role_profiles import get_role_capability_profile
from monika.infrastructure.llm.adaptive_thinking import PerSymbolAdaptiveThinkingAllocator
from monika.infrastructure.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.infrastructure.llm.prompt_tiers import (
    filter_tool_schemas_for_capacity,
    resolve_adaptive_compact_tool_budget,
)
from monika.infrastructure.providers.anthropic_provider import AnthropicProvider
from monika.infrastructure.providers.base_provider import MockBlock, MockResponse
from monika.infrastructure.providers.ollama_provider import OllamaProvider
from monika.infrastructure.providers.openai_provider import OpenAIProvider
from monika.infrastructure.providers.structured_fallback import invoke_validated_json_with_repair
from tests.conftest import create_mock_async_session


# ---------------------------------------------------------------------------
# (a) 20b-32b / flash-lite adaptive tool budgets & small_roles_anchor opt-out
# ---------------------------------------------------------------------------


def test_adaptive_compact_tool_budgets_and_small_roles_anchor_opt_out() -> None:
    """Verify 8 vs 12 adaptive budgets and small_roles_anchor opt-out semantics."""
    # Ollama / :free / <=14b strictly cap at 8; flash-lite receives 14
    assert resolve_adaptive_compact_tool_budget("qwen2.5:14b", provider_name="ollama") == 8
    assert resolve_adaptive_compact_tool_budget("qwen/qwen-2.5-72b:free", provider_name="openrouter") == 8
    assert resolve_adaptive_compact_tool_budget("gemini-3.5-flash-lite", provider_name="gemini") == 14
    assert resolve_adaptive_compact_tool_budget("llama3.1:8b", provider_name="ollama") == 8

    # 20b-32b cloud models classify as COMPACT and use adaptive budget 12 (8 if via Ollama)
    assert resolve_adaptive_compact_tool_budget("qwen/qwen3-32b", provider_name="openrouter") == 12
    assert resolve_adaptive_compact_tool_budget("mistral-24b-instruct", provider_name="openrouter") == 12
    assert resolve_adaptive_compact_tool_budget("qwen3:32b", provider_name="ollama") == 8

    dummy_tools = [
        {"name": f"tool_{i}", "description": f"Dummy tool {i}", "parameters": {"type": "object", "properties": {}}}
        for i in range(25)
    ]
    capped_flash_lite = filter_tool_schemas_for_capacity(
        dummy_tools,
        model_name="gemini-3.5-flash-lite",
        provider_name="gemini",
    )
    capped_cloud_32b = filter_tool_schemas_for_capacity(
        dummy_tools,
        model_name="qwen/qwen3-32b",
        provider_name="openrouter",
    )
    assert len(capped_flash_lite) == 25
    assert len(capped_cloud_32b) == 12

    # gemini-3.5-flash-lite retains 21k prefix anchor by default; small_roles_anchor=False/opt_out_roles disables it
    assert CacheBreakpointManager.should_inject_anchor("gemini-3.5-flash-lite", "gemini") is True
    for opt_out_settings in (
        {"llm": {"small_roles_anchor": False}},
        {"llm": {"small_roles_anchor": {"enabled": False}}},
        {"llm": {"small_roles_anchor": {"enabled": True, "opt_out_roles": ["stage2_prescreen"]}}},
    ):
        assert (
            CacheBreakpointManager.is_small_roles_anchor_enabled(opt_out_settings, task_role="stage2_prescreen")
            is False
        )
        assert (
            CacheBreakpointManager.should_inject_anchor(
                "gemini-3.5-flash-lite",
                "gemini",
                settings=opt_out_settings,
                task_role="stage2_prescreen",
            )
            is False
        )


# ---------------------------------------------------------------------------
# (b) PromptAssembler COMPACT progressive stage skill gating
# ---------------------------------------------------------------------------


def test_prompt_assembler_compact_stage_skill_gating() -> None:
    """COMPACT / :free / Ollama models activate progressive=True, max_tokens=4500, and core skills."""
    full_skills = [f"skill_{i}" for i in range(12)]
    core_skills = [f"core_{i}" for i in range(6)]
    full_with_core = core_skills + full_skills[:6]

    compact_skills, compact_prog, compact_tokens = _resolve_stage_skill_config(
        settings={},
        task_role="stage1_fundamental",
        full_skills=full_with_core,
        compact_core_skills=core_skills,
        model_name="qwen2.5:14b",
        provider_name="ollama",
        default_max_tokens=16000,
    )
    assert compact_skills == core_skills
    assert len(compact_skills) == 6
    assert compact_prog is True
    assert compact_tokens == 4500

    free_skills, free_prog, free_tokens = _resolve_stage_skill_config(
        settings={},
        task_role="stage2_per_asset_primary",
        full_skills=full_with_core,
        compact_core_skills=core_skills,
        model_name="meta-llama/llama-3.3-70b-instruct:free",
        provider_name="openrouter",
        default_max_tokens=16000,
    )
    assert free_skills == core_skills
    assert free_prog is True
    assert free_tokens == 4500

    # gemini-3.5-flash-lite has 1M context -> STANDARD skill tier (progressive=False) while capped at 8 tools
    flash_skills, flash_prog, flash_tokens = _resolve_stage_skill_config(
        settings={},
        task_role="stage1_fundamental",
        full_skills=full_with_core,
        compact_core_skills=core_skills,
        model_name="gemini-3.5-flash-lite",
        provider_name="gemini",
        default_max_tokens=16000,
    )
    assert flash_skills == full_with_core
    assert flash_prog is False
    assert flash_tokens == 16000


# ---------------------------------------------------------------------------
# (c) Unified structured JSON extraction + 1x [SELF-CORRECTION REQUIRED] retry
# ---------------------------------------------------------------------------


class _StrictHypothesisSchema(BaseModel):
    stance: str
    confidence: float
    rationale: str


@pytest.mark.asyncio
async def test_invoke_validated_json_with_repair_retries_once_and_ignores_unconfigured_mock_methods() -> None:
    """Repair harness sends [SELF-CORRECTION REQUIRED] once on schema failure and skips MagicMock auto-attrs."""
    prompts_seen: list[str] = []

    class _MockMagicClient(MagicMock):
        pass

    mock_client = _MockMagicClient()

    async def _fake_generate(prompt: str, **kwargs):
        prompts_seen.append(prompt)
        if len(prompts_seen) == 1:
            return '{"stance": "bullish"}'  # missing confidence and rationale
        return '{"stance": "bullish", "confidence": 0.78, "rationale": "H4 MSS confirmed"}'

    mock_client.generate = AsyncMock(side_effect=_fake_generate)

    result = await invoke_validated_json_with_repair(
        client=mock_client,
        prompt="Analyze setup",
        system_prompt="System rules",
        pydantic_model=_StrictHypothesisSchema,
        task_role="debate_bull",
    )

    assert len(prompts_seen) == 2
    assert "[SELF-CORRECTION REQUIRED]" in prompts_seen[1]
    assert result["stance"] == "bullish"
    assert result["confidence"] == 0.78
    # Unconfigured MagicMock classify_json must NOT have been called
    assert mock_client.classify_json.call_count == 0


@pytest.mark.asyncio
async def test_anthropic_classify_json_performs_single_diagnostic_repair_retry() -> None:
    """AnthropicProvider.classify_json repairs invalid schema response via 1x diagnostic feedback."""
    provider = AnthropicProvider(model="claude-sonnet-4-6", api_key="sk-ant-test")
    provider.client = MagicMock()
    calls: list[list[dict]] = []

    async def _fake_messages_create(**kwargs):
        calls.append(kwargs.get("messages", []))
        block = SimpleNamespace(type="text", text="")
        if len(calls) == 1:
            block.text = '{"decision": "buy"}'
        else:
            block.text = '{"decision": "buy", "confidence": 0.82}'
        return SimpleNamespace(
            content=[block],
            usage=SimpleNamespace(input_tokens=40, output_tokens=20),
            stop_reason="end_turn",
        )

    provider.client.messages = MagicMock()
    provider.client.messages.create = AsyncMock(side_effect=_fake_messages_create)

    schema = {
        "type": "object",
        "properties": {"decision": {"type": "string"}, "confidence": {"type": "number"}},
        "required": ["decision", "confidence"],
    }
    parsed = await provider.classify_json("Evaluate trade", schema=schema, task_role="risk_gate")
    assert parsed == {"decision": "buy", "confidence": 0.82}
    assert len(calls) == 2
    assert "[SELF-CORRECTION REQUIRED]" in str(calls[1])


@pytest.mark.asyncio
async def test_debate_adversarial_and_patch_brief_use_unified_diagnostic_repair() -> None:
    """bear_analyst, bull_analyst, adversarial_check, and patch_brief trigger 1x repair on malformed output."""

    class _RepairTrackingClient:
        provider = "openrouter"
        model = "qwen/qwen-2.5-7b-instruct:free"

        def __init__(self, payloads: list[str]) -> None:
            self.payloads = payloads
            self.prompts: list[str] = []

        async def generate_content(self, **kwargs):
            self.prompts.append(str(kwargs.get("user_message") or kwargs.get("prompt") or ""))
            idx = min(len(self.prompts) - 1, len(self.payloads) - 1)
            return self.payloads[idx]

    bull_client = _RepairTrackingClient(
        [
            "not valid json {{{",
            '{"bull_thesis": "Clean HTF discount BOS.", "evidence_cited": ["H4 sweep"], "strength_score": 8}',
        ]
    )
    bull_out = await generate_bull_advocacy(
        bull_client,
        "EURUSD",
        {"decision": "buy", "confluence_score": 8},
        {"symbol": "EURUSD", "entry_price": 1.08},
    )
    assert bull_out["strength_score"] == 8
    assert len(bull_client.prompts) == 2
    assert "[SELF-CORRECTION REQUIRED]" in bull_client.prompts[1]

    bear_client = _RepairTrackingClient(
        [
            "not valid json {{{",
            '{"bear_dissent": "Supply overhang near 1.0950.", "evidence_cited": ["Near EQH"], "risk_severity": 6}',
        ]
    )
    bear_out = await generate_bear_dissent(
        bear_client,
        "EURUSD",
        {"decision": "buy", "confluence_score": 8},
        bull_out,
        {"symbol": "EURUSD", "entry_price": 1.08},
    )
    assert bear_out["risk_severity"] == 6
    assert len(bear_client.prompts) == 2
    assert "[SELF-CORRECTION REQUIRED]" in bear_client.prompts[1]

    adv_client = _RepairTrackingClient(
        [
            "not valid json {{{",
            '{"strongest_counter_argument": "NFP event volatility window", "hard_block": false, '
            '"recommend_block": true, "block_reason": "Event risk", "overall_quality": "low", "approve": false}',
        ]
    )
    analysis_obj = SimpleNamespace(
        id=9001,
        symbol="EURUSD",
        decision="BUY",
        confluence_score=8,
        entry_price=1.0800,
        entry_zone=None,
        price_at_analysis=1.0800,
        priced_in_score=5,
        invalidation="Break below 1.0750",
        invalidation_price=1.0750,
        invalidation_direction="below",
        stop_loss=1.075,
        take_profit=1.095,
        confidence=0.75,
        rationale="H4 FVG alignment",
        metadata_json={},
    )

    class _AdvExecResult:
        def scalar_one_or_none(self):
            return None

        def scalars(self):
            return SimpleNamespace(all=lambda: [])

    adv_session = create_mock_async_session()
    adv_session.execute = AsyncMock(return_value=_AdvExecResult())

    with patch(
        "monika.application.analysis.validators.adversarial_check.get_client_for_task",
        return_value=adv_client,
    ):
        adv_out = await run_adversarial_check(
            session=adv_session,
            analysis=analysis_obj,
            settings={},
        )
    assert adv_out["approve"] is False
    assert adv_out["recommend_block"] is True
    assert len(adv_client.prompts) == 2
    assert "[SELF-CORRECTION REQUIRED]" in adv_client.prompts[1]

    delta_client = _RepairTrackingClient(
        [
            '{"has_thesis_changed": true}',
            '{"has_thesis_changed": true, "catalyst_impact": "INVALIDATES_BIAS", '
            '"revision_summary": "Hot CPI raises yields", '
            '"currency_bias_adjustments": {"USD": "bullish", "EUR": "bearish"}, '
            '"risk_sentiment_adjustment": "risk-off", "confidence_delta": 0.05}',
        ]
    )
    stage_stub = SimpleNamespace(settings={}, _log=AsyncMock())
    brief_stub = SimpleNamespace(
        id=1,
        generated_at=datetime.now(UTC),
        valid_until=datetime.now(UTC),
        content_markdown="Baseline macro brief",
        structured_json='{"currency_bias": {"USD": "neutral"}, "macro_regime": "mixed", "risk_sentiment": "mixed"}',
        macro_regime="mixed",
        risk_sentiment="mixed",
        currency_bias={"USD": "neutral"},
        confidence=0.70,
    )

    class _FakeExecResult:
        def scalar_one_or_none(self):
            return brief_stub

    fake_session = MagicMock()
    fake_session.execute = AsyncMock(return_value=_FakeExecResult())
    fake_session.add = MagicMock()
    fake_session.commit = AsyncMock()
    fake_session.refresh = AsyncMock()

    with patch(
        "monika.application.analysis.stages.fundamental_stage.get_client_for_task",
        return_value=delta_client,
    ):
        patched = await patch_brief(stage_stub, fake_session, "US CPI beat +0.2%", "breaking_news", ["USD", "EUR"])

    assert patched is not None
    assert patched.risk_sentiment == "risk-off"
    assert len(delta_client.prompts) == 2
    assert "[SELF-CORRECTION REQUIRED]" in delta_client.prompts[1]


# ---------------------------------------------------------------------------
# (d) OpenAI-compat / Ollama XML <tool_call> fallback when native tools disabled
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ollama_pseudo_tool_calling_translates_history_and_parses_xml() -> None:
    """When supports_tool_calling=False, run_tool_agent omits native tools, injects <tool_call>, and parses output."""
    provider = OllamaProvider(model="llama3.1:8b", settings={})
    provider.supports_tool_calling = False
    provider.client = MagicMock()
    captured_kwargs: list[dict] = []

    async def _fake_chat_create(kwargs: dict):
        captured_kwargs.append(kwargs)
        msg = MagicMock()
        msg.content = 'Checking price now.\n<tool_call>{"name": "get_market_quote", "arguments": {"symbol": "EURUSD"}}</tool_call>'
        msg.tool_calls = None
        choice = MagicMock(message=msg)
        return MagicMock(choices=[choice], usage=MagicMock(prompt_tokens=30, completion_tokens=15))

    tools = [
        {
            "name": "get_market_quote",
            "description": "Fetch live symbol quote",
            "parameters": {"type": "object", "properties": {"symbol": {"type": "string"}}},
        }
    ]
    messages = [
        {"role": "user", "content": "Check EURUSD"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "function": {"name": "get_market_quote", "arguments": '{"symbol": "USDJPY"}'}}],
        },
        {"role": "tool", "tool_call_id": "c1", "name": "get_market_quote", "content": '{"bid": 152.1}'},
        {"role": "user", "content": "Now check EURUSD"},
    ]

    with patch.object(provider, "_create_chat_completion", side_effect=_fake_chat_create):
        resp = await provider.run_tool_agent(
            messages=messages,
            tools=tools,
            system_prompt="You are Monika.",
        )

    assert len(captured_kwargs) == 1
    sent = captured_kwargs[0]
    assert "tools" not in sent
    assert "tool_choice" not in sent
    sys_content = sent["messages"][0]["content"]
    assert "<tool_call>" in sys_content
    # Tool role / tool_calls history flattened safely into assistant/user XML text
    roles_sent = [m["role"] for m in sent["messages"]]
    assert "tool" not in roles_sent
    assert any("[TOOL RESULT" in str(m.get("content", "")) for m in sent["messages"])

    parsed_calls = resp.choices[0].message.tool_calls
    assert parsed_calls is not None and len(parsed_calls) == 1
    assert parsed_calls[0].function.name == "get_market_quote"
    assert "EURUSD" in parsed_calls[0].function.arguments


# ---------------------------------------------------------------------------
# (e) ChatToolRouter, ChatAgent tiers/streaming & UnifiedAgentLoop <=8 pruning
# ---------------------------------------------------------------------------


def test_chat_tool_router_tiers_streaming_and_unified_loop_adaptive_cap() -> None:
    """Verify <=8 adaptive pruning in ChatToolRouter, ChatAgent tiers/streaming, and UnifiedAgentLoop."""
    router = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)
    trading_query = "Analyze chart XAUUSD SMC zones, check open positions, balance, risk gate, and calendar"

    routed_ollama = router.route_tools_for_query(
        trading_query,
        domain="trading",
        model_name="qwen2.5:14b",
        provider_name="ollama",
    )
    assert 0 < len(routed_ollama) <= 8

    routed_flash_lite = router.route_tools_for_query(
        trading_query,
        domain="trading",
        model_name="gemini-3.5-flash-lite",
        provider_name="gemini",
    )
    assert 0 < len(routed_flash_lite) <= 16

    agent = ChatAgent(settings={"trading": {"symbols": ["EURUSD"]}}, user_id="p3_user", is_admin=True, interface="cli")
    lite_client = MagicMock(model="gemini-3.5-flash-lite", provider="gemini")
    tier_selected = agent._select_tools_for_turn(
        trading_query,
        domain_profile="trading",
        client=lite_client,
    )
    assert 0 < len(tier_selected) <= 16

    # Streaming route uses configured router + stream client capacity metadata
    async def _run_stream_check() -> list[int]:
        seen_tool_counts: list[int] = []
        stream_client = MagicMock(model="qwen2.5:7b-instruct", provider="ollama", supports_tool_calling=False)

        async def _fake_run_tool_agent(messages, tools, system_prompt, **kwargs):
            seen_tool_counts.append(len(tools))
            return MockResponse(content=[MockBlock("text", text="Done.")], stop_reason="end_turn")

        stream_client.run_tool_agent = AsyncMock(side_effect=_fake_run_tool_agent)
        agent._client_lite = stream_client
        agent._get_client_for_role = MagicMock(return_value=stream_client)
        agent._tool_router = router
        exec_stub = MagicMock()
        exec_stub.execute = AsyncMock(return_value={"status": "ok"})
        _ = [
            chunk
            async for chunk in agent._run_tier_lite_stream(
                "System rules",
                [],
                trading_query,
                tool_executor=exec_stub,
                domain_profile="trading",
                task_role="chat_telegram",
            )
        ]
        return seen_tool_counts

    stream_counts = asyncio.run(_run_stream_check())
    assert stream_counts and stream_counts[0] <= 8

    # UnifiedAgentLoop dynamic tool budget cap for COMPACT client
    loop_client = MagicMock(model="llama3.1:8b", provider="ollama")
    loop = UnifiedAgentLoop(llm_client=loop_client, settings={})
    candidates = [
        {"name": f"dyn_{i}", "description": f"Dynamic tool {i}", "parameters": {"type": "object", "properties": {}}}
        for i in range(15)
    ]
    capped = loop._cap_dynamic_tools_for_capacity(candidates, current_active_count=6)
    assert len(capped) == 2


# ---------------------------------------------------------------------------
# (f) Coding/Research 1-slot pre-answer checklist & verifier 1024/evidence_trace
# ---------------------------------------------------------------------------


def test_coding_research_single_slot_checklist_and_verifier_budgets() -> None:
    """Coding/research prompts preserve 1-slot checklist in COMPACT/Standard; verifiers stay 1024 + evidence_trace."""
    ollama_client = MagicMock(model="qwen2.5-coder:7b", provider="ollama")
    claude_client = MagicMock(model="claude-sonnet-4-6", provider="anthropic")

    compact_coding = PromptCompiler.compile_role_system_prompt(
        "Edit Python modules safely.",
        task_role="coding_agent",
        client=ollama_client,
        domain_profile="coding",
    )
    standard_coding = PromptCompiler.compile_role_system_prompt(
        "Edit Python modules safely.",
        task_role="coding_agent",
        client=claude_client,
        domain_profile="coding",
    )
    compact_research = PromptCompiler.compile_role_system_prompt(
        "Investigate macro drivers.",
        task_role="repo_researcher",
        client=ollama_client,
        domain_profile="research",
    )
    assert compact_coding.count("<epistemic_verification_and_stopping_rubric>") == 1
    assert standard_coding.count("<epistemic_verification_and_stopping_rubric>") == 1
    assert compact_research.count("<epistemic_verification_and_stopping_rubric>") == 1

    # SubagentWorker single-slot checklist injection for compact coding subagent (both 4-block and raw-compact paths)
    async def _run_subagent_check(custom_sys_prompt: str) -> str:
        captured_combined: list[str] = []
        sub_client = MagicMock(model="qwen2.5-coder:7b", provider="ollama")

        async def _fake_tool_agent(messages, tools, system_prompt, **kwargs):
            user_tail = str(messages[-1].get("content", "")) if messages else ""
            captured_combined.append(f"{system_prompt}\n{user_tail}")
            return MockResponse(content=[MockBlock("text", text="Verified.")], stop_reason="end_turn")

        sub_client.run_tool_agent = AsyncMock(side_effect=_fake_tool_agent)
        spec = SubagentSpec(
            worker_id="w_code_1",
            role="Coding Worker",
            task_role="coding_agent",
            domain_profile="coding",
            system_prompt=custom_sys_prompt,
            query="Check bug",
            timeout_seconds=5.0,
        )
        res = await SubagentWorker(spec=spec, client=sub_client).run()
        assert res.success is True
        return captured_combined[0]

    sub_four_block = asyncio.run(_run_subagent_check("You inspect code files."))
    assert sub_four_block.count("<epistemic_verification_and_stopping_rubric>") == 1

    sub_precompiled = asyncio.run(_run_subagent_check("=== CANONICAL SYSTEM GOVERNANCE ===\nYou inspect code files."))
    assert sub_precompiled.count("<epistemic_verification_and_stopping_rubric>") == 1

    # Verifier thinking budgets remain minimal=1024 and schemas enforce evidence_trace first
    assert get_role_capability_profile("adjudication_verifier").default_thinking_budget == 1024
    assert get_role_capability_profile("fundamental_verifier").default_thinking_budget == 1024
    assert PerSymbolAdaptiveThinkingAllocator.ROLE_BASE_BUDGETS["adjudication_verifier"] == 1024
    assert PerSymbolAdaptiveThinkingAllocator.ROLE_BASE_BUDGETS["fundamental_verifier"] == 1024

    adj_props = list(ADJUDICATION_VERIFY_SCHEMA["properties"].keys())
    fund_props = list(VERIFIER_SCHEMA["properties"].keys())
    assert adj_props[0] == "evidence_trace"
    assert fund_props[0] == "evidence_trace"
