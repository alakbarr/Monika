# ==============================================================================
# File: tests/unit/application/analysis/tools/test_fase3_registry_precision_ssot.py
# Description: Fase 3 (P1) tests for input_examples, defer_loading, SSoT sync,
#              Auto-PTC guidance, and ProgressiveToolRegistry CATEGORY_MAP cleanup.
# ==============================================================================

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List

import pytest
from pydantic import BaseModel, Field

from monika.application.agent.harness.dynamic_tool_loader import DynamicToolLoader
from monika.application.analysis.prompt.prompt_compiler import compile_four_block_prompt
from monika.application.analysis.tools.domain.tool_search_tools import (
    DescribeToolInput,
    ToolSearchInput,
    _sync_from_registry,
    handle_describe_tool,
    handle_tool_search,
)
from monika.application.analysis.tools.registry import (
    ToolDefinition,
    ToolHandler,
    ToolRegistry,
    default_tool_registry,
)
from monika.application.analysis.tools.tool_registry import ProgressiveToolRegistry
from monika.application.analysis.tools.tool_search_engine import ToolSearchEngine
from monika.application.analysis.tools.unified_registry import (
    ToolEntry,
    UnifiedToolRegistry,
    unified_tool_registry,
)
from monika.core.security.tool_classification import ToolCapability, resolve_tool_capability
from monika.infrastructure.providers.schema_normalizer import ToolSchemaNormalizer


class _DemoToolInput(BaseModel):
    symbol: str = Field(..., description="Instrument ticker")
    limit: int = Field(5, description="Result cap")


