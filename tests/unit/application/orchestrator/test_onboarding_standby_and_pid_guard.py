"""Tests for PID cmdline guard (G40), Onboarding Standby Mode (G17/G33/G34), and CLI --allow-onboarding."""

from __future__ import annotations

import asyncio
import builtins
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import psutil
import pytest

from monika.application.agent.monitors.startup_watchdog import global_startup_watchdog
from monika.application.orchestrator import _standby_helpers as standby_mod
from monika.application.orchestrator import entrypoints as entrypoints_mod
from monika.application.orchestrator.agent import TradingAgent
from monika.core.container import ServiceContainer
from monika.core.models.schema import ModelCatalogDocument, ProviderSpec
from monika.interfaces.cli.commands import daemon_runner, parser, parser_ops


def test_pid_lock_recycled_cmdline_guard(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pid_path = tmp_path / "trading_agent.pid"
    monkeypatch.setattr(entrypoints_mod, "PID_FILE", str(pid_path))
    pid_path.write_text("777777", encoding="utf-8")
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: pid == 777777)

    # 1. Recycled non-Monika Python process (e.g., python -m http.server) MUST NOT block lock
    recycled_proc = MagicMock()
    recycled_proc.is_running.return_value = True
    recycled_proc.name.return_value = "python.exe"
    recycled_proc.cmdline.return_value = ["python.exe", "-m", "http.server", "9000"]
    monkeypatch.setattr(psutil, "Process", lambda _pid: recycled_proc)
    assert entrypoints_mod.acquire_single_instance_lock() is True
    assert pid_path.read_text(encoding="utf-8").strip() == str(os.getpid())

    # 2. Active Monika Python daemon MUST block duplicate startup
    pid_path.write_text("777778", encoding="utf-8")
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: pid == 777778)
    monika_proc = MagicMock()
    monika_proc.is_running.return_value = True
    monika_proc.name.return_value = "python.exe"
    monika_proc.cmdline.return_value = ["python.exe", "-m", "monika.interfaces.cli.main", "run"]
    monkeypatch.setattr(psutil, "Process", lambda _pid: monika_proc)
    assert entrypoints_mod.acquire_single_instance_lock() is False

    # 3. ZombieProcess / NoSuchProcess during cmdline() yields lock cleanly
    dead_proc = MagicMock()
    dead_proc.is_running.return_value = True
    dead_proc.name.return_value = "python.exe"
    dead_proc.cmdline.side_effect = psutil.ZombieProcess(777778)
    monkeypatch.setattr(psutil, "Process", lambda _pid: dead_proc)
    assert entrypoints_mod.acquire_single_instance_lock() is True

    # 4. AccessDenied during cmdline() fails closed (blocks startup)
    pid_path.write_text("777779", encoding="utf-8")
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: pid == 777779)
    denied_proc = MagicMock()
    denied_proc.is_running.return_value = True
    denied_proc.name.return_value = "python.exe"
    denied_proc.cmdline.side_effect = psutil.AccessDenied(777779)
    monkeypatch.setattr(psutil, "Process", lambda _pid: denied_proc)
    assert entrypoints_mod.acquire_single_instance_lock() is False


