"""Canonical ToolCapability classification contract across core, domain, application, and infrastructure."""

from __future__ import annotations

from enum import Enum
from typing import FrozenSet


class ToolCapability(str, Enum):
    """Single authoritative capability classification for every tool in Monika."""

    READ = "read"  # Pure read / market data / file view
    PURE_COMPUTE = "pure_compute"  # Deterministic sizing / indicator math
    WORKSPACE_WRITE = "workspace_write"  # FS write/patch, artifact creation, saved scripts
    EXTERNAL_NET = "external_net"  # Web search/fetch, browser, external MCP calls
    CUA_INPUT = "cua_input"  # Desktop GUI inspection / mouse / keyboard
    BROKER_WRITE = "broker_write"  # Live/paper order mutation & submission
    ADMIN_CONTROL = "admin_control"  # Emergency stop, skill/cron/plugin/config mutation


PROTECTED_FINANCIAL_TOOLS: FrozenSet[str] = frozenset(
    {
        "propose_action",
        "propose_trade",
        "modify_position",
        "close_position",
        "close_positions_batch",
        "set_trailing_stop",
        "cancel_stale_pending_orders",
        "submit_asset_analysis",
        "submit_fundamental_brief",
        "execute_order",
        "place_order",
        "modify_order",
        "close_order",
        "close_all_positions",
        "cancel_order",
        "emergency_stop",
        "kill",
    }
)

PTC_ALLOWED_CAPABILITIES: FrozenSet[ToolCapability] = frozenset(
    {
        ToolCapability.READ,
        ToolCapability.PURE_COMPUTE,
    }
)

AUDITED_PARALLEL_SAFE_READ_TOOLS: FrozenSet[str] = frozenset(
    {
        "read_file",
        "view_file",
        "inspect_file",
        "list_dir",
        "search_files",
        "lsp_query",
        "get_market_quote",
        "get_account_info",
        "get_candles",
        "get_open_positions",
        "get_symbol_info",
        "get_market_regime",
        "get_price_data",
        "get_technical_analysis",
        "get_news_items",
        "get_bond_yield_spreads",
    }
)

PLAN_MODE_EXTRA_TOOLS: FrozenSet[str] = frozenset(
    {
        "propose_plan",
        "exit_plan_mode",
        "ask_question",
        "chat_response",
        "update_scratchpad",
    }
)


def is_broker_write_tool(name: str, capability: ToolCapability | None = None) -> bool:
    """Return True if tool must be protected by asyncio.shield & TurnJournal crash barrier."""
    if capability == ToolCapability.BROKER_WRITE:
        return True
    return (name or "").strip().lower() in PROTECTED_FINANCIAL_TOOLS


def is_parallel_safe_capability(capability: ToolCapability | None) -> bool:
    """Only READ and PURE_COMPUTE capabilities may ever opt in to parallel execution."""
    return capability in PTC_ALLOWED_CAPABILITIES
