"""Comprehensive verification & 100% branch coverage tests for Fase P1:
- Zero-ghost CapabilityPackRegistry SSOT & alias reconciliation
- Two-stage Decision-Model router (Stage-1 packs, Stage-2 re-rank/fast-skip, failover, 4k envelope)
- Cross-domain Decision signal retention (removing regex/domain hijacking)
- KV-cache tool-prefix SHA-256 invariance & invoke_deferred_tool safety enforcement
- 8-part cross-domain truncation guardrail & Gemini-4 / model_catalog prompt capacity tiers
"""

from __future__ import annotations

from collections import deque
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent import chat_intent_fusion
from monika.application.agent.chat.coordinator import ChatAgent
from monika.application.agent.chat_tool_policy import ChatToolPolicy
from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness.context_budget_manager import ContextBudgetManager
from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader
from monika.application.agent.harness.tool_outcome_processor import ToolOutcomeProcessor
from monika.application.agent.routing import (
    CapabilityPackRegistry,
    build_routing_context_envelope,
    build_stage1_pack_questions,
    build_stage2_tool_rerank_questions,
    extract_pack_probabilities,
    infer_effective_domain,
    invoke_stage2_rerank,
    rank_candidates_hybrid_fallback,
)
from monika.application.analysis.tools._executor_dispatch import execute_tool_dispatch
from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
from monika.application.analysis.tools.domain.tool_search_tools import (
    InvokeDeferredToolInput,
    execute_deferred_tool_call,
    handle_invoke_deferred_tool,
)
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.domain.ports.runtime_ports import PromptCapacityTier
from monika.infrastructure.llm.prompt_tiers import (
    resolve_adaptive_compact_tool_budget,
    resolve_prompt_capacity_tier,
)


def _sha256_tools(tools: list[dict]) -> str:
    return hashlib.sha256(json.dumps(tools, sort_keys=True).encode("utf-8")).hexdigest()


def test_capability_pack_registry_zero_ghosts_and_aliases() -> None:
    unified_tool_registry._ensure_builtins_loaded()
    op_names = {t.get("name", "") for t in OPERATOR_INTERACTIVE_TOOLS if isinstance(t, dict) and t.get("name")}
    uni_names = set(unified_tool_registry._tools.keys())
    ghosts = CapabilityPackRegistry.find_ghost_tools(op_names | uni_names)
    assert ghosts == []

    # Verify remaining legacy ghost tools remain eradicated, while P6 real trigger tools are wired cleanly
    eliminated_ghosts = {
        "arm_pre_news_shield",
        "get_autonomous_mission_status",
        "control_autonomous_mission",
        "run_walk_forward_validation",
        "place_pending_order",
        "cancel_pending_order",
        "quarantine_symbol",
    }
    assert not (eliminated_ghosts & set(CapabilityPackRegistry.all_referenced_tools()))
    assert {"create_indicator_alert", "schedule_event_rule"}.issubset(op_names)
    assert not (eliminated_ghosts & set(ChatToolPolicy.PACK_MISSIONS))
    assert not (eliminated_ghosts & set(ChatToolPolicy.PACK_STRATEGY_LAB))
    assert not (eliminated_ghosts & set(ChatToolPolicy.PACK_MT5_TOOLKIT))

    assert CapabilityPackRegistry.get_pack("macro_and_calendar") is not None
    assert "get_economic_calendar" in CapabilityPackRegistry.get_tools("macro_and_calendar")
    assert CapabilityPackRegistry.get_tools("nonexistent_pack") == ()
    assert CapabilityPackRegistry.resolve_canonical_tool_name("tool_search") == "search_tools"
    assert CapabilityPackRegistry.resolve_canonical_tool_name("manage_todo") == "todo_write"
    assert "system_self_awareness" in CapabilityPackRegistry.find_packs_for_tool("run_system_doctor_check")
    assert unified_tool_registry.resolve_name("todo_write") == "todo_write"
    assert unified_tool_registry.resolve_name("invoke_deferred_tool") == "invoke_deferred_tool"


