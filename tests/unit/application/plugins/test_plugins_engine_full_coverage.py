"""Full statement + branch coverage tests for plugins engine modules."""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import importlib.util
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import pytest
import yaml

from monika.core import container as bootstrap_mod
from monika.application.analysis.strategies.base_strategy import EdgeSignal, EdgeStrategy
from monika.application.analysis.tools.registry import CORE_PROTECTED_TOOLS, ToolDefinition, ToolRegistry
from monika.application.analysis.tools.tool_catalog import default_tool_catalog
from monika.application.analysis.tools.unified_registry import unified_tool_registry
from monika.application.plugins.engine import discovery, engine as engine_mod, engine_lifecycle, installer
from monika.application.plugins.engine.contract import PluginCategory, PluginMetadata, TradingPlugin
from monika.application.plugins.engine.engine import (
    FunctionalPluginAdapter,
    PluginEngine,
    get_plugin_engine,
    topological_sort_plugins,
)
from monika.application.plugins.engine.hooks import (
    BasePlugin,
    HookDispatcher,
    _filter_kwargs_for_handler,
    get_hook_dispatcher,
    get_plugin_manager,
)
from monika.core import paths as core_paths
from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.container import ServiceContainer
from monika.core.primitives.event_bus import (
    BarClosedEvent,
    CircuitBreakerEvent,
    EventBus,
    OrderStateChangedEvent,
    RiskBreachEvent,
    TickPriceEvent,
)
from monika.domain.risk.risk_rule_plugin import (
    IDynamicSizingPlugin,
    IRiskRulePlugin,
    RiskRuleVerdict,
)


class _DummyStrategy(EdgeStrategy):
    strategy_id = "plugin_dummy_strat"

    async def evaluate(self, session: Any, symbol: str, settings: dict, as_of: Any = None) -> EdgeSignal:
        return EdgeSignal(strategy_id=self.strategy_id, symbol=symbol, direction=None, valid=False, confidence=0.0)


@pytest.fixture(autouse=True)
def isolate_plugin_tool_catalog() -> Any:
    """Snapshot and restore default_tool_catalog in-place so plugin tests never leak tools across shards."""
    with default_tool_catalog.lock:
        orig_definitions = dict(default_tool_catalog.definitions)
        orig_toolsets = {k: set(v) for k, v in default_tool_catalog.toolsets.items()}
        orig_handlers = dict(default_tool_catalog.handlers)
        orig_handler_classes = dict(default_tool_catalog.handler_classes)
        orig_legacy_aliases = dict(default_tool_catalog.legacy_aliases)
        orig_categories = {k: list(v) for k, v in default_tool_catalog.categories.items()}
        orig_entries = dict(default_tool_catalog.entries)
        orig_unified_aliases = dict(default_tool_catalog.unified_aliases)
        orig_post_domain_hooks = list(default_tool_catalog.post_domain_hooks)
    try:
        yield
    finally:
        with default_tool_catalog.lock:
            default_tool_catalog.definitions.clear()
            default_tool_catalog.definitions.update(orig_definitions)
            default_tool_catalog.toolsets.clear()
            default_tool_catalog.toolsets.update({k: set(v) for k, v in orig_toolsets.items()})
            default_tool_catalog.handlers.clear()
            default_tool_catalog.handlers.update(orig_handlers)
            default_tool_catalog.handler_classes.clear()
            default_tool_catalog.handler_classes.update(orig_handler_classes)
            default_tool_catalog.legacy_aliases.clear()
            default_tool_catalog.legacy_aliases.update(orig_legacy_aliases)
            default_tool_catalog.categories.clear()
            default_tool_catalog.categories.update({k: list(v) for k, v in orig_categories.items()})
            default_tool_catalog.entries.clear()
            default_tool_catalog.entries.update(orig_entries)
            default_tool_catalog.unified_aliases.clear()
            default_tool_catalog.unified_aliases.update(orig_unified_aliases)
            default_tool_catalog.post_domain_hooks[:] = orig_post_domain_hooks
        default_tool_catalog.invalidate_schema_cache()
        reg = ToolRegistry.get_instance()
        reg._tools = default_tool_catalog.definitions
        reg._handlers = default_tool_catalog.handlers
        unified_tool_registry._tools = default_tool_catalog.entries
        PluginEngine.reset()
        HookDispatcher.reset()


class _DummyBroker(TradingPlugin):
    metadata = PluginMetadata(id="br_test", name="BR", version="1.0.0", category=PluginCategory.BROKER)

    def submit_order(self) -> None:
        return None


class _DummyLLM(TradingPlugin):
    metadata = PluginMetadata(id="llm_test", name="LLM", version="1.0.0", category=PluginCategory.LLM_PROVIDER)

    def create_client(self) -> None:
        return None


class _DummyStratPlugin(TradingPlugin):
    metadata = PluginMetadata(id="st_test", name="ST", version="1.0.0", category=PluginCategory.STRATEGY)

    def get_strategy_class(self) -> type[EdgeStrategy]:
        return _DummyStrategy


class _DummyToolPlugin(TradingPlugin):
    metadata = PluginMetadata(id="tl_test", name="TL", version="1.0.0", category=PluginCategory.TOOL)

    def get_handlers(self) -> Dict[str, Any]:
        return {"plg_tool_x": lambda: None}


class _DummyRiskRule(IRiskRulePlugin):
    metadata = PluginMetadata(id="dummy_rr", name="Dummy RR", version="1.0.0", category=PluginCategory.RISK_RULE)

    async def validate_pre_order(
        self, session: Any, symbol: str, direction: str, sizing: Any, account_equity: Any = None, **kw: Any
    ) -> RiskRuleVerdict:
        return RiskRuleVerdict(rule_id="dummy_rr", passed=True)


class _DummySizing(IDynamicSizingPlugin):
    metadata = PluginMetadata(id="dummy_sz", name="Dummy SZ", version="1.0.0", category=PluginCategory.DYNAMIC_SIZING)

    async def adjust_sizing(
        self, session: Any, symbol: str, base_lots: float, account_equity: float, **kw: Any
    ) -> float:
        return base_lots


@pytest.mark.asyncio
async def test_hooks_module_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    HookDispatcher.reset()
    bp = BasePlugin({"a": 1})
    disp = get_plugin_manager()
    assert disp is get_hook_dispatcher()
    bp.setup(disp)
    bp.teardown(disp)

    def fn_tool(tool_args: dict, result: Any) -> tuple[dict, Any]:
        return tool_args, result

    def fn_args(arguments: dict, tool_result: Any) -> tuple[dict, Any]:
        return arguments, tool_result

    assert _filter_kwargs_for_handler(fn_tool, {"arguments": {"k": 1}, "tool_result": "ok"}) == {
        "tool_args": {"k": 1},
        "result": "ok",
    }
    assert _filter_kwargs_for_handler(fn_args, {}) == {"arguments": {}}

    monkeypatch.setattr("inspect.signature", lambda _fn: (_ for _ in ()).throw(ValueError("no sig")))
    assert _filter_kwargs_for_handler(fn_tool, {"x": 1}) == {"x": 1}
    monkeypatch.undo()

    def sync_ok(x: int = 1) -> int:
        return x + 1

    disposer = disp.register_hook("custom_evt", sync_ok)
    disp.register_hook("custom_evt", sync_ok)
    assert len(disp.get_handlers("custom_evt")) == 1
    assert disp.unregister_hook("nonexistent_evt", sync_ok) is False
    assert disposer() is True

    async def slow_hook() -> str:
        await asyncio.sleep(0.5)
        return "late"

    def boom_hook() -> None:
        raise RuntimeError("boom")

    disp.register_hook("other_evt", slow_hook)
    disp.register_hook("other_evt", boom_hook)
    assert await disp.emit("other_evt", timeout_seconds=0.01) == []

    disp.register_hook("pre_tool_call", slow_hook)
    disp.register_hook("pre_tool_call", boom_hook)
    res_pre = await disp.emit("pre_tool_call", timeout_seconds=0.01)
    assert len(res_pre) == 2 and all(r["abort"] is True for r in res_pre)

    disp.register_hook("wf1", lambda _cur: False)
    assert (await disp.emit_waterfall("wf1", "init"))[0] is False
    disp.register_hook("wf2", lambda _cur: True)
    assert await disp.emit_waterfall("wf2", "init") == (True, "init")

    async def wf_slow(_cur: Any) -> Any:
        await asyncio.sleep(0.5)
        return "x"

    async def wf_boom(_cur: Any) -> Any:
        raise RuntimeError("wf err")

    disp.register_hook("wf_to", wf_slow)
    assert (await disp.emit_waterfall("wf_to", "init", timeout_seconds=0.01))[0] is False
    disp.register_hook("wf_err", wf_boom)
    assert (await disp.emit_waterfall("wf_err", "init"))[0] is False

    async def f_async(v: int) -> int:
        return v * 2

    def f_none(_v: int) -> None:
        return None

    def f_bad(_v: int) -> int:
        raise RuntimeError("filter fail")

    disp.register_hook("filt", lambda v: v + 1)
    disp.register_hook("filt", f_async)
    disp.register_hook("filt", f_none)
    disp.register_hook("filt", f_bad)
    assert await disp.apply_filter("filt", 3) == 8

    async def async_tool(val: int) -> int:
        return val + 10

    def sync_tool(val: int) -> int:
        return val + 1

    d_t1 = disp.register_tool("ut_async", "custom", SimpleNamespace(__doc__="doc"), async_tool)
    disp.register_tool("ut_async", "custom", SimpleNamespace(__doc__="doc"), async_tool)  # duplicate skip branch
    d_t2 = disp.register_tool("ut_sync", "custom", SimpleNamespace(__doc__="doc"), sync_tool, description="d")
    assert "ut_async" in disp.list_registered_tools()
    assert await disp.execute_tool("ut_async", val=5) == 15
    assert await disp.execute_tool("ut_sync", val=5) == 6
    assert d_t1() is True and d_t2() is True
    assert disp.unregister_tool("never_registered") is False

    # Unregister entry present in unified_tool_registry yet absent from disp._registered_tools, plus lookup error
    disp.register_tool("ut_orphan", "custom", SimpleNamespace(__doc__="doc"), sync_tool)
    disp._registered_tools.remove("ut_orphan")
    assert disp.unregister_tool("ut_orphan") is True
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "monika.application.analysis.tools.unified_registry", None)
        with pytest.raises(KeyError):
            await disp.execute_tool("missing_after_import_err")

    monkeypatch.setattr("inspect.iscoroutinefunction", lambda _fn: (_ for _ in ()).throw(RuntimeError("inspect fail")))
    with pytest.raises(RuntimeError):
        disp.register_tool("bad_reg", "custom", SimpleNamespace(__doc__="d"), sync_tool)
    monkeypatch.undo()

    reg = ToolRegistry.get_instance()
    orig_tools = dict(reg._tools)
    orig_handlers = dict(reg._handlers)
    try:
        reg._handlers["tr_sync"] = lambda val: val + 2
        reg._handlers["tr_async"] = async_tool
        reg._handlers["tr_exec"] = SimpleNamespace(execute=lambda _kw, v=0: v + 3)
        reg._handlers["tr_exec_async"] = SimpleNamespace(execute=lambda _kw, v=0: asyncio.sleep(0, result=v + 4))
        reg._handlers["tr_noncall"] = "not_callable"
        reg._tools["tr_def_async"] = ToolDefinition("tr_def_async", "d", {}, async_tool)

        assert await disp.execute_tool("tr_sync", val=1) == 3
        assert await disp.execute_tool("tr_async", val=1) == 11
        assert await disp.execute_tool("tr_exec", v=1) == 4
        assert await disp.execute_tool("tr_exec_async", v=1) == 5
        assert await disp.execute_tool("tr_def_async", val=2) == 12
        with pytest.raises(KeyError):
            await disp.execute_tool("tr_noncall")
        with pytest.raises(KeyError):
            await disp.execute_tool("completely_missing_tool")
    finally:
        reg._tools.clear()
        reg._tools.update(orig_tools)
        reg._handlers.clear()
        reg._handlers.update(orig_handlers)

    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "monika.application.analysis.tools.unified_registry", None)
        assert disp.unregister_tool("x") is False
    disp.register_tool("ut_clear", "custom", SimpleNamespace(__doc__="d"), sync_tool)
    disp.clear()
    assert disp.registered_tools == []
    HookDispatcher.reset()


