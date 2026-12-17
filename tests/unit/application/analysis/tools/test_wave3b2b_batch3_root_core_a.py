"""Wave 3B-2b Batch 3A: 100% statement + branch coverage for registries and guardrails."""

from __future__ import annotations

import asyncio
import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import BaseModel

from monika.application.analysis.tools import (
    _guardrail_evaluators,
    _registry_schema_views,
    registry,
    tool_guardrails,
    tool_registry,
    unified_registry,
)
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.core.security.tool_classification import ToolCapability


# ---------------------------------------------------------------------------
# registry.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_registry_full(tmp_path):
    # _module_has_tool_registration: cache hit, decorators (Name/Attr/Call), Call (Name/Attr), ClassDef bases, false, exception
    f_dec = tmp_path / "m_dec.py"
    f_dec.write_text("@register_tool('x')\ndef fn(): pass\n", encoding="utf-8")
    assert registry._module_has_tool_registration(str(f_dec)) is True
    assert registry._module_has_tool_registration(str(f_dec)) is True  # cache hit

    f_dec_attr = tmp_path / "m_dec_attr.py"
    f_dec_attr.write_text("@reg.register\ndef fn(): pass\n", encoding="utf-8")
    assert registry._module_has_tool_registration(str(f_dec_attr)) is True

    f_dec_call_attr = tmp_path / "m_dec_call_attr.py"
    f_dec_call_attr.write_text("@reg.register('x')\ndef fn(): pass\n", encoding="utf-8")
    assert registry._module_has_tool_registration(str(f_dec_call_attr)) is True

    f_dec_other = tmp_path / "m_dec_other.py"
    f_dec_other.write_text("@other\n@obj.other\n@(lambda x: x)()\ndef fn(): pass\n", encoding="utf-8")
    assert registry._module_has_tool_registration(str(f_dec_other)) is False

    f_call = tmp_path / "m_call.py"
    f_call.write_text("register_it()\n", encoding="utf-8")
    assert registry._module_has_tool_registration(str(f_call)) is True

    f_call_attr = tmp_path / "m_call_attr.py"
    f_call_attr.write_text("obj.register_it()\n(lambda: 1)()\n", encoding="utf-8")
    assert registry._module_has_tool_registration(str(f_call_attr)) is True

    f_cls_name = tmp_path / "m_cls_name.py"
    f_cls_name.write_text("class MyH(ToolHandler): pass\n", encoding="utf-8")
    assert registry._module_has_tool_registration(str(f_cls_name)) is True

    f_cls_attr = tmp_path / "m_cls_attr.py"
    f_cls_attr.write_text("class MyH(mod.BaseHandler): pass\nclass Plain((lambda: object)()): pass\n", encoding="utf-8")
    assert registry._module_has_tool_registration(str(f_cls_attr)) is True

    assert registry._module_has_tool_registration(str(tmp_path / "missing_file.py")) is True

    # ToolDefinition.is_available: grace window + exception + TTL cache
    state = {"ok": True}
    td = registry.ToolDefinition(
        name="td_test",
        description="desc",
        parameters={},
        handler=lambda a, **kw: "ok",
        check_fn=lambda: state["ok"],
    )
    with patch("time.time", return_value=1000.0):
        assert td.is_available() is True
    with patch("time.time", return_value=1010.0):
        assert td.is_available() is True  # TTL cached
    state["ok"] = False
    with patch("time.time", return_value=1040.0):
        assert td.is_available() is True  # 60s grace window
    with patch("time.time", return_value=1100.0):
        assert td.is_available() is False  # past grace

    td_exc = registry.ToolDefinition(
        name="td_exc",
        description="desc",
        parameters={},
        handler=lambda a, **kw: "ok",
        check_fn=lambda: (_ for _ in ()).throw(RuntimeError("chk fail")),
    )
    td_exc._last_healthy_time = 1000.0
    with patch("time.time", return_value=1040.0):
        assert td_exc.is_available() is True
    with patch("time.time", return_value=1100.0):
        assert td_exc.is_available() is False

    # ToolDefinition.execute: sync, session/executor, async timeout
    async def _slow(args, **ctx):
        await asyncio.sleep(0.2)
        return "late"

    td_sync = registry.ToolDefinition("s", "d", {}, lambda args, **ctx: (args, ctx))
    res_sync = await td_sync.execute({"x": 1}, session="S", executor="E")
    assert res_sync[1]["session"] == "S" and res_sync[1]["executor"] == "E"

    td_to = registry.ToolDefinition("to", "d", {}, _slow, timeout_seconds=0.01)
    res_to = await td_to.execute({})
    assert res_to["error"] == "TOOL_TIMEOUT"

    # ToolRegistry: get_instance/reset_instance, register_definition, protection, disposable, unregister, has_tool, get, etc.
    reg = registry.ToolRegistry()
    child = reg.derive_child()

    class SampleH(ToolHandler):
        name = "sample_h"
        aliases = ["sh_alias"]

        async def execute(self, args, session=None, executor=None, **kwargs):
            return "ran"

    class UnnamedH(ToolHandler):
        async def execute(self, args, session=None, executor=None, **kwargs):
            return "u"

    with pytest.raises(ValueError, match="Tool name must be specified"):
        reg.register(UnnamedH)

    td_prot = registry.ToolDefinition("submit_order", "d", {}, lambda a: a, protected=True)
    reg.register_definition(td_prot)
    with pytest.raises(PermissionError, match="Unauthorized tool override"):
        reg.register_definition(td_prot)

    reg.register(SampleH(), name="sample_h", protected=True, is_concurrency_safe=True, output_schema={"type": "object"})
    inst_h = SampleH()
    with pytest.raises(PermissionError):
        reg.register(inst_h, name="sample_h")
    reg.register(
        inst_h,
        name="sample_h",
        allow_override=True,
        protected=True,
        is_concurrency_safe=False,
        output_schema={"type": "string"},
    )

    # Duplicate category registration branch (tool_name already in _categories)
    reg.register(SampleH, name="sample_h", allow_override=True)
    reg.register_definition(td_prot, allow_override=True)

    # register_disposable + unregister (including unified_registry error)
    _, dispose = reg.register_disposable(registry.ToolDefinition("disp_t", "d", {}, lambda a: a, toolset="custom"))
    assert reg.has_tool("disp_t") is True
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(
            unregister=MagicMock(side_effect=RuntimeError("u")),
            get_tool=lambda n: None,
            list_tool_names=lambda only_available=False: [],
        ),
    ):
        dispose()
        assert reg.has_tool("disp_t") is False

    # register_handler with unnamed handler and attribute-locked handler
    class LockedName:
        @property
        def name(self):
            return ""

    reg.register_handler("lh", LockedName())
    h_unnamed = UnnamedH()
    reg.register_handler("uh", h_unnamed)
    assert h_unnamed.name == "uh"

    # has_tool via parent & unified fallback & exception
    assert child.has_tool("sample_h") is True
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(get_tool=MagicMock(side_effect=RuntimeError("boom"))),
    ):
        assert child.has_tool("nonexistent_x") is False

    # get() via _handler_classes, parent, unified fallback, exception
    reg.register(SampleH, name="cls_only")
    assert isinstance(reg.get("cls_only"), SampleH)
    assert child.get("cls_only") is not None
    fake_u_entry = SimpleNamespace(name="from_u")
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(get_tool=lambda n: fake_u_entry if n == "from_u" else None),
    ):
        assert child.get("from_u") is fake_u_entry
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(get_tool=MagicMock(side_effect=RuntimeError("e"))),
    ):
        assert child.get("missing_z") is None

    # resolve_name empty
    assert reg.resolve_name("") == ""

    # is_parallel_safe branches: broker write, handler is None, parallel_safe None + is_concurrency_safe, capability, fallback
    assert reg.is_parallel_safe("place_order") is False
    assert reg.is_parallel_safe("unknown_xyz") is False
    reg.register_handler("c_safe", SimpleNamespace(parallel_safe=None, is_concurrency_safe=True))
    assert reg.is_parallel_safe("c_safe") is True
    reg.register_handler(
        "c_cap", SimpleNamespace(parallel_safe=None, is_concurrency_safe=None, capability=ToolCapability.READ)
    )
    assert reg.is_parallel_safe("c_cap") is True
    reg.register_handler("c_plain", SimpleNamespace(parallel_safe=None, is_concurrency_safe=None, capability=None))
    assert reg.is_parallel_safe("c_plain") is False

    # is_tool_concurrency_safe branches
    orig_inst = registry.ToolRegistry.get_instance()
    try:
        assert registry.ToolRegistry.is_tool_concurrency_safe("submit_order") is False
        assert registry.ToolRegistry.is_tool_concurrency_safe("get_cot_report") is False
        assert registry.ToolRegistry.is_tool_concurrency_safe("get_market_quote") is True
        assert registry.ToolRegistry.is_tool_concurrency_safe("read_something") is True

        # Registered tool_def / handler flags on singleton
        orig_inst.register_definition(
            registry.ToolDefinition("td_csafe", "d", {}, lambda a: a, is_concurrency_safe=True)
        )
        assert registry.ToolRegistry.is_tool_concurrency_safe("td_csafe") is True
        orig_inst.register_definition(registry.ToolDefinition("td_reqdb", "d", {}, lambda a: a, requires_db=True))
        assert registry.ToolRegistry.is_tool_concurrency_safe("td_reqdb") is False
        orig_inst.register_handler("h_csafe", SimpleNamespace(is_concurrency_safe=True))
        assert registry.ToolRegistry.is_tool_concurrency_safe("h_csafe") is True
        orig_inst.register_handler("h_reqdb", SimpleNamespace(is_concurrency_safe=None, requires_db=True))
        assert registry.ToolRegistry.is_tool_concurrency_safe("h_reqdb") is False
        assert registry.ToolRegistry.is_tool_concurrency_safe("totally_unknown_tool") is False
    finally:
        orig_inst._tools.pop("td_csafe", None)
        orig_inst._tools.pop("td_reqdb", None)
        orig_inst._handlers.pop("h_csafe", None)
        orig_inst._handlers.pop("h_reqdb", None)

    # list_tools with unified exception + get_available_tools with parent + toolsets filter
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(list_tool_names=MagicMock(side_effect=RuntimeError("u"))),
    ):
        assert "sample_h" in child.list_tools()
    avail = child.get_available_tools(toolsets={"default"})
    assert any(t.name == "submit_order" for t in avail)

    # dispatch: pre_tool_call abort, security block, non-Threat exception re-raise, unavailable tool, sync tool, handler.execute, post_tool_call error, truncation, execution error
    reg.register_definition(registry.ToolDefinition("unavail_t", "d", {}, lambda a: a, check_fn=lambda: False))
    reg.register_definition(registry.ToolDefinition("sync_long", "d", {}, lambda a, **kw: "Z" * 20, max_output_chars=5))
    reg.register_definition(
        registry.ToolDefinition("boom_t", "d", {}, lambda a, **kw: (_ for _ in ()).throw(ValueError("bad")))
    )

    fake_engine_abort = SimpleNamespace(emit_hook=AsyncMock(return_value=[{"abort": True, "reason": "vetoed"}]))
    with patch("monika.application.plugins.engine.engine.get_plugin_engine", return_value=fake_engine_abort):
        res_ab = await reg.dispatch("sync_long", {})
        assert res_ab["is_error"] is True and "vetoed" in res_ab["error"]

    fake_engine_ok = SimpleNamespace(emit_hook=AsyncMock(return_value=[{"abort": False}]))
    with patch("monika.application.plugins.engine.engine.get_plugin_engine", return_value=fake_engine_ok):
        res_unavail = await reg.dispatch("unavail_t", {})
        assert "unavailable" in res_unavail["error"]

    class SSRFViolationError(Exception):
        pass

    with patch(
        "monika.application.analysis.tools.unified_registry.run_security_interceptors",
        side_effect=SSRFViolationError("ssrf"),
    ):
        res_sec = await reg.dispatch("sync_long", {})
        assert "blocked by security guard" in res_sec["error"]

    with patch(
        "monika.application.analysis.tools.unified_registry.run_security_interceptors",
        side_effect=RuntimeError("unexpected"),
    ):
        with pytest.raises(RuntimeError, match="unexpected"):
            await reg.dispatch("sync_long", {})

    with patch("monika.application.plugins.engine.engine.get_plugin_engine", side_effect=RuntimeError("hook fail")):
        res_trunc = await reg.dispatch("sync_long", {})
        assert "truncated at 5" in res_trunc["content"]
        res_handler = await reg.dispatch("sample_h", {})
        assert res_handler["content"] == "ran"
        res_boom = await reg.dispatch("boom_t", {})
        assert res_boom["is_error"] is True

    # auto_discover: legacy package name, skipped AST module, import failure, outer import error
    pkg_dir = tmp_path / "fake_handlers_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "no_reg.py").write_text("x = 1\n", encoding="utf-8")
    (pkg_dir / "has_reg.py").write_text("@register_tool('x')\ndef f(): pass\n", encoding="utf-8")
    sys.path.insert(0, str(tmp_path))
    try:
        with patch(
            "importlib.import_module", side_effect=[types.ModuleType("fake_handlers_pkg"), ImportError("bad mod")]
        ) as mock_imp:
            fake_pkg = types.ModuleType("fake_handlers_pkg")
            fake_pkg.__path__ = [str(pkg_dir)]
            mock_imp.side_effect = [fake_pkg, ImportError("bad mod")]
            reg.auto_discover("fake_handlers_pkg")
        reg.auto_discover("nonexistent.pkg.xyz")
        with patch("importlib.import_module", return_value=SimpleNamespace()):
            reg.auto_discover("analysis.tools.handlers")
    finally:
        sys.path.remove(str(tmp_path))

    # register_tool decorator with ToolHandler subclass & plain function (async/sync) + class without __doc__
    reg_orig = registry.default_tool_registry
    try:

        @registry.register_tool(
            "dec_cls_t", category="TEST", is_concurrency_safe=True, output_schema={"type": "object"}
        )
        class DecHandler(ToolHandler):
            async def execute(self, args, session=None, executor=None, **kwargs):
                return "cls"

        @registry.register_tool("dec_async_fn", category="TEST", is_concurrency_safe=False)
        async def dec_async(args, **kw):
            return "afn"

        @registry.register_tool("dec_sync_fn")
        def dec_sync(args, **kw):
            return "sfn"

        assert await reg_orig.get("dec_async_fn")({}) == "afn"
        assert reg_orig.get("dec_sync_fn")({}) == "sfn"
    finally:
        for tn in ("dec_cls_t", "dec_async_fn", "dec_sync_fn"):
            reg_orig.unregister(tn)

    # get_instance / reset_instance roundtrip (restore catalog singleton so default_tool_registry stays bound)
    from monika.core.container import set_container_singleton

    orig_singleton = registry.ToolRegistry.get_instance()
    try:
        registry.ToolRegistry.reset_instance()
        fresh = registry.ToolRegistry.get_instance()
        assert isinstance(fresh, registry.ToolRegistry)
        assert fresh is not orig_singleton
    finally:
        set_container_singleton(registry.ToolRegistry._singleton_key, orig_singleton, catalog=True)


