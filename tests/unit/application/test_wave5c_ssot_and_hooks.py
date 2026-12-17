"""Targeted unit tests for Wave 5C SSOT consolidation and cycle-free runtime hooks."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest


def test_tool_classification_ssot_helpers() -> None:
    """Validate file-write detection and centralized concurrency safety predicates."""
    from monika.core.security._tool_safety_predicates import (
        is_file_write_tool,
        resolve_default_concurrency_safety,
    )

    assert is_file_write_tool("edit_file") is True
    assert is_file_write_tool("delete_file") is True
    assert is_file_write_tool("read_file") is False
    assert is_file_write_tool("") is False

    assert resolve_default_concurrency_safety("write_note") is False
    assert resolve_default_concurrency_safety("get_dxy") is False
    assert resolve_default_concurrency_safety("web_search") is True
    assert resolve_default_concurrency_safety("read_file") is True
    assert resolve_default_concurrency_safety("unknown_custom_tool") is None


def test_strategy_profile_catalog_none_min_confluence(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure build_settings_patch omits auto_execute_min_confluence when spec leaves it None."""
    from monika.core.config._strategy_profile_catalog import (
        StrategyProfileCatalogBase,
        StrategyProfileSpec,
    )

    spec = StrategyProfileSpec(
        profile_id="test_custom",
        label="Test Custom",
        short_name="Custom",
        description="Custom profile without min confluence override",
        decision_mode="quant_profile",
        expected_trades_per_year="10",
        expected_win_rate_pct="50%",
        expected_cagr_pct="15%",
        expected_max_dd_pct="5%",
        risk={"max_daily_drawdown_percent": 5.0},
        strategies={},
        asset_universe=["EURUSD"],
        auto_execute_min_confluence=None,
    )
    monkeypatch.setattr(StrategyProfileCatalogBase, "get_profile", classmethod(lambda cls, name: spec))
    patch_dict = StrategyProfileCatalogBase.build_settings_patch("test_custom")
    assert "auto_execute_min_confluence" not in patch_dict["trading"]


def test_payload_pacing_expired_qps_pop_and_zero_pace() -> None:
    """Ensure expired per-fingerprint QPS entries are purged and zero pacing skips lookup."""
    from monika.infrastructure.llm.rate_limiting._payload_pacing import compute_payload_qps_and_pace_wait

    qps_map = {("gemini-2.5-flash", "fp1"): 10.0}
    last_map = {("gemini-2.5-flash", "fp1"): 5.0}
    qps_wait, pace_wait = compute_payload_qps_and_pace_wait(
        payload_qps_until=qps_map,
        payload_last_dispatch=last_map,
        canon="gemini-2.5-flash",
        payload_fingerprint="fp1",
        payload_pacing_seconds=0.0,
        now_mono=15.0,
    )
    assert qps_wait <= 0.0
    assert pace_wait == 0.0
    assert ("gemini-2.5-flash", "fp1") not in qps_map


def test_ffi_loader_register_signature_binder_idempotent_and_immediate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify binder deduplication and immediate execution when DLL instance is loaded."""
    from monika.core.native import _ffi_loader

    calls: list[object] = []

    def _binder(lib: object) -> None:
        calls.append(lib)

    orig_binders = list(_ffi_loader._SIGNATURE_BINDERS)
    try:
        monkeypatch.setattr(_ffi_loader, "_LIB_INSTANCE", object())
        _ffi_loader.register_signature_binder(_binder)
        _ffi_loader.register_signature_binder(_binder)
        assert len(calls) == 2
        assert _ffi_loader._SIGNATURE_BINDERS.count(_binder) == 1
    finally:
        _ffi_loader._SIGNATURE_BINDERS[:] = orig_binders


def test_unified_registry_schema_version_and_noncallable_builtin_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify _schema_version delegates to catalog and non-callable load hook degrades cleanly."""
    from monika.application.analysis.tools.unified_registry import UnifiedToolRegistry

    reg = UnifiedToolRegistry(load_builtins_on_demand=True)
    assert reg._schema_version == reg._catalog.schema_version

    monkeypatch.setattr("monika.application.analysis.tools.unified_registry.get_runtime_hook", lambda name: None)
    reg._ensure_builtins_loaded()
    assert reg._builtins_loaded is True


