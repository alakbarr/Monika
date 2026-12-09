# ==============================================================================
# Package: tests.architecture
# File: test_tool_registry_parity.py
# ==============================================================================

"""
Tool Registry Parity, Category Gating, Schema Completeness & Safety Invariant Tests.
Verifies that 100% of tools registered across ALL_TOOLS, default_tool_registry,
UnifiedToolRegistry, CAPABILITY_PACKS, and ProgressiveToolRegistry conform to:
1. Explicit non-None ToolCapability typing & strict parallel safety invariants.
2. Zero unbound schema-only entries and valid callable handlers across all ALL_TOOLS.
3. Zero lost parameter properties vs ALL_TOOLS and valid OpenAI/Anthropic/Gemini schemas.
4. Canonical ToolCategory normalization & RoleCapabilityProfile least-privilege isolation.
5. Zero dangerous dev/OS mutation tools in the default trading baseline.
6. Zero dead references in ProgressiveToolRegistry.CATEGORY_MAP and zero cron/MCP leakage.
"""

from __future__ import annotations

import inspect

from monika.application.agent.chat_tool_router import ChatToolRouter
from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader
from monika.application.agent.routing.capability_packs import CAPABILITY_PACKS
from monika.application.analysis.tools.definitions.groups import OPERATOR_INTERACTIVE_TOOLS
from monika.application.analysis.tools.registry import default_tool_registry
from monika.application.analysis.tools.tool_executor import ToolExecutor
from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry
from monika.application.analysis.tools.tools_definitions import ALL_TOOLS
from monika.application.analysis.tools.unified_registry import (
    ToolCapability,
    unified_tool_registry,
)
from monika.core.config.role_profiles import ROLE_CAPABILITY_PROFILES
from monika.core.security.tool_classification import (
    ToolCategory,
    is_autonomous_cron_safe_tool,
    is_external_mcp_safe,
    is_tool_category_allowed,
    normalize_tool_category,
)


def test_tool_registry_all_entries_have_explicit_capability() -> None:
    """Invariant: Every registered tool must possess an explicit non-None ToolCapability."""
    unified_tool_registry._ensure_builtins_loaded()
    entries = unified_tool_registry._tools
    assert len(entries) > 0, "UnifiedToolRegistry must have registered tools"

    missing_caps: list[str] = []
    for name, entry in entries.items():
        if entry.capability is None or not isinstance(entry.capability, ToolCapability):
            missing_caps.append(name)

    assert not missing_caps, f"Tools registered without explicit ToolCapability: {missing_caps}"


def test_tool_registry_parallel_safe_invariant() -> None:
    """Invariant: Only READ or PURE_COMPUTE tools may declare parallel_safe=True."""
    unified_tool_registry._ensure_builtins_loaded()
    entries = unified_tool_registry._tools
    violating_tools: list[tuple[str, str, bool]] = []

    for name, entry in entries.items():
        if entry.parallel_safe:
            if entry.capability not in (ToolCapability.READ, ToolCapability.PURE_COMPUTE):
                violating_tools.append((name, str(entry.capability), entry.parallel_safe))

    assert not violating_tools, (
        f"Mutating or external net tools declared parallel_safe=True (forbidden): {violating_tools}"
    )


def test_tool_registry_dangerous_tools_not_in_trading_baseline() -> None:
    """Invariant: Default trading domain baseline must never contain dangerous developer/OS tools."""
    trading_baseline = set(ChatToolRouter.DOMAIN_BASELINES.get("trading", ()))
    dangerous_dev = set(ChatToolRouter.DANGEROUS_DEV_TOOLS)
    leakage = trading_baseline.intersection(dangerous_dev)
    assert not leakage, f"Dangerous OS/dev tools leaked into default trading baseline: {leakage}"


def test_tool_registry_handler_callable_or_resolvable() -> None:
    """Invariant: Every registered tool must have a valid handler callable or path."""
    unified_tool_registry._ensure_builtins_loaded()
    entries = unified_tool_registry._tools
    unresolvable: list[str] = []

    for name, entry in entries.items():
        if not callable(entry.handler):
            unresolvable.append(name)

    assert not unresolvable, f"Registered tools with invalid/non-callable handlers: {unresolvable}"


