"""100% statement and branch coverage tests for graph root modules and state_pruner."""

from __future__ import annotations

import importlib
import json
import sys
from contextlib import asynccontextmanager, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

import monika.application.graph.reactive_graph as reactive_mod
import monika.application.graph.team_compiler as team_mod
import monika.application.graph.workflow as workflow_mod
from monika.application.graph.nodes.state_pruner import (
    _cap_archived_payloads,
    prune_after_debate,
    prune_after_fundamental,
    prune_before_execution,
)
from monika.application.graph.state import _item_key, merge_dicts, merge_lists
from monika.application.graph.team_compiler import (
    DeskConfig,
    DeskRole,
    TeamCompiler,
    _clean_json_str,
    _is_read_only_desk_tool,
    _resolve_desk_task_role,
    _ScopedDeskToolExecutor,
    get_client_for_task,
    resolve_desk_for_symbol,
)


class _BadIterList(list):
    def __iter__(self):
        raise RuntimeError("boom iter")


def _make_unhashable_custom() -> Any:
    class _Obj:
        def __eq__(self, other: object) -> bool:
            return False

    return _Obj()


class _FakeGraphRuntime:
    def __init__(self, *, fail_cp: bool = False, fail_usage: bool = False) -> None:
        self.fail_cp = fail_cp
        self.fail_usage = fail_usage
        self.usage_calls: List[Dict[str, Any]] = []
        self.proposals: List[Dict[str, Any]] = []
        self.infos: List[str] = []
        self.client: Any = None

    def record_context_usage(self, *, input_tokens: int, output_tokens: int, step: str) -> None:
        if self.fail_usage:
            raise RuntimeError("usage fail")
        self.usage_calls.append({"in": input_tokens, "out": output_tokens, "step": step})

    def create_checkpoint_saver(self, path: str) -> Any:
        if self.fail_cp:
            raise RuntimeError("sqlite cp fail")
        from langgraph.checkpoint.memory import MemorySaver

        return MemorySaver()

    def get_client_for_task(self, task_role: str, settings: Optional[Dict[str, Any]] = None) -> Any:
        return self.client

    def resolve_effective_role_params(self, **kwargs: Any) -> Any:
        return SimpleNamespace(effective_max_tokens=2048)

    def create_context_compaction_engine(self, **kwargs: Any) -> Any:
        return None

    def resolve_stale_timeout_floor(self, **kwargs: Any) -> float:
        return float(kwargs.get("default_timeout", 60.0))

    async def send_trade_proposal(self, msg: str, *, analysis_id: int) -> None:
        self.proposals.append({"msg": msg, "analysis_id": analysis_id})

    async def send_info(self, msg: str) -> None:
        self.infos.append(msg)


class _FakeGraphStore:
    def __init__(self, *, fail_brief: bool = False, fail_activity: bool = False) -> None:
        self.fail_brief = fail_brief
        self.fail_activity = fail_activity
        self.analyses: Dict[int, Any] = {}
        self.brief: Any = None
        self.cfg_override: Optional[str] = None
        self.activity_logs: List[Dict[str, Any]] = []
        self.committed = 0

    @asynccontextmanager
    async def open_tx(self):
        yield self

    async def commit_tx(self, *, tx: Any = None) -> None:
        self.committed += 1

    async def get_latest_fundamental_brief(self, as_of: Any = None, *, tx: Any = None) -> Any:
        if self.fail_brief:
            raise RuntimeError("brief err")
        return self.brief

    async def get_system_config_value(self, key: str, *, tx: Any = None) -> Optional[str]:
        if self.fail_brief:
            raise RuntimeError("cfg err")
        return self.cfg_override

    async def get_asset_analysis(self, analysis_id: int, *, tx: Any = None) -> Any:
        return self.analyses.get(int(analysis_id))

    async def record_activity_log(self, **kwargs: Any) -> None:
        if self.fail_activity:
            raise RuntimeError("activity fail")
        self.activity_logs.append(kwargs)


class _FakeToolClient:
    def __init__(self, text: Optional[str] = None, *, fail: bool = False) -> None:
        self.text = text
        self.fail = fail
        self.model_name = "gpt-test"
        self.provider_name = "openai"
        self.thinking_level = "  low  "

    async def generate_content(self, *args: Any, **kwargs: Any) -> str:
        if self.fail:
            raise RuntimeError("llm fail")
        return self.text or ""


# ---------------------------------------------------------------------------
# state.py & nodes/state_pruner.py
# ---------------------------------------------------------------------------


def test_state_merge_and_item_key_all_branches() -> None:
    # merge_dicts with tombstones and recursive nesting
    merged = merge_dicts(
        {"a": {"x": 1, "y": 2}, "keep": 10, "drop": 99},
        {"a": {"y": 3, "z": 4}, "drop": "_DELETED_", "new": "ok"},
    )
    assert merged == {"a": {"x": 1, "y": 3, "z": 4}, "keep": 10, "new": "ok"}
    assert merge_dicts(None, None) == {}

    # _item_key across hashable, dict, incomparable-key dict, sequence, failing sequence, unhashable obj
    assert _item_key("x") == (0, "x")
    assert _item_key({"b": 1, "a": [2, 3]})[0] == 1
    assert _item_key({1: "a", "b": "c"})[0] == 2
    assert _item_key([1, 2])[0] == 3
    assert _item_key(_BadIterList([1]))[0] == 2
    assert _item_key(_make_unhashable_custom())[0] == 2

    res = merge_lists([1, 1, {"k": 1}, [2]], [{"k": 1}, 3, [2], 4])
    assert res == [1, {"k": 1}, [2], 3, 4]
    assert merge_lists([], []) == []


def test_state_pruner_all_branches() -> None:
    big = {f"k{i}": i for i in range(55)}
    capped = _cap_archived_payloads(dict(big), max_entries=50)
    assert len(capped) == 50
    assert "k0" not in capped and "k54" in capped
    assert len(_cap_archived_payloads({"a": 1}, max_entries=50)) == 1

    fund_state: Any = {
        "summary": {"fundamental": {"raw_prompt": "secret", "raw_conversation": "_DELETED_", "keep": 1}},
        "archived_payloads": {f"old_{i}": i for i in range(50)},
    }
    fund_out = prune_after_fundamental(fund_state)
    assert fund_out["summary"]["fundamental"]["raw_prompt"] == "_DELETED_"
    assert len(fund_out["archived_payloads"]) == 50

    debate_out = prune_after_debate(
        {
            "debate_states": {
                "EURUSD": {"raw_bull_text": "long", "raw_bear_text": "_DELETED_", "verdict": "buy"},
                "BAD": "not_dict",
            },
            "asset_analyses": {
                "EURUSD": {"raw_candles": [1, 2], "chart_svg": "_DELETED_", "ok": True},
                "BAD": 123,
            },
            "risk_debate_states": {
                "EURUSD": {"raw_conservative_text": "safe", "raw_aggressive_text": "_DELETED_"},
                "BAD": None,
            },
            "archived_payloads": {},
        }
    )
    assert debate_out["debate_states"]["EURUSD"]["raw_bull_text"] == "_DELETED_"
    assert debate_out["asset_analyses"]["EURUSD"]["raw_candles"] == "_DELETED_"
    assert debate_out["risk_debate_states"]["EURUSD"]["raw_conservative_text"] == "_DELETED_"

    exec_out = prune_before_execution(
        {
            "actionable_trades": [
                {"symbol": "A", "full_history": "x", "decision": "buy"},
                ("EURUSD", {"decision": "buy", "raw_chart_base64": "img"}),
                ("GBPUSD",),
                "scalar_entry",
            ],
            "approved_trades": [
                {"symbol": "B", "context_messages": ["m"], "decision": "sell"},
                ("USDJPY", {"decision": "sell", "raw_mt5_ticks": [1]}),
                ("XAUUSD", "bad_plan"),
            ],
        }
    )
    assert "full_history" not in exec_out["actionable_trades"][0]
    assert "raw_chart_base64" not in exec_out["actionable_trades"][1][1]
    assert exec_out["actionable_trades"][2] == ("GBPUSD",)
    assert exec_out["actionable_trades"][3] == "scalar_entry"
    assert "context_messages" not in exec_out["approved_trades"][0]
    assert "raw_mt5_ticks" not in exec_out["approved_trades"][1][1]
    assert exec_out["approved_trades"][2] == ("XAUUSD", "bad_plan")


# ---------------------------------------------------------------------------
# workflow.py
# ---------------------------------------------------------------------------


