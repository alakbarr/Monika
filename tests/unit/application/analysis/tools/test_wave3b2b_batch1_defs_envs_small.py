"""Wave 3B-2b Batch 1: 100% statement + branch coverage for definitions, environments, and core small modules."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.application.analysis.tools import composite_tools
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.definitions import base as defs_base
from monika.application.analysis.tools.definitions import groups as defs_groups
from monika.application.analysis.tools.definitions import trading as defs_trading
from monika.application.analysis.tools.environments import tier2_kernel, tier3_docker
from monika.application.analysis.tools.mcp_bridge import McpBridgeHandler, register_bridged_mcp_tools
from monika.application.analysis.tools.session_scope import (
    DEFAULT_TOOL_SESSION_ID,
    bind_tool_session_id,
    bind_workspace_cwd,
    get_active_workspace_cwd,
    get_or_create_session_slot,
    reset_tool_session_id,
    reset_workspace_cwd,
    resolve_tool_session_id,
    resolve_workspace_path,
)
from monika.application.analysis.tools.tool_presentation import (
    DiffCard,
    TerminalCard,
    build_presentation_card,
    serialize_card_json,
    wrap_presentation_card,
)
from monika.application.analysis.tools.tool_search_engine import ToolSearchEngine
from monika.core.security.terminal_guard import CommandSecurityViolationError


# ---------------------------------------------------------------------------
# definitions/base.py, definitions/groups.py, definitions/trading.py
# ---------------------------------------------------------------------------


def test_definitions_base_minify_and_strict():
    long_desc = "A" * 620
    long_prop_desc = "B" * 470
    tools = [
        "not_a_dict",
        {
            "name": "custom_tool",
            "description": "First   sentence.  Second sentence.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "p1": {"type": "string", "description": long_prop_desc},
                    "p2": {"type": "integer", "description": ""},
                    "p3": "non_dict_prop",
                },
                "required": ["p1"],
            },
        },
        {
            "name": "long_no_period",
            "description": long_desc,
            "input_schema": "not_a_dict",
        },
        {
            "name": "submit_asset_analysis",
            "description": long_desc,
            "input_schema": {"type": "object", "properties": "not_dict"},
        },
        {
            "name": "no_sentence_end",
            "description": "Only one. part",
            "input_schema": {"type": "object", "properties": {"a": {"type": "string", "description": "short"}}},
        },
        {
            "name": "empty_desc",
            "description": "",
        },
    ]

    minified = defs_base.minify_tool_definitions(tools)
    assert len(minified) == 5
    assert minified[0]["description"] == "First sentence."
    assert minified[0]["input_schema"]["properties"]["p1"]["description"].endswith("...")
    assert len(minified[0]["input_schema"]["properties"]["p1"]["description"]) == 450
    assert minified[0]["input_schema"]["properties"]["p3"] == "non_dict_prop"
    assert minified[1]["description"].endswith("...")
    assert len(minified[1]["description"]) == 600
    assert minified[2]["description"] == long_desc
    assert minified[3]["description"] == "Only one."

    # Exercise branch where stripped first sentence already ends with '.' and short description without '. '
    res_dot = defs_base.minify_tool_definitions(
        [
            {"name": "x", "description": "Hello.. world"},
            {"name": "short_plain", "description": "Short plain description"},
        ]
    )
    assert res_dot[0]["description"] == "Hello."
    assert res_dot[1]["description"] == "Short plain description"

    strict = defs_base.make_strict_tool_definitions(
        [
            "skip_me",
            {"name": "t1", "input_schema": {"type": "object", "properties": {"a": {}, "b": {}}}},
            {"name": "t2", "input_schema": {"type": "object", "properties": "invalid"}},
            {"name": "t3", "input_schema": "not_a_dict"},
        ]
    )
    assert len(strict) == 3
    assert strict[0]["input_schema"]["additionalProperties"] is False
    assert strict[0]["input_schema"]["required"] == ["a", "b"]
    assert strict[1]["input_schema"]["additionalProperties"] is False


def test_definitions_groups_and_trading_helpers():
    target = [{"name": "a", "description": "orig"}]
    nameless = {"description": "anon"}
    defs_groups._extend_unique(
        target,
        [{"name": "a", "description": "changed_copy"}, {"name": "b"}, nameless, nameless],
    )
    assert [t.get("name") for t in target] == ["a", "b", None]
    assert target[0]["description"] == "orig"
    assert defs_groups._schema_name("not_dict") == ""

    # _sync_unified_interactive_tools: missing tool + new tool + ALL_TOOLS sync + empty + non-list + exception path
    from monika.application.analysis.tools.unified_registry import UnifiedToolRegistry

    fake_entry = MagicMock()
    fake_entry.get_anthropic_schema.return_value = {"name": "apply_file_patch", "description": "patch"}
    fake_reg = MagicMock()
    fake_reg._ensure_builtins_loaded = MagicMock()
    fake_reg.get_tool.side_effect = lambda name: fake_entry if name == "apply_file_patch" else None

    orig_op = list(defs_groups.OPERATOR_INTERACTIVE_TOOLS)
    orig_all = list(defs_groups.ALL_TOOLS)
    try:
        defs_groups.OPERATOR_INTERACTIVE_TOOLS[:] = [{"name": "search_files"}]
        defs_groups.ALL_TOOLS[:] = [{"name": "search_files"}]
        with patch("monika.application.analysis.tools.unified_registry.unified_tool_registry", fake_reg):
            appended = defs_groups._sync_unified_interactive_tools()
            assert len(appended) == 1
            assert appended[0]["name"] == "apply_file_patch"
            assert any(t.get("name") == "apply_file_patch" for t in defs_groups.ALL_TOOLS)

            # Empty appended branch when already synced
            assert defs_groups._sync_unified_interactive_tools() == []

            # ALL_TOOLS name-based deduplication when dict content differs from synced schema
            defs_groups.OPERATOR_INTERACTIVE_TOOLS[:] = [{"name": "search_files"}]
            defs_groups.ALL_TOOLS[:] = [
                {"name": "search_files"},
                {"name": "apply_file_patch", "description": "static"},
            ]
            appended_existing_name = defs_groups._sync_unified_interactive_tools()
            assert len(appended_existing_name) == 1
            assert [t["name"] for t in defs_groups.ALL_TOOLS] == ["search_files", "apply_file_patch"]
            assert defs_groups.ALL_TOOLS[1]["description"] == "static"

            # Non-list ALL_TOOLS branch when appended is non-empty
            defs_groups.OPERATOR_INTERACTIVE_TOOLS[:] = [{"name": "search_files"}]
            with patch.object(defs_groups, "ALL_TOOLS", None):
                appended_nonlist = defs_groups._sync_unified_interactive_tools()
                assert len(appended_nonlist) == 1

        fake_reg._ensure_builtins_loaded.side_effect = RuntimeError("boom")
        with patch("monika.application.analysis.tools.unified_registry.unified_tool_registry", fake_reg):
            assert defs_groups._sync_unified_interactive_tools() == []
    finally:
        defs_groups.OPERATOR_INTERACTIVE_TOOLS[:] = orig_op
        defs_groups.ALL_TOOLS[:] = orig_all

    # UnifiedToolRegistry post-domain hook lifecycle (empty, idempotent registration, single execution)
    hook_reg = UnifiedToolRegistry()
    hook_reg.run_post_domain_hooks()
    hook_spy = MagicMock()
    hook_reg.register_post_domain_hook(hook_spy)
    hook_reg.register_post_domain_hook(hook_spy)
    hook_reg.run_post_domain_hooks()
    hook_spy.assert_called_once()

    deduped = defs_groups._deduplicate_tool_schemas(
        [
            "not_dict",
            {"name": "dup"},
            {"name": "dup"},
            {"function": {"name": "fn_tool"}},
            {"description": "nameless"},
        ]
    )
    assert len(deduped) == 3

    # trading._apply_asset_analysis_descriptions with missing keys
    partial_schema = {"properties": {"adopted_bracket": {}}}
    defs_trading._apply_asset_analysis_descriptions(partial_schema)
    assert "description" in partial_schema["properties"]["adopted_bracket"]


# ---------------------------------------------------------------------------
# base_handler.py & mcp_bridge.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_base_handler_and_mcp_bridge():
    class ConcreteHandler(ToolHandler):
        async def execute(self, args, session=None, executor=None, **kwargs):
            return {"args": args, "session": session}

    h = ConcreteHandler({"k": "v"})
    assert h.settings == {"k": "v"}
    res = await h({"a": 1}, session="s1")
    assert res == {"args": {"a": 1}, "session": "s1"}

    server = SimpleNamespace(
        name="srv",
        is_running=False,
        ensure_started=AsyncMock(return_value=False),
        call_tool=AsyncMock(return_value="ok"),
    )
    bridge = McpBridgeHandler(server, "remote", "local")
    err_res = await bridge.execute({"x": 1})
    assert "error" in err_res

    server.is_running = False
    server.ensure_started = AsyncMock(return_value=True)
    ok_res = await bridge.execute({"x": 2})
    assert ok_res == "ok"

    # register_bridged_mcp_tools: blank tool name skipped + unified_registry exception logged
    with (
        patch("monika.application.analysis.tools.mcp_bridge.default_tool_registry") as mock_def,
        patch("monika.application.analysis.tools.mcp_bridge.unified_tool_registry") as mock_uni,
    ):
        mock_uni.register_tool.side_effect = RuntimeError("uni fail")
        register_bridged_mcp_tools(
            "srv",
            server,
            [{"name": ""}, {"name": "ping", "description": "desc", "parameters": {"type": "object"}}],
        )
        mock_def.register.assert_called_once()


# ---------------------------------------------------------------------------
# session_scope.py
# ---------------------------------------------------------------------------


def test_session_scope_full():
    from collections import OrderedDict
    import threading

    # get_active_workspace_cwd
    assert get_active_workspace_cwd({"workspace_cwd": " C:/work "}) == "C:/work"
    assert get_active_workspace_cwd(SimpleNamespace(cwd=" D:/cwd ")) == "D:/cwd"
    tok_cwd = bind_workspace_cwd(" E:/bound ")
    try:
        assert get_active_workspace_cwd(SimpleNamespace()) == "E:/bound"
        assert resolve_workspace_path("sub/file.txt") == os.path.normpath("E:/bound/sub/file.txt")
    finally:
        reset_workspace_cwd(tok_cwd)

    assert resolve_workspace_path("") == ""
    assert resolve_workspace_path(str(Path.cwd() / "abs.txt")) == str(Path.cwd() / "abs.txt")
    assert resolve_workspace_path("rel/file.txt") == "rel/file.txt"

    # resolve_tool_session_id
    assert resolve_tool_session_id(session_id=" s1 ") == "s1"
    assert resolve_tool_session_id(context={"session_id": " s2 "}) == "s2"
    assert resolve_tool_session_id(context=SimpleNamespace(session_id=" s3 ")) == "s3"
    tok_sid = bind_tool_session_id(" s4 ")
    try:
        assert resolve_tool_session_id(context={}) == "s4"
    finally:
        reset_tool_session_id(tok_sid)
    assert resolve_tool_session_id() == DEFAULT_TOOL_SESSION_ID

    # get_or_create_session_slot: default slot, existing hit, eviction, DEFAULT_TOOL_SESSION_ID skip, lock
    stores: OrderedDict[str, str] = OrderedDict()
    assert get_or_create_session_slot(stores, "def", lambda: "new") == "def"

    stores[DEFAULT_TOOL_SESSION_ID] = "def"
    stores["s1"] = "v1"
    lock = threading.Lock()
    assert get_or_create_session_slot(stores, "def", lambda: "x", session_id="s1", max_sessions=2, lock=lock) == "v1"
    assert get_or_create_session_slot(stores, "def", lambda: "v2", session_id="s2", max_sessions=2) == "v2"
    assert "s1" not in stores

    # When only DEFAULT_TOOL_SESSION_ID is in stores and max_sessions=1
    only_def: OrderedDict[str, str] = OrderedDict({DEFAULT_TOOL_SESSION_ID: "def"})
    assert get_or_create_session_slot(only_def, "def", lambda: "v3", session_id="s3", max_sessions=1) == "v3"


# ---------------------------------------------------------------------------
# tool_presentation.py
# ---------------------------------------------------------------------------


def test_tool_presentation():
    card = TerminalCard(title="t", command="echo hi", output="hi", exit_code=0)
    serialized = serialize_card_json(card)
    assert '"card_type": "terminal"' in serialized
    assert wrap_presentation_card(DiffCard(title="d", path="a.py", status="modified"))["card_type"] == "diff"

    assert build_presentation_card("bash", {"command": "ls"}, "ok").exit_code == 0
    assert build_presentation_card("read_file", {"path": "a.py"}, "l1\nl2").total_lines == 2
    assert (
        build_presentation_card("write_file", {"path": "a.py", "allow_overwrite": False, "content": "x"}, "ok").status
        == "created"
    )
    assert build_presentation_card("grep_search", {"query": "foo"}, "a\nb").total_matches == 2
    assert build_presentation_card("web_search", {"query": "usd"}, "summary").status_code == 200
    assert build_presentation_card("unknown_tool", {}, "res") is None


# ---------------------------------------------------------------------------
# tool_search_engine.py
# ---------------------------------------------------------------------------


def test_tool_search_engine_full():
    engine = ToolSearchEngine(token_budget=100)
    engine.register_tool("get_alpha", "Fetch alpha metrics", {"type": "object"}, category="MARKET", is_pinned=True)
    engine.register_tool("get_beta", "Beta analysis helper", {"type": "object"}, category="MACRO")
    engine.register_tool("get_gamma", "Gamma wave tool", {"type": "object"}, category="MACRO")

    # Category filter skip + token match + fuzzy match + low score excluded
    res = engine.search_tools("alpha xyz", category="MARKET")
    assert [r["name"] for r in res] == ["get_alpha"]
    fuzzy = engine.search_tools("get_bta", category="MACRO")
    assert any(r["name"] == "get_beta" for r in fuzzy)
    assert engine.search_tools("zzzzzzzzzz") == []

    # describe_tool missing & present
    assert engine.describe_tool("missing") is None
    assert engine.describe_tool("get_beta")["name"] == "get_beta"

    # load_category
    loaded = engine.load_category("MACRO")
    assert set(loaded) == {"get_beta", "get_gamma"}

    # get_active_tool_schemas with orphan active name
    engine._active_tools.add("ghost_tool")
    schemas = engine.get_active_tool_schemas()
    assert len(schemas) == 3

    # materialize_tools_for_query: already active + budget exceeded + within budget + missing _tools record
    engine_small = ToolSearchEngine(token_budget=5)
    engine_small.register_tool("alpha_tool", "alpha description", {})
    assert engine_small.materialize_tools_for_query("alpha") == ["alpha_tool"]
    engine_small.register_tool("alpha_two", "alpha second", {})
    assert engine_small.materialize_tools_for_query("alpha") == []

    engine_big = ToolSearchEngine(token_budget=50000)
    engine_big.register_tool("alpha_one", "alpha", {}, is_pinned=True)
    engine_big.register_tool("alpha_two", "alpha", {})
    with patch.object(
        engine_big, "search_tools", return_value=[{"name": "alpha_one"}, {"name": "alpha_two"}, {"name": "ghost"}]
    ):
        activated = engine_big.materialize_tools_for_query("alpha")
        assert activated == ["alpha_two", "ghost"]

    # execute_progressive_tool: missing, executor.execute_tool, callable executor, no executor
    assert engine.execute_progressive_tool("unknown", {})["success"] is False
    exec_obj = SimpleNamespace(execute_tool=lambda n, a: f"obj:{n}:{a}")
    assert engine.execute_progressive_tool("get_alpha", {"x": 1}, executor=exec_obj) == "obj:get_alpha:{'x': 1}"
    assert engine.execute_progressive_tool("get_alpha", {"x": 2}, executor=lambda n, a: f"fn:{n}") == "fn:get_alpha"
    assert engine.execute_progressive_tool("get_alpha", {}, executor=object())["status"] == "activated"

    # from_unified_registry
    fake_reg = SimpleNamespace(
        list_tools=lambda only_available=False: [
            SimpleNamespace(
                name="t1",
                description="d1",
                get_parameters_schema=lambda: {"type": "object"},
                category="GENERAL",
                is_pinned=False,
                tags=["tag"],
            )
        ]
    )
    eng = ToolSearchEngine.from_unified_registry(fake_reg)
    assert "t1" in eng._tools


# ---------------------------------------------------------------------------
# composite_tools.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_composite_tools_full():
    # _collect_failed_bundle_subtools & _record_bundle_tools
    nested = {
        "_meta": {"error": "ignored"},
        "spot_quotes": {"EURUSD": 1.1},
        "D1": {"technical_indicators": {"error": "fail"}},
        "vix": {"status": "error"},
    }
    failed = composite_tools._collect_failed_bundle_subtools(nested)
    assert "get_technical_indicators" in failed
    assert "get_vix" in failed

    composite_tools._record_bundle_tools(None, "get_macro_rates")
    ex_plain = SimpleNamespace(called_tools=set())
    composite_tools._record_bundle_tools(ex_plain, "get_macro_rates", results=None)
    assert "get_macro_rates" in ex_plain.called_tools

    # All constituent subtools fail -> bundle name not added
    ex_all_fail = SimpleNamespace(called_tools=set())
    composite_tools._record_bundle_tools(
        ex_all_fail,
        "get_crypto_context",
        results={
            "funding_rate": {"error": "e"},
            "stablecoin_liquidity": {"error": "e"},
            "fear_greed": {"error": "e"},
            "price_history": {"error": "e"},
            "technical_indicators": {"error": "e"},
        },
    )
    assert "get_crypto_context" not in ex_all_fail.called_tools

    # _run_tasks_gather exception + unawaited coroutine cleanup
    async def _boom():
        raise ValueError("task boom")

    async def _never():
        await asyncio.sleep(0)
        return "ok"

    unawaited = _never()
    res_gather = await composite_tools._run_tasks_gather({"bad": _boom(), "un": unawaited})
    # Note: _never was awaited inside loop; test cleanup on cancellation/exception in loop
    assert "task boom" in res_gather["bad"]["error"]

    # Force cleanup branch for an unawaited coroutine when loop raises BaseException
    unawaited2 = _never()
    with pytest.raises(KeyboardInterrupt):

        async def _kb():
            raise KeyboardInterrupt()

        await composite_tools._run_tasks_gather({"kb": _kb(), "pending": unawaited2})

    # Execute all composite bundles with mocked executor
    class MockExec:
        def __init__(self):
            self.called_tools = set()
            self.calls = []

        async def execute(self, name, args):
            self.calls.append((name, args))
            if name == "get_market_quote":
                sym = args.get("symbol")
                if sym == "EURUSD":
                    return {"price": "bad_float"}
                if sym == "GBPUSD":
                    return {"price": 1.25}
                return "not_a_dict"
            return {"ok": True}

    ex = MockExec()
    await composite_tools.execute_macro_rates(ex)
    sent = await composite_tools.execute_macro_sentiment(ex)
    assert sent["spot_quotes"]["GBPUSD"] == 1.25
    await composite_tools.execute_macro_events(ex)
    await composite_tools.execute_crypto_context(ex)
    await composite_tools.execute_portfolio_state(ex)
    await composite_tools.execute_market_context(ex, "EURUSD")
    await composite_tools.execute_technical_analysis(ex, "EURUSD")
    await composite_tools.execute_technical_analysis(ex, "EURUSD", timeframes=["M15"])
    await composite_tools.execute_price_data(ex, "EURUSD", direction="buy", entry_price=1.1)
    await composite_tools.execute_institutional_data(ex, "BTCUSD", cot_code="BTC")
    await composite_tools.execute_institutional_data(ex, "EURUSD")
    await composite_tools.execute_institutional_data(ex, "XAUUSD")


# ---------------------------------------------------------------------------
# environments/tier2_kernel.py & environments/tier3_docker.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tier2_kernel_full(tmp_path, monkeypatch):
    env = tier2_kernel.Tier2HostKernelEnvironment(safe_work_dir=tmp_path)
    assert env.is_available() is True

    prep = env._prepare_sanitized_env({"MY_VAR": "1", "API_KEY": "secret", "LD_PRELOAD": "evil"})
    assert prep["MY_VAR"] == "1"
    assert "API_KEY" not in prep

    # Security violation
    with patch(
        "monika.application.analysis.tools.environments.tier2_kernel.validate_command",
        side_effect=CommandSecurityViolationError("blocked"),
    ):
        sec_out = await env.run_command("rm -rf /")
    assert sec_out.exit_code == 126

    # Path security violation
    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", side_effect=subprocess.TimeoutExpired("cmd", 1.0)),
    ):
        none_child_to = await env.run_command("sleep 1", timeout_seconds=1.0)
    assert none_child_to.is_timeout is True

    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch(
            "monika.application.analysis.tools.environments.tier2_kernel.sanitize_path",
            side_effect=ValueError("bad path"),
        ),
    ):
        path_out = await env.run_command("echo hi", cwd="C:/Windows/System32")
    assert "Path Security Violation" in path_out.stderr

    # Success path via mocked Popen (win32)
    fake_proc = MagicMock(pid=1234, returncode=0)
    fake_proc.communicate.return_value = (b"hello\n", b"")
    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", side_effect=subprocess.TimeoutExpired("cmd", 1.0)),
    ):
        none_child_to = await env.run_command("sleep 1", timeout_seconds=1.0)
    assert none_child_to.is_timeout is True

    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", return_value=fake_proc),
    ):
        ok_out = await env.run_command("echo hello")
    assert ok_out.exit_code == 0
    assert "hello" in ok_out.stdout

    # Timeout path on win32 with taskkill & communicate raising
    fake_proc_to = MagicMock(pid=5678, returncode=-1)
    fake_proc_to.communicate.side_effect = [
        subprocess.TimeoutExpired("cmd", 1.0, output=b"partial", stderr=b""),
        RuntimeError("comm fail"),
    ]
    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", side_effect=subprocess.TimeoutExpired("cmd", 1.0)),
    ):
        none_child_to = await env.run_command("sleep 1", timeout_seconds=1.0)
    assert none_child_to.is_timeout is True

    with (
        monkeypatch.context() as mp_win,
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", return_value=fake_proc_to),
        patch("subprocess.run"),
    ):
        mp_win.setattr(sys, "platform", "win32")
        to_out = await env.run_command("sleep 10", timeout_seconds=1.0)
    assert to_out.is_timeout is True

    # Non-win32 branch + OSError on killpg fallback to child.kill()
    monkeypatch.setattr(sys, "platform", "linux")
    fake_proc_lin = MagicMock(pid=9999, returncode=0)
    fake_proc_lin.communicate.side_effect = [
        subprocess.TimeoutExpired("cmd", 1.0, output=b"", stderr=b"err"),
        (b"", b""),
    ]
    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", side_effect=subprocess.TimeoutExpired("cmd", 1.0)),
    ):
        none_child_to = await env.run_command("sleep 1", timeout_seconds=1.0)
    assert none_child_to.is_timeout is True

    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", return_value=fake_proc_lin),
        patch("os.getpgid", side_effect=OSError("no pg"), create=True),
        patch("os.killpg", create=True),
        patch("signal.SIGKILL", 9, create=True),
    ):
        lin_out = await env.run_command("sleep 10", timeout_seconds=1.0)
    assert lin_out.is_timeout is True
    fake_proc_lin.kill.assert_called_once()

    fake_proc_lin.communicate.side_effect = [
        subprocess.TimeoutExpired("cmd", 1.0, output=b"", stderr=b"err"),
        (b"", b""),
    ]
    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", return_value=fake_proc_lin),
        patch("os.getpgid", return_value=0, create=True),
        patch("os.getpgrp", return_value=1234, create=True),
        patch("os.killpg", create=True) as mock_zero_kpg,
        patch("signal.SIGKILL", 9, create=True),
    ):
        assert (await env.run_command("sleep 10", timeout_seconds=1.0)).is_timeout is True
    mock_zero_kpg.assert_not_called()

    fake_proc_lin.communicate.side_effect = [
        subprocess.TimeoutExpired("cmd", 1.0, output=b"", stderr=b"err"),
        (b"", b""),
    ]
    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", return_value=fake_proc_lin),
        patch("os.getpgid", return_value=99999, create=True),
        patch("os.getpgrp", return_value=1234, create=True),
        patch("os.killpg", create=True) as mock_ok_kpg,
        patch("signal.SIGKILL", 9, create=True),
    ):
        assert (await env.run_command("sleep 10", timeout_seconds=1.0)).is_timeout is True
    mock_ok_kpg.assert_called_once_with(99999, 9)

    # Non-win32 normal success + Popen exception + asyncio.to_thread exception
    fake_proc_lin_ok = MagicMock(pid=1111, returncode=0)
    fake_proc_lin_ok.communicate.return_value = (b"ok", b"")
    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", side_effect=subprocess.TimeoutExpired("cmd", 1.0)),
    ):
        none_child_to = await env.run_command("sleep 1", timeout_seconds=1.0)
    assert none_child_to.is_timeout is True

    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", return_value=fake_proc_lin_ok),
    ):
        lin_ok = await env.run_command("echo ok")
    assert lin_ok.exit_code == 0

    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", side_effect=subprocess.TimeoutExpired("cmd", 1.0)),
    ):
        none_child_to = await env.run_command("sleep 1", timeout_seconds=1.0)
    assert none_child_to.is_timeout is True

    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", side_effect=OSError("spawn failed")),
    ):
        err_out = await env.run_command("echo fail")
    assert "spawn failed" in err_out.stderr

    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("subprocess.Popen", side_effect=subprocess.TimeoutExpired("cmd", 1.0)),
    ):
        none_child_to = await env.run_command("sleep 1", timeout_seconds=1.0)
    assert none_child_to.is_timeout is True

    with (
        patch("monika.application.analysis.tools.environments.tier2_kernel.validate_command"),
        patch("monika.application.analysis.tools.environments.tier2_kernel.sanitize_path", return_value=tmp_path),
        patch("asyncio.to_thread", side_effect=RuntimeError("thread err")),
    ):
        thr_out = await env.run_command("echo thr")
    assert "thread err" in thr_out.stderr

    # run_python_code + unlink exception + cleanup
    monkeypatch.undo()
    with patch.object(env, "run_command", AsyncMock(return_value=tier2_kernel.ExecutionOutcome(0, "py", "", 1.0))):
        py_out = await env.run_python_code("print(1)")
    assert py_out.stdout == "py"

    with (
        patch.object(env, "run_command", AsyncMock(return_value=tier2_kernel.ExecutionOutcome(0, "py", "", 1.0))),
        patch.object(Path, "unlink", side_effect=OSError("locked")),
    ):
        await env.run_python_code("print(2)")

    with (
        patch.object(env, "run_command", AsyncMock(return_value=tier2_kernel.ExecutionOutcome(0, "py", "", 1.0))),
        patch.object(Path, "exists", return_value=False),
    ):
        await env.run_python_code("print(3)")

    env.cleanup()


@pytest.mark.asyncio
async def test_tier3_docker_full():
    backend = MagicMock()
    backend._active_containers = {"s1": "c1"}
    backend.is_available.return_value = True
    backend.get_or_create_session_container = AsyncMock(return_value="cid")
    backend.stop_session_container = AsyncMock()
    backend.aexecute = AsyncMock(
        return_value=SimpleNamespace(
            exit_code=0,
            stdout="ok",
            stderr="",
            daemon_unavailable=False,
            blocked_by_guard=False,
            is_timeout=False,
        )
    )
    backend.aclose = AsyncMock()
    backend.close = MagicMock()

    fallback = MagicMock()
    fallback.run_command = AsyncMock(return_value=tier2_kernel.ExecutionOutcome(0, "fb_cmd", "", 1.0))
    fallback.run_python_code = AsyncMock(return_value=tier2_kernel.ExecutionOutcome(0, "fb_py", "", 1.0))

    env = tier3_docker.Tier3DockerEnvironment(backend=backend, fallback_tier=fallback, allow_fallback=False)
    assert env._active_containers == {"s1": "c1"}
    assert await env.get_or_create_container("s1") == "cid"
    await env.stop_container("s1")

    # Normal run_command & run_python_code
    assert (await env.run_command("echo 1")).stdout == "ok"
    assert (await env.run_python_code("print(1)")).stdout == "ok"

    # Daemon unavailable after aexecute (fail closed vs fallback)
    backend.aexecute.return_value = SimpleNamespace(
        exit_code=-1,
        stdout="",
        stderr="daemon down",
        daemon_unavailable=True,
        blocked_by_guard=False,
        is_timeout=False,
    )
    assert (await env.run_command("echo 1")).exit_code == -1
    assert (await env.run_python_code("print(1)")).exit_code == -1

    env.allow_fallback = True
    assert (await env.run_command("echo 1")).stdout == "fb_cmd"
    assert (await env.run_python_code("print(1)")).stdout == "fb_py"

    # is_available() False (fail closed vs fallback)
    backend.is_available.return_value = False
    env.allow_fallback = False
    assert (await env.run_command("echo 1")).exit_code == -1
    assert (await env.run_python_code("print(1)")).exit_code == -1

    env.allow_fallback = True
    assert (await env.run_command("echo 1")).stdout == "fb_cmd"
    assert (await env.run_python_code("print(1)")).stdout == "fb_py"

    # aclose & cleanup (with and without methods)
    await env.aclose()
    env.cleanup()
    env_no_close = tier3_docker.Tier3DockerEnvironment(backend=SimpleNamespace(_active_containers="not_dict"))
    assert env_no_close._active_containers == {}
    await env_no_close.aclose()
    env_no_close.cleanup()

    # get_execution_environment & _get_default_docker_backend
    with patch("monika.core.container.resolve_port") as mock_resolve:
        mock_port = MagicMock()
        mock_port.create_docker_sandbox.return_value = backend
        mock_resolve.return_value = mock_port
        d_env = tier3_docker.get_execution_environment("docker", allow_fallback=True)
        assert isinstance(d_env, tier3_docker.Tier3DockerEnvironment)
    assert isinstance(tier3_docker.get_execution_environment("host"), tier2_kernel.Tier2HostKernelEnvironment)


@pytest.mark.asyncio
async def test_batch1_root_small_remaining_branches():
    from collections import OrderedDict
    import monika.application.analysis.tools.tool_executor as tool_exec_mod
    from monika.application.analysis.tools.tool_search_engine import ToolSearchEngine

    assert tool_exec_mod.ToolExecutor is not None

    srv_up = SimpleNamespace(name="srv", is_running=True, call_tool=AsyncMock(return_value="fast"))
    assert await McpBridgeHandler(srv_up, "r", "l").execute({}) == "fast"

    assert resolve_tool_session_id(context=SimpleNamespace(session_id="   ")) == DEFAULT_TOOL_SESSION_ID
    no_def: OrderedDict[str, int] = OrderedDict([("s1", 1), ("s2", 2)])
    assert get_or_create_session_slot(no_def, 0, lambda: 3, session_id="s3", max_sessions=2) == 3

    eng = ToolSearchEngine()
    eng.register_tool("t_none", "d", {})
    assert eng.execute_progressive_tool("t_none", {}, executor=None)["status"] == "activated"

    ex_empty = SimpleNamespace(called_tools=set(), execute=AsyncMock(return_value={"other": 1}))
    res_ms = await composite_tools.execute_macro_sentiment(ex_empty)
    assert "spot_quotes" not in res_ms
    await composite_tools.execute_price_data(ex_empty, "EURUSD")