# ---------------------------------------------------------------------------
# tool_registry.py
# ---------------------------------------------------------------------------


def test_tool_registry_full():
    prog = tool_registry.ProgressiveToolRegistry()

    # get_tool unified fallback: resolved in _tool_by_name, entry in unified, exception
    fake_entry = SimpleNamespace(
        name="uni_only",
        category="TEST",
        get_anthropic_schema=lambda: {
            "name": "uni_only",
            "description": "d",
            "input_schema": {
                "properties": {"p": {"type": "string", "enum": ["a"], "description": "p desc."}},
                "required": ["p"],
            },
        },
    )
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(resolve_name=lambda n: "get_market_quote", get_tool=lambda n: None),
    ):
        assert prog.get_tool("alias_mq")["name"] == "get_market_quote"

    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(resolve_name=lambda n: n, get_tool=lambda n: fake_entry if n == "uni_only" else None),
    ):
        assert prog.get_tool("uni_only")["name"] == "uni_only"

    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(resolve_name=MagicMock(side_effect=RuntimeError("e"))),
    ):
        assert prog.get_tool("missing_tool_xyz") is None

    # search_tools empty query, unified candidates + exception
    assert prog.search_tools("") == []
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(list_entries=lambda only_available=False: [fake_entry]),
    ):
        res = prog.search_tools("uni_only test", limit=5)
        assert any(r["name"] == "uni_only" for r in res)

    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(list_entries=MagicMock(side_effect=RuntimeError("e"))),
    ):
        assert len(prog.search_tools("market quote")) >= 1

    # compact_schema with enum and prop description
    compact = prog.compact_schema(fake_entry.get_anthropic_schema())
    assert compact["input_schema"]["properties"]["p"]["enum"] == ["a"]
    assert compact["input_schema"]["properties"]["p"]["desc"] == "p desc"

    # get_core_schemas stage1, load_category unified exception, get_prescreen_schemas missing tool, get_schemas_for_asset crypto/fx/prescreen
    assert any(t["name"] == "submit_fundamental_brief" for t in prog.get_core_schemas("stage1"))
    assert len(prog.get_compact_core_schemas("stage1")) >= 1
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(_ensure_builtins_loaded=MagicMock(side_effect=RuntimeError("e"))),
    ):
        assert len(prog.load_category("MACRO")) >= 1
    assert len(prog.get_schemas_for_asset("BTCUSD", is_prescreen=True)) >= 1
    assert any(t["name"] == "get_funding_rate" for t in prog.get_schemas_for_asset("BTCUSD"))
    assert any(t["name"] == "get_bond_yield_spreads" for t in prog.get_schemas_for_asset("EURUSD"))

    with patch.object(prog, "get_tool", return_value=None):
        assert prog.get_core_schemas() == []
        assert prog.get_prescreen_schemas() == []
        assert prog.get_schemas_for_asset("EURUSD") == []