def test_executor_noncallable_load_hook(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify ToolExecutor handles unregistered/non-callable load_builtin_tools hook cleanly."""
    from monika.application.analysis.tools import executor as exec_mod

    monkeypatch.setattr(exec_mod._container, "get_runtime_hook", lambda name: None)
    te = exec_mod.ToolExecutor(None, settings={})
    assert te.settings == {}


def test_lazy_getattr_modules_and_judge_loop_notes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify PEP 562 lazy attribute compatibility and AttributeError on invalid names."""
    from monika.application.analysis.debate import judge_harness
    from monika.application.analysis.tools.handlers import model_config_tools

    assert model_config_tools.ConfigManagementService.__name__ == "ConfigManagementService"
    assert judge_harness.UnifiedAgentLoop.__name__ == "UnifiedAgentLoop"

    with pytest.raises(AttributeError):
        getattr(model_config_tools, "_no_such_attr_wave5c")
    with pytest.raises(AttributeError):
        getattr(judge_harness, "_no_such_attr_wave5c")


@pytest.mark.asyncio
async def test_judge_harness_loop_notes_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure incomplete Phase-1 agentic JSON feeds draft notes into Phase-2 extraction."""
    from monika.application.analysis.debate import judge_harness

    class _FakeLoop:
        @staticmethod
        def _get_real_client_method(client: object, name: str) -> object:
            return getattr(client, name, None)

        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

        async def run_loop(self, **kwargs: object) -> dict[str, str]:
            return {"final_text": '{"partial_only": 123}'}

    class _FakeDynamicLoader:
        @staticmethod
        def ensure_deferred_dispatch_tool_if_caching(tools: list[dict], client: object, settings: dict) -> list[dict]:
            return tools

    monkeypatch.setattr(judge_harness, "UnifiedAgentLoop", _FakeLoop, raising=False)
    monkeypatch.setattr(
        judge_harness,
        "invoke_runtime_hook",
        lambda name: _FakeDynamicLoader if name == "get_dynamic_tool_loader_cls" else _FakeLoop,
    )
    captured_prompts: list[str] = []

    async def _classify_json(prompt: str, **kwargs: object) -> dict[str, str]:
        captured_prompts.append(prompt)
        return {"verdict": "HOLD"}

    fake_client = SimpleNamespace(run_tool_agent=MagicMock(), classify_json=_classify_json)
    out = await judge_harness.execute_two_phase_judge(
        client=fake_client,
        system_prompt="sys",
        user_prompt="usr",
        agentic_prompt="ag",
        schema={"type": "object"},
        required_keys=("verdict",),
        stage_name="stage_x",
        is_agentic=True,
        tool_executor=object(),
        tools=[{"name": "get_chart"}],
    )
    assert out == {"verdict": "HOLD"}
    assert captured_prompts and "VERIFIED TOOL OBSERVATIONS / DRAFT NOTES" in captured_prompts[0]


@pytest.mark.asyncio
async def test_entrypoints_default_runtime_init_and_bootstrap_rate_limiter_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify entrypoints fallback _default_init_process_runtime and bootstrap rate limiter catch."""
    from monika.application import bootstrap
    from monika.application.orchestrator import entrypoints
    from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter

    boot_calls: list[str] = []
    log_calls: list[str] = []
    monkeypatch.setattr(bootstrap, "bootstrap_runtime", lambda: boot_calls.append("boot"))
    monkeypatch.setattr(
        "monika.core.telemetry.activity_logger.setup_logging",
        lambda **kwargs: log_calls.append(str(kwargs.get("log_dir"))),
    )
    entrypoints._default_init_process_runtime()
    assert boot_calls == ["boot"] and len(log_calls) == 1

    fallback_calls: list[str] = []
    monkeypatch.setattr(entrypoints, "_default_init_process_runtime", lambda: fallback_calls.append("default"))
    monkeypatch.setattr("monika.core.container.get_runtime_hook", lambda name: None)
    monkeypatch.setattr(entrypoints, "acquire_single_instance_lock", lambda: False)
    monkeypatch.setattr("sys.argv", ["monika"])
    with pytest.raises(SystemExit) as exc_info:
        await entrypoints._amain()
    assert exc_info.value.code == 75
    assert fallback_calls == ["default"]

    from monika.core.container import ServiceContainer

    monkeypatch.setattr(
        GeminiRateLimiter,
        "configure_from_settings",
        classmethod(lambda cls, cfg: (_ for _ in ()).throw(RuntimeError("rl err"))),
    )
    monkeypatch.setattr("monika.core.container.get_container", lambda: ServiceContainer())
    container = bootstrap.build_application_container(settings={"llm": {}})
    assert container.settings == {"llm": {}}


def test_tool_and_strategy_registry_hook_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify ToolRegistry.auto_discover and StrategyRegistry._ensure_loaded handle missing hooks safely."""
    from monika.application.analysis.strategies.registry import StrategyRegistry
    from monika.application.analysis.tools.registry import ToolRegistry

    reg = ToolRegistry()
    monkeypatch.setattr("monika.application.analysis.tools.registry.get_runtime_hook", lambda name: None)
    reg.auto_discover()
    monkeypatch.setattr("monika.application.analysis.tools.registry.get_runtime_hook", lambda name: lambda: "")
    reg.auto_discover()
    assert reg._tools == {}

    orig_strategies = dict(StrategyRegistry._registry)
    try:
        StrategyRegistry._registry.clear()
        monkeypatch.setattr("monika.core.container.get_runtime_hook", lambda name: None)
        StrategyRegistry._ensure_loaded()
        assert StrategyRegistry._registry == {}
    finally:
        StrategyRegistry._registry.update(orig_strategies)


def test_bootstrap_runtime_hooks_direct_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify every bootstrap runtime hook executes cleanly including empty auto-discover and deliverables load."""
    from monika.application import _bootstrap_runtime_hooks as hooks_mod
    from monika.application.analysis.tools import registry as reg_mod
    from monika.application.analysis.tools.unified_registry import unified_tool_registry

    from monika.application.plugins.engine.engine import get_plugin_engine

    assert hooks_mod.get_plugin_engine_hook() is get_plugin_engine()
    assert hooks_mod.get_default_tool_handler_package_hook() == "monika.application.analysis.tools.handlers"

    hooks_mod.load_builtin_tools_hook()
    assert unified_tool_registry.get_tool("present_deliverables") is not None

    discover_calls: list[bool] = []
    fake_dtr = SimpleNamespace(_tools={}, _handlers={}, auto_discover=lambda: discover_calls.append(True))
    monkeypatch.setattr(reg_mod, "default_tool_registry", fake_dtr)
    hooks_mod.load_builtin_tools_hook()
    assert discover_calls == [True]

    handlers = hooks_mod.build_executor_domain_handlers_hook(None)
    assert set(handlers) == {
        "execution_handlers",
        "position_handlers",
        "macro_handlers",
        "sentiment_handlers",
        "technical_handlers",
    }

    strat_calls: list[bool] = []
    monkeypatch.setattr("monika.application.analysis.strategies.is_loading_strategies", lambda: False)
    monkeypatch.setattr("monika.application.analysis.strategies.load_all_strategies", lambda: strat_calls.append(True))
    hooks_mod.ensure_strategies_loaded_hook()
    monkeypatch.setattr("monika.application.analysis.strategies.is_loading_strategies", lambda: True)
    hooks_mod.ensure_strategies_loaded_hook()
    assert strat_calls == [True]