def test_workflow_token_summary_skip_event_and_wrappers(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = _FakeGraphRuntime(fail_usage=True)
    monkeypatch.setattr(workflow_mod, "_graph_runtime", lambda: runtime) if False else None
    # Register cleanly on bootstrap via monkeypatching resolve_port (public API!)
    import monika.application.bootstrap as bootstrap_mod

    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda name, proto: runtime)

    # _extract_tokens_from_result
    assert workflow_mod._extract_tokens_from_result("other", "not_dict") == (0, 0)
    assert workflow_mod._extract_tokens_from_result("fundamental", {"input_tokens": 3, "output_tokens": 4}) == (3, 4)
    assert workflow_mod._extract_tokens_from_result(
        "fundamental_analysis", {"summary": {"fundamental": {"input_tokens": 5, "output_tokens": 6}}}
    ) == (5, 6)
    assert workflow_mod._extract_tokens_from_result(
        "per_asset_analysis",
        {"summary": {"per_asset": {"EURUSD": {"input_tokens": 2, "output_tokens": 3}, "BAD": "x"}}},
    ) == (2, 3)
    assert workflow_mod._extract_tokens_from_result("debate", {"summary": {"debate": {"input_tokens": 1}}}) == (1, 0)
    assert workflow_mod._extract_tokens_from_result("risk_gate", {"summary": {"risk_gate": {"output_tokens": 2}}}) == (
        0,
        2,
    )
    assert workflow_mod._extract_tokens_from_result("execution", {"summary": {"execution": {"input_tokens": 7}}}) == (
        7,
        0,
    )
    assert workflow_mod._extract_tokens_from_result("reflection", {"summary": {"reflection": {"input_tokens": 1}}}) == (
        1,
        0,
    )
    assert workflow_mod._extract_tokens_from_result("reflection", {"summary": {}}) == (0, 0)

    # _build_node_payload_summary
    assert workflow_mod._build_node_payload_summary("other", "x", {}) is None
    assert workflow_mod._build_node_payload_summary("data_gathering", {"upcoming_events": [1]}, {})["events_count"] == 1
    assert (
        workflow_mod._build_node_payload_summary(
            "fundamental_analysis", {"summary": {"fundamental": {"tool_calls": 2}}}, {}
        )["tool_calls"]
        == 2
    )
    assert (
        workflow_mod._build_node_payload_summary(
            "per_asset_analysis",
            {"asset_analyses": {"A": {"decision": "buy"}, "B": "ok"}, "actionable_trades": [("A", {})]},
            {},
        )["total_analyzed"]
        == 2
    )
    assert (
        workflow_mod._build_node_payload_summary(
            "debate", {"debate_states": {"A": {"decision": "buy", "final_decision": "buy"}}}, {"actionable_trades": []}
        )["actionable_count"]
        == 0
    )
    assert workflow_mod._build_node_payload_summary("debate_judge", {}, "bad_state")["actionable_count"] == 0
    assert (
        workflow_mod._build_node_payload_summary("reflection", {"summary": {"reflection": {"x": 1}}, "vix": 12.0}, {})[
            "vix"
        ]
        == 12.0
    )
    assert (
        workflow_mod._build_node_payload_summary("risk_gate", {"approved_trades": [("A", {})]}, {})["approved_count"]
        == 1
    )
    assert (
        workflow_mod._build_node_payload_summary("execution", {"summary": {"execution": {"count": 1}}}, {})["count"]
        == 1
    )
    assert workflow_mod._build_node_payload_summary("unknown_node", {}, {}) is None
    # Exception caught cleanly in _build_node_payload_summary
    assert workflow_mod._build_node_payload_summary("fundamental_analysis", {"summary": "not_dict"}, {}) is None

    # _is_node_skipped
    assert workflow_mod._is_node_skipped("bull_advocate", {}, {"actionable_trades": []}) is True
    assert workflow_mod._is_node_skipped("bull_advocate", {}, {"actionable_trades": [("A", {})]}) is False
    assert workflow_mod._is_node_skipped("execution", {}, {"approved_trades": [], "actionable_trades": []}) is True
    assert workflow_mod._is_node_skipped("execution", {}, {"approved_trades": [("A", {})]}) is False
    assert workflow_mod._is_node_skipped("other", {}, {}) is False

    # _record_cycle_event
    recorded: List[Dict[str, Any]] = []

    class _FakeEventLog:
        def record_event(self, **kwargs: Any) -> None:
            if kwargs.get("cycle_id") == "raise":
                raise RuntimeError("log fail")
            recorded.append(kwargs)

    import monika.core.telemetry.trading_cycle_event_log as ev_mod

    monkeypatch.setattr(ev_mod, "get_cycle_event_log", lambda: _FakeEventLog())
    workflow_mod._record_cycle_event("fundamental", None, {}, {}, 0.1, 0, 0)
    for n in ("fundamental", "per_asset", "debate", "risk_gate", "execution", "custom"):
        workflow_mod._record_cycle_event(n, "cyc-1", {}, {}, 0.1, 1, 2)
    workflow_mod._record_cycle_event("execution", "raise", {}, {}, 0.1, 0, 0)
    assert len(recorded) == 6

    # _wrap_traced_node: passthrough, sync + tokens + runtime err + exc, async + tokens + null span + exc
    assert workflow_mod._wrap_traced_node("x", "not_callable") == "not_callable"
    subgraph_like = SimpleNamespace(ainvoke=lambda x: x)
    assert workflow_mod._wrap_traced_node("sub", subgraph_like) is subgraph_like

    @contextmanager
    def _null_span(*args: Any, **kwargs: Any):
        yield None

    @contextmanager
    def _ok_span(*args: Any, **kwargs: Any):
        attrs: Dict[str, Any] = {}
        yield SimpleNamespace(set_attribute=lambda k, v: attrs.__setitem__(k, v))

    def _sync_ok(state: Any) -> Dict[str, Any]:
        return {"input_tokens": 1, "output_tokens": 2, "upcoming_events": [1]}

    def _sync_fail(state: Any) -> Dict[str, Any]:
        raise ValueError("sync fail")

    monkeypatch.setattr(workflow_mod, "emit_analysis_event", lambda *a, **k: None)
    monkeypatch.setattr(workflow_mod, "node_span", _ok_span)
    wrapped_sync = workflow_mod._wrap_traced_node("data_gathering", _sync_ok)
    assert wrapped_sync({"cycle_id": "c1", "symbols": ["EURUSD"]})["input_tokens"] == 1
    monkeypatch.setattr(workflow_mod, "node_span", _null_span)
    assert wrapped_sync("non_dict_state")["output_tokens"] == 2
    wrapped_sync_err = workflow_mod._wrap_traced_node("data_gathering", _sync_fail)
    with pytest.raises(ValueError):
        wrapped_sync_err({"cycle_id": "c1", "symbol": "EURUSD"})

    async def _async_runner() -> None:
        async def _async_ok(state: Any) -> Dict[str, Any]:
            return {"input_tokens": 3, "output_tokens": 4, "upcoming_events": [1]}

        async def _async_zero(state: Any) -> Dict[str, Any]:
            return {}

        async def _async_fail(state: Any) -> Dict[str, Any]:
            raise RuntimeError("async fail")

        monkeypatch.setattr(workflow_mod, "node_span", _ok_span)
        w_ok = workflow_mod._wrap_traced_node("data_gathering", _async_ok)
        assert (await w_ok({"cycle_id": "c2", "symbols": ["GBPUSD"]}))["input_tokens"] == 3
        w_zero = workflow_mod._wrap_traced_node("unknown_node", _async_zero)
        assert await w_zero({"cycle_id": "c2"}) == {}
        monkeypatch.setattr(workflow_mod, "node_span", _null_span)
        assert (await w_ok("scalar"))["output_tokens"] == 4
        w_err = workflow_mod._wrap_traced_node("data_gathering", _async_fail)
        with pytest.raises(RuntimeError):
            await w_err({"cycle_id": "c2", "symbol": "GBPUSD"})

    import asyncio

    asyncio.run(_async_runner())