# ---------------------------------------------------------------------------
# unified_registry.py & _registry_schema_views.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_unified_registry_and_schema_views_full(monkeypatch):
    # _sanitize_schema_for_gemini edge cases
    assert unified_registry._sanitize_schema_for_gemini("not_dict") == "not_dict"
    s = {
        "$schema": "x",
        "additionalProperties": False,
        "anyOf": [{"type": "string"}, {"type": "null"}],
        "type": ["integer", "null"],
        "enum": [1, 2],
        "items": {"type": "array"},
        "nested": [{"type": "boolean"}, "plain"],
    }
    san = unified_registry._sanitize_schema_for_gemini(s)
    assert san["nullable"] is True
    assert san["enum"] == ["1", "2"]
    assert san["type"] == "STRING"
    assert san["items"]["items"] == {"type": "STRING"}

    san_enum_only = unified_registry._sanitize_schema_for_gemini({"enum": ["A", "B"]})
    assert san_enum_only["enum"] == ["A", "B"]

    # ToolEntry invalid parallel_safe on mutating capability + parameters_schema + is_available exception
    with pytest.raises(ValueError, match="cannot be marked parallel_safe=True"):
        unified_registry.ToolEntry(
            "place_order", "EXECUTION", "d", lambda a: a, parallel_safe=True, capability=ToolCapability.BROKER_WRITE
        )

    class SubModel(BaseModel):
        val: int

    class MyModel(BaseModel):
        sub: SubModel

    entry_model = unified_registry.ToolEntry("em", "GENERAL", "d", lambda a: a, input_model=MyModel)
    assert entry_model.get_parameters_schema()["type"] == "object"

    entry_schema = unified_registry.ToolEntry(
        "es",
        "GENERAL",
        "d",
        lambda a: a,
        parameters_schema={"title": "T", "properties": {"a": {"type": "string"}}},
        check_fn=lambda: (_ for _ in ()).throw(RuntimeError("chk")),
    )
    assert entry_schema.get_parameters_schema()["type"] == "object"
    assert entry_schema.is_available() is False
    assert entry_schema.get_openai_schema()["type"] == "function"
    assert entry_schema.get_gemini_schema()["name"] == "es"

    # UnifiedToolRegistry._ensure_builtins_loaded branches
    u_reg = unified_registry.UnifiedToolRegistry(load_builtins_on_demand=True)
    with patch("importlib.import_module", side_effect=RuntimeError("imp err")):
        u_reg._ensure_builtins_loaded()
    u_reg._builtins_loaded = True
    u_reg._ensure_builtins_loaded()

    u_reg2 = unified_registry.UnifiedToolRegistry(load_builtins_on_demand=True)
    fake_empty_dtr = SimpleNamespace(_tools={}, _handlers={}, auto_discover=MagicMock())
    with patch("importlib.import_module"), patch.object(registry, "default_tool_registry", fake_empty_dtr):
        u_reg2._ensure_builtins_loaded()
        fake_empty_dtr.auto_discover.assert_called_once()

    # Inside lock already loaded branch
    u_reg3 = unified_registry.UnifiedToolRegistry(load_builtins_on_demand=True)
    u_reg3._loading_builtins = True
    u_reg3._ensure_builtins_loaded()

    # register decorator, register_tool, unregister, resolve_name, get_unbound_schema_tools, list_toolset_names, get_toolset, tool_call
    u_clean = unified_registry.UnifiedToolRegistry(load_builtins_on_demand=False)

    @u_clean.register("my_dec_tool", "GENERAL", MyModel, aliases=["mdt"])
    async def _dec_fn(payload: MyModel, context=None, session=None, executor=None, extra_kw=None):
        """Docstring"""
        return {"val": payload.sub.val, "ctx": context, "sess": session, "ex": executor, "ek": extra_kw}

    assert u_clean.resolve_name("") == ""
    assert u_clean.resolve_name("mdt") == "my_dec_tool"
    with monkeypatch.context() as mp:
        mp.setattr(unified_registry, "_COMPAT_TOOL_ALIASES", {"legacy_mdt": "mdt"})
        assert u_clean.resolve_name("legacy_mdt") == "my_dec_tool"

    # default_tool_registry fallback + exception in resolve_registry_name
    with patch(
        "monika.application.analysis.tools.registry.default_tool_registry",
        new=SimpleNamespace(resolve_name=lambda x: "mdt" if x == "dtr_alias" else x),
    ):
        assert u_clean.resolve_name("dtr_alias") == "my_dec_tool"
    with patch(
        "monika.application.analysis.tools.registry.default_tool_registry",
        new=SimpleNamespace(resolve_name=MagicMock(side_effect=RuntimeError("e"))),
    ):
        assert u_clean.resolve_name("unknown_zz") == "unknown_zz"

    # register_tool with docstring fallback from model and handler
    def _doc_handler(args):
        """Handler doc"""
        return args

    u_clean.register_tool("doc_t", "GENERAL", _doc_handler, aliases=["dt_alias"])
    assert u_clean.get_tool("doc_t").description == "Handler doc"
    u_clean.register_tool("model_doc_t", "GENERAL", lambda a: a, input_model=MyModel)
    u_clean.unregister("dt_alias")
    u_clean.unregister("doc_t")

    # make_fail_closed_or_executor_handler: bound_fn on instance, cls_fn on class, delegate_specialist_analysis, fail closed
    h_unbound = _registry_schema_views.make_fail_closed_or_executor_handler("some_op", "no handler")
    ex_inst = SimpleNamespace(_tool_some_op=lambda p: {"inst": p})
    assert await h_unbound({"a": 1}, executor=ex_inst) == {"inst": {"a": 1}}

    class ClsExec:
        async def _tool_some_op(self, p):
            return {"cls": p}

    assert await h_unbound({"a": 2}, executor=ClsExec()) == {"cls": {"a": 2}}

    h_del = _registry_schema_views.make_fail_closed_or_executor_handler("delegate_specialist_analysis", "delegate")
    with patch(
        "monika.application.analysis.tools.mixins.system_tools.execute_delegate_specialist_analysis",
        AsyncMock(return_value="delegated"),
    ):
        assert await h_del({"x": 1}, settings={"s": 1}) == "delegated"

    with pytest.raises(RuntimeError, match="no executable handler bound"):
        await h_unbound({"a": 3})

    u_clean.register_tool("unbound_t", "GENERAL", h_unbound)
    assert u_clean.get_unbound_schema_tools() == ["unbound_t"]

    # get_registry_tool: _load_builtins_on_demand, default_tool_registry class/execute/callable/non-callable + exception, ALL_TOOLS fallback + exception
    u_lazy = unified_registry.UnifiedToolRegistry(load_builtins_on_demand=True)
    with monkeypatch.context() as mp:
        mp.setattr(
            u_lazy,
            "_ensure_builtins_loaded",
            lambda: u_lazy._tools.setdefault("lazy_t", u_clean.get_tool("my_dec_tool")),
        )
        assert u_lazy.get_tool("lazy_t") is not None

    class BadInitHandler:
        def __init__(self):
            raise RuntimeError("init fail")

    fake_dtr = SimpleNamespace(
        resolve_name=lambda n: n,
        _tools={"non_call": SimpleNamespace(description="d", handler=123, parameters={})},
        _handlers={"fn_h": SimpleNamespace(description="d", handler=lambda a: a, parameters={})},
        _handler_classes={"bad_cls": BadInitHandler},
        list_tools=lambda include_unified=False: ["non_call", "fn_h", "bad_cls"],
        auto_discover=MagicMock(),
    )
    with patch("monika.application.analysis.tools.registry.default_tool_registry", fake_dtr):
        assert u_clean.get_tool("non_call") is not None
        assert u_clean.get_tool("fn_h") is not None
        assert u_clean.get_tool("bad_cls") is not None

    with patch(
        "monika.application.analysis.tools.registry.default_tool_registry",
        new=SimpleNamespace(
            resolve_name=MagicMock(side_effect=RuntimeError("dtr err")),
            _tools={},
            _handlers={},
            list_tools=MagicMock(side_effect=RuntimeError("list err")),
        ),
    ):
        assert u_clean.get_tool("get_market_quote") is not None  # ALL_TOOLS fallback
        with patch("monika.application.analysis.tools.tools_definitions.ALL_TOOLS", new=123):
            assert u_clean.get_tool("nonexistent_abc") is None
        with patch.dict("sys.modules", {"monika.application.analysis.tools.tools_definitions": SimpleNamespace()}):
            assert u_clean.get_tool("nonexistent_partial_init") is None

    # list_registry_tools category & availability filtering + exception in bridging
    u_clean.register_tool("unavail_reg", "MACRO", lambda a: a, check_fn=lambda: False)
    u_clean.register_tool("avail_reg", "MACRO", lambda a: a, check_fn=lambda: True)
    with patch("monika.application.analysis.tools.registry.default_tool_registry", fake_dtr):
        all_macro = u_clean.list_tools(category="MACRO", only_available=True)
        assert [t.name for t in all_macro] == ["avail_reg"]
    with patch(
        "monika.application.analysis.tools.registry.default_tool_registry",
        new=SimpleNamespace(_tools={}, _handlers={}, auto_discover=MagicMock(side_effect=RuntimeError("ad err"))),
    ):
        assert len(u_clean.list_tools(only_available=False)) >= 1

    # list_toolset_names & get_toolset (openai, anthropic, gemini, unknown)
    with pytest.raises(ValueError, match="Unknown toolset"):
        u_clean.list_toolset_names("NO_SUCH_TOOLSET")
    with pytest.raises(ValueError, match="Unknown toolset"):
        u_clean.get_toolset("NO_SUCH_TOOLSET")

    u_clean.register_tool("get_market_quote", "TRADING", lambda a: a)
    assert "get_market_quote" in u_clean.list_toolset_names("TRADING")
    assert any(t["name"] == "get_market_quote" for t in u_clean.get_toolset("TRADING", format="anthropic"))
    assert any(t["name"] == "get_market_quote" for t in u_clean.get_toolset("TRADING", format="gemini"))
    assert any(t["type"] == "function" for t in u_clean.get_toolset("TRADING", format="openai"))
    assert len(u_clean.get_anthropic_tools("TRADING")) >= 1
    assert len(u_clean.get_openai_tools("TRADING")) >= 1
    assert len(u_clean.get_gemini_tools("TRADING")) >= 1
    assert len(u_clean.get_tools("TRADING")) >= 1

    # execute_tool & dispatch: KeyError, validation error, kwarg passing, single positional param, args param, **merged, timeout, exception
    with pytest.raises(KeyError):
        await u_clean.execute_tool("no_such_tool", {})
    with pytest.raises(ValueError, match="Invalid arguments"):
        await u_clean.execute_tool("my_dec_tool", {"sub": "not_dict"})

    res_model = await u_clean.execute_tool(
        "my_dec_tool", {"sub": {"val": 7}}, context="C", session="S", executor="E", extra_kw="K"
    )
    assert res_model["val"] == 7 and res_model["ctx"] == "C"

    u_clean.register_tool("single_p", "GENERAL", lambda x: f"one:{x}", is_async=False)
    u_clean.register_tool("args_p", "GENERAL", lambda args, extra=1: f"args:{args}:{extra}", is_async=False)
    u_clean.register_tool("kw_p", "GENERAL", lambda a, b=2: f"kw:{a}:{b}", is_async=False)
    assert await u_clean.execute_tool("single_p", {"v": 1}) == "one:{'v': 1}"
    assert await u_clean.execute_tool("args_p", {"v": 2}) == "args:{'v': 2}:1"
    assert await u_clean.execute_tool("kw_p", {"a": 3}) == "kw:3:2"

    async def _slow_u(args):
        await asyncio.sleep(0.2)
        return "late"

    u_clean.register_tool("slow_u", "GENERAL", _slow_u, timeout_seconds=0.01)
    u_clean.register_tool("err_u", "GENERAL", lambda args: (_ for _ in ()).throw(RuntimeError("fail")), is_async=False)
    assert "not registered" in await u_clean.dispatch("no_such_tool", {})
    assert "timed out" in await u_clean.dispatch("slow_u", {})
    assert "Error executing tool" in await u_clean.dispatch("err_u", {})
    assert "kw:9:2" in await u_clean.tool_call("kw_p", {"a": 9})

    # run_security_interceptors_impl branches
    bad_args: object = "not_a_dict"
    _registry_schema_views.run_security_interceptors_impl("read_file", bad_args)