def test_stage1_stage2_question_builders_and_envelope() -> None:
    q1 = build_stage1_pack_questions()
    assert "intent" in q1 and "model_tier" in q1 and "execution_mode" in q1
    assert "pack_macro_and_calendar" in q1 and "pack_system_self_awareness" in q1
    assert "ui_config_control" in q1["intent"].criteria

    envelope = build_routing_context_envelope(
        "Ubah Risk per Trade menjadi 2% lalu cek status sistem. " + ("x" * 5000),
        recent_history=[
            {"role": "user", "content": "turn 1"},
            {"role": "assistant", "content": "reply 1"},
            {"role": "user", "content": "turn 2"},
            {"role": "assistant", "content": ""},
        ],
        domain_hint="general",
        interface="web",
        active_symbol="XAUUSD",
        has_image=True,
        prior_tools=["get_system_health"],
        max_chars=4000,
    )
    assert len(envelope) <= 4000
    assert "interface=web" in envelope
    assert "has_image_attachment=true" in envelope
    assert "prior_tools=get_system_health" in envelope
    assert "turn 2" in envelope and "turn 1" not in envelope

    envelope_empty_hist = build_routing_context_envelope(
        "Cek status",
        recent_history=[{"role": "user", "content": ""}],
        domain_hint=None,
        interface=None,
        active_symbol=None,
        has_image=False,
        prior_tools=None,
        max_chars=4000,
    )
    assert "[RECENT_TURNS]" not in envelope_empty_hist and "[UI/STATE]" not in envelope_empty_hist

    q2 = build_stage2_tool_rerank_questions(
        "Cek kalender",
        [
            "bad-non-dict",
            {"name": ""},
            {"name": "get_economic_calendar", "description": "Economic calendar events"},
            {"function": {"name": "get_dxy", "description": "Dollar index"}},
        ],
    )
    assert list(q2.keys()) == ["tool_2__get_economic_calendar", "tool_3__get_dxy"]


def test_pack_probability_extraction_and_domain_inference() -> None:
    probs = extract_pack_probabilities(
        {
            "pack_macro_and_calendar": {"true": 0.91},
            "pack_system_self_awareness": "YES",
            "pack_news_intel": {"true": 0.85},
            "cap_fundamental_brief": {"true": 0.65},  # lower than existing pack_macro_and_calendar (0.91) -> skips bump
            "cap_sentiment_volatility": {"true": "invalid"},
            "cap_mt5_toolkit": True,
            "_probabilities": {
                "pack_macro_and_calendar": {"true": 0.93},
                "cap_sentiment_volatility": {"true": "bad"},
                "cap_raw_sql_admin": {"true": 0.80},
            },
        }
    )
    assert probs["macro_and_calendar"] == pytest.approx(0.93)
    assert probs["news_intel"] == pytest.approx(0.85)
    assert probs["system_self_awareness"] == pytest.approx(0.75)
    assert probs["mt5_toolkit"] == pytest.approx(0.75)
    assert probs["raw_database_sql"] == pytest.approx(0.80)

    assert infer_effective_domain(intent="coding_workspace", pack_scores={}) == "coding"
    assert infer_effective_domain(intent="ui_config_control", pack_scores={"ui_control_and_config": 0.9}) == "general"
    assert infer_effective_domain(intent="unknown", pack_scores={"web_research": 0.85}) == "research"
    assert infer_effective_domain(intent="unknown", pack_scores={}, explicit_domain="devops") == "devops"
    assert infer_effective_domain(intent="unknown", pack_scores={}) == "trading"

    r_tiny = ChatToolRouter([{"name": "a", "description": "alpha"}, {"name": "b", "description": "beta"}])
    # _infer with nonexistent pack fallback & unknown pack_id
    assert infer_effective_domain(intent="unknown", pack_scores={"ghost_pack": 0.9}) == "trading"
    assert r_tiny._get_tools_by_names(["a"]) == [{"name": "a", "description": "alpha"}]


