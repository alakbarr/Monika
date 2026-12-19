"""Phase 4B-1 unit tests for context, dispatch, main, tui_chat, tui_chat_ws (100% stmt+branch)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from rich.console import Console

import monika.interfaces.cli.context as ctx_mod
import monika.interfaces.cli.dispatch as dispatch_mod
import monika.interfaces.cli.main as main_mod
import monika.interfaces.cli.tui_chat as tui_chat_mod
import monika.interfaces.cli.tui_chat_ws as tui_chat_ws_mod


async def test_context_all_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # _onboarding_service, load_all_config, load_settings, init_db, close_db, get_session
    called: list[str] = []

    class FakeOnboarding:
        @staticmethod
        async def init_db() -> None:
            called.append("init_db")

        @staticmethod
        async def close_db() -> None:
            called.append("close_db")

        @staticmethod
        def get_session() -> str:
            return "sess"

    import monika.application.services.onboarding_service as onb_svc_mod
    import monika.core.config.settings as settings_mod

    monkeypatch.setattr(onb_svc_mod, "OnboardingService", FakeOnboarding)
    monkeypatch.setattr(settings_mod, "load_all_config", lambda *a, **kw: {"ok": 1})
    monkeypatch.setattr(settings_mod, "load_settings", lambda *a, **kw: {"ok": 2})

    assert ctx_mod.load_all_config() == {"ok": 1}
    assert ctx_mod.load_settings() == {"ok": 2}
    await ctx_mod.init_db()
    await ctx_mod.close_db()
    assert ctx_mod.get_session() == "sess"
    assert called == ["init_db", "close_db"]

    # silence_cli_console_logs with handler + LoggingRuntime.queue_listener
    sh = logging.StreamHandler()
    fh = logging.FileHandler(tmp_path / "t.log")
    root_log = logging.getLogger("TradingAgent.CLI.Context")
    root_log.addHandler(sh)
    root_log.addHandler(fh)
    try:
        from monika.core.telemetry.activity_logger import LoggingRuntime

        monkeypatch.setattr(LoggingRuntime, "queue_listener", SimpleNamespace(handlers=[sh, fh]))
        ta_log = logging.getLogger("TradingAgent")
        prev_ta_lvl = ta_log.level
        ta_log.setLevel(logging.INFO)
        fh.setLevel(logging.INFO)
        try:
            ctx_mod.silence_cli_console_logs()
            assert sh.level == logging.WARNING
            assert fh.level == logging.INFO
            assert ta_log.level == logging.INFO
        finally:
            ta_log.setLevel(prev_ta_lvl)

        monkeypatch.setattr(LoggingRuntime, "queue_listener", None)
        ctx_mod.silence_cli_console_logs()

        orig_ql = LoggingRuntime.queue_listener
        delattr(LoggingRuntime, "queue_listener")
        try:
            ctx_mod.silence_cli_console_logs()
        finally:
            LoggingRuntime.queue_listener = orig_ql
    finally:
        root_log.removeHandler(sh)
        root_log.removeHandler(fh)
        fh.close()

    # __getattr__ branches
    with pytest.raises(AttributeError):
        getattr(ctx_mod, "DOES_NOT_EXIST_XYZ")

    monkeypatch.setitem(ctx_mod.__dict__, "_root_main", SimpleNamespace(PID_FILE="fake.pid"))
    assert ctx_mod.__getattr__("_root_main").PID_FILE == "fake.pid"
    assert ctx_mod.__getattr__("PID_FILE") == "fake.pid"
    assert ctx_mod.__getattr__("BRASS") != ""

    # get_pid_file_path branches
    import importlib

    orig_import_module = importlib.import_module
    pid_f = tmp_path / "trading_agent.pid"
    pid_f.write_text("12345", encoding="utf-8")
    monkeypatch.setattr(ctx_mod, "_parent_dir", str(tmp_path))

    def fake_imp_ok(name: str, package: str | None = None) -> object:
        if name == "monika.application.main":
            return SimpleNamespace(PID_FILE=str(pid_f))
        if name == "monika.interfaces.cli.main":
            return SimpleNamespace(get_daemon_pid=lambda: 100)
        return orig_import_module(name, package)

    def fake_imp_fail(name: str, package: str | None = None) -> object:
        if name in ("monika.application.main", "monika.interfaces.cli.main"):
            raise ImportError("no")
        return orig_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", fake_imp_ok)
    assert ctx_mod.get_pid_file_path() == str(pid_f)

    monkeypatch.setattr(importlib, "import_module", fake_imp_fail)
    local_logs = tmp_path / "logs"
    local_logs.mkdir()
    local_pid = local_logs / "trading_agent.pid"
    local_pid.write_text("999", encoding="utf-8")
    assert ctx_mod.get_pid_file_path() == str(local_pid)

    local_pid.unlink()
    monkeypatch.chdir(tmp_path)
    assert ctx_mod.get_pid_file_path().endswith("trading_agent.pid")

    # get_daemon_pid branches
    assert ctx_mod.get_daemon_pid() is None
    local_pid.write_text("4242", encoding="utf-8")
    import psutil

    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
    monkeypatch.setattr(
        psutil,
        "Process",
        lambda pid: SimpleNamespace(
            is_running=lambda: True, name=lambda: "python.exe", cmdline=lambda: ["python", "monika"]
        ),
    )
    assert ctx_mod.get_daemon_pid() == 4242

    def bad_cmd() -> list[str]:
        raise psutil.AccessDenied(4242)

    monkeypatch.setattr(
        psutil,
        "Process",
        lambda pid: SimpleNamespace(is_running=lambda: True, name=lambda: "python.exe", cmdline=bad_cmd),
    )
    assert ctx_mod.get_daemon_pid() == 4242

    monkeypatch.setattr(
        psutil,
        "Process",
        lambda pid: SimpleNamespace(is_running=lambda: True, name=lambda: "python.exe", cmdline=lambda: ["other"]),
    )
    assert ctx_mod.get_daemon_pid() is None

    local_pid.write_text("not_an_int", encoding="utf-8")
    assert ctx_mod.get_daemon_pid() is None

    local_pid.write_text("   ", encoding="utf-8")
    assert ctx_mod.get_daemon_pid() is None

    local_pid.write_text("4242", encoding="utf-8")
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: False)
    assert ctx_mod.get_daemon_pid() is None

    monkeypatch.setattr(psutil, "pid_exists", lambda pid: True)
    monkeypatch.setattr(psutil, "Process", lambda pid: SimpleNamespace(is_running=lambda: False, name=lambda: "other"))
    assert ctx_mod.get_daemon_pid() is None

    # is_daemon_running branches
    import urllib.request

    monkeypatch.setattr(importlib, "import_module", fake_imp_ok)
    assert ctx_mod.is_daemon_running("http://127.0.0.1:8000") is True

    monkeypatch.setattr(importlib, "import_module", fake_imp_fail)
    monkeypatch.setattr(ctx_mod, "get_daemon_pid", lambda: None)

    class FakeResp:
        status = 200

        def __enter__(self) -> FakeResp:
            return self

        def __exit__(self, *a: object) -> None:
            return None

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0.8: FakeResp())
    assert ctx_mod.is_daemon_running("http://127.0.0.1:8000") is True

    class FakeResp500(FakeResp):
        status = 500

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=0.8: FakeResp500())
    assert ctx_mod.is_daemon_running("http://127.0.0.1:8000") is False
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda req, timeout=0.8: (_ for _ in ()).throw(OSError("conn refused"))
    )
    assert ctx_mod.is_daemon_running("http://127.0.0.1:8000") is False

    # spawn_daemon_background branches (win32 and linux)
    seen_popen_kwargs: list[dict[str, object]] = []

    def _capture_popen(*a: object, **kw: object) -> SimpleNamespace:
        seen_popen_kwargs.append(dict(kw))
        return SimpleNamespace(pid=777)

    monkeypatch.setattr(ctx_mod.subprocess, "Popen", _capture_popen)
    with monkeypatch.context() as mp:
        mp.setattr(ctx_mod.sys, "platform", "win32")
        mp.setenv("PYTHONPATH", "")
        assert ctx_mod.spawn_daemon_background(mode="live", config_path="cfg.yaml") == 777
        win_flags = seen_popen_kwargs[-1]["creationflags"]
        assert isinstance(win_flags, int)
        assert win_flags & 0x08000000
        assert win_flags & 0x00000200
        assert not (win_flags & 0x00000008)
        mp.setattr(ctx_mod.sys, "platform", "linux")
        mp.setenv("PYTHONPATH", str(tmp_path))
        assert ctx_mod.spawn_daemon_background(mode="paper") == 777

    # ensure_daemon_running branches
    assert ctx_mod.ensure_daemon_running(SimpleNamespace(no_daemon=True)) is True
    monkeypatch.setattr(ctx_mod, "is_daemon_running", lambda url: True)
    assert ctx_mod.ensure_daemon_running(SimpleNamespace(no_daemon=False)) is True

    monkeypatch.setattr(ctx_mod, "is_daemon_running", lambda url: False)
    from monika.core.config.env_file_manager import EnvFileManager

    monkeypatch.setattr(EnvFileManager, "is_configured", staticmethod(lambda: False))
    assert ctx_mod.ensure_daemon_running(SimpleNamespace()) is False

    monkeypatch.setattr(EnvFileManager, "is_configured", staticmethod(lambda: True))
    rec_console = Console(width=100, record=True)
    import monika.interfaces.cli.theme as theme_mod

    monkeypatch.setattr(theme_mod, "get_console", lambda: rec_console)
    assert ctx_mod.ensure_daemon_running(SimpleNamespace(mode="live"), console=None) is False

    monkeypatch.setattr(EnvFileManager, "is_configured", staticmethod(lambda: (_ for _ in ()).throw(RuntimeError("x"))))
    assert ctx_mod.ensure_daemon_running(SimpleNamespace(mode="live"), console=None) is False

    monkeypatch.setattr(ctx_mod, "spawn_daemon_background", lambda **kw: (_ for _ in ()).throw(OSError("spawn fail")))
    assert ctx_mod.ensure_daemon_running(SimpleNamespace(mode="paper"), console=rec_console) is False

    monkeypatch.setattr(ctx_mod, "spawn_daemon_background", lambda **kw: 888)
    calls = {"n": 0}

    def fake_running(url: str) -> bool:
        calls["n"] += 1
        return calls["n"] >= 2

    monkeypatch.setattr(ctx_mod, "is_daemon_running", fake_running)
    monkeypatch.setattr(ctx_mod.time, "sleep", lambda s: None)
    assert ctx_mod.ensure_daemon_running(SimpleNamespace(mode="paper"), console=rec_console) is True

    # timeout loop fallback
    t_vals = iter([0.0, 1.0, 11.0])
    monkeypatch.setattr(ctx_mod.time, "time", lambda: next(t_vals, 20.0))
    monkeypatch.setattr(ctx_mod, "is_daemon_running", lambda url: False)
    assert ctx_mod.ensure_daemon_running(SimpleNamespace(mode="paper"), console=rec_console) is True

    # latch_disk_kill_switch branches

    monkeypatch.setenv("MONIKA_HOME", str(tmp_path / "data_kill"))
    assert ctx_mod.latch_disk_kill_switch("test kill") is True
    assert (tmp_path / "data_kill" / "data" / "kill_switch.flag").exists()

    monkeypatch.setattr(ctx_mod.os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("disk err")))
    orig_unlink = Path.unlink
    monkeypatch.setattr(
        Path,
        "unlink",
        lambda self, missing_ok=False: (
            (_ for _ in ()).throw(OSError("unlink err"))
            if self.name.endswith(".tmp")
            else orig_unlink(self, missing_ok=missing_ok)
        ),
    )
    assert ctx_mod.latch_disk_kill_switch("test fail") is False

    # resolve_api_headers branches
    monkeypatch.delenv("DASHBOARD_API_KEY", raising=False)
    assert ctx_mod.resolve_api_headers(token="tok1") == {"X-API-Key": "tok1"}
    assert ctx_mod.resolve_api_headers(settings={"dashboard": {"api_key": "tok2"}}) == {"X-API-Key": "tok2"}
    from monika.core.security.http_auth import LocalAdminTokenManager

    monkeypatch.setattr(LocalAdminTokenManager, "read_token", staticmethod(lambda: "local_tok"))
    assert ctx_mod.resolve_api_headers(api_url="http://127.0.0.1:8000") == {"X-API-Key": "local_tok"}
    assert ctx_mod.resolve_api_headers(api_url="https://remote.example.com") == {}

    # CliMainProxy branches (both ImportError fallback and real main_mod lookup)
    ctx_mod.__dict__.pop("_root_main", None)
    assert ctx_mod._get_root_main() is not None
    proxy = ctx_mod.CliMainProxy()
    assert proxy.DEFAULT_API_URL is not None
    monkeypatch.setattr(importlib, "import_module", orig_import_module)
    assert proxy.parse_args is not None
    assert proxy.load_settings is not None
    ctx_mod.__dict__.pop("PID_FILE", None)
    assert proxy.PID_FILE is not None
    with pytest.raises(AttributeError):
        getattr(proxy, "MISSING_PROXY_ATTR")
    orig_default_api_url = proxy.DEFAULT_API_URL
    proxy.DEFAULT_API_URL = "http://127.0.0.1:9999"
    assert proxy.DEFAULT_API_URL == "http://127.0.0.1:9999"
    proxy.DEFAULT_API_URL = orig_default_api_url
    assert proxy.DEFAULT_API_URL == orig_default_api_url
    proxy.MISSING_PROXY_ATTR = "temp_val"
    assert proxy.MISSING_PROXY_ATTR == "temp_val"
    del proxy.MISSING_PROXY_ATTR
    with pytest.raises(AttributeError):
        getattr(proxy, "MISSING_PROXY_ATTR")

    # validate_cli_export_path branches
    ok_export = tmp_path / "ok.json"
    assert ctx_mod.validate_cli_export_path(str(ok_export)) == ok_export.resolve()
    with pytest.raises(ValueError):
        ctx_mod.validate_cli_export_path(str(tmp_path / ".env"))
    with pytest.raises(ValueError):
        ctx_mod.validate_cli_export_path(str(tmp_path / "key.pem"))
    outside = Path("Z:/outside_nonexistent_root/out.json") if sys.platform == "win32" else Path("/etc/out.json")
    if not outside.is_relative_to(Path.cwd().resolve()):
        with pytest.raises(ValueError):
            ctx_mod.validate_cli_export_path(str(outside))


async def test_dispatch_cli_command_all_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    rec_console = Console(width=100, record=True)
    closed: list[str] = []

    async def ok_zero(args: object) -> int:
        return 0

    async def ok_none(args: object) -> None:
        return None

    async def fail_close() -> None:
        closed.append("closed")
        raise RuntimeError("close err")

    fake_main = SimpleNamespace(
        _cmd_status=ok_zero,
        _cmd_ask=ok_zero,
        _cmd_analyze=ok_zero,
        _cmd_backtest=ok_zero,
        _cmd_pause=ok_zero,
        _cmd_resume=ok_zero,
        _cmd_unsuspend=ok_zero,
        _cmd_kill=ok_zero,
        _cmd_stop=ok_zero,
        _cmd_positions=ok_zero,
        _cmd_chat=ok_zero,
        _cmd_config=ok_zero,
        _cmd_sessions=ok_zero,
        _cmd_logs=ok_zero,
        _cmd_doctor=ok_zero,
        _cmd_setup=ok_zero,
        _cmd_sync_ea=ok_zero,
        _cmd_onboarding=ok_zero,
        _cmd_profile=ok_zero,
        _cmd_models=ok_zero,
        _cmd_providers=ok_zero,
        _cmd_benchmark=ok_zero,
        _cmd_eval=ok_zero,
        _cmd_stress_test=ok_zero,
        _cmd_backup=ok_zero,
        _acli_run=ok_none,
        load_settings=lambda cfg: {"k": "v"},
        handle_auth_command=lambda args: 3,
        get_console=lambda: rec_console,
        stamp_warn=lambda s: s,
        stamp_err=lambda s: s,
        close_db=fail_close,
    )

    for cmd in (
        "status",
        "ask",
        "analyze",
        "backtest",
        "pause",
        "resume",
        "unsuspend",
        "kill",
        "stop",
        "positions",
        "chat",
        "config",
        "sessions",
        "logs",
        "doctor",
        "setup",
        "sync-ea",
        "onboarding",
        "profile",
        "models",
        "providers",
        "benchmark",
        "eval",
        "stress-test",
        "backup",
    ):
        await dispatch_mod.dispatch_cli_command(SimpleNamespace(command=cmd), fake_main)

    # completion
    import monika.interfaces.cli.completion as comp_mod

    monkeypatch.setattr(comp_mod, "emit_completion_script", lambda sh: 0)
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="completion", shell="bash"), fake_main)

    # harness-audit
    import monika.interfaces.cli.harness_audit as ha_mod

    async def fake_ha(argv: list[str]) -> int:
        assert "--json" in argv and "--strict" in argv and "--include-wiring" in argv and "--output" in argv
        return 0

    monkeypatch.setattr(ha_mod, "async_main", fake_ha)
    await dispatch_mod.dispatch_cli_command(
        SimpleNamespace(command="harness-audit", json=True, strict=True, include_wiring=True, output="out.json"),
        fake_main,
    )

    async def fake_ha_empty(argv: list[str]) -> int:
        assert argv == []
        return 0

    monkeypatch.setattr(ha_mod, "async_main", fake_ha_empty)
    await dispatch_mod.dispatch_cli_command(
        SimpleNamespace(command="harness-audit", json=False, strict=False, include_wiring=False, output=None),
        fake_main,
    )

    # acp
    import monika.application.services.acp_service as acp_mod

    monkeypatch.setattr(acp_mod, "run_acp_stdio", lambda **kw: 0)
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="acp"), fake_main)

    # mcp-serve
    from monika.application.services.onboarding_service import OnboardingService

    async def fake_mcp(cfg: object) -> None:
        return None

    monkeypatch.setattr(OnboardingService, "run_mcp_stdio", staticmethod(fake_mcp))
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="mcp-serve", config=None), fake_main)

    # plugin zero & non-zero
    import monika.interfaces.cli.plugins as plg_mod

    monkeypatch.setattr(plg_mod, "handle_plugin_command", lambda a: 0)
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="plugin"), fake_main)
    monkeypatch.setattr(plg_mod, "handle_plugin_command", lambda a: 2)
    with pytest.raises(SystemExit) as e_plg:
        await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="plugin"), fake_main)
    assert e_plg.value.code == 2

    # auth zero & non-zero
    fake_main_auth0 = SimpleNamespace(**{**fake_main.__dict__, "handle_auth_command": lambda args: 0, "close_db": None})
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="auth"), fake_main_auth0)
    with pytest.raises(SystemExit) as e_auth:
        await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="auth"), fake_main)
    assert e_auth.value.code == 3

    # subcommands: non-match + 0 match, empty list, non-zero match
    import monika.interfaces.cli.subcommands as sub_mod

    class OtherSC:
        name = "trading"

    class OkSC:
        name = "daemon"

        async def execute(self, a: object) -> int:
            return 0

    class FakeSC:
        name = "daemon"

        async def execute(self, a: object) -> int:
            return 4

    monkeypatch.setattr(sub_mod, "AVAILABLE_SUBCOMMANDS", [OtherSC(), OkSC()])
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="daemon"), fake_main)
    monkeypatch.setattr(sub_mod, "AVAILABLE_SUBCOMMANDS", [])
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="daemon"), fake_main)
    monkeypatch.setattr(sub_mod, "AVAILABLE_SUBCOMMANDS", [FakeSC()])
    with pytest.raises(SystemExit) as e_sc:
        await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="daemon"), fake_main)
    assert e_sc.value.code == 4

    # run when not configured (non-tty, tty decline, tty accept still unconfigured, tty accept becomes configured, configured)
    from monika.core.config.env_file_manager import EnvFileManager
    from rich.prompt import Confirm

    monkeypatch.setattr(EnvFileManager, "is_configured", staticmethod(lambda: False))
    monkeypatch.setattr(dispatch_mod.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="run"), fake_main)

    monkeypatch.setattr(dispatch_mod.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr(Confirm, "ask", lambda *a, **kw: False)
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="run"), fake_main)

    monkeypatch.setattr(Confirm, "ask", lambda *a, **kw: True)
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="run"), fake_main)

    async def setup_configures(a: object) -> int:
        monkeypatch.setattr(EnvFileManager, "is_configured", staticmethod(lambda: True))
        return 0

    fake_main_setup = SimpleNamespace(**{**fake_main.__dict__, "_cmd_setup": setup_configures})
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="run", mode="paper"), fake_main_setup)
    # Direct run with allow_onboarding=True in paper mode proceeds to _acli_run even when unconfigured; live stays blocked
    acli_runs: list[object] = []

    async def _track_acli(a: object) -> None:
        acli_runs.append(a)

    fake_main_track = SimpleNamespace(**{**fake_main.__dict__, "_acli_run": _track_acli})
    monkeypatch.setattr(EnvFileManager, "is_configured", staticmethod(lambda: False))
    monkeypatch.setattr(dispatch_mod.sys, "stdin", SimpleNamespace(isatty=lambda: False))
    await dispatch_mod.dispatch_cli_command(
        SimpleNamespace(command="run", mode="paper", allow_onboarding=True), fake_main_track
    )
    assert len(acli_runs) == 1
    await dispatch_mod.dispatch_cli_command(
        SimpleNamespace(command="run", mode="live", allow_onboarding=True), fake_main_track
    )
    assert len(acli_runs) == 1
    monkeypatch.setattr(EnvFileManager, "is_configured", staticmethod(lambda: True))
    # Direct run when already configured
    await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="run", mode="paper"), fake_main)

    # unknown command
    with pytest.raises(SystemExit) as e_unk:
        await dispatch_mod.dispatch_cli_command(SimpleNamespace(command="bogus_cmd"), fake_main)
    assert e_unk.value.code == 2
    assert closed


async def test_main_module_all_branches(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    orig_stdout = sys.stdout
    # _reset_terminal_modes: non-tty, GoodStdout, BadStdout
    monkeypatch.setattr(main_mod.sys, "stdout", SimpleNamespace(isatty=lambda: False))
    main_mod._reset_terminal_modes()

    class BadStdout:
        def isatty(self) -> bool:
            return True

        def write(self, s: str) -> int:
            raise OSError("broken")

    monkeypatch.setattr(main_mod.sys, "stdout", BadStdout())
    main_mod._reset_terminal_modes()

    class GoodStdout:
        def __init__(self) -> None:
            self.buf: list[str] = []

        def isatty(self) -> bool:
            return True

        def write(self, s: str) -> int:
            self.buf.append(s)
            return len(s)

        def flush(self) -> None:
            return None

    gs = GoodStdout()
    monkeypatch.setattr(main_mod.sys, "stdout", gs)
    main_mod._reset_terminal_modes()
    assert gs.buf

    # arm_exit_watchdog: invoke captured thread target with sleep + os._exit mocked
    import threading
    import time as time_mod

    targets: list[object] = []
    exited: list[int] = []

    class FakeThread:
        def __init__(self, target: object, daemon: bool = False, name: str = "") -> None:
            targets.append(target)

        def start(self) -> None:
            return None

    monkeypatch.setattr(threading, "Thread", FakeThread)
    monkeypatch.setattr(time_mod, "sleep", lambda s: None)
    monkeypatch.setattr(main_mod.os, "_exit", lambda code: exited.append(code))
    main_mod.arm_exit_watchdog(0.1)
    assert targets
    targets[0]()
    assert exited == [0]

    # RichMonikaArgumentParser.error
    p = main_mod.RichMonikaArgumentParser(prog="monika")
    with pytest.raises(SystemExit) as exc_choice:
        p.error("invalid choice: 'statu' (choose from 'status', 'stop')")
    assert exc_choice.value.code == 2
    with pytest.raises(SystemExit) as exc_nomatch:
        p.error("invalid choice: 'zzzzzz' (choose from 'status', 'stop')")
    assert exc_nomatch.value.code == 2
    with pytest.raises(SystemExit) as exc_other:
        p.error("missing arg")
    assert exc_other.value.code == 2

    # __getattr__ branches
    assert main_mod.__getattr__("logger") is not None
    assert main_mod.__getattr__("BRASS") != ""
    assert main_mod.__getattr__("init_db") is not None
    assert main_mod.__getattr__("Position") is not None
    assert main_mod.__getattr__("TradingAgent") is not None
    assert main_mod.__getattr__("load_settings") is not None
    assert main_mod.__getattr__("TelegramNotifier") is not None
    assert main_mod.__getattr__("DEFAULT_API_URL") is not None
    assert main_mod.__getattr__("_cmd_status") is not None
    with pytest.raises(AttributeError):
        main_mod.__getattr__("NO_SUCH_ATTR_999")

    # _dispatch_cli
    import monika.interfaces.cli.dispatch as disp_mod

    async def fake_disp(args: object, mod: object) -> None:
        return None

    monkeypatch.setattr(disp_mod, "dispatch_cli_command", fake_disp)
    await main_mod._dispatch_cli(SimpleNamespace(command="status"))

    # run() -V (with capsys active!)
    capsys.readouterr()
    monkeypatch.setattr(main_mod.sys, "stdout", orig_stdout)
    monkeypatch.setattr(main_mod.sys, "argv", ["monika", "-V"])
    main_mod.run()
    assert "monika" in capsys.readouterr().out

    # __main__ execution & sys.path insertion (line 24 & 424)
    orig_path = list(sys.path)
    src_p = str(Path(main_mod.__file__).resolve().parents[3])
    repo_p = str(Path(main_mod.__file__).resolve().parents[4])
    norm_targets = {os.path.normcase(src_p), os.path.normcase(repo_p)}
    try:
        sys.path = [x for x in sys.path if os.path.normcase(x) not in norm_targets]
        monkeypatch.setattr(sys, "argv", ["monika", "-V"])
        runpy.run_module("monika.interfaces.cli.main", run_name="__main__")
    finally:
        sys.path = orig_path

    # run() tui, status (readonly), run (non-readonly), and exception paths
    from monika.application import bootstrap as boot_mod
    from monika.core import platform as plat_mod
    from monika.core.telemetry import activity_logger as act_mod
    from monika.interfaces.cli import platform_compat as pc_mod
    from monika.interfaces.cli import tui as tui_mod

    monkeypatch.setattr(boot_mod, "install_bootstrap_hardening", lambda: None)
    monkeypatch.setattr(pc_mod, "apply_platform_fixes", lambda: None)
    monkeypatch.setattr(act_mod, "setup_logging", lambda level=None: None)
    monkeypatch.setattr(main_mod, "ensure_daemon_running", lambda a: True)
    monkeypatch.setattr(tui_mod, "run_tui", lambda **kw: None)

    monkeypatch.setattr(main_mod.sys, "argv", ["monika", "tui"])
    monkeypatch.setattr(
        main_mod,
        "parse_args",
        lambda: SimpleNamespace(
            command="tui", no_daemon=False, json=False, verbose=False, url="http://x", token=None, refresh=5, theme=None
        ),
    )
    main_mod.run()

    def ok_run_async(coro: object) -> None:
        if hasattr(coro, "close"):
            coro.close()

    monkeypatch.setattr(plat_mod, "run_async", ok_run_async)
    monkeypatch.setattr(
        main_mod,
        "parse_args",
        lambda: SimpleNamespace(command="status", no_daemon=True, json=False, verbose=False),
    )
    main_mod.run()

    monkeypatch.setattr(
        main_mod,
        "parse_args",
        lambda: SimpleNamespace(command="run", no_daemon=True, json=False, verbose=False),
    )
    main_mod.run()

    # run_async branches: KeyboardInterrupt -> 130, SystemExit -> re-raised, Exception -> 1
    monkeypatch.setattr(
        main_mod,
        "parse_args",
        lambda: SimpleNamespace(command="status", no_daemon=True, json=False, verbose=False),
    )

    def _raise_kbi(coro: object) -> None:
        if hasattr(coro, "close"):
            coro.close()
        raise KeyboardInterrupt()

    monkeypatch.setattr(plat_mod, "run_async", _raise_kbi)
    with pytest.raises(SystemExit) as e_kbi:
        main_mod.run()
    assert e_kbi.value.code == 130

    def _raise_sysexit(coro: object) -> None:
        if hasattr(coro, "close"):
            coro.close()
        raise SystemExit(7)

    monkeypatch.setattr(plat_mod, "run_async", _raise_sysexit)
    with pytest.raises(SystemExit) as e_sys:
        main_mod.run()
    assert e_sys.value.code == 7

    def _raise_err(coro: object) -> None:
        if hasattr(coro, "close"):
            coro.close()
        raise RuntimeError("boom")

    monkeypatch.setattr(plat_mod, "run_async", _raise_err)
    with pytest.raises(SystemExit) as e_err:
        main_mod.run()
    assert e_err.value.code == 1


async def test_tui_chat_and_ws_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    # is_ws_alive branches
    assert tui_chat_mod.is_ws_alive(None) is False
    assert tui_chat_mod.is_ws_alive(SimpleNamespace(closed=True)) is False
    assert tui_chat_mod.is_ws_alive(SimpleNamespace(closed=False, _writer=None)) is True
    assert tui_chat_mod.is_ws_alive(SimpleNamespace(closed=False, _writer=SimpleNamespace(transport=None))) is False
    assert (
        tui_chat_mod.is_ws_alive(
            SimpleNamespace(closed=False, _writer=SimpleNamespace(transport=SimpleNamespace(is_closing=lambda: False)))
        )
        is True
    )

    # get_prompt_session fallback branches
    import prompt_toolkit

    monkeypatch.setattr(prompt_toolkit, "PromptSession", lambda **kw: (_ for _ in ()).throw(RuntimeError("no console")))
    assert tui_chat_ws_mod.get_prompt_session() is None

    calls = {"n": 0}

    def flaky_prompt_session(**kw: object) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("first fail")
        return "fallback_session"

    monkeypatch.setattr(prompt_toolkit, "PromptSession", flaky_prompt_session)
    assert tui_chat_ws_mod.get_prompt_session() == "fallback_session"
    assert tui_chat_mod._get_prompt_session() == "fallback_session"

    # submit_cli_decision WS & local branches
    rec_console = Console(width=100, record=True)
    sent: list[dict[str, object]] = []

    class FakeWS:
        closed = False

        async def send_json(self, payload: dict[str, object]) -> None:
            sent.append(payload)

    async def fake_recv(ws: object, action_id: str, timeout_s: float) -> dict[str, object]:
        return {"text": "Approved"}

    monkeypatch.setattr(tui_chat_ws_mod, "receive_filtered_approval_reply", fake_recv)
    await tui_chat_mod._submit_cli_decision(FakeWS(), None, "act1", "allow_once", rec_console)
    assert sent[0]["decision"] == "allow_once"

    class FakeLocalAgent:
        def __init__(self, **kw: object) -> None:
            self.interrupted = False

        async def confirm_action(self, aid: str) -> tuple[bool, str]:
            return True, "confirmed"

        async def approve_for_session(self, aid: str) -> tuple[bool, str]:
            return True, "session ok"

        async def reject_action(self, aid: str) -> str:
            return "rejected"

        async def handle(self, text: str) -> tuple[str, object]:
            return "hello world", SimpleNamespace(action_id="act99", description="Buy EURUSD")

        def interrupt(self, msg: str) -> None:
            self.interrupted = True

    import monika.application.agent.chat_agent as chat_agent_mod

    monkeypatch.setattr(chat_agent_mod, "ChatAgent", FakeLocalAgent)
    monkeypatch.setattr(tui_chat_ws_mod, "load_settings", lambda: {})
    monkeypatch.setattr(tui_chat_mod, "load_settings", lambda: {})

    await tui_chat_ws_mod.submit_cli_decision(None, None, "a1", "allow_once", rec_console)
    await tui_chat_ws_mod.submit_cli_decision(None, FakeLocalAgent(), "a2", "allow_session", rec_console)
    await tui_chat_ws_mod.submit_cli_decision(None, FakeLocalAgent(), "a3", "deny", rec_console)

    # ChatScreen branches without Textual full mount using fake transcript/query_one
    popped: list[str] = []
    pushed: list[object] = []
    monkeypatch.setattr(
        tui_chat_mod.ChatScreen,
        "app",
        property(
            lambda self: SimpleNamespace(
                pop_screen=lambda: popped.append("pop"),
                push_screen=lambda s, callback=None: pushed.append((s, callback)),
            )
        ),
    )
    screen = tui_chat_mod.ChatScreen(api_url="http://127.0.0.1:8000", api_key="k")
    written: list[str] = []
    updates: list[str] = []
    fake_transcript = SimpleNamespace(write=lambda m: written.append(str(m)), clear=lambda: written.append("<CLEAR>"))
    fake_stream = SimpleNamespace(update=lambda m: updates.append(str(m)))
    screen.query_one = lambda sel, cls=None: fake_transcript if sel == "#transcript" else fake_stream

    # compose
    composed = list(screen.compose())
    assert len(composed) == 6

    # action_back, action_clear_transcript, action_interrupt
    await screen.action_back()
    assert popped == ["pop"]
    await screen.action_clear_transcript()
    assert "<CLEAR>" in written
    await screen.action_interrupt()  # neither ws nor local_agent

    # _connect_ws success (greeting ok & clean close) + timeout/close-error
    class CleanAioWS:
        closed = False
        _writer = SimpleNamespace(transport=SimpleNamespace(is_closing=lambda: False))

        async def receive(self, timeout: float = 2.0) -> object:
            return "hello"

        async def send_json(self, data: dict[str, object]) -> None:
            return None

        async def close(self) -> None:
            return None

    class CleanAioSess:
        closed = False

        async def ws_connect(self, url: str, heartbeat: float = 25.0) -> CleanAioWS:
            return CleanAioWS()

        async def close(self) -> None:
            return None

    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: CleanAioSess())
    assert await screen._connect_ws() is True
    assert await screen._ensure_ws() is True
    await screen.action_interrupt()
    await screen.on_unmount()

    class FakeAioWS:
        closed = False
        _writer = SimpleNamespace(transport=SimpleNamespace(is_closing=lambda: False))

        async def receive(self, timeout: float = 2.0) -> object:
            raise TimeoutError("no greeting")

        async def send_json(self, data: dict[str, object]) -> None:
            raise RuntimeError("interrupt send fail")

        async def close(self) -> None:
            raise RuntimeError("close ws err")

    class FakeAioSess:
        closed = False

        async def ws_connect(self, url: str, heartbeat: float = 25.0) -> FakeAioWS:
            return FakeAioWS()

        async def close(self) -> None:
            raise RuntimeError("close sess err")

    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: FakeAioSess())
    assert await screen._connect_ws() is True
    await screen.on_mount()
    await screen.action_interrupt()  # WS send raises, falls through
    await screen.on_unmount()

    monkeypatch.setattr(aiohttp, "ClientSession", lambda **kw: (_ for _ in ()).throw(OSError("conn refused")))
    assert await screen._connect_ws() is False

    # _run_local_turn: missing streaming widget, no pending, agent exception, and normal pending
    screen.query_one = lambda sel, cls=None: (
        fake_transcript if sel == "#transcript" else (_ for _ in ()).throw(LookupError("no stream"))
    )

    class NoPendAgent(FakeLocalAgent):
        async def handle(self, text: str) -> tuple[str, object]:
            if text == "boom":
                raise RuntimeError("agent err")
            return "ok", None

    screen._local_agent = NoPendAgent()
    await screen._run_local_turn("hi")
    await screen._run_local_turn("boom")

    screen.query_one = lambda sel, cls=None: fake_transcript if sel == "#transcript" else fake_stream
    screen._local_agent = None
    await screen._run_local_turn("hi")
    assert screen._pending_action_id == "act99"
    await screen.action_interrupt()
    assert screen._local_agent.interrupted is True

    # on_input_submitted branches
    evt_empty = SimpleNamespace(value="   ", input=SimpleNamespace(value="   "))
    await screen.on_input_submitted(evt_empty)

    for shortcut in ("/allow", "/session", "/deny"):
        screen._pending_action_id = "act99"
        await screen.on_input_submitted(SimpleNamespace(value=shortcut, input=SimpleNamespace(value=shortcut)))

    # normal message via local fallback & exception during turn
    screen._pending_action_id = None
    await screen.on_input_submitted(SimpleNamespace(value="hello", input=SimpleNamespace(value="hello")))
    screen._ws = CleanAioWS()
    orig_run_ws_turn = screen._run_ws_turn
    monkeypatch.setattr(screen, "_run_ws_turn", lambda t: (_ for _ in ()).throw(RuntimeError("ws turn err")))
    await screen.on_input_submitted(SimpleNamespace(value="hello", input=SimpleNamespace(value="hello")))
    monkeypatch.setattr(screen, "_run_ws_turn", orig_run_ws_turn)

    # _handle_approval_decision via WS success and WS failure fallback (allow_session & deny)
    screen._ws = CleanAioWS()
    await screen._handle_approval_decision("a1", "allow_once")

    class FailSendWS:
        closed = False
        _writer = SimpleNamespace(transport=SimpleNamespace(is_closing=lambda: False))

        async def send_json(self, d: object) -> None:
            raise RuntimeError("ws send failed")

    screen._ws = FailSendWS()
    screen._local_agent = FakeLocalAgent()
    await screen._handle_approval_decision("a1", "allow_once")
    await screen._handle_approval_decision("a2", "allow_session")
    await screen._handle_approval_decision("a3", "deny")
    screen._local_agent = None
    await screen._handle_approval_decision("a4", "deny")

    # run_ws_chat_turn: disconnected fallback, send error -> reconnect -> retry ok, send error -> reconnect -> retry fail, send error -> reconnect fail
    screen._ws = None
    monkeypatch.setattr(screen, "_ensure_ws", lambda: asyncio.sleep(0, result=False))
    await tui_chat_ws_mod.run_ws_chat_turn(screen, "hi", fake_transcript, object)

    monkeypatch.setattr(screen, "_ensure_ws", lambda: asyncio.sleep(0, result=True))

    class SendFailWS:
        closed = False

        async def send_json(self, d: object) -> None:
            raise OSError("send dropped")

    screen._ws = SendFailWS()
    monkeypatch.setattr(screen, "_connect_ws", lambda: asyncio.sleep(0, result=False))
    await tui_chat_ws_mod.run_ws_chat_turn(screen, "hi", fake_transcript, object)

    async def reconnect_fail_retry() -> bool:
        screen._ws = SendFailWS()
        return True

    monkeypatch.setattr(screen, "_connect_ws", reconnect_fail_retry)
    await tui_chat_ws_mod.run_ws_chat_turn(screen, "hi", fake_transcript, object)

    # run_ws_chat_turn event loop branches (including query_one failure & modal push failure)
    messages = iter(
        [
            SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data="not json"),
            SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "connection_established"})),
            SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "delta", "text": "Hi "})),
            SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "tool_start", "tool": "calc"})),
            SimpleNamespace(
                type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "tool_result", "tool": "calc", "summary": "ok"})
            ),
            SimpleNamespace(
                type=aiohttp.WSMsgType.TEXT,
                data=json.dumps({"type": "approval_request", "action": {"action_id": "a7", "description": "trade"}}),
            ),
            SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "complete", "text": "Done"})),
        ]
    )

    class StreamWS:
        closed = False
        _writer = SimpleNamespace(transport=SimpleNamespace(is_closing=lambda: False))

        async def send_json(self, d: object) -> None:
            return None

        async def receive(self) -> object:
            return next(messages)

    async def reconnect_stream() -> bool:
        screen._ws = StreamWS()
        return True

    screen._ws = SendFailWS()
    monkeypatch.setattr(screen, "_connect_ws", reconnect_stream)
    await tui_chat_ws_mod.run_ws_chat_turn(screen, "hi", fake_transcript, object)
    if pushed:
        _modal, cb = pushed[0]
        if cb:
            cb(None)
            cb("allow_once")
            await asyncio.sleep(0)

    # Query-one missing streaming widget & modal push error + timeout + ClientError + non-TEXT
    screen.query_one = lambda sel, cls=None: (_ for _ in ()).throw(LookupError("no stream"))
    import monika.interfaces.cli.overlays.approval_modal as am_mod

    monkeypatch.setattr(am_mod, "ApprovalModalScreen", lambda a: (_ for _ in ()).throw(RuntimeError("no modal")))
    msgs2 = iter(
        [
            SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "unknown_evt"})),
            SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "delta", "text": "x"})),
            SimpleNamespace(
                type=aiohttp.WSMsgType.TEXT,
                data=json.dumps({"type": "approval_request", "action": {"action_id": "a8", "description": "t"}}),
            ),
            SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "complete", "text": "ok"})),
        ]
    )

    class StreamWS2(StreamWS):
        async def receive(self) -> object:
            return next(msgs2)

    screen._ws = StreamWS2()
    await tui_chat_ws_mod.run_ws_chat_turn(screen, "hi", fake_transcript, object)

    # approval_request when screen.app is None, followed by error
    monkeypatch.setattr(tui_chat_mod.ChatScreen, "app", property(lambda self: None))
    monkeypatch.setattr(am_mod, "ApprovalModalScreen", lambda a: object())
    msgs_no_app = iter(
        [
            SimpleNamespace(
                type=aiohttp.WSMsgType.TEXT,
                data=json.dumps({"type": "approval_request", "action": {"action_id": "a9", "description": "t"}}),
            ),
            SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "error", "message": "e"})),
        ]
    )

    class StreamWSNoApp(StreamWS):
        async def receive(self) -> object:
            return next(msgs_no_app)

    screen._ws = StreamWSNoApp()
    await tui_chat_ws_mod.run_ws_chat_turn(screen, "hi", fake_transcript, object)

    class StreamWSInterrupted(StreamWS):
        async def receive(self) -> object:
            return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps({"type": "interrupted"}))

    screen._ws = StreamWSInterrupted()
    await tui_chat_ws_mod.run_ws_chat_turn(screen, "hi", fake_transcript, object)

    class StreamWSTimeout(StreamWS):
        async def receive(self) -> object:
            raise asyncio.TimeoutError()

    screen._ws = StreamWSTimeout()
    await tui_chat_ws_mod.run_ws_chat_turn(screen, "hi", fake_transcript, object)

    class StreamWSClientErr(StreamWS):
        async def receive(self) -> object:
            raise OSError("recv drop")

    screen._ws = StreamWSClientErr()
    await tui_chat_ws_mod.run_ws_chat_turn(screen, "hi", fake_transcript, object)

    class StreamWSBinary(StreamWS):
        async def receive(self) -> object:
            return SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=b"123")

    screen._ws = StreamWSBinary()
    await tui_chat_ws_mod.run_ws_chat_turn(screen, "hi", fake_transcript, object)

    # run_cli_chat facade
    import monika.interfaces.cli.chat as chat_pkg

    async def fake_run_chat(**kw: object) -> None:
        return None

    monkeypatch.setattr(chat_pkg, "run_cli_chat", fake_run_chat)
    await tui_chat_mod.run_cli_chat()