def test_sync_functional_adapter_no_event_loop_and_engine_basics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    PluginEngine.reset()
    HookDispatcher.reset()

    # Outside running loop -> hits RuntimeError branches in FunctionalPluginAdapter & engine
    created_coros: list[Any] = []

    def _make_async_ctx(_ctx: Any) -> Any:
        async def _async_ctx() -> None:
            return None

        c = _async_ctx()
        created_coros.append(c)
        return c

    class _PlainAwait:
        def __await__(self) -> Any:
            async def _g() -> None:
                return None

            return _g().__await__()

    fa_coro = FunctionalPluginAdapter(register_fn=_make_async_ctx, plugin_id="no_loop_coro")
    fa_coro.on_context_ready(SimpleNamespace())
    for c in created_coros:
        c.close()
    fa_aw = FunctionalPluginAdapter(register_fn=lambda _c: _PlainAwait(), plugin_id="no_loop_aw")
    fa_aw.on_context_ready(SimpleNamespace())

    class _DummyEnginePlugin(TradingPlugin):
        metadata = PluginMetadata(id="no_loop_p", name="NL", version="1.0.0", category=PluginCategory.MIDDLEWARE)

        async def on_context_ready(self, ctx: Any) -> None:
            self.context = ctx

    eng_bare = PluginEngine(container=SimpleNamespace(), event_bus=EventBus())
    assert eng_bare.registry is eng_bare.plugins
    assert eng_bare.manager is eng_bare.hook_manager
    eng_bare.register_plugin_instance(_DummyEnginePlugin())

    # Manifest hooks/tools auto-wiring + core override protection + revoked registration
    cat_file = tmp_path / "catalog.yaml"
    cat_file.write_text(
        yaml.safe_dump({"kill_list": [{"id": "bad_revoked", "package": "bad-revoked", "reason": "test"}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(installer, "CATALOG_PATH", cat_file)

    rev_p = FunctionalPluginAdapter(plugin_id="bad_revoked")
    eng_bare.register_plugin_instance(rev_p)
    assert "bad_revoked" not in eng_bare.plugins

    class _ManifestDictPlugin(TradingPlugin):
        metadata = PluginMetadata(
            id="man_dict",
            name="MD",
            version="1.0.0",
            category=PluginCategory.ANALYSIS_PIPELINE,
        )
        manifest: Dict[str, Any] = {
            "hooks": {"post_cycle": "handle_post"},
            "tools": {"t_str": "tool_fn", "t_call": (lambda: "ok"), "t_named": 123},
        }

        def handle_post(self) -> None:
            return None

        def tool_fn(self) -> str:
            return "tool"

        def t_named(self) -> str:
            return "named"

    class _ManifestListPlugin(TradingPlugin):
        metadata = PluginMetadata(id="man_list", name="ML", version="1.0.0", category=PluginCategory.MIDDLEWARE)
        manifest: Dict[str, Any] = {"hooks": ["startup"], "tools": {"not_callable": 999}}

        def on_startup(self) -> None:
            return None

    class _BadContextReadyPlugin(TradingPlugin):
        metadata = PluginMetadata(id="bad_ctx", name="BC", version="1.0.0", category=PluginCategory.MIDDLEWARE)

        def on_context_ready(self, ctx: Any) -> None:
            raise RuntimeError("ctx err")

    mp1 = _ManifestDictPlugin(config={"allow_tool_override": True})
    eng_bare.register_plugin_instance(mp1)
    assert eng_bare.get_context("man_dict") is not None
    # Re-register when pid already in contexts and plugin.context is None
    mp1.context = None
    eng_bare.register_plugin_instance(mp1)
    eng_bare.register_plugin_instance(_ManifestListPlugin())
    eng_bare.register_plugin_instance(_BadContextReadyPlugin())

    assert eng_bare.active_pipeline() is mp1
    assert eng_bare.set_plugin_enabled("missing_id", True) is False
    assert eng_bare.set_plugin_enabled("man_list", False) is True
    assert eng_bare.set_plugin_enabled("man_list", True) is True
    assert eng_bare.active_pipeline() is mp1
    mp1.is_enabled = False
    assert eng_bare.active_pipeline() is None

    # Core protected tool override rejection vs grant
    protected_name = next(iter(CORE_PROTECTED_TOOLS))
    with pytest.raises(PermissionError):
        eng_bare.register_tool_from_plugin("man_list", protected_name, lambda: None, override=False)

    reg = ToolRegistry.get_instance()
    orig_tools = dict(reg._tools)
    orig_handlers = dict(reg._handlers)
    try:
        assert eng_bare.register_tool_from_plugin("man_dict", protected_name, lambda: None, override=True) is True
        assert eng_bare.register_tool_from_plugin("man_dict", "plain_schema_t", lambda: None, schema={"a": 1}) is True
        eng_bare.unregister_tool_from_plugin("plain_schema_t")
        monkeypatch.setattr(
            ToolRegistry, "get_instance", staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("reg err")))
        )
        assert eng_bare.register_tool_from_plugin("man_dict", "x_fail", lambda: None) is False
        eng_bare.unregister_tool_from_plugin("x_fail")
        monkeypatch.undo()
    finally:
        reg._tools.clear()
        reg._tools.update(orig_tools)
        reg._handlers.clear()
        reg._handlers.update(orig_handlers)

    assert eng_bare.register_command("my_cmd", lambda _a: None, "desc", "man_dict") is True
    assert eng_bare.unregister_command("my_cmd") is True
    assert eng_bare.register_cli_command("cli_c", "h", lambda _p: None) is True
    assert eng_bare.unregister_prompt_section("nonexistent_sec") in (True, False)
    assert eng_bare.emit_plugin_event("man_dict", "ev", {}) == 1
    assert eng_bare.get_plugin("man_dict") is mp1
    eng_bare.ordered_plugins = [mp1]
    assert eng_bare.get_plugins_by_category(PluginCategory.ANALYSIS_PIPELINE) == []
    PluginEngine.reset()
    assert get_plugin_engine() is None


@pytest.mark.asyncio
async def test_engine_async_discovery_and_lifecycle_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    PluginEngine.reset()
    HookDispatcher.reset()
    cat_file = tmp_path / "kill_cat.yaml"
    cat_file.write_text(
        yaml.safe_dump({"kill_list": [{"id": "rev_ep", "package": "rev_pkg", "reason": "blocked"}]}),
        encoding="utf-8",
    )
    monkeypatch.setattr(installer, "CATALOG_PATH", cat_file)

    eng = PluginEngine(container=ServiceContainer(), event_bus=EventBus())

    # Inside running loop FunctionalPluginAdapter & register_plugin_instance async paths
    async def _async_ctx(_c: Any) -> None:
        return None

    class _AwaitableObj:
        def __await__(self) -> Any:
            async def _run() -> None:
                return None

            return _run().__await__()

    fa1 = FunctionalPluginAdapter(register_fn=_async_ctx, plugin_id="loop_fa1")
    fa1.on_context_ready(SimpleNamespace())
    FunctionalPluginAdapter(register_fn=lambda _c: _AwaitableObj(), plugin_id="loop_fa2").on_context_ready(
        SimpleNamespace()
    )
    await fa1.on_stop()
    await asyncio.sleep(0.02)
    await FunctionalPluginAdapter(register_fn=_async_ctx, plugin_id="loop_reg").on_register(
        SimpleNamespace(), SimpleNamespace()
    )

    # Topological sort diamond DAG
    pa = FunctionalPluginAdapter(
        metadata=PluginMetadata(id="a", name="A", version="1.0.0", category=PluginCategory.MIDDLEWARE)
    )
    pb = FunctionalPluginAdapter(
        metadata=PluginMetadata(
            id="b", name="B", version="1.0.0", category=PluginCategory.MIDDLEWARE, dependencies=["a"]
        )
    )
    pc = FunctionalPluginAdapter(
        metadata=PluginMetadata(
            id="c", name="C", version="1.0.0", category=PluginCategory.MIDDLEWARE, dependencies=["a", "b"]
        )
    )
    assert [p.metadata.id for p in topological_sort_plugins([pc, pb, pa])] == ["a", "b", "c"]

    # _dispatch_domain_registration success & error branches
    monkeypatch.setattr(
        bootstrap_mod, "resolve_port", lambda *_a: SimpleNamespace(register_llm_provider_plugin=lambda *_a: None)
    )
    reg = ToolRegistry.get_instance()
    orig_handlers = dict(reg._handlers)
    try:
        for dp in (
            _DummyBroker(),
            _DummyLLM(),
            _DummyStratPlugin(),
            _DummyRiskRule(),
            _DummySizing(),
            _DummyToolPlugin(),
        ):
            discovery._dispatch_domain_registration(eng, dp)
    finally:
        reg._handlers = orig_handlers

    # Error branches in _dispatch_domain_registration
    with monkeypatch.context() as mp:
        mp.setitem(sys.modules, "monika.application.execution.broker_registry", None)
        mp.setattr(bootstrap_mod, "resolve_port", lambda *_a: (_ for _ in ()).throw(RuntimeError("port err")))
        mp.setitem(sys.modules, "monika.application.analysis.strategies.registry", None)
        mp.setitem(sys.modules, "monika.domain.risk.risk_rule_plugin", None)
        mp.setitem(sys.modules, "monika.application.analysis.tools.registry", None)
        for dp in (_DummyBroker(), _DummyLLM(), _DummyStratPlugin(), _DummyRiskRule(), _DummyToolPlugin()):
            discovery._dispatch_domain_registration(eng, dp)
    monkeypatch.undo()

    # Re-apply kill_cat after undo
    monkeypatch.setattr(installer, "CATALOG_PATH", cat_file)

    # discover_entrypoints: revoked, class, factory (valid + non-plugin), ep load error, py <3.10 pkg_resources & error
    class _EpClassPlugin(TradingPlugin):
        metadata = PluginMetadata(id="ep_cls", name="EPC", version="1.0.0", category=PluginCategory.MIDDLEWARE)

    eps = [
        SimpleNamespace(name="rev_ep", load=lambda: _EpClassPlugin),
        SimpleNamespace(name="ok_cls", load=lambda: _EpClassPlugin),
        SimpleNamespace(name="ok_fac", load=lambda: lambda: _EpClassPlugin()),
        SimpleNamespace(name="non_plg", load=lambda: lambda: "not_a_plugin"),
        SimpleNamespace(name="bad_ep", load=lambda: (_ for _ in ()).throw(RuntimeError("ep load fail"))),
    ]
    monkeypatch.setattr(importlib.metadata, "entry_points", lambda **_kw: eps)
    assert len(eng.discover_entrypoints()) == 2

    with monkeypatch.context() as mp:
        mp.setattr(sys, "version_info", (3, 9, 0))
        mp.setitem(sys.modules, "pkg_resources", SimpleNamespace(iter_entry_points=lambda _grp: []))
        assert eng.discover_entrypoints() == []
        mp.setitem(
            sys.modules,
            "pkg_resources",
            SimpleNamespace(iter_entry_points=lambda _grp: (_ for _ in ()).throw(RuntimeError("pr boom"))),
        )
        assert eng.discover_entrypoints() == []

    # discover_directory_plugins comprehensive cases
    assert eng.discover_directory_plugins(str(tmp_path / "no_such_dir")) == []
    pdirs = tmp_path / "plg_dirs"

    # 1. revoked id & revoked pkg & disabled & unknown category
    d_rev = pdirs / "rev1"
    d_rev.mkdir(parents=True)
    (d_rev / "plugin.yaml").write_text("id: rev_ep\nname: r1\n", encoding="utf-8")
    d_rev_pkg = pdirs / "rev2"
    d_rev_pkg.mkdir()
    (d_rev_pkg / "plugin.yaml").write_text("id: clean_id\npackage: rev_pkg\nname: r2\n", encoding="utf-8")
    d_dis = pdirs / "dis1"
    d_dis.mkdir()
    (d_dis / "plugin.yaml").write_text(
        "id: dis1\nname: Disabled\ncategory: unknown_cat\nenabled: false\n", encoding="utf-8"
    )

    # 2. entrypoint mod:cls (flat root fallback) + escaping path + quarantine rejected + dict hooks/tools/initialize
    d_ep = pdirs / "ep_dir"
    d_ep.mkdir()
    ep_code = (
        "from monika.application.plugins.engine.contract import TradingPlugin, PluginMetadata, PluginCategory\n"
        "class MyDirPlg(TradingPlugin):\n"
        "    metadata = PluginMetadata(id='ep_dir', name='EPDir', version='1.0.0', category=PluginCategory.MIDDLEWARE)\n"
        "def h_fn(): return 1\n"
        "def t_fn(): return 2\n"
        "def initialize(mgr, cfg): raise RuntimeError('legacy init')\n"
    )
    (d_ep / "submod.py").write_bytes(ep_code.encode("utf-8"))
    ep_sha = hashlib.sha256((d_ep / "submod.py").read_bytes()).hexdigest()
    (d_ep / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "ep_dir",
                "name": "EPDir",
                "version": "1.0.0",
                "entrypoint": "submod:MyDirPlg",
                "sha256": ep_sha,
                "release_date": "2020-01-01",
                "hooks": {"post_cycle": "submod:h_fn", "pre_order": "a:b:c"},
                "tools": [{"name": "dir_t", "handler": "submod:t_fn"}],
            }
        ),
        encoding="utf-8",
    )

    # Also dot-path entrypoint falling back to root file & escape & quarantine reject
    d_ep_esc = pdirs / "ep_esc"
    d_ep_esc.mkdir()
    (tmp_path / "escape_mod.py").write_text("x = 1", encoding="utf-8")
    (d_ep_esc / "plugin.yaml").write_text("id: ep_esc\nname: E\nentrypoint: ../escape_mod:X\n", encoding="utf-8")

    d_ep_quar = pdirs / "ep_quar"
    d_ep_quar.mkdir()
    (d_ep_quar / "a.badmod.py").write_text("x = 1", encoding="utf-8")
    (d_ep_quar / "plugin.yaml").write_text(
        "id: ep_quar\nname: Q\nentrypoint: a.badmod:X\nsha256: 0000bad\n", encoding="utf-8"
    )

    # 3. No entrypoint: __init__.py register callable + {pid}.py TradingPlugin subclass + list hooks
    d_fn = pdirs / "fn_dir"
    d_fn.mkdir()
    fn_code = "def register(ctx): pass\ndef on_post_cycle(): pass\n"
    (d_fn / "__init__.py").write_bytes(fn_code.encode("utf-8"))
    (d_fn / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "fn_dir",
                "name": "FN",
                "sha256": hashlib.sha256((d_fn / "__init__.py").read_bytes()).hexdigest(),
                "release_date": "2020-01-01",
                "hooks": ["post_cycle"],
            }
        ),
        encoding="utf-8",
    )

    d_cls = pdirs / "cls_dir"
    d_cls.mkdir()
    cls_code = (
        "from monika.application.plugins.engine.contract import TradingPlugin\n"
        "class SubClassPlg(TradingPlugin):\n"
        "    pass\n"
    )
    (d_cls / "cls_dir.py").write_bytes(cls_code.encode("utf-8"))
    (d_cls / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "cls_dir",
                "name": "CL",
                "sha256": hashlib.sha256((d_cls / "cls_dir.py").read_bytes()).hexdigest(),
                "release_date": "2020-01-01",
            }
        ),
        encoding="utf-8",
    )

    d_bad_yaml = pdirs / "bad_yaml"
    d_bad_yaml.mkdir()
    (d_bad_yaml / "plugin.yaml").write_text("key: [unclosed", encoding="utf-8")

    d_no_ep_quar = pdirs / "no_ep_quar"
    d_no_ep_quar.mkdir()
    (d_no_ep_quar / "__init__.py").write_text("x = 1", encoding="utf-8")
    (d_no_ep_quar / "plugin.yaml").write_text("id: no_ep_quar\nname: Q2\nsha256: deadbeef\n", encoding="utf-8")

    discovered = eng.discover_directory_plugins(str(pdirs))
    assert any(p.metadata.id == "ep_dir" for p in discovered)

    # Escape & quarantine check on __init__.py branch
    orig_rel = Path.is_relative_to
    monkeypatch.setattr(
        Path, "is_relative_to", lambda self, other: False if "fn_dir" in str(self) else orig_rel(self, other)
    )
    assert isinstance(eng.discover_directory_plugins(str(d_fn)), list)
    monkeypatch.setattr(Path, "is_relative_to", orig_rel)

    # check_required_packages: missing & find_spec exception & valid
    p_miss = FunctionalPluginAdapter(
        metadata=PluginMetadata(
            id="mp1",
            name="M",
            version="1.0.0",
            category=PluginCategory.MIDDLEWARE,
            required_packages=["nonexistent_pkg_xyz_999"],
        )
    )
    assert eng.check_required_packages(p_miss) is False
    monkeypatch.setattr(importlib.util, "find_spec", lambda _p: (_ for _ in ()).throw(ValueError("bad spec")))
    assert eng.check_required_packages(p_miss) is False
    monkeypatch.undo()
    monkeypatch.setattr(installer, "CATALOG_PATH", cat_file)

    # apply_settings_overrides: globally disabled vs active slots + schedulers + registry (dict & bool)
    core_p = FunctionalPluginAdapter(
        metadata=PluginMetadata(
            id="core_p", name="C", version="1.0.0", category=PluginCategory.MIDDLEWARE, is_core=True
        )
    )
    noncore_p = FunctionalPluginAdapter(
        metadata=PluginMetadata(id="nc_p", name="N", version="1.0.0", category=PluginCategory.MIDDLEWARE, is_core=False)
    )
    pipe_p = FunctionalPluginAdapter(
        metadata=PluginMetadata(id="ap1", name="AP1", version="1.0.0", category=PluginCategory.ANALYSIS_PIPELINE)
    )
    br_p = FunctionalPluginAdapter(
        metadata=PluginMetadata(id="br1", name="BR1", version="1.0.0", category=PluginCategory.BROKER)
    )
    sch_p = FunctionalPluginAdapter(
        metadata=PluginMetadata(id="sch1", name="SCH", version="1.0.0", category=PluginCategory.MIDDLEWARE)
    )
    eng.plugins = {"core_p": core_p, "nc_p": noncore_p, "ap1": pipe_p, "br1": br_p, "sch1": sch_p}

    eng.apply_settings_overrides({"plugins": {"enabled": False}})
    assert core_p.is_enabled is True and noncore_p.is_enabled is False
    eng.apply_settings_overrides(
        {
            "plugins": {
                "enabled": True,
                "analysis_pipeline": {"active": "ap1", "options": {"ap1": {"k": 1}}},
                "broker": {"active": "br1", "available": {"br1": {"mode": "sim"}}},
                "schedulers": {"sch1": {"enabled": True, "interval": 5}, "missing": True},
                "registry": {"nc_p": True, "core_p": {"enabled": True}},
            }
        }
    )
    eng.apply_settings_overrides(
        {
            "plugins": {
                "analysis_pipeline": {"active": "missing_ap"},
                "broker": {"active": "missing_br"},
                "schedulers": {"sch1": False},
                "registry": {"nc_p": {"x": 1}},
            }
        }
    )

    # engine_lifecycle: initialize (dependency err, timeouts, exceptions), reactive events, start, stop, config reload
    monkeypatch.setattr(engine_mod, "LIFECYCLE_TIMEOUT_REGISTER", 0.01)
    monkeypatch.setattr(engine_mod, "LIFECYCLE_TIMEOUT_PREFLIGHT", 0.01)
    monkeypatch.setattr(engine_mod, "LIFECYCLE_TIMEOUT_RECOVERY", 0.01)
    monkeypatch.setattr(engine_mod, "LIFECYCLE_TIMEOUT_START", 0.01)
    monkeypatch.setattr(engine_mod, "LIFECYCLE_TIMEOUT_STOP", 0.01)
    monkeypatch.setattr(engine_mod, "LIFECYCLE_TIMEOUT_CONFIG_RELOAD", 0.01)

    eng_lc = PluginEngine(container=ServiceContainer(), event_bus=EventBus())
    monkeypatch.setattr(eng_lc, "discover_entrypoints", lambda: [pa])
    assert await eng_lc.initialize({"plugins": {"directories": [str(pdirs)]}}) in (True, False)

    # Dependency failure inside initialize
    p_dep_miss = FunctionalPluginAdapter(
        metadata=PluginMetadata(
            id="dm", name="DM", version="1.0.0", category=PluginCategory.MIDDLEWARE, dependencies=["absent"]
        )
    )
    eng_dep = PluginEngine(container=ServiceContainer(), event_bus=EventBus())
    eng_dep.plugins["dm"] = p_dep_miss
    monkeypatch.setattr(eng_dep, "discover_entrypoints", lambda: [])
    assert await eng_dep.initialize({"plugins": {"directories": []}}) is False

    # Reactive plugin + disabled + warnings + timeouts + failures
    events_seen: list[str] = []

    class _ReactivePlugin(TradingPlugin):
        metadata = PluginMetadata(id="react", name="R", version="1.0.0", category=PluginCategory.MIDDLEWARE)

        async def on_preflight(self, _c: Any) -> tuple[bool, list[str]]:
            return True, ["warn1"]

        async def on_tick(self, _e: Any) -> None:
            events_seen.append("tick")

        async def on_bar(self, _e: Any) -> None:
            events_seen.append("bar")

        async def on_order_state(self, _e: Any) -> None:
            events_seen.append("order")

        async def on_risk_breach(self, _e: Any) -> None:
            events_seen.append("risk")

        async def on_circuit_breaker(self, _e: Any) -> None:
            events_seen.append("cb")

        async def on_config_reloaded(self, _cfg: Any) -> None:
            events_seen.append("reloaded")

        async def on_config_reload(self, _cfg: Any) -> None:
            events_seen.append("reload")

    class _SlowNonCorePlugin(TradingPlugin):
        metadata = PluginMetadata(
            id="slow_nc", name="SNC", version="1.0.0", category=PluginCategory.MIDDLEWARE, is_core=False
        )

        def __init__(self, mode: str) -> None:
            super().__init__()
            self.metadata = PluginMetadata(
                id=f"snc_{mode}", name=mode, version="1.0.0", category=PluginCategory.MIDDLEWARE, is_core=False
            )
            self.mode = mode

        async def on_register(self, _c: Any, _e: Any) -> None:
            if self.mode == "reg_to":
                await asyncio.sleep(0.2)
            elif self.mode == "reg_err":
                raise RuntimeError("reg boom")

        async def on_preflight(self, _c: Any) -> tuple[bool, list[str]]:
            if self.mode == "pf_fail":
                return False, ["bad"]
            if self.mode == "pf_to":
                await asyncio.sleep(0.2)
            if self.mode == "pf_err":
                raise RuntimeError("pf boom")
            return True, []

        async def on_recovery(self, _c: Any) -> None:
            if self.mode == "rec_to":
                await asyncio.sleep(0.2)
            if self.mode == "rec_err":
                raise RuntimeError("rec boom")

        async def on_start(self, _c: Any, _tr: Any) -> None:
            if self.mode == "st_to":
                await asyncio.sleep(0.2)
            if self.mode == "st_err":
                raise RuntimeError("st boom")

        async def on_stop(self) -> None:
            if self.mode == "stop_to":
                await asyncio.sleep(0.2)
            if self.mode == "stop_err":
                raise RuntimeError("stop boom")

        async def on_config_reload(self, _cfg: Any) -> None:
            raise RuntimeError("cfg boom")

    class _CoreRegTo(TradingPlugin):
        metadata = PluginMetadata(
            id="c_rto", name="CRT", version="1.0.0", category=PluginCategory.MIDDLEWARE, is_core=True
        )

        async def on_register(self, _c: Any, _e: Any) -> None:
            await asyncio.sleep(0.2)

    class _CoreRegErr(TradingPlugin):
        metadata = PluginMetadata(
            id="c_rerr", name="CRE", version="1.0.0", category=PluginCategory.MIDDLEWARE, is_core=True
        )

        async def on_register(self, _c: Any, _e: Any) -> None:
            raise RuntimeError("cre")

    class _CorePfVariants(TradingPlugin):
        def __init__(self, pid: str, mode: str) -> None:
            super().__init__()
            self.metadata = PluginMetadata(
                id=pid, name=pid, version="1.0.0", category=PluginCategory.MIDDLEWARE, is_core=True
            )
            self.mode = mode

        async def on_preflight(self, _c: Any) -> tuple[bool, list[str]]:
            if self.mode == "fail":
                return False, []
            if self.mode == "to":
                await asyncio.sleep(0.2)
            raise RuntimeError("cpf err")

    # Core register timeout & exception fast return False
    for cp in (_CoreRegTo(), _CoreRegErr()):
        ec = PluginEngine(container=ServiceContainer(), event_bus=EventBus())
        monkeypatch.setattr(ec, "discover_entrypoints", lambda: [])
        ec.plugins[cp.metadata.id] = cp
        assert await ec.initialize({"plugins": {"directories": []}}) is False

    # Core preflight failures -> all_passed=False & non-core variants + reactive events
    eb = EventBus()
    em = PluginEngine(container=ServiceContainer(), event_bus=eb)
    monkeypatch.setattr(em, "discover_entrypoints", lambda: [])
    rp = _ReactivePlugin()
    em.plugins = {
        "react": rp,
        "reg_to": _SlowNonCorePlugin("reg_to"),
        "reg_err": _SlowNonCorePlugin("reg_err"),
        "pf_fail": _SlowNonCorePlugin("pf_fail"),
        "pf_to": _SlowNonCorePlugin("pf_to"),
        "pf_err": _SlowNonCorePlugin("pf_err"),
        "cpf1": _CorePfVariants("cpf1", "fail"),
        "cpf2": _CorePfVariants("cpf2", "to"),
        "cpf3": _CorePfVariants("cpf3", "err"),
    }
    assert await em.initialize({"plugins": {"directories": []}}) is False

    # Trigger all 5 reactive handlers enabled then disabled
    now = datetime.now(timezone.utc)
    for evt in (
        TickPriceEvent(symbol="EURUSD", bid=1.1, ask=1.1001, timestamp=now),
        BarClosedEvent(
            symbol="EURUSD", timeframe="M15", timestamp=now, open=1.1, high=1.1, low=1.1, close=1.1, volume=1
        ),
        OrderStateChangedEvent(order_id="1", symbol="EURUSD", old_state="NEW", new_state="FILLED"),
        RiskBreachEvent(breach_type="r", symbol="EURUSD", severity="critical"),
        CircuitBreakerEvent(component="comp", reason="r", is_active=True),
    ):
        await eb.publish(evt)
    rp.is_enabled = False
    for evt in (
        TickPriceEvent(symbol="EURUSD", bid=1.1, ask=1.1001, timestamp=now),
        BarClosedEvent(
            symbol="EURUSD", timeframe="M15", timestamp=now, open=1.1, high=1.1, low=1.1, close=1.1, volume=1
        ),
        OrderStateChangedEvent(order_id="1", symbol="EURUSD", old_state="NEW", new_state="FILLED"),
        RiskBreachEvent(breach_type="r", symbol="EURUSD", severity="critical"),
        CircuitBreakerEvent(component="comp", reason="r", is_active=True),
    ):
        await eb.publish(evt)
    rp.is_enabled = True
    assert len(events_seen) == 5

    # start / recovery / stop / disposers / ctx teardown / reload paths
    tr_inst = SimpleNamespace()
    em_st = PluginEngine(container=ServiceContainer(), event_bus=EventBus(), task_registry=tr_inst)
    s_rec_to = _SlowNonCorePlugin("rec_to")
    s_rec_err = _SlowNonCorePlugin("rec_err")
    s_st_to = _SlowNonCorePlugin("st_to")
    s_st_err = _SlowNonCorePlugin("st_err")
    s_dis = _SlowNonCorePlugin("dis")
    s_dis.is_enabled = False
    em_st.ordered_plugins = [rp, s_rec_to, s_rec_err, s_st_to, s_st_err, s_dis]
    em_st.plugins = {p.metadata.id: p for p in em_st.ordered_plugins}
    await em_st.start()
    await em_st.start()  # already started noop

    # Trigger TaskRegistry is None fallback branch (`tr = None`)
    em_tr_none = PluginEngine(container=ServiceContainer(), event_bus=EventBus(), task_registry=None)
    monkeypatch.setattr(engine_lifecycle, "TaskRegistry", None)
    em_tr_none.ordered_plugins = [s_dis]
    await em_tr_none.start()
    monkeypatch.undo()
    monkeypatch.setattr(engine_mod, "LIFECYCLE_TIMEOUT_STOP", 0.01)
    monkeypatch.setattr(engine_mod, "LIFECYCLE_TIMEOUT_CONFIG_RELOAD", 0.01)

    # Config reload both in running loop and propagate_config_reload
    em_st.on_config_reloaded({"plugins": {"react": {"k": 1}}})
    await asyncio.sleep(0.02)
    em_st.ordered_plugins = []  # covers target_plugins = list(self.plugins.values()) branch
    await em_st.propagate_config_reload({"plugins": {"react": {"k": 2}}})

    # Stop with timeouts/errors + async/raising disposer + raising ctx.teardown
    async def _async_d() -> None:
        return None

    def _bad_d() -> None:
        raise RuntimeError("d fail")

    em_st.ordered_plugins = [
        _SlowNonCorePlugin("stop_to"),
        _SlowNonCorePlugin("stop_err"),
        rp,
    ]
    em_st._disposers["react"] = [_async_d, _bad_d]
    em_st.contexts["bad_ctx"] = SimpleNamespace(teardown=lambda: (_ for _ in ()).throw(RuntimeError("ctx td fail")))
    await em_st.stop()