def test_workflow_build_checkpointer_fallbacks_and_routing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import asyncio
    import types

    import monika.application.bootstrap as bootstrap_mod
    from langgraph.checkpoint.memory import MemorySaver

    runtime = _FakeGraphRuntime(fail_cp=False)
    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda name, proto: runtime)
    monkeypatch.setattr(workflow_mod, "emit_analysis_event", lambda *a, **k: None)

    # Prevent debate subgraph from importing heavy stuff by stubbing build_debate_subgraph
    class _PassThroughSubgraph:
        def ainvoke(self, *args: Any, **kwargs: Any):
            return {"debate_states": {}}

        def __call__(self, state: Any) -> Dict[str, Any]:
            return {"debate_states": {}}

    monkeypatch.setattr(workflow_mod, "build_debate_subgraph", lambda **k: _PassThroughSubgraph())

    # 1. PostgreSQL checkpointer ImportError -> fallback to SQLite runtime
    monkeypatch.setitem(sys.modules, "langgraph.checkpoint.postgres.aio", None)
    assert workflow_mod.build_trading_graph(db_url=None) is not None
    assert workflow_mod.build_trading_graph(db_url="sqlite:///local.db") is not None
    g_imp_err = workflow_mod.build_trading_graph(db_url="postgresql+asyncpg://u:p@localhost/db")
    assert g_imp_err is not None

    # 2. PostgreSQL checkpointer generic Exception -> fallback to SQLite runtime, then MemorySaver fallback
    bad_pg_mod = types.ModuleType("langgraph.checkpoint.postgres.aio")
    setattr(bad_pg_mod, "AsyncPostgresSaver", lambda pool: 1 / 0)
    ok_pool_mod = types.ModuleType("psycopg_pool")
    setattr(ok_pool_mod, "AsyncConnectionPool", lambda **kwargs: object())
    monkeypatch.setitem(sys.modules, "langgraph.checkpoint.postgres.aio", bad_pg_mod)
    monkeypatch.setitem(sys.modules, "psycopg_pool", ok_pool_mod)
    runtime.fail_cp = True
    g_mem_fb = workflow_mod.build_trading_graph(db_url="postgresql+asyncpg://u:p@localhost/db")
    assert g_mem_fb is not None

    # 3. PostgreSQL checkpointer happy path via synthetic AsyncPostgresSaver
    ok_pg_mod = types.ModuleType("langgraph.checkpoint.postgres.aio")
    setattr(ok_pg_mod, "AsyncPostgresSaver", lambda pool: MemorySaver())
    monkeypatch.setitem(sys.modules, "langgraph.checkpoint.postgres.aio", ok_pg_mod)
    g_pg_ok = workflow_mod.build_trading_graph(db_url="postgresql://u:p@localhost/db")
    assert g_pg_ok is not None

    # 4. Run full compiled workflow exercising ALL conditional routing edges!
    step_states: Dict[str, Any] = {"fund_calls": 0, "risk_calls": 0}

    def _stub_data(state: Any) -> Dict[str, Any]:
        return dict(state.get("_data_ret", {}))

    def _stub_fund(state: Any) -> Dict[str, Any]:
        step_states["fund_calls"] += 1
        fn = state.get("_fund_fn")
        return fn(state, step_states["fund_calls"]) if fn else {}

    def _stub_per_asset(state: Any) -> Dict[str, Any]:
        return {"asset_analyses": {"EURUSD": {"decision": "buy"}}}

    def _stub_debate(state: Any) -> Dict[str, Any]:
        return {"debate_states": {}}

    def _stub_reflect(state: Any) -> Dict[str, Any]:
        return dict(state.get("_refl_ret", {}))

    def _stub_risk(state: Any) -> Dict[str, Any]:
        step_states["risk_calls"] += 1
        fn = state.get("_risk_fn")
        return fn(state, step_states["risk_calls"]) if fn else {"actionable_trades": []}

    def _stub_plan(state: Any) -> Dict[str, Any]:
        return {"refinement_count": state.get("refinement_count", 0) + 1}

    def _stub_exec(state: Any) -> Dict[str, Any]:
        return {"summary": {"execution": {"status": "done", "count": 1}}}

    monkeypatch.setattr(workflow_mod, "fetch_data_node", _stub_data)
    monkeypatch.setattr(workflow_mod, "fundamental_analysis_node", _stub_fund)
    monkeypatch.setattr(workflow_mod, "per_asset_analysis_node", _stub_per_asset)
    monkeypatch.setattr(workflow_mod, "build_debate_subgraph", lambda **k: _stub_debate)
    monkeypatch.setattr(workflow_mod, "reflection_node", _stub_reflect)
    monkeypatch.setattr(workflow_mod, "risk_gate_node", _stub_risk)
    monkeypatch.setattr(workflow_mod, "plan_refinement_node", _stub_plan)
    monkeypatch.setattr(workflow_mod, "execution_node", _stub_exec)

    compiled = workflow_mod.build_trading_graph(checkpointer=MemorySaver())
    # We'll invoke compiled with flexible extra keys passed cleanly inside a mock dict (LangGraph accepts full TradingState)
    base_state: Dict[str, Any] = {
        "symbols": ["EURUSD"],
        "market_regime": "normal",
        "vix_level": None,
        "brief_confidence": None,
        "asset_analyses": {},
        "debate_states": {},
        "risk_debate_states": {},
        "investment_verdicts": {},
        "portfolio_decisions": {},
        "approved_trades": [],
        "errors": [],
        "should_pause": False,
        "weekend_symbols_override": None,
        "stale_assets": [],
        "summary": {},
        "actionable_trades": [],
        "reflection_applied": None,
        "node_errors": {},
        "data_quality_scores": {},
        "cycle_id": "cyc-route",
        "fundamental_retry_count": 0,
        "prior_cycle_insights": {},
        "consecutive_wait_count": 0,
        "last_buy_sell_cycle": None,
        "ssvp_per_symbol_contexts": {},
        "ssvp_cds_score": None,
        "ssvp_blocked": False,
        "ssvp_reconciliation_context": None,
        "context_snapshot_id": None,
        "ssvp_retry_count": 0,
        "user_market_intel": [],
        "refinement_count": 0,
        "rejection_feedback": None,
        "is_negotiable_rejection": False,
        "negotiable_rejections": None,
        "archived_payloads": None,
        "brief_id": None,
        "metadata": {},
    }

    async def _run_routes() -> None:
        # Route 1: data_routing -> END
        monkeypatch.setattr(workflow_mod, "fetch_data_node", lambda st: {"should_pause": True})
        c1 = workflow_mod.build_trading_graph(checkpointer=MemorySaver())
        res1 = await c1.ainvoke(base_state, config={"configurable": {"thread_id": "t1"}})
        assert res1["should_pause"] is True

        # Route 2: fundamental_routing -> permanent error -> END
        monkeypatch.setattr(workflow_mod, "fetch_data_node", lambda st: {"should_pause": False})
        monkeypatch.setattr(
            workflow_mod,
            "fundamental_analysis_node",
            lambda st: {"should_pause": True, "node_errors": {"fundamental": "AuthenticationError"}},
        )
        c2 = workflow_mod.build_trading_graph(checkpointer=MemorySaver())
        res2 = await c2.ainvoke(base_state, config={"configurable": {"thread_id": "t2"}})
        assert "AuthenticationError" in res2["node_errors"]["fundamental"]

        # Route 3: fundamental_routing -> transient retry <= 1 then > 1 -> END
        monkeypatch.setattr(
            workflow_mod,
            "fundamental_analysis_node",
            lambda st: {
                "should_pause": True,
                "node_errors": {"fundamental": "timeout"},
                "fundamental_retry_count": st.get("fundamental_retry_count", 0) + 1,
            },
        )
        c3 = workflow_mod.build_trading_graph(checkpointer=MemorySaver())
        res3 = await c3.ainvoke(base_state, config={"configurable": {"thread_id": "t3"}})
        assert res3["fundamental_retry_count"] == 2

        # Route 4: SSVP blocked retry < 2 -> re-run -> retry >= 2 -> END
        monkeypatch.setattr(
            workflow_mod,
            "fundamental_analysis_node",
            lambda st: {
                "should_pause": False,
                "ssvp_blocked": True,
                "ssvp_cds_score": 0.9,
                "ssvp_retry_count": st.get("ssvp_retry_count", 0) + 1,
            },
        )
        c4 = workflow_mod.build_trading_graph(checkpointer=MemorySaver())
        res4 = await c4.ainvoke(base_state, config={"configurable": {"thread_id": "t4"}})
        assert res4["ssvp_retry_count"] == 2

        # Route 5: reflection_routing -> END
        monkeypatch.setattr(
            workflow_mod, "fundamental_analysis_node", lambda st: {"should_pause": False, "ssvp_blocked": False}
        )
        monkeypatch.setattr(workflow_mod, "reflection_node", lambda st: {"should_pause": True})
        c5 = workflow_mod.build_trading_graph(checkpointer=MemorySaver())
        res5 = await c5.ainvoke(base_state, config={"configurable": {"thread_id": "t5"}})
        assert res5["should_pause"] is True

        # Route 6: risk_routing -> plan_refinement loop -> execution
        monkeypatch.setattr(workflow_mod, "reflection_node", lambda st: {"should_pause": False})

        def _risk_then_approve(st: Any) -> Dict[str, Any]:
            if st.get("refinement_count", 0) == 0:
                return {"actionable_trades": [], "is_negotiable_rejection": True}
            return {"actionable_trades": [("EURUSD", {"decision": "buy"})], "is_negotiable_rejection": False}

        monkeypatch.setattr(workflow_mod, "risk_gate_node", _risk_then_approve)
        c6 = workflow_mod.build_trading_graph(checkpointer=MemorySaver())
        res6 = await c6.ainvoke(base_state, config={"configurable": {"thread_id": "t6"}})
        assert res6["summary"]["execution"]["status"] == "done"

        # Route 7: risk_routing -> direct END (no actionable, not negotiable)
        monkeypatch.setattr(
            workflow_mod, "risk_gate_node", lambda st: {"actionable_trades": [], "is_negotiable_rejection": False}
        )
        c7 = workflow_mod.build_trading_graph(checkpointer=MemorySaver())
        res7 = await c7.ainvoke(base_state, config={"configurable": {"thread_id": "t7"}})
        assert res7["actionable_trades"] == []

    asyncio.run(_run_routes())

    # 5. ImportError reload check (and clean restore!)
    monkeypatch.setitem(sys.modules, "langgraph.graph", None)
    monkeypatch.setitem(sys.modules, "langgraph.checkpoint.memory", None)
    reloaded = importlib.reload(workflow_mod)
    with pytest.raises(RuntimeError):
        reloaded.build_trading_graph()
    monkeypatch.undo()
    importlib.reload(workflow_mod)