def test_all_tools_bound_complete_schemas_and_serializable() -> None:
    """Invariant: 100% of ALL_TOOLS resolve to bound handlers with full parameter schemas."""
    unified_tool_registry._ensure_builtins_loaded()
    assert unified_tool_registry.get_unbound_schema_tools() == []

    missing_or_unbound: list[str] = []
    missing_props: list[tuple[str, list[str]]] = []
    bad_serialization: list[tuple[str, str]] = []

    for schema in ALL_TOOLS:
        name = str(schema.get("name") or "")
        entry = unified_tool_registry.get_tool(name)
        if entry is None or not callable(entry.handler) or getattr(entry.handler, "_is_unbound_schema_handler", False):
            missing_or_unbound.append(name)
            continue

        expected_props = set((schema.get("input_schema") or {}).get("properties", {}).keys())
        got_props = set((entry.get_parameters_schema() or {}).get("properties", {}).keys())
        if expected_props - got_props:
            missing_props.append((name, sorted(expected_props - got_props)))

        canon = unified_tool_registry.resolve_name(name)
        try:
            assert entry.get_openai_schema()["function"]["name"] == canon
            assert entry.get_anthropic_schema()["name"] == canon
            assert entry.get_gemini_schema()["name"] == canon
        except Exception as exc:
            bad_serialization.append((name, repr(exc)))

    assert not missing_or_unbound, f"ALL_TOOLS missing or unbound in UnifiedToolRegistry: {missing_or_unbound}"
    assert not missing_props, f"ALL_TOOLS lost parameter properties in UnifiedToolRegistry: {missing_props}"
    assert not bad_serialization, f"Schema serialization errors: {bad_serialization}"


def test_all_categories_and_role_least_privilege_parity() -> None:
    """Invariant: All tool categories normalize to ToolCategory; MCP/MISSIONS/STRATEGY_LAB obey least privilege."""
    unified_tool_registry._ensure_builtins_loaded()
    canon_cats = {c.value for c in ToolCategory}

    invalid_cats = [
        (e.name, e.category, normalize_tool_category(e.category or "", tool_name=e.name))
        for e in unified_tool_registry.list_tools(only_available=False)
        if normalize_tool_category(e.category or "", tool_name=e.name) not in canon_cats
    ]
    assert not invalid_cats, f"Tools mapped outside canonical ToolCategory: {invalid_cats}"

    chat_deep = ROLE_CAPABILITY_PROFILES["chat_deep"]
    blocked_op = [
        (t["name"], DynamicToolLoader.resolve_registered_tool_category(t["name"]))
        for t in OPERATOR_INTERACTIVE_TOOLS
        if not is_tool_category_allowed(
            DynamicToolLoader.resolve_registered_tool_category(t["name"]) or "GENERAL",
            chat_deep.allowed_tool_categories,
            tool_name=t["name"],
        )
    ]
    assert not blocked_op, f"chat_deep blocked OPERATOR_INTERACTIVE_TOOLS: {blocked_op}"

    for pack in CAPABILITY_PACKS:
        for tn in pack.tools:
            entry = unified_tool_registry.get_tool(tn)
            assert entry is not None and not getattr(entry.handler, "_is_unbound_schema_handler", False), (
                f"CAPABILITY_PACKS['{pack.pack_id}'] references unbound/missing tool '{tn}'"
            )
            cat = DynamicToolLoader.resolve_registered_tool_category(tn) or "GENERAL"
            assert is_tool_category_allowed(cat, chat_deep.allowed_tool_categories, tool_name=tn), (
                f"chat_deep blocked CAPABILITY_PACKS['{pack.pack_id}'] tool '{tn}' (cat={cat})"
            )

    mcp_allowed = {
        "chat_fast",
        "chat_medium",
        "chat_deep",
        "deep_research",
        "deep_research_synthesizer",
        "strategy_discovery",
        "report_synthesizer",
        "macro_chronicle_curator",
        "coding_agent",
        "code_reviewer",
        "repo_researcher",
        "plan_architect",
        "cua_desktop_operator",
    }
    missions_allowed = {
        "chat_fast",
        "chat_medium",
        "chat_deep",
        "deep_research",
        "deep_research_synthesizer",
        "strategy_discovery",
        "report_synthesizer",
        "macro_chronicle_curator",
    }
    lab_allowed = mcp_allowed - {"cua_desktop_operator"}
    for role_name, prof in ROLE_CAPABILITY_PROFILES.items():
        assert prof.allow_broker_write is False
        assert is_tool_category_allowed("MCP", prof.allowed_tool_categories) is (role_name in mcp_allowed)
        assert is_tool_category_allowed("MISSIONS", prof.allowed_tool_categories) is (role_name in missions_allowed)
        assert is_tool_category_allowed("STRATEGY_LAB", prof.allowed_tool_categories) is (role_name in lab_allowed)


