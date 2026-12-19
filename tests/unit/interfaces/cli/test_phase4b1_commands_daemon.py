"""Phase 4B-1 unit tests for daemon_ctrl, daemon_positions, daemon_runner (100% stmt+branch)."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console

import monika.interfaces.cli.commands.daemon_ctrl as daemon_ctrl_mod
import monika.interfaces.cli.commands.daemon_positions as daemon_pos_mod
import monika.interfaces.cli.commands.daemon_runner as daemon_run_mod
from monika.interfaces.cli.context import cli_main


async def test_daemon_ctrl_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rec_console = Console(width=120, record=True)
    monkeypatch.setattr(cli_main, "get_console", lambda: rec_console, raising=False)
    monkeypatch.setattr(cli_main, "silence_cli_console_logs", lambda: None, raising=False)
    monkeypatch.setattr(cli_main, "load_settings", lambda p=None: {"dashboard": {"port": 8000}}, raising=False)

    async def noop_init() -> None:
        return None

    class FakeSessCtx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *a: object) -> None:
            return None

    monkeypatch.setattr(cli_main, "init_db", noop_init, raising=False)
    monkeypatch.setattr(cli_main, "get_session", lambda: FakeSessCtx(), raising=False)

    from monika.application.services.trading_service import TradingService

    async def noop_pause(sess: object, **kw: object) -> None:
        return None

    async def noop_resume(sess: object, **kw: object) -> None:
        return None

    async def noop_kill(sess: object, **kw: object) -> None:
        return None

    monkeypatch.setattr(TradingService, "pause_trading", staticmethod(noop_pause))
    monkeypatch.setattr(TradingService, "resume_trading", staticmethod(noop_resume))
    monkeypatch.setattr(TradingService, "emergency_kill", staticmethod(noop_kill))

    with pytest.raises(AttributeError):
        daemon_ctrl_mod.__getattr__("NO_SUCH_DAEMON_ATTR")
    assert daemon_ctrl_mod.__getattr__("cli_main") is cli_main

    class FakeResp:
        def __init__(self, status: int) -> None:
            self.status = status

        async def __aenter__(self) -> FakeResp:
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

    class FakeHttpSess:
        def __init__(self, status: int = 200, fail: bool = False) -> None:
            self.status = status
            self.fail = fail

        async def __aenter__(self) -> FakeHttpSess:
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

        def post(self, url: str, **kw: object) -> FakeResp:
            if self.fail:
                raise RuntimeError("http offline")
            return FakeResp(self.status)

    # _cmd_pause: 200, 302, 500, exception
    for status, fail in [(200, False), (302, False), (500, False), (200, True)]:
        monkeypatch.setattr(daemon_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(status, fail))
        assert await daemon_ctrl_mod._cmd_pause(SimpleNamespace(config=None)) == 0

    # _cmd_resume: non-tty without yes, tty abort, tty RESUME with active kill_switch.flag, clear_kill_switch + API 200/500/err
    monkeypatch.setattr(daemon_ctrl_mod.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert await daemon_ctrl_mod._cmd_resume(SimpleNamespace(yes=False)) == 1

    monkeypatch.setattr(daemon_ctrl_mod.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda p: "NO")
    assert await daemon_ctrl_mod._cmd_resume(SimpleNamespace(yes=False)) == 1

    from monika.core import paths as core_paths

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "kill_switch.flag").write_text("ACTIVATED", encoding="utf-8")
    monkeypatch.setattr(core_paths, "get_data_dir", lambda: data_dir)
    monkeypatch.setattr("builtins.input", lambda p: "RESUME")
    assert await daemon_ctrl_mod._cmd_resume(SimpleNamespace(yes=False, clear_kill_switch=False)) == 1

    for status, fail in [(200, False), (302, False), (500, False), (200, True)]:
        monkeypatch.setattr(daemon_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(status, fail))
        assert await daemon_ctrl_mod._cmd_resume(SimpleNamespace(yes=True, clear_kill_switch=True)) == 0

    # _cmd_unsuspend: missing args, --all (cleared vs empty), --symbol (ok vs not found)
    assert await daemon_ctrl_mod._cmd_unsuspend(SimpleNamespace(all=False, symbol=None)) == 2

    from monika.application.analytics import paper_tracker as pt_mod

    class FakeTracker:
        cleared_list = ["EURUSD"]
        sym_ok = True

        async def unsuspend_all(self, sess: object) -> list[str]:
            return self.cleared_list

        async def unsuspend_symbol(self, sess: object, sym: str) -> bool:
            return self.sym_ok

    monkeypatch.setattr(pt_mod, "PaperTracker", FakeTracker)
    monkeypatch.setattr(daemon_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(200, False))
    assert await daemon_ctrl_mod._cmd_unsuspend(SimpleNamespace(all=True)) == 0
    FakeTracker.cleared_list = []
    monkeypatch.setattr(daemon_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(500, False))
    assert await daemon_ctrl_mod._cmd_unsuspend(SimpleNamespace(all=True)) == 0
    monkeypatch.setattr(daemon_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(200, True))
    assert await daemon_ctrl_mod._cmd_unsuspend(SimpleNamespace(all=False, symbol="EURUSD")) == 0
    FakeTracker.sym_ok = False
    assert await daemon_ctrl_mod._cmd_unsuspend(SimpleNamespace(all=False, symbol="GBPUSD")) == 0

    # _cmd_kill: non-tty, tty abort, tty KILL, disk+db+api fail
    monkeypatch.setattr(daemon_ctrl_mod.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    assert await daemon_ctrl_mod._cmd_kill(SimpleNamespace(yes=False)) == 1

    monkeypatch.setattr(daemon_ctrl_mod.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda p: "NO")
    assert await daemon_ctrl_mod._cmd_kill(SimpleNamespace(yes=False)) == 1

    import monika.interfaces.cli.context as ctx_mod

    monkeypatch.setattr(ctx_mod, "latch_disk_kill_switch", lambda reason: True)
    monkeypatch.setattr("builtins.input", lambda p: "KILL")
    monkeypatch.setattr(daemon_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(200, False))
    assert await daemon_ctrl_mod._cmd_kill(SimpleNamespace(yes=False)) == 0

    monkeypatch.setattr(daemon_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(500, False))
    assert await daemon_ctrl_mod._cmd_kill(SimpleNamespace(yes=True)) == 0

    monkeypatch.setattr(daemon_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(200, True))
    assert await daemon_ctrl_mod._cmd_kill(SimpleNamespace(yes=True)) == 0

    monkeypatch.setattr(ctx_mod, "latch_disk_kill_switch", lambda reason: False)
    monkeypatch.setattr(
        cli_main, "load_settings", lambda p=None: (_ for _ in ()).throw(RuntimeError("cfg")), raising=False
    )
    monkeypatch.setattr(cli_main, "init_db", lambda: (_ for _ in ()).throw(RuntimeError("db down")), raising=False)
    assert await daemon_ctrl_mod._cmd_kill(SimpleNamespace(yes=True)) == 1

    # _cmd_stop: no pid, graceful terminate, timeout -> kill, force, pid missing, NoSuchProcess, failure
    monkeypatch.setattr(cli_main, "get_daemon_pid", lambda: None, raising=False)
    assert await daemon_ctrl_mod._cmd_stop(SimpleNamespace(force=False)) == 0

    pid_file = tmp_path / "daemon.pid"
    pid_file.write_text("999", encoding="utf-8")
    monkeypatch.setattr(cli_main, "get_daemon_pid", lambda: 999, raising=False)
    monkeypatch.setattr(cli_main, "get_pid_file_path", lambda: str(pid_file), raising=False)

    import psutil
    from monika.application.agent import task_registry as tr_mod

    monkeypatch.setattr(tr_mod, "mark_clean_shutdown", lambda: None)
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)

    class FakeProc:
        def __init__(self, fail_term: bool = False, fail_kill: bool = False) -> None:
            self.fail_term = fail_term
            self.fail_kill = fail_kill

        def terminate(self) -> None:
            return None

        def kill(self) -> None:
            return None

        def wait(self, timeout: float = 5.0) -> int:
            if timeout == 5.0 and self.fail_term:
                raise psutil.TimeoutExpired(5.0)
            if timeout == 3.0 and self.fail_kill:
                raise RuntimeError("stuck")
            return 0

    monkeypatch.setattr(daemon_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(200, False))
    monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc())
    assert await daemon_ctrl_mod._cmd_stop(SimpleNamespace(force=False)) == 0

    pid_file.write_text("999", encoding="utf-8")
    monkeypatch.setattr(tr_mod, "mark_clean_shutdown", lambda: (_ for _ in ()).throw(RuntimeError("mark err")))
    monkeypatch.setattr(daemon_ctrl_mod.aiohttp, "ClientSession", lambda **kw: FakeHttpSess(200, True))
    monkeypatch.setattr(daemon_ctrl_mod.os, "remove", lambda p: (_ for _ in ()).throw(OSError("busy")))
    monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc(fail_term=True))
    assert await daemon_ctrl_mod._cmd_stop(SimpleNamespace(force=False)) == 0

    monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc(fail_term=True, fail_kill=True))
    assert await daemon_ctrl_mod._cmd_stop(SimpleNamespace(force=True)) == 1

    monkeypatch.setattr(psutil, "pid_exists", lambda pid: False)
    assert await daemon_ctrl_mod._cmd_stop(SimpleNamespace(force=True)) == 0

    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
    monkeypatch.setattr(psutil, "Process", lambda pid: (_ for _ in ()).throw(psutil.NoSuchProcess(999)))
    assert await daemon_ctrl_mod._cmd_stop(SimpleNamespace(force=True)) == 0

    monkeypatch.setattr(psutil, "Process", lambda pid: (_ for _ in ()).throw(RuntimeError("unexpected")))
    assert await daemon_ctrl_mod._cmd_stop(SimpleNamespace(force=True)) == 1


async def test_daemon_positions_and_runner_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    rec_console = Console(width=120, record=True)
    monkeypatch.setattr(cli_main, "get_console", lambda: rec_console, raising=False)
    monkeypatch.setattr(cli_main, "silence_cli_console_logs", lambda: None, raising=False)

    async def noop_init() -> None:
        return None

    class FakeSessCtx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *a: object) -> None:
            return None

    monkeypatch.setattr(cli_main, "init_db", noop_init, raising=False)
    monkeypatch.setattr(cli_main, "get_session", lambda: FakeSessCtx(), raising=False)

    from monika.application.services.cli_runtime_service import CliRuntimeService
    from monika.application.services.portfolio_service import PortfolioService

    # _cmd_status: live/halted/positive pnl/suspended symbols & paper/armed/no snapshot/bad json
    async def snap_full() -> dict[str, object]:
        return {
            "cfg_map": {
                "trading_mode": "live",
                "kill_switch": "true",
                "system_paused": "true",
                "budget_pause": "false",
                "auto_execute": "true",
                "suspended_symbols": json.dumps([{"symbol": "EURUSD"}]),
            },
            "open_real": [SimpleNamespace(id=1)],
            "open_paper": [SimpleNamespace(id=2)],
            "current_equity": 10500.0,
            "daily_pnl": -50.0,
        }

    async def snap_empty() -> dict[str, object]:
        return {
            "cfg_map": {"suspended_symbols": "{bad"},
            "open_real": [],
            "open_paper": [],
            "current_equity": None,
        }

    import json

    monkeypatch.setattr(CliRuntimeService, "get_daemon_status_snapshot", staticmethod(snap_full))
    assert await daemon_pos_mod._cmd_status(SimpleNamespace()) == 0
    monkeypatch.setattr(CliRuntimeService, "get_daemon_status_snapshot", staticmethod(snap_empty))
    assert await daemon_pos_mod._cmd_status(SimpleNamespace()) == 0

    # _cmd_positions
    pos_real = [
        SimpleNamespace(
            id=1, mt5_ticket=101, symbol="EURUSD", direction="BUY", volume=0.1, entry_price=1.1, sl=1.09, tp=1.12
        )
    ]
    pos_paper = [
        SimpleNamespace(id=2, symbol="XAUUSD", direction="SELL", volume=0.2, entry_price=2500.0, sl=None, tp=None)
    ]

    async def get_pos(sess: object, is_paper: bool = False) -> list[object]:
        return pos_paper if is_paper else pos_real

    monkeypatch.setattr(PortfolioService, "get_open_positions", staticmethod(get_pos))
    assert await daemon_pos_mod._cmd_positions(SimpleNamespace(paper=False)) == 0

    async def get_pos_empty(sess: object, is_paper: bool = False) -> list[object]:
        return []

    monkeypatch.setattr(PortfolioService, "get_open_positions", staticmethod(get_pos_empty))
    assert await daemon_pos_mod._cmd_positions(SimpleNamespace(paper=False)) == 0
    assert await daemon_pos_mod._cmd_positions(SimpleNamespace(paper=True)) == 0

    # _cmd_tui & _cmd_chat
    import monika.interfaces.cli.tui as tui_mod
    import monika.interfaces.cli.tui_chat as tui_chat_mod

    monkeypatch.setattr(tui_mod, "run_tui", lambda **kw: None)
    assert await daemon_pos_mod._cmd_tui(SimpleNamespace()) == 0

    async def fake_chat(**kw: object) -> None:
        return None

    monkeypatch.setattr(tui_chat_mod, "run_cli_chat", fake_chat)
    assert await daemon_pos_mod._cmd_chat(SimpleNamespace()) == 0

    # _acli_run branches
    from monika.application import bootstrap as boot_mod
    from monika.application.services import onboarding_service as onb_mod
    from monika.core.config import settings as settings_mod
    from monika.interfaces import runtime_wiring as rw_mod

    monkeypatch.setattr(cli_main, "acquire_single_instance_lock", lambda: False, raising=False)
    with pytest.raises(SystemExit) as e_lock:
        await daemon_run_mod._acli_run(SimpleNamespace())
    assert e_lock.value.code == 1

    monkeypatch.setattr(cli_main, "acquire_single_instance_lock", lambda: True, raising=False)
    with pytest.raises(FileNotFoundError):
        await daemon_run_mod._acli_run(SimpleNamespace(config=str(tmp_path / "missing.yaml")))

    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text("paper_trading:\n  enabled: true\n", encoding="utf-8")
    monkeypatch.setattr(cli_main, "load_all_config", lambda settings_path=None: {}, raising=False)

    # live blocked on trial tier
    monkeypatch.setattr(settings_mod, "get_installation_tier", lambda s: "trial")
    with pytest.raises(SystemExit) as e_trial:
        await daemon_run_mod._acli_run(SimpleNamespace(config=str(cfg_path), mode="live"))
    assert e_trial.value.code == 1

    # live on full tier: non-tty abort, tty cancel, tty CONFIRM_LIVE + auto_execute
    monkeypatch.setattr(settings_mod, "get_installation_tier", lambda s: "full")
    monkeypatch.setattr(daemon_run_mod.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    with pytest.raises(SystemExit) as e_notty:
        await daemon_run_mod._acli_run(SimpleNamespace(mode="live", confirm_live=False))
    assert e_notty.value.code == 1

    monkeypatch.setattr(daemon_run_mod.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda p: "NOPE")
    with pytest.raises(SystemExit) as e_cancel:
        await daemon_run_mod._acli_run(SimpleNamespace(mode="live", confirm_live=False))
    assert e_cancel.value.code == 0

    monkeypatch.setattr(onb_mod.OnboardingService, "configure_daemon_rate_limiters", staticmethod(lambda s: None))

    async def noop_sidecars(s: object) -> None:
        return None

    async def noop_close() -> None:
        return None

    async def fail_checks(s: object) -> bool:
        return False

    async def ok_checks(s: object) -> bool:
        return True

    sidecar_shutdowns: list[str] = []

    async def track_shutdown() -> None:
        sidecar_shutdowns.append("shutdown")

    monkeypatch.setattr(onb_mod.OnboardingService, "ensure_daemon_sidecars", staticmethod(noop_sidecars))
    monkeypatch.setattr(onb_mod.OnboardingService, "shutdown_daemon_sidecars", staticmethod(track_shutdown))
    monkeypatch.setattr(boot_mod, "bootstrap_application", lambda **kw: SimpleNamespace())
    monkeypatch.setattr(rw_mod, "build_interface_overrides", lambda is_dry_run=True: {})
    monkeypatch.setattr(cli_main, "close_db", noop_close, raising=False)
    monkeypatch.setattr(cli_main, "run_startup_checks", fail_checks, raising=False)

    monkeypatch.setattr("builtins.input", lambda p: "CONFIRM_LIVE")
    with pytest.raises(SystemExit) as e_chk:
        await daemon_run_mod._acli_run(SimpleNamespace(mode="live", confirm_live=False, auto_execute=True))
    assert e_chk.value.code == 1
    assert os.environ.get("PAPER_TRADING_MODE") == "false"
    assert len(sidecar_shutdowns) == 1

    # trial paper run through agent.start()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(settings_mod, "get_installation_tier", lambda s: "trial")
    monkeypatch.setattr(cli_main, "run_startup_checks", ok_checks, raising=False)
    started: list[str] = []

    class FakeAgent:
        def __init__(self, **kw: object) -> None:
            return None

        async def start(self) -> None:
            started.append("started")

    monkeypatch.setattr(cli_main, "TradingAgent", FakeAgent, raising=False)
    await daemon_run_mod._acli_run(SimpleNamespace(mode="paper"))
    assert started == ["started"]
    assert os.environ.get("PAPER_TRADING_MODE") == "true"
    assert len(sidecar_shutdowns) == 2
