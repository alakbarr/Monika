"""Full statement and branch coverage tests for startup_checks and _startup_runtime_probes."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.agent import _startup_runtime_probes, startup_checks


def _base_settings() -> dict:
    return {
        "environment": "paper",
        "paper_trading": {"enabled": True, "tp_detection_method": "close_price"},
        "trading": {
            "auto_execute": False,
            "risk": {
                "intraday_range_strategy_enabled": True,
                "risk_percent_per_trade": 1.0,
                "max_concurrent_positions": 5,
                "max_score_discrepancy_allowed": 3,
            },
            "edge_strategy": {"xti_pairs_readiness": {"enabled": True, "brent_symbol": "XBRUSD"}},
        },
        "llm": {
            "task_roles": {
                "stage1_fundamental": {"primary": "gemini-flash"},
                "coding_agent": {"primary": "ollama:qwen"},
            },
            "providers": {
                "gemini": {"enabled": True},
                "groq": {"enabled": True},
                "anthropic": {"enabled": False},
                "openai": {"enabled": True},
                "antigravity": {"enabled": True},
                "ninerouter": {"enabled": True},
                "typesafe": {"enabled": True},
                "ollama": {"enabled": True},
            },
            "model_catalog": {
                "gemini-3.5-flash-lite": {"provider": "gemini", "supports_tool_calling": True},
                "groq-qwen3.8-27b": {"provider": "groq", "supports_tool_calling": True},
                "jev-latest": {"provider": "typesafe", "supports_tool_calling": True},
                "kr/claude-sonnet-4.5": {"provider": "9router", "supports_tool_calling": True},
                "qwen": {"provider": "ollama", "supports_tool_calling": False},
                "gemini-flash": {"provider": "gemini", "supports_tool_calling": False},
            },
        },
    }


@pytest.mark.asyncio
async def test_startup_checks_and_probes_full_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for env_k in (
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEYS",
        "GEMINI_PAID_API_KEY",
        "GEMINI_API_KEY",
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
        "GROQ_API_KEYS",
        "GROQ_API_KEY",
        "OPENROUTER_PAID_API_KEY",
        "OPENROUTER_API_KEYS",
        "OPENROUTER_API_KEY",
        "TYPESAFE_API_KEYS",
        "TYPESAFE_API_KEY",
        "TELEGRAM_BOT_TOKEN",
        "FRED_API_KEY",
        "DATABASE_URL",
        "PAPER_TRADING_MODE",
        "MONIKA_TIER",
        "MT5_PATH",
    ):
        monkeypatch.delenv(env_k, raising=False)

    monkeypatch.setattr(
        "monika.application.agent.monitors.startup_watchdog.global_startup_watchdog",
        SimpleNamespace(report_progress=lambda *_a, **_kw: None),
    )

    # 1. _check_task_roles branches
    # Create tiny fake repo root with 3 .py files (valid call, kw call, syntax error)
    fake_repo = tmp_path / "repo"
    src_pkg = fake_repo / "src" / "monika"
    src_pkg.mkdir(parents=True)
    (src_pkg / "a.py").write_text("get_client_for_task('stage1_fundamental')\n", encoding="utf-8")
    (src_pkg / "b.py").write_text("x._get_cached_client(task_role='unknown_role')\n", encoding="utf-8")
    (src_pkg / "bad.py").write_text("def broken(:\n", encoding="utf-8")
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: fake_repo)

    runtime_ops_mock = SimpleNamespace(
        get_adaptive_thinking_role_sets=lambda: ({"stage1_fundamental"}, {"unknown"}),
        create_llm_factory=lambda _s: SimpleNamespace(
            _create_client_instance=lambda model_id, _cfg: SimpleNamespace(
                generate=AsyncMock(return_value="ok" if "9router" not in model_id else None),
                classify_json=AsyncMock(return_value={"ok": True}),
                last_served_model="served-alt",
            )
        ),
        ensure_ninerouter_running=lambda: (_ for _ in ()).throw(RuntimeError("9r")),
        ensure_antigravity_bridge_running=lambda: None,
        check_antigravity_bridge_health=lambda: {"healthy": True, "tier": "pro", "transport": "stdio"},
        get_groq_model_aliases=lambda: {"fast": "llama-3.3", "missing": "missing-id"},
        probe_broker_library_mode=lambda: "mt5-mock",
        create_broker_client=lambda _s: SimpleNamespace(
            connect=AsyncMock(return_value=True),
            get_symbol_info=AsyncMock(return_value=None),
            disconnect=AsyncMock(),
        ),
        resolve_model_provider=lambda **kw: "ollama" if "ollama" in kw["model_name"] else "gemini",
        validate_role_token_headroom=lambda _s: {
            "ok": True,
            "errors": ["err1"],
            "conflicts": [
                {"role": "r1", "slot": "primary", "max_tokens": 100, "thinking_budget": 80, "min_output_reserve": 50}
            ],
        },
    )

    class _Tx:
        async def __aenter__(self):
            return SimpleNamespace()

        async def __aexit__(self, *_a):
            return False

    runtime_store_mock = SimpleNamespace(
        open_direct_tx=lambda: _Tx(),
        inspect_database_schema=AsyncMock(
            return_value=SimpleNamespace(
                connected=True,
                db_type="SQLite",
                db_display="sqlite://",
                missing_tables=[],
                missing_columns=[],
                verified_table_count=12,
                has_pgvector=False,
                warnings=["w1"],
                ok=True,
            )
        ),
        delete_system_configs_by_prefix=AsyncMock(),
        list_system_configs_by_prefix=AsyncMock(
            return_value=[
                ("synthesized_strategy_stub", 'direction="buy" confidence=0.82'),
                ("synthesized_strategy_heal", json.dumps({"strategy_id": "s1", "python_code": "bad"})),
                ("synthesized_strategy_bad", "{not json"),
            ]
        ),
        delete_system_configs_by_keys=AsyncMock(),
        update_system_config_values=AsyncMock(return_value=1),
        commit_tx=AsyncMock(),
        check_and_update_budget_status=AsyncMock(
            return_value={
                "mtd_cost": 1.0,
                "monthly_budget": 10.0,
                "usage_pct": 10.0,
                "daily_cost": 0.1,
                "daily_budget": 1.0,
                "is_paused": False,
            }
        ),
        verify_order_block_model_available=lambda: (False, "no OB"),
        probe_dxy_data_table=AsyncMock(side_effect=RuntimeError("no dxy")),
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: runtime_store_mock if name == "agent_runtime_store" else runtime_ops_mock,
    )

    # Strategy synthesis heal files on disk
    rt_strat = tmp_path / "rt_strat"
    st_strat = tmp_path / "st_strat"
    rt_strat.mkdir()
    st_strat.mkdir()
    (st_strat / "s1.py").write_text("def run():\n    return 1\n", encoding="utf-8")
    monkeypatch.setattr("monika.core.paths.get_runtime_strategies_dir", lambda: rt_strat)
    monkeypatch.setattr("monika.core.paths.get_static_strategies_dir", lambda: st_strat)
    monkeypatch.setattr(
        "monika.application.scheduler.strategy_synthesis_scheduler.StrategySynthesisScheduler.sanitize_strategy_code",
        staticmethod(lambda c: c),
    )
    monkeypatch.setattr(
        "monika.application.scheduler.strategy_synthesis_scheduler.StrategySynthesisScheduler._lint_check_code",
        staticmethod(lambda c: (c != "bad", [])),
    )
    monkeypatch.setattr(
        "monika.application.analysis.memory.chronicle_writer.ChronicleWriter.sync_macro_reality_from_file",
        AsyncMock(return_value=2),
    )
    monkeypatch.setattr(
        "monika.application.analytics.paper_tracker.PaperTracker.get_statistics",
        AsyncMock(return_value={"total_trades": 5, "win_rate_pct": 60.0}),
    )

    # httpx async client mock for Groq validation
    class _FakeResp:
        status_code = 200

        def json(self) -> dict:
            return {"data": [{"id": "llama-3.3"}]}

    class _FakeHttpClient:
        def __init__(self, **_kw) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def get(self, *_a, **_kw):
            return _FakeResp()

    monkeypatch.setattr("httpx.AsyncClient", _FakeHttpClient)
    monkeypatch.setenv("GEMINI_API_KEY", "g-key")
    monkeypatch.setenv("GROQ_API_KEYS", "groq-key-1")
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-key")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///test.db")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "real-token")
    monkeypatch.setenv("FRED_API_KEY", "fred-key")

    settings = _base_settings()
    settings["environment"] = "live"
    checker = startup_checks.StartupChecker(settings)
    ok, warns = await checker.run_all_checks()
    assert ok is False and len(warns) >= 1

    # Additional startup_checks branches:
    # - run_startup_checks helper with failing DB early return
    runtime_store_fail = SimpleNamespace(
        inspect_database_schema=AsyncMock(return_value=SimpleNamespace(connected=False, error="conn refused"))
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: runtime_store_fail if name == "agent_runtime_store" else runtime_ops_mock,
    )
    assert (
        await startup_checks.run_startup_checks({"llm": {"task_roles": {}}, "paper_trading": {"enabled": True}})
        is False
    )

    # Restore store/ops
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: runtime_store_mock if name == "agent_runtime_store" else runtime_ops_mock,
    )

    # _check_task_roles outer exception
    monkeypatch.setattr(checker, "settings", {"llm": None})
    assert checker._check_task_roles()[0] is True

    # _check_critical_constants & _check_specialist_prompts & _check_preflight_baselines failures
    monkeypatch.setattr("monika.core.primitives.constants.MARKET_OUTCOME_EXIT_REASONS", [])
    assert checker._check_critical_constants()[0] is False
    monkeypatch.setattr(
        "monika.application.analysis.stages.per_asset._render_specialist_prompt",
        lambda *_a: (_ for _ in ()).throw(RuntimeError("tmpl err")),
    )
    assert checker._check_specialist_prompts()[0] is False
    monkeypatch.setattr("monika.application.analysis.stages.preflight_gate.EMPIRICAL_ACTIVE_MEDIANS", {})
    assert checker._check_preflight_baselines()[0] is False

    # _check_paper_trading_gate live mode failure branches
    monkeypatch.setattr(sys, "argv", ["monika"])
    live_settings = {
        "paper_trading": {"enabled": False, "tp_detection_method": "high_low", "min_trades": 5},
        "trading": {
            "auto_execute": True,
            "risk": {
                "intraday_range_strategy_enabled": False,
                "risk_percent_per_trade": 2.0,
                "max_concurrent_positions": 10,
                "max_score_discrepancy_allowed": 1,
            },
        },
    }
    checker_live = startup_checks.StartupChecker(live_settings)
    ok_live, warns_live = await checker_live._check_paper_trading_gate()
    assert ok_live is False and "max_concurrent_positions is high" in warns_live

    # PaperTracker exception in live mode
    monkeypatch.setattr(
        "monika.application.analytics.paper_tracker.PaperTracker.get_statistics",
        AsyncMock(side_effect=RuntimeError("db fail")),
    )
    ok_live2, _ = await checker_live._check_paper_trading_gate()
    assert ok_live2 is False

    # _check_db_schema: missing_tables, missing_columns, PostgreSQL + pgvector True, and sub-block errors
    runtime_store_pg = SimpleNamespace(
        open_direct_tx=lambda: _Tx(),
        inspect_database_schema=AsyncMock(
            return_value=SimpleNamespace(
                connected=True,
                db_type="PostgreSQL",
                db_display="pg://",
                missing_tables=["news_items"],
                missing_columns=[],
                verified_table_count=10,
                has_pgvector=True,
                warnings=[],
                ok=False,
            )
        ),
        delete_system_configs_by_prefix=AsyncMock(side_effect=RuntimeError("bias err")),
        check_and_update_budget_status=AsyncMock(side_effect=RuntimeError("budget err")),
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: runtime_store_pg if name == "agent_runtime_store" else runtime_ops_mock,
    )
    monkeypatch.setattr(
        "monika.application.analysis.memory.chronicle_writer.ChronicleWriter.sync_macro_reality_from_file",
        AsyncMock(side_effect=RuntimeError("chron err")),
    )
    ok_pg, _ = await checker_live._check_db_schema()
    assert ok_pg is False

    runtime_store_pg.inspect_database_schema = AsyncMock(
        return_value=SimpleNamespace(
            connected=True,
            db_type="PostgreSQL",
            db_display="pg://",
            missing_tables=[],
            missing_columns=["col_a"],
            verified_table_count=10,
            has_pgvector=None,
            warnings=[],
            ok=True,
        )
    )
    assert (await checker_live._check_db_schema())[0] is True

    # _startup_runtime_probes additional branches:
    # check_api_keys: factory error, bridge unhealthy, ping TimeoutError, Groq request error, ollama model missing
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: runtime_store_mock if name == "agent_runtime_store" else runtime_ops_mock,
    )
    runtime_ops_mock.check_antigravity_bridge_health = lambda: {"healthy": False, "message": "down"}
    runtime_ops_mock.create_llm_factory = lambda _s: SimpleNamespace(
        _create_client_instance=lambda *_a: SimpleNamespace(
            generate=AsyncMock(side_effect=TimeoutError()),
        )
    )

    class _ErrHttpClient(_FakeHttpClient):
        async def get(self, *_a, **_kw):
            raise RuntimeError("http err")

    monkeypatch.setattr("httpx.AsyncClient", _ErrHttpClient)
    probe_settings = _base_settings()
    probe_settings["llm"]["providers"]["ollama"] = {"enabled": True}
    probe_settings["llm"]["model_catalog"].pop("qwen", None)
    await _startup_runtime_probes.check_api_keys(SimpleNamespace(settings=probe_settings))

    runtime_ops_mock.create_llm_factory = lambda _s: (_ for _ in ()).throw(RuntimeError("factory err"))
    ok_fac, _ = await _startup_runtime_probes.check_api_keys(SimpleNamespace(settings=probe_settings))
    assert ok_fac is False

    # check_mt5_connection: ImportError, connect=False (paper vs live), connect=True with symbol found
    runtime_ops_mock.create_broker_client = lambda _s: (_ for _ in ()).throw(ImportError("no mt5"))
    assert (
        await _startup_runtime_probes.check_mt5_connection(SimpleNamespace(settings=probe_settings, mt5_client=None))
    )[0] is True
    runtime_ops_mock.create_broker_client = lambda _s: SimpleNamespace(connect=AsyncMock(return_value=False))
    assert (
        await _startup_runtime_probes.check_mt5_connection(
            SimpleNamespace(settings={"paper_trading": {"enabled": False}}, mt5_client=None)
        )
    )[0] is False
    assert (
        await _startup_runtime_probes.check_mt5_connection(
            SimpleNamespace(settings={"paper_trading": {"enabled": True}}, mt5_client=None)
        )
    )[0] is True
    runtime_ops_mock.create_broker_client = lambda _s: SimpleNamespace(
        connect=AsyncMock(return_value=True),
        get_symbol_info=AsyncMock(return_value={"name": "XBRUSD"}),
        disconnect=AsyncMock(),
    )
    assert (
        await _startup_runtime_probes.check_mt5_connection(SimpleNamespace(settings=probe_settings, mt5_client=None))
    )[0] is True
    runtime_ops_mock.create_broker_client = lambda _s: SimpleNamespace(
        connect=AsyncMock(side_effect=RuntimeError("boom"))
    )
    assert (
        await _startup_runtime_probes.check_mt5_connection(SimpleNamespace(settings=probe_settings, mt5_client=None))
    )[0] is True

    # check_tool_handlers: missing handlers, import failure, ob_ok True, dxy ok, outer exception
    runtime_store_mock.verify_order_block_model_available = lambda: (True, "")
    runtime_store_mock.probe_dxy_data_table = AsyncMock()
    monkeypatch.setattr(
        "monika.application.analysis.tools.tools_definitions.ALL_TOOLS",
        [{"name": "nonexistent_tool_xyz"}, {"name": "get_market_quote"}],
    )
    ok_th_missing, _ = await _startup_runtime_probes.check_tool_handlers(
        SimpleNamespace(settings=probe_settings, db_engine=None)
    )
    assert ok_th_missing is False
    from monika.application.analysis.tools.unified_registry import unified_tool_registry

    assert unified_tool_registry.get_unbound_schema_tools() == []

    orig_import = _startup_runtime_probes.importlib.import_module
    monkeypatch.setattr(
        _startup_runtime_probes.importlib,
        "import_module",
        lambda name: (_ for _ in ()).throw(ImportError("bad")) if "tools.domain" in name else orig_import(name),
    )
    ok_th, _ = await _startup_runtime_probes.check_tool_handlers(
        SimpleNamespace(settings=probe_settings, db_engine=None)
    )
    assert ok_th is False
    monkeypatch.setattr(_startup_runtime_probes.importlib, "import_module", orig_import)

    runtime_store_bad_th = SimpleNamespace(open_direct_tx=lambda: (_ for _ in ()).throw(RuntimeError("tx err")))
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: runtime_store_bad_th if name == "agent_runtime_store" else runtime_ops_mock,
    )
    assert (
        await _startup_runtime_probes.check_tool_handlers(SimpleNamespace(settings=probe_settings, db_engine=None))
    )[0] is True

    # check_model_roles: notes path out of bounds, anthropic init success & failure
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: runtime_store_mock if name == "agent_runtime_store" else runtime_ops_mock,
    )
    monkeypatch.setattr(
        "monika.application.analytics.performance_reviewer.PERFORMANCE_NOTES_PATH", tmp_path / "outside.md"
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant")
    monkeypatch.setitem(sys.modules, "anthropic", SimpleNamespace(AsyncAnthropic=lambda: object()))
    assert _startup_runtime_probes.check_model_roles(SimpleNamespace(settings=probe_settings))[0] is False
    monkeypatch.setitem(
        sys.modules, "anthropic", SimpleNamespace(AsyncAnthropic=lambda: (_ for _ in ()).throw(RuntimeError("ant")))
    )
    assert _startup_runtime_probes.check_model_roles(SimpleNamespace(settings=probe_settings))[0] is False

    # check_token_headroom strict=True & clean (no conflicts)
    assert (
        _startup_runtime_probes.check_token_headroom(SimpleNamespace(settings=probe_settings), strict=True)[0] is False
    )
    runtime_ops_mock.validate_role_token_headroom = lambda _s: {"ok": True, "errors": [], "conflicts": []}
    assert _startup_runtime_probes.check_token_headroom(SimpleNamespace(settings={"llm": {}}))[0] is True


@pytest.mark.asyncio
async def test_startup_checks_and_probes_remaining_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for env_k in (
        "TELEGRAM_BOT_TOKEN",
        "FRED_API_KEY",
        "DATABASE_URL",
        "MT5_PATH",
        "GROQ_API_KEYS",
        "ANTHROPIC_API_KEY",
    ):
        monkeypatch.delenv(env_k, raising=False)
    monkeypatch.setattr(
        "monika.application.agent.monitors.startup_watchdog.global_startup_watchdog",
        SimpleNamespace(report_progress=lambda *_a, **_kw: None),
    )

    # 1. run_all_checks: every non-DB subcheck failing AND every subcheck passing
    c = startup_checks.StartupChecker({"llm": {"task_roles": {}}, "paper_trading": {"enabled": True}})
    for attr in (
        "_check_task_roles",
        "_check_critical_constants",
        "_check_specialist_prompts",
        "_check_preflight_baselines",
        "_check_model_roles",
        "_check_token_headroom",
    ):
        monkeypatch.setattr(c, attr, lambda: (False, [attr]))
    for aattr in ("_check_paper_trading_gate", "_check_api_keys", "_check_mt5_connection", "_check_tool_handlers"):
        monkeypatch.setattr(c, aattr, AsyncMock(return_value=(False, [aattr])))
    monkeypatch.setattr(c, "_check_db_schema", AsyncMock(return_value=(True, [])))
    monkeypatch.setattr(c, "_check_external_services", lambda: ["ext"])
    ok_fail, warns_fail = await c.run_all_checks()
    assert ok_fail is False and len(warns_fail) >= 10

    for attr in (
        "_check_task_roles",
        "_check_critical_constants",
        "_check_specialist_prompts",
        "_check_preflight_baselines",
        "_check_model_roles",
        "_check_token_headroom",
    ):
        monkeypatch.setattr(c, attr, lambda: (True, []))
    for aattr in ("_check_paper_trading_gate", "_check_api_keys", "_check_mt5_connection", "_check_tool_handlers"):
        monkeypatch.setattr(c, aattr, AsyncMock(return_value=(True, [])))
    assert (await c.run_all_checks())[0] is True

    # 2. _check_task_roles: AST calls without role str, all roles valid, non-stage1 roles, validate_all_role_profiles raises
    fake_repo = tmp_path / "repo2"
    src_pkg = fake_repo / "src" / "monika"
    src_pkg.mkdir(parents=True)
    (src_pkg / "c.py").write_text(
        "get_client_for_task('r1')\nget_client_for_task(other='x')\nget_client_for_task()\nget_client_for_task(role=dyn)\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: fake_repo)
    from monika.core.config.profile_applicator import ALL_TASK_ROLES
    from monika.core.config.role_profiles import _ZERO_THINKING_SET

    canonical_set = set(ALL_TASK_ROLES)
    budget_set = canonical_set - set(_ZERO_THINKING_SET)
    ops_clean = SimpleNamespace(
        get_adaptive_thinking_role_sets=lambda: (budget_set, set(_ZERO_THINKING_SET)),
        resolve_model_provider=lambda **_kw: "gemini",
        validate_role_token_headroom=lambda _s: {"ok": True, "errors": [], "conflicts": []},
        create_llm_factory=lambda _s: SimpleNamespace(
            _create_client_instance=lambda m, _cfg: (
                None if m == "none-model" else SimpleNamespace(generate=AsyncMock(return_value=None))
            )
        ),
        ensure_ninerouter_running=lambda: None,
        ensure_antigravity_bridge_running=lambda: None,
        check_antigravity_bridge_health=lambda: {"healthy": True, "tier": "pro", "transport": "stdio"},
        get_groq_model_aliases=lambda: {"fast": "llama-3.3"},
        probe_broker_library_mode=lambda: "mt5",
        create_broker_client=lambda _s: SimpleNamespace(connect=AsyncMock(return_value=True), disconnect=AsyncMock()),
    )

    class _Tx:
        async def __aenter__(self):
            return SimpleNamespace()

        async def __aexit__(self, *_a):
            return False

    store_clean = SimpleNamespace(
        open_direct_tx=lambda: _Tx(),
        inspect_database_schema=AsyncMock(side_effect=RuntimeError("db crash")),
        delete_system_configs_by_prefix=AsyncMock(),
        list_system_configs_by_prefix=AsyncMock(
            return_value=[
                ("synthesized_strategy_empty_id", json.dumps({"strategy_id": "", "python_code": "bad"})),
                ("synthesized_strategy_ok", json.dumps({"strategy_id": "ok1", "python_code": "good"})),
                ("synthesized_strategy_rt", json.dumps({"strategy_id": "rt1", "python_code": "bad"})),
                ("synthesized_strategy_miss", json.dumps({"strategy_id": "miss1", "python_code": "bad"})),
                ("synthesized_strategy_badfile", json.dumps({"strategy_id": "badf", "python_code": "bad"})),
            ]
        ),
        delete_system_configs_by_keys=AsyncMock(),
        update_system_config_values=AsyncMock(return_value=0),
        commit_tx=AsyncMock(),
        check_and_update_budget_status=AsyncMock(
            return_value={
                "mtd_cost": 0.0,
                "monthly_budget": 1.0,
                "usage_pct": 0.0,
                "daily_cost": 0.0,
                "daily_budget": 1.0,
                "is_paused": False,
            }
        ),
        verify_order_block_model_available=lambda: (True, ""),
        probe_dxy_data_table=AsyncMock(),
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda name, _cls: store_clean if name == "agent_runtime_store" else ops_clean,
    )
    c_roles = startup_checks.StartupChecker({"llm": {"task_roles": {"r1": {"primary": "m"}}}})
    assert c_roles._check_task_roles()[0] is True
    monkeypatch.setattr(
        "monika.core.config.role_profiles.validate_all_role_profiles",
        lambda: (_ for _ in ()).throw(ValueError("ssot boom")),
    )
    assert c_roles._check_task_roles()[0] is False

    # 3. _check_paper_trading_gate remaining branches
    mt5_file = tmp_path / "mt5.exe"
    mt5_file.write_text("exe", encoding="utf-8")
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/db")
    monkeypatch.setenv("MT5_PATH", str(mt5_file))
    pt_settings = {
        "paper_trading": {"enabled": False, "tp_detection_method": "bad_method", "min_trades": 10},
        "trading": {"auto_execute": False, "risk": {"max_score_discrepancy_allowed": 3}},
    }
    monkeypatch.setattr(
        "monika.core.config.settings.get_paper_graduation_thresholds",
        lambda _s: SimpleNamespace(min_trades=5, min_win_rate_pct=50.0),
    )
    monkeypatch.setattr(
        "monika.application.analytics.paper_tracker.PaperTracker.get_statistics",
        AsyncMock(return_value={"total_trades": 0, "win_rate_pct": 0.0}),
    )
    assert (await startup_checks.StartupChecker(pt_settings)._check_paper_trading_gate())[0] is False
    monkeypatch.setattr(
        "monika.application.analytics.paper_tracker.PaperTracker.get_statistics",
        AsyncMock(return_value={"total_trades": 50, "win_rate_pct": 80.0}),
    )
    await startup_checks.StartupChecker(pt_settings)._check_paper_trading_gate()
    monkeypatch.setattr(
        "monika.application.analytics.paper_tracker.PaperTracker.get_statistics",
        AsyncMock(side_effect=RuntimeError("err")),
    )
    await startup_checks.StartupChecker(pt_settings)._check_paper_trading_gate()

    # Conflicting live settings + PAPER_TRADING_MODE=true must fail closed
    monkeypatch.setenv("PAPER_TRADING_MODE", "true")
    conflict_ok, conflict_warns = await startup_checks.StartupChecker(
        {
            "paper_trading": {"enabled": False, "tp_detection_method": "close_price"},
            "trading": {"risk": {"max_score_discrepancy_allowed": 3}},
        }
    )._check_paper_trading_gate()
    assert conflict_ok is False
    assert "Conflicting PAPER_TRADING_MODE=true with live settings" in conflict_warns
    monkeypatch.delenv("PAPER_TRADING_MODE", raising=False)

    # 4. _check_db_schema remaining branches (outer exc + SQLite paper + pgvector=False + verified_table_count=0 + strategy files)
    assert (await c_roles._check_db_schema())[0] is False
    rt_s = tmp_path / "rt_s2"
    st_s = tmp_path / "st_s2"
    rt_s.mkdir()
    st_s.mkdir()
    (rt_s / "rt1.py").write_text("bad", encoding="utf-8")
    (st_s / "badf.py").write_text("bad", encoding="utf-8")
    monkeypatch.setattr("monika.core.paths.get_runtime_strategies_dir", lambda: rt_s)
    monkeypatch.setattr("monika.core.paths.get_static_strategies_dir", lambda: st_s)
    monkeypatch.setattr(
        "monika.application.scheduler.strategy_synthesis_scheduler.StrategySynthesisScheduler.sanitize_strategy_code",
        staticmethod(lambda x: x),
    )
    monkeypatch.setattr(
        "monika.application.scheduler.strategy_synthesis_scheduler.StrategySynthesisScheduler._lint_check_code",
        staticmethod(lambda x: (x == "good", [])),
    )
    store_clean.inspect_database_schema = AsyncMock(
        return_value=SimpleNamespace(
            connected=True,
            db_type="SQLite",
            db_display="sq",
            missing_tables=[],
            missing_columns=[],
            verified_table_count=0,
            has_pgvector=False,
            warnings=[],
            ok=True,
        )
    )
    assert (await startup_checks.StartupChecker({"environment": "paper"})._check_db_schema())[0] is True

    # 5. _startup_runtime_probes remaining branches
    assert len(_startup_runtime_probes.check_external_services(c_roles)) == 2
    monkeypatch.setenv("GROQ_API_KEYS", "")
    probe_cfg = {
        "llm": {
            "providers": {"ninerouter": {"enabled": True}, "openai": {"enabled": True}, "groq": {"enabled": False}},
            "model_catalog": {"none-model": {"provider": "openai"}, "alt-9r": {"provider": "nine_router"}},
        }
    }
    monkeypatch.setenv("OPENAI_API_KEY", "ok")
    await _startup_runtime_probes.check_api_keys(SimpleNamespace(settings=probe_cfg))
    monkeypatch.setattr("monika.application.agent._startup_runtime_probes.asyncio.gather", AsyncMock())

    # Groq key whitespace-comma (170->191) and status != 200 (177->191)
    class _Status500Resp:
        status_code = 500

    class _Status500Client:
        def __init__(self, **_kw) -> None:
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

        async def get(self, *_a, **_kw):
            return _Status500Resp()

    monkeypatch.setattr("httpx.AsyncClient", _Status500Client)
    probe_cfg["llm"]["providers"] = {"groq": {"enabled": True}}
    monkeypatch.setenv("GROQ_API_KEYS", ",")
    await _startup_runtime_probes.check_api_keys(SimpleNamespace(settings=probe_cfg))
    monkeypatch.setenv("GROQ_API_KEYS", "k1")
    await _startup_runtime_probes.check_api_keys(SimpleNamespace(settings=probe_cfg))

    monkeypatch.setitem(sys.modules, "httpx", None)
    await _startup_runtime_probes.check_api_keys(SimpleNamespace(settings=probe_cfg))

    await _startup_runtime_probes.check_mt5_connection(
        SimpleNamespace(
            settings={"trading": {"edge_strategy": {"xti_pairs_readiness": {"enabled": False}}}}, mt5_client=None
        )
    )

    monkeypatch.setattr(
        "monika.application.analysis.tools.tools_definitions.ALL_TOOLS",
        [
            {"name": "exec_tool"},
            {"name": "dh_tool"},
            {"name": "def_tool"},
            {"name": "unbound_def_t"},
            {"name": "alias_tool"},
            {"name": "custom_tool_t"},
            {"name": "unbound_u_t"},
            {"name": "custom_alias_t"},
            {"name": "boom_t"},
        ],
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.tool_executor.ToolExecutor",
        lambda *_a, **_kw: SimpleNamespace(
            _tool_exec_tool=True,
            execution_handlers=SimpleNamespace(dh_tool=True),
        ),
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.registry.default_tool_registry.get",
        lambda n: (
            object()
            if n == "def_tool"
            else (
                SimpleNamespace(handler=SimpleNamespace(_is_unbound_schema_handler=True))
                if n == "unbound_def_t"
                else None
            )
        ),
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.registry.default_tool_registry.resolve_name",
        lambda n: "resolved" if n == "alias_tool" else n,
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry._tools",
        {
            "custom_tool_t": SimpleNamespace(handler=SimpleNamespace(_is_unbound_schema_handler=False)),
            "unbound_u_t": SimpleNamespace(handler=SimpleNamespace(_is_unbound_schema_handler=True)),
        },
    )
    monkeypatch.setattr(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry._aliases",
        {"custom_alias_t": "custom_tool_t"},
    )
    ok_th2, _ = await _startup_runtime_probes.check_tool_handlers(SimpleNamespace(settings={}, db_engine=None))
    assert ok_th2 is False

    monkeypatch.setattr("monika.application.analysis.tools.unified_registry.unified_tool_registry._tools", None)
    assert (await _startup_runtime_probes.check_tool_handlers(SimpleNamespace(settings={}, db_engine=None)))[0] is False

    monkeypatch.setattr("monika.application.analytics.performance_reviewer.PERFORMANCE_NOTES_PATH", None)
    role_cfg_full = {
        "llm": {
            "task_roles": {
                "stage2_prescreen": {"primary": "antigravity@acct_b/cat-true"},
                "stage1_escalation": {"primary": "cat-true"},
            },
            "model_catalog": {"cat-true": {"provider": "gemini", "supports_tool_calling": True}},
        }
    }
    assert _startup_runtime_probes.check_model_roles(SimpleNamespace(settings=role_cfg_full))[0] is True


@pytest.mark.asyncio
async def test_startup_api_probes_opencode_keyless_free_and_unused_cli_providers(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    created_calls: list[tuple[str, dict]] = []
    generate_prompts: list[str] = []
    classify_models: list[str] = []

    def _make_client(model_id: str, cfg: dict):
        created_calls.append((model_id, dict(cfg)))

        async def _gen(prompt: str, **_kw):
            generate_prompts.append(prompt)
            return "OK"

        async def _cls(_prompt: str, **_kw):
            classify_models.append(model_id)
            return {"ok": True}

        return SimpleNamespace(generate=_gen, classify_json=_cls, last_served_model=model_id)

    runtime_ops_mock = SimpleNamespace(
        create_llm_factory=lambda _s: SimpleNamespace(_create_client_instance=_make_client),
        get_groq_model_aliases=lambda: {},
    )
    monkeypatch.setattr(
        "monika.application.bootstrap.resolve_port",
        lambda *_a, **_kw: runtime_ops_mock,
    )

    # Case 1: keyless opencode prefers free model over paid first entry; unused CLI provider logs INFO, referenced logs WARN
    settings_1 = {
        "llm": {
            "task_roles": {
                "bad_non_dict": "ignored",
                "active_role": {"primary": "codex/gpt-5", "fallbacks": ["other/model"]},
            },
            "providers": {
                "opencode": {"enabled": True},
                "codex": {"enabled": True},
                "claude_agent": {"enabled": True},
            },
            "model_catalog": {
                "opencode/muse-spark-1.3-contributor": {"provider": "opencode", "cost_tier": "paid"},
                "opencode/hy4-flash-free": {"provider": "opencode", "cost_tier": "free"},
            },
        }
    }
    with caplog.at_level(logging.INFO, logger="TradingAgent.StartupChecks"):
        ok1, _ = await _startup_runtime_probes.check_api_keys(SimpleNamespace(settings=settings_1))
    assert ok1 is True
    assert created_calls == [("opencode/hy4-flash-free", {"max_tokens": 256})]
    assert generate_prompts == ["Reply OK"]
    assert any(r.levelno == logging.WARNING and "'codex'" in r.message for r in caplog.records)
    assert any(r.levelno == logging.INFO and "'claude_agent'" in r.message for r in caplog.records)
    assert not any(r.levelno == logging.WARNING and "'claude_agent'" in r.message for r in caplog.records)

    # Case 2: keyless opencode falls back to non-preferred catalog free model & jev decision model uses classify_json
    created_calls.clear()
    settings_2 = {
        "llm": {
            "task_roles": {},
            "providers": {"opencode": {"enabled": True}},
            "model_catalog": {
                "opencode/muse-spark-1.3-contributor": {"provider": "opencode", "cost_tier": "paid"},
                "opencode/custom-jev-free": {"provider": "opencode", "cost_tier": "free"},
            },
        }
    }
    ok2, _ = await _startup_runtime_probes.check_api_keys(SimpleNamespace(settings=settings_2))
    assert ok2 is True
    assert created_calls == [("opencode/custom-jev-free", {"max_tokens": 256})]
    assert classify_models == ["opencode/custom-jev-free"]

    # Case 3: keyless opencode with ONLY paid models skips ping cleanly (no 401 ping)
    created_calls.clear()
    settings_3 = {
        "llm": {
            "task_roles": {},
            "providers": {"opencode": {"enabled": True}},
            "model_catalog": {
                "opencode/muse-spark-1.3-contributor": {"provider": "opencode", "cost_tier": "paid"},
            },
        }
    }
    ok3, _ = await _startup_runtime_probes.check_api_keys(SimpleNamespace(settings=settings_3))
    assert ok3 is True
    assert created_calls == []
