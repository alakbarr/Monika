"""End-to-end and branch-coverage regression tests for UnifiedToolRegistry, MCP gating, and ToolSafetyPolicy."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.agent import _startup_runtime_probes
from monika.application.agent.chat.streaming import StreamingComponent
from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader
from monika.application.agent.harness.tool_safety_policy import ToolSafetyPolicy
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.domain.todo_tool import handle_todo_write
from monika.application.analysis.tools.domain.tool_search_tools import (
    DescribeToolInput,
    InvokeDeferredToolInput,
    LoadToolCategoryInput,
    ToolSearchInput,
    execute_deferred_tool_call,
    handle_describe_tool,
    handle_invoke_deferred_tool,
    handle_load_tool_category,
    handle_tool_search,
    is_tool_blocked_for_non_admin,
)
from monika.application.analysis.tools.handlers import category_loader, mt5_trader_toolkit
from monika.application.analysis.tools.handlers.trade_intel import _user_alert_helpers as uah
from monika.application.analysis.tools.mcp_bridge import register_bridged_mcp_tools
from monika.application.analysis.tools.registry import ToolRegistry, default_tool_registry
from monika.application.analysis.tools.tool_executor import ToolExecutor
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.security.tool_classification import ToolCapability, resolve_tool_capability


@pytest.mark.asyncio
async def test_previously_unbound_tools_execute_cleanly_via_tool_executor() -> None:
    """All 7 previously unbound tools execute without RuntimeError or TypeError(session=None)."""
    executor = ToolExecutor(session=None)
    deals = [
        {
            "symbol": "XAUUSD",
            "open_time": "2025-01-08T02:00:00Z",
            "time_utc": "2025-01-08T03:00:00Z",
            "slippage_pips": 0.4,
            "commission": -3.5,
            "swap": -4.2,
            "profit": 120.0,
            "lots": 1.0,
            "direction": "BUY",
        }
    ]
    eq_res = await executor.execute("audit_mt5_execution_quality", {"deals": deals})
    assert eq_res["status"] == "success" and eq_res["deal_count"] == 1

    beh_res = await executor.execute("run_behavioral_discipline_audit", {"deals": deals})
    assert beh_res["status"] == "success" and beh_res["deal_count"] == 1

    prop_res = await executor.execute("evaluate_prop_firm_readiness", {"preset": "ftmo", "deals": deals})
    assert prop_res["preset"] == "ftmo"

    scan_res = await executor.execute("scan_watchlist_setups", {"symbols": []})
    assert scan_res["status"] == "error"

    port_res = await executor.execute("evaluate_strategy_portfolio", {"streams": []})
    assert port_res["status"] == "error"

    ground_res = await executor.execute("ground_ai_model", {"model_id": ""})
    assert ground_res["status"] == "ERROR"

    todo_exec = await executor.execute("todo_write", {"todos": [{"content": "Task A", "status": "in_progress"}]})
    assert todo_exec["status"] == "success" and len(todo_exec["todos"]) == 1

    todo_uni = await unified_tool_registry.execute_tool(
        "todo_write", {"todos": [{"content": "Task B", "status": "completed"}]}
    )
    assert todo_uni["status"] == "success" and todo_uni["all_completed"] is True

    assert resolve_tool_capability("calculate_confluence", "TRADING") == ToolCapability.PURE_COMPUTE
    assert resolve_tool_capability("mcp_calculate_trade", "MCP") == ToolCapability.EXTERNAL_NET


@pytest.mark.asyncio
async def test_todo_write_standalone_and_executor_edge_branches() -> None:
    """Cover handle_todo_write branches: sync executor method, existing todo_state, and immutable context."""
    sync_exec = SimpleNamespace(_tool_todo_write=lambda p: {"sync": True, "todos": p.get("todos", [])})
    assert (await handle_todo_write({"todos": [1]}, executor=sync_exec))["sync"] is True
    bad_sync_exec = SimpleNamespace(_tool_todo_write=lambda _p: "unexpected_non_dict")
    assert (await handle_todo_write({"todos": [1]}, executor=bad_sync_exec))["status"] == "error"

    ctx_holder = SimpleNamespace()
    first = await handle_todo_write({"todos": [{"content": "Step 1", "status": "in_progress"}]}, context=ctx_holder)
    assert first["status"] == "success" and hasattr(ctx_holder, "todo_state")
    second = await handle_todo_write({"todos": [{"content": "Step 1", "status": "completed"}]}, context=ctx_holder)
    assert second["all_completed"] is True

    class _SlotsNoTodoState:
        __slots__ = ()

    slot_res = await handle_todo_write(
        {"todos": [{"content": "Frozen", "status": "pending"}]}, context=_SlotsNoTodoState()
    )
    assert slot_res["status"] == "success"


@pytest.mark.asyncio
async def test_schedule_pre_news_shield_dual_mode_unified(monkeypatch: pytest.MonkeyPatch) -> None:
    """schedule_pre_news_shield handles both explicit events list (with/without DB) and calendar triggers."""
    executor = ToolExecutor(session=None)
    win_res = await executor.execute(
        "schedule_pre_news_shield",
        {
            "events": [{"title": "NFP", "currency": "USD", "time_utc": "2025-01-10T13:30:00Z"}],
            "symbols": ["XAUUSD"],
        },
    )
    assert win_res["status"] == "success" and win_res["scheduled_count"] == 1

    err_res = await uah.handle_schedule_pre_news_shield({"events": []})
    assert err_res["status"] == "error"

    created_triggers: list[SimpleNamespace] = []

    class _FakeStore:
        async def create_price_alert_trigger(
            self, *, tx: object, condition_json: str, created_at: object
        ) -> SimpleNamespace:
            _ = tx, created_at
            trig = SimpleNamespace(id=len(created_triggers) + 1, trigger_type="price", condition_json=condition_json)
            created_triggers.append(trig)
            return trig

    monkeypatch.setattr(uah, "_store", lambda: _FakeStore())
    with patch.object(
        mt5_trader_toolkit,
        "handle_schedule_pre_news_shield",
        AsyncMock(
            return_value={
                "status": "success",
                "scheduled_count": 2,
                "windows": [
                    "bad-entry",
                    {
                        "title": "CPI",
                        "currency": "USD",
                        "event_utc": "2025-02-12T13:30:00+00:00",
                        "action_mode": "block_new_entries",
                        "affected_symbols": ["EURUSD"],
                    },
                ],
            }
        ),
    ):
        db_win = await uah.handle_schedule_pre_news_shield({"events": [{"title": "CPI"}]}, session=object())
    assert db_win["status"] == "success" and len(db_win["persisted_triggers"]) == 1
    assert created_triggers[0].trigger_type == "pre_news_shield"


@pytest.mark.asyncio
async def test_mcp_bridge_chat_deep_and_security_hardening(caplog: pytest.LogCaptureFixture) -> None:
    """MCP category loads cleanly for chat_deep, stays blocked for trading/subagents, and resists alias/deferred bypasses."""

    class _FakeMcpProc:
        name = "mt5"
        is_running = True

        async def ensure_started(self) -> bool:
            return True

        async def call_tool(self, remote_name: str, args: dict) -> dict:
            return {"ok": True, "remote": remote_name, "args": args}

    register_bridged_mcp_tools(
        "mt5",
        _FakeMcpProc(),
        [
            {"name": "get_deals", "description": "Read deals", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "place_order", "description": "Place order", "inputSchema": {"type": "object", "properties": {}}},
        ],
    )
    try:
        assert is_tool_blocked_for_non_admin("") is False
        assert is_tool_blocked_for_non_admin("mt5_place_order") is False
        assert is_tool_blocked_for_non_admin("mcp_mt5_place_order") is True

        with caplog.at_level(logging.WARNING):
            cat_payload = json.loads(await handle_load_tool_category(LoadToolCategoryInput(category="MCP")))
        assert cat_payload["status"] == "success"
        assert {"mcp_mt5_get_deals", "mcp_mt5_place_order"}.issubset(set(cat_payload["tools"]))

        deep_filtered = DynamicToolLoader.filter_loaded_tools_for_role("chat_deep", "MCP", cat_payload["schemas"])
        assert {"mcp_mt5_get_deals", "mcp_mt5_place_order"}.issubset({s["name"] for s in deep_filtered})
        assert not any("blocked from loading disallowed tool category 'MCP'" in r.message for r in caplog.records)

        for restricted_role in ("stage2_per_asset_primary", "specialist_technical", "adjudication_verifier"):
            assert DynamicToolLoader.filter_loaded_tools_for_role(restricted_role, "MCP", cat_payload["schemas"]) == []

        assert DynamicToolLoader.resolve_registered_tool_category("mcp_unregistered_custom") == "MCP"
        with patch(
            "monika.application.analysis.tools.unified_registry.unified_tool_registry.get_tool",
            side_effect=RuntimeError("boom"),
        ):
            assert DynamicToolLoader.resolve_registered_tool_category("mcp_err_custom") == "MCP"

        # Non-admin must not load or invoke mutating MCP even via alias
        non_admin_mcp = json.loads(
            await handle_load_tool_category(
                LoadToolCategoryInput(category="MCP"), context=SimpleNamespace(is_admin=False)
            )
        )
        assert "mcp_mt5_get_deals" in non_admin_mcp["tools"]
        assert "mcp_mt5_place_order" not in non_admin_mcp["tools"]

        non_admin_desc = json.loads(
            await handle_describe_tool(
                DescribeToolInput(tool_name="mcp_mt5_place_order"), context=SimpleNamespace(is_admin=False)
            )
        )
        assert non_admin_desc["blocked_by_rbac"] is True

        cl_non_admin = await category_loader.handle_load_tool_category(
            {"category": "MCP"}, executor=SimpleNamespace(is_admin=False)
        )
        assert any(s["name"] == "mcp_mt5_get_deals" for s in cl_non_admin)
        assert all(s["name"] != "mcp_mt5_place_order" for s in cl_non_admin)

        raw_exec = ToolExecutor(session=None)
        raw_exec.is_admin = False
        rbac_deferred = await execute_deferred_tool_call("mt5_place_order", {}, executor=raw_exec)
        assert rbac_deferred["status"] == "blocked_by_rbac"

        standalone_hitl = await execute_deferred_tool_call(
            "mt5_place_order", {}, executor=None, context=SimpleNamespace(is_admin=True)
        )
        assert standalone_hitl["status"] == "blocked_hitl_required"

        # Alias HITL interception in StreamingComponent._instrument_executor
        class _DummyChat(StreamingComponent):
            def __init__(self) -> None:
                self.is_admin = True
                self.settings: dict = {}
                self.tool_event_listener = None
                self.pending_created: list[SimpleNamespace] = []

            def _create_pending_action(self, payload: dict) -> SimpleNamespace:
                pa = SimpleNamespace(action_id=len(self.pending_created) + 1, **payload)
                self.pending_created.append(pa)
                return pa

        chat = _DummyChat()
        exec_admin = ToolExecutor(session=None)
        exec_admin.is_admin = True
        chat._instrument_executor(exec_admin)
        alias_hitl = await exec_admin.execute("mt5_place_order", {"symbol": "EURUSD"})
        assert alias_hitl["status"] == "pending_operator_approval" and alias_hitl["action_type"] == "mcp_write"

        # Full UnifiedAgentLoop E2E with chat_deep loading MCP & MT5_TOOLKIT then invoking both
        turn_n = {"i": 0}

        class _FakeLLM:
            model = "gemini-4-hydrogen"
            provider = "gemini"

            async def generate_content(self, **_kw: object) -> dict:
                turn_n["i"] += 1
                if turn_n["i"] == 1:
                    return {
                        "content": "",
                        "tool_calls": [
                            {"id": "c1", "name": "load_tool_category", "arguments": {"category": "MCP"}},
                            {"id": "c2", "name": "load_tool_category", "arguments": {"category": "MT5_TOOLKIT"}},
                        ],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 10},
                    }
                if turn_n["i"] == 2:
                    return {
                        "content": "",
                        "tool_calls": [
                            {"id": "c3", "name": "mcp_mt5_get_deals", "arguments": {}},
                            {
                                "id": "c4",
                                "name": "audit_mt5_execution_quality",
                                "arguments": {"deals": [{"symbol": "EURUSD", "profit": 25.0, "lots": 0.2}]},
                            },
                        ],
                        "usage": {"prompt_tokens": 80, "completion_tokens": 15},
                    }
                return {
                    "content": "Selesai.",
                    "tool_calls": [],
                    "usage": {"prompt_tokens": 90, "completion_tokens": 10},
                }

        base_tools = [
            unified_tool_registry.get_tool("load_tool_category").get_anthropic_schema(),
            unified_tool_registry.get_tool("describe_tool").get_anthropic_schema(),
        ]
        loop_exec = ToolExecutor(session=None)
        loop_exec.is_admin = True
        loop = UnifiedAgentLoop(
            llm_client=_FakeLLM(),
            tool_executor=loop_exec,
            domain_profile="chat",
            task_role="chat_deep",
            settings={"llm": {"freeze_cached_tool_array": False}},
            guard_context={"interactive_chat": True, "is_admin": True, "hitl_interceptor_active": False},
        )
        run_res = await loop.run_agent(
            system_prompt="Monika",
            user_message="Audit MT5 dan MCP",
            tools=base_tools,
            session=None,
            max_turns=4,
            require_approval=False,
        )
        assert run_res["success"] is True

        # Adversarial bypass checks on ToolSafetyPolicy.evaluate_fortress
        for bad_call in (
            ("invoke_deferred_tool", {"tool_name": "", "arguments": {}}),
            ("invoke_deferred_tool", {"tool_name": "get_market_quote", "arguments": "not-dict"}),
            ("invoke_deferred_tool", {"tool_name": "invoke_deferred_tool", "arguments": {}}),
            ("invoke_deferred_tool", {"tool_name": "functions.terminal", "arguments": {"command": "whoami"}}),
            ("invoke_deferred_tool", {"tool_name": "cron_manage", "arguments": {"action": "add"}}),
            ("invoke_deferred_tool", {"tool_name": "mcp_mt5_get_deals", "arguments": {}}),
        ):
            blk = await ToolSafetyPolicy.evaluate_fortress(
                call_id="sec1",
                tool_name=bad_call[0],
                arguments=bad_call[1],
                effective_approval_cb=None,
                effective_require_approval=False,
                session_id="s_sec",
                guard_context={},
                task_role="specialist_technical",
                domain_profile="subagent",
                resolve_tool_category_fn=DynamicToolLoader.resolve_registered_tool_category,
            )
            assert blk is not None and blk.is_error and blk.name == bad_call[0]

        non_adm_blk = await ToolSafetyPolicy.evaluate_fortress(
            call_id="sec2",
            tool_name="invoke_deferred_tool",
            arguments={"tool_name": "mt5_place_order", "arguments": {}},
            effective_approval_cb=None,
            effective_require_approval=None,
            session_id="s_sec2",
            guard_context={"interactive_chat": True, "is_admin": False},
            task_role="chat_deep",
            domain_profile="chat",
            resolve_tool_category_fn=DynamicToolLoader.resolve_registered_tool_category,
        )
        assert non_adm_blk is not None and non_adm_blk.error_code == "ROLE_CAPABILITY_DENIED"

        # Allowed deferred tool passes evaluate_fortress (returns None) & alias evaluate_gate preserves raw name
        ok_def = await ToolSafetyPolicy.evaluate_fortress(
            call_id="sec3",
            tool_name="invoke_deferred_tool",
            arguments={"tool_name": "get_market_quote", "arguments": {"symbol": "EURUSD"}},
            effective_approval_cb=None,
            effective_require_approval=False,
            session_id="s_sec3",
            guard_context={},
            task_role="specialist_technical",
            domain_profile="subagent",
            resolve_tool_category_fn=DynamicToolLoader.resolve_registered_tool_category,
        )
        assert ok_def is None

        alias_gate_blk = await ToolSafetyPolicy.evaluate_fortress(
            call_id="sec4",
            tool_name="run_terminal_command",
            arguments={"command": "touch x.txt"},
            effective_approval_cb=lambda *_a: False,
            effective_require_approval=True,
            session_id="s_sec4",
            guard_context={},
            task_role="chat_deep",
            domain_profile="chat",
            resolve_tool_category_fn=DynamicToolLoader.resolve_registered_tool_category,
        )
        assert alias_gate_blk is not None and alias_gate_blk.error_code == "APPROVAL_REQUIRED"
        assert alias_gate_blk.name == "run_terminal_command"
    finally:
        default_tool_registry.unregister("mcp_mt5_get_deals")
        default_tool_registry.unregister("mcp_mt5_place_order")


@pytest.mark.asyncio
async def test_registry_sync_warning_and_startup_probe_unbound_bridge(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Cover ToolRegistry decorator sync, duplicate class warning, resolve_name namespaces, and startup unbound detection."""
    reg = ToolRegistry()

    class _H1(ToolHandler):
        async def execute(self, args: dict, session: object, executor: object = None, **kw: object) -> dict:
            return {"v": 1}

    reg.register(
        _H1,
        name="dup_test_tool",
        aliases=["dt1"],
        category="TECHNICAL",
        parallel_safe=True,
        protected=True,
        is_concurrency_safe=True,
        output_schema={"type": "object"},
    )
    assert _H1.name == "dup_test_tool" and _H1.category == "TECHNICAL" and _H1.protected is True

    with caplog.at_level(logging.WARNING):

        class _H2(ToolHandler):
            async def execute(self, args: dict, session: object, executor: object = None, **kw: object) -> dict:
                return {"v": 2}

        reg.register(_H2, name="dup_test_tool", category="TECHNICAL", parallel_safe=True)

    assert any("Duplicate handler registration" in r.message for r in caplog.records)

    assert unified_tool_registry.resolve_name("tools.get_market_quote()") == "get_market_quote"
    assert unified_tool_registry.resolve_name("tools.") == ""

    # Verify _startup_runtime_probes catches DTR tool whose unified_tool_registry bridge fails (unbound)
    class _Tx:
        async def __aenter__(self) -> object:
            return None

        async def __aexit__(self, *_a: object) -> bool:
            return False

    fake_store = SimpleNamespace(
        open_direct_tx=lambda: _Tx(),
        verify_order_block_model_available=lambda: (True, ""),
        probe_dxy_data_table=AsyncMock(),
    )
    monkeypatch.setattr("monika.application.bootstrap.resolve_port", lambda *_a, **_kw: fake_store)
    monkeypatch.setattr(
        "monika.application.analysis.tools.tools_definitions.ALL_TOOLS",
        [{"name": "dtr_broken_bridge_t"}],
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.tool_executor.ToolExecutor",
        lambda *_a, **_kw: SimpleNamespace(),
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.registry.default_tool_registry.get",
        lambda n: object() if n == "dtr_broken_bridge_t" else None,
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.registry.default_tool_registry._handler_classes",
        {"dtr_broken_bridge_t": _H1},
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry._tools",
        {},
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry._aliases",
        {},
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry.get_tool",
        lambda n: SimpleNamespace(handler=SimpleNamespace(_is_unbound_schema_handler=True)),
    )
    ok_probe, _ = await _startup_runtime_probes.check_tool_handlers(SimpleNamespace(settings={}, db_engine=None))
    assert ok_probe is False