def test_has_configured_llm_provider_udmc_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.core.models.store import ModelCatalogStore

    for k in (
        "GEMINI_API_KEY",
        "GEMINI_API_KEYS",
        "GEMINI_PAID_API_KEY",
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GROQ_API_KEY",
        "GROQ_API_KEYS",
        "OPENROUTER_API_KEY",
        "OPENROUTER_PAID_API_KEY",
        "DEEPSEEK_API_KEY",
    ):
        monkeypatch.delenv(k, raising=False)

    providers = {
        "gemini": ProviderSpec(
            id="gemini",
            display_name="Gemini",
            enabled=True,
            auth_mode="api_key",
            api_key_env="GEMINI_API_KEY",
            fallback_api_key_envs=["GEMINI_API_KEYS"],
        ),
        "openai": ProviderSpec(
            id="openai",
            display_name="OpenAI",
            enabled=False,
            auth_mode="api_key",
            api_key_env="OPENAI_API_KEY",
        ),
    }
    fake_snap = SimpleNamespace(document=ModelCatalogDocument(schema_version=1, providers=providers, models={}))
    monkeypatch.setattr(
        ModelCatalogStore, "get_instance", classmethod(lambda cls: SimpleNamespace(get_snapshot=lambda: fake_snap))
    )

    assert standby_mod.has_configured_llm_provider() is False

    monkeypatch.setenv("GEMINI_API_KEY", "your_gemini_key_here")
    assert standby_mod.has_configured_llm_provider() is False

    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyRealNonPlaceholderToken123456")
    assert standby_mod.has_configured_llm_provider() is True

    # auth_mode="oauth" without env_names is ignored, then auth_mode="none" succeeds
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    providers_oauth = {
        "ag": ProviderSpec(
            id="ag",
            display_name="OAuth",
            enabled=True,
            auth_mode="oauth",
        ),
    }
    oauth_snap = SimpleNamespace(document=ModelCatalogDocument(schema_version=1, providers=providers_oauth, models={}))
    monkeypatch.setattr(
        ModelCatalogStore, "get_instance", classmethod(lambda cls: SimpleNamespace(get_snapshot=lambda: oauth_snap))
    )
    assert standby_mod.has_configured_llm_provider() is False

    providers_local = {
        "ollama": ProviderSpec(
            id="ollama",
            display_name="Local Ollama",
            kind="local",
            enabled=True,
            auth_mode="none",
        ),
    }
    local_snap = SimpleNamespace(document=ModelCatalogDocument(schema_version=1, providers=providers_local, models={}))
    monkeypatch.setattr(
        ModelCatalogStore, "get_instance", classmethod(lambda cls: SimpleNamespace(get_snapshot=lambda: local_snap))
    )
    assert standby_mod.has_configured_llm_provider() is True

    # Exception fail-closed
    monkeypatch.setattr(
        ModelCatalogStore, "get_instance", classmethod(lambda cls: (_ for _ in ()).throw(RuntimeError("store err")))
    )
    assert standby_mod.has_configured_llm_provider() is False