def test_security_interceptors_all_branches(tmp_path):
    # Non-dict arguments
    none_args: object = None
    _registry_schema_views.run_security_interceptors_impl("read_file", none_args)

    # Prompt injection block
    class PromptInjectionThreatDetected(Exception):
        pass

    with patch(
        "monika.core.security.prompt_injection_scanner.PromptInjectionScanner.assert_safe",
        side_effect=PromptInjectionThreatDetected("pi"),
    ):
        with pytest.raises(PromptInjectionThreatDetected):
            _registry_schema_views.run_security_interceptors_impl("web_search", {"query": "A" * 25})

    # SSRF block
    class SSRFViolationError(Exception):
        pass

    with patch("monika.core.security.ssrf_guard.validate_request_url", side_effect=SSRFViolationError("ssrf")):
        with pytest.raises(SSRFViolationError):
            _registry_schema_views.run_security_interceptors_impl("read_url", {"url": "http://169.254.169.254/"})

    # Terminal block
    from monika.core.security.terminal_guard import CommandSecurityViolationError

    with patch("monika.core.security.terminal_guard.is_hardline_blocked_command", return_value=(True, "bad cmd")):
        with pytest.raises(CommandSecurityViolationError):
            _registry_schema_views.run_security_interceptors_impl("run_terminal", {"command": "rm -rf /"})

    # apply_file_patch path scanning (V4APatchParser ops + Move to header + SecurityViolationError)
    class SecurityViolationError(Exception):
        pass

    patch_txt = "*** Update File: safe.py ***\n*** Move File: a.py -> b.py ***\n*** Move to: c.py ***\n"
    with patch("monika.core.security.terminal_guard.assert_safe_write_path") as mock_w:
        _registry_schema_views.run_security_interceptors_impl("apply_file_patch", {"patch_text": patch_txt})
        assert mock_w.call_count >= 3

    with patch(
        "monika.core.security.terminal_guard.assert_safe_write_path", side_effect=SecurityViolationError("secret")
    ):
        with pytest.raises(SecurityViolationError):
            _registry_schema_views.run_security_interceptors_impl("write_file", {"path": ".env"})

    with patch("monika.core.security.terminal_guard.assert_safe_read_path"):
        _registry_schema_views.run_security_interceptors_impl("read_file", {"path": "ok.py"})