def test_tool_entry_input_examples_defer_loading_and_filtering() -> None:
    reg = UnifiedToolRegistry(load_builtins_on_demand=False)

    mixed_examples: Any = [{"symbol": "EURUSD", "limit": 3}, "ignored_non_dict"]

    @reg.register(
        name="demo_core_op",
        category="FILESYSTEM",
        input_model=_DemoToolInput,
        input_examples=mixed_examples,
        defer_loading=False,
    )
    async def _core(params: _DemoToolInput) -> str:
        return params.symbol

    async def _deferred(args: Dict[str, Any]) -> str:
        return str(args)

    reg.register_tool(
        name="demo_heavy_op",
        category="SYSTEM",
        handler=_deferred,
        parameters_schema={"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        description="Heavy optional tool",
        input_examples=[{"query": "test"}],
        defer_loading=True,
    )

    core_entry = reg.get_tool("demo_core_op")
    deferred_entry = reg.get_tool("demo_heavy_op")
    assert core_entry is not None and deferred_entry is not None

    core_anth = core_entry.get_anthropic_schema()
    assert core_anth["input_examples"] == [{"symbol": "EURUSD", "limit": 3}]
    assert "defer_loading" not in core_anth
    core_anth["input_examples"][0]["symbol"] = "MUTATED"
    assert core_entry.input_examples[0]["symbol"] == "EURUSD"

    def_anth = deferred_entry.get_anthropic_schema()
    assert def_anth["defer_loading"] is True
    assert def_anth["input_examples"] == [{"query": "test"}]

    names_with_def = {t.name for t in reg.list_tools(only_available=False, include_deferred=True)}
    names_without_def = {t.name for t in reg.list_tools(only_available=False, include_deferred=False)}
    assert {"demo_core_op", "demo_heavy_op"}.issubset(names_with_def)
    assert "demo_core_op" in names_without_def
    assert "demo_heavy_op" not in names_without_def
    deferred_names = set(reg.get_deferred_tool_names())
    assert "demo_heavy_op" in deferred_names
    assert "demo_core_op" not in deferred_names


def test_empty_input_examples_omitted_in_schema() -> None:
    async def _h(args: Dict[str, Any]) -> str:
        return "ok"

    entry = ToolEntry(
        name="plain_op",
        category="GENERAL",
        description="Plain op",
        handler=_h,
        input_examples=[],
        defer_loading=False,
    )
    anth = entry.get_anthropic_schema()
    assert "input_examples" not in anth
    assert "defer_loading" not in anth


@pytest.mark.parametrize(
    "tool_name",
    [
        "apply_file_patch",
        "terminal",
        "delegate_task",
        "calculate_position_size",
        "submit_asset_analysis",
        "propose_action",
        "run_custom_strategy_backtest",
        "web_search",
        "search_files",
        "lsp_query",
        "manage_cron",
        "propose_plan",
        "browser_session_navigate",
        "execute_code",
    ],
)
def test_complex_tools_have_valid_input_examples_and_wire_safety(tool_name: str) -> None:
    unified_tool_registry._ensure_builtins_loaded()
    entry = unified_tool_registry.get_tool(tool_name)
    assert entry is not None, f"Expected registered entry for '{tool_name}'"
    assert len(entry.input_examples) >= 2, f"Expected >=2 input_examples for '{tool_name}'"

    props = set((entry.get_parameters_schema() or {}).get("properties", {}).keys())
    for ex in entry.input_examples:
        assert isinstance(ex, dict)
        assert set(ex.keys()).issubset(props), f"Example keys {set(ex.keys()) - props} missing in '{tool_name}' schema"

    anth = entry.get_anthropic_schema()
    assert anth["input_examples"] == entry.input_examples

    oai_wire = ToolSchemaNormalizer.to_openai([anth])
    anth_wire = ToolSchemaNormalizer.to_anthropic([anth])
    gem_wire = ToolSchemaNormalizer.to_gemini([anth])
    assert oai_wire[0]["function"]["name"] == entry.name
    assert "input_examples" not in oai_wire[0]["function"]
    assert anth_wire[0]["name"] == entry.name
    assert "input_examples" not in anth_wire[0]
    assert gem_wire[0]["functionDeclarations"][0]["name"] == entry.name
    assert "input_examples" not in gem_wire[0]["functionDeclarations"][0]


def test_progressive_category_map_removes_ghost_delegate_specialist() -> None:
    multi = ProgressiveToolRegistry.CATEGORY_MAP["MULTI_AGENT"]
    assert "delegate_task" in multi and "dispatch_agent_directive" in multi
    assert "delegate_specialist_analysis" not in multi
    assert DynamicToolLoader.resolve_registered_tool_category("delegate_specialist_analysis") == "MULTI_AGENT"
    assert unified_tool_registry.get_tool("delegate_specialist_analysis") is not None


@pytest.mark.asyncio
async def test_default_registry_register_syncs_ssot_and_search_tools_without_isolated_leak() -> None:
    isolated = ToolRegistry()
    isolated.register(
        ToolDefinition(
            name="isolated_only_tool_xyz",
            description="Should stay isolated",
            parameters={"type": "object", "properties": {}},
            handler=lambda _args, **_kw: "ok",
        )
    )
    assert unified_tool_registry.get_tool("isolated_only_tool_xyz") is None

    async def _dyn_handler(args: Dict[str, Any], **_kw: Any) -> Dict[str, Any]:
        return {"echo": args.get("item")}

    defn = ToolDefinition(
        name="fase3_dynamic_probe_tool",
        description="Dynamic Fase3 probe tool for search_tools discovery",
        parameters={"type": "object", "properties": {"item": {"type": "string"}}, "required": ["item"]},
        handler=_dyn_handler,
        toolset="general",
        requires_db=False,
    )
    _, dispose_defn = default_tool_registry.register_disposable(
        defn,
        aliases=["fase3_probe_alias"],
        category="GENERAL",
        parallel_safe=True,
        input_examples=[{"item": "alpha"}],
        defer_loading=True,
    )
    try:
        synced_entry = unified_tool_registry.get_tool("fase3_dynamic_probe_tool")
        assert synced_entry is not None
        assert unified_tool_registry.resolve_name("fase3_probe_alias") == "fase3_dynamic_probe_tool"
        assert synced_entry.input_examples == [{"item": "alpha"}]
        assert synced_entry.defer_loading is True

        search_raw = await handle_tool_search(ToolSearchInput(query="fase3 dynamic probe", limit=5))
        search_items: List[Dict[str, Any]] = json.loads(search_raw)
        assert any(item["name"] == "fase3_dynamic_probe_tool" for item in search_items)

        desc_raw = await handle_describe_tool(DescribeToolInput(tool_name="fase3_dynamic_probe_tool"))
        desc_obj = json.loads(desc_raw)
        assert desc_obj["input_examples"] == [{"item": "alpha"}]
        assert desc_obj["defer_loading"] is True

        # Protected override guard remains active
        with pytest.raises(PermissionError, match="protected"):
            default_tool_registry.register(
                ToolDefinition(
                    name="calculate_position_size",
                    description="shadow",
                    parameters={"type": "object", "properties": {}},
                    handler=lambda _a: "bad",
                )
            )
    finally:
        dispose_defn()

    assert unified_tool_registry.get_tool("fase3_dynamic_probe_tool") is None


@pytest.mark.asyncio
async def test_sync_default_tool_preserves_rich_pydantic_entry_and_handles_handler_variants() -> None:
    from monika.application.analysis.tools._registry_schema_views import sync_default_tool_to_unified

    # Non-existent tool is a safe no-op
    sync_default_tool_to_unified(default_tool_registry, "nonexistent_tool_never_registered_xyz")

    class _DynamicClassHandler(ToolHandler):
        name = "fase3_class_sync_probe"
        category = "GENERAL"
        parallel_safe = True

        async def execute(self, args: Dict[str, Any], session: Any = None, executor: Any = None, **kw: Any) -> Any:
            return {"ok": True}

    _, dispose_cls = default_tool_registry.register_disposable(
        _DynamicClassHandler,
        name="fase3_class_sync_probe",
        aliases=["fase3_cls_alias"],
        category="GENERAL",
        parallel_safe=True,
        input_examples=[{"probe": 1}],
        defer_loading=False,
    )
    try:
        assert "fase3_class_sync_probe" in unified_tool_registry._tools
        # Re-syncing merges additional aliases and defer_loading without dropping Pydantic/handler entry
        sync_default_tool_to_unified(
            default_tool_registry,
            "fase3_class_sync_probe",
            aliases=["fase3_cls_alias_2"],
            input_examples=[{"probe": 2}],
            defer_loading=True,
        )
        merged = unified_tool_registry.get_tool("fase3_class_sync_probe")
        assert merged is not None
        assert "fase3_cls_alias_2" in merged.aliases
        assert merged.input_examples == [{"probe": 1}]
        assert merged.defer_loading is True
    finally:
        dispose_cls()

    # Existing bound entry without input_examples adopts examples passed later
    unified_tool_registry._ensure_builtins_loaded()
    dummy_name = "fase3_rich_target_tool"
    unified_tool_registry.register_tool(
        name=dummy_name,
        category="GENERAL",
        handler=lambda _a: "ok",
        description="Rich target",
    )
    try:
        sync_default_tool_to_unified(
            default_tool_registry,
            dummy_name,
            aliases=["", dummy_name, "fase3_rich_alias"],
            input_examples=[{"x": 42}],
            defer_loading=True,
        )
        rich = unified_tool_registry.get_tool(dummy_name)
        assert rich is not None
        assert rich.input_examples == [{"x": 42}]
        assert rich.defer_loading is True
        assert unified_tool_registry.resolve_name("fase3_rich_alias") == dummy_name
    finally:
        unified_tool_registry.unregister(dummy_name)


def test_sync_from_registry_respects_defer_loading_pinning_and_updates_records() -> None:
    unified_tool_registry._ensure_builtins_loaded()
    engine = ToolSearchEngine()
    unified_tool_registry.register_tool(
        name="fase3_deferred_sys_tool",
        category="SYSTEM",
        handler=lambda _a: "ok",
        description="Initial desc",
        defer_loading=True,
    )
    try:
        _sync_from_registry(engine)
        assert engine._tools["fase3_deferred_sys_tool"].is_pinned is False
        assert engine._tools["terminal"].is_pinned is True

        # Now flip defer_loading -> False and re-sync to verify update branch
        unified_tool_registry.register_tool(
            name="fase3_deferred_sys_tool",
            category="SYSTEM",
            handler=lambda _a: "ok",
            description="Updated desc",
            defer_loading=False,
        )
        _sync_from_registry(engine)
        assert engine._tools["fase3_deferred_sys_tool"].description == "Updated desc"
        assert engine._tools["fase3_deferred_sys_tool"].is_pinned is True
        assert "fase3_deferred_sys_tool" in engine._active_tools
    finally:
        unified_tool_registry.unregister("fase3_deferred_sys_tool")


def test_dynamic_tool_loader_exclude_deferred_and_list_registry_bridge() -> None:
    unified_tool_registry._ensure_builtins_loaded()

    class _FakeClient:
        model_name = "claude-sonnet-4-5"

    tools = [
        {"name": "search_tools", "description": "search", "input_schema": {"type": "object", "properties": {}}},
        {
            "name": "lsp_query",
            "description": "lsp",
            "input_schema": {"type": "object", "properties": {}},
            "defer_loading": True,
        },
        {"name": "read_file", "description": "read", "input_schema": {"type": "object", "properties": {}}},
    ]
    kept_default = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(tools, _FakeClient(), settings={})
    assert "lsp_query" in [DynamicToolLoader.schema_tool_name(t) for t in kept_default]
    assert "invoke_deferred_tool" in [DynamicToolLoader.schema_tool_name(t) for t in kept_default]

    filtered = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
        tools, _FakeClient(), settings={}, exclude_deferred=True
    )
    filtered_names = [DynamicToolLoader.schema_tool_name(t) for t in filtered]
    assert "lsp_query" not in filtered_names
    assert "read_file" in filtered_names
    assert "invoke_deferred_tool" in filtered_names

    # exclude_deferred=True without discovery tools keeps deferred tools untouched
    no_disc = DynamicToolLoader.ensure_deferred_dispatch_tool_if_caching(
        [tools[1]], _FakeClient(), settings={}, exclude_deferred=True
    )
    assert [DynamicToolLoader.schema_tool_name(t) for t in no_disc] == ["lsp_query"]

    # list_registry_tools(include_deferred=False) skips deferred tools cleanly, including bridged defaults
    _, dispose_def = default_tool_registry.register_disposable(
        ToolDefinition(
            name="fase3_bridged_def_only",
            description="Bridged deferred default",
            parameters={"type": "object", "properties": {}},
            handler=lambda _a: "ok",
        ),
        category="GENERAL",
        defer_loading=True,
    )
    try:
        unified_tool_registry._tools.pop("fase3_bridged_def_only", None)
        no_def_names = {t.name for t in unified_tool_registry.list_tools(only_available=False, include_deferred=False)}
        assert "lsp_query" not in no_def_names
        assert "fase3_bridged_def_only" not in no_def_names
    finally:
        dispose_def()


