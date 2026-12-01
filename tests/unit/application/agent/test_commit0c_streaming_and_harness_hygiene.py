"""Reproduction and regression tests for Commit 0c streaming, harness recovery, and hygiene fixes."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select

from monika.application.agent.chat.coordinator import ChatAgent
from monika.application.agent.chat.prompt_builder import _CompiledPromptPair
from monika.application.agent.harness.turn_stop_auditor import StopAuditVerdict, TurnStopAuditor
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.prompt.prompt_compiler import FourBlockCompiledPrompt, PromptSSoTParameters
from monika.application.analysis.subagent_spawner import SubagentSpec, SubagentWorker
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.core.container import get_container
from monika.infrastructure.database.models import TelegramConversation
from monika.infrastructure.database.repositories.agent_chat_repository import SqlAlchemyAgentChatRepository
from monika.infrastructure.llm.prompt_tiers import PromptCapacityTier
from monika.infrastructure.providers.base_provider import MockBlock, MockResponse


@pytest.mark.asyncio
async def test_run_tier_deep_stream_preserves_tools_and_multi_turn_budget() -> None:
    """W-04: Streaming with an active tool_executor must retain routed tools and tier max_turns (>=12)."""
    agent = ChatAgent(settings={"trading": {"symbols": ["EURUSD"]}}, user_id="stream_user", is_admin=True)

    class _StreamAndToolClient:
        provider = "anthropic"
        model = "claude-sonnet-4-6"

        def __init__(self) -> None:
            self.tool_call_turns = 0

        async def generate_content_stream(self, **kwargs):
            yield "direct"

        async def run_tool_agent(self, messages, tools, system_prompt, **kwargs):
            self.tool_call_turns += 1
            if self.tool_call_turns == 1:
                assert tools, "Expected non-empty routed tools in _run_tier_deep_stream when tool_executor is set"
                return MockResponse(
                    content=[MockBlock("tool_use", name=tools[0]["name"], input={}, id="tc_stream_1")],
                    stop_reason="tool_use",
                    input_tokens=20,
                    output_tokens=10,
                )
            return MockResponse(
                content=[MockBlock("text", text="Position checked cleanly.")],
                stop_reason="end_turn",
                input_tokens=30,
                output_tokens=12,
            )

    client = _StreamAndToolClient()
    agent._client_deep = client
    mock_exec = MagicMock()
    mock_exec.execute = AsyncMock(return_value={"status": "ok", "positions": []})

    captured_max_turns: list[int] = []
    orig_run_loop = UnifiedAgentLoop.run_loop

    async def _spy_run_loop(self, *args, **kwargs):
        captured_max_turns.append(int(getattr(self, "max_tool_turns", 0)))
        return await orig_run_loop(self, *args, **kwargs)

    with patch.object(UnifiedAgentLoop, "run_loop", new=_spy_run_loop):
        chunks = [
            ch
            async for ch in agent._run_tier_deep_stream(
                "System instructions",
                [],
                "Tolong cek posisi trading saya sekarang",
                tool_executor=mock_exec,
                domain_profile="trading",
                task_role="chat_telegram_complex",
            )
        ]

    joined = "".join(chunks)
    assert client.tool_call_turns == 2
    assert mock_exec.execute.called
    assert captured_max_turns and captured_max_turns[0] >= 12
    assert "Position checked cleanly." in joined


@pytest.mark.asyncio
async def test_run_tier_lite_preserves_caller_volatile_trading_context() -> None:
    """W-04/W-08: Trading _run_tier_lite must preserve volatile live state from caller system_prompt."""
    agent = ChatAgent(settings={}, user_id="lite_user", is_admin=True)
    mock_client = MagicMock()
    mock_client.provider_name = "gemini"
    mock_client.provider = "gemini"
    mock_client.model_name = "gemini-2.5-flash"
    mock_client.model = "gemini-2.5-flash"
    mock_client.run_tool_agent = AsyncMock(
        return_value=MockResponse(content=[MockBlock("text", text="Equity verified.")], stop_reason="end_turn")
    )
    agent._client_lite = mock_client

    compiled_pair = _CompiledPromptPair(
        "STATIC SYSTEM BASE",
        "LIVE RISK STATE: EQUITY=$12500.00 | OPEN_HEAT=1.75% | XAUUSD_POS=1",
        self_check_suffix="Verify numeric grounding before answering.",
    )
    await agent._run_tier_lite(
        system_prompt=compiled_pair,
        history=[],
        message="Berapa risk heat sekarang?",
        domain_profile="trading",
    )

    assert mock_client.run_tool_agent.called
    sent_messages = mock_client.run_tool_agent.call_args.args[0]
    sent_sys = mock_client.run_tool_agent.call_args.args[2]
    all_user_text = "\n".join(str(m.get("content", "")) for m in sent_messages)
    assert "OPEN_HEAT=1.75%" in all_user_text
    assert "<volatile_overlay>" in all_user_text
    assert "=== ROLE DIRECTIVE ===" in sent_sys


@pytest.mark.asyncio
async def test_native_stream_forwards_generation_kwargs_and_usage() -> None:
    """Native streaming must forward max_tokens/temperature and preserve chunk usage telemetry."""
    seen_kwargs: dict = {}

    class _StreamingClient:
        provider = "gemini"
        model = "gemini-2.5-flash"

        async def generate_content_stream(
            self,
            *,
            system_prompt: str,
            user_message: str,
            conversation_history=None,
            max_tokens=None,
            temperature=None,
        ):
            seen_kwargs["max_tokens"] = max_tokens
            seen_kwargs["temperature"] = temperature
            yield SimpleNamespace(text="Hello ")
            yield SimpleNamespace(
                text="world",
                usage={"input_tokens": 111, "output_tokens": 22, "cache_read_input_tokens": 33},
            )

    loop = UnifiedAgentLoop(llm_client=_StreamingClient())
    setattr(loop, "_prefer_native_stream", True)
    deltas: list[str] = []

    res = await loop.run_loop(
        session=None,
        system_prompt="System prompt",
        messages=[{"role": "user", "content": "Say hello"}],
        tools=[],
        max_tokens=777,
        temperature=0.15,
        on_text_delta=lambda ch: deltas.append(ch),
    )

    assert res.success is True
    assert "".join(deltas) == "Hello world"
    assert seen_kwargs["max_tokens"] == 777
    assert seen_kwargs["temperature"] == pytest.approx(0.15)
    assert res.input_tokens == 111
    assert res.output_tokens == 22
    assert res.cached_tokens == 33


@pytest.mark.asyncio
async def test_emergency_recovery_turns_tracked_and_bounded() -> None:
    """W-07: UnifiedAgentLoop must advance effective_max_turns once and track emergency_recovery_turns_used."""
    observed_used: list[int] = []
    client = MagicMock()
    client.provider = "anthropic"
    client.model = "claude-sonnet-4-6"
    client.run_tool_agent = AsyncMock(
        side_effect=[
            MockResponse(content=[MockBlock("text", text="First draft")], stop_reason="end_turn"),
            MockResponse(content=[MockBlock("text", text="Second attempt")], stop_reason="end_turn"),
            MockResponse(content=[MockBlock("text", text="Third attempt")], stop_reason="end_turn"),
        ]
    )

    async def _fake_audit(**kwargs):
        used = int(kwargs["emergency_recovery_turns_used"])
        max_rec = int(kwargs["max_emergency_recovery_turns"])
        observed_used.append(used)
        if used < max_rec:
            kwargs["current_messages"].append({"role": "user", "content": "Recover and complete deliverable."})
            return StopAuditVerdict(
                can_break=False,
                final_text=kwargs["final_text"],
                unverified_stop_gate_error="Unfinished deliverable",
                emergency_recovery_turns_added=1,
            )
        return StopAuditVerdict(
            can_break=True,
            final_text=kwargs["final_text"],
            unverified_stop_gate_error="Emergency budget exhausted",
            emergency_recovery_turns_added=0,
        )

    loop = UnifiedAgentLoop(llm_client=client, max_tool_turns=1)
    with patch.object(TurnStopAuditor, "audit_completion_async", side_effect=_fake_audit):
        res = await loop.run_loop(
            session=None,
            system_prompt="System prompt",
            messages=[{"role": "user", "content": "Complete task"}],
            tools=[],
            max_turns=1,
        )

    assert observed_used == [0, 1]
    assert res.turns == 2
    assert res.success is False
    assert "Emergency budget exhausted" in (res.error or "")


@pytest.mark.asyncio
async def test_empty_response_guard_applies_temp_override_and_tool_pruning() -> None:
    """W-07: EmptyResponseGuard temperature_override (step 3) & prune_tools (step 4) must apply per recovery turn."""
    recorded_calls: list[dict] = []

    class _EmptyThenSuccessClient:
        provider = "nous"
        model = "deepseek-r1"

        def __init__(self) -> None:
            self.call_idx = 0

        async def run_tool_agent(self, messages, tools, system_prompt, temperature=None, **kwargs):
            self.call_idx += 1
            tool_names = [t["name"] for t in tools]
            recorded_calls.append({"call": self.call_idx, "temperature": temperature, "tool_names": tool_names})
            if self.call_idx <= 3:
                return MockResponse(content=[], stop_reason="end_turn", output_tokens=0)
            return MockResponse(content=[MockBlock("text", text="Recovered final answer.")], stop_reason="end_turn")

    sample_tools = [
        {"name": "get_market_price", "description": "Read market price"},
        {"name": "web_search", "description": "Search external web"},
        {"name": "browser_click", "description": "Click browser element"},
        {"name": "write_file", "description": "Write workspace file"},
        {"name": "place_order", "description": "Submit trade order"},
        {"name": "submit_analysis_report", "description": "Submit structured report"},
    ]
    loop = UnifiedAgentLoop(llm_client=_EmptyThenSuccessClient(), max_tool_turns=6)
    res = await loop.run_loop(
        session=None,
        system_prompt="System prompt",
        messages=[{"role": "user", "content": "Check market"}],
        tools=sample_tools,
        temperature=0.7,
        max_turns=6,
    )

    assert res.success is True
    assert len(recorded_calls) == 4
    # Call 1 (initial): caller temperature 0.7, full tools
    assert recorded_calls[0]["temperature"] == pytest.approx(0.7)
    assert len(recorded_calls[0]["tool_names"]) == len(sample_tools)
    # Call 3 (after attempt=2 -> step 3 adjust_temp): temperature_override == 0.2
    assert recorded_calls[2]["temperature"] == pytest.approx(0.2)
    # Call 4 (after attempt=3 -> step 4 prune_tools): optional bulky tools pruned cleanly
    assert len(recorded_calls[3]["tool_names"]) < len(sample_tools)
    assert "get_market_price" in recorded_calls[3]["tool_names"]


@pytest.mark.asyncio
async def test_subagent_worker_does_not_double_wrap_volatile_overlay() -> None:
    """W-07: SubagentWorker + UnifiedAgentLoop must emit at most one <volatile_overlay> block."""
    captured_msgs: list[list[dict]] = []

    class _SpyClient:
        provider = "gemini"
        model = "gemini-2.5-flash"

        async def run_tool_agent(self, messages, tools, system_prompt, **kwargs):
            captured_msgs.append(list(messages))
            return MockResponse(content=[MockBlock("text", text="Subagent result.")], stop_reason="end_turn")

    compiled = FourBlockCompiledPrompt(
        domain_profile="trading",
        task_role="macro_analyst",
        capacity_tier=PromptCapacityTier.STANDARD,
        block1_frozen_prefix="STATIC PREFIX",
        block2_session_static="",
        block3_volatile_user="VOLATILE_SESSION_FACT=42",
        block4_scaffold="",
        system_prompt="STATIC PREFIX",
        user_message="Analyze yields",
        cache_prefix_sha256="abc123",
        compiled_system_sha256="def456",
        ssot_params=PromptSSoTParameters(),
        included_workspace_instructions=False,
        skills_index_included=False,
    )
    spec = SubagentSpec(
        worker_id="w_dedup_overlay",
        role="Macro Researcher",
        system_prompt="Inspect macro",
        query="Analyze yields",
        task_role="macro_analyst",
        domain_profile="trading",
        timeout_seconds=5.0,
    )
    with patch(
        "monika.application.analysis.prompt.prompt_compiler.compile_four_block_prompt",
        return_value=compiled,
    ):
        worker = SubagentWorker(spec=spec, client=_SpyClient())
        result = await worker.run()

    assert result.success is True
    assert captured_msgs
    joined = "\n".join(str(m.get("content", "")) for m in captured_msgs[0])
    assert joined.count("VOLATILE_SESSION_FACT=42") == 1
    assert joined.count("<volatile_overlay>") <= 1


@pytest.mark.asyncio
async def test_chat_coordinator_tracks_pending_action_persist_task(db_session) -> None:
    """W-10: PendingAction DB persistence task must be retained in _background_tasks until done."""
    persist_started = asyncio.Event()
    allow_finish = asyncio.Event()

    class _SlowPersistChatRepo(SqlAlchemyAgentChatRepository):
        def open_tx(self):
            @asynccontextmanager
            async def _scope():
                yield db_session

            return _scope()

        async def upsert_pending_action(self, *, tx, action_id, payload_json, description):
            persist_started.set()
            await allow_finish.wait()
            await super().upsert_pending_action(
                tx=tx, action_id=action_id, payload_json=payload_json, description=description
            )

    class _ProposingLiteClient:
        provider = "gemini"
        provider_name = "gemini"
        model = "gemini-2.5-flash"
        model_name = "gemini-2.5-flash"

        def __init__(self) -> None:
            self.calls = 0

        async def run_tool_agent(self, messages, tools, system_prompt, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return MockResponse(
                    content=[
                        MockBlock(
                            "tool_use",
                            name="propose_action",
                            input={
                                "action_type": "place_order",
                                "params": {"symbol": "XAUUSD", "direction": "buy", "volume": 0.1},
                                "description": "Open XAUUSD test",
                            },
                            id="tc_pending_1",
                        )
                    ],
                    stop_reason="tool_use",
                )
            return MockResponse(content=[MockBlock("text", text="Proposal ready")], stop_reason="end_turn")

    ensure_infra_ports_registered()
    get_container().register("agent_chat_store", _SlowPersistChatRepo())

    agent = ChatAgent(settings={}, user_id="bg_user", is_admin=True)
    agent._client_lite = _ProposingLiteClient()

    reply, pending = await agent.handle(
        "/fast Bagaimana risiko XAUUSD saat ini?",
        session_id="sess_bg_1",
    )

    assert "Proposal ready" in reply
    assert pending is not None
    await asyncio.wait_for(persist_started.wait(), timeout=1.0)
    bg_tasks = getattr(agent, "_background_tasks", set())
    assert len(bg_tasks) == 1
    allow_finish.set()
    await asyncio.gather(*list(bg_tasks))
    assert len(bg_tasks) == 0


@pytest.mark.asyncio
async def test_turn_stop_auditor_and_loop_detect_fallback_wrapper_slots() -> None:
    """W-09: Proactive Turn 2 0-tool-call failover must work with FallbackClientWrapper when fallback_client is None."""
    fallback_slot_client = SimpleNamespace(provider="openai", model="gpt-4o")

    class _FallbackWrapperStub:
        provider = "openrouter"
        model = "small-free-model:free"
        fallbacks = ["gpt-4o"]
        _active_slot = "primary"

        def __init__(self, fb_client) -> None:
            self.requested_slots: list[str] = []
            self._fb_client = fb_client

        def _get_client(self, slot: str):
            self.requested_slots.append(slot)
            return self._fb_client

    wrapper_like_primary = _FallbackWrapperStub(fallback_slot_client)
    loop = UnifiedAgentLoop(llm_client=wrapper_like_primary, fallback_client=None)
    turn_state = SimpleNamespace(stop_gate_context=SimpleNamespace(mutated_files=set()))
    msgs = [{"role": "user", "content": "Analyze market"}]

    verdict = await TurnStopAuditor.audit_completion_async(
        harness=loop,
        current_messages=msgs,
        final_text="Market looks bullish without calling tool.",
        stage_name="per_asset_eurusd",
        stage_symbol="EURUSD",
        turns=2,
        effective_max_turns=5,
        called_tools=set(),
        unpersisted_validation_failures=set(),
        turn_state=turn_state,
        tool_calls_made=0,
        emergency_recovery_turns_used=0,
        max_emergency_recovery_turns=1,
    )

    assert verdict.can_break is False
    assert wrapper_like_primary.requested_slots == ["fallback_1"]
    assert loop.llm_client is fallback_slot_client


@pytest.mark.asyncio
async def test_fallback_swap_timeout_and_legacy_tool_executor_override() -> None:
    """Fallback retry must respect asyncio.timeout, and run_agent_from_messages must honor explicit tool_executor."""

    class _FailingPrimary:
        provider = "gemini"
        model = "gemini-2.5-flash"

        async def run_tool_agent(self, *args, **kwargs):
            raise RuntimeError("Invalid API key fatal error")

    class _HangingFallback:
        provider = "openai"
        model = "gpt-4o"

        async def run_tool_agent(self, *args, **kwargs):
            await asyncio.Event().wait()
            return MockResponse(content=[MockBlock("text", text="too late")], stop_reason="end_turn")

    timeout_loop = UnifiedAgentLoop(
        llm_client=_FailingPrimary(),
        fallback_client=_HangingFallback(),
        per_turn_timeout_seconds=0.01,
    )
    res_timeout = await timeout_loop.run_loop(
        session=None,
        system_prompt="System prompt",
        messages=[{"role": "user", "content": "Hello"}],
        tools=[],
        max_turns=1,
        timeout_seconds=0.01,
    )
    assert res_timeout.success is False
    assert "timeout" in (res_timeout.error or "").lower() or "timed out" in (res_timeout.error or "").lower()

    # Legacy wrapper must honor explicit tool_executor even if instance already had one, and restore it afterwards
    init_exec = MagicMock()
    init_exec.execute = AsyncMock(return_value={"source": "init"})
    override_exec = MagicMock()
    override_exec.execute = AsyncMock(return_value={"source": "override"})

    exec_client = MagicMock()
    exec_client.provider = "openai"
    exec_client.model = "gpt-4o"
    exec_client.run_tool_agent = AsyncMock(
        side_effect=[
            MockResponse(
                content=[MockBlock("tool_use", name="get_price", input={"symbol": "EURUSD"}, id="call_override_1")],
                stop_reason="tool_use",
            ),
            MockResponse(content=[MockBlock("text", text="Done")], stop_reason="end_turn"),
        ]
    )

    compat_loop = UnifiedAgentLoop(llm_client=exec_client, tool_executor=init_exec)
    res_compat = await compat_loop.run_agent_from_messages(
        session=None,
        system_prompt="System",
        messages=[{"role": "user", "content": "Check"}],
        tools=[{"name": "get_price", "description": "price"}],
        tool_executor=override_exec,
    )
    assert res_compat.success is True
    assert override_exec.execute.called
    assert not init_exec.execute.called
    assert compat_loop.tool_executor is init_exec


@pytest.mark.asyncio
async def test_telegram_handle_streaming_strips_bare_tier_prefix(db_session) -> None:
    """W-09: TelegramChatAgent streaming flow must strip bare /fast prefix consistently before saving."""
    from monika.interfaces.telegram.chat_agent import TelegramChatAgent

    class _TestChatRepo(SqlAlchemyAgentChatRepository):
        def open_tx(self):
            @asynccontextmanager
            async def _scope():
                yield db_session

            return _scope()

    class _StreamingLiteClient:
        provider = "gemini"
        provider_name = "gemini"
        model = "gemini-2.5-flash"
        model_name = "gemini-2.5-flash"

        async def generate_content_stream(self, **kwargs):
            yield "Ready."

        async def run_tool_agent(self, messages, tools, system_prompt, **kwargs):
            return MockResponse(content=[MockBlock("text", text="Ready.")], stop_reason="end_turn")

    ensure_infra_ports_registered()
    get_container().register("agent_chat_store", _TestChatRepo())

    agent = TelegramChatAgent(settings={}, user_id=999, is_admin=True)
    agent._client_lite = _StreamingLiteClient()

    fake_msg = SimpleNamespace(edit_text=AsyncMock())
    fake_update = SimpleNamespace(
        message=SimpleNamespace(text="/fast halo monika", reply_text=AsyncMock(return_value=fake_msg))
    )

    @asynccontextmanager
    async def _db_ctx():
        yield db_session

    with patch("monika.interfaces.telegram.chat_agent.get_session", side_effect=_db_ctx):
        reply, _ = await agent.handle(fake_update, SimpleNamespace(), stream=True)

    assert reply.startswith("Ready.")
    from monika.infrastructure.database.models import AgentSessionMessage

    rows = (
        (
            await db_session.execute(
                select(AgentSessionMessage).where(
                    AgentSessionMessage.session_id == "999",
                    AgentSessionMessage.role == "user",
                )
            )
        )
        .scalars()
        .all()
    )
    assert [row.content for row in rows] == ["halo monika"]