@pytest.mark.asyncio
async def test_stage2_rerank_fast_skip_failover_and_hybrid_fallback() -> None:
    cands = [
        {"name": "t1", "description": "calendar macro"},
        {"name": "t2", "description": "chart quote"},
        {"name": "t3", "description": "position risk"},
    ]
    # Fast-skip when candidate count <= target_cap
    fast = await invoke_stage2_rerank("calendar", cands, decision_clients=[], target_cap=4)
    assert [t["name"] for t in fast] == ["t1", "t2", "t3"]

    # Primary client returns empty/non-dict -> secondary Decision client fails -> third succeeds
    bad_no_fn = SimpleNamespace()
    empty_client = SimpleNamespace(classify_json=lambda **_kw: None)
    broken_client = SimpleNamespace(classify_json=AsyncMock(side_effect=RuntimeError("boom")))
    sync_fallback = SimpleNamespace(
        classify_json=lambda **_kw: {"_probabilities": {"tool_2__t3": {"true": 0.95}, "tool_0__t1": {"true": 0.70}}}
    )
    reranked = await invoke_stage2_rerank(
        "position risk",
        cands,
        decision_clients=[bad_no_fn, empty_client, broken_client, sync_fallback],
        target_cap=2,
    )
    assert [t["name"] for t in reranked] == ["t3", "t1"]

    # Empty question dicts (dicts with empty name) -> skips Decision calls and truncates cleanly
    nameless_cands = [{"name": ""}, {"name": ""}, {"name": ""}]
    assert len(await invoke_stage2_rerank("q", nameless_cands, decision_clients=[], target_cap=2)) == 2

    # Hybrid fallback when all Decision clients unavailable
    r = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)
    few = [{"name": "get_market_quote", "description": "live market quote"}]
    assert rank_candidates_hybrid_fallback(r, "quote", few, target_cap=3) == few
    hybrid_cands = [
        {"name": "get_swap_rates", "description": "overnight swap rate"},
        {"name": "get_economic_calendar", "description": "nfp economic calendar fmoc"},
        {"name": "get_market_quote", "description": "live quote price"},
    ]
    ranked = await invoke_stage2_rerank(
        "economic calendar nfp",
        hybrid_cands,
        decision_clients=[broken_client],
        target_cap=2,
        fallback_scorer=lambda q, cs, cap: rank_candidates_hybrid_fallback(r, q, cs, cap),
    )
    assert len(ranked) == 2 and ranked[0]["name"] == "get_economic_calendar"
    # Direct truncate fallback when fallback_scorer is None
    trunc = await invoke_stage2_rerank("q", hybrid_cands, decision_clients=[], target_cap=2)
    assert [t["name"] for t in trunc] == ["get_swap_rates", "get_economic_calendar"]