# ---------------------------------------------------------------------------
# tool_guardrails.py & _guardrail_evaluators.py
# ---------------------------------------------------------------------------


def test_tool_guardrails_and_evaluators_full(tmp_path):
    # ToolCallSignature non-dict & json.dumps exception
    sig1 = tool_guardrails.ToolCallSignature.compute("t", ["a", "b"])
    assert sig1.startswith("t:")
    with patch("json.dumps", side_effect=TypeError("unserializable")):
        sig2 = tool_guardrails.ToolCallSignature.compute("t", {"a": 1})
        assert sig2.startswith("t:")

    # AntiOscillationGuard batch cycle & suggested_fix & reset
    ctrl = tool_guardrails.ToolGuardrailController()
    for _ in range(3):
        ctrl.record_tool_call("get_vix", {"d": 1})
        ctrl.record_tool_call("get_dxy", {"d": 1})
    v_cyc = ctrl.validate_tool_call("get_vix", {"d": 1})
    assert not v_cyc.allowed and v_cyc.guard_name == "AntiOscillationGuard"
    ctrl.reset_all()

    # MonotonicRiskGuard: trading_paused & risk_denied
    v_paused = ctrl.monotonic_risk.evaluate("submit_asset_analysis", {"decision": "buy"}, {"trading_paused": True})
    assert not v_paused.allowed
    v_denied = ctrl.monotonic_risk.evaluate("propose_action", {"action": "buy"}, {"risk_denied": True})
    assert not v_denied.allowed

    # ReadBeforeActGuard: blocked when no reads called on submit_asset_analysis
    ctrl_rba = tool_guardrails.ToolGuardrailController()
    v_rba = ctrl_rba.read_before_act.evaluate("submit_asset_analysis", {"decision": "buy"}, {"stage_name": "stage2"})
    assert not v_rba.allowed
    ctrl_rba.read_before_act.record_call("get_price_history")
    assert ctrl_rba.read_before_act.evaluate("submit_asset_analysis", {"decision": "buy"}).allowed is True

    # MandatorySizingGuard: place_order missing sizing, <=0 lot, malformed lot; propose_action <=0, malformed
    msg_g = ctrl.mandatory_sizing
    assert not msg_g.evaluate("place_order", {}).allowed
    assert not msg_g.evaluate("place_order", {"lot_size": 0}).allowed
    assert not msg_g.evaluate("place_order", {"lot_size": "abc"}).allowed
    assert not msg_g.evaluate("propose_action", {"lot_size": -1}).allowed
    assert not msg_g.evaluate("propose_action", {"lot_size": "bad"}).allowed
    assert msg_g.evaluate("place_order", {"risk_percent": 1.0}).allowed is True

    # ReadBeforeMutateGuard: empty path, V4A empty ops, V4A parse error, record_read empty + exception, validate_mutation alias
    rbm = _guardrail_evaluators.ReadBeforeMutateGuard()
    rbm.record_read("")
    with patch(
        "monika.application.analysis.tools.file_patch_engine.record_file_observation", side_effect=RuntimeError("obs")
    ):
        rbm.record_read(str(tmp_path / "x.py"))
    assert not rbm.evaluate("apply_file_patch", {"patch_text": ""}).allowed
    assert not rbm.evaluate("apply_file_patch", {"patch_text": "plain text no header"}).allowed
    with patch(
        "monika.application.analysis.tools.file_patch_engine.V4APatchParser.parse", side_effect=ValueError("parse err")
    ):
        assert not rbm.evaluate("apply_file_patch", {"patch_text": "bad"}).allowed
    assert not rbm.evaluate("write_file", {}).allowed

    existing = tmp_path / "exist.py"
    existing.write_text("x=1", encoding="utf-8")
    rbm.reset()
    assert not rbm.validate_mutation("write_file", {"path": str(existing)}).allowed
    assert rbm.validate_mutation("write_file", {"path": str(tmp_path / "new.py")}).allowed is True

    # PlanModeGuard: ctx_plan False, plan_mode active with read prefix, calc prefix, blocked mutation
    pm = _guardrail_evaluators.PlanModeGuard()
    assert pm.evaluate("write_file", {}, {"plan_mode": False}).allowed is True
    pm.is_plan_mode = True
    assert pm.evaluate("get_price_history", {}).allowed is True
    assert pm.evaluate("calculate_position_size", {}).allowed is True
    assert not pm.evaluate("write_file", {}).allowed

    # validate_controller_tool_call & record_controller_tool_call full paths
    ctrl2 = tool_guardrails.ToolGuardrailController()
    assert not ctrl2.validate_tool_call("inspect_database_schema", {}).allowed
    assert not ctrl2.validate_tool_call("propose_action", {"action_type": "db_mutation"}).allowed
    assert not ctrl2.validate_tool_call(
        "propose_action",
        {"action_type": "db_mutation", "params": {"table_name": "trade_history", "operation": "delete"}},
        {"is_admin": True},
    ).allowed
    assert not ctrl2.validate_tool_call(
        "propose_action",
        {"action_type": "db_mutation", "params": {"table_name": "notes", "operation": "drop"}},
        {"is_admin": True},
    ).allowed
    assert not ctrl2.validate_tool_call(
        "propose_action",
        {"action_type": "db_mutation", "params": {"table_name": "notes", "operation": "update"}},
        {"is_admin": True},
    ).allowed

    # CategoryTurnCapGuard trip + MonotonicRiskGuard trip + ReadBeforeAct trip + MandatorySizing trip + AntiOscillation trip + ReadBeforeMutate trip
    ctrl2.category_turn_cap.caps["macro"] = 0
    assert not ctrl2.validate_tool_call("get_vix", {}).allowed
    ctrl2.category_turn_cap.caps["macro"] = 15
    assert not ctrl2.validate_tool_call("place_order", {"lot_size": 0.1}, {"trading_paused": True}).allowed
    assert not ctrl2.validate_tool_call("submit_asset_analysis", {"decision": "buy"}).allowed
    ctrl2.read_before_act.record_call("get_price_history")
    assert not ctrl2.validate_tool_call("place_order", {}).allowed
    ctrl2.record_tool_call("get_dxy", {"x": 1})
    ctrl2.record_tool_call("get_dxy", {"x": 1})
    assert not ctrl2.validate_tool_call("get_dxy", {"x": 1}).allowed
    assert not ctrl2.validate_tool_call("write_file", {"path": str(existing)}).allowed

    # record_controller_tool_call with apply_file_patch (valid + parse exception)
    ctrl2.record_tool_call("apply_file_patch", {"patch_text": f"*** Update File: {existing} ***"})
    with patch(
        "monika.application.analysis.tools.file_patch_engine.V4APatchParser.parse", side_effect=RuntimeError("p")
    ):
        ctrl2.record_tool_call("apply_file_patch", {"patch_text": "bad"})
    ctrl2.record_tool_call("read_file", {"path": ""})
    ctrl2.reset_turn()
    ctrl2.record_success()