def test_progressive_category_map_and_mutating_safety_invariants() -> None:
    """Invariant: Zero dead refs in ProgressiveToolRegistry.CATEGORY_MAP and mutating tools stay denied in cron/MCP."""
    unified_tool_registry._ensure_builtins_loaded()
    dead_refs: list[tuple[str, str]] = []
    for cat, names in ProgressiveToolRegistry.CATEGORY_MAP.items():
        for tn in names:
            e = unified_tool_registry.get_tool(tn)
            if e is None or getattr(e.handler, "_is_unbound_schema_handler", False):
                dead_refs.append((cat, tn))
    assert not dead_refs, f"Dead/unbound refs in ProgressiveToolRegistry.CATEGORY_MAP: {dead_refs}"

    for mut_tool in (
        "schedule_pre_news_shield",
        "start_autonomous_mission",
        "steer_mission",
        "pause_mission",
        "resume_mission",
        "extend_mission_budget",
        "cancel_mission",
        "create_or_update_custom_strategy",
        "create_custom_strategy_profile",
        "propose_activate_strategy_profile",
        "rollback_strategy_profile",
        "audit_candidate_on_sealed_holdout",
        "sync_historical_data_for_backtest",
        "run_custom_strategy_backtest",
        "manage_custom_indicator",
    ):
        assert is_autonomous_cron_safe_tool(mut_tool) is False
        assert is_external_mcp_safe(mut_tool) is False


def test_decorator_metadata_parity_and_executor_dispatch_coverage() -> None:
    """Invariant: Decorator attributes match handler classes and ToolExecutor resolves every ALL_TOOLS name."""
    unified_tool_registry._ensure_builtins_loaded()
    for name, cls in default_tool_registry._handler_classes.items():
        inst = default_tool_registry._handlers.get(name)
        assert (getattr(inst, "name", None) if inst is not None else getattr(cls, "name", None)) == name
        assert callable(getattr(cls, "execute", None))
        sig = inspect.signature(cls.execute)
        assert "args" in sig.parameters or len(sig.parameters) >= 2

    executor = ToolExecutor(session=None)
    domain_attrs = (
        "execution_handlers",
        "position_handlers",
        "macro_handlers",
        "sentiment_handlers",
        "technical_handlers",
    )
    special = {
        "execute_analysis_code",
        "todo_write",
        "search_tools",
        "describe_tool",
        "load_tool_category",
        "invoke_deferred_tool",
    }
    unresolved: list[str] = []
    for td in ALL_TOOLS:
        raw_name = str(td.get("name") or "")
        norm = executor._normalize_tool_name(raw_name) or raw_name
        if norm in special or hasattr(type(executor), f"_tool_{norm}"):
            continue
        if any(hasattr(getattr(executor, a, None), norm) for a in domain_attrs):
            continue
        entry = unified_tool_registry.get_tool(norm)
        if entry is None or getattr(entry.handler, "_is_unbound_schema_handler", False):
            unresolved.append(raw_name)
    assert not unresolved, f"Tools unresolved by ToolExecutor: {unresolved}"