def test_cross_domain_decision_fusion_not_hijacked_by_vertical_keywords() -> None:
    r = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)

    # 1. Compound coding + Elliott Wave skill + backtest query must honor Decision pack signals even in domain='coding'
    q_skill = "Lakukan riset komprehensif Elliott Wave lalu buat skill dan backtest XAUUSD"
    signals_skill = {
        "intent": "skill_lifecycle",
        "_probabilities": {
            "pack_skill_lifecycle": {"true": 0.94},
            "pack_web_research": {"true": 0.90},
            "pack_strategy_lab": {"true": 0.85},
        },
    }
    routed_skill = r.route_tools_for_query(q_skill, domain="coding", is_admin=True, intent_signals=signals_skill)
    skill_names = {t["name"] for t in routed_skill}
    assert {"create_skill", "web_search"} & skill_names

    # 2. UI / Config / Risk rule / Self-awareness queries preserve pack tools & domain
    q_ui = "Ganti tema aplikasi menjadi dark dan ubah risk per trade menjadi 2%"
    routed_ui = r.route_tools_for_query(
        q_ui,
        domain="general",
        is_admin=True,
        intent_signals={
            "intent": "ui_config_control",
            "_probabilities": {"pack_ui_control_and_config": {"true": 0.95}},
        },
    )
    assert "update_config_parameter" in {t["name"] for t in routed_ui}

    # 3. Mission anchor verbs & stop/alert/quarantine/pre-news/strategy_lab/system_ops real anchors
    for q_text, exp_tool in (
        ("resume misi riset", "resume_mission"),
        ("cancel misi aktif", "cancel_mission"),
        ("extend budget misi", "extend_mission_budget"),
        ("steer misi fokus gold", "steer_mission"),
        ("pasang buy stop EURUSD", "propose_action"),
        ("review drawing indikator di chart XAUUSD", "chart_vision_analyze"),
        ("lihat indikator strategi di lab", "list_strategy_indicators"),
        ("daftar strategi", "list_custom_strategies"),
        ("daftar perintah menu telegram slash command", "list_operator_commands"),
        ("lihat daily desk report terakhir", "get_recent_system_messages"),
    ):
        fused = chat_intent_fusion.fuse_intent_and_semantic_tools(
            r, q_text, intent_signals={"intent": "opportunity_analysis"}
        )
        assert fused is not None
        assert exp_tool in {t["name"] for t in fused}

    # Greeting in non-trading domain with intent_signals skips fusion gracefully
    greet_coding = r.route_tools_for_query(
        "halo pagi",
        domain="coding",
        is_admin=True,
        intent_signals={"intent": "coding_workspace", "_probabilities": {"pack_coding_workspace": {"true": 0.9}}},
    )
    assert any(t["name"] == "read_file" for t in greet_coding)

    # restricted_dev with and without read_file, prior_tools (empty vs matching), and empty router
    r_no_fs = ChatToolRouter([{"name": "get_system_health", "description": "health check"}])
    assert any(
        t["name"] == "get_system_health"
        for t in r_no_fs.route_tools_for_query("jelaskan cara kerja AGENTS.md", domain="coding", is_admin=False)
    )
    rest_tools = r.route_tools_for_query("jelaskan cara kerja AGENTS.md dan RiskGate", domain="coding", is_admin=False)
    assert any(t["name"] == "read_file" for t in rest_tools)
    cont_tools = r.route_tools_for_query(
        "tampilkan detailnya lengkap sekarang",
        prior_tools=["get_cot_report"],
    )
    assert any(t["name"] == "get_cot_report" for t in cont_tools)
    assert r_no_fs.route_tools_for_query("tampilkan detailnya lengkap sekarang", prior_tools=["nonexistent_prior_x"])
    r_empty = ChatToolRouter([])
    assert r_empty.route_tools_for_query("jelaskan fungsi", prior_tools=["read_file"]) == []


@pytest.mark.asyncio
async def test_coordinator_invokes_decision_signals_cross_domain_and_failover() -> None:
    agent = ChatAgent.__new__(ChatAgent)
    agent.user_id = "owner_1"
    agent.interface = "web"
    agent._active_turn_session_key = "sess_p1"
    agent._last_turn_context = {
        "sess_p1": {
            "prior_tools": ["get_system_health"],
            "recent_history": [{"role": "user", "content": "cek sebelumnya"}],
        }
    }
    agent._last_intent_decision = None

    broken_intent = SimpleNamespace(classify_json=MagicMock(return_value="not_a_dict"))
    backup_intent = SimpleNamespace(
        classify_json=AsyncMock(return_value={"intent": "macro_outlook", "pack_macro_and_calendar": {"true": 0.92}})
    )
    agent._client_intent = broken_intent
    agent._client_intent_fallbacks = [backup_intent]
    agent._client_lite = None

    res = await agent._invoke_decision_intent_classifier(
        "Cek NFP",
        domain_hint="general",
        has_image=True,
        replied_text="pesan sebelumnya",
    )
    assert res == {"intent": "macro_outlook", "pack_macro_and_calendar": {"true": 0.92}}
    # Verify 4k context envelope and Stage-1 pack questions were passed
    call_kwargs = backup_intent.classify_json.call_args.kwargs
    assert "context_envelope" in call_kwargs["state"]
    assert "pack_macro_and_calendar" in call_kwargs["decision_questions"]

    # Fallback directly to _client_lite when _client_intent is None (with empty context & no callable)
    agent._client_intent = None
    agent._client_lite = SimpleNamespace(classify_json=MagicMock(return_value={"intent": "general_chat"}))
    agent._last_turn_context = {"sess_p1": {}}
    res_lite = await agent._invoke_decision_intent_classifier("cek status")
    assert res_lite == {"intent": "general_chat"}
    agent._client_lite = SimpleNamespace()  # no classify_json -> None
    agent._last_turn_context = None
    assert await agent._invoke_decision_intent_classifier("cek lagi") is None


