"""Regression tests for Pillar 3: Operator Commands SSOT, RBAC Filtering, Tool Routing & Skills Lock."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from monika.application.agent.chat._interactive_prompt_blocks import build_interactive_chat_role_directive
from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
from monika.application.analysis.tools.handlers.trade_intel.system_awareness import handle_list_operator_commands
from monika.application.skills.loader import get_static_skills_dir, verify_skill_lock_integrity
from monika.core.config.operator_commands import (
    CLI_COMMAND_SPECS,
    DEFAULT_COMMAND_SPECS,
    catalog_for_operator,
    format_quick_operator_commands,
)
from monika.core.security.tool_classification import CORE_META_TOOLS, ToolCategory, normalize_tool_category
from monika.interfaces.telegram.command_specs import DEFAULT_COMMAND_SPECS as TG_COMMAND_SPECS


def test_operator_commands_ssot_eliminates_ghost_commands() -> None:
    assert DEFAULT_COMMAND_SPECS is TG_COMMAND_SPECS
    tg_names = {spec.name for spec in DEFAULT_COMMAND_SPECS}
    cli_names = {spec.name for spec in CLI_COMMAND_SPECS}

    # Ghost commands from Conv 2 MUST NOT exist in Telegram specs
    for ghost in ("macro", "trade", "doctor"):
        assert ghost not in tg_names

    # Real replacements & CLI doctor MUST exist
    assert {"calendar", "macro_weekly", "chart", "smc", "brief", "report", "tearsheet"}.issubset(tg_names)
    assert "doctor" in cli_names

    quick = format_quick_operator_commands()
    assert "/macro " not in quick and "`/macro`" not in quick
    assert "`/trade" not in quick
    assert "/calendar" in quick and "/macro_weekly" in quick and "/smc" in quick


def test_prompt_directive_and_skills_lock_ssot_parity() -> None:
    directive = build_interactive_chat_role_directive(
        platform_info={"os_name": "Windows", "shell_name": "PowerShell"},
        caveman_mode=False,
    )
    assert "list_operator_commands" in directive
    assert "- `/status`, `/positions`, `/risk`, `/macro`," not in directive

    skill_path = get_static_skills_dir() / "general" / "monika-platform-guide" / "SKILL.md"
    assert verify_skill_lock_integrity(skill_path) is True
    skill_text = skill_path.read_text(encoding="utf-8")
    assert "`/macro`" not in skill_text
    assert "`/trade`" not in skill_text
    assert "`/macro_weekly`" in skill_text


@pytest.mark.asyncio
async def test_list_operator_commands_rbac_and_surface_filtering() -> None:
    non_admin = await handle_list_operator_commands(
        {"surface": "all"},
        executor=SimpleNamespace(is_admin=False),
    )
    assert non_admin["status"] == "success"
    non_admin_tg = {c["command"] for c in non_admin["telegram_commands"]}
    non_admin_cli = {c["command"] for c in non_admin["cli_commands"]}
    assert "/kill" not in non_admin_tg
    assert "/override" not in non_admin_tg
    assert "monika daemon" not in non_admin_cli
    assert "/chart" in non_admin_tg
    assert "monika doctor" in non_admin_cli

    admin = await handle_list_operator_commands(
        {"surface": "telegram", "query": "kill"},
        executor=SimpleNamespace(is_admin=True),
    )
    assert any(c["command"] == "/kill" for c in admin["telegram_commands"])
    assert admin["cli_commands"] == []

    cli_filtered = await handle_list_operator_commands(
        {"surface": "cli", "query": "backup"},
        executor=SimpleNamespace(is_admin=True),
    )
    assert cli_filtered["telegram_commands"] == []
    assert [c["name"] for c in cli_filtered["cli_commands"]] == ["backup"]

    cli_non_admin = await handle_list_operator_commands(
        {"surface": "cli"},
        executor=SimpleNamespace(is_admin=False),
    )
    assert cli_non_admin["telegram_commands"] == []
    assert all(not c["admin_only"] for c in cli_non_admin["cli_commands"])

    from monika.application.analysis.tools.handlers.trade_intel.system_awareness import ListOperatorCommandsHandler

    h_res = await ListOperatorCommandsHandler().execute({"surface": "cli", "query": "doctor"}, None)
    assert any(c["name"] == "doctor" for c in h_res["cli_commands"])

    # Invalid surface safely falls back to 'all'
    fb = catalog_for_operator(is_admin=False, surface="unknown_surface")
    assert fb["surface"] == "all" and fb["telegram_count"] > 0 and fb["cli_count"] > 0


def test_tool_classification_and_chat_tool_routing_for_new_tools() -> None:
    assert "get_recent_system_messages" in CORE_META_TOOLS
    assert "list_operator_commands" in CORE_META_TOOLS
    assert normalize_tool_category("SYSTEM", tool_name="list_operator_commands") == ToolCategory.CORE.value
    assert normalize_tool_category("SYSTEM", tool_name="get_recent_system_messages") == ToolCategory.CORE.value

    router = ChatToolRouter(OPERATOR_INTERACTIVE_TOOLS)
    cmd_tools = [t["name"] for t in router.route_tools_for_query("Command Telegram apa saja yang tersedia?")]
    assert "list_operator_commands" in cmd_tools

    report_tools = [t["name"] for t in router.route_tools_for_query("Apa itu Quant Tearsheet (7d) di laporan itu?")]
    assert "get_recent_system_messages" in report_tools
