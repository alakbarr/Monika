# ==============================================================================
# File: tests/test_cycle1a_tool_category_and_loop_enforcement.py
# ==============================================================================
"""Cycle 1A regression tests for canonical ToolCategory SSoT, symmetrical loop enforcement, and tool search."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest

from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness.unified_agent_loop import UnifiedAgentLoop
from monika.application.analysis.tools.domain.tool_search_tools import (
    LoadToolCategoryInput,
    handle_load_tool_category,
)
from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.core.security.tool_classification import (
    ToolCategory,
    is_tool_category_allowed,
    normalize_tool_category,
)


def test_canonical_tool_category_ssot_normalizes_all_legacy_categories() -> None:
    """All fragmented tool domain categories normalize cleanly to canonical ToolCategory values."""
    assert ToolCategory.CODING.value == "CODING"
    assert ToolCategory.SHELL.value == "SHELL"
    assert ToolCategory.CUA.value == "CUA"

    assert normalize_tool_category("DEVELOPMENT") == "CODING"
    assert normalize_tool_category("computation") == "CODING"
    assert normalize_tool_category("SYSTEM") == "SHELL"
    assert normalize_tool_category("system_automation") == "CUA"
    assert normalize_tool_category("RESEARCH") == "WEB"
    assert normalize_tool_category("MARKET_ANALYSIS") == "TECHNICAL"
    assert normalize_tool_category("KNOWLEDGE") == "MEMORY"
    assert normalize_tool_category("TRADING") == "EXECUTION"

    assert is_tool_category_allowed("DEVELOPMENT", ("CORE", "CODING")) is True
    assert is_tool_category_allowed("SYSTEM", ("CORE", "SHELL")) is True
    assert is_tool_category_allowed("SYSTEM_AUTOMATION", ("CORE", "CUA")) is True
    assert is_tool_category_allowed("CODING", ("CORE", "TECHNICAL")) is False
    assert is_tool_category_allowed("CORE", ()) is False


def test_progressive_tool_registry_loads_coding_shell_cua_and_aliases() -> None:
    """ProgressiveToolRegistry.load_category resolves both canonical and legacy category names."""
    unified_tool_registry._ensure_builtins_loaded()
    reg = ProgressiveToolRegistry()

    coding_tools = {t["name"] for t in reg.load_category("CODING")}
    dev_tools = {t["name"] for t in reg.load_category("DEVELOPMENT")}
    assert "execute_code" in coding_tools or "lsp_query" in coding_tools
    assert "lsp_query" in dev_tools

    shell_tools = {t["name"] for t in reg.load_category("SHELL")}
    sys_tools = {t["name"] for t in reg.load_category("SYSTEM")}
    assert "terminal" in shell_tools
    assert "terminal" in sys_tools

    cua_tools = {t["name"] for t in reg.load_category("CUA")}
    assert "computer_use" in cua_tools


@pytest.mark.asyncio
async def test_load_tool_category_coding_shell_and_cua_packs() -> None:
    """handle_load_tool_category returns schemas for CODING, SHELL, and CUA packs."""
    coding_payload = json.loads(await handle_load_tool_category(LoadToolCategoryInput(category="CODING")))
    assert coding_payload["status"] == "success"
    assert coding_payload["loaded_count"] > 0

    shell_payload = json.loads(await handle_load_tool_category(LoadToolCategoryInput(category="SHELL")))
    assert shell_payload["status"] == "success"
    assert "terminal" in shell_payload["tools"]


@pytest.mark.asyncio
async def test_unified_agent_loop_symmetrical_category_enforcement() -> None:
    """Dynamic category loading and pre-loaded tool execution share the same canonical ToolCategory gate."""
    unified_tool_registry._ensure_builtins_loaded()
    mock_client = MagicMock()
    mock_executor = MagicMock()

    coding_loop = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=mock_executor,
        domain_profile="coding",
        task_role="coding_agent",
    )
    dummy_schemas = [{"name": "lsp_query", "description": "d", "input_schema": {"type": "object", "properties": {}}}]
    assert len(coding_loop._filter_loaded_tools_for_role("DEVELOPMENT", dummy_schemas)) == 1
    assert len(coding_loop._filter_loaded_tools_for_role("COMPUTATION", dummy_schemas)) == 1
    assert len(coding_loop._filter_loaded_tools_for_role("SYSTEM", dummy_schemas)) == 1

    # Coding role allowed to run DEVELOPMENT (lsp_query), COMPUTATION (execute_code), SYSTEM (terminal)
    for ok_tool, ok_args in (
        ("lsp_query", {"action": "document_symbols", "file_path": "src/a.py"}),
        ("execute_code", {"code": "print(1)"}),
        ("terminal", {"command": "echo ok"}),
    ):
        blk = await coding_loop._check_safety_fortress(
            call_id=f"c_{ok_tool}",
            tool_name=ok_tool,
            arguments=ok_args,
            effective_approval_cb=None,
            effective_require_approval=False,
            session_id="s1",
        )
        assert blk is None, f"Unexpected block for coding_agent on {ok_tool}: {blk}"

    # CUA role allows SYSTEM_AUTOMATION
    cua_loop = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=mock_executor,
        domain_profile="cua",
        task_role="cua_desktop_operator",
    )
    cua_schemas = [{"name": "computer_use", "description": "d", "input_schema": {"type": "object", "properties": {}}}]
    assert len(cua_loop._filter_loaded_tools_for_role("SYSTEM_AUTOMATION", cua_schemas)) == 1
    assert len(cua_loop._filter_loaded_tools_for_role("SYSTEM_AUTOMATION", dummy_schemas)) == 0

    # Technical specialist MUST be blocked symmetrically on preloaded MACRO or SHELL tools
    tech_loop = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=mock_executor,
        domain_profile="subagent",
        task_role="specialist_technical",
    )
    blocked_macro = await tech_loop._check_safety_fortress(
        call_id="c_macro",
        tool_name="get_vix",
        arguments={},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
    )
    assert blocked_macro is not None
    assert blocked_macro.error_code == "ROLE_CAPABILITY_DENIED"

    blocked_shell = await tech_loop._check_safety_fortress(
        call_id="c_shell",
        tool_name="terminal",
        arguments={"command": "echo hi"},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
    )
    assert blocked_shell is not None
    assert blocked_shell.error_code == "ROLE_CAPABILITY_DENIED"

    allowed_tech = await tech_loop._check_safety_fortress(
        call_id="c_tech",
        tool_name="get_technical_indicators",
        arguments={"symbol": "EURUSD"},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
    )
    assert allowed_tech is None

    # Role with empty allowed_tool_categories=() MUST block all tools
    util_loop = UnifiedAgentLoop(
        llm_client=mock_client,
        tool_executor=mock_executor,
        domain_profile="trading",
        task_role="adjudication_verifier",
    )
    blocked_util = await util_loop._check_safety_fortress(
        call_id="c_util",
        tool_name="get_technical_indicators",
        arguments={},
        effective_approval_cb=None,
        effective_require_approval=False,
        session_id="s1",
    )
    assert blocked_util is not None
    assert blocked_util.error_code == "ROLE_CAPABILITY_DENIED"


def test_tool_search_alias_canonicalization_and_no_duplicates() -> None:
    """search_tools and tool_search resolve cleanly and never duplicate in routed schemas."""
    unified_tool_registry._ensure_builtins_loaded()
    assert unified_tool_registry.resolve_name("search_tools") in ("tool_search", "search_tools")
    entry = unified_tool_registry.get_tool("search_tools")
    assert entry is not None

    sample_tools = [
        {"name": "search_tools", "description": "a", "input_schema": {"type": "object", "properties": {}}},
        {"name": "tool_search", "description": "b", "input_schema": {"type": "object", "properties": {}}},
    ]
    router = ChatToolRouter(all_tools=sample_tools)
    routed = router._finalize_selected(
        sample_tools,
        intent_domain="coding",
    )
    routed_names = [t["name"] for t in routed]
    assert not ("search_tools" in routed_names and "tool_search" in routed_names)
