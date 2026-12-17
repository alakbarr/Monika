"""Phase 4B-1 unit tests for subcommands/** (100% stmt+branch across all 10 files)."""

from __future__ import annotations

import argparse
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console

import monika.interfaces.cli.subcommands as sub_pkg
import monika.interfaces.cli.subcommands.daemon as sub_daemon
import monika.interfaces.cli.subcommands.desks as sub_desks
import monika.interfaces.cli.subcommands.mcp as sub_mcp
import monika.interfaces.cli.subcommands.runcard as sub_runcard
import monika.interfaces.cli.subcommands.simulation as sub_sim
import monika.interfaces.cli.subcommands.strategy as sub_strat
import monika.interfaces.cli.subcommands.trading as sub_trading
import monika.interfaces.cli.subcommands.upgrade as sub_upgrade


async def test_subcommands_registry_daemon_trading_mcp_runcard_sim(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rec_console = Console(width=120, record=True)

    # subcommands/__init__.py __getattr__ and _LazySubcommand fallback
    assert sub_pkg.__getattr__("DaemonSubcommand") is sub_daemon.DaemonSubcommand
    with pytest.raises(AttributeError):
        sub_pkg.__getattr__("NoSuchSubcommand")

    lazy = sub_pkg._LazySubcommand(
        "daemon",
        "desc",
        "monika.interfaces.cli.subcommands.daemon",
        "DaemonSubcommand",
        parser_builder=None,
    )
    root_parser = argparse.ArgumentParser()
    sp = root_parser.add_subparsers(dest="cmd")
    lazy.register_subparser(sp)
    lazy.register_subparser(argparse.ArgumentParser().add_subparsers(dest="cmd"))  # cached _instance branch
    # _register_mcp_subparser when "mcp" already in choices
    sub_pkg._register_mcp_subparser(sp)
    sub_pkg._register_mcp_subparser(sp)

    # DaemonSubcommand
    d = sub_daemon.DaemonSubcommand()
    p2 = argparse.ArgumentParser().add_subparsers(dest="cmd")
    d.register_subparser(p2)

    async def ret0(a: object) -> int:
        return 0

    import monika.interfaces.cli.commands.daemon_ctrl as dc_mod

    for fn_name in ("_cmd_status", "_cmd_pause", "_cmd_resume", "_cmd_kill", "_cmd_stop"):
        monkeypatch.setattr(dc_mod, fn_name, ret0)
    monkeypatch.setattr(sub_daemon, "get_console", lambda: rec_console)

    assert await lazy.execute(SimpleNamespace(daemon_action="status")) == 0
    for act in ("status", "pause", "resume", "kill", "stop"):
        assert await d.execute(SimpleNamespace(daemon_action=act)) == 0
    assert await d.execute(SimpleNamespace(daemon_action="unknown")) == 1

    # TradingSubcommand
    t = sub_trading.TradingSubcommand()
    t.register_subparser(argparse.ArgumentParser().add_subparsers(dest="cmd"))
    monkeypatch.setattr(dc_mod, "_cmd_positions", ret0)
    monkeypatch.setattr(dc_mod, "_cmd_unsuspend", ret0)
    assert await t.execute(SimpleNamespace(trading_action="positions")) == 0
    assert await t.execute(SimpleNamespace(trading_action="unsuspend")) == 0
    assert await t.execute(SimpleNamespace(trading_action="other")) == 2

    # McpSubcommand
    m = sub_mcp.McpSubcommand()
    mp = argparse.ArgumentParser().add_subparsers(dest="cmd")
    m.register_subparser(mp)
    m.register_subparser(mp)  # hits existing choice branch

    import logging
    from monika.application.services.onboarding_service import OnboardingService
    from monika.core.config import settings as settings_mod

    sh = logging.StreamHandler()
    fh = logging.FileHandler(tmp_path / "mcp.log")
    root_log = logging.getLogger()
    saved_streams = [
        (h, h.stream)
        for h in root_log.handlers
        if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
    ]
    root_log.addHandler(sh)
    root_log.addHandler(fh)
    try:

        async def noop_mcp(cfg: object) -> None:
            return None

        monkeypatch.setattr(settings_mod, "load_settings", lambda p=None: {})
        monkeypatch.setattr(OnboardingService, "run_mcp_stdio", staticmethod(noop_mcp))
        assert await m.execute(SimpleNamespace(config=None)) == 0
    finally:
        for h, orig_stream in saved_streams:
            h.setStream(orig_stream)
        root_log.removeHandler(sh)
        root_log.removeHandler(fh)
        fh.close()

    # RunCardSubcommand
    rc = sub_runcard.RunCardSubcommand()
    rc.register_subparser(argparse.ArgumentParser().add_subparsers(dest="cmd"))
    monkeypatch.setattr(sub_runcard, "get_console", lambda: rec_console)

    from monika.core.telemetry.run_card import RunCardGenerator

    monkeypatch.setattr(settings_mod, "load_settings", lambda p=None: (_ for _ in ()).throw(RuntimeError("bad cfg")))
    assert await rc.execute(SimpleNamespace(runcard_action="generate")) == 1

    monkeypatch.setattr(settings_mod, "load_settings", lambda p=None: {"paper_trading": {"enabled": True}})
    monkeypatch.setattr(
        RunCardGenerator,
        "generate",
        staticmethod(
            lambda settings=None, output_path="": {
                "run_id": "r1",
                "git_info": {"commit_hash": "abcdef12"},
                "signature": "0123456789abcdef0123",
            }
        ),
    )
    assert await rc.execute(SimpleNamespace(runcard_action="generate", output=str(tmp_path / "rc.json"))) == 0

    assert await rc.execute(SimpleNamespace(runcard_action="verify", input=str(tmp_path / "missing.json"))) == 1
    rc_file = tmp_path / "rc.json"
    rc_file.write_text("{}", encoding="utf-8")

    monkeypatch.setattr(RunCardGenerator, "load", staticmethod(lambda p: (_ for _ in ()).throw(ValueError("bad"))))
    assert await rc.execute(SimpleNamespace(runcard_action="verify", input=str(rc_file))) == 1

    monkeypatch.setattr(
        RunCardGenerator,
        "load",
        staticmethod(lambda p: {"run_id": "r1", "timestamp": "t", "config_fingerprint": {"trading_mode": "paper"}}),
    )
    monkeypatch.setattr(RunCardGenerator, "verify", staticmethod(lambda c: (True, "valid")))
    assert await rc.execute(SimpleNamespace(runcard_action="verify", input=str(rc_file))) == 0

    monkeypatch.setattr(RunCardGenerator, "verify", staticmethod(lambda c: (False, "tampered")))
    assert await rc.execute(SimpleNamespace(runcard_action="verify", input=str(rc_file))) == 1
    assert await rc.execute(SimpleNamespace(runcard_action="bogus")) == 2

    # SimulationSubcommand
    sim = sub_sim.SimulationSubcommand()
    sim.register_subparser(argparse.ArgumentParser().add_subparsers(dest="cmd"))
    monkeypatch.setattr(sub_sim, "get_console", lambda: rec_console)

    import monika.interfaces.cli.commands.analysis_ctrl as ac_mod

    monkeypatch.setattr(ac_mod, "_cmd_backtest", ret0)
    assert await sim.execute(SimpleNamespace(sim_action="backtest")) == 0
    assert await sim.execute(SimpleNamespace(sim_action="scenario", workers=0)) == 2

    import monika.application.backtest.batch_scenario_runner as bsr_mod

    monkeypatch.setattr(
        bsr_mod,
        "BatchScenarioRunner",
        lambda max_workers=4: SimpleNamespace(run_scenarios=lambda sc, output_file_name="": [{"ok": 1}]),
    )
    assert await sim.execute(SimpleNamespace(sim_action="scenario", workers=1, output="out.jsonl")) == 0
    assert await sim.execute(SimpleNamespace(sim_action="other")) == 2


async def test_desks_and_strategy_subcommands(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    wide_console = Console(width=120, record=True)
    compact_console = Console(width=70, record=True)

    d = sub_desks.DesksSubcommand()
    d.register_subparser(argparse.ArgumentParser().add_subparsers(dest="cmd"))

    from monika.application.graph.team_compiler import TeamCompiler

    monkeypatch.setattr(sub_desks, "get_console", lambda: wide_console)
    monkeypatch.setattr(TeamCompiler, "list_available_desks", staticmethod(lambda: []))
    assert await d.execute(SimpleNamespace(desk_action="list")) == 0

    fake_cfg = SimpleNamespace(
        desk_id="crypto_desk",
        desk_name="Crypto Desk",
        description="Desc",
        target_universe=["BTCUSD"],
        consensus_protocol="majority",
        min_confidence_threshold=0.65,
        roles=[SimpleNamespace(role_id="r1", name="Lead", required_tools=["news"])],
    )
    monkeypatch.setattr(TeamCompiler, "list_available_desks", staticmethod(lambda: ["crypto_desk", "missing_desk"]))
    monkeypatch.setattr(
        TeamCompiler, "load_desk_config", staticmethod(lambda did: fake_cfg if did == "crypto_desk" else None)
    )
    assert await d.execute(SimpleNamespace(desk_action="list")) == 0

    monkeypatch.setattr(sub_desks, "get_console", lambda: compact_console)
    assert await d.execute(SimpleNamespace(desk_action="list")) == 0

    assert await d.execute(SimpleNamespace(desk_action="inspect", desk_id="missing")) == 1
    assert await d.execute(SimpleNamespace(desk_action="inspect", desk_id="crypto_desk")) == 0
    assert await d.execute(SimpleNamespace(desk_action="bogus")) == 1

    # StrategySubcommand
    st = sub_strat.StrategySubcommand()
    st.register_subparser(argparse.ArgumentParser().add_subparsers(dest="cmd"))
    monkeypatch.setattr(sub_strat, "get_console", lambda: wide_console)

    from monika.core.config import settings as settings_mod
    from monika.core.config.atomic_writer import AtomicConfigWriter
    from monika.core.config.config_manager import ConfigManager
    from monika.core.config.schemas import TradingAgentConfig
    from monika.core.config.strategy_profiles import StrategyProfileService

    cfg_file = tmp_path / "settings.yaml"
    cfg_file.write_text(
        "paper_trading:\n  enabled: true\ntrading:\n  edge_strategy:\n    strategies:\n      s1:\n        enabled: true\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(
        settings_mod,
        "load_settings",
        lambda p=None: {
            "trading": {
                "strategy_profile": "profile_a_conservative",
                "decision_mode": "hybrid",
                "paper_trading": {"enabled": True},
                "risk": {"risk_percent_per_trade": 1.0},
                "edge_strategy": {"strategies": {"s1": {"enabled": True, "tf": "H1"}, "bad_entry": "skip"}},
            }
        },
    )
    monkeypatch.setattr(
        StrategyProfileService,
        "list_profiles",
        staticmethod(
            lambda: [
                SimpleNamespace(
                    profile_id="profile_a_conservative",
                    decision_mode="hybrid",
                    expected_trades_per_year="100",
                    expected_win_rate_pct="55%",
                    expected_cagr_pct="20%",
                    expected_max_dd_pct="5%",
                ),
                SimpleNamespace(
                    profile_id="ai_only",
                    decision_mode="ai_only",
                    expected_trades_per_year="50",
                    expected_win_rate_pct="50%",
                    expected_cagr_pct="15%",
                    expected_max_dd_pct="8%",
                ),
            ]
        ),
    )
    assert await st.execute(SimpleNamespace(strategy_action="list")) == 0

    # list without strategies
    monkeypatch.setattr(settings_mod, "load_settings", lambda p=None: {"trading": {}})
    assert await st.execute(SimpleNamespace(strategy_action="list")) == 0

    # profile action
    assert await st.execute(SimpleNamespace(strategy_action="profile", profile_id="a", max_risk_usd="not_num")) == 2
    assert await st.execute(SimpleNamespace(strategy_action="profile", profile_id="a", max_risk_usd="5.0")) == 2

    monkeypatch.setattr(
        StrategyProfileService,
        "get_profile",
        staticmethod(lambda pid: SimpleNamespace(profile_id=pid, decision_mode="hybrid")),
    )
    monkeypatch.setattr(StrategyProfileService, "apply_profile", staticmethod(lambda pid, **kw: str(cfg_file)))
    assert (
        await st.execute(
            SimpleNamespace(strategy_action="profile", profile_id="a", max_risk_usd="null", config=str(cfg_file))
        )
        == 0
    )
    assert (
        await st.execute(
            SimpleNamespace(strategy_action="profile", profile_id="a", max_risk_usd="50", decision_mode="ai_only")
        )
        == 0
    )

    monkeypatch.setattr(
        StrategyProfileService,
        "apply_profile",
        staticmethod(lambda pid, **kw: (_ for _ in ()).throw(ValueError("bad"))),
    )
    assert await st.execute(SimpleNamespace(strategy_action="profile", profile_id="bad")) == 1

    # enable / disable
    assert await st.execute(SimpleNamespace(strategy_action="enable", strategy_id="")) == 2
    monkeypatch.setattr(settings_mod, "resolve_config_path", lambda: str(cfg_file))
    monkeypatch.setattr(TradingAgentConfig, "model_validate", classmethod(lambda cls, m: m))
    monkeypatch.setattr(AtomicConfigWriter, "update_in_place", staticmethod(lambda p, d: str(p)))
    monkeypatch.setattr(
        ConfigManager, "get_instance", classmethod(lambda cls: SimpleNamespace(check_for_updates=lambda: None))
    )
    assert await st.execute(SimpleNamespace(strategy_action="enable", strategy_id="s1", config=str(cfg_file))) == 0
    assert await st.execute(SimpleNamespace(strategy_action="disable", strategy_id="s1")) == 0

    empty_cfg = tmp_path / "empty.yaml"
    empty_cfg.write_text("", encoding="utf-8")
    assert await st.execute(SimpleNamespace(strategy_action="enable", strategy_id="s1", config=str(empty_cfg))) == 0

    monkeypatch.setattr(
        AtomicConfigWriter, "update_in_place", staticmethod(lambda p, d: (_ for _ in ()).throw(OSError("io")))
    )
    assert (
        await st.execute(
            SimpleNamespace(strategy_action="enable", strategy_id="s1", config=str(tmp_path / "nonexistent.yaml"))
        )
        == 1
    )
    assert await st.execute(SimpleNamespace(strategy_action="bogus")) == 2


async def test_upgrade_subcommand_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rec_console = Console(width=120, record=True)
    monkeypatch.setattr(sub_upgrade, "get_console", lambda: rec_console)

    up = sub_upgrade.UpgradeSubcommand()
    up.register_subparser(argparse.ArgumentParser().add_subparsers(dest="cmd"))

    import monika.interfaces.cli.context as ctx_mod
    import monika.interfaces.cli.doctor as doc_mod
    import monika.interfaces.cli.wizard.runner as sw_mod
    from monika.core.config import settings as settings_mod

    # daemon active -> 1
    monkeypatch.setattr(ctx_mod, "is_daemon_running", lambda: True)
    assert await up.execute(SimpleNamespace(yes=True)) == 1

    monkeypatch.setattr(ctx_mod, "is_daemon_running", lambda: False)
    monkeypatch.setattr(sub_upgrade, "load_settings", lambda: {})

    # already full & user accepts re-run, then declines Proceed -> 0
    monkeypatch.setattr(sub_upgrade, "get_installation_tier", lambda s: "full")
    seq_full = iter([True, False])
    monkeypatch.setattr(sub_upgrade.Confirm, "ask", lambda *a, **kw: next(seq_full))
    assert await up.execute(SimpleNamespace(yes=False)) == 0

    # already full & user declines re-run -> 0
    monkeypatch.setattr(sub_upgrade.Confirm, "ask", lambda *a, **kw: False)
    assert await up.execute(SimpleNamespace(yes=False)) == 0

    # trial tier & user cancels upgrade -> 0
    monkeypatch.setattr(sub_upgrade, "get_installation_tier", lambda s: "trial")
    assert await up.execute(SimpleNamespace(yes=False)) == 0

    # trial tier: pg_ok=True, decline docker/migration/9router, node_modules exists and declined
    repo_root = tmp_path / "trading-agent"
    (repo_root / "frontend").mkdir(parents=True)
    (repo_root / "scripts").mkdir(parents=True)
    (repo_root / "scripts" / "download_timesfm_weights.py").write_text("", encoding="utf-8")
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: repo_root)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(sub_upgrade.EnvFileManager, "get_active_env_path", staticmethod(lambda: str(tmp_path / ".env")))
    monkeypatch.setattr(sub_upgrade.EnvFileManager, "update_env_values", staticmethod(lambda *a, **kw: None))
    monkeypatch.setattr(settings_mod, "resolve_config_path", lambda: str(tmp_path / "settings.yaml"))
    monkeypatch.setattr(sub_upgrade.AtomicConfigWriter, "update_in_place", staticmethod(lambda *a, **kw: None))

    class FakeDoc:
        def __init__(self, **kw: object) -> None:
            return None

        async def run_diagnostics(self) -> None:
            return None

        def render_report(self) -> int:
            return 0

    monkeypatch.setattr(doc_mod, "CliSystemDoctor", FakeDoc)
    monkeypatch.setattr(sw_mod, "SetupWizard", lambda: SimpleNamespace(_test_db_connection=lambda u: True))
    monkeypatch.setattr(sub_upgrade.Confirm, "ask", lambda *a, **kw: True)
    monkeypatch.setattr(sub_upgrade.Prompt, "ask", lambda *a, **kw: "postgresql+asyncpg://u:p@localhost:5432/db")
    monkeypatch.setattr(
        sub_upgrade.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="", stderr="")
    )
    monkeypatch.setattr(sub_upgrade.shutil, "which", lambda name: None)
    assert await up.execute(SimpleNamespace(yes=False, skip_npm=True, skip_weights=True)) == 0

    # pg_ok=False, decline docker AND decline migration, 9router yes->False, node_modules exists & declined
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(sw_mod, "SetupWizard", lambda: SimpleNamespace(_test_db_connection=lambda u: False))
    (repo_root / "frontend" / "node_modules").mkdir()
    monkeypatch.setattr(sub_upgrade.shutil, "which", lambda name: f"/bin/{name}")
    seq_decline = iter([True, False, False, False, False, False])
    monkeypatch.setattr(sub_upgrade.Confirm, "ask", lambda *a, **kw: next(seq_decline, False))
    assert await up.execute(SimpleNamespace(yes=False, skip_npm=False, skip_weights=True)) == 0

    # docker fails, alembic fails with non-zero
    monkeypatch.delenv("DATABASE_URL", raising=False)
    (repo_root / "frontend" / "node_modules").rmdir()
    monkeypatch.setattr(sub_upgrade.Confirm, "ask", lambda *a, **kw: True)
    monkeypatch.setattr(
        sub_upgrade.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr="err")
    )
    monkeypatch.setattr(sub_upgrade.shutil, "which", lambda name: None)
    assert await up.execute(SimpleNamespace(yes=True, skip_npm=True, skip_weights=True)) == 0

    # repo_root basename != trading-agent (line 338->340)
    plain_root = tmp_path / "plain_repo"
    (plain_root / "frontend").mkdir(parents=True)
    (plain_root / "scripts").mkdir(parents=True)
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: plain_root)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@localhost:5432/db")
    assert await up.execute(SimpleNamespace(yes=True, skip_npm=True, skip_weights=True)) == 0

    # Restore repo_root to trading-agent for remaining tests
    monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: repo_root)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(sw_mod, "SetupWizard", lambda: SimpleNamespace(_test_db_connection=lambda u: False))

    async def noop_sleep(s: float) -> None:
        return None

    monkeypatch.setattr(sub_upgrade.asyncio, "sleep", noop_sleep)

    # 1) docker ok, alembic ok, npm ok, 9router yes, weights skip
    monkeypatch.setattr(
        sub_upgrade.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="", stderr="")
    )
    monkeypatch.setattr(sub_upgrade.shutil, "which", lambda name: f"/bin/{name}")

    class FakeAsyncProc:
        def __init__(self, rc: int = 0) -> None:
            self.returncode = rc

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b"warn"

    async def fake_exec(*a: object, **kw: object) -> FakeAsyncProc:
        return FakeAsyncProc(0)

    monkeypatch.setattr(sub_upgrade.asyncio, "create_subprocess_exec", fake_exec)
    monkeypatch.setattr(sub_upgrade.EnvFileManager, "get_active_env_path", staticmethod(lambda: str(tmp_path / ".env")))
    monkeypatch.setattr(sub_upgrade.EnvFileManager, "update_env_values", staticmethod(lambda *a, **kw: None))
    monkeypatch.setattr(settings_mod, "resolve_config_path", lambda: str(tmp_path / "settings.yaml"))
    monkeypatch.setattr(sub_upgrade.AtomicConfigWriter, "update_in_place", staticmethod(lambda *a, **kw: None))

    class FakeDoc:
        def __init__(self, **kw: object) -> None:
            return None

        async def run_diagnostics(self) -> None:
            return None

        def render_report(self) -> int:
            return 0

    monkeypatch.setattr(doc_mod, "CliSystemDoctor", FakeDoc)
    assert await up.execute(SimpleNamespace(yes=True, skip_npm=False, skip_weights=True)) == 0

    # 2) docker non-zero, alembic non-zero, npm non-zero, 9router absent, weights yes & ok, AtomicConfigWriter fails
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(sub_upgrade.Confirm, "ask", lambda *a, **kw: True)
    monkeypatch.setattr(sub_upgrade.Prompt, "ask", lambda *a, **kw: "postgresql+asyncpg://u:p@localhost:5432/db")
    monkeypatch.setattr(
        sub_upgrade.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=1, stdout="", stderr="err")
    )
    monkeypatch.setattr(sub_upgrade.shutil, "which", lambda name: "/bin/npm" if name == "npm" else None)

    async def fake_exec_fail(*a: object, **kw: object) -> FakeAsyncProc:
        return FakeAsyncProc(1)

    monkeypatch.setattr(sub_upgrade.asyncio, "create_subprocess_exec", fake_exec_fail)
    monkeypatch.setattr(
        sub_upgrade.AtomicConfigWriter,
        "update_in_place",
        staticmethod(lambda *a, **kw: (_ for _ in ()).throw(OSError("w"))),
    )
    assert await up.execute(SimpleNamespace(yes=False, skip_npm=False, skip_weights=False)) == 0

    # 3) already postgresql DATABASE_URL, skip_npm=True, docker/alembic/npm/weights exceptions
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://user:pw@dbhost:5432/monika")
    (repo_root / "scripts" / "download_timesfm_weights.py").unlink()
    assert await up.execute(SimpleNamespace(yes=True, skip_npm=True, skip_weights=False)) == 0

    # 4) docker/alembic/weights raising exceptions, npm node_modules already exists (declined), missing npm
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(sub_upgrade.subprocess, "run", lambda *a, **kw: (_ for _ in ()).throw(OSError("sub fail")))
    monkeypatch.setattr(sub_upgrade.shutil, "which", lambda name: None)
    (repo_root / "scripts" / "download_timesfm_weights.py").write_text("", encoding="utf-8")
    assert await up.execute(SimpleNamespace(yes=False, skip_npm=False, skip_weights=False)) == 0

    # 5) node_modules exists and user declines npm update, create_subprocess_exec raises
    (repo_root / "frontend" / "node_modules").mkdir()
    monkeypatch.setattr(sub_upgrade.shutil, "which", lambda name: "/bin/npm" if name == "npm" else None)
    confirm_seq = iter([True, True, False, True, False, False])
    monkeypatch.setattr(sub_upgrade.Confirm, "ask", lambda *a, **kw: next(confirm_seq, False))
    assert await up.execute(SimpleNamespace(yes=False, skip_npm=False, skip_weights=False)) == 0

    # 6) npm create_subprocess_exec raises + weights subprocess succeeds
    monkeypatch.setattr(sub_upgrade.Confirm, "ask", lambda *a, **kw: True)
    monkeypatch.setattr(
        sub_upgrade.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout="", stderr="")
    )

    async def raise_exec(*a: object, **kw: object) -> FakeAsyncProc:
        raise OSError("npm spawn fail")

    monkeypatch.setattr(sub_upgrade.asyncio, "create_subprocess_exec", raise_exec)
    monkeypatch.setattr(sub_upgrade.os, "path", os.path)
    real_open = open
    monkeypatch.setattr(
        "builtins.open",
        lambda *a, **kw: (_ for _ in ()).throw(OSError("ro")) if ".monika_tier" in str(a[0]) else real_open(*a, **kw),
    )
    assert await up.execute(SimpleNamespace(yes=False, skip_npm=False, skip_weights=False)) == 0