# ---------------------------------------------------------------------------
# team_compiler.py
# ---------------------------------------------------------------------------


def test_team_compiler_roles_tools_config_consensus_and_execution(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import asyncio
    import monika.application.bootstrap as bootstrap_mod

    runtime = _FakeGraphRuntime()
    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda name, proto: runtime)
    assert get_client_for_task("debate_bull") is None

    # Role mapping across all branches
    assert _resolve_desk_task_role("funding_basis_analyst") == "stage1_fundamental"
    assert _resolve_desk_task_role("custom_risk_officer") == "risk_gate_conservative"
    assert _resolve_desk_task_role("desk_judge") == "debate_judge"
    assert _resolve_desk_task_role("desk_bear_view") == "debate_bear"
    assert _resolve_desk_task_role("desk_bull_view") == "debate_bull"
    assert _resolve_desk_task_role("custom_macro_analyst") == "stage1_fundamental"
    assert _resolve_desk_task_role("custom_sentiment_watch") == "specialist_sentiment"
    assert _resolve_desk_task_role("chart_reader") == "specialist_technical"

    assert _is_read_only_desk_tool("") is False
    assert _is_read_only_desk_tool("get_market_data") is True
    assert _clean_json_str('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert _clean_json_str('{"a": 1}') == '{"a": 1}'

    # ScopedDeskToolExecutor
    dispatched: List[str] = []

    class _FakeReg:
        def list_tools(self, only_available: bool = False):
            return [SimpleNamespace(name="get_market_data"), "get_technical_analysis"]

        def get_tool(self, name: str):
            if name == "get_market_data":
                return SimpleNamespace(get_openai_schema=lambda: {"type": "function", "name": name})
            return None

        async def dispatch(self, name: str, args: Dict[str, Any], **kwargs: Any) -> Dict[str, Any]:
            dispatched.append(name)
            return {"status": "ok", "tool": name}

    fake_reg = _FakeReg()
    monkeypatch.setattr(team_mod, "unified_tool_registry", fake_reg)
    monkeypatch.setattr(team_mod, "repair_tool_name", lambda s: s)
    monkeypatch.setattr(team_mod, "_ScopedDeskToolExecutor", _ScopedDeskToolExecutor) if False else None

    exec_scoped = _ScopedDeskToolExecutor(
        role_id="analyst", allowed_tools=frozenset({"get_market_data"}), symbol="EURUSD"
    )

    async def _run_scoped() -> None:
        denied = await exec_scoped.execute("place_order", {})
        assert denied["error_code"] == "DESK_TOOL_SCOPE_DENIED"
        ok = await exec_scoped.execute("get_market_data", {"symbol": "EURUSD"})
        assert ok["status"] == "ok"

    asyncio.run(_run_scoped())

    # validate_role_tools strict=False vs strict=True
    assert TeamCompiler.validate_role_tools(
        ["get_market_data", "get_technical_analysis", "bad_tool"], strict=False
    ) == [
        "get_market_data",
        "get_technical_analysis",
    ]
    with pytest.raises(ValueError):
        TeamCompiler.validate_role_tools(["unknown_tool"], strict=True)

    # list_available_desks & resolve_desk_for_symbol
    assert len(TeamCompiler.list_available_desks()) >= 1
    assert resolve_desk_for_symbol("") == "investment_committee"
    assert resolve_desk_for_symbol("XAU/USD") == "gold_commodity_desk"
    assert resolve_desk_for_symbol("UNKNOWN_PAIR_XYZ") == "investment_committee"

    # load_desk_config guards
    assert TeamCompiler.load_desk_config("../evil") is None
    assert TeamCompiler.load_desk_config("nonexistent_desk_xyz") is None

    # Path traversal check & bad YAML parse using isolated presets dir
    presets_tmp = tmp_path / "presets"
    presets_tmp.mkdir()
    (presets_tmp / "bad.yaml").write_text(":::\n  - [unclosed", encoding="utf-8")
    (presets_tmp / "test_desk.yaml").write_text(
        "desk_id: test_desk\nroles:\n  - role_id: r1\n    name: Bull\n    system_prompt: Hi\n    required_tools:\n      - get_market_data\n      - place_order\n",
        encoding="utf-8",
    )
    orig_presets = team_mod.PRESETS_DIR
    monkeypatch.setattr(team_mod, "PRESETS_DIR", tmp_path / "missing_dir")
    assert TeamCompiler.list_available_desks() == []
    monkeypatch.setattr(team_mod, "PRESETS_DIR", presets_tmp)
    assert TeamCompiler.load_desk_config("bad") is None
    loaded = TeamCompiler.load_desk_config("test_desk")
    assert loaded is not None and len(loaded.roles) == 1
    # Sideload traversal with unresolved subdir
    monkeypatch.setattr(
        team_mod,
        "PRESETS_DIR",
        SimpleNamespace(resolve=lambda: presets_tmp.resolve(), exists=lambda: True, glob=lambda g: []),
    )
    assert TeamCompiler._build_role_tools(loaded.roles[0])[1] == frozenset({"get_market_data"})

    # Consensus matrix across all protocols
    def _cfg(proto: str, roles: Optional[List[DeskRole]] = None, min_conf: float = 0.6) -> DeskConfig:
        return DeskConfig(
            desk_id="d",
            desk_name="D",
            description="",
            target_universe=[],
            default_execution_mode="auto",
            consensus_protocol=proto,
            min_confidence_threshold=min_conf,
            roles=roles if roles is not None else [DeskRole("lead_analyst", "Lead", "")],
        )

    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("majority"),
        valid_roles={},
        bull_count=0,
        bear_count=0,
        avg_conviction=0.0,
        veto_flag=False,
        veto_reasons=[],
    ) == ("neutral", False)
    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("unanimous_macro_confirmation"),
        valid_roles={"a": {"stance": "bullish", "conviction": 0.8}},
        bull_count=1,
        bear_count=0,
        avg_conviction=0.4,
        veto_flag=False,
        veto_reasons=[],
    ) == ("neutral", False)
    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("unanimous_macro_confirmation"),
        valid_roles={"a": {"stance": "bullish", "conviction": 0.8}},
        bull_count=1,
        bear_count=0,
        avg_conviction=0.8,
        veto_flag=False,
        veto_reasons=[],
    ) == ("bullish", True)
    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("unanimous_macro_confirmation"),
        valid_roles={"a": {"stance": "bearish", "conviction": 0.8}},
        bull_count=0,
        bear_count=1,
        avg_conviction=0.8,
        veto_flag=False,
        veto_reasons=[],
    ) == ("bearish", True)
    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("unanimous_macro_confirmation"),
        valid_roles={"a": {"stance": "bullish", "conviction": 0.8}, "b": {"stance": "neutral", "conviction": 0.8}},
        bull_count=1,
        bear_count=0,
        avg_conviction=0.8,
        veto_flag=False,
        veto_reasons=[],
    ) == ("neutral", False)

    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("judicial_arbitration", roles=[]),
        valid_roles={"a": {"stance": "bullish", "conviction": 0.9}},
        bull_count=1,
        bear_count=0,
        avg_conviction=0.9,
        veto_flag=False,
        veto_reasons=[],
    ) == ("neutral", False)
    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("judicial_arbitration", roles=[DeskRole("r1", "R1", "")]),
        valid_roles={"r1": {"stance": "bullish", "conviction": 0.9}},
        bull_count=1,
        bear_count=0,
        avg_conviction=0.9,
        veto_flag=False,
        veto_reasons=[],
    ) == ("bullish", True)
    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("judicial_arbitration", roles=[DeskRole("r1", "R1", "")]),
        valid_roles={"r1": {"stance": "weird", "conviction": "bad"}},
        bull_count=0,
        bear_count=0,
        avg_conviction=0.9,
        veto_flag=False,
        veto_reasons=[],
    ) == ("neutral", False)

    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("pm_lead_synthesis", roles=[]),
        valid_roles={"a": {"stance": "bullish", "conviction": 0.9}},
        bull_count=1,
        bear_count=0,
        avg_conviction=0.9,
        veto_flag=False,
        veto_reasons=[],
    ) == ("neutral", False)
    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("pm_lead_synthesis", roles=[DeskRole("r_pm", "PM", "")]),
        valid_roles={"r_pm": {"stance": "sell" if False else "bearish", "conviction": 0.9}},
        bull_count=0,
        bear_count=1,
        avg_conviction=0.9,
        veto_flag=False,
        veto_reasons=[],
    ) == ("bearish", True)
    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("pm_lead_synthesis", roles=[DeskRole("r1", "R1", "")]),
        valid_roles={"r1": {"stance": "neutral", "conviction": 0.9}},
        bull_count=0,
        bear_count=0,
        avg_conviction=0.9,
        veto_flag=False,
        veto_reasons=[],
    ) == ("neutral", False)

    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("majority"),
        valid_roles={"a": {"stance": "bullish"}},
        bull_count=1,
        bear_count=0,
        avg_conviction=0.2,
        veto_flag=False,
        veto_reasons=[],
    ) == ("neutral", False)
    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("majority"),
        valid_roles={"a": {"stance": "bullish"}},
        bull_count=1,
        bear_count=0,
        avg_conviction=0.9,
        veto_flag=False,
        veto_reasons=[],
    ) == ("bullish", True)
    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("majority"),
        valid_roles={"a": {"stance": "bearish"}},
        bull_count=0,
        bear_count=1,
        avg_conviction=0.9,
        veto_flag=False,
        veto_reasons=[],
    ) == ("bearish", True)
    assert TeamCompiler._evaluate_consensus(
        cfg=_cfg("majority"),
        valid_roles={"a": {"stance": "neutral"}},
        bull_count=0,
        bear_count=0,
        avg_conviction=0.9,
        veto_flag=False,
        veto_reasons=[],
    ) == ("neutral", False)

    # Restore original presets dir for real preset compilation & swarm tests
    monkeypatch.setattr(team_mod, "PRESETS_DIR", orig_presets)

    async def _run_swarm_and_role_exec() -> None:
        # Unknown desk fails closed
        miss = await TeamCompiler.execute_desk_swarm("missing_desk", "EURUSD", {}, {})
        assert miss["risk_veto"] is True and miss["consensus_passed"] is False

        # Role execution without LLM client -> fail closed
        no_cli = await TeamCompiler.execute_role_analysis(DeskRole("r1", "R1", ""), "EURUSD", {}, {})
        assert no_cli["risk_veto"] is True

        # Fake client returning wrapped JSON + weird stance & invalid conviction + loop error
        runtime.client = _FakeToolClient(
            '```json\n{"stance": "SIDEWAYS", "conviction": "bad", "key_factors": ["k"], "risk_veto": false, "rationale": "ok"}\n```'
        )
        ok_res = await TeamCompiler.execute_role_analysis(
            DeskRole("lead_pm", "Lead", ""), "EURUSD", {"vix": 14}, {"llm": {"task_roles": {}}}
        )
        assert ok_res["stance"] == "neutral" and ok_res["conviction"] == 0.0

        # Non-JSON fail caught cleanly
        runtime.client = _FakeToolClient("not json at all")
        bad_json_res = await TeamCompiler.execute_role_analysis(DeskRole("r1", "R1", ""), "EURUSD", {}, {})
        assert bad_json_res["risk_veto"] is True

        # execute_desk_swarm with analyst + lead role + hard risk veto + non-dict exception result
        (presets_tmp / "mixed_desk.yaml").write_text(
            "desk_id: mixed_desk\ndesk_name: Mixed\nconsensus_protocol: majority\nmin_confidence_threshold: 0.6\nroles:\n"
            "  - role_id: bull_analyst\n    name: Bull\n    system_prompt: B\n  - role_id: bear_analyst\n    name: Bear\n    system_prompt: R\n"
            "  - role_id: err_analyst\n    name: Err\n    system_prompt: E\n  - role_id: commodity_lead\n    name: Lead\n    system_prompt: L\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(team_mod, "PRESETS_DIR", presets_tmp)

        async def _fake_role_exec(cls, role: DeskRole, symbol: str, fact_sheet: Any, settings: Any) -> Dict[str, Any]:
            if role.role_id == "bull_analyst":
                return {"stance": "bullish", "conviction": 0.8, "risk_veto": False}
            if role.role_id == "bear_analyst":
                return {"stance": "bearish", "conviction": 0.7, "risk_veto": True, "veto_reason": "drawdown exceed"}
            if role.role_id == "err_analyst":
                raise RuntimeError("agent crash")
            return {"stance": "neutral", "conviction": None, "risk_veto": False}

        monkeypatch.setattr(TeamCompiler, "execute_role_analysis", classmethod(_fake_role_exec))
        bad_sheet: Any = "non_dict_sheet"
        sw_res = await TeamCompiler.execute_desk_swarm("mixed_desk", "XAUUSD", bad_sheet, {})
        assert sw_res["risk_veto"] is True and sw_res["bull_count"] == 1 and sw_res["bear_count"] == 1

        # Default node executor factory
        factory_loose = TeamCompiler.build_default_node_executor_factory(settings={}, strict=False)
        factory_strict = TeamCompiler.build_default_node_executor_factory(settings={}, strict=True)
        fn_strict = factory_strict(DeskRole("bull_analyst", "Bull", ""))
        fn_loose = factory_loose(DeskRole("bull_analyst", "Bull", ""))

        with pytest.raises(ValueError):
            await fn_strict({})
        no_sym = await fn_loose({"metadata": {}})
        assert no_sym["metadata"]["desk_analyses"]["bull_analyst"]["status"] == "unexecuted_missing_symbol"

        ok_exec = await fn_loose(
            SimpleNamespace(
                symbol=None,
                symbols=["EURUSD"],
                metadata={"fact_sheet": "not_dict"},
                fact_sheet=None,
                asset_analyses={"EURUSD": {"vix": 12}},
            )
        )
        assert ok_exec["metadata"]["desk_analyses"]["bull_analyst"]["status"] == "executed"

    asyncio.run(_run_swarm_and_role_exec())

    # compile_desk_subgraph branches
    monkeypatch.setattr(team_mod, "PRESETS_DIR", orig_presets)
    with pytest.raises(ValueError):
        TeamCompiler.compile_desk_subgraph("gold_commodity_desk", strict=True, node_executor_factory=None)
    with pytest.raises(ValueError):
        TeamCompiler.compile_desk_subgraph("unknown_desk", strict=False)

    compiled_sub = TeamCompiler.compile_desk_subgraph("gold_commodity_desk")
    assert compiled_sub is not None

    monkeypatch.setitem(sys.modules, "langgraph.graph", None)
    assert isinstance(TeamCompiler.compile_desk_subgraph("gold_commodity_desk", strict=False), DeskConfig)
    with pytest.raises(RuntimeError):
        TeamCompiler.compile_desk_subgraph(
            "gold_commodity_desk", strict=True, node_executor_factory=lambda r: lambda s: s
        )


# ---------------------------------------------------------------------------
# reactive_graph.py
# ---------------------------------------------------------------------------


def test_reactive_graph_all_nodes_and_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio
    import types
    import monika.application.bootstrap as bootstrap_mod

    store = _FakeGraphStore()
    runtime = _FakeGraphRuntime()
    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda name, proto: store if name == "graph_store" else runtime)
    monkeypatch.setattr(reactive_mod, "get_reactive_graph", reactive_mod.get_reactive_graph)

    # route helpers
    assert reactive_mod.route_after_ingest({"actionable_trades": []}) == "checkpoint"
    assert (
        reactive_mod.route_after_ingest({"actionable_trades": [("A", {})], "event_type": "edge_signal"}) == "risk_gate"
    )
    assert (
        reactive_mod.route_after_ingest({"actionable_trades": [("A", {})], "event_type": "price_trigger"})
        == "confluence_filter"
    )
    assert reactive_mod.route_after_confluence({"actionable_trades": [("A", {})]}) == "fast_debate"
    assert reactive_mod.route_after_confluence({"actionable_trades": []}) == "checkpoint"
    assert reactive_mod.route_after_debate({"actionable_trades": [("A", {})]}) == "risk_gate"
    assert reactive_mod.route_after_debate({"actionable_trades": []}) == "checkpoint"
    assert reactive_mod.route_after_risk({"actionable_trades": [("A", {})]}) == "execution"
    assert reactive_mod.route_after_risk({"actionable_trades": []}) == "checkpoint"

    # _attach_trade_metadata
    reactive_mod._attach_trade_metadata(None, {})
    ana_meta = SimpleNamespace()
    reactive_mod._attach_trade_metadata(ana_meta, {"trailing_override": {"k": 1}})
    assert json.loads(ana_meta._trailing_override_json) == {"k": 1}

    async def _run_reactive() -> None:
        # Ingestion: price_trigger + edge_signal + brief lookup + brief exception fallback
        store.brief = SimpleNamespace(macro_regime="", risk_sentiment="risk_on")
        res_pt = await reactive_mod.event_ingestion_node(
            {
                "event_type": "price_trigger",
                "event_data": {
                    "symbol": "EURUSD",
                    "analysis_id": 1,
                    "current_price": 1.1,
                    "preplanned_order": {"type": "SELL", "sl": 1.2, "tp": 1.0},
                },
            }
        )
        assert res_pt["actionable_trades"][0][0] == "EURUSD" and res_pt["market_regime"] == "risk_on"

        store.fail_brief = True
        res_es = await reactive_mod.event_ingestion_node(
            {
                "event_type": "edge_signal",
                "event_data": {"analyses": [SimpleNamespace(id=2, symbol="GBPUSD", decision="BUY", confidence=0.8)]},
            }
        )
        assert res_es["actionable_trades"][0][0] == "GBPUSD" and res_es["market_regime"] == "normal"
        store.fail_brief = False

        # confluence_filter_node
        assert await reactive_mod.confluence_filter_node({"actionable_trades": []}) == {"actionable_trades": []}
        store.cfg_override = "0.5"
        store.analyses = {
            2: SimpleNamespace(
                created_at=datetime.now(timezone.utc) - timedelta(hours=6), confidence=0.8, confluence_score=80
            ),
            3: SimpleNamespace(
                created_at=datetime.now(timezone.utc).replace(tzinfo=None),
                confidence=0.9,
                confluence_score=90,
                source_strategy_id="s1",
            ),
            4: SimpleNamespace(created_at=datetime.now(timezone.utc), confidence=0.1, confluence_score=10),
        }
        # Patch load_settings & calibrator & threshold calc cleanly via public symbols
        import monika.core.config.settings as set_mod
        import monika.application.calibration.confidence_calibrator as cal_mod
        import monika.application.analysis.calculators.unified_threshold_calculator as thr_mod

        monkeypatch.setattr(set_mod, "load_settings", lambda: (_ for _ in ()).throw(RuntimeError("no cfg")))
        monkeypatch.setattr(
            cal_mod, "get_calibrated_confidence", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("cal err"))
        )
        monkeypatch.setattr(
            thr_mod,
            "compute_unified_confluence_threshold",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("thr err")),
        )

        res_cf = await reactive_mod.confluence_filter_node(
            {
                "actionable_trades": [
                    ("MISSING_ID", {}),
                    ("NOT_IN_DB", {"analysis_id": 999}),
                    ("STALE", {"analysis_id": 2}),
                    ("PASS_OVR", {"analysis_id": 3, "confidence_override": 0.8}),
                    ("LOW_PREP", {"analysis_id": 4, "is_preplanned": True}),
                ]
            },
            config=SimpleNamespace(configurable=None),
        )
        assert [s for s, _ in res_cf["actionable_trades"]] == ["PASS_OVR"]

        # fast_debate_node: empty, debate disabled pass + err, debate enabled pass + err
        assert await reactive_mod.fast_debate_node({"actionable_trades": []}) == {"actionable_trades": []}

        re_mod = importlib.import_module("monika.application.graph.nodes.debate.risk_evaluator_node")
        dsub_mod = importlib.import_module("monika.application.graph.nodes.debate.subgraph")

        async def _fake_risk_eval(state: Any, config: Any = None) -> Dict[str, Any]:
            return {
                "actionable_trades": state["actionable_trades"],
                "risk_debate_states": {},
                "portfolio_decisions": {},
            }

        monkeypatch.setattr(re_mod, "risk_evaluator_node", _fake_risk_eval)
        sched_no_deb = SimpleNamespace(settings={"agent_architecture": {"enable_debate": False}})
        r_nd = await reactive_mod.fast_debate_node(
            {"actionable_trades": [("A", {})]}, config={"configurable": {"scheduler": sched_no_deb}}
        )
        assert r_nd["actionable_trades"] == [("A", {})]

        async def _err_risk_eval(*a: Any, **k: Any) -> Dict[str, Any]:
            raise RuntimeError("risk err")

        monkeypatch.setattr(re_mod, "risk_evaluator_node", _err_risk_eval)
        r_nd_err = await reactive_mod.fast_debate_node(
            {"actionable_trades": [("A", {})]}, config={"configurable": {"scheduler": sched_no_deb}}
        )
        assert r_nd_err["actionable_trades"] == [] and "error" in r_nd_err

        class _SubOk:
            async def ainvoke(self, state: Any, config: Any = None) -> Dict[str, Any]:
                return {"actionable_trades": state["actionable_trades"]}

        class _SubErr:
            async def ainvoke(self, state: Any, config: Any = None) -> Dict[str, Any]:
                raise RuntimeError("sub err")

        monkeypatch.setattr(dsub_mod, "build_debate_subgraph", lambda: _SubOk())
        assert (await reactive_mod.fast_debate_node({"actionable_trades": [("A", {})]}))["actionable_trades"] == [
            ("A", {})
        ]
        monkeypatch.setattr(dsub_mod, "build_debate_subgraph", lambda: _SubErr())
        assert (await reactive_mod.fast_debate_node({"actionable_trades": [("A", {})]}))["actionable_trades"] == []

        # reactive_risk_gate_node
        assert await reactive_mod.reactive_risk_gate_node({"actionable_trades": []}) == {"actionable_trades": []}
        import monika.application.graph.nodes.risk_gate_node as rg_mod

        async def _ok_rg(state: Any, config: Any = None) -> Dict[str, Any]:
            return {"actionable_trades": state["actionable_trades"]}

        monkeypatch.setattr(rg_mod, "risk_gate_node", _ok_rg)
        assert (await reactive_mod.reactive_risk_gate_node({"actionable_trades": [("A", {})]}))[
            "actionable_trades"
        ] == [("A", {})]

        # reactive_execution_node: empty, paired (auto_execute True/False/blocked/err), single analysis (executed/blocked/failed/err/auto_false), per-symbol loop
        assert (await reactive_mod.reactive_execution_node({"actionable_trades": []}))["execution_results"] == {}

        class _FakeMT5:
            async def get_account_info(self) -> Dict[str, Any]:
                return {"equity": 10000.0}

        class _FakeExecSvc:
            def __init__(self, mode: str = "ok") -> None:
                self.mode = mode

            async def execute_paired_analyses(self, session: Any, a1: Any, a2: Any, pid: str) -> Dict[str, Any]:
                if self.mode == "err":
                    raise RuntimeError("paired crash")
                return {"summary": "executed paired"}

            async def execute_analysis(self, session: Any, ana: Any, equity: Any) -> Any:
                if self.mode == "err":
                    raise RuntimeError("exec crash")
                if self.mode == "blocked":
                    return SimpleNamespace(executed=False, risk_approved=False, summary=lambda: "blocked")
                if self.mode == "failed":
                    return SimpleNamespace(executed=False, risk_approved=True, summary=lambda: "failed")
                return SimpleNamespace(executed=True, risk_approved=True, summary=lambda: "executed ok")

        a1 = SimpleNamespace(id=10, symbol="EURUSD", execution_status="", execution_notes="")
        a2 = SimpleNamespace(id=11, symbol="GBPUSD", execution_status="", execution_notes="")
        store.analyses[10] = a1

        # Paired auto=True, auto=False, blocked, err
        sched_exec = SimpleNamespace(
            settings={"trading": {"auto_execute": True}},
            _mt5=_FakeMT5(),
            _execution_service=_FakeExecSvc("ok"),
            dry_run=False,
        )
        res_p1 = await reactive_mod.reactive_execution_node(
            {
                "actionable_trades": [("EURUSD", {}), ("GBPUSD", {})],
                "event_data": {"analyses": [a1, a2], "pair_group_id": "pg1"},
            },
            config={"configurable": {"scheduler": sched_exec}},
        )
        assert "executed paired" in res_p1["execution_results"]["paired"]

        sched_exec.settings["trading"]["auto_execute"] = False
        res_p2 = await reactive_mod.reactive_execution_node(
            {"actionable_trades": [("EURUSD", {}), ("GBPUSD", {})], "event_data": {"analyses": [a1, a2]}},
            config={"configurable": {"scheduler": sched_exec}},
        )
        assert res_p2["execution_results"]["paired"] == "proposed"

        res_p3 = await reactive_mod.reactive_execution_node(
            {"actionable_trades": [("EURUSD", {})], "event_data": {"analyses": [a1, a2]}},
            config={"configurable": {"scheduler": sched_exec}},
        )
        assert "blocked" in res_p3["execution_results"]["paired"]

        sched_exec.settings["trading"]["auto_execute"] = True
        sched_exec._execution_service = _FakeExecSvc("err")
        res_p4 = await reactive_mod.reactive_execution_node(
            {"actionable_trades": [("EURUSD", {}), ("GBPUSD", {})], "event_data": {"analyses": [a1, a2]}},
            config={"configurable": {"scheduler": sched_exec}},
        )
        assert "error:" in res_p4["execution_results"]["paired"]

        # Single analysis executed / blocked / failed / err / proposed
        for mode, exp_status in (("ok", "executed"), ("blocked", "blocked"), ("failed", "failed")):
            sched_exec._execution_service = _FakeExecSvc(mode)
            await reactive_mod.reactive_execution_node(
                {"actionable_trades": [("EURUSD", {})], "event_data": {"analyses": [a1]}},
                config={"configurable": {"scheduler": sched_exec}},
            )
            assert a1.execution_status == exp_status

        sched_exec.settings["trading"]["auto_execute"] = False
        await reactive_mod.reactive_execution_node(
            {"actionable_trades": [("EURUSD", {})], "event_data": {"analyses": [a1], "session": store}},
            config={"configurable": {"scheduler": sched_exec}},
        )
        assert a1.execution_status == "proposed"

        # Per-symbol loop with auto_execute=True/err/False + missing id/missing db row
        sched_exec.settings["trading"]["auto_execute"] = True
        sched_exec._execution_service = _FakeExecSvc("ok")
        await reactive_mod.reactive_execution_node(
            {"actionable_trades": [("NOID", {}), ("MISS", {"analysis_id": 888}), ("EURUSD", {"analysis_id": 10})]},
            config={"configurable": {"scheduler": sched_exec}},
        )
        sched_exec._execution_service = _FakeExecSvc("err")
        await reactive_mod.reactive_execution_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 10})]},
            config={"configurable": {"scheduler": sched_exec}},
        )
        assert a1.execution_status == "failed"
        sched_exec.settings["trading"]["auto_execute"] = False
        await reactive_mod.reactive_execution_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 10})]},
            config={"configurable": {"scheduler": sched_exec}},
        )
        assert a1.execution_status == "proposed"

        # Checkpoint node (ok & error)
        await reactive_mod.reactive_checkpoint_node(
            {"event_type": "price_trigger", "summary": {}, "execution_results": {"EURUSD": "ok"}}
        )
        store.fail_activity = True
        await reactive_mod.reactive_checkpoint_node({"event_type": "price_trigger"})

    asyncio.run(_run_reactive())

    # Singleton & build_reactive_graph
    reactive_mod.ReactiveGraphRuntime.reset()
    g1 = reactive_mod.get_reactive_graph()
    assert g1 is reactive_mod.get_reactive_graph()

    monkeypatch.setitem(sys.modules, "monika.application.graph.workflow", None)
    assert reactive_mod.build_reactive_graph() is not None
    monkeypatch.setitem(sys.modules, "langgraph.graph", None)
    monkeypatch.setitem(sys.modules, "langgraph.checkpoint.memory", None)
    reloaded_rg = importlib.reload(reactive_mod)
    with pytest.raises(RuntimeError):
        reloaded_rg.build_reactive_graph()
    monkeypatch.undo()
    importlib.reload(reactive_mod)


