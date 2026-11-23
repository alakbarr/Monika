# ==============================================================================
# File: tests/agent/test_phase2_tools_roles_and_skills_convergence.py
# ==============================================================================
"""Regression tests for Phase 2 convergence: tools, routing, role grants, and unified skills."""

from __future__ import annotations

import json
import logging
from unittest.mock import AsyncMock, patch

import pytest

from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
from monika.application.analysis.tools.domain.tool_search_tools import (
    LoadToolCategoryInput,
    handle_load_tool_category,
)
from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.application.skills.unified_runtime import UnifiedSkillsRuntime, get_skills_runtime
from monika.core.config.role_profiles import get_role_capability_profile


def test_unified_registry_has_no_unbound_dummy_handlers_and_fails_closed() -> None:
    """Every built-in schema entry is bound and synthetic unbound handlers fail closed."""
    assert unified_tool_registry.get_unbound_schema_tools() == []

    delegate_entry = unified_tool_registry.get_tool("delegate_specialist_analysis")
    assert delegate_entry is not None
    assert not getattr(delegate_entry.handler, "_is_unbound_schema_handler", False)

    fail_closed_handler = unified_tool_registry._make_fail_closed_or_executor_handler(
        "synthetic_unwired_tool",
        "test verification",
    )
    with pytest.raises(RuntimeError, match="no executable handler bound"):
        import asyncio

        asyncio.run(fail_closed_handler({"x": 1}))


@pytest.mark.asyncio
async def test_delegate_specialist_analysis_invokes_real_executor_method() -> None:
    """Calling delegate_specialist_analysis reaches both executor binding and standalone helper."""
    entry = unified_tool_registry.get_tool("delegate_specialist_analysis")
    assert entry is not None

    with patch(
        "monika.application.analysis.tools.mixins.system_tools.execute_delegate_specialist_analysis",
        new=AsyncMock(return_value={"status": "delegated", "specialist_role": "technical_specialist"}),
    ):
        standalone = await entry.handler({"specialist_role": "technical_specialist", "task_prompt": "Inspect market"})
    assert standalone == {"status": "delegated", "specialist_role": "technical_specialist"}

    class _DummyExec:
        async def _tool_delegate_specialist_analysis(self, payload: dict) -> dict:
            return {"status": "via_executor", "payload": payload}

    via_exec = await entry.handler({"specialist_role": "macro_specialist"}, executor=_DummyExec())
    assert via_exec == {"status": "via_executor", "payload": {"specialist_role": "macro_specialist"}}


def test_interactive_tools_have_complete_parameter_schemas() -> None:
    """Plan, doc-diff, coding, and search tools expose valid object parameter schemas."""
    by_name = {t["name"]: t for t in OPERATOR_INTERACTIVE_TOOLS if isinstance(t, dict) and t.get("name")}
    expected = {
        "apply_file_patch",
        "search_files",
        "lsp_query",
        "present_deliverables",
        "execute_code",
        "describe_tool",
        "load_tool_category",
        "process_manage",
        "enter_plan_mode",
        "propose_plan",
        "exit_plan_mode",
        "skill_manage",
        "tool_search",
        "diff_central_bank_documents",
    }
    assert expected.issubset(by_name.keys())

    for name in ("enter_plan_mode", "exit_plan_mode", "diff_central_bank_documents"):
        schema = by_name[name]["input_schema"]
        assert schema.get("type") == "object"
        assert isinstance(schema.get("properties"), dict)
        assert isinstance(schema.get("required"), list)


def test_chat_tool_router_references_zero_missing_tools_and_warns_on_unknown(caplog: pytest.LogCaptureFixture) -> None:
    """ChatToolRouter maps all static domain/coding/cua/research tool names and logs unknown requests."""
    router = ChatToolRouter(list(OPERATOR_INTERACTIVE_TOOLS))
    assert router.find_missing_referenced_tools() == []

    coding_tools = {t["name"] for t in router.route_tools_for_query("search codebase and apply patch", domain="coding")}
    assert {"apply_file_patch", "search_files", "execute_code"}.issubset(coding_tools)

    with caplog.at_level(logging.WARNING):
        resolved = router._get_tools_by_names(["definitely_missing_tool_abc"])
    assert resolved == []
    assert any("not found in router catalog" in rec.message for rec in caplog.records)


@pytest.mark.asyncio
async def test_progressive_registry_and_handle_load_tool_category_bridge_domains() -> None:
    """ProgressiveToolRegistry and handle_load_tool_category load CODING and FILESYSTEM schemas."""
    reg = ProgressiveToolRegistry()
    coding_schemas = reg.load_category("CODING")
    fs_schemas = reg.load_category("FILESYSTEM")
    coding_names = {s["name"] for s in coding_schemas}
    fs_names = {s["name"] for s in fs_schemas}
    assert "execute_code" in coding_names or "apply_file_patch" in coding_names
    assert "search_files" in fs_names or "read_file" in fs_names

    raw = await handle_load_tool_category(LoadToolCategoryInput(category="CODING"))
    payload = json.loads(raw)
    assert payload["status"] == "success"
    assert payload["category"] == "CODING"
    assert payload["loaded_count"] > 0
    assert isinstance(payload["schemas"], list) and len(payload["schemas"]) > 0
    assert "Successfully loaded" in payload["message"]


def test_role_profiles_grant_non_trading_read_categories_fail_closed() -> None:
    """Chat and research roles receive safe read/search/coding categories while writes stay disabled."""
    chat_profile = get_role_capability_profile("chat_telegram_complex")
    for required_cat in ("CORE", "WEB", "MEMORY", "SEARCH", "FILESYSTEM", "CODING"):
        assert required_cat in chat_profile.allowed_tool_categories
    assert chat_profile.allow_broker_write is False
    assert chat_profile.allow_filesystem_write is False

    research_profile = get_role_capability_profile("deep_research")
    for required_cat in ("CORE", "WEB", "MEMORY", "SEARCH", "FILESYSTEM"):
        assert required_cat in research_profile.allowed_tool_categories
    assert research_profile.allow_broker_write is False
    assert research_profile.allow_filesystem_write is False

    coding_profile = get_role_capability_profile("coding_agent")
    assert coding_profile.allow_filesystem_write is True
    assert coding_profile.allow_broker_write is False


def test_unified_skills_runtime_loads_without_session_dedup_stub_and_respects_pinned_progressive() -> None:
    """Repeated programmatic skill loads return full content without dedup stubs and track usage."""
    UnifiedSkillsRuntime.reset()
    runtime = get_skills_runtime()

    first = runtime.load_skill_content("event_probability_playbook", required=True)
    second = runtime.load_skill_content("event_probability_playbook", required=True)
    assert len(first) > 200
    assert first == second
    assert "already viewed" not in second.lower()

    stats = runtime.get_usage_stats()
    assert stats.get("event-probability-playbook", 0) >= 2

    pinned_preview = runtime.load_skill_content("risk_management_principles", progressive=True, summary_max_chars=120)
    assert "[SKILL SUMMARY:" not in pinned_preview
    assert len(pinned_preview) > 120

    non_pinned_preview = runtime.load_skill_content(
        "event_probability_playbook", progressive=True, summary_max_chars=120
    )
    assert "[SKILL SUMMARY: event-probability-playbook]" in non_pinned_preview
    UnifiedSkillsRuntime.reset()
