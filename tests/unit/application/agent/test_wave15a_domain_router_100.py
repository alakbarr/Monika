"""Wave 15A tests closing exact residual gaps in chat_tool_domain_router.py."""

from __future__ import annotations

from monika.application.agent.chat_tool_domain_router import ChatToolDomainRouter
from monika.application.agent.chat_tool_router import ChatToolRouter


def _mk_tools(*names: str) -> list[dict[str, object]]:
    return [{"name": n, "description": n, "input_schema": {"type": "object", "properties": {}}} for n in names]


def test_domain_router_arch_power_research_and_system_sub_routes() -> None:
    # Covers 58 (arch research + power tool -> delegate_task, todo_write),
    # 676 (list_operator_commands), 678 (search_system_docs), 680 (inspect_monika_runtime), 682 (monika_api)
    tools = _mk_tools(
        "search_files",
        "delegate_task",
        "todo_write",
        "web_search",
        "read_url",
        "list_operator_commands",
        "search_system_docs",
        "inspect_monika_runtime",
        "monika_api",
        "get_recent_system_messages",
        "get_open_positions",
        "get_portfolio_state",
        "get_asset_analysis",
        "get_price",
    )
    router = ChatToolRouter(tools)
    vd = ChatToolDomainRouter(router)

    # Line 58: arch topic + research pattern + power tool pattern
    out_arch = vd.route_domain_verticals(
        "riset mendalam arsitektur codebase software secara paralel delegate dan subagent"
    )
    assert out_arch is not None
    arch_names = {t["name"] for t in out_arch}
    assert "delegate_task" in arch_names or "todo_write" in arch_names

    # Lines 676, 678, 680, 682: multi-domain query combining portfolio + system keywords
    out_sys = vd.route_multi_domain_fallback(
        "cek daftar perintah slash command prd dokumentasi arsitektur runtime config parameter api endpoint",
        None,
    )
    sys_names = {t["name"] for t in out_sys}
    assert "list_operator_commands" in sys_names
    assert "search_system_docs" in sys_names
    assert "inspect_monika_runtime" in sys_names
    assert "monika_api" in sys_names
