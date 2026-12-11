"""Unit & regression tests for Milestone 3: get_comprehensive_asset_brief, TradeStopGate V7, and 11 routing fixes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from monika.application.agent import chat_tool_policy
from monika.application.agent.chat._interactive_prompt_blocks import (
    build_interactive_chat_role_directive,
    is_interactive_chat_role,
)
from monika.application.agent.chat.coordinator import ChatAgent
from monika.application.agent.chat.prompt_builder import PromptBuilderComponent
from monika.application.agent.chat_intent_fusion import fuse_intent_and_semantic_tools
from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness.context_budget_manager import ContextBudgetManager
from monika.application.agent.harness.trade_stop_gates import TradeStopGate
from monika.application.agent.harness.verification_evidence_ledger import VerificationEvidenceLedger
from monika.application.agent.routing.capability_packs import CapabilityPackRegistry
from monika.application.agent.routing.decision_tool_router import (
    build_stage2_tool_rerank_questions,
    invoke_chat_decision_intent_classifier,
    invoke_stage2_rerank,
)
from monika.application.analysis.tools.handlers import comprehensive_asset_brief as brief_mod
from monika.application.analysis.tools.handlers.comprehensive_asset_brief import (
    ComprehensiveAssetBriefHandler,
    _compact_zone,
    _maybe_await,
    handle_get_comprehensive_asset_brief,
)
from monika.infrastructure.llm._prompt_tiers_tables import _ROLE_DOMAIN_PRIORITY_TOOLS


def _make_bars(n: int = 30, base: float = 2650.0, step: float = 1.5) -> list[dict[str, Any]]:
    now = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)
    bars: list[dict[str, Any]] = []
    for i in range(n):
        c = base + i * step
        bars.append(
            {
                "timestamp": (now + timedelta(hours=i * 4)).isoformat(),
                "open": c - 0.8,
                "high": c + 2.5,
                "low": c - 2.0,
                "close": c,
                "volume": 1200 + i * 10,
            }
        )
    return bars


@pytest.mark.asyncio
async def test_comprehensive_asset_brief_empty_and_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    err = await handle_get_comprehensive_asset_brief({"symbol": "   "})
    assert err["status"] == "error"

    res_await = await _maybe_await(42)
    assert res_await == 42

    class _NullRtPort:
        def get_broker_client(self) -> Any:
            return None

    monkeypatch.setattr(brief_mod, "resolve_port", lambda name, _cls: _NullRtPort())
    offline = await handle_get_comprehensive_asset_brief({"symbol": "xauusd"}, session=None)
    assert offline["status"] == "partial_offline"
    assert offline["symbol"] == "XAUUSD"
    assert offline["v7_brackets"]["valid"] is False
    assert offline["open_positions_on_symbol"] == 0


@pytest.mark.asyncio
async def test_comprehensive_asset_brief_online_full_pipeline_and_fallbacks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    naive_now = datetime(2026, 12, 5, 12, 0, 0)
    monkeypatch.setattr(brief_mod.clock, "now", lambda: naive_now)

    class _FakeBroker:
        async def get_symbol_info(self, sym: str) -> dict[str, Any]:
            assert sym == "XAUUSD"
            return {"bid": 2700.0, "ask": 2700.3, "spread": 30, "stops_level": 20}

    class _FakeRtPort:
        def get_broker_client(self) -> Any:
            return _FakeBroker()

    class _FakeMktStore:
        async def list_ohlcv_bars(
            self, *, symbol: str, timeframe: str, ascending: bool, limit: int, tx: Any
        ) -> list[Any]:
            assert symbol == "XAUUSD"
            assert ascending is False
            rows = _make_bars(28, base=2650.0, step=1.8)
            if timeframe == "H1":
                # Mix ORM-style attribute rows, invalid None-close sentinel, and descending DB order
                return [SimpleNamespace(**bar) for bar in reversed(rows)] + [
                    SimpleNamespace(timestamp=None, close=None)
                ]
            return rows

        async def list_sr_zones(self, *, symbol: str, timeframe: str, limit: int, tx: Any) -> list[Any]:
            return [
                {"zone_type": "RESISTANCE", "price": 2735.0},
                SimpleNamespace(zone_type="SUPPORT", level=2660.0, timeframe=timeframe),
                SimpleNamespace(price_high=2658.0, price_low=2650.0, timeframe=timeframe),
            ]

        async def list_order_blocks(self, *, symbol: str, timeframe: str, limit: int, tx: Any) -> list[Any]:
            return [SimpleNamespace(direction="BULLISH", zone_high=2692.0, zone_low=2685.0)]

        async def list_fvg_zones(self, *, symbol: str, timeframe: str, limit: int, tx: Any) -> list[Any]:
            return [
                {"direction": "BEARISH", "high": 2740.0, "low": 2736.0},
                SimpleNamespace(direction="BULLISH", gap_high=2696.0, gap_low=2691.0),
            ]

    class _FakeMacroPort:
        async def get_latest_dxy(self, *, limit: int, as_of: Any) -> list[dict[str, Any]]:
            return [{"record_date": f"2026-11-{i + 1:02d}", "close": 106.5 - i * 0.15} for i in range(25)]

        async def get_economic_calendar(self, **kwargs: Any) -> list[dict[str, Any]]:
            assert "start_time" in kwargs and "end_time" in kwargs
            return [{"event": "NFP", "impact": "HIGH"}]

        async def get_latest_fundamental_brief(self, *, as_of: Any) -> dict[str, Any]:
            return {"risk_sentiment": "RISK_OFF_CRISIS", "confidence": 0.85, "generated_at": "2026-12-05T10:00:00Z"}

        async def get_news_items_window(self, **kwargs: Any) -> list[dict[str, Any]]:
            return [{"headline": "Fed holds rates", "impact": "HIGH"}]

    class _FakeTradeIntel:
        async def list_open_positions(self, *, tx: Any, symbol: str) -> list[dict[str, Any]]:
            return [{"ticket": 1001, "symbol": symbol}]

    def _resolve(name: str, _cls: Any) -> Any:
        mapping = {
            "tool_market_runtime_port": _FakeRtPort(),
            "tool_market_store": _FakeMktStore(),
            "tool_trade_intel_store": _FakeTradeIntel(),
        }
        return mapping[name]

    monkeypatch.setattr(brief_mod, "resolve_port", _resolve)
    monkeypatch.setattr(brief_mod, "get_macro_data_port", lambda _sess: _FakeMacroPort())

    handler = ComprehensiveAssetBriefHandler()
    exec_obj = SimpleNamespace(session=object())
    out = await handler.execute({"symbol": "xauusd", "timeframe": "h4", "include_news": True}, executor=exec_obj)
    assert isinstance(out, dict)
    assert out["status"] == "success"
    assert out["current_price"] == 2700.0
    assert out["open_positions_on_symbol"] == 1
    assert out["v7_brackets"]["valid"] is True
    assert out["anti_falling_knife_guard"]["buy_clear"] is False
    assert "MACRO_CRISIS_VETO_ACTIVE" in out["anti_falling_knife_guard"]["reasons"]
    assert len(out["upcoming_high_impact_events"]) == 1
    assert len(out["recent_breaking_high_news"]) == 1
    assert "verdict" not in out["quantitative_checks"]
    assert "recommended_action" not in out["quantitative_checks"]
    assert _compact_zone({"a": 1, "b": None}) == {"a": 1}


@pytest.mark.asyncio
async def test_comprehensive_asset_brief_resilient_when_ports_fail_and_fallback_close_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _BrokenRt:
        def get_broker_client(self) -> Any:
            raise RuntimeError("mt5 down")

    class _StoreWithBarsThenBroken:
        def __init__(self, fail_all: bool) -> None:
            self.fail_all = fail_all

        async def list_ohlcv_bars(
            self, *, symbol: str, timeframe: str, ascending: bool, limit: int, tx: Any
        ) -> list[Any]:
            if self.fail_all:
                raise RuntimeError("db error")
            return _make_bars(24, base=150.0, step=0.4) if timeframe in ("H4", "D1") else []

        async def list_sr_zones(self, **kwargs: Any) -> list[Any]:
            return []

        async def list_order_blocks(self, **kwargs: Any) -> list[Any]:
            return []

        async def list_fvg_zones(self, **kwargs: Any) -> list[Any]:
            return []

    class _BrokenMacro:
        async def get_latest_dxy(self, **kwargs: Any) -> list[Any]:
            raise RuntimeError("macro fail")

    class _BrokenTrade:
        async def list_open_positions(self, **kwargs: Any) -> list[Any]:
            raise RuntimeError("pos fail")

    monkeypatch.setattr(
        brief_mod,
        "resolve_port",
        lambda name, _cls: {
            "tool_market_runtime_port": _BrokenRt(),
            "tool_market_store": _StoreWithBarsThenBroken(fail_all=False),
            "tool_trade_intel_store": _BrokenTrade(),
        }[name],
    )
    monkeypatch.setattr(brief_mod, "get_macro_data_port", lambda _s: _BrokenMacro())

    res = await handle_get_comprehensive_asset_brief({"symbol": "USDJPY", "include_news": False}, session=object())
    assert res["status"] == "success"
    assert res["current_price"] > 150.0
    assert res["v7_brackets"]["valid"] is True

    # Also exercise full store exception + broker without callable get_symbol_info + include_news=False with macro None
    class _EmptyBroker:
        get_symbol_info = None

    class _OkRt:
        def get_broker_client(self) -> Any:
            return _EmptyBroker()

    class _OkMacroNoNews:
        async def get_latest_dxy(self, **kwargs: Any) -> list[Any]:
            return []

        async def get_economic_calendar(self, **kwargs: Any) -> list[Any]:
            return []

        async def get_latest_fundamental_brief(self, **kwargs: Any) -> Any:
            return None

    monkeypatch.setattr(
        brief_mod,
        "resolve_port",
        lambda name, _cls: {
            "tool_market_runtime_port": _OkRt(),
            "tool_market_store": _StoreWithBarsThenBroken(fail_all=True),
            "tool_trade_intel_store": _BrokenTrade(),
        }[name],
    )
    monkeypatch.setattr(brief_mod, "get_macro_data_port", lambda _s: _OkMacroNoNews())

    # Also exercise edge branches: get_symbol_info -> None, non-positive bid, non-float close, macro_port -> None
    class _NoneInfoBroker:
        def get_symbol_info(self, _sym: str) -> Any:
            return None

    class _ZeroBidBroker:
        def get_symbol_info(self, _sym: str) -> dict[str, Any]:
            return {"bid": 0.0, "ask": 0.0, "spread": 0}

    class _BadCloseStore(_StoreWithBarsThenBroken):
        async def list_ohlcv_bars(
            self, *, symbol: str, timeframe: str, ascending: bool, limit: int, tx: Any
        ) -> list[Any]:
            return [{"close": None}] if timeframe == "M15" else []

    monkeypatch.setattr(
        brief_mod,
        "resolve_port",
        lambda name, _cls: {
            "tool_market_runtime_port": SimpleNamespace(get_broker_client=lambda: _NoneInfoBroker()),
            "tool_market_store": _BadCloseStore(fail_all=False),
            "tool_trade_intel_store": _BrokenTrade(),
        }[name],
    )
    monkeypatch.setattr(brief_mod, "get_macro_data_port", lambda _s: None)
    res_none_macro = await handle_get_comprehensive_asset_brief(
        {"symbol": "EURGBP", "include_news": False}, session=object()
    )
    assert res_none_macro["status"] == "partial_offline"

    monkeypatch.setattr(
        brief_mod,
        "resolve_port",
        lambda name, _cls: {
            "tool_market_runtime_port": SimpleNamespace(get_broker_client=lambda: _ZeroBidBroker()),
            "tool_market_store": _StoreWithBarsThenBroken(fail_all=True),
            "tool_trade_intel_store": _BrokenTrade(),
        }[name],
    )
    res_err = await handle_get_comprehensive_asset_brief({"symbol": "EURGBP", "include_news": False}, session=object())
    assert res_err["status"] == "partial_offline"


def test_trade_stop_gate_v7_what_if_indonesian_geometry_and_chat_grounding() -> None:
    ledger = VerificationEvidenceLedger()
    assert TradeStopGate.evaluate("", ledger, stage_name="chat").should_stop is True

    # 1. WAIT verdict must pass even in Indonesian
    v_wait = TradeStopGate.evaluate("KEPUTUSAN: TAHAN XAUUSD hingga struktur H4 clear.", ledger, stage_name="chat")
    assert v_wait.should_stop is True
    assert v_wait.detected_action == "WAIT"

    # 2. Counter-thesis What-If with opposite verb MUST NOT block a non-directional brief
    what_if_text = (
        "Struktur H4 netral dan harga konsolidasi di tengah range.\n"
        "# Skenario Alternatif\n"
        "Jika breakout valid ke atas 2720, baru pertimbangkan REKOMENDASI: BELI."
    )
    v_whatif = TradeStopGate.evaluate(what_if_text, ledger, stage_name="chat")
    assert v_whatif.should_stop is True
    assert v_whatif.detected_action is None

    # 3. Geometry guard catches inverted BUY SL >= Entry and SELL SL <= Entry
    v_bad_buy = TradeStopGate.evaluate(
        "REKOMENDASI: BELI XAUUSD\nEntry: 2700.0\nSL: 2710.0\nTP: 2730.0",
        ledger,
        stage_name="chat",
        stage_symbol="XAUUSD",
    )
    assert v_bad_buy.should_stop is False
    assert v_bad_buy.rejection_reason is not None and "Invalid BUY geometry" in v_bad_buy.rejection_reason

    v_bad_sell = TradeStopGate.evaluate(
        "REKOMENDASI: JUAL XAUUSD\nEntry: 2700.0\nSL: 2690.0\nTP: 2670.0",
        ledger,
        stage_name="chat",
        stage_symbol="XAUUSD",
    )
    assert v_bad_sell.should_stop is False
    assert v_bad_sell.rejection_reason is not None and "Invalid SELL geometry" in v_bad_sell.rejection_reason

    # 4. Valid BUY without verification evidence blocks BOTH chat and stage2
    valid_buy_txt = "REKOMENDASI: BELI XAUUSD\nEntry: 2700.0\nSL: 2685.0\nTP: 2735.0"
    assert TradeStopGate.evaluate(valid_buy_txt, ledger, stage_name="chat", stage_symbol="XAUUSD").should_stop is False

    # 5. Chat advisory grounding allows chat stop, while stage2 STILL blocks until Risk/Sizing runs!
    ledger.record_general_evidence(
        category="chat_advisory_grounding",
        target="XAUUSD",
        status="passed",
        details={"tool": "get_comprehensive_asset_brief"},
    )
    assert (
        TradeStopGate.evaluate(valid_buy_txt, ledger, stage_name="tier_medium", stage_symbol="XAUUSD").should_stop
        is True
    )
    assert (
        TradeStopGate.evaluate(valid_buy_txt, ledger, stage_name="stage2_analysis", stage_symbol="XAUUSD").should_stop
        is False
    )


def test_11_routing_fixes_static_and_structural_invariants(monkeypatch: pytest.MonkeyPatch) -> None:
    # Bug #1 & #3: Baseline trimmed to 3, brief tool head of technical_opportunity pack
    assert len(chat_tool_policy.ChatToolPolicy.DOMAIN_BASELINES["trading"]) == 3
    tech_pack = CapabilityPackRegistry.get_pack("technical_opportunity")
    assert tech_pack is not None
    assert tech_pack.tools[0] == "get_comprehensive_asset_brief"

    # Bug #10: No ghost tool 'inspect_workspace' anywhere in _prompt_tiers_tables
    all_profile_tools = {t for tools in _ROLE_DOMAIN_PRIORITY_TOOLS.values() for t in tools}
    assert "inspect_workspace" not in all_profile_tools

    # Bug #11: 7-block ID/EN institutional chat protocol instructs using get_comprehensive_asset_brief
    assert is_interactive_chat_role("chat_medium") is True
    directive = build_interactive_chat_role_directive(platform_info={"os_name": "Windows", "shell_name": "PowerShell"})
    assert "get_comprehensive_asset_brief" in directive
    assert "Struktur Multi-TF D1/H4/H1" in directive

    # Bug #9: Advisory vs execution trade routing
    all_defs = [
        {"name": n, "description": n, "parameters": {"type": "object", "properties": {}}}
        for n in [
            "get_comprehensive_asset_brief",
            "get_market_quote",
            "get_asset_analysis",
            "get_technical_indicators",
            "get_smc_zones",
            "get_economic_calendar",
            "get_dxy",
            "get_fundamental_brief",
            "calculate_position_size",
            "get_open_positions",
            "get_risk_state",
            "propose_action",
            "get_account_info",
            "search_tools",
            "describe_tool",
        ]
    ]
    router = ChatToolRouter(all_defs)
    advisory_tools = router.route_tools_for_query("Bagaimana kondisi XAUUSD saat ini, lebih baik buy atau sell?")
    assert advisory_tools[0]["name"] == "get_comprehensive_asset_brief"

    exec_tools = router.route_tools_for_query("Execute buy XAUUSD 0.1 lot SL 2680 TP 2730 sekarang")
    exec_names = [t["name"] for t in exec_tools]
    assert exec_names[0] == "propose_action"
    assert "get_account_info" in exec_names

    # Bug #3: High top_pack_prob >= 0.65 suppresses unrelated TF-IDF injection in fuse_intent_and_semantic_tools
    mock_sem = MagicMock(return_value=["get_account_info"])
    monkeypatch.setattr(router, "_semantic_vector_search", mock_sem)
    fused = fuse_intent_and_semantic_tools(
        router,
        "Bagaimana kondisi XAUUSD saat ini?",
        intent_signals={
            "intent": "opportunity_analysis",
            "_probabilities": {"pack_technical_opportunity": {"true": 0.92}},
        },
        max_tools=12,
    )
    assert fused is not None
    assert mock_sem.call_count == 0


@pytest.mark.asyncio
async def test_decision_router_nonce_stage2_rerank_and_cache_key_isolation(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_nonces: list[str] = []

    class _FakeDecisionClient:
        async def classify_json(
            self, *, prompt: str, state: dict[str, Any], decision_questions: Any, timeout: float
        ) -> dict[str, Any]:
            _ = (prompt, decision_questions, timeout)
            seen_nonces.append(str(state.get("request_nonce") or ""))
            return {
                "intent": "opportunity_analysis",
                "_probabilities": {"tool_0__get_market_quote": {"true": 0.1}, "tool_1__get_dxy": {"true": 0.9}},
                "tool_0__get_market_quote": False,
                "tool_1__get_dxy": True,
            }

    host = SimpleNamespace(
        _client_intent=_FakeDecisionClient(),
        _client_intent_fallbacks=(),
        _last_turn_context={},
        user_id="cli_user",
        interface="cli",
    )
    r1 = await invoke_chat_decision_intent_classifier(host, "Kondisi XAUUSD?", has_image=False)
    r2 = await invoke_chat_decision_intent_classifier(host, "Kondisi XAUUSD?", has_image=True)
    assert r1 is not None and r2 is not None
    assert len(seen_nonces) == 2 and len(set(seen_nonces)) == 2

    # Stage-2 rerank picks highest probability tool within target_cap
    cands = [
        {"name": "get_market_quote", "description": "quote"},
        {"name": "get_dxy", "description": "dxy"},
    ]
    q_cards = build_stage2_tool_rerank_questions("test query", cands)
    assert len(q_cards) == 2
    reranked = await invoke_stage2_rerank("test query", cands, decision_clients=[_FakeDecisionClient()], target_cap=1)
    assert [c["name"] for c in reranked] == ["get_dxy"]

    # Also test route_tools_for_query_async end-to-end with Decision rerank
    all_defs = [
        {"name": n, "description": n, "parameters": {"type": "object", "properties": {}}}
        for n in [
            "get_comprehensive_asset_brief",
            "get_market_quote",
            "get_asset_analysis",
            "get_technical_indicators",
            "get_smc_zones",
            "get_economic_calendar",
            "get_dxy",
            "get_fundamental_brief",
            "calculate_position_size",
            "get_open_positions",
            "get_risk_state",
            "propose_action",
            "search_tools",
            "describe_tool",
        ]
    ]
    async_router = ChatToolRouter(all_defs)
    routed_async = await async_router.route_tools_for_query_async(
        "Bagaimana kondisi XAUUSD saat ini, buy atau sell?",
        max_tools=4,
        decision_clients=[_FakeDecisionClient()],
    )
    assert len(routed_async) <= 4
    routed_fast = await async_router.route_tools_for_query_async("cek XAUUSD", max_tools=20, decision_clients=None)
    assert len(routed_fast) >= 1

    # Bug #5: PromptBuilderComponent _intent_signal_cache isolates keys by (msg, has_image, replied_hash, domain_hint)
    class _DummyPromptHost(PromptBuilderComponent):
        def __init__(self) -> None:
            self._client_intent = _FakeDecisionClient()
            self._client_intent_fallbacks = ()
            self._last_turn_context: dict[str, Any] = {}
            self.user_id = "cli_u"
            self.interface = "cli"

    ph = _DummyPromptHost()
    assert await ph._ensure_intent_signals("   ") is None
    res_no_img = await ph._ensure_intent_signals("cek chart ini", domain_hint="trading", has_image=False)
    res_no_img_cached = await ph._ensure_intent_signals("cek chart ini", domain_hint="trading", has_image=False)
    res_with_img = await ph._ensure_intent_signals("cek chart ini", domain_hint="trading", has_image=True)
    assert res_no_img is res_no_img_cached
    assert res_with_img is not res_no_img

    # Bug #8: ChatAgent._handle_internal calls _ensure_intent_signals before _resolve_tier_with_sticky
    import inspect

    src = inspect.getsource(ChatAgent._handle_internal)
    assert src.index("_ensure_intent_signals") < src.index("_resolve_tier_with_sticky")

    # Bug #7: ContextBudgetManager forwards priority_names to filter_tool_schemas_for_capacity
    captured_priority: list[Any] = []

    class _FakeRuntimeOps:
        def resolve_prompt_capacity_tier(self, **_kwargs: Any) -> str:
            return "compact"

        def compile_system_prompt_for_capacity(self, prompt: str, **_kwargs: Any) -> str:
            return prompt

        def filter_tool_schemas_for_capacity(
            self,
            tools: list[dict[str, Any]],
            *,
            priority_names: Any = None,
            **_kwargs: Any,
        ) -> list[dict[str, Any]]:
            captured_priority.append(priority_names)
            return tools[:1]

    import monika.application.bootstrap as bootstrap_mod

    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda _name, _cls: _FakeRuntimeOps())
    harness_stub = SimpleNamespace(
        settings={},
        _surface_node_0="",
        _active_surface=None,
        task_role="chat_medium",
        domain_profile="trading",
    )
    active = [
        {"name": "get_comprehensive_asset_brief", "description": "brief"},
        {"name": "web_search", "description": "search"},
    ]
    ContextBudgetManager.adapt_surface_and_tools_for_client(
        harness_stub,
        stage_name="chat_medium",
        target_client=SimpleNamespace(provider="google", model="gemini-2.5-flash"),
        active_tools=active,
    )
    assert captured_priority == [["get_comprehensive_asset_brief", "web_search"]]
    assert [t["name"] for t in active] == ["get_comprehensive_asset_brief"]


@pytest.mark.asyncio
async def test_tier_tool_selection_full_branches_and_brief_edges(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.agent.chat._tier_tool_selection import (
        select_tools_for_turn,
        select_tools_for_turn_async,
    )

    class _SyncOnlyRouter:
        def route_tools_for_query(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
            return [{"name": "get_market_quote", "q": query, "prior": kwargs.get("prior_tools")}]

    class _AsyncRouter(_SyncOnlyRouter):
        async def route_tools_for_query_async(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
            return [{"name": "get_dxy", "decs": len(kwargs.get("decision_clients") or ())}]

    def _safe_attr(c: Any, *attrs: str) -> str:
        return next((str(getattr(c, a)) for a in attrs if isinstance(getattr(c, a, None), str)), "")

    defaults = [{"name": "search_tools"}, {"name": "describe_tool"}]
    rt_filter = lambda tools, **_kw: list(tools)

    # 1. Sync router with prior_tools populated in _last_turn_context
    host_prior = SimpleNamespace(
        _safe_client_str=_safe_attr,
        _tool_router=_SyncOnlyRouter(),
        _last_intent_decision=("cek eurusd", {"intent": "portfolio_pnl"}),
        _last_turn_context={"sess1": {"prior_tools": ["get_open_positions"]}},
        _active_turn_session_key="sess1",
    )
    res_sync = select_tools_for_turn(
        host_prior, "cek eurusd", default_tools=defaults, runtime_filter=rt_filter, client=SimpleNamespace(model="gpt")
    )
    assert res_sync == [{"name": "get_market_quote", "q": "cek eurusd", "prior": ["get_open_positions"]}]

    # Also trigger sync fallback inside select_tools_for_turn_async when router lacks async method & _last_turn_context empty
    host_no_prior = SimpleNamespace(
        _safe_client_str=_safe_attr,
        _tool_router=_SyncOnlyRouter(),
        _last_turn_context={"sess1": {}},
        _active_turn_session_key="sess1",
    )
    res_fb = await select_tools_for_turn_async(host_no_prior, "cek", default_tools=defaults, runtime_filter=rt_filter)
    assert res_fb[0]["name"] == "get_market_quote"

    # 2. Async router with None _client_intent and fallback client list containing None + client
    host_async = SimpleNamespace(
        _safe_client_str=_safe_attr,
        _tool_router=_AsyncRouter(),
        _client_intent=None,
        _client_intent_fallbacks=[None, object()],
        _last_turn_context={},
    )
    res_async = await select_tools_for_turn_async(
        host_async, "kondisi xauusd", default_tools=defaults, runtime_filter=rt_filter
    )
    assert res_async == [{"name": "get_dxy", "decs": 1}]

    # 3. Remaining comprehensive_asset_brief branches: non-callable get_symbol_info, empty dxy, None brief, include_news=True
    class _EmptyBroker:
        get_symbol_info = None

    class _EmptyMacro:
        async def get_latest_dxy(self, **_kw: Any) -> list[Any]:
            return []

        async def get_economic_calendar(self, **_kw: Any) -> list[Any]:
            return []

        async def get_latest_fundamental_brief(self, **_kw: Any) -> Any:
            return None

        async def get_news_items_window(self, **_kw: Any) -> list[Any]:
            return []

    class _EmptyStore:
        async def list_ohlcv_bars(self, **_kw: Any) -> list[Any]:
            return []

        async def list_sr_zones(self, **_kw: Any) -> list[Any]:
            return []

        async def list_order_blocks(self, **_kw: Any) -> list[Any]:
            return []

        async def list_fvg_zones(self, **_kw: Any) -> list[Any]:
            return []

    host_no_ctx_map = SimpleNamespace(_safe_client_str=_safe_attr, _tool_router=_SyncOnlyRouter())
    assert select_tools_for_turn(host_no_ctx_map, "cek", default_tools=defaults, runtime_filter=rt_filter)

    monkeypatch.setattr(
        brief_mod,
        "resolve_port",
        lambda name, _cls: {
            "tool_market_runtime_port": SimpleNamespace(get_broker_client=lambda: _EmptyBroker()),
            "tool_market_store": _EmptyStore(),
            "tool_trade_intel_store": SimpleNamespace(list_open_positions=MagicMock(side_effect=RuntimeError("skip"))),
        }[name],
    )
    monkeypatch.setattr(brief_mod, "get_macro_data_port", lambda _s: _EmptyMacro())
    res_empty_all = await handle_get_comprehensive_asset_brief(
        {"symbol": "EURUSD", "include_news": True}, session=object()
    )
    assert res_empty_all["status"] == "partial_offline"
    res_no_news = await handle_get_comprehensive_asset_brief(
        {"symbol": "EURUSD", "include_news": False}, session=object()
    )
    assert res_no_news["status"] == "partial_offline"
