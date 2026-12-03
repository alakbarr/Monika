import pytest
from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry, default_registry


def test_registry_init_and_get_tool():
    registry = ProgressiveToolRegistry()
    calc_tool = registry.get_tool("calculate_position_size")
    assert calc_tool is not None
    assert calc_tool["name"] == "calculate_position_size"
    assert "input_schema" in calc_tool


def test_registry_core_schemas():
    registry = ProgressiveToolRegistry()
    stage1_core = registry.get_core_schemas(stage="stage1")
    names1 = [t["name"] for t in stage1_core]
    assert "load_tool_category" in names1
    assert "calculate_position_size" in names1

    stage2_core = registry.get_core_schemas(stage="stage2")
    names2 = [t["name"] for t in stage2_core]
    assert "load_tool_category" in names2
    assert "calculate_position_size" in names2


def test_registry_load_category():
    registry = ProgressiveToolRegistry()
    macro_tools = registry.load_category("MACRO")
    names = [t["name"] for t in macro_tools]
    assert "get_market_session" in names
    assert "get_economic_calendar" in names

    tech_tools = registry.load_category("TECHNICAL")
    tech_names = [t["name"] for t in tech_tools]
    assert "get_price_history" in tech_names
    assert "get_technical_indicators" in tech_names


def test_registry_stub_summary():
    registry = ProgressiveToolRegistry()
    summary = registry.get_stub_summary()
    assert "AVAILABLE TOOL CATEGORIES" in summary
    assert "MACRO:" in summary
    assert "TECHNICAL:" in summary


def test_tool_registry_is_parallel_safe_handler_and_fail_closed_contracts() -> None:
    """Verify ToolRegistry.is_parallel_safe honors handler flags, audited read allowlist, and fails closed."""
    from types import SimpleNamespace
    from monika.application.analysis.tools.registry import ToolDefinition, ToolRegistry, default_tool_registry
    from monika.core.security.tool_classification import ToolCapability

    if not default_tool_registry._tools and not default_tool_registry._handlers:
        default_tool_registry.auto_discover()

    # Real runtime tools in default_tool_registry (not shadowed by ToolDefinition.is_concurrency_safe=None)
    for read_tool in (
        "web_search",
        "read_url",
        "search_academic",
        "web_fetch",
        "search_social_sentiment",
        "get_market_quote",
        "get_dxy",
        "get_economic_calendar",
        "get_price_history",
        "get_treasury_yields",
        "get_bond_yield_spreads",
    ):
        assert default_tool_registry.is_parallel_safe(read_tool) is True, f"{read_tool} must be parallel-safe"

    for unsafe_tool in (
        "submit_order",
        "place_order",
        "write_file",
        "edit_file",
        "browser",
        "browser_session_navigate",
        "terminal",
        "computer_use",
        "create_skill",
        "totally_unknown_tool_xyz",
    ):
        assert default_tool_registry.is_parallel_safe(unsafe_tool) is False, f"{unsafe_tool} must NOT be parallel-safe"

    reg = ToolRegistry()
    # Unregistered audited read -> True, unknown unregistered -> False, empty -> False
    assert reg.is_parallel_safe("web_search") is True
    assert reg.is_parallel_safe("unregistered_unknown_xyz") is False
    assert reg.is_parallel_safe("") is False

    # ToolDefinition with is_concurrency_safe=None must NOT shadow handler parallel_safe / capability
    reg._tools["shadow_ps"] = ToolDefinition("shadow_ps", "d", {}, lambda a: a, is_concurrency_safe=None)
    reg._handlers["shadow_ps"] = SimpleNamespace(parallel_safe=True)
    assert reg.is_parallel_safe("shadow_ps") is True

    reg._tools["shadow_cs"] = ToolDefinition("shadow_cs", "d", {}, lambda a: a, is_concurrency_safe=None)
    reg._handlers["shadow_cs"] = SimpleNamespace(parallel_safe=None, is_concurrency_safe=True)
    assert reg.is_parallel_safe("shadow_cs") is True

    reg._tools["shadow_cap"] = ToolDefinition("shadow_cap", "d", {}, lambda a: a, is_concurrency_safe=None)
    reg._handler_classes["shadow_cap"] = type("_CapH", (), {"capability": ToolCapability.READ})
    assert reg.is_parallel_safe("shadow_cap") is True

    reg._tools["td_explicit_ps"] = ToolDefinition("td_explicit_ps", "d", {}, lambda a: a, is_concurrency_safe=None)
    reg._tools["td_explicit_ps"].parallel_safe = False
    assert reg.is_parallel_safe("td_explicit_ps") is False

    reg._tools["td_explicit_cs"] = ToolDefinition("td_explicit_cs", "d", {}, lambda a: a, is_concurrency_safe=True)
    assert reg.is_parallel_safe("td_explicit_cs") is True

    # Audited read present in _tools without flags -> still True
    reg._tools["get_candles"] = ToolDefinition("get_candles", "d", {}, lambda a: a, is_concurrency_safe=None)
    assert reg.is_parallel_safe("get_candles") is True

    # Registered tool with category fallback vs registered unknown without category (fail closed)
    reg._handlers["macro_probe"] = SimpleNamespace(category="MACRO")
    assert reg.is_parallel_safe("macro_probe") is True
    reg._tools["mystery_tool_xyz"] = ToolDefinition("mystery_tool_xyz", "d", {}, lambda a: a, is_concurrency_safe=None)
    assert reg.is_parallel_safe("mystery_tool_xyz") is False