def test_workflow_team_reactive_remaining_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    import asyncio
    from contextlib import contextmanager
    import monika.application.bootstrap as bootstrap_mod
    import monika.core.config.settings as set_mod
    import monika.application.calibration.confidence_calibrator as cal_mod
    import monika.application.analysis.calculators.unified_threshold_calculator as thr_mod
    import monika.core.telemetry.trading_cycle_event_log as ev_mod

    store = _FakeGraphStore()
    runtime = _FakeGraphRuntime(fail_usage=True)
    monkeypatch.setattr(bootstrap_mod, "resolve_port", lambda name, proto: store if name == "graph_store" else runtime)
    monkeypatch.setattr(workflow_mod, "emit_analysis_event", lambda *a, **k: None)
    monkeypatch.setattr(ev_mod, "get_cycle_event_log", lambda: SimpleNamespace(record_event=lambda **k: None))

    @contextmanager
    def _ok_span(*args: Any, **kwargs: Any):
        yield SimpleNamespace(set_attribute=lambda k, v: None)

    monkeypatch.setattr(workflow_mod, "node_span", _ok_span)

    def _sync_empty(state: Any) -> Dict[str, Any]:
        return {}

    def _sync_tok(state: Any) -> Dict[str, Any]:
        return {"input_tokens": 2, "output_tokens": 3, "upcoming_events": [1]}

    w_empty = workflow_mod._wrap_traced_node("unknown_node", _sync_empty)
    w_tok = workflow_mod._wrap_traced_node("data_gathering", _sync_tok)
    assert w_empty({"cycle_id": "c", "symbols": []}) == {}
    assert w_tok({"cycle_id": "c", "symbol": "EURUSD"})["input_tokens"] == 2

    # team_compiler remaining edges
    assert _clean_json_str('```\n{"x": 1}') == '{"x": 1}'
    assert _clean_json_str("```") == ""

    presets_dir = tmp_path / "tc_presets"
    presets_dir.mkdir()
    (presets_dir / "bad_cfg.yaml").write_text(":::\n  - [unclosed", encoding="utf-8")
    (presets_dir / "empty_univ.yaml").write_text(
        "desk_id: empty_univ\ntarget_universe: []\nroles: []\n",
        encoding="utf-8",
    )
    (presets_dir / "lead_only.yaml").write_text(
        "desk_id: lead_only\nroles:\n  - role_id: desk_lead\n    name: Lead\n    system_prompt: L\n",
        encoding="utf-8",
    )
    (presets_dir / "analyst_only.yaml").write_text(
        "desk_id: analyst_only\nroles:\n  - role_id: macro_analyst\n    name: Macro\n    system_prompt: M\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(team_mod, "PRESETS_DIR", presets_dir)
    assert resolve_desk_for_symbol("EURUSD") == "investment_committee"

    orig_rel = Path.is_relative_to
    monkeypatch.setattr(Path, "is_relative_to", lambda self, other: False)
    assert TeamCompiler.load_desk_config("empty_univ") is None
    monkeypatch.setattr(Path, "is_relative_to", orig_rel)

    class _MinReg:
        def list_tools(self, only_available: bool = False):
            return [SimpleNamespace(name="get_market_data")]

        def get_tool(self, name: str):
            return (
                SimpleNamespace(get_openai_schema=lambda: {"type": "function", "name": name})
                if name == "get_market_data"
                else None
            )

    monkeypatch.setattr(team_mod, "unified_tool_registry", _MinReg())
    monkeypatch.setattr(team_mod, "repair_tool_name", lambda s: s)
    tools_out, allowed = TeamCompiler._build_role_tools(
        DeskRole(
            "r",
            "R",
            "",
            required_tools=["place_order", "get_market_data", "get_market_data", "get_unknown_readonly"],
        )
    )
    assert len(tools_out) == 1 and allowed == frozenset({"get_market_data"})

    # compile_desk_subgraph: explicit state_cls, empty roles raises Graph entrypoint ValueError, _wrap_traced_node raising
    with pytest.raises(ValueError):
        TeamCompiler.compile_desk_subgraph("empty_univ", state_cls=dict)
    monkeypatch.setattr(workflow_mod, "_wrap_traced_node", lambda n, h: (_ for _ in ()).throw(RuntimeError("wrap err")))
    assert TeamCompiler.compile_desk_subgraph("lead_only") is not None

    async def _async_team_and_reactive() -> None:
        # execute_role_analysis: loop fail/empty, list JSON, valid bullish stance
        runtime.client = _FakeToolClient(fail=True)
        res_f = await TeamCompiler.execute_role_analysis(DeskRole("r1", "R1", ""), "EURUSD", {}, {})
        assert res_f["risk_veto"] is True

        runtime.client = _FakeToolClient("123")
        res_lst = await TeamCompiler.execute_role_analysis(DeskRole("r1", "R1", ""), "EURUSD", {}, {})
        assert res_lst["risk_veto"] is True

        runtime.client = _FakeToolClient('{"stance": "bullish", "conviction": 0.85, "risk_veto": false}')
        res_ok = await TeamCompiler.execute_role_analysis(DeskRole("r1", "R1", ""), "EURUSD", {}, {})
        assert res_ok["stance"] == "bullish"

        # execute_desk_swarm: lead_only (no analysts), analyst_only (no leads) + non-hard risk veto
        sw_lead = await TeamCompiler.execute_desk_swarm("lead_only", "EURUSD", {}, {})
        assert sw_lead["consensus_decision"] == "bullish"

        runtime.client = _FakeToolClient(
            '{"stance": "bearish", "conviction": 0.7, "risk_veto": true, "veto_reason": "soft discretionary caution"}'
        )
        sw_ana = await TeamCompiler.execute_desk_swarm("analyst_only", "EURUSD", {}, {})
        assert sw_ana["risk_veto"] is True

        # build_default_node_executor_factory fallback chains
        factory = TeamCompiler.build_default_node_executor_factory(settings={}, strict=False)
        exec_fn = factory(DeskRole("r1", "R1", ""))
        r1 = await exec_fn({"symbol": "EURUSD", "metadata": {"fact_sheet": {"vix": 10}}})
        assert r1["metadata"]["desk_analyses"]["r1"]["status"] == "executed_with_veto"
        r1b = await exec_fn({"symbol": "EURUSD", "fact_sheet": {"vix": 11}, "metadata": {}})
        assert r1b["metadata"]["desk_analyses"]["r1"]["status"] == "executed_with_veto"
        r2 = await exec_fn(
            SimpleNamespace(
                symbol=None,
                symbols=[],
                metadata={"target_symbol": "GBPUSD", "fact_sheet": "not_dict"},
                fact_sheet=None,
                asset_analyses="not_dict",
            )
        )
        assert r2["metadata"]["desk_analyses"]["r1"]["role_name"] == "R1"

        # reactive_graph missing edges
        ing1 = await reactive_mod.event_ingestion_node(
            {
                "symbols": ["EURUSD"],
                "market_regime": "calm",
                "event_type": "price_trigger",
                "event_data": {"symbol": "EURUSD", "analysis_id": 1},
            }
        )
        assert ing1["symbols"] == ["EURUSD"] and ing1["market_regime"] == "calm"
        ing_miss = await reactive_mod.event_ingestion_node(
            {"event_type": "price_trigger", "event_data": {"symbol": "", "analysis_id": None}}
        )
        assert ing_miss["actionable_trades"] == []
        ing_es = await reactive_mod.event_ingestion_node(
            {
                "symbols": ["GBPUSD"],
                "event_type": "edge_signal",
                "event_data": {
                    "analyses": [SimpleNamespace(id=None, symbol="X"), SimpleNamespace(id=2, symbol="GBPUSD")]
                },
            }
        )
        assert ing_es["symbols"] == ["GBPUSD"]

        # confluence_filter_node: working load_settings, null cfg override + fail override, non-datetime created_at, working calibrator & threshold, discretionary no override
        monkeypatch.setattr(set_mod, "load_settings", lambda: {})

        async def _ok_cal(session: Any, conf: float, regime: Any = None) -> float:
            return conf

        async def _ok_thr(session: Any, sym: str, settings: Any, source_strategy_id: Any = None):
            return 5, {}

        monkeypatch.setattr(cal_mod, "get_calibrated_confidence", _ok_cal)
        monkeypatch.setattr(thr_mod, "compute_unified_confluence_threshold", _ok_thr)
        store.cfg_override = None
        store.analyses = {
            50: SimpleNamespace(created_at=None, timestamp=None, confidence=0.8, confluence_score=10),
        }
        res_cf1 = await reactive_mod.confluence_filter_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 50})]},
            config={},
        )
        assert res_cf1["actionable_trades"][0][0] == "EURUSD"

        store.fail_brief = True
        res_cf2 = await reactive_mod.confluence_filter_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 50})]},
            config={
                "configurable": {"scheduler": SimpleNamespace(settings={"trading": {"auto_execute_min_confluence": 5}})}
            },
        )
        assert len(res_cf2["actionable_trades"]) == 1
        store.fail_brief = False

        # reactive_execution_node: no scheduler + resolve_shared_execution_service + mt5 {} / raise + single err + loop blocked/failed
        class _LoopExecSvc:
            def __init__(self, mode: str) -> None:
                self.mode = mode

            async def execute_analysis(self, session: Any, ana: Any, equity: Any) -> Any:
                if self.mode == "err":
                    raise RuntimeError("boom")
                if self.mode == "blocked":
                    return SimpleNamespace(executed=False, risk_approved=False, summary=lambda: "blk")
                return SimpleNamespace(executed=False, risk_approved=True, summary=lambda: "fld")

        monkeypatch.setattr(bootstrap_mod, "resolve_shared_execution_service", lambda **k: _LoopExecSvc("blocked"))
        monkeypatch.setattr(set_mod, "load_settings", lambda: (_ for _ in ()).throw(RuntimeError("cfg err")))
        r_nosched = await reactive_mod.reactive_execution_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 999})]},
            config={},
        )
        assert r_nosched["execution_results"] == {}

        class _MT5Empty:
            async def get_account_info(self) -> Dict[str, Any]:
                return {}

        class _MT5Err:
            async def get_account_info(self) -> Dict[str, Any]:
                raise RuntimeError("mt5 err")

        a1 = SimpleNamespace(id=60, symbol="EURUSD", execution_status="", execution_notes="")
        store.analyses = {60: a1}
        sched_single_err = SimpleNamespace(
            settings={"trading": {"auto_execute": True}},
            _mt5=_MT5Empty(),
            _execution_service=_LoopExecSvc("err"),
        )
        r_s_err = await reactive_mod.reactive_execution_node(
            {"actionable_trades": [("EURUSD", {})], "event_data": {"analyses": [a1]}},
            config={"configurable": {"scheduler": sched_single_err}},
        )
        assert "error:" in r_s_err["execution_results"]["EURUSD"]

        sched_blk = SimpleNamespace(
            settings={"trading": {"auto_execute": True}},
            _mt5=_MT5Err(),
            _execution_service=_LoopExecSvc("blocked"),
        )
        await reactive_mod.reactive_execution_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 60})]},
            config={"configurable": {"scheduler": sched_blk}},
        )
        assert a1.execution_status == "blocked"

        sched_blk._execution_service = _LoopExecSvc("failed")
        await reactive_mod.reactive_execution_node(
            {"actionable_trades": [("EURUSD", {"analysis_id": 60})]},
            config={"configurable": {"scheduler": sched_blk}},
        )
        assert a1.execution_status == "failed"

    asyncio.run(_async_team_and_reactive())
