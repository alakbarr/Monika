"""Regression & 100%-branch coverage tests for 520-case Chat Agent Audit fixes (Part 1: Chat, Routing, Safety, Risk, Cache)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent.chat.action_state import ActionStateComponent
from monika.application.agent.chat.pending_actions import PendingAction
from monika.application.agent.chat.prompt_builder import PromptBuilderComponent
from monika.application.agent.chat.streaming import StreamingComponent
from monika.application.agent.chat.tiers import ExecutionTiersComponent
from monika.application.agent.chat_intent_fusion import extract_interleaved_entity_anchors
from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.analysis.tools.tools_definitions import OPERATOR_INTERACTIVE_TOOLS
from monika.core.llm.cache_breakpoint_manager import CacheBreakpointManager
from monika.core.security.tool_classification import classify_extended_hitl_tool
from monika.domain.risk.risk_state_manager import fetch_current_risk_state


# ---------------------------------------------------------------------------
# 1. ActionStateComponent & tool_classification.py (RC-04, RC-05, RC-06)
# ---------------------------------------------------------------------------


def test_classify_extended_hitl_tool_all_branches() -> None:
    assert classify_extended_hitl_tool("terminal_interactive_open", {})[0] == "hitl_tool_execution"
    assert classify_extended_hitl_tool("browser_session_click", {})[0] == "hitl_tool_execution"
    assert classify_extended_hitl_tool("browser_session_type", {})[0] == "hitl_tool_execution"
    assert classify_extended_hitl_tool("restart_mt5_service", {})[0] == "hitl_tool_execution"
    assert classify_extended_hitl_tool("update_config_parameter", {})[0] == "hitl_tool_execution"
    assert classify_extended_hitl_tool("skill_manage", {"action": "create"})[0] == "hitl_tool_execution"
    assert classify_extended_hitl_tool("skill_manage", {"action": "list"}) == (None, None)


def test_action_state_hitl_tool_execution_and_admin_rbac() -> None:
    class _DummyState(ActionStateComponent):
        def __init__(self, is_admin: bool) -> None:
            self._proposals_paused = False
            self.is_admin = is_admin
            self.guardrail_controller = SimpleNamespace(
                validate_tool_call=lambda **kw: SimpleNamespace(allowed=True, guard_name="", reason="")
            )

    admin_state = _DummyState(is_admin=True)
    pa = admin_state._create_pending_action(
        {
            "action_type": "hitl_tool_execution",
            "params": {"tool_name": "restart_mt5_service", "args": {"reason": "reconnect"}},
            "description": "Restart MT5",
        }
    )
    assert isinstance(pa, PendingAction)
    assert "restart_mt5_service" in pa.description

    pa_no_desc = admin_state._create_pending_action(
        {
            "action_type": "hitl_tool_execution",
            "params": {"tool_name": "skill_manage", "args": {"action": "create"}},
        }
    )
    assert isinstance(pa_no_desc, PendingAction)
    assert "skill_manage" in pa_no_desc.description

    user_state = _DummyState(is_admin=False)
    for priv in ("hitl_tool_execution", "desktop_gui_action", "execute_terminal_command", "db_mutation"):
        assert user_state._create_pending_action({"action_type": priv, "params": {}}) is None


# ---------------------------------------------------------------------------
# 2. PromptBuilderComponent (RC-02, RC-15, Round-2 single-tool macro exclusions)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_prompt_builder_macro_exclusions_and_edge_branches() -> None:
    class _PB(PromptBuilderComponent):
        def __init__(self) -> None:
            self.settings = {}
            self.user_id = "user_alpha"
            self.interface = "telegram"
            self._last_intent_decision = None

    pb = _PB()
    assert pb._is_macro_event_query("Ada jadwal rilis berita ekonomi high-impact CPI/FOMC hari ini?") is False
    assert pb._is_macro_event_query("Cek odds Polymarket pemangkasan suku bunga The Fed") is False
    assert pb._is_macro_event_query("Bandingkan (diff) pernyataan FOMC/ECB terbaru") is False
    assert pb._is_macro_event_query("Analisis G10 macro divergence saat ini") is False
    assert pb._is_macro_event_query("Evaluasi economic surprise terbaru (actual vs forecast) AS") is False
    assert pb._is_macro_event_query("Cek Fed Net Liquidity TGA RRP saat ini") is False
    # Deep research keywords still override exclusions
    assert pb._is_macro_event_query("Riset mendalam komprehensif jadwal rilis FOMC dan market surprise") is True

    # Empty playbook sections branch
    fake_rt = SimpleNamespace(load_skill_content=lambda name, required=True: "")
    with patch("monika.application.skills.unified_runtime.get_skills_runtime", return_value=fake_rt):
        assert pb._inject_macro_playbooks("BASE_SYS", user_query="Peluang rate hike FOMC?") == "BASE_SYS"

    # Empty clean_key in _ensure_intent_signals
    assert await pb._ensure_intent_signals("   ") is None

    # _build_system_prompt: TypeError fallback on list_active_user_preferences + chart_workspace + other-user filter
    pref_chart = SimpleNamespace(category="chart_workspace", user_id="user_alpha", key="k1", value_json="v1")
    pref_other = SimpleNamespace(category="chat_memory_user", user_id="user_beta", key="secret", value_json="SECRET")
    pref_mine = SimpleNamespace(category="chat_memory_user", user_id="user_alpha", key="codename", value_json="GARUDA")

    captured_core: list[str] = []

    def _fake_compile(**kw):
        captured_core.append(str(kw.get("core_memory", "")))
        return SimpleNamespace(system_prompt="STATIC", block3_volatile_user="DYN", self_check_suffix="")

    from monika.core.container import get_container
    from monika.domain.ports.agent_chat_store_port import AgentChatStorePort

    store_mock = MagicMock(spec=AgentChatStorePort)
    store_mock.list_open_positions = AsyncMock(return_value=[])
    store_mock.list_open_paper_trades = AsyncMock(return_value=[])
    store_mock.count_pending_triggers = AsyncMock(return_value=0)
    store_mock.get_latest_risk_state_since = AsyncMock(return_value=None)

    async def _list_prefs(tx=None, **kw):
        if "user_id" in kw:
            raise TypeError("legacy signature")
        return [pref_chart, pref_other, pref_mine]

    store_mock.list_active_user_preferences = _list_prefs
    container = get_container()
    prev_store = container.get("agent_chat_store")
    container.register("agent_chat_store", store_mock)
    try:
        with (
            patch(
                "monika.application.skills.unified_runtime.get_skills_runtime",
                return_value=SimpleNamespace(get_compact_skills_catalog=lambda **kw: ""),
            ),
            patch(
                "monika.application.analysis.prompt.prompt_compiler.compile_four_block_prompt",
                side_effect=_fake_compile,
            ),
        ):
            pair = await pb._build_system_prompt(session=MagicMock(), domain_profile="trading", task_prompt="hi")
            assert pair[0] == "STATIC"
            assert "GARUDA" in captured_core[0]
            assert "SECRET" not in captured_core[0]
    finally:
        if prev_store is not None:
            container.register("agent_chat_store", prev_store)


# ---------------------------------------------------------------------------
# 3. StreamingComponent (RC-04, RC-05, RC-06, RC-07 + listener & streaming)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_streaming_component_safety_fortress_and_stream_paths() -> None:
    class _FakeExec:
        def __init__(self, result_fn=None) -> None:
            self.calls: list[tuple[str, dict]] = []
            self._result_fn = result_fn or (lambda name, args: {"status": "success", "echo": name})

        async def execute(self, tool_name: str, tool_input: dict):
            self.calls.append((tool_name, tool_input))
            return self._result_fn(tool_name, tool_input)

    class _StreamProbe(StreamingComponent):
        def __init__(self, *, is_admin=True, allow_pending=True, settings=None) -> None:
            self.is_admin = is_admin
            self._allow_pending = allow_pending
            self.settings = settings or {}
            self.tool_event_listener = None
            self._proposals_paused = False
            self._last_intercepted_pending = None
            self._tool_router = MagicMock()
            self._mcp_synced = False
            self._active_stream_delta_cb = None
            self._last_turn_streamed = False

        def _create_pending_action(self, proposed: dict):
            if not self._allow_pending:
                return None
            return PendingAction(
                action_id="pa_123",
                action_type=str(proposed.get("action_type", "hitl_tool_execution")),
                params=proposed.get("params") or {},
                description=str(proposed.get("description", "")),
            )

    # 3a. Terminal: read-only passes through; mutating pending, non-admin RBAC, admin unavailable
    p_admin = _StreamProbe(is_admin=True, allow_pending=True)
    ex = _FakeExec()
    p_admin._instrument_executor(ex)
    ro = await ex.execute("terminal", {"command": "git status"})
    assert ro["status"] == "success"
    mut = await ex.execute("terminal", {"command": "rm -rf tmp"})
    assert mut["status"] == "pending_operator_approval"

    p_user = _StreamProbe(is_admin=False, allow_pending=False)
    ex_u = _FakeExec()
    p_user._instrument_executor(ex_u)
    rb = await ex_u.execute("terminal", {"command": "rm -rf tmp"})
    assert rb["status"] == "blocked_by_safety_fortress" and rb["blocked_by_rbac"] is True

    p_nochan = _StreamProbe(is_admin=True, allow_pending=False)
    ex_nc = _FakeExec()
    p_nochan._instrument_executor(ex_nc)
    nc = await ex_nc.execute("terminal", {"command": "rm -rf tmp"})
    assert nc["status"] == "blocked_by_safety_fortress" and "blocked_by_rbac" not in nc

    # 3b. computer_use: screenshot allowed when configured; click/type/key intercepted; non-admin RBAC & unavailable
    p_cua = _StreamProbe(is_admin=True, allow_pending=True, settings={"cua": {"allow_unprompted_screenshot": True}})
    ex_c = _FakeExec()
    p_cua._instrument_executor(ex_c)
    assert (await ex_c.execute("computer_use", {"action": "screenshot"}))["status"] == "success"
    gui_res = await ex_c.execute(
        "computer_use", {"action": "click", "coordinate": [10, 20], "text": "ok", "key": "Enter"}
    )
    assert gui_res["status"] == "pending_operator_approval"
    assert (await ex_c.execute("computer_use", {"action": "click"}))["status"] == "pending_operator_approval"

    rb_cua = await ex_u.execute("computer_use", {"action": "click"})
    assert rb_cua["status"] == "blocked_by_rbac"
    nc_cua = await ex_nc.execute("computer_use", {"action": "click"})
    assert nc_cua["status"] == "blocked_by_safety_fortress"

    # 3c. Extended HITL tools (skill_manage create hits classify_extended_hitl_tool lines 292-299)
    assert (await ex.execute("skill_manage", {"action": "create", "name": "demo"}))[
        "status"
    ] == "pending_operator_approval"
    assert (await ex_u.execute("skill_manage", {"action": "create", "name": "demo"}))["status"] == "blocked_by_rbac"
    assert (await ex_nc.execute("skill_manage", {"action": "create", "name": "demo"}))[
        "status"
    ] == "blocked_by_safety_fortress"

    # 3d. propose_action denial circuit breaker + stale quote tracking & discard
    p_admin._proposals_paused = True
    brk = await ex.execute("propose_action", {"action_type": "place_order", "params": {"symbol": "XAUUSD"}})
    assert brk["status"] == "blocked_by_denial_circuit_breaker"
    p_admin._proposals_paused = False

    quote_seq = iter(
        [
            {"symbol": "XAUUSD", "status": "stale_quote", "is_stale": True},
            {"symbol": "XAUUSD", "status": "success", "bid": 3639.8},
            {"symbol": "", "status": "success"},
            {"symbol": "EURUSD", "status": "unknown"},
            "non_dict_res",
        ]
    )
    ex_q = _FakeExec(result_fn=lambda n, a: next(quote_seq) if n == "get_market_quote" else {"status": "ok"})
    events: list[tuple[str, dict]] = []

    async def _async_listener(ev: str, payload: dict) -> None:
        events.append((ev, payload))

    p_admin.set_tool_event_listener(_async_listener)
    p_admin._instrument_executor(ex_q)
    await ex_q.execute("get_market_quote", {"symbol": "XAUUSD"})
    blocked_stale = await ex_q.execute("propose_action", {"action_type": "place_order", "params": {"symbol": "XAUUSD"}})
    assert blocked_stale["status"] == "blocked_stale_quote"
    await ex_q.execute("get_market_quote", {"symbol": "XAUUSD"})
    passed_fresh = await ex_q.execute("propose_action", {"action_type": "place_order", "params": {"symbol": "XAUUSD"}})
    assert passed_fresh["status"] == "ok"
    await ex_q.execute("get_market_quote", {})
    await ex_q.execute("get_market_quote", {"symbol": "EURUSD"})
    await ex_q.execute("get_market_quote", {"symbol": "GBPUSD"})

    # Sync listener + long summary (>120 chars) + failing listener
    sync_ev: list[str] = []
    p_admin.set_tool_event_listener(lambda ev, pl: sync_ev.append(ev))
    ex_long = _FakeExec(result_fn=lambda n, a: {"status": "ok", "blob": "X" * 200})
    p_admin._instrument_executor(ex_long)
    await ex_long.execute("noop", {})
    assert sync_ev == ["start", "result"]

    def _boom_listener(ev: str, pl: dict) -> None:
        raise RuntimeError("listener boom")

    p_admin.set_tool_event_listener(_boom_listener)
    ex_boom = _FakeExec()
    p_admin._instrument_executor(ex_boom)
    assert (await ex_boom.execute("noop", {}))["status"] == "success"

    # 3e. _ensure_mcp_tools_synced (success with MCP tool + no _ensure_builtins_loaded + error)
    from monika.core.container import get_container
    from monika.domain.ports.agent_chat_runtime_port import AgentChatRuntimePort

    container = get_container()
    prev_chat_rt = container.get("agent_chat_runtime_port")
    fake_entry = SimpleNamespace(get_anthropic_schema=lambda: {"name": "mcp_demo_read", "description": "demo"})
    fake_reg = SimpleNamespace(_tools={"mcp_demo_read": fake_entry, "normal_tool": fake_entry})
    try:
        rt_ok = MagicMock(spec=AgentChatRuntimePort)
        rt_ok.initialize_mcp_servers = AsyncMock()
        container.register("agent_chat_runtime_port", rt_ok)
        with patch("monika.application.analysis.tools.unified_registry.unified_tool_registry", fake_reg):
            await p_admin._ensure_mcp_tools_synced()
            assert p_admin._mcp_synced is True
            p_admin._tool_router.update_tools.assert_called_once()

        p_err = _StreamProbe()
        rt_err = MagicMock(spec=AgentChatRuntimePort)
        rt_err.initialize_mcp_servers = AsyncMock(side_effect=RuntimeError("mcp down"))
        container.register("agent_chat_runtime_port", rt_err)
        await p_err._ensure_mcp_tools_synced()
    finally:
        if prev_chat_rt is not None:
            container.register("agent_chat_runtime_port", prev_chat_rt)

    # 3f. _handle_token_callback_stream & _stream_response
    class _FullStreamProbe(_StreamProbe):
        def _detect_model_preference(self, msg: str):
            return "auto"

        def _strip_tier_command_prefix(self, msg: str, pref: str):
            return msg

        def _normalize_tier_preference(self, pref):
            return pref or "auto"

        def _resolve_domain_intent(self, msg: str, **kw):
            return ("coding", "coding_agent") if "code" in msg else ("trading", "chat_telegram")

        async def _resolve_tier_with_sticky(self, msg: str, pref: str):
            return "tier_lite"

        async def _handle_internal(self, user_message: str, **kw):
            cb = getattr(self, "_active_stream_delta_cb", None)
            if cb and "emit" in user_message:
                await cb("")
                await cb("tok1")
            return ("final_reply", None)

    sp = _FullStreamProbe()
    got_async: list[str] = []

    async def _async_tok(c: str) -> None:
        got_async.append(c)

    r1, _ = await sp._handle_token_callback_stream("emit hi", _async_tok)
    assert r1 == "final_reply" and got_async == ["", "tok1"]

    got_sync: list[str] = []
    r2, _ = await sp._handle_token_callback_stream("code fallback", lambda c: got_sync.append(c))
    assert r2 == "final_reply" and got_sync == ["final_reply"]

    got_async_fb: list[str] = []

    async def _async_fb(c: str) -> None:
        got_async_fb.append(c)

    await sp._handle_token_callback_stream("code fb2", _async_fb)
    assert got_async_fb == ["final_reply"]

    # explicit non-auto preference on coding + no token_callback
    sp._normalize_tier_preference = lambda pref: "tier_deep"
    r3, _ = await sp._handle_token_callback_stream("code no cb", None)
    assert r3 == "final_reply"

    async def _gen():
        yield "hello "
        yield SimpleNamespace(text="world")

    streamed = await sp._stream_response(None, None, _gen())
    assert streamed == "hello world"


# ---------------------------------------------------------------------------
# 4. ExecutionTiersComponent (streaming fallback + free-tier [Session:] shard)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tiers_stream_fallback_and_free_tier_session_scoping() -> None:
    class _TiersProbe(ExecutionTiersComponent):
        def __init__(self) -> None:
            self.settings = {"llm": {"model_catalog": {"gemini-3.5-flash-lite": {"cost_tier": "free"}}}}
            self.user_id = "u1"
            self.is_admin = True
            self.execution_service = None
            self.guardrail_controller = None
            self._active_stream_delta_cb = None
            self._active_session_id = "sess_free_1"

    probe = _TiersProbe()

    async def _stream_iter(**kw):
        yield ""
        yield "chunk1"
        yield SimpleNamespace(text="chunk2")

    # Sync + async delta callbacks on zero-tool stream_generate fallback
    seen_sync: list[str] = []
    probe._active_stream_delta_cb = lambda p: seen_sync.append(p)
    client_stream = SimpleNamespace(stream_generate=_stream_iter)
    out_sync = await probe._execute_tier_via_harness(
        client=client_stream,
        system_prompt=("SYS_STATIC", "SYS_DYN"),
        history=[],
        message_payload="hi",
        tools=[],
        tool_executor=None,
        stage_name="tier_lite",
        task_role="chat_telegram",
    )
    assert out_sync["reply"] == "chunk1chunk2" and seen_sync == ["chunk1", "chunk2"]

    seen_async: list[str] = []

    async def _acb(p: str) -> None:
        seen_async.append(p)

    probe._active_stream_delta_cb = _acb
    out_async = await probe._execute_tier_via_harness(
        client=client_stream,
        system_prompt="SYS_STR",
        history=[],
        message_payload="hi",
        tools=[],
        tool_executor=None,
        stage_name="tier_lite",
        task_role="chat_telegram",
    )
    assert out_async["reply"] == "chunk1chunk2" and seen_async == ["chunk1", "chunk2"]

    # Non-AsyncIterable stream_generate + no callback, plus valid stream_generate with delta_cb=None (tiers.py:237->233)
    probe._active_stream_delta_cb = None
    out_nocb = await probe._execute_tier_via_harness(
        client=client_stream,
        system_prompt="SYS_STR",
        history=[],
        message_payload="hi",
        tools=[],
        tool_executor=None,
        stage_name="tier_lite",
        task_role="chat_telegram",
    )
    assert out_nocb["reply"] == "chunk1chunk2"

    out_empty = await probe._execute_tier_via_harness(
        client=SimpleNamespace(stream_generate=lambda **kw: "not_async_iter"),
        system_prompt="SYS_STR",
        history=[],
        message_payload="hi",
        tools=[],
        tool_executor=None,
        stage_name="tier_lite",
        task_role="chat_telegram",
    )
    assert out_empty["reply"] == ""

    # _run_client_stream with guardrail_controller=None (tiers.py:569->571)
    async def _fake_stream_loop(self, *, on_text_delta=None, **kw):
        if on_text_delta:
            await on_text_delta("streamed_ok")
        return SimpleNamespace(
            final_text="streamed_ok",
            tool_calls_made=0,
            turns=1,
            input_tokens=5,
            output_tokens=2,
            thinking_tokens=0,
            cached_tokens=0,
            total_cost_usd=0.0,
            proposed_action=None,
            tool_evidence=[],
            success=True,
            error=None,
        )

    stream_client_native = SimpleNamespace(generate_stream=AsyncMock())
    with patch("monika.application.agent.harness.unified_agent_loop.UnifiedAgentLoop.run_loop", _fake_stream_loop):
        collected = [
            c
            async for c in probe._run_client_stream(
                stream_client_native,
                AsyncMock(),
                "SYS",
                [],
                "hello",
                tool_executor=None,
            )
        ]
        assert "streamed_ok" in "".join(collected)

    # Free-tier [Session:<id>] prefixing belongs in volatile user message tail (preserving static system_prompt KV prefix)
    captured_sys: list[str] = []
    captured_msgs: list[list[dict[str, object]]] = []

    async def _fake_run_loop(self, *, system_prompt, messages=None, **kw):
        captured_sys.append(str(system_prompt))
        captured_msgs.append(list(messages or []))
        return SimpleNamespace(
            final_text="ok",
            tool_calls_made=0,
            turns=1,
            input_tokens=10,
            output_tokens=5,
            thinking_tokens=0,
            cached_tokens=0,
            total_cost_usd=0.0,
            proposed_action=None,
            tool_evidence=[],
            success=True,
            error=None,
        )

    fake_client = SimpleNamespace(model_name="gemini-3.5-flash-lite", generate=AsyncMock())
    with patch("monika.application.agent.harness.unified_agent_loop.UnifiedAgentLoop.run_loop", _fake_run_loop):
        await probe._execute_tier_via_harness(
            client=fake_client,
            system_prompt="PLAIN_SYS",
            history=[],
            message_payload="hi",
            tools=[],
            tool_executor=SimpleNamespace(session_id="s42"),
            stage_name="tier_lite",
            task_role="chat_telegram",
            extra_guard_context={"original_user_query": "hi"},
        )
        await probe._execute_tier_via_harness(
            client=fake_client,
            system_prompt="PLAIN_SYS",
            history=[],
            message_payload="[Session:s42]\nALREADY_USER",
            tools=[],
            tool_executor=SimpleNamespace(session_id="s42"),
            stage_name="tier_lite",
            task_role="chat_telegram",
        )
    assert captured_sys[0] == "PLAIN_SYS"
    assert captured_sys[1] == "PLAIN_SYS"
    assert str(captured_msgs[0][-1]["content"]).startswith("[Session:s42]\nhi")
    assert str(captured_msgs[1][-1]["content"]).startswith("[Session:s42]\nALREADY_USER")


# ---------------------------------------------------------------------------
# 5. Routing & Intent Fusion (RC-02, RC-15, Round-2 all routing branches)
# ---------------------------------------------------------------------------


def test_chat_intent_fusion_and_router_full_branch_coverage() -> None:
    fusion_queries = [
        "Cek polymarket odds, pmi manufaktur, kejutan ekonomi surprise, g10 macro divergence, net liquidity TGA RRP",
        "Arsipkan intelijen pasar lama",
        "Cek decision quality, ticket #99999, negative constraint, ad-hoc debate simbol, optimal intraday PDH VWAP, liquidity zone BSL",
        "Cek error log sistem dan telemetri CPU RAM disk",
        "Tolong ingat preferensi saya di memori dan tampilkan aturan pantangan",
        "Cari riwayat percakapan sebelumnya, jadwalkan cron tiap pagi, delegasi subagent paralel, daftar todo checklist, masuk plan mode, klarifikasi opsi pilihan",
        "Jelaskan aturan ev-positive RRR di RiskGate Monika sesuai AGENTS.md",
        "Cek swap overnight EURUSD dan divergensi RSI",
        "Cari riwayat percakapan sebelumnya tentang XAUUSD",
    ]
    for q in fusion_queries:
        anchors = extract_interleaved_entity_anchors(q)
        assert isinstance(anchors, list) and len(anchors) > 0

    router = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)
    # Direct dispatcher branch checks (empty general query, negative constraint in general, greeting in special_intents)
    assert router._dispatcher.route_explicit_domain("", "general")
    assert "get_active_negative_constraints" in [
        t["name"]
        for t in (
            router._dispatcher.route_explicit_domain("tampilkan aturan pantangan negative constraint", "general") or []
        )
    ]
    assert router._dispatcher.route_special_intents("Halo Monika!") == []
    # Explicit domain: coding (all sub-branches)
    coding_qs = [
        "Cek parameter plateau optimization strategi",
        "Cek CPU RAM disk server",
        "Tampilkan daftar script tersimpan saved scripts",
        "Masuk plan mode susun rencana arsitektur",
        "Cari diskusi kita sebelumnya tentang RiskGate",
        "Saya mau buat otomasi trading baru yang canggih",
        "Buatkan ringkasan.docx sekarang",
        "Refactor fungsi Python ini untuk XAUUSD",
    ]
    for q in coding_qs:
        names = [t["name"] for t in router.route_tools_for_query(q, domain="coding")]
        assert names

    # Explicit domain: general (empty + all sub-branches)
    assert router.route_tools_for_query("", domain="general")
    general_qs = [
        "Cek CPU RAM disk server",
        "Cek parameter plateau optimization strategi",
        "Tampilkan daftar active negative constraints",
        "Buatkan file ringkasan.docx",
        "Buatkan presentasi slide deck .pptx",
        "Cari percakapan kita sebelumnya tentang topic",
        "Tampilkan daftar script tersimpan saved scripts",
        "Saya mau buat otomasi trading canggih",
        "Hitung bunga majemuk investasi 10%",
        "Jadwalkan cron setiap pagi dan masuk plan mode",
        "Ingat preferensi saya di memori",
        "Apa saja skill dan kemampuan kamu?",
        "Buatkan file notes.txt di workspace",
    ]
    for q in general_qs:
        names = [t["name"] for t in router.route_tools_for_query(q, domain="general")]
        assert names

    # Explicit domain: cua & research
    cua_names = [
        t["name"] for t in router.route_tools_for_query("Buka https://example.com klik tombol submit", domain="cua")
    ]
    assert "browser_session_navigate" in cua_names
    res_names = [
        t["name"]
        for t in router.route_tools_for_query("Cari diskusi kita sebelumnya tentang XAUUSD", domain="research")
    ]
    assert "session_search" in res_names

    # Special intents (domain=None)
    assert router.route_tools_for_query("Halo Monika!") == []
    assert "get_economic_surprise" in [
        t["name"] for t in router.route_tools_for_query("Evaluasi economic surprise actual vs forecast minggu ini")
    ]
    assert "get_fed_net_liquidity_and_stress" in [
        t["name"] for t in router.route_tools_for_query("Cek Fed Net Liquidity TGA dan RRP sekarang")
    ]
    assert "session_search" in [
        t["name"] for t in router.route_tools_for_query("Cari diskusi kita kemarin tentang RiskGate")
    ]
    assert "get_active_negative_constraints" in [
        t["name"] for t in router.route_tools_for_query("Tampilkan aturan pantangan negative constraint")
    ]
    assert "generate_docx_report" in [
        t["name"] for t in router.route_tools_for_query("Buatkan file laporan_xau.docx sekarang")
    ]
    assert "list_saved_scripts" in [
        t["name"] for t in router.route_tools_for_query("Tampilkan daftar script tersimpan (saved scripts)")
    ]
    assert "clarify_with_user" in [
        t["name"] for t in router.route_tools_for_query("Saya mau buat otomasi trading baru yang canggih")
    ]
    assert "enter_plan_mode" in [
        t["name"]
        for t in router.route_tools_for_query("Refactor kode Python ini lalu masuk plan mode dan ingat preferensi saya")
    ]
    assert "browser_session_navigate" in [
        t["name"]
        for t in router.route_tools_for_query("Klik tombol submit di https://example.com pakai browser_session_click")
    ]

    # Domain verticals: learning, pre-event polymarket, power tools (symbol vs non-symbol), trade ticket
    assert "trigger_learning_cycle" in [
        t["name"] for t in router.route_tools_for_query("Jalankan refleksi learning dari kesalahan transaksi")
    ]
    assert "get_prediction_market_odds" in [
        t["name"] for t in router.route_tools_for_query("Prediksi sebelum rilis CPI dengan polymarket odds")
    ]
    assert "get_market_quote" in [t["name"] for t in router.route_tools_for_query("Jadwalkan cron XAUUSD setiap jam")]
    assert "manage_cron" in [
        t["name"] for t in router.route_tools_for_query("Jadwalkan cron pengingat harian setiap pagi")
    ]
    assert "get_trade_details" in [t["name"] for t in router.route_tools_for_query("Cek detail order ticket #99999999")]

    # Empty catalog router hits `if selected:` false branches cleanly without crashing
    empty_router = ChatToolRouter([])
    for q in (
        "Evaluasi economic surprise minggu ini",
        "Cek Fed Net Liquidity TGA RRP",
        "Tampilkan aturan pantangan negative constraint",
        "Buatkan file ringkasan.docx",
        "Tampilkan saved scripts",
        "Saya mau buat otomasi trading baru",
        "Jadwalkan cron harian",
    ):
        assert empty_router.route_tools_for_query(q) == []

    # Intent-signals bypass on slash/non-trading vertical in ChatToolRouter.route_tools_for_query
    res_slash = router.route_tools_for_query("/help", intent_signals={"intent": "general_chat"})
    assert res_slash == []


# ---------------------------------------------------------------------------
# 6. CacheBreakpointManager free-tier bypass (RC-14)
# ---------------------------------------------------------------------------


def test_cache_breakpoint_manager_free_tier_catalog_all_branches() -> None:
    cfg = {
        "llm": {
            "model_catalog": {
                "gemini-3.5-flash-lite": {"cost_tier": "free"},
                "gemini-2.5-pro": {"cost_tier": "paid"},
            }
        }
    }
    assert (
        CacheBreakpointManager._is_free_tier_catalog_model(settings={"llm": {"model_catalog": "bad"}}, model_name="x")
        is False
    )
    assert CacheBreakpointManager._is_free_tier_catalog_model(settings=cfg, model_name="gemini-3.5-flash-lite") is True
    assert CacheBreakpointManager._is_free_tier_catalog_model(settings=cfg, model_name="GEMINI-3.5-FLASH-LITE") is True
    assert CacheBreakpointManager._is_free_tier_catalog_model(settings=cfg, model_name="gemini-2.5-pro") is False
    assert CacheBreakpointManager._is_free_tier_catalog_model(settings=cfg, model_name="unknown-model") is False

    assert (
        CacheBreakpointManager.should_inject_anchor(
            provider_name="gemini",
            model_name="gemini-3.5-flash-lite",
            task_role="stage2_per_asset_primary",
            settings=cfg,
        )
        is False
    )
    raw_prompt = "Short system prompt"
    padded = CacheBreakpointManager.pad_system_prompt_to_threshold(
        raw_prompt,
        provider_name="gemini",
        model_name="gemini-3.5-flash-lite",
        task_role="stage2_per_asset_primary",
        settings=cfg,
    )
    assert padded == raw_prompt


# ---------------------------------------------------------------------------
# 7. RiskStateManager paper-mode equity isolation (RC-03)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_risk_state_manager_paper_equity_isolation_all_branches() -> None:
    class _FakeRepo:
        def __init__(self, row=None) -> None:
            self._row = row

        async def get_risk_gate_read_snapshot(self, **kw):
            return {"state": self._row, "open_positions_count": 1}

    paper_settings = {"paper_trading": {"enabled": True, "initial_balance": 10000.0}}

    # Live MT5 account ($76,816.79) must be ignored in paper mode -> falls back to paper initial_balance
    live_mt5 = SimpleNamespace(
        get_account_info=AsyncMock(return_value={"equity": 76816.79, "server": "ICMarkets-Live", "is_paper": False})
    )
    with (
        patch("monika.domain.ports.get_default_risk_data_provider", return_value=_FakeRepo()),
        patch("monika.domain.ports.get_default_broker_client", return_value=live_mt5),
    ):
        st = await fetch_current_risk_state(session=MagicMock(), settings=paper_settings)
        assert st["current_equity"] == 10000.0

    # Paper SimulatedBrokerAdapter account (is_paper=True) is preserved
    paper_sim = SimpleNamespace(get_account_info=AsyncMock(return_value={"equity": 10518.75, "is_paper": True}))
    with (
        patch("monika.domain.ports.get_default_risk_data_provider", return_value=_FakeRepo()),
        patch("monika.domain.ports.get_default_broker_client", return_value=paper_sim),
    ):
        st2 = await fetch_current_risk_state(session=MagicMock(), settings=paper_settings)
        assert st2["current_equity"] == 10518.75

    # Broker returns None / invalid equity / raises error + invalid paper initial_balance
    for bad_acc in (None, {"equity": None, "is_paper": True}, {"equity": -5.0, "is_paper": True}):
        bad_client = SimpleNamespace(get_account_info=AsyncMock(return_value=bad_acc))
        with (
            patch("monika.domain.ports.get_default_risk_data_provider", return_value=_FakeRepo()),
            patch("monika.domain.ports.get_default_broker_client", return_value=bad_client),
        ):
            st_bad = await fetch_current_risk_state(
                session=MagicMock(),
                settings={"paper_trading": {"enabled": True, "initial_balance": -1.0}},
            )
            assert st_bad["equity_available"] is False

    with (
        patch("monika.domain.ports.get_default_risk_data_provider", return_value=_FakeRepo()),
        patch("monika.domain.ports.get_default_broker_client", return_value=None),
    ):
        st_none = await fetch_current_risk_state(session=MagicMock(), settings={"paper_trading": {"enabled": False}})
        assert st_none["equity_available"] is False