@pytest.mark.asyncio
async def test_kv_cache_tool_prefix_invariance_and_invoke_deferred_tool(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    caching_client = SimpleNamespace(model_name="gemini-4-argon", provider_name="gemini")
    uncached_client = SimpleNamespace(model_name="ollama:qwen3:8b", provider_name="ollama")

    assert DynamicToolLoader.is_kv_cache_tool_freeze_enabled(None) is False
    assert DynamicToolLoader.is_kv_cache_tool_freeze_enabled(SimpleNamespace()) is False
    assert (
        DynamicToolLoader.is_kv_cache_tool_freeze_enabled(
            caching_client,
            active_tool_name_set={"search_tools", "invoke_deferred_tool"},
        )
        is True
    )
    assert (
        DynamicToolLoader.is_kv_cache_tool_freeze_enabled(
            caching_client,
            active_tool_name_set={"search_tools"},
        )
        is False
    )
    assert (
        DynamicToolLoader.is_kv_cache_tool_freeze_enabled(
            caching_client,
            {"llm": {"freeze_cached_tool_array": True}},
            active_tool_name_set={"search_tools"},
        )
        is True
    )
    assert DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching([], caching_client) == []
    assert DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
        [{"name": "get_market_quote"}], caching_client
    ) == [{"name": "get_market_quote"}]
    equipped = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
        [{"name": "search_tools", "description": "search"}], caching_client
    )
    assert any(t.get("name") == "invoke_deferred_tool" for t in equipped)
    assert len(DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(equipped, caching_client)) == len(equipped)
    with monkeypatch.context() as mp_reg:
        mp_reg.setattr(unified_tool_registry, "get_tool", lambda _n: None)
        assert DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
            [{"name": "search_tools"}], caching_client
        ) == [{"name": "search_tools"}]
    assert (
        DynamicToolLoader.is_kv_cache_tool_freeze_enabled(caching_client, {"llm": {"freeze_cached_tool_array": False}})
        is False
    )
    assert DynamicToolLoader.is_kv_cache_tool_freeze_enabled(uncached_client) is False

    tools = [
        {"name": "search_tools", "description": "Discover tools"},
        {"name": "get_market_quote", "description": "Get live quote"},
        {"name": "invoke_deferred_tool", "description": "Execute deferred tool"},
    ]
    before_hash = _sha256_tools(tools)

    # 1. stub_exploration_tools leaves tool schemas byte-identical under caching
    after_stub = ContextBudgetManager.stub_exploration_tools(
        tools, {"get_market_quote"}, client=caching_client, settings={}
    )
    assert _sha256_tools(after_stub) == before_hash

    # 2. handle_dynamic_tool_load and _auto_promote_spilled_reader keep active_tools 100% frozen
    surface_events: list[dict] = []
    harness = SimpleNamespace(
        llm_client=caching_client,
        settings={},
        guard_context={},
        _filter_loaded_tools_for_role=lambda _c, schemas: schemas,
        _schema_tool_name=DynamicToolLoader.schema_tool_name,
        _promote_dynamic_tools_with_lru=MagicMock(),
    )
    active_tools = list(tools)
    active_set = {"search_tools", "get_market_quote", "invoke_deferred_tool"}
    dyn_schemas: dict[str, dict] = {}
    lru: deque[str] = deque()
    outcome = SimpleNamespace(
        content=json.dumps(
            {
                "category": "MACRO",
                "schemas": [{"name": "get_cot_report", "description": "COT report"}],
            }
        )
    )
    raw_res = ToolOutcomeProcessor.handle_dynamic_tool_load(
        harness,
        outcome,
        SimpleNamespace(append_event=lambda **_kw: None),
        active_tools,
        active_set,
        dyn_schemas,
        lru,
        deferred_schema_events=surface_events,
    )
    assert raw_res is not None
    assert _sha256_tools(active_tools) == before_hash
    assert "get_cot_report" in dyn_schemas and "get_cot_report" not in active_set
    assert 'dispatch_via="invoke_deferred_tool"' in surface_events[-1]["content"]
    harness._promote_dynamic_tools_with_lru.assert_not_called()

    ToolOutcomeProcessor._auto_promote_spilled_reader(
        harness=harness,
        active_surface=SimpleNamespace(append_event=lambda **_kw: None),
        active_tools=active_tools,
        active_tool_name_set=active_set,
        dynamic_tool_schemas=dyn_schemas,
        dynamic_promoted_lru=lru,
        deferred_schema_events=surface_events,
    )
    assert _sha256_tools(active_tools) == before_hash
    assert "retrieve_spilled_context" in dyn_schemas

    # Re-trigger with retrieve_spilled_context already active under freeze -> no redundant schema event
    prev_evt_len = len(surface_events)
    ToolOutcomeProcessor._auto_promote_spilled_reader(
        harness=harness,
        active_surface=SimpleNamespace(append_event=lambda **_kw: None),
        active_tools=active_tools,
        active_tool_name_set=active_set | {"retrieve_spilled_context"},
        dynamic_tool_schemas=dyn_schemas,
        dynamic_promoted_lru=lru,
        deferred_schema_events=surface_events,
    )
    assert len(surface_events) == prev_evt_len

    # Non-caching auto-promotion path appends cleanly when active_surface is updated directly
    uncached_harness = SimpleNamespace(
        llm_client=uncached_client,
        settings={},
        guard_context={},
        _filter_loaded_tools_for_role=lambda _c, schemas: schemas,
        _schema_tool_name=DynamicToolLoader.schema_tool_name,
        _promote_dynamic_tools_with_lru=lambda at, ans, cands, lq: DynamicToolLoader.promote_dynamic_tools_with_lru(
            uncached_client, {}, at, ans, cands, lq
        ),
    )
    uncached_events: list[dict] = []
    ToolOutcomeProcessor._auto_promote_spilled_reader(
        harness=uncached_harness,
        active_surface=SimpleNamespace(append_event=lambda **kw: uncached_events.append(kw)),
        active_tools=list(tools),
        active_tool_name_set=set(active_set),
        dynamic_tool_schemas={},
        dynamic_promoted_lru=deque(),
        deferred_schema_events=None,
    )
    assert uncached_events and "retrieve_spilled_context" in uncached_events[-1]["message"]["content"]

    # 3. invoke_deferred_tool contract + safety guards + ToolExecutor dispatch
    empty_res = await execute_deferred_tool_call("", {})
    assert empty_res["error_type"] == "InvalidDeferredTarget"

    rec_res = await execute_deferred_tool_call("invoke_deferred_tool", {})
    assert rec_res["error_type"] == "RecursiveDeferredDispatch"

    rbac_res = await execute_deferred_tool_call(
        "query_database_sql", {"query": "SELECT 1"}, context=SimpleNamespace(is_admin=False)
    )
    assert rbac_res["status"] == "blocked_by_rbac"
    non_admin_safe = await execute_deferred_tool_call(
        "search_tools", {"query": "quote", "limit": 1}, context=SimpleNamespace(is_admin=False)
    )
    assert non_admin_safe["status"] == "success"

    cron_res = await execute_deferred_tool_call(
        "terminal", {"command": "echo hi"}, context=SimpleNamespace(is_admin=True, autonomous_cron=True)
    )
    assert cron_res["status"] == "blocked_by_cron_policy"
    cron_safe = await execute_deferred_tool_call(
        "search_tools", {"query": "quote", "limit": 1}, context=SimpleNamespace(is_admin=True, autonomous_cron=True)
    )
    assert cron_safe["status"] == "success"

    hitl_res = await execute_deferred_tool_call(
        "propose_action", {"symbol": "XAUUSD"}, context=SimpleNamespace(is_admin=True)
    )
    assert hitl_res["status"] == "blocked_hitl_required"

    missing_res = await execute_deferred_tool_call(
        "definitely_nonexistent_tool_xyz", {}, context=SimpleNamespace(is_admin=True)
    )
    assert missing_res["error_type"] == "ToolNotFound"

    fake_exec = SimpleNamespace(
        is_admin=True,
        session=None,
        _normalize_tool_name=lambda n: n,
        execute=AsyncMock(return_value={"status": "ok", "quote": 2850.0}),
    )
    ok_exec = await execute_deferred_tool_call("get_market_quote", {"symbol": "XAUUSD"}, executor=fake_exec)
    assert ok_exec["quote"] == 2850.0

    # Standalone handler + _executor_dispatch branch
    raw_handler = await handle_invoke_deferred_tool(
        InvokeDeferredToolInput(tool_name="search_tools", arguments={"query": "macro", "limit": 2}),
        context=SimpleNamespace(is_admin=True),
    )
    assert isinstance(json.loads(raw_handler), dict)

    disp_exec = MagicMock()
    disp_exec._normalize_tool_name = lambda n: n
    disp_exec.is_admin = True
    disp_exec.session = None
    disp_exec.execute = AsyncMock(return_value="plain_string_result")
    disp_out = await execute_tool_dispatch(
        disp_exec, "invoke_deferred_tool", {"tool_name": "get_market_quote", "arguments": {"symbol": "EURUSD"}}
    )
    assert disp_out == {"status": "success", "result": "plain_string_result"}


