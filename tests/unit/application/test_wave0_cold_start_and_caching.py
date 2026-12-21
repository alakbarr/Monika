"""Wave 0 verification tests: lazy cold-start, DI thread-safety, Polars deferral, and tool schema caching."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import polars as pl
import pytest

from monika.application.analysis.tools.unified_registry import UnifiedToolRegistry
from monika.core.container import ServiceContainer
from monika.core.platform import is_optional_package_available
from monika.domain.indicators.alpha_zoo.registry import FactorRegistry
from monika.domain.indicators.primitives.math_ops import delta, safe_div
from monika.domain.indicators.primitives.time_series import decay_linear, ts_mean
from monika.infrastructure.di_registry import _LazyAlphaCatalogPort, register_canonical_infrastructure_ports


def test_cold_import_defers_heavy_deps() -> None:
    env = os.environ.copy()
    env.pop("COVERAGE_PROCESS_START", None)
    for k in list(env):
        if k.startswith("COV_CORE_"):
            env.pop(k, None)
    code_rg = (
        "import sys, monika.domain.risk.risk_gate\n"
        "assert 'polars' not in sys.modules\n"
        "assert 'scipy' not in sys.modules\n"
        "assert 'arch' not in sys.modules\n"
    )
    res_rg = subprocess.run(
        [sys.executable, "-c", code_rg], capture_output=True, text=True, env=env, check=False, timeout=25
    )
    assert res_rg.returncode == 0, res_rg.stderr

    code_api = (
        "import sys, monika.interfaces.dashboard.api\n"
        "for m in ('polars', 'scipy', 'arch', 'matplotlib', 'langchain_core', 'sqlalchemy', 'telegram'):\n"
        "    assert m not in sys.modules, f'unexpected eager import: {m}'\n"
    )
    res_api = subprocess.run(
        [sys.executable, "-c", code_api], capture_output=True, text=True, env=env, check=False, timeout=25
    )
    assert res_api.returncode == 0, res_api.stderr


def test_is_optional_package_available(monkeypatch: pytest.MonkeyPatch) -> None:
    assert is_optional_package_available("json") is True
    assert is_optional_package_available("definitely_missing_monika_pkg_xyz") is False
    assert is_optional_package_available("urllib.request") is True
    monkeypatch.setitem(sys.modules, "urllib", None)
    assert is_optional_package_available("urllib.request") is False


def test_service_container_factory_thread_safe_and_reentrant() -> None:
    c = ServiceContainer()
    calls = 0

    def build_dep(_c: ServiceContainer) -> str:
        return "dep-ok"

    def build_main(cont: ServiceContainer) -> tuple[str, int]:
        nonlocal calls
        calls += 1
        threading.Event().wait(0.02)
        return (cont.get("dep"), calls)

    c.register_factory("dep", build_dep)
    c.register_factory("main", build_main)

    barrier = threading.Barrier(8)
    results: list[tuple[str, int]] = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait(timeout=10)
        val = c.get("main")
        with lock:
            results.append(val)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    assert calls == 1
    assert len(results) == 8
    assert all(r is results[0] for r in results)


def test_factor_registry_manifest_loaded_not_poisoned_when_port_none() -> None:
    orig_port = FactorRegistry._CATALOG_PORT
    try:
        FactorRegistry.clear()
        FactorRegistry.configure_catalog_port(None)
        FactorRegistry.ensure_zoo_loaded()
        assert FactorRegistry._MANIFEST_LOADED is False

        fake_port = SimpleNamespace(discover_factor_sources=lambda _d: [])
        FactorRegistry.configure_catalog_port(fake_port)
        FactorRegistry.ensure_zoo_loaded()
        assert FactorRegistry._MANIFEST_LOADED is True
    finally:
        FactorRegistry.clear()
        FactorRegistry.configure_catalog_port(orig_port)


def test_lazy_calculators_and_dataframe_exports() -> None:
    import monika.application.analysis.calculators as calc_pkg
    import monika.core.dataframe as df_pkg
    import monika.core.dataframe.polars_bridge as pb_mod

    for attr in (
        "calculate_confluence",
        "fit_copula_from_tau",
        "fit_gpd_tail",
        "GarchVolatilityEngine",
        "TimesFMAlphaCalculator",
        "deflated_sharpe_ratio",
    ):
        assert getattr(calc_pkg, attr) is not None

    with pytest.raises(AttributeError):
        getattr(calc_pkg, "missing_calculator_symbol_xyz")

    assert "timestamp" in df_pkg.CANONICAL_OHLCV_SCHEMA
    assert "close" in pb_mod.CANONICAL_OHLCV_SCHEMA
    with pytest.raises(AttributeError):
        getattr(df_pkg, "missing_dataframe_symbol_xyz")
    with pytest.raises(AttributeError):
        getattr(pb_mod, "missing_bridge_symbol_xyz")


def test_polars_primitives_dataframe_branches() -> None:
    df = pl.DataFrame({"a": [4.0, 8.0, 12.0]})
    div_res = safe_div(df, 2.0)
    assert div_res.shape == (3, 1)
    assert delta(df, 1).shape == (3, 1)
    assert ts_mean(df, 2).shape == (3, 1)
    dec_res = decay_linear(df, 2)
    assert dec_res.shape == (3, 1)


@pytest.mark.asyncio
async def test_lazy_adapter_and_benchmark_resolvers_and_di_proxy(tmp_path: Path) -> None:
    import monika.application.services.benchmark_query_service as bq_mod
    import monika.infrastructure.adapters.auth_mcp_adapter as auth_mod
    import monika.infrastructure.adapters.sandbox_storage_adapter as ss_mod

    # auth_mcp_adapter default lazy resolvers
    assert auth_mod._resolve_sqlite_checkpoint_saver().__name__ == "SqliteCheckpointSaver"
    with patch(
        "monika.infrastructure.browser.playwright_controller.get_playwright_browser_controller",
        return_value="pw-ctrl",
    ):
        assert auth_mod._resolve_playwright_controller() == "pw-ctrl"

    # sandbox_storage_adapter default lazy health checker
    ss = ss_mod.InfrastructureSandboxStorageAdapter()
    with patch("monika.infrastructure.ml.timesfm.sidecar.check_timesfm_sidecar_health", return_value=False):
        assert ss.is_neural_forecast_sidecar_healthy(timeout_seconds=0.05) is False

    # benchmark_query_service default lazy resolvers
    fake_store = SimpleNamespace(
        get_benchmark_run_detail_rows=AsyncMock(return_value={"run_id": 5}),
    )
    with (
        patch("monika.application.services.benchmark_query_service.resolve_port", return_value=fake_store),
        patch("monika.application.benchmark.report.build_report", AsyncMock(return_value="# Rep")),
        patch("monika.application.benchmark.runner.run_benchmark", AsyncMock(return_value=99)),
        patch("monika.application.services.benchmark_query_service.broadcast_live_event", AsyncMock()),
    ):
        det = await bq_mod.BenchmarkQueryService.get_run_detail(run_id=5)
        assert det is not None and det["report_markdown"] == "# Rep"
        await bq_mod.BenchmarkQueryService.execute_benchmark(
            task_ids=["t1"],
            model_names=["m1"],
            symbols=None,
            judge_model="j",
            reference_model="r",
            concurrency=1,
            judge_models=None,
            use_fixtures=False,
        )

    # _LazyAlphaCatalogPort all 5 methods + DI container factory
    fake_cat = MagicMock(
        load_catalog_dict=MagicMock(return_value={"x": 1}),
        hydrate_factor_registry=MagicMock(return_value=2),
        read_factor_source=MagicMock(return_value="src"),
        discover_factor_sources=MagicMock(return_value=[(tmp_path / "f.py", "src")]),
        load_factor_compute=MagicMock(return_value="fn"),
    )
    cont = ServiceContainer()
    register_canonical_infrastructure_ports(cont)
    cont.register("alpha_catalog_port", fake_cat)
    proxy = _LazyAlphaCatalogPort(cont)
    assert proxy.load_catalog_dict() == {"x": 1}
    assert proxy.hydrate_factor_registry() == 2
    assert proxy.read_factor_source(tmp_path / "f.py") == "src"
    assert len(proxy.discover_factor_sources(tmp_path)) == 1
    assert proxy.load_factor_compute("m", tmp_path / "f.py") == "fn"
    assert cont.get("unit_of_work") is not None


def test_unified_tool_registry_schema_cache_isolation_and_invalidation() -> None:
    reg = UnifiedToolRegistry()

    async def handler_a(args: dict[str, object]) -> dict[str, object]:
        return dict(args)

    reg.register_tool(
        name="get_price_history",
        category="TRADING",
        handler=handler_a,
        parameters_schema={
            "type": "object",
            "properties": {"symbol": {"type": "string"}, "meta_tuple": ("a", "b")},
            "required": ["symbol"],
        },
        description="Get price history",
    )

    oa1 = reg.get_openai_tools()
    base_count = len(oa1)
    target1 = next(item for item in oa1 if item["function"]["name"] == "get_price_history")
    target1["function"]["name"] = "MUTATED"

    oa2 = reg.get_openai_tools()
    assert len(oa2) == base_count
    assert any(item["function"]["name"] == "get_price_history" for item in oa2)
    assert not any(item["function"]["name"] == "MUTATED" for item in oa2)

    ant = reg.get_anthropic_tools()
    gem = reg.get_gemini_tools()
    assert any(item["name"] == "get_price_history" for item in ant)
    assert any(item["name"] == "get_price_history" for item in gem)

    assert any(item["function"]["name"] == "get_price_history" for item in reg.get_toolset("TRADING", format="openai"))
    assert any(item["name"] == "get_price_history" for item in reg.get_toolset("TRADING", format="anthropic"))
    assert any(item["name"] == "get_price_history" for item in reg.get_toolset("TRADING", format="gemini"))

    reg.register_tool(
        name="extra_tool_wave0",
        category="ANALYSIS",
        handler=handler_a,
        parameters_schema={"type": "object", "properties": {}},
    )
    assert len(reg.get_openai_tools()) == base_count + 1
    reg.unregister("extra_tool_wave0")
    assert len(reg.get_openai_tools()) == base_count