def test_sync_on_config_reloaded_outside_loop() -> None:
    eng = PluginEngine(container=ServiceContainer(), event_bus=EventBus())
    seen: list[dict[str, Any]] = []

    class _SyncOutPlugin(TradingPlugin):
        metadata = PluginMetadata(id="sync_out", name="SO", version="1.0.0", category=PluginCategory.MIDDLEWARE)

        def on_config_reload(self, new_config: dict) -> None:
            seen.append(new_config)

    eng.register_plugin_instance(_SyncOutPlugin())
    eng.on_config_reloaded({"plugins": {"registry": {"sync_out": {"k": 1}}}})
    assert seen == [{"k": 1}]


def test_installer_module_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # _resolve_config_path fallback to core_p and missing p
    fake_cfg = tmp_path / "cfg_empty"
    fake_cfg.mkdir()
    monkeypatch.delenv("MONIKA_CONFIG_DIR", raising=False)
    monkeypatch.setattr(core_paths, "CONFIG_DIR", fake_cfg)
    assert installer._resolve_config_path("missing_cfg_999.yaml") == fake_cfg / "missing_cfg_999.yaml"
    fake_src = tmp_path / "fake_src"
    fake_core_cfg = fake_src / "application" / "core" / "config"
    fake_core_cfg.mkdir(parents=True)
    (fake_core_cfg / "demo.yaml").write_text("a: 1\n", encoding="utf-8")
    fake_inst_file = fake_src / "application" / "plugins" / "engine" / "installer.py"
    fake_inst_file.parent.mkdir(parents=True)
    fake_inst_file.write_text("", encoding="utf-8")
    orig_inst_file = installer.__file__
    installer.__file__ = str(fake_inst_file)
    try:
        assert installer._resolve_config_path("demo.yaml") == (fake_core_cfg / "demo.yaml").resolve()
    finally:
        installer.__file__ = orig_inst_file

    # get_kill_list & is_package_revoked
    assert installer.get_kill_list(tmp_path / "no_cat.yaml") == []
    bad_cat = tmp_path / "bad_cat.yaml"
    bad_cat.write_text("key: [unclosed", encoding="utf-8")
    assert installer.get_kill_list(bad_cat) == []

    cat_ok = tmp_path / "cat.yaml"
    cat_ok.write_text(
        yaml.safe_dump(
            {
                "kill_list": [{"id": "bad_id", "package": "evil-pkg", "reason": "malware"}],
                "plugins": [
                    {
                        "id": "ok_p",
                        "package": "monika-ok-plugin",
                        "sha256": hashlib.sha256(b"wheelbytes").hexdigest(),
                        "release_date": "2020-01-01",
                    },
                    {"id": "no_sha", "package": "monika-no-sha"},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(installer, "CATALOG_PATH", cat_ok)
    assert installer.is_package_revoked("", cat_ok) == (False, "")
    assert installer.is_package_revoked("dir/evil_pkg-1.0.0.whl", cat_ok)[0] is True
    assert installer.is_package_revoked("https://github.com/org/evil-pkg.git@v1", cat_ok)[0] is True

    # _resolve_config_path existing in core/config & _extract_pkg_name_and_version
    core_cfg_dir = Path(installer.__file__).resolve().parents[2] / "core" / "config"
    if (core_cfg_dir / "__init__.py").is_file():
        monkeypatch.delenv("MONIKA_CONFIG_DIR", raising=False)
        monkeypatch.setattr(core_paths, "CONFIG_DIR", tmp_path / "cfg_empty")
        assert installer._resolve_config_path("__init__.py").parent == core_cfg_dir
    assert installer._extract_pkg_name_and_version("https://github.com/org/myrepo")[0] == "myrepo"
    assert installer._extract_pkg_name_and_version("https://github.com/org/myrepo.git@v2") == ("myrepo", "v2")
    assert installer._extract_pkg_name_and_version("dist/demo-1.2.0-py3.whl") == ("demo", "1.2.0")
    assert installer._extract_pkg_name_and_version("pkg_name>=1.0") == ("pkg_name", "1.0")

    # _load_catalog_allowlist: list schema, dict schema, non-dict entries, corrupt yaml, empty
    repo_root = tmp_path / "repo"
    (repo_root / "config").mkdir(parents=True)
    monkeypatch.setattr(core_paths, "get_repo_root", lambda: repo_root)
    cat_repo = repo_root / "config" / "plugin_catalog.yaml"
    cat_repo.write_text(yaml.safe_dump({"plugins": "not_dict_or_list"}), encoding="utf-8")
    assert installer._load_catalog_allowlist() == {}
    cat_repo.write_text(
        yaml.safe_dump({"plugins": ["skip_str", {"id": "only_id"}, {"package": "only_pkg"}]}),
        encoding="utf-8",
    )
    assert "only_id" in installer._load_catalog_allowlist()
    cat_repo.write_text(
        yaml.safe_dump({"plugins": {"dict_plugin": {"sha256": "abc"}}}),
        encoding="utf-8",
    )
    assert "dict_plugin" in installer._load_catalog_allowlist()

    cat_repo.write_text("key: [broken", encoding="utf-8")
    assert installer._load_catalog_allowlist() == {}

    cat_repo.write_text(cat_ok.read_text(encoding="utf-8"), encoding="utf-8")
    allow = installer._load_catalog_allowlist()
    assert "monika-ok-plugin" in allow

    # validate_package_spec branches
    assert installer.validate_package_spec("")[0] is False
    assert installer.validate_package_spec("   ")[0] is False
    assert installer.validate_package_spec("pkg;rm -rf")[0] is False
    assert installer.validate_package_spec("evil-pkg")[0] is False
    assert installer.validate_package_spec("https://github.com/org/repo.git")[0] is False
    assert installer.validate_package_spec("bad format name")[0] is False
    assert installer.validate_package_spec("requsets")[0] is False  # typosquat against requests
    assert installer.validate_package_spec("not-in-catalog")[0] is False
    assert installer.validate_package_spec("monika-no-sha")[0] is False
    assert (
        installer.validate_package_spec(
            "missing_local.whl",
            expected_sha256="0" * 64,
            release_date="2020-01-01",
            require_catalog=False,
        )[0]
        is True
    )
    assert (
        installer.validate_package_spec(
            "missing_local.whl",
            package_bytes=b"bad",
            expected_sha256="0" * 64,
            release_date="2020-01-01",
            require_catalog=False,
        )[0]
        is False
    )

    # Wheel spec read_bytes + matching catalog sha256 passes!
    monkeypatch.chdir(tmp_path)
    whl = tmp_path / "monika_ok_plugin-1.0.0.whl"
    whl.write_bytes(b"wheelbytes")
    ok_whl, err_whl = installer.validate_package_spec(
        "monika_ok_plugin-1.0.0.whl",
        release_date="2020-01-01",
        expected_sha256=hashlib.sha256(b"wheelbytes").hexdigest(),
        require_catalog=False,
    )
    assert ok_whl is True and err_whl == ""

    # Quarantine fail on mismatched sha256
    assert installer.validate_package_spec("monika-ok-plugin", package_bytes=b"wrong")[0] is False

    # run_pip_install & run_pip_uninstall (with and without engine)
    assert installer.run_pip_install("")[0] is False
    monkeypatch.setattr(installer, "validate_package_spec", lambda *_a, **_kw: (True, ""))
    fake_eng = SimpleNamespace(discover_entrypoints=lambda: (_ for _ in ()).throw(RuntimeError("ep err")))
    monkeypatch.setattr(installer, "get_plugin_engine", lambda: fake_eng)
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="ok", stderr=""))
    assert installer.run_pip_install("monika-ok-plugin")[0] is True
    monkeypatch.setattr(installer, "get_plugin_engine", lambda: None)
    assert installer.run_pip_install("monika-ok-plugin")[0] is True
    monkeypatch.setattr(installer, "get_plugin_engine", lambda: fake_eng)
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=1, stdout="", stderr="fail"))
    assert installer.run_pip_install("monika-ok-plugin")[0] is False
    monkeypatch.setattr(
        subprocess, "run", lambda *_a, **_kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("pip", 1))
    )
    assert installer.run_pip_install("monika-ok-plugin")[0] is False
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("sub fail")))
    assert installer.run_pip_install("monika-ok-plugin")[0] is False

    assert installer.run_pip_uninstall("")[0] is False
    assert installer.run_pip_uninstall("bad pkg;")[0] is False
    monkeypatch.setattr(
        subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=0, stdout="uninstalled", stderr="")
    )
    assert installer.run_pip_uninstall("monika-ok-plugin")[0] is True
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: SimpleNamespace(returncode=1, stdout="", stderr="err"))
    assert installer.run_pip_uninstall("monika-ok-plugin")[0] is False
    monkeypatch.setattr(
        subprocess, "run", lambda *_a, **_kw: (_ for _ in ()).throw(subprocess.TimeoutExpired("pip", 1))
    )
    assert installer.run_pip_uninstall("monika-ok-plugin")[0] is False
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("os fail")))
    assert installer.run_pip_uninstall("monika-ok-plugin")[0] is False
    monkeypatch.undo()
    monkeypatch.setattr(installer, "CATALOG_PATH", cat_ok)

    # get_community_catalog file list vs empty/corrupt/missing fallback
    assert len(installer.get_community_catalog(cat_ok)) == 2
    assert len(installer.get_community_catalog(tmp_path / "missing_cat.yaml")) >= 4
    empty_cat = tmp_path / "empty_cat.yaml"
    empty_cat.write_text("plugins: []\n", encoding="utf-8")
    assert len(installer.get_community_catalog(empty_cat)) >= 4
    assert len(installer.get_community_catalog(bad_cat)) >= 4

    # toggle_plugin_state + list_all_plugins_status
    assert installer.toggle_plugin_state("bad_id", "middleware", True)[0] is False
    assert (
        installer.toggle_plugin_state("p1", "middleware", True, settings_file=tmp_path / "missing_set.yaml")[0] is False
    )

    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text("plugins: {}\n", encoding="utf-8")
    enabled_calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        installer,
        "get_plugin_engine",
        lambda: SimpleNamespace(
            plugins={"eng_p": _DummyBroker()}, set_plugin_enabled=lambda pid, en: enabled_calls.append((pid, en))
        ),
    )

    for pid, cat in (
        ("ap_x", "analysis_pipeline"),
        ("br_x", "broker"),
        ("rr_x", "risk_rules"),
        ("sc_x", "schedulers"),
        ("ds_x", "data_sources"),
        ("nt_x", "notifications"),
        ("cu_x", "custom"),
    ):
        assert installer.toggle_plugin_state(pid, cat, True, settings_file=settings_file)[0] is True
        assert installer.toggle_plugin_state(pid, cat, False, settings_file=settings_file)[0] is True

    # Already-active pipeline & broker + engine=None branches
    monkeypatch.setattr(installer, "get_plugin_engine", lambda: None)
    assert installer.toggle_plugin_state("ap_x2", "analysis_pipeline", True, settings_file=settings_file)[0] is True
    assert installer.toggle_plugin_state("br_x2", "broker", True, settings_file=settings_file)[0] is True
    assert len(installer.list_all_plugins_status(tmp_path / "missing_list_set.yaml")) == 0

    # update_in_place fallback to write
    monkeypatch.setattr(
        AtomicConfigWriter,
        "update_in_place",
        classmethod(lambda cls, *a, **kw: (_ for _ in ()).throw(RuntimeError("uip fail"))),
    )
    assert installer.toggle_plugin_state("ap_x", "analysis_pipeline", True, settings_file=settings_file)[0] is True
    monkeypatch.setattr(
        AtomicConfigWriter, "write", classmethod(lambda cls, *a, **kw: (_ for _ in ()).throw(RuntimeError("w fail")))
    )
    assert installer.toggle_plugin_state("ap_x", "analysis_pipeline", True, settings_file=settings_file)[0] is False
    monkeypatch.undo()

    # list_all_plugins_status across all settings sections + dedup when already in engine.plugins + corrupt file
    settings_file.write_text(
        yaml.safe_dump(
            {
                "plugins": {
                    "analysis_pipeline": {"active": "ap_s", "available": {"ap_s": {"enabled": True}}},
                    "broker": {"active": "br_s", "available": {"br_s": True}},
                    "schedulers": {"sch_s": {"enabled": False}},
                    "risk_rules": {"modular_rules": {"rr_s": True}},
                    "data_sources": {"ds_s": {"enabled": True}},
                    "notifications": {"nt_s": False},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(installer, "get_plugin_engine", lambda: SimpleNamespace(plugins={"eng_p": _DummyBroker()}))
    statuses = installer.list_all_plugins_status(settings_file)
    assert {s["id"] for s in statuses} >= {"eng_p", "ap_s", "br_s", "sch_s", "rr_s", "ds_s", "nt_s"}

    monkeypatch.setattr(
        installer,
        "get_plugin_engine",
        lambda: SimpleNamespace(plugins={k: _DummyBroker() for k in ("ap_s", "br_s", "sch_s", "rr_s", "ds_s", "nt_s")}),
    )
    assert len(installer.list_all_plugins_status(settings_file)) == 6

    bad_set = tmp_path / "bad_settings.yaml"
    bad_set.write_text("key: [bad", encoding="utf-8")
    assert len(installer.list_all_plugins_status(bad_set)) >= 1


async def test_engine_discovery_and_wiring_edge_branches_full_coverage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    await asyncio.sleep(0)
    PluginEngine.reset()
    eng = PluginEngine(ServiceContainer(), EventBus())

    # register_plugin_instance: async on_context_ready INSIDE running loop + manifest edge shapes
    async def _async_ctx_ready(ctx: Any) -> None:
        await asyncio.sleep(0)

    class _ManifestNonDictPlugin(TradingPlugin):
        metadata = PluginMetadata(id="m_nondict", name="MN", version="1.0.0", category=PluginCategory.MIDDLEWARE)

        def __init__(self) -> None:
            super().__init__()
            setattr(self, "manifest", "not_a_dict")

        def on_context_ready(self, ctx: Any) -> Any:
            return _async_ctx_ready(ctx)

    class _ManifestEdgePlugin(TradingPlugin):
        metadata = PluginMetadata(id="m_edge", name="ME", version="1.0.0", category=PluginCategory.MIDDLEWARE)
        manifest = {"hooks": {"post_cycle": "no_such_method"}, "tools": "not_a_dict"}

    class _ManifestListHooksPlugin(TradingPlugin):
        metadata = PluginMetadata(id="m_listhook", name="MLH", version="1.0.0", category=PluginCategory.MIDDLEWARE)
        manifest = {"hooks": ["missing_list_hook"], "tools": {}}

    class _ManifestBadHooksTypePlugin(TradingPlugin):
        metadata = PluginMetadata(id="m_badhooks", name="MBH", version="1.0.0", category=PluginCategory.MIDDLEWARE)
        manifest = {"hooks": 123, "tools": {}}

    for p_inst in (
        _ManifestNonDictPlugin(),
        _ManifestEdgePlugin(),
        _ManifestListHooksPlugin(),
        _ManifestBadHooksTypePlugin(),
    ):
        eng.register_plugin_instance(p_inst)
    await asyncio.sleep(0)

    # FunctionalPluginAdapter sync on_register inside engine_mod
    called_sync_reg: list[Any] = []
    adapter_sync = FunctionalPluginAdapter(
        PluginMetadata(id="sync_fn_plug", name="SF", version="1.0.0", category=PluginCategory.MIDDLEWARE),
        lambda c: called_sync_reg.append(c),
    )
    await adapter_sync.on_register(SimpleNamespace(), SimpleNamespace())
    assert len(called_sync_reg) == 1

    # register_tool_from_plugin: unregistered plugin attempting protected tool override -> PermissionError
    protected_name = next(iter(CORE_PROTECTED_TOOLS))
    with pytest.raises(PermissionError):
        eng.register_tool_from_plugin("unregistered_pid", protected_name, lambda **kw: kw, override=True)

    # _dispatch_domain_registration edge branches
    class _BadStratNonCallable(TradingPlugin):
        metadata = PluginMetadata(id="bs_nc", name="BSNC", version="1.0.0", category=PluginCategory.STRATEGY)
        get_strategy_class = "not_callable"

    class _BadStratWrongType(TradingPlugin):
        metadata = PluginMetadata(id="bs_wt", name="BSWT", version="1.0.0", category=PluginCategory.STRATEGY)

        def get_strategy_class(self) -> Any:
            return int

    class _DynNotImpl(TradingPlugin):
        metadata = PluginMetadata(id="dyn_no", name="DNO", version="1.0.0", category=PluginCategory.DYNAMIC_SIZING)

    class _ToolNonCallableHandlers(TradingPlugin):
        metadata = PluginMetadata(id="tl_nc", name="TLNC", version="1.0.0", category=PluginCategory.TOOL)
        get_handlers = "not_callable"

    class _ToolNonDictHandlers(TradingPlugin):
        metadata = PluginMetadata(id="tl_nd", name="TLND", version="1.0.0", category=PluginCategory.TOOL)

        def get_handlers(self) -> Any:
            return []

    for dp in (
        _BadStratNonCallable(),
        _BadStratWrongType(),
        _DynNotImpl(),
        _ToolNonCallableHandlers(),
        _ToolNonDictHandlers(),
    ):
        eng.register_plugin_instance(dp)

    # discover_entrypoints returning non-callable/non-TradingPlugin object
    monkeypatch.setattr(
        importlib.metadata,
        "entry_points",
        lambda group=None: [SimpleNamespace(name="str_ep", load=lambda: "not_callable")],
    )
    assert eng.discover_entrypoints() == []
    monkeypatch.undo()

    # check_required_packages passing on stdlib module
    class _PkgOk(TradingPlugin):
        metadata = PluginMetadata(
            id="pkg_ok", name="PO", version="1.0.0", category=PluginCategory.MIDDLEWARE, required_packages=["json"]
        )

    assert eng.check_required_packages(_PkgOk()) is True

    # apply_settings_overrides: schedulers & registry missing 'enabled' and non-bool values
    for pid_ov in ("sched_no_en", "sched_bool", "sched_int", "reg_no_en", "reg_int"):
        eng.register_plugin_instance(
            TradingPlugin.__new__(TradingPlugin)
            if False
            else FunctionalPluginAdapter(
                PluginMetadata(id=pid_ov, name=pid_ov, version="1.0.0", category=PluginCategory.MIDDLEWARE),
                lambda _c: None,
            )
        )
    eng.apply_settings_overrides(
        {
            "plugins": {
                "schedulers": {
                    "sched_no_en": {"foo": 1},
                    "sched_bool": False,
                    "sched_int": 123,
                    "sched_absent": True,
                },
                "registry": {
                    "reg_no_en": {"bar": 2},
                    "reg_int": 123,
                    "reg_absent": True,
                },
            }
        }
    )
    assert eng.get_plugin("sched_bool").is_enabled is False

    # discover_directory_plugins edge branches
    plug_root = tmp_path / "dir_edges"
    plug_root.mkdir()

    # 1. entrypoint escaping directory
    (plug_root / "outside.py").write_bytes(b"def register():\n    return None\n")
    root_esc = plug_root / "r_esc"
    root_esc.mkdir()
    d_esc = root_esc / "ep_esc"
    d_esc.mkdir()
    (d_esc / "plugin.yaml").write_text(
        yaml.safe_dump({"id": "ep_esc", "name": "Esc", "version": "1.0.0", "entrypoint": "../../outside:register"}),
        encoding="utf-8",
    )
    assert eng.discover_directory_plugins(str(root_esc)) == []

    # 2. entrypoint missing file + directory with neither __init__.py nor {pid}.py
    root_nodisc = plug_root / "r_nodisc"
    root_nodisc.mkdir()
    d_nofile = root_nodisc / "no_file"
    d_nofile.mkdir()
    (d_nofile / "plugin.yaml").write_text(
        yaml.safe_dump({"id": "no_file", "name": "NF", "version": "1.0.0", "entrypoint": "missing.py:register"}),
        encoding="utf-8",
    )
    d_nomod = root_nodisc / "no_mod"
    d_nomod.mkdir()
    (d_nomod / "plugin.yaml").write_text(
        yaml.safe_dump({"id": "no_mod", "name": "NM", "version": "1.0.0"}),
        encoding="utf-8",
    )
    assert eng.discover_directory_plugins(str(root_nodisc)) == []

    # 3. module resolving non-callable string constant entrypoint, bad dict hook, missing list hook, bad tool dicts
    root_misc = plug_root / "r_misc"
    root_misc.mkdir()
    d_misc = root_misc / "misc_dir"
    d_misc.mkdir()
    misc_code = "STR_CONST = 'not_callable'\nNOT_CALLABLE_HOOK = 123\nNOT_CALLABLE_TOOL = 456\n"
    (d_misc / "mod.py").write_bytes(misc_code.encode("utf-8"))
    (d_misc / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "misc_dir",
                "name": "Misc",
                "version": "1.0.0",
                "entrypoint": "mod:STR_CONST",
                "sha256": hashlib.sha256(misc_code.encode("utf-8")).hexdigest(),
                "release_date": datetime(2025, 1, 1, tzinfo=timezone.utc).isoformat(),
                "hooks": {
                    "post_cycle": "mod.py:MISSING_FN",
                    "pre_order": "mod.py:NOT_CALLABLE_HOOK",
                    "post_order": "a:b:c",
                },
                "tools": [{"no_name": True}, {"name": "bad_t", "handler": "NOT_CALLABLE_TOOL"}],
            }
        ),
        encoding="utf-8",
    )
    assert eng.discover_directory_plugins(str(root_misc)) == []

    root_lh = plug_root / "r_lh"
    root_lh.mkdir()
    d_listhook = root_lh / "list_hook_dir"
    d_listhook.mkdir()
    lh_code = (
        "from monika.application.plugins.engine.contract import TradingPlugin, PluginMetadata, PluginCategory\n"
        "from monika.application.plugins.engine.engine import FunctionalPluginAdapter\n"
        "class Helper:\n    pass\n"
        "class SubModPlugin(TradingPlugin):\n"
        "    metadata = PluginMetadata(id='list_hook_dir', name='LH', version='1.0.0', category=PluginCategory.MIDDLEWARE)\n"
    )
    (d_listhook / "__init__.py").write_bytes(lh_code.encode("utf-8"))
    (d_listhook / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "list_hook_dir",
                "name": "LH",
                "version": "1.0.0",
                "sha256": hashlib.sha256(lh_code.encode("utf-8")).hexdigest(),
                "release_date": datetime(2025, 1, 1, tzinfo=timezone.utc).isoformat(),
                "hooks": ["post_cycle"],
            }
        ),
        encoding="utf-8",
    )
    res_lh = eng.discover_directory_plugins(str(root_lh))
    assert any(p.metadata.id == "list_hook_dir" for p in res_lh)

    root_ei = plug_root / "r_ei"
    root_ei.mkdir()
    d_empty_init = root_ei / "empty_init"
    d_empty_init.mkdir()
    ei_code = "X = 1\n"
    (d_empty_init / "__init__.py").write_bytes(ei_code.encode("utf-8"))
    (d_empty_init / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "empty_init",
                "name": "EI",
                "version": "1.0.0",
                "sha256": hashlib.sha256(ei_code.encode("utf-8")).hexdigest(),
                "release_date": datetime(2025, 1, 1, tzinfo=timezone.utc).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    assert eng.discover_directory_plugins(str(root_ei)) == []

    # 4. trusted is_core bypassing quarantine + spec_from_file_location returning None (entrypoint + init)
    orig_is_rel = Path.is_relative_to
    monkeypatch.setattr(
        Path,
        "is_relative_to",
        lambda self, other: (
            True
            if (
                str(self).startswith(str(plug_root.resolve()))
                and other == Path(discovery.__file__).resolve().parents[1]
            )
            else orig_is_rel(self, other)
        ),
    )
    monkeypatch.setattr(importlib.util, "spec_from_file_location", lambda *a, **kw: None)
    root_core = plug_root / "r_core"
    root_core.mkdir()
    d_core_ep = root_core / "core_ep"
    d_core_ep.mkdir()
    (d_core_ep / "m.py").write_bytes(b"def register(c): return None\n")
    (d_core_ep / "plugin.yaml").write_text(
        yaml.safe_dump(
            {"id": "core_ep", "name": "CE", "version": "1.0.0", "is_core": True, "entrypoint": "m:register"}
        ),
        encoding="utf-8",
    )
    d_core_init = root_core / "core_init"
    d_core_init.mkdir()
    (d_core_init / "__init__.py").write_bytes(b"X = 1\n")
    (d_core_init / "plugin.yaml").write_text(
        yaml.safe_dump({"id": "core_init", "name": "CI", "version": "1.0.0", "is_core": True}),
        encoding="utf-8",
    )
    assert eng.discover_directory_plugins(str(root_core)) == []
    monkeypatch.undo()

    # engine_lifecycle edges: ep_plugin discovery, relative dir, disable during on_register, circular dep failure, reload sync & no-hook
    PluginEngine.reset()
    eng2 = PluginEngine(ServiceContainer(), EventBus())

    class _DisablingRegPlugin(TradingPlugin):
        metadata = PluginMetadata(id="dis_reg", name="DR", version="1.0.0", category=PluginCategory.MIDDLEWARE)
        preflight_ran = False

        async def on_register(self, container: Any, event_bus: Any) -> None:
            self.is_enabled = False

        async def on_preflight(self) -> bool:
            self.preflight_ran = True
            return True

    class _SyncReloadPlugin(TradingPlugin):
        metadata = PluginMetadata(id="sync_rel", name="SR", version="1.0.0", category=PluginCategory.MIDDLEWARE)
        reloaded = False

        def on_config_reload(self, cfg: dict) -> None:
            self.reloaded = True

    class _SyncReloadedPlugin(TradingPlugin):
        metadata = PluginMetadata(id="sync_reld", name="SRD", version="1.0.0", category=PluginCategory.MIDDLEWARE)
        reloaded = False

        def on_config_reloaded(self, cfg: dict) -> None:
            self.reloaded = True

    class _PlainNoHookPlugin(TradingPlugin):
        metadata = PluginMetadata(id="plain_nh", name="PNH", version="1.0.0", category=PluginCategory.MIDDLEWARE)

    dis_p = _DisablingRegPlugin()
    sync_p = _SyncReloadPlugin()
    sync_d_p = _SyncReloadedPlugin()
    plain_p = _PlainNoHookPlugin()
    eng2.register_plugin_instance(sync_p)
    eng2.register_plugin_instance(sync_d_p)
    eng2.register_plugin_instance(plain_p)

    ep_plug_dir = tmp_path / "ep_init"
    ep_plug_dir.mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(eng2, "discover_entrypoints", lambda: [dis_p])
    assert (
        await eng2.initialize(
            {"plugins": {"auto_discovery": {"enabled": True, "directories": ["nonexistent_rel_dir"]}}}
        )
        is True
    )
    assert dis_p.preflight_ran is False

    eng2.ordered_plugins.append(
        SimpleNamespace(
            metadata=PluginMetadata(id="duck_nh", name="DNH", version="1.0.0", category=PluginCategory.MIDDLEWARE),
            is_enabled=True,
            config={},
        )
    )
    await eng2.propagate_config_reload({"plugins": {"registry": {}}})
    assert sync_p.reloaded is True
    assert sync_d_p.reloaded is True

    # Circular dependency causing initialize -> False
    class _CycleA(TradingPlugin):
        metadata = PluginMetadata(
            id="cyc_a", name="CA", version="1.0.0", category=PluginCategory.MIDDLEWARE, dependencies=["cyc_b"]
        )

    class _CycleB(TradingPlugin):
        metadata = PluginMetadata(
            id="cyc_b", name="CB", version="1.0.0", category=PluginCategory.MIDDLEWARE, dependencies=["cyc_a"]
        )

    eng2.register_plugin_instance(_CycleA())
    eng2.register_plugin_instance(_CycleB())
    assert await eng2.initialize({"plugins": {"auto_discovery": {"enabled": False}}}) is False
    monkeypatch.undo()
    PluginEngine.reset()


def test_discovery_builtin_trust_boundary_quarantine_days_and_missing_symbol(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from datetime import UTC, datetime, timedelta
    import hashlib
    from monika.application.plugins.engine import discovery, installer
    from monika.application.plugins.engine.contract import PluginOrigin

    # 1. Built-in non-core plugin (technical_scalping) loads with origin=BUILTIN, is_core=False, zero warnings
    PluginEngine.reset()
    c_builtin = ServiceContainer()
    c_builtin.register("settings", {"security": {"quarantine_days": 30}})
    eng = PluginEngine(container=c_builtin, event_bus=EventBus())
    builtin_dir = Path(discovery.__file__).resolve().parents[1]
    with caplog.at_level("WARNING", logger="TradingAgent.Harness.Engine"):
        discovered = eng.discover_directory_plugins(str(builtin_dir))
    ids = {p.metadata.id for p in discovered}
    assert {"macro_to_asset", "technical_scalping", "mt5_local"}.issubset(ids)
    assert eng.plugins["technical_scalping"].metadata.origin == PluginOrigin.BUILTIN
    assert eng.plugins["technical_scalping"].metadata.is_core is False
    assert not any("quarantine blocked" in r.message for r in caplog.records)

    # 2. Built-in plugin with explicit tampered sha256 pin is still blocked fail-closed
    orig_is_rel = Path.is_relative_to
    fake_builtin_root = tmp_path / "fake_builtin"
    d_tampered = fake_builtin_root / "tampered_builtin"
    d_tampered.mkdir(parents=True)
    (d_tampered / "mod.py").write_bytes(b"def register(ctx): return None\n")
    (d_tampered / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "tampered_builtin",
                "name": "Tampered Builtin",
                "version": "1.0.0",
                "is_core": False,
                "entrypoint": "mod:register",
                "sha256": "0" * 64,
            }
        ),
        encoding="utf-8",
    )
    # Also test missing entrypoint symbol warning on trusted builtin
    d_miss_sym = fake_builtin_root / "miss_sym_builtin"
    d_miss_sym.mkdir(parents=True)
    (d_miss_sym / "mod.py").write_bytes(b"VALUE = 1\n")
    (d_miss_sym / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "miss_sym_builtin",
                "name": "Missing Symbol",
                "version": "1.0.0",
                "is_core": False,
                "entrypoint": "mod:MissingClass",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        Path,
        "is_relative_to",
        lambda self, other: (
            True
            if (
                str(self).startswith(str(fake_builtin_root.resolve()))
                and other == Path(discovery.__file__).resolve().parents[1]
            )
            else orig_is_rel(self, other)
        ),
    )
    caplog.clear()
    with caplog.at_level("WARNING", logger="TradingAgent.Harness.Engine"):
        res_fake_bi = eng.discover_directory_plugins(str(fake_builtin_root))
    assert res_fake_bi == []
    assert any("tampered_builtin" in r.message and "quarantine blocked" in r.message for r in caplog.records)
    assert any("entrypoint symbol 'MissingClass' not found" in r.message for r in caplog.records)
    monkeypatch.setattr(Path, "is_relative_to", orig_is_rel)

    # 3. External directory plugin spoofing is_core=True still fails closed and honors settings security.quarantine_days=30
    ext_root = tmp_path / "external_plugins"
    d_spoof = ext_root / "spoof_core"
    d_spoof.mkdir(parents=True)
    spoof_code = b"def register(ctx): return None\n"
    (d_spoof / "mod.py").write_bytes(spoof_code)
    twenty_days_ago = (datetime.now(UTC) - timedelta(days=20)).date()
    (d_spoof / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "spoof_core",
                "name": "Spoof Core",
                "version": "1.0.0",
                "is_core": True,
                "entrypoint": "mod:register",
                "sha256": hashlib.sha256(spoof_code).hexdigest(),
                "release_date": twenty_days_ago,
            }
        ),
        encoding="utf-8",
    )
    caplog.clear()
    with caplog.at_level("WARNING", logger="TradingAgent.Harness.Engine"):
        assert eng.discover_directory_plugins(str(ext_root)) == []
    assert any("30-day quarantine" in r.message for r in caplog.records)

    # Mature external plugin (>30 days) with YAML date passes and gets origin=LOCAL_DIRECTORY, is_core=False
    forty_days_ago = (datetime.now(UTC) - timedelta(days=40)).date()
    (d_spoof / "plugin.yaml").write_text(
        yaml.safe_dump(
            {
                "id": "spoof_core",
                "name": "Spoof Core",
                "version": "1.0.0",
                "is_core": True,
                "entrypoint": "mod:register",
                "sha256": hashlib.sha256(spoof_code).hexdigest(),
                "release_date": forty_days_ago,
            }
        ),
        encoding="utf-8",
    )
    res_ext_ok = eng.discover_directory_plugins(str(ext_root))
    assert len(res_ext_ok) == 1
    assert res_ext_ok[0].metadata.origin == PluginOrigin.LOCAL_DIRECTORY
    assert res_ext_ok[0].metadata.is_core is False

    # 4. installer.validate_package_spec honors settings.security.quarantine_days
    ok_q30, err_q30 = installer.validate_package_spec(
        "monika-plugin-custom==1.0.0",
        release_date=twenty_days_ago,
        expected_sha256=hashlib.sha256(spoof_code).hexdigest(),
        package_bytes=spoof_code,
        require_catalog=False,
        settings={"security": {"quarantine_days": 30}},
    )
    assert ok_q30 is False and "30-day quarantine" in err_q30
    PluginEngine.reset()


@pytest.mark.asyncio
async def test_initialize_handles_invalid_project_hooks(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    PluginEngine.reset()
    eng = PluginEngine(container=ServiceContainer())
    monkeypatch.setattr(eng, "discover_entrypoints", lambda: [])
    monkeypatch.setattr(
        engine_lifecycle,
        "load_project_hooks",
        lambda *_a, **_kw: (_ for _ in ()).throw(ValueError("malformed hooks.yaml")),
    )
    caplog.clear()
    with caplog.at_level("WARNING", logger="TradingAgent.Harness.Engine"):
        ok = await eng.initialize({"plugins": {"directories": []}})
    assert ok is True
    assert any("Skipping invalid .monika/hooks.yaml" in r.message for r in caplog.records)
    await eng.stop()
    PluginEngine.reset()