def test_auto_ptc_guidance_present_in_non_trading_prompts_without_trading_leak() -> None:
    for profile in ("coding", "research", "general"):
        compiled = compile_four_block_prompt(
            task_role="coding_agent" if profile == "coding" else "general",
            domain_profile=profile,
            task_prompt="Batch inspect modules",
            include_skills_index=False,
            include_bound_skills=False,
            include_workspace_instructions=False,
        )
        assert "execute_code" in compiled.system_prompt
        assert "monika_tools.call_tool" in compiled.system_prompt
        assert ">5" in compiled.system_prompt
        assert "MT5" not in compiled.block1_frozen_prefix


def test_read_system_logs_resolves_to_read_capability() -> None:
    assert resolve_tool_capability("read_system_logs", category="SYSTEM") == ToolCapability.READ
    assert resolve_tool_capability("read_url", category="WEB") == ToolCapability.EXTERNAL_NET


def test_registry_schema_views_and_clone_edge_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.application.analysis.tools import _registry_schema_views as rsv
    from monika.application.analysis.tools.registry import filter_supported_kwargs
    from monika.application.analysis.tools.unified_registry import _clone_schema_value

    # filter_supported_kwargs ValueError/TypeError fallback (C/non-callable object)
    assert filter_supported_kwargs(123, {"a": 1}) == {"a": 1}

    # ToolHandler base class registration hits target is None branch
    iso = ToolRegistry()
    assert iso.register(ToolHandler, name="raw_base_handler") is ToolHandler

    # _clone_schema_value non-primitive object deepcopy branch
    cloned_tuple = _clone_schema_value((1, 2))
    assert cloned_tuple == (1, 2)

    # _ensure_builtins_loaded lock-inner skip branch
    class _ToggleLock:
        def __init__(self, r: UnifiedToolRegistry) -> None:
            self._r = r

        def __enter__(self) -> None:
            self._r._builtins_loaded = True

        def __exit__(self, *args: Any) -> None:
            return None

    r_toggle = UnifiedToolRegistry(load_builtins_on_demand=True)
    setattr(r_toggle, "_lock", _ToggleLock(r_toggle))
    r_toggle._ensure_builtins_loaded()
    assert r_toggle._builtins_loaded is True

    # _enrich_description_and_schema edge branches (non-dict schema, missing/raising module docstring)
    monkeypatch.setattr(rsv, "_get_canonical_definition_index", lambda: {"edge_t": {"input_schema": {}}})

    class _NoModObj:
        __module__ = ""

    desc, sch = rsv._enrich_description_and_schema("edge_t", "", {"properties": {"x": {"type": "string"}}}, _NoModObj())
    assert desc and "x" in sch["properties"]

    class _MissingModObj:
        __module__ = "nonexistent_mod_xyz_abc"

    desc2, _ = rsv._enrich_description_and_schema("edge_t", "", {}, _MissingModObj())
    assert "edge t" in desc2

    class _BoomDocModObj:
        __module__ = "monika.application.analysis.tools.unified_registry"

    monkeypatch.setattr(
        sys.modules["monika.application.analysis.tools.unified_registry"],
        "edge_t",
        lambda: None,
        raising=False,
    )
    monkeypatch.setattr(rsv.inspect, "getdoc", lambda _fn: (_ for _ in ()).throw(RuntimeError("doc fail")))
    desc3, _ = rsv._enrich_description_and_schema("edge_t", "", {}, _BoomDocModObj())
    assert "edge t" in desc3

    # UnifiedToolRegistry._get_cached_schemas cache hit branch
    cached_first = unified_tool_registry.get_openai_tools(category="MULTI_AGENT")
    cached_second = unified_tool_registry.get_openai_tools(category="MULTI_AGENT")
    assert cached_first == cached_second

    # ProgressiveToolRegistry.load_category when get_tool returns None or duplicate
    prog = ProgressiveToolRegistry(tools_list=[{"name": "terminal"}])
    assert prog.describe_tool("terminal") == {"name": "terminal"}
    assert prog.describe_tool("totally_unknown_prog_tool_xyz") is None
    monkeypatch.setattr(prog, "get_tool", lambda _n: None)
    cat_schemas = prog.load_category("SHELL")
    assert isinstance(cat_schemas, list)

    # UnifiedToolRegistry post-domain hooks idempotency and execution
    hook_reg = UnifiedToolRegistry(load_builtins_on_demand=False)
    calls: List[str] = []

    def _on_ready() -> None:
        calls.append("ok")

    hook_reg.register_post_domain_hook(_on_ready)
    hook_reg.register_post_domain_hook(_on_ready)
    hook_reg.run_post_domain_hooks()
    assert calls == ["ok"]