@pytest.mark.asyncio
async def test_remaining_branch_coverage_for_modified_modules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover remaining conditional branches across registry, schema views, safety policy, streaming, todo, and alerts."""
    from pydantic import BaseModel

    from monika.application.analysis.tools.unified_registry import UnifiedToolRegistry

    # 1. registry.py: register class with class-level name (name=None param)
    reg = ToolRegistry()

    class _NamedCls(ToolHandler):
        name = "cls_named_tool"

        async def execute(self, args: dict, session: object, executor: object = None, **kw: object) -> dict:
            return {"ok": True}

    reg.register(_NamedCls)
    assert "cls_named_tool" in reg._handler_classes

    # 2. _registry_schema_views.py: register_tool_entry with explicit description + input_model (329->334)
    class _InM(BaseModel):
        x: int = 1

    u_reg = UnifiedToolRegistry(load_builtins_on_demand=False)
    e_m = u_reg.register_tool("m_tool", "CORE", lambda p: p, input_model=_InM, description="Explicit desc")
    assert e_m.description == "Explicit desc"

    # 3. _registry_schema_views.py: get_unbound_schema_tools_impl with load_builtins_on_demand=True (lines 405, 408)
    u_lazy = UnifiedToolRegistry(load_builtins_on_demand=True)
    u_lazy._builtins_loaded = True
    unbound_h = u_lazy._make_fail_closed_or_executor_handler("t_already_unbound", "test")
    u_lazy.register_tool("t_already_unbound", "GENERAL", unbound_h)
    fake_dtr = SimpleNamespace(list_tools=lambda include_unified=False: ["t_already_unbound", "t_missing_bridge"])
    with patch("monika.application.analysis.tools.registry.default_tool_registry", fake_dtr):
        with patch.object(u_lazy, "get_tool", return_value=None):
            assert u_lazy.get_unbound_schema_tools() == ["t_already_unbound", "t_missing_bridge"]

    # 4. todo_tool.py: async _tool_todo_write via handle_todo_write (line 142)
    res_async_todo = await handle_todo_write(
        {"todos": [{"content": "Async todo", "status": "in_progress"}]},
        executor=ToolExecutor(None),
    )
    assert res_async_todo["status"] == "success"

    # 5. _user_alert_helpers.py: trigger without trigger_type attr (129->131)
    class _NoAttrStore:
        async def create_price_alert_trigger(
            self, *, tx: object, condition_json: str, created_at: object
        ) -> SimpleNamespace:
            _ = tx, condition_json, created_at
            return SimpleNamespace(id=77)

    monkeypatch.setattr(uah, "_store", lambda: _NoAttrStore())
    no_attr_res = await uah.handle_schedule_pre_news_shield(
        {"events": [{"title": "CPI", "currency": "USD", "time_utc": "2025-02-12T13:30:00Z"}]},
        session=object(),
    )
    assert no_attr_res["status"] == "success" and no_attr_res["persisted_triggers"][0]["trigger_id"] == 77

    # 6. tool_safety_policy.py: empty tool_name fails closed (EMPTY_TOOL_NAME), unknown unmapped tool (250->253),
    #    non-admin safe deferred tool (290->298), hitl_interceptor_active with non-HITL tool (480->483)
    empty_blk = await ToolSafetyPolicy.evaluate_fortress(
        call_id="b1",
        tool_name="",
        arguments={},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="sb1",
        guard_context={},
        task_role="chat_deep",
        domain_profile="chat",
        resolve_tool_category_fn=DynamicToolLoader.resolve_registered_tool_category,
    )
    assert empty_blk is not None and empty_blk.error_code == "EMPTY_TOOL_NAME"

    unmapped_ok = await ToolSafetyPolicy.evaluate_fortress(
        call_id="b1b",
        tool_name="custom_unmapped_ro_tool",
        arguments={},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="sb1b",
        guard_context={},
        task_role="chat_deep",
        domain_profile="chat",
        resolve_tool_category_fn=DynamicToolLoader.resolve_registered_tool_category,
    )
    assert unmapped_ok is None

    safe_non_adm = await ToolSafetyPolicy.evaluate_fortress(
        call_id="b2",
        tool_name="invoke_deferred_tool",
        arguments={"tool_name": "get_market_quote", "arguments": {"symbol": "EURUSD"}},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="sb2",
        guard_context={"interactive_chat": True, "is_admin": False},
        task_role="chat_deep",
        domain_profile="chat",
        resolve_tool_category_fn=DynamicToolLoader.resolve_registered_tool_category,
    )
    assert safe_non_adm is None

    hitl_read_ok = await ToolSafetyPolicy.evaluate_fortress(
        call_id="b3",
        tool_name="get_market_quote",
        arguments={"symbol": "EURUSD"},
        effective_approval_cb=None,
        effective_require_approval=None,
        session_id="sb3",
        guard_context={"interactive_chat": True, "hitl_interceptor_active": True},
        task_role="chat_deep",
        domain_profile="chat",
        resolve_tool_category_fn=DynamicToolLoader.resolve_registered_tool_category,
    )
    assert hitl_read_ok is None

    # 7. streaming.py: empty tool_name (61->65)
    class _DummyChatEmpty(StreamingComponent):
        def __init__(self) -> None:
            self.is_admin = True
            self.settings: dict = {}
            self.tool_event_listener = None

    exec_s = SimpleNamespace(execute=AsyncMock(return_value={"status": "ok"}))
    _DummyChatEmpty()._instrument_executor(exec_s)
    assert await exec_s.execute("", {}) == {"status": "ok"}

    # 8. tool_search_tools.py: complete branch coverage across non-admin, cron, executor, DTR fallback, invoke wrapper
    assert is_tool_blocked_for_non_admin("") is False
    assert is_tool_blocked_for_non_admin("terminal") is True

    search_non_admin = await handle_tool_search(
        ToolSearchInput(query="database", limit=5),
        context=SimpleNamespace(is_admin=False),
    )
    assert "query_database_sql" not in search_non_admin

    desc_non_admin_ok = json.loads(
        await handle_describe_tool(
            DescribeToolInput(tool_name="get_market_quote"),
            context=SimpleNamespace(is_admin=False),
        )
    )
    assert desc_non_admin_ok["status"] == "success"

    from monika.application.analysis.tools import tool_registry as tr_mod

    with (
        patch.object(unified_tool_registry, "get_tool", return_value=None),
        patch.object(
            tr_mod.default_registry,
            "describe_tool",
            return_value={"name": "dtr_only_sample", "description": "DTR fallback", "input_schema": {}},
        ),
    ):
        desc_dtr = json.loads(
            await handle_describe_tool(
                DescribeToolInput(tool_name="dtr_only_sample"),
                context=SimpleNamespace(is_admin=True),
            )
        )
        assert desc_dtr["status"] == "success" and desc_dtr["name"] == "dtr_only_sample"

    from monika.application.analysis.tools.domain import tool_search_tools as tst_mod

    with (
        patch.object(
            tst_mod,
            "get_tool_search_engine",
            return_value=SimpleNamespace(load_category=lambda _c: ["restart_mt5_service"]),
        ),
        patch.object(tr_mod.ProgressiveToolRegistry, "load_category", return_value=[]),
    ):
        cat_blocked = json.loads(
            await handle_load_tool_category(
                LoadToolCategoryInput(category="SYSTEM"),
                context=SimpleNamespace(is_admin=False),
            )
        )
        assert cat_blocked["blocked_by_rbac"] is True and cat_blocked["loaded_count"] == 0

    assert (await execute_deferred_tool_call("", {}))["error_type"] == "InvalidDeferredTarget"
    assert (await execute_deferred_tool_call("invoke_deferred_tool", {}))["error_type"] == "RecursiveDeferredDispatch"

    cron_ctx = SimpleNamespace(autonomous_cron=True, is_admin=True)
    cron_blk = await execute_deferred_tool_call("apply_file_patch", {}, context=cron_ctx)
    assert cron_blk["status"] == "blocked_by_cron_policy"

    non_admin_safe_exec = await execute_deferred_tool_call(
        "calculate_position_size",
        {"account_balance": 10000, "risk_percent": 1.0, "stop_loss_pips": 50, "symbol": "EURUSD"},
        context=SimpleNamespace(is_admin=False),
    )
    assert non_admin_safe_exec.get("status") != "blocked_by_rbac"

    exec_scalar = SimpleNamespace(
        is_admin=True,
        _normalize_tool_name=lambda n: n,
        execute=AsyncMock(return_value="scalar_ok"),
    )
    assert await execute_deferred_tool_call("get_market_quote", {"symbol": "EURUSD"}, executor=exec_scalar) == {
        "status": "success",
        "result": "scalar_ok",
    }

    assert (await execute_deferred_tool_call("nonexistent_deferred_xyz", {}))["error_type"] == "ToolNotFound"

    real_deferred_calc = await execute_deferred_tool_call(
        "calculate_position_size",
        {"account_balance": 10000, "risk_percent": 1.0, "stop_loss_pips": 50, "symbol": "EURUSD"},
        context=cron_ctx,
    )
    assert real_deferred_calc["status"] in ("success", "error") or "lot_size" in str(real_deferred_calc)

    with patch.object(unified_tool_registry, "execute_tool", AsyncMock(return_value="plain_text_result")):
        wrapped_res = await execute_deferred_tool_call(
            "get_market_quote",
            {"symbol": "EURUSD"},
            context=SimpleNamespace(is_admin=True),
        )
        assert wrapped_res == {"status": "success", "result": "plain_text_result"}

    wrapped_json = json.loads(
        await handle_invoke_deferred_tool(InvokeDeferredToolInput(tool_name="nonexistent_deferred_xyz", arguments={}))
    )
    assert wrapped_json["error_type"] == "ToolNotFound"