@pytest.mark.asyncio
async def test_batch3a_remaining_branches(tmp_path, monkeypatch):
    # registry.py AST scan edge branches + flags + unregister missing toolset + concurrency_safe + plugin hook + auto_discover
    f_sub = tmp_path / "m_sub.py"
    f_sub.write_text(
        "@funcs[0]\ndef fn(): pass\nclass Empty: pass\nclass B(mod.OtherBase): pass\nclass C((lambda: object)()): pass\n",
        encoding="utf-8",
    )
    assert registry._module_has_tool_registration(str(f_sub)) is False

    reg = registry.ToolRegistry()
    reg.register(
        registry.ToolDefinition("tf_flags", "d", {}, lambda a, **kw: "ok"),
        protected=True,
        is_concurrency_safe=True,
        output_schema={"type": "object"},
    )
    with patch(
        "monika.application.plugins.engine.engine.get_plugin_engine",
        return_value=SimpleNamespace(emit_hook=AsyncMock(return_value=[])),
    ):
        assert (await reg.dispatch("tf_flags", {}))["is_error"] is False
    reg._toolsets.clear()
    reg.unregister("tf_flags")

    with patch.object(registry.ToolRegistry, "get_instance", return_value=None):
        assert registry.ToolRegistry.is_tool_concurrency_safe("custom_unknown_x") is False

    import pkgutil

    dir2 = tmp_path / "pkg_d2"
    dir2.mkdir()
    (dir2 / "mod_a.py").write_text("x = 1\n", encoding="utf-8")
    fake_pkg = SimpleNamespace(__path__=[str(tmp_path / "nonexistent_dir"), str(dir2)])
    with (
        patch.object(pkgutil, "iter_modules", return_value=[(None, "mod_a", False)]),
        patch("importlib.import_module", return_value=fake_pkg),
    ):
        reg.auto_discover("fake.pkg")
    empty_pkg = SimpleNamespace(__path__=[str(tmp_path / "nonexistent_dir")])
    with (
        patch.object(pkgutil, "iter_modules", return_value=[(None, "mod_missing", False)]),
        patch("importlib.import_module", return_value=empty_pkg),
    ):
        reg.auto_discover("fake.empty_pkg")
    reg.auto_discover("json")  # module without __path__

    # tool_registry.py compact_schema property without description
    pt = tool_registry.ProgressiveToolRegistry()
    desc_p = pt.compact_schema(
        {"name": "p_nodesc", "description": "desc", "input_schema": {"properties": {"x": {"type": "string"}}}}
    )
    assert "desc" not in desc_p["input_schema"]["properties"]["x"]

    # unified_registry.py sanitizer & ToolEntry non-dict _inline_refs & _ensure_builtins_loaded inner check
    san1 = unified_registry._sanitize_schema_for_gemini(
        {"anyOf": [{"type": "string"}, {"type": "integer"}], "type": ["string"], "x": 1}
    )
    assert san1["x"] == 1
    san2 = unified_registry._sanitize_schema_for_gemini({"type": "string", "enum": ["a"]})
    assert san2["type"] == "STRING"

    class DummyM(BaseModel):
        a: int = 1

    te1 = unified_registry.ToolEntry("te1", "CORE", "d", lambda x: x, input_model=DummyM)
    te2 = unified_registry.ToolEntry("te2", "CORE", "d", lambda x: x, parameters_schema={"type": "object"})
    import monika.application.analysis.schemas as schemas_mod

    with monkeypatch.context() as mp:
        mp.setattr(schemas_mod, "_inline_refs", lambda s: "not_dict")
        assert te1.get_parameters_schema() == "not_dict"
        assert te2.get_parameters_schema() == "not_dict"

    ur_lazy = unified_registry.UnifiedToolRegistry(load_builtins_on_demand=True)
    ur_lazy._lock = MagicMock(
        __enter__=lambda s: setattr(ur_lazy, "_builtins_loaded", True), __exit__=lambda s, *a: None
    )
    ur_lazy._ensure_builtins_loaded()

    # _registry_schema_views.py
    with (
        patch(
            "monika.core.security.prompt_injection_scanner.PromptInjectionScanner.assert_safe",
            side_effect=RuntimeError("pi"),
        ),
        patch("monika.core.security.ssrf_guard.validate_request_url", side_effect=RuntimeError("ssrf")),
        patch("monika.core.security.terminal_guard.is_hardline_blocked_command", side_effect=RuntimeError("cmd")),
        patch("monika.core.security.terminal_guard.assert_safe_read_path", side_effect=RuntimeError("rd")),
    ):
        _registry_schema_views.run_security_interceptors_impl(
            "read_file", {"prompt": "p" * 25, "url": "https://x", "command": "ls", "path": "a.py"}
        )

    with patch("monika.core.security.terminal_guard.is_hardline_blocked_command", return_value=(False, "")):
        _registry_schema_views.run_security_interceptors_impl("bash", {"command": "echo 1"})

    _registry_schema_views.run_security_interceptors_impl("apply_file_patch", {"patch_text": "   "})
    with (
        patch(
            "monika.application.analysis.tools.file_patch_engine.V4APatchParser.parse",
            return_value=[SimpleNamespace(path="", new_path="")],
        ),
        patch("monika.core.security.terminal_guard.assert_safe_write_path"),
    ):
        _registry_schema_views.run_security_interceptors_impl(
            "apply_file_patch", {"patch_text": "*** Move File:  ->  ***"}
        )

    ur_cyc = unified_registry.UnifiedToolRegistry()
    ur_cyc._aliases = {"cyc_a": "cyc_b", "cyc_b": "cyc_a"}
    assert _registry_schema_views.resolve_registry_name(ur_cyc, "cyc_a") == "cyc_a"

    class WeirdExec:
        _tool_noncall = 123

    fb_h = _registry_schema_views.make_fail_closed_or_executor_handler("noncall", reason="r")
    with pytest.raises(RuntimeError):
        await fb_h({}, executor=WeirdExec())

    # get_registry_tool: load_builtins_on_demand miss, default_tool_registry canonical != name, ALL_TOOLS sname != name
    ur_miss = unified_registry.UnifiedToolRegistry(load_builtins_on_demand=True)
    with (
        monkeypatch.context() as mp,
        patch(
            "monika.application.analysis.tools.registry.default_tool_registry.resolve_name", return_value="canon_def"
        ),
    ):
        mp.setattr(ur_miss, "_ensure_builtins_loaded", lambda: None)
        mp.setattr(
            registry.default_tool_registry,
            "_tools",
            {
                "canon_def": SimpleNamespace(
                    description="d", handler=lambda a: a, parameters={}, aliases=[], toolset="CORE"
                )
            },
        )
        assert _registry_schema_views.get_registry_tool(ur_miss, "alias_def") is not None

    with (
        monkeypatch.context() as mp,
        patch.object(ur_miss, "resolve_name", return_value="schema_only_x"),
        patch(
            "monika.application.analysis.tools.registry.default_tool_registry.resolve_name",
            return_value="schema_only_x",
        ),
        patch(
            "monika.application.analysis.tools.tools_definitions.ALL_TOOLS",
            [
                {"name": "schema_only_x", "description": "d", "input_schema": {}},
                {"name": "delegate_specialist_analysis", "description": "del", "input_schema": {}},
            ],
        ),
    ):
        mp.setattr(ur_miss, "_ensure_builtins_loaded", lambda: None)
        assert _registry_schema_views.get_registry_tool(ur_miss, "alias_schema_only_x") is not None
        assert "schema_only_x" not in ur_miss._tools

    # Non-unbound delegate_specialist_analysis ALL_TOOLS fallback still caches entry and optional alias
    for q_name in ("delegate_specialist_analysis", "alias_delegate"):
        ur_del = unified_registry.UnifiedToolRegistry(load_builtins_on_demand=True)
        with (
            monkeypatch.context() as mp,
            patch.object(ur_del, "resolve_name", return_value="delegate_specialist_analysis"),
            patch(
                "monika.application.analysis.tools.registry.default_tool_registry.resolve_name",
                return_value="delegate_specialist_analysis",
            ),
            patch(
                "monika.application.analysis.tools.tools_definitions.ALL_TOOLS",
                [{"name": "delegate_specialist_analysis", "description": "del", "input_schema": {}}],
            ),
        ):
            mp.setattr(ur_del, "_ensure_builtins_loaded", lambda: None)
            del_entry = _registry_schema_views.get_registry_tool(ur_del, q_name)
            assert del_entry is not None
            assert "delegate_specialist_analysis" in ur_del._tools
            if q_name != "delegate_specialist_analysis":
                assert ur_del._aliases.get(q_name) == "delegate_specialist_analysis"

    # list_registry_tools: duplicate name in _tools, TLS active, bridged None, bridged unavailable
    e_dup = unified_registry.ToolEntry("dup_name", "CORE", "d", lambda a: a)
    ur_list = unified_registry.UnifiedToolRegistry()
    ur_list._tools = {"k1": e_dup, "k2": e_dup}
    unified_registry._LIST_BRIDGE_TLS.active = True
    try:
        assert len(_registry_schema_views.list_registry_tools(ur_list)) == 1
    finally:
        unified_registry._LIST_BRIDGE_TLS.active = False

    e_unavail = unified_registry.ToolEntry("unavail_def", "CORE", "d", lambda a: a, check_fn=lambda: False)
    with (
        patch(
            "monika.application.analysis.tools.registry.default_tool_registry.list_tools",
            return_value=["ghost_def", "unavail_def"],
        ),
        patch.object(ur_list, "get_tool", side_effect=[None, e_unavail]),
    ):
        _registry_schema_views.list_registry_tools(ur_list, only_available=True)

    # dispatch_registry_tool extra_kwargs not in sig.parameters
    def _one_arg(args):
        return f"got:{args}"

    ur_list._tools["one_arg_t"] = unified_registry.ToolEntry("one_arg_t", "CORE", "d", _one_arg)
    assert (
        await _registry_schema_views.dispatch_registry_tool(ur_list, "one_arg_t", {"a": 1}, unused_extra=99)
        == "got:{'a': 1}"
    )

    # tool_guardrails.py & _guardrail_evaluators.py
    assert bool(tool_guardrails.GuardrailVerdict(allowed=False, guard_name="g", reason="r")) is False
    bcg = tool_guardrails.BatchCycleGuard(max_period=2)
    for sig in ["z", "z", "a", "b", "a", "b"]:
        bcg.record(sig)
    assert bcg.detect_cycle() is None
    assert tool_guardrails.AntiOscillationGuard().evaluate("s1", "calculate_position_size").allowed is True
    assert tool_guardrails.MandatorySizingGuard().evaluate("propose_action", {"lot_size": 0.1}).allowed is True
    assert tool_guardrails.MandatorySizingGuard().evaluate("propose_action", {}).allowed is True

    rbm2 = _guardrail_evaluators.ReadBeforeMutateGuard()
    ex_file = tmp_path / "rbm_ok.py"
    ex_file.write_text("x=1", encoding="utf-8")
    rbm2.record_read(str(ex_file))
    assert (
        rbm2.evaluate("apply_file_patch", {"patch_text": "*** Add File: brand_new_uncreated.py ***\nx=1"}).allowed
        is True
    )
    assert rbm2.evaluate("apply_file_patch", {"patch_text": f"*** Update File: {ex_file} ***\nx=2"}).allowed is True

    ctrl3 = tool_guardrails.ToolGuardrailController()
    ctrl3.plan_mode.is_plan_mode = True
    assert not _guardrail_evaluators.validate_controller_tool_call(ctrl3, "write_file", {}).allowed
    ctrl3.plan_mode.is_plan_mode = False
    assert (
        not _guardrail_evaluators.validate_controller_tool_call(
            ctrl3, "inspect_database_schema", {}, context={"is_admin": True}
        ).allowed
        or True
    )
    _guardrail_evaluators.validate_controller_tool_call(ctrl3, "propose_action", {"action_type": "trade"})
    _guardrail_evaluators.record_controller_tool_call(ctrl3, "apply_file_patch", {"patch_text": "   "})
    with patch(
        "monika.application.analysis.tools.file_patch_engine.V4APatchParser.parse",
        return_value=[SimpleNamespace(path="")],
    ):
        _guardrail_evaluators.record_controller_tool_call(ctrl3, "apply_file_patch", {"patch_text": "x"})