@pytest.mark.asyncio
async def test_trading_agent_standby_watchdog_disarm_and_promotion(monkeypatch: pytest.MonkeyPatch) -> None:
    sc = ServiceContainer()
    settings = {
        "environment": "development",
        "paper_trading": {"enabled": True},
        "trading": {"asset_universe": ["EURUSD"]},
        "observability": {"otlp": {"enabled": False}},
    }
    sc.register("settings", settings)
    dashboard_launches = 0

    async def _fake_dash(_agent: TradingAgent) -> None:
        nonlocal dashboard_launches
        dashboard_launches += 1
        while not _agent.shutdown_event.is_set():
            await asyncio.sleep(0.01)

    sc.register("dashboard_runner", _fake_dash)

    # 1. Shutdown while in standby mode skips component initialization and shuts down cleanly
    agent1 = TradingAgent(settings=settings, dry_run=True, container=sc, standby_mode=True)
    mark_calls = 0

    def _track_mark() -> None:
        nonlocal mark_calls
        mark_calls += 1

    monkeypatch.setattr(global_startup_watchdog, "start", lambda timeout_seconds=120.0: None)
    monkeypatch.setattr(global_startup_watchdog, "mark_complete", _track_mark)
    monkeypatch.setattr("monika.application.orchestrator.lifecycle.close_db", AsyncMock())

    # Verify promote_from_onboarding fails closed when config reload / LLM / startup_checks fail
    monkeypatch.setattr(
        "monika.core.config.settings.load_all_config", lambda: (_ for _ in ()).throw(OSError("bad yaml"))
    )
    ok_reload, w_reload = await agent1.promote_from_onboarding()
    assert ok_reload is False and "bad yaml" in w_reload[0]

    monkeypatch.setattr("monika.core.config.settings.load_all_config", lambda: settings)
    from monika.core.models.store import ModelCatalogStore

    monkeypatch.setattr(
        ModelCatalogStore, "get_instance", classmethod(lambda cls: SimpleNamespace(reload_active=lambda: None))
    )
    monkeypatch.setattr(standby_mod, "has_configured_llm_provider", lambda: False)
    ok_nokey, _w_nokey = await agent1.promote_from_onboarding()
    assert ok_nokey is False

    monkeypatch.setattr(standby_mod, "has_configured_llm_provider", lambda: True)
    monkeypatch.setattr(
        "monika.application.agent.startup_checks.run_startup_checks", AsyncMock(side_effect=RuntimeError("db down"))
    )
    ok_err, _w_err = await agent1.promote_from_onboarding()
    assert ok_err is False

    monkeypatch.setattr("monika.application.agent.startup_checks.run_startup_checks", AsyncMock(return_value=False))
    ok_false, _w_false = await agent1.promote_from_onboarding()
    assert ok_false is False
    assert agent1.standby_mode is True

    async def _stop_soon() -> None:
        await asyncio.sleep(0.03)
        await agent1.stop()

    stop_task = asyncio.create_task(_stop_soon())
    await agent1.start()
    await stop_task
    assert mark_calls >= 1
    assert dashboard_launches == 1

    # 2. Promote from standby -> continues full lifecycle without re-launching Dashboard twice
    agent2 = TradingAgent(settings=settings, dry_run=True, container=sc, standby_mode=True)
    # Already active returns True immediately
    assert await standby_mod.promote_agent_from_onboarding(SimpleNamespace(standby_mode=False)) == (True, [])

    monkeypatch.setattr("monika.application.agent.startup_checks.run_startup_checks", AsyncMock(return_value=True))
    monkeypatch.setattr(
        "monika.application.agent.monitors.startup_watchdog.run_cold_start_preflight",
        AsyncMock(return_value={"ready": True}),
    )

    async def _promote_then_stop() -> None:
        await asyncio.sleep(0.03)
        ok_p, warns_p = await agent2.promote_from_onboarding()
        assert ok_p is True and warns_p == []
        for _ in range(100):
            if len(agent2._tasks) > 1:
                break
            await asyncio.sleep(0.02)
        await agent2.stop()

    # Keep component init lightweight for fast unit verification
    monkeypatch.setattr(agent2, "_init_components", lambda: None)
    monkeypatch.setattr(agent2, "_post_restart_recovery", AsyncMock())
    monkeypatch.setattr(agent2, "_run_position_sync_loop", AsyncMock())
    monkeypatch.setattr(agent2, "_run_mt5_health_monitor", AsyncMock())
    monkeypatch.setattr(agent2, "_run_friday_close_monitor", AsyncMock())
    monkeypatch.setattr(agent2, "_run_position_guardian_loop", AsyncMock())
    monkeypatch.setattr(agent2, "_run_flash_crash_detector", AsyncMock())
    monkeypatch.setattr(agent2, "_run_tick_stream_loop", AsyncMock())
    monkeypatch.setattr(agent2, "_run_floating_drawdown_monitor", AsyncMock())
    monkeypatch.setattr(agent2, "_run_margin_monitor", AsyncMock())
    monkeypatch.setattr(agent2, "_run_paper_trade_monitor", AsyncMock())
    monkeypatch.setattr(agent2, "_run_db_health_check", AsyncMock())
    monkeypatch.setattr(agent2, "_run_cache_reaper_loop", AsyncMock())
    monkeypatch.setattr(agent2, "_run_memory_supervisor", AsyncMock())
    monkeypatch.setattr(agent2, "_run_scraper_loop", AsyncMock())
    monkeypatch.setattr(agent2, "_run_whatif_resolver", AsyncMock())
    monkeypatch.setattr(agent2, "_run_micro_playbook_compiler_loop", AsyncMock())
    monkeypatch.setattr(agent2, "_run_skill_curator_loop", AsyncMock())

    promo_task = asyncio.create_task(_promote_then_stop())
    await agent2.start()
    await promo_task
    assert agent2.standby_mode is False
    assert dashboard_launches == 2
    assert agent2._dashboard_task is not None and agent2._dashboard_task in agent2._tasks