def test_cross_domain_truncation_guardrail_and_gemini4_prompt_tiers() -> None:
    msgs = [
        {"role": "user", "content": "Riset Elliott Wave dan buat indikator XAUUSD"},
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "content": json.dumps(
                        {
                            "url": "https://example.com/elliott",
                            "source": "https://example.com/elliott",
                            "script_name": "ew_exhaustion.py",
                            "profit_factor": 2.15,
                            "drawings": "Trendline + Fib 0.618",
                            "mission_id": "mission_42",
                            "goal": "Achieve >80% exhaustion accuracy",
                            "negative_constraints": ["Never risk > 2%"],
                            "atr_14": 18.5,
                        }
                    ),
                },
                {
                    "type": "tool_result",
                    "content": json.dumps({"url": "https://example.com/elliott"}),  # duplicate item branch
                },
            ],
        },
        {"role": "assistant", "content": "Draft v1 tested"},
    ]
    guarded = ContextBudgetManager.apply_truncation_guardrail(msgs)
    summary_text = guarded[1]["content"]
    for expected_section in (
        "research_sources",
        "indicator_code_version",
        "oos_metrics",
        "user_chart_drawings",
        "active_mission_id",
        "pending_goals",
        "constraints",
        "ATR_14=18.5",
    ):
        assert expected_section in summary_text

    # Gemini 4 + GPT-6 Luna + llm.model_catalog support
    assert resolve_prompt_capacity_tier("gemini-4-argon", "gemini") == PromptCapacityTier.FULL
    assert resolve_prompt_capacity_tier("gemini-4-carbon", "gemini") == PromptCapacityTier.FULL
    assert resolve_prompt_capacity_tier("gemini-4-neon", "gemini") == PromptCapacityTier.FULL
    assert resolve_prompt_capacity_tier("openrouter/openai/gpt-6-luna", "openrouter") == PromptCapacityTier.FULL
    assert resolve_prompt_capacity_tier("gemini-4-hydrogen", "gemini") == PromptCapacityTier.STANDARD

    free_catalog_settings = {
        "llm": {
            "models": "non-dict-models",
            "model_catalog": {
                "custom-free-tag": {"cost_tier": "free", "context_window": 128000},
                "custom-small-ctx": {"context_window": 16384},
            },
        }
    }
    assert resolve_prompt_capacity_tier("custom-free-tag", settings=free_catalog_settings) == PromptCapacityTier.COMPACT
    assert (
        resolve_prompt_capacity_tier("custom-small-ctx", settings=free_catalog_settings) == PromptCapacityTier.COMPACT
    )
    assert (
        resolve_prompt_capacity_tier("gemini-4-hydrogen", settings=free_catalog_settings) == PromptCapacityTier.STANDARD
    )
    assert resolve_adaptive_compact_tool_budget("custom-free-tag", settings=free_catalog_settings) == 8
    assert resolve_adaptive_compact_tool_budget("custom-small-ctx", settings=free_catalog_settings) == 8