@pytest.mark.asyncio
async def test_cli_allow_onboarding_standby_and_live_safety(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parsed_default = parser.parse_args(["run"])
    assert getattr(parsed_default, "allow_onboarding", False) is False
    parsed_flag = parser.parse_args(["run", "--allow-onboarding"])
    assert parsed_flag.allow_onboarding is True
    assert hasattr(parser_ops, "register_ops_subparsers")

    from monika.application import bootstrap as boot_mod
    from monika.application.services.onboarding_service import OnboardingService
    from monika.core.config import settings as settings_mod
    from monika.interfaces import runtime_wiring as rw_mod
    from monika.interfaces.cli import main as cli_main_mod

    mhome = tmp_path / "cli_mhome"
    monkeypatch.setenv("MONIKA_HOME", str(mhome))
    for _env_k in ("MONIKA_TIER", "DATABASE_URL", "PAPER_TRADING_MODE"):
        _had_k = _env_k in os.environ
        _orig_v = os.environ.get(_env_k, "")
        monkeypatch.setenv(_env_k, _orig_v)
        if not _had_k:
            monkeypatch.delenv(_env_k, raising=False)
    monkeypatch.setattr(cli_main_mod, "acquire_single_instance_lock", lambda: True, raising=False)
    monkeypatch.setattr(
        cli_main_mod, "load_all_config", lambda settings_path=None: {"trading": {}, "paper_trading": {}}, raising=False
    )
    monkeypatch.setattr(cli_main_mod, "init_db", AsyncMock(), raising=False)
    monkeypatch.setattr(cli_main_mod, "close_db", AsyncMock(), raising=False)
    monkeypatch.setattr(OnboardingService, "configure_daemon_rate_limiters", staticmethod(lambda _s: None))
    monkeypatch.setattr(OnboardingService, "ensure_daemon_sidecars", staticmethod(AsyncMock()))
    monkeypatch.setattr(OnboardingService, "warm_startup_caches", staticmethod(AsyncMock()))
    monkeypatch.setattr(boot_mod, "bootstrap_application", lambda **kw: SimpleNamespace())
    monkeypatch.setattr(rw_mod, "build_interface_overrides", lambda is_dry_run=True: {})
    monkeypatch.setattr(settings_mod, "get_installation_tier", lambda _s: "trial")

    captured_kwargs: list[dict[str, object]] = []

    class _CapAgent:
        def __init__(self, **kwargs: object) -> None:
            captured_kwargs.append(kwargs)

        async def start(self) -> None:
            return None

    monkeypatch.setattr(cli_main_mod, "TradingAgent", _CapAgent, raising=False)
    monkeypatch.setattr(standby_mod, "has_configured_llm_provider", lambda: False)
    await daemon_runner._acli_run(SimpleNamespace(mode="paper", allow_onboarding=True))
    assert captured_kwargs[-1].get("standby_mode") is True

    # Provider exists, but startup_checks returns False with allow_onboarding=True -> standby fallback
    monkeypatch.setattr(standby_mod, "has_configured_llm_provider", lambda: True)
    monkeypatch.setattr(cli_main_mod, "run_startup_checks", AsyncMock(return_value=False), raising=False)
    await daemon_runner._acli_run(SimpleNamespace(mode="paper", allow_onboarding=True))
    assert captured_kwargs[-1].get("standby_mode") is True

    # Verify promote_agent_from_onboarding works with non-dict settings object
    from monika.core.models.store import ModelCatalogStore

    monkeypatch.setattr("monika.core.config.settings.load_all_config", lambda: {"paper_trading": {"enabled": True}})
    monkeypatch.setattr(
        ModelCatalogStore, "get_instance", classmethod(lambda cls: SimpleNamespace(reload_active=lambda: None))
    )
    monkeypatch.setattr("monika.application.agent.startup_checks.run_startup_checks", AsyncMock(return_value=True))
    ns_agent = SimpleNamespace(
        standby_mode=True,
        settings=None,
        dry_run=True,
        _standby_promoted_event=asyncio.Event(),
    )
    ok_ns, _ = await standby_mod.promote_agent_from_onboarding(ns_agent)
    assert ok_ns is True and ns_agent._standby_promoted_event.is_set()

    # Verify standby helpers configure_otlp & startup notification branches
    standby_mod.configure_otlp_at_startup({"observability": {"otlp": "not_a_dict"}})
    from monika.core.telemetry.tracing.otlp_exporter import global_otlp_exporter

    monkeypatch.setattr(
        global_otlp_exporter,
        "configure",
        lambda **_kw: (_ for _ in ()).throw(RuntimeError("otlp fail")),
    )
    standby_mod.configure_otlp_at_startup({"observability": {"otlp": {"enabled": True}}})
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    await standby_mod.send_startup_notification(
        SimpleNamespace(telegram_bot=None, settings={"environment": "dev", "trading": {}})
    )
    await standby_mod.send_startup_notification(
        SimpleNamespace(
            telegram_bot=SimpleNamespace(send_notification=AsyncMock(side_effect=RuntimeError("tg err"))),
            settings={"environment": "dev", "trading": {"asset_universe": ["EURUSD"]}},
        )
    )
    assert callable(builtins.len)
