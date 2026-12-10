"""Comprehensive hermetic tests for automated EA compilation, multi-terminal sync, MT5 restart, and CLI."""

from __future__ import annotations

import asyncio
import builtins
import json
import runpy
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psutil
import pytest

from monika.infrastructure.brokers.ea_bridge import (
    _ea_compiler_and_restart as ecr_mod,
    _mt5_probe as probe_mod,
    ea_installer as ea_mod,
)
from monika.infrastructure.brokers.ea_bridge.ea_installer import (
    DEFAULT_EA_MAGIC,
    EA_BINARY_FILENAME,
    EaInstallerAdapter,
)
from monika.infrastructure.brokers.ea_bridge.heartbeat_writer import EA_HEARTBEAT_FILENAME


def test_mt5_probe_all_branches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # 1. Credentials parsing including invalid integer
    monkeypatch.setenv("MT5_ACCOUNT", "not_int")
    monkeypatch.setenv("MT5_PASSWORD", "pw")
    monkeypatch.setenv("MT5_SERVER", "FBS-Demo")
    assert probe_mod._resolve_credentials() == (0, "pw", "FBS-Demo")

    # 2. ImportError when MetaTrader5 is unavailable
    orig_import = builtins.__import__

    def fake_import(name: str, *args: object, **kwargs: object) -> Any:
        if name == "MetaTrader5":
            raise ImportError("no mt5")
        return orig_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    res_imp = probe_mod.probe_terminal_state(terminal_exe="")
    assert res_imp["ok"] is False and "unavailable" in res_imp["error"]
    monkeypatch.setattr(builtins, "__import__", orig_import)

    # 3. Direct initialization failure (non -6) and -6 auto-reauth paths
    class _FakeMt5:
        def __init__(self) -> None:
            self.init_calls: list[dict[str, Any]] = []
            self.shutdown_calls = 0
            self.last_err = (-1, "generic fail")
            self.init_results = [False]
            self.login_ok = True
            self.acct_info: Any = SimpleNamespace(login=12345, trade_mode=0)
            self.pos_total: Any = 0
            self.ord_total: Any = 0
            self.raise_on_info = False
            self.raise_on_shutdown = False

        def initialize(self, **kw: Any) -> bool:
            self.init_calls.append(kw)
            return self.init_results.pop(0) if self.init_results else True

        def last_error(self) -> tuple[int, str]:
            return self.last_err

        def login(self, account: int, password: str = "", server: str = "") -> bool:
            return self.login_ok

        def account_info(self) -> Any:
            if self.raise_on_info:
                raise RuntimeError("")
            return self.acct_info

        def positions_total(self) -> Any:
            return self.pos_total

        def orders_total(self) -> Any:
            return self.ord_total

        def shutdown(self) -> None:
            self.shutdown_calls += 1
            if self.raise_on_shutdown:
                raise OSError("shutdown err")

    monkeypatch.setenv("MT5_ACCOUNT", "12345")
    mt5_fail = _FakeMt5()
    assert probe_mod.probe_terminal_state(terminal_exe="C:/MT5/terminal64.exe", mt5_mod=mt5_fail)["ok"] is False

    mt5_reauth_fail = _FakeMt5()
    mt5_reauth_fail.last_err = (-6, "Authorization failed")
    mt5_reauth_fail.init_results = [False, False]
    assert (
        "initialize failed"
        in probe_mod.probe_terminal_state(terminal_exe="C:/MT5/terminal64.exe", mt5_mod=mt5_reauth_fail)["error"]
    )

    mt5_reauth_ok = _FakeMt5()
    mt5_reauth_ok.last_err = (-6, "Authorization failed")
    mt5_reauth_ok.init_results = [False, True]
    res_ok = probe_mod.probe_terminal_state(terminal_exe="C:/MT5/terminal64.exe", mt5_mod=mt5_reauth_ok)
    assert res_ok == {"ok": True, "login": 12345, "trade_mode": 0, "positions_total": 0, "orders_total": 0, "error": ""}
    assert mt5_reauth_ok.shutdown_calls == 1

    mt5_login_fail = _FakeMt5()
    mt5_login_fail.init_results = [True]
    mt5_login_fail.login_ok = False
    assert (
        "login failed" in probe_mod.probe_terminal_state(terminal_exe="", reauth=True, mt5_mod=mt5_login_fail)["error"]
    )
    assert mt5_login_fail.shutdown_calls == 1

    mt5_login_ok = _FakeMt5()
    mt5_login_ok.init_results = [True]
    assert probe_mod.probe_terminal_state(terminal_exe="", reauth=True, mt5_mod=mt5_login_ok)["ok"] is True

    mt5_no_info = _FakeMt5()
    mt5_no_info.init_results = [True]
    mt5_no_info.acct_info = None
    assert "account_info returned None" in probe_mod.probe_terminal_state(terminal_exe="", mt5_mod=mt5_no_info)["error"]

    mt5_no_pos = _FakeMt5()
    mt5_no_pos.init_results = [True]
    mt5_no_pos.pos_total = None
    assert "positions_total" in probe_mod.probe_terminal_state(terminal_exe="", mt5_mod=mt5_no_pos)["error"]

    mt5_exc = _FakeMt5()
    mt5_exc.init_results = [True]
    mt5_exc.raise_on_info = True
    mt5_exc.raise_on_shutdown = True
    assert probe_mod.probe_terminal_state(terminal_exe="", mt5_mod=mt5_exc)["error"] == "RuntimeError"

    # 4. CLI main() + __main__ entrypoint
    monkeypatch.setattr(
        probe_mod, "probe_terminal_state", lambda **_k: {"ok": True, "positions_total": 0, "orders_total": 0}
    )
    assert probe_mod.main(["--terminal-exe", "x"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(probe_mod, "probe_terminal_state", lambda **_k: {"ok": False, "error": "bad"})
    assert probe_mod.main(["--terminal-exe", "x", "--reauth"]) == 1
    out = capsys.readouterr().out
    assert json.loads(out)["ok"] is False

    fake_mt5_mod = SimpleNamespace(
        initialize=lambda **_k: True,
        last_error=lambda: (0, ""),
        account_info=lambda: SimpleNamespace(login=1, trade_mode=0),
        positions_total=lambda: 0,
        orders_total=lambda: 0,
        shutdown=lambda: None,
    )
    monkeypatch.setitem(__import__("sys").modules, "MetaTrader5", fake_mt5_mod)
    monkeypatch.setattr("sys.argv", ["_mt5_probe", "--terminal-exe", "C:/MT5/terminal64.exe"])
    with pytest.raises(SystemExit) as sysexit:
        runpy.run_module("monika.infrastructure.brokers.ea_bridge._mt5_probe", run_name="__main__")
    assert sysexit.value.code == 0


def test_compiler_decode_lookup_stamp_and_compile_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # 1. Text decoder variants
    f_empty = tmp_path / "empty.txt"
    f_empty.write_bytes(b"")
    assert ecr_mod.decode_mql5_text_file(f_empty) == ""
    f_be = tmp_path / "be.txt"
    f_be.write_bytes(b"\xfe\xff" + "hello".encode("utf-16-be"))
    assert ecr_mod.decode_mql5_text_file(f_be) == "hello"
    f_nul = tmp_path / "nul.txt"
    f_nul.write_bytes("Result: 0 errors".encode("utf-16-le"))
    assert "0 errors" in ecr_mod.decode_mql5_text_file(f_nul)
    f_utf8 = tmp_path / "u8.txt"
    f_utf8.write_text("utf8 ok", encoding="utf-8-sig")
    assert ecr_mod.decode_mql5_text_file(f_utf8) == "utf8 ok"

    # 2. Missing source & wrong suffix & stamp helpers
    monkeypatch.setattr(ecr_mod, "PACKAGE_ROOT", tmp_path / "no_pkg")
    monkeypatch.setattr(ecr_mod, "get_repo_root", lambda: tmp_path / "no_repo")
    assert ecr_mod.find_default_ea_source(tmp_path / "missing.mq5") is None
    assert ecr_mod.compile_mql5_source(source_path=tmp_path / "missing.mq5").compiled is False

    # Cover default source loop returning None when no built-in candidates exist
    orig_is_file = Path.is_file
    monkeypatch.setattr(Path, "is_file", lambda _s: False)
    assert ecr_mod.find_default_ea_source(None) is None
    monkeypatch.setattr(Path, "is_file", orig_is_file)

    bad_ext = tmp_path / "EA.txt"
    bad_ext.write_text("hi", encoding="utf-8")
    assert ".mq5" in ecr_mod.compile_mql5_source(source_path=bad_ext).message

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path / "data_dir"))
    assert "ea_compile_stamp.json" in str(ecr_mod._default_stamp_path())
    bad_stamp = tmp_path / "bad_stamp.json"
    bad_stamp.write_text("{corrupt", encoding="utf-8")
    assert ecr_mod._read_compile_stamp(bad_stamp) == {}
    list_stamp = tmp_path / "list_stamp.json"
    list_stamp.write_text("[1, 2]", encoding="utf-8")
    assert ecr_mod._read_compile_stamp(list_stamp) == {}

    def _fail_rep(_s: str | Path, _d: str | Path) -> None:
        raise OSError("restore fail")

    monkeypatch.setattr(ecr_mod.os, "replace", _fail_rep)
    with pytest.raises(OSError, match="restore fail"):
        ecr_mod._atomic_restore_bytes(tmp_path / "r.ex5", b"abc")
    monkeypatch.undo()

    # 3. find_metaeditor_binary paths
    monkeypatch.delenv("MT5_PATH", raising=False)
    monkeypatch.setattr("shutil.which", lambda _cmd: None)
    orig_exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self: self.parent == (tmp_path / "mt5_inst"))
    mt5_inst = tmp_path / "mt5_inst"
    mt5_inst.mkdir()
    med_in_dir = mt5_inst / "MetaEditor64.exe"
    med_in_dir.write_bytes(b"ME")
    assert ecr_mod.find_metaeditor_binary(mt5_path=str(mt5_inst / "terminal64.exe")) == med_in_dir
    assert ecr_mod.find_metaeditor_binary(install_dirs=(mt5_inst,)) == med_in_dir
    monkeypatch.setattr(Path, "exists", lambda self: False)
    assert ecr_mod.find_metaeditor_binary() is None
    which_ed = tmp_path / "which_dir" / "metaeditor64.exe"
    which_ed.parent.mkdir()
    which_ed.write_bytes(b"ME")
    monkeypatch.setattr(Path, "exists", orig_exists)
    monkeypatch.setattr("shutil.which", lambda cmd: str(which_ed) if cmd == "metaeditor64.exe" else None)
    assert ecr_mod.find_metaeditor_binary(mt5_path="") == which_ed

    # 4. Stamp match & git mtime slack & packaged skip & compile success/error restoration
    src_mq5 = tmp_path / "MyTestEA.mq5"
    src_mq5.write_text("// v1", encoding="utf-8")
    dst_ex5 = tmp_path / "MyTestEA.ex5"
    dst_ex5.write_bytes(b"EX5_V1")
    stamp = tmp_path / "stamp.json"

    # Seed stamp automatically from clean mtime slack
    ecr_mod.os.utime(src_mq5, (time.time() - 5, time.time() - 5))
    res_mtime_skip = ecr_mod.compile_mql5_source(source_path=src_mq5, stamp_path=stamp)
    assert res_mtime_skip.skipped_up_to_date is True and stamp.is_file()
    # Second call hits SHA stamp fast-path
    res_stamp_skip = ecr_mod.compile_mql5_source(source_path=src_mq5, stamp_path=stamp)
    assert res_stamp_skip.skipped_up_to_date is True and "stamp match" in res_stamp_skip.message

    # Packaged runtime skips compile when source updated without force
    src_mq5.write_text("// v2", encoding="utf-8")
    monkeypatch.setattr(ecr_mod, "is_packaged_runtime", lambda: True)
    res_pkg = ecr_mod.compile_mql5_source(source_path=src_mq5, stamp_path=stamp)
    assert res_pkg.skipped_up_to_date is True and "Packaged runtime" in res_pkg.message
    monkeypatch.setattr(ecr_mod, "is_packaged_runtime", lambda: False)

    # Missing compiler fails closed cleanly
    missing_ed = tmp_path / "no_editor.exe"
    res_no_ed = ecr_mod.compile_mql5_source(source_path=src_mq5, stamp_path=stamp, editor_override=missing_ed)
    assert res_no_ed.compiled is False and "metaeditor64.exe not found" in res_no_ed.message

    # Compile error restores prior .ex5 bytes cleanly; missing prior .ex5 removes output on failure
    fake_ed = tmp_path / "FakeMetaEditor64.exe"
    fake_ed.write_bytes(b"MZ")

    def fake_subproc_err_compile(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[bytes]:
        log_arg = next(c[5:] for c in cmd if c.startswith("/log:"))
        Path(log_arg).write_bytes("Result: 1 errors, 0 warnings".encode("utf-16-le"))
        return subprocess.CompletedProcess(cmd, 1, b"", b"")

    monkeypatch.setattr(ecr_mod.subprocess, "run", fake_subproc_err_compile)
    res_err_restore = ecr_mod.compile_mql5_source(
        source_path=src_mq5, force=True, stamp_path=stamp, editor_override=fake_ed
    )
    assert res_err_restore.compiled is False
    assert dst_ex5.read_bytes() == b"EX5_V1"

    dst_ex5.unlink()
    res_err_no_prior = ecr_mod.compile_mql5_source(
        source_path=src_mq5, force=True, stamp_path=stamp, editor_override=fake_ed
    )
    assert res_err_no_prior.compiled is False and not dst_ex5.exists()

    # Exception in subprocess restores prior .ex5 cleanly & also handles prior None cleanly
    dst_ex5.write_bytes(b"EX5_PRIOR")
    monkeypatch.setattr(
        ecr_mod.subprocess, "run", lambda *_a, **_k: (_ for _ in ()).throw(subprocess.TimeoutExpired("ed", 60))
    )
    res_timeout = ecr_mod.compile_mql5_source(
        source_path=src_mq5, force=True, stamp_path=stamp, editor_override=fake_ed
    )
    assert res_timeout.compiled is False and dst_ex5.read_bytes() == b"EX5_PRIOR"
    dst_ex5.unlink()
    res_timeout_np = ecr_mod.compile_mql5_source(
        source_path=src_mq5, force=True, stamp_path=stamp, editor_override=fake_ed
    )
    assert res_timeout_np.compiled is False and not dst_ex5.exists()

    # shutil.which returning non-existent path falls through cleanly
    monkeypatch.setattr(Path, "exists", lambda self: False)
    monkeypatch.setattr("shutil.which", lambda _cmd: str(tmp_path / "ghost_editor.exe"))
    assert ecr_mod.find_metaeditor_binary() is None
    monkeypatch.setattr(Path, "exists", orig_exists)

    # Successful compile via stdout fallback when log absent & with UTF-16 log
    def fake_subproc_ok_stdout(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[bytes]:
        dst_ex5.write_bytes(b"EX5_V2")
        return subprocess.CompletedProcess(cmd, 0, b"Result: 0 errors, 0 warnings", b"")

    monkeypatch.setattr(ecr_mod.subprocess, "run", fake_subproc_ok_stdout)
    res_ok = ecr_mod.compile_mql5_source(source_path=src_mq5, force=True, stamp_path=stamp, editor_override=fake_ed)
    assert res_ok.compiled is True and res_ok.binary_sha256 == ecr_mod.compute_file_sha256(dst_ex5)


def test_process_probe_shutdown_and_safe_restart_branches(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    term_dir = tmp_path / "FBS"
    term_dir.mkdir()
    term_exe = term_dir / "terminal64.exe"
    term_exe.write_bytes(b"MZ")
    hb_file = tmp_path / EA_HEARTBEAT_FILENAME

    # 1. find_running_terminal_processes branches
    class _Proc:
        def __init__(
            self, pid: int, exe: str, cmd: list[str] | Exception, cwd: str | Exception, name: str = "terminal64.exe"
        ) -> None:
            self.pid = pid
            self.info = {"pid": pid, "name": name, "exe": exe}
            self._exe = exe
            self._cmd = cmd
            self._cwd = cwd

        def exe(self) -> str:
            return self._exe

        def cmdline(self) -> list[str]:
            if isinstance(self._cmd, Exception):
                raise self._cmd
            return self._cmd

        def cwd(self) -> str:
            if isinstance(self._cwd, Exception):
                raise self._cwd
            return self._cwd

        def terminate(self) -> None:
            return None

    class _AccessProc(_Proc):
        def exe(self) -> str:
            raise psutil.AccessDenied(self.pid)

    class _NoSuchProc(_Proc):
        def exe(self) -> str:
            raise psutil.NoSuchProcess(self.pid)

    monkeypatch.setattr(
        ecr_mod.psutil,
        "process_iter",
        lambda _attrs: [
            _NoSuchProc(1, "", [], ""),
            _AccessProc(2, "", [], "", "other.exe"),
            _Proc(3, str(tmp_path / "other.exe"), [], ""),
        ],
    )
    procs, _, _, err = ecr_mod.find_running_terminal_processes(term_exe)
    assert procs == [] and err is None

    monkeypatch.setattr(ecr_mod.psutil, "process_iter", lambda _attrs: [_AccessProc(2, "", [], "", "terminal64.exe")])
    assert ecr_mod.find_running_terminal_processes(term_exe)[3] == "process_access_denied"

    monkeypatch.setattr(
        ecr_mod.psutil, "process_iter", lambda _attrs: [_Proc(4, str(term_exe), psutil.AccessDenied(4), str(term_dir))]
    )
    assert ecr_mod.find_running_terminal_processes(term_exe)[3] == "process_access_denied"

    monkeypatch.setattr(
        ecr_mod.psutil,
        "process_iter",
        lambda _attrs: [
            _Proc(5, str(term_exe), [], psutil.AccessDenied(5)),
            _Proc(6, str(term_exe), [str(term_exe)], str(term_dir)),
        ],
    )
    procs_ok, cmd_ok, cwd_ok, err_ok = ecr_mod.find_running_terminal_processes(term_exe)
    assert len(procs_ok) == 2 and cmd_ok == [str(term_exe)] and cwd_ok == str(term_dir) and err_ok is None

    # 2. probe_terminal_exposure_isolated branches
    monkeypatch.setattr(
        ecr_mod.subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 1, "", "stderr bad")
    )
    assert ecr_mod.probe_terminal_exposure_isolated(term_exe)["error"] == "stderr bad"
    monkeypatch.setattr(ecr_mod.subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 0, "[1, 2]", ""))
    assert "invalid probe JSON" in ecr_mod.probe_terminal_exposure_isolated(term_exe)["error"]
    monkeypatch.setattr(
        ecr_mod.subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 0, '{"ok": true}', "")
    )
    assert ecr_mod.probe_terminal_exposure_isolated(term_exe, reauth=True)["ok"] is True
    monkeypatch.setattr(ecr_mod.subprocess, "run", lambda *_a, **_k: (_ for _ in ()).throw(OSError("boom")))
    assert ecr_mod.probe_terminal_exposure_isolated(term_exe)["error"] == "boom"

    # 3. _send_graceful_wm_close Windows vs Linux paths
    p = _Proc(99, str(term_exe), [str(term_exe)], str(term_dir))
    monkeypatch.setattr(ecr_mod.platform, "system", lambda: "Windows")
    monkeypatch.setattr(ecr_mod.subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 0, b"", b""))
    monkeypatch.setattr(ecr_mod.psutil, "wait_procs", lambda ps, timeout=15.0: ([], ps))
    assert ecr_mod._send_graceful_wm_close([p]) is False
    monkeypatch.setattr(ecr_mod.platform, "system", lambda: "Linux")
    monkeypatch.setattr(ecr_mod.psutil, "wait_procs", lambda ps, timeout=15.0: (ps, []))
    assert ecr_mod._send_graceful_wm_close([p]) is True

    # 4. restart_mt5_terminal_safely branches
    hb_check = lambda: (True, True)
    monkeypatch.setattr(ecr_mod, "find_running_terminal_processes", lambda _e: ([], [], "", "process_access_denied"))
    assert (
        ecr_mod.restart_mt5_terminal_safely(terminal_exe=term_exe, check_heartbeat_fn=hb_check)[1]
        == "process_access_denied"
    )

    monkeypatch.setattr(ecr_mod, "find_running_terminal_processes", lambda _e: ([], [], "", None))
    assert (
        ecr_mod.restart_mt5_terminal_safely(terminal_exe=term_exe, check_heartbeat_fn=hb_check)[1]
        == "terminal_not_running"
    )

    monkeypatch.setattr(
        ecr_mod, "find_running_terminal_processes", lambda _e: ([p], [str(term_exe), "/portable"], str(term_dir), None)
    )
    assert (
        "broker_probe_failed"
        in ecr_mod.restart_mt5_terminal_safely(
            terminal_exe=term_exe,
            check_heartbeat_fn=hb_check,
            exposure_probe_fn=lambda _e, _r: {"ok": False, "error": "down"},
        )[1]
    )
    assert (
        ecr_mod.restart_mt5_terminal_safely(
            terminal_exe=term_exe,
            check_heartbeat_fn=hb_check,
            exposure_probe_fn=lambda _e, _r: {"ok": True, "positions_total": 1, "orders_total": 0},
        )[1]
        == "deferred_active_positions"
    )

    monkeypatch.setattr(ecr_mod, "_send_graceful_wm_close", lambda _ps, wait_timeout=15.0: False)
    assert (
        ecr_mod.restart_mt5_terminal_safely(
            terminal_exe=term_exe,
            check_heartbeat_fn=hb_check,
            exposure_probe_fn=lambda _e, _r: {"ok": True, "positions_total": 0, "orders_total": 0},
        )[1]
        == "graceful_shutdown_timeout"
    )

    # Full successful relaunch + fresh heartbeat verification & heartbeat timeout fallback
    popens: list[Any] = []
    monkeypatch.setattr(ecr_mod, "_send_graceful_wm_close", lambda _ps, wait_timeout=15.0: True)
    monkeypatch.setattr(ecr_mod.subprocess, "Popen", lambda cmd, **kw: popens.append((cmd, kw)))
    with monkeypatch.context() as mp:
        mp.setattr(ecr_mod.platform, "system", lambda: "Windows")
        mp.setattr(ecr_mod.shutil, "which", lambda _c: r"C:\Windows\explorer.exe")
        ecr_mod._launch_detached_terminal(term_exe, [str(term_exe)], str(term_dir))
        assert popens[-1][0] == [r"C:\Windows\explorer.exe", str(term_exe)]
        mp.setattr(ecr_mod.shutil, "which", lambda _c: None)
        ecr_mod._launch_detached_terminal(term_exe, [str(term_exe)], str(term_dir))
        assert popens[-1][0] == [str(term_exe)]

    hb_file.write_text(f"{int(time.time())}|magic={DEFAULT_EA_MAGIC}", encoding="utf-8")
    probe_results = [{"ok": True, "positions_total": 0, "orders_total": 0}, {"ok": False}, {"ok": True}]
    restarted, reason, alive, magic = ecr_mod.restart_mt5_terminal_safely(
        terminal_exe=term_exe,
        check_heartbeat_fn=hb_check,
        heartbeat_file_path=hb_file,
        exposure_probe_fn=lambda _e, _r: probe_results.pop(0) if probe_results else {"ok": True},
        poll_timeout_seconds=3.0,
        reauth_probe_delay_seconds=0.0,
        sleep_fn=lambda _s: None,
    )
    assert restarted is True and reason == "" and alive is True and magic is True
    assert popens[-1][0] == [str(term_exe), "/portable"]

    # Heartbeat never refreshes within poll deadline -> returns restarted_heartbeat_pending
    old_ts = time.time() - 100
    ecr_mod.os.utime(hb_file, (old_ts, old_ts))
    t_vals = iter([0.0, 0.0, 0.2, 0.4, 2.0, 5.0])
    with monkeypatch.context() as mp:
        mp.setattr(ecr_mod.time, "monotonic", lambda: next(t_vals, 10.0))
        restarted_p, reason_p, _, _ = ecr_mod.restart_mt5_terminal_safely(
            terminal_exe=term_exe,
            allow_with_open_positions=True,
            check_heartbeat_fn=lambda: (False, False),
            heartbeat_file_path=hb_file,
            exposure_probe_fn=lambda _e, _r: {"ok": True},
            poll_timeout_seconds=1.0,
            reauth_probe_delay_seconds=0.0,
            sleep_fn=lambda _s: None,
        )
        assert restarted_p is True and reason_p == "restarted_heartbeat_pending"

    # Restart without heartbeat_file_path & delayed process startup before reauth completes
    proc_polls = [[p], [], [p], [p]]
    orig_find = ecr_mod.find_running_terminal_processes
    monkeypatch.setattr(
        ecr_mod,
        "find_running_terminal_processes",
        lambda _e: (
            (proc_polls.pop(0) if proc_polls else [p]),
            [str(term_exe)],
            str(term_dir),
            None,
        ),
    )
    hb_states = [(False, False), (True, True)]
    restarted_no_hb, reason_no_hb, _, _ = ecr_mod.restart_mt5_terminal_safely(
        terminal_exe=term_exe,
        allow_with_open_positions=True,
        check_heartbeat_fn=lambda: hb_states.pop(0) if hb_states else (True, True),
        heartbeat_file_path=None,
        exposure_probe_fn=lambda _e, _r: {"ok": True},
        poll_timeout_seconds=3.0,
        reauth_probe_delay_seconds=0.0,
        sleep_fn=lambda _s: None,
    )
    assert restarted_no_hb is True and reason_no_hb == ""
    monkeypatch.setattr(ecr_mod, "find_running_terminal_processes", orig_find)


def test_adapter_sync_and_deploy_all_branches_and_cli_sync_ea(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    adapter = EaInstallerAdapter()
    terminals_root = tmp_path / "MetaQuotes" / "Terminal"
    install_dir = tmp_path / "FBS_MT5"
    install_dir.mkdir(parents=True)
    term_exe = install_dir / "terminal64.exe"
    term_exe.write_bytes(b"MZ")

    term_a = terminals_root / "TERM_A"
    (term_a / "MQL5" / "Experts").mkdir(parents=True)
    (term_a / "origin.txt").write_bytes(b"\xff\xfe" + str(install_dir).encode("utf-16-le"))

    term_noexe = terminals_root / "TERM_NOEXE"
    (term_noexe / "MQL5" / "Experts").mkdir(parents=True)

    src_mq5 = tmp_path / "repo" / "AIAgent_EA.mq5"
    src_mq5.parent.mkdir(parents=True)
    src_mq5.write_text("// ea v1", encoding="utf-8")
    src_ex5 = tmp_path / "repo" / EA_BINARY_FILENAME
    src_ex5.write_bytes(b"EX5_PAYLOAD_V1")

    common_dir = tmp_path / "common"
    common_dir.mkdir()
    (common_dir / EA_HEARTBEAT_FILENAME).write_text(f"{int(time.time())}|magic={DEFAULT_EA_MAGIC}", encoding="utf-8")

    # 1. Fail-closed compile abort stops deployment
    with monkeypatch.context() as mp:
        mp.setattr(
            adapter,
            "compile_ea_if_needed",
            lambda **_k: SimpleNamespace(
                compiled=False, skipped_up_to_date=False, output_binary=None, message="compile failed"
            ),
        )
        res_comp_err = adapter.sync_and_deploy_ea(source_path=src_mq5, search_root=terminals_root)
        assert res_comp_err.any_updated is False and res_comp_err.message == "compile failed"

    # Compile=True with valid compiled output & bundled_ea_path=None + terminal_not_running branch
    with monkeypatch.context() as mp:
        mp.setattr(
            adapter,
            "compile_ea_if_needed",
            lambda **_k: SimpleNamespace(
                compiled=True, skipped_up_to_date=False, output_binary=str(src_ex5), message="compiled"
            ),
        )
        mp.setattr(ea_mod, "restart_mt5_terminal_safely", lambda **_k: (False, "terminal_not_running", False, False))
        res_comp_deploy = adapter.sync_and_deploy_ea(
            source_path=src_mq5, search_root=terminals_root, compile_if_needed=True
        )
        assert res_comp_deploy.any_updated is True and res_comp_deploy.any_restarted is False

    # Sync with missing source_path (.mq5 absent) & stale .ex5
    src_ex5.write_bytes(b"EX5_MISSING_SRC")
    with monkeypatch.context() as mp:
        mp.setattr(ea_mod, "find_default_ea_source", lambda _o=None: None)
        res_nosrc = adapter.sync_and_deploy_ea(
            source_path=tmp_path / "absent.mq5",
            bundled_ea_path=src_ex5,
            search_root=terminals_root,
            compile_if_needed=False,
            auto_restart=False,
        )
        assert res_nosrc.any_updated is True

    # 2. Missing bundled ex5 & missing terminals
    with monkeypatch.context() as mp:
        mp.setattr(ea_mod, "find_bundled_ea_binary", lambda _o=None: None)
        res_no_bin = adapter.sync_and_deploy_ea(compile_if_needed=False, search_root=terminals_root)
        assert "not found" in res_no_bin.message

    res_no_terms = adapter.sync_and_deploy_ea(
        source_path=src_mq5, bundled_ea_path=src_ex5, search_root=tmp_path / "empty_terms", compile_if_needed=False
    )
    assert "No MetaTrader 5 terminal" in res_no_terms.message

    # 3. Real compile_ea_if_needed wrapper & multi-terminal deploy branches (restarted, pending, skipped, no_restart, idempotent)
    assert (
        adapter.compile_ea_if_needed(
            source_path=src_mq5, force=False, stamp_path=tmp_path / "st.json"
        ).skipped_up_to_date
        is True
    )

    src_ex5.write_bytes(b"EX5_PAYLOAD_V1")
    monkeypatch.setattr(ea_mod, "restart_mt5_terminal_safely", lambda **_k: (True, "", True, True))
    res_sync_ok = adapter.sync_and_deploy_ea(
        source_path=src_mq5,
        bundled_ea_path=src_ex5,
        search_root=terminals_root,
        common_files_dir=common_dir,
        compile_if_needed=False,
        auto_restart=True,
    )
    assert res_sync_ok.any_updated is True and res_sync_ok.any_restarted is True
    assert (term_a / "MQL5" / "Experts" / EA_BINARY_FILENAME).read_bytes() == b"EX5_PAYLOAD_V1"
    assert (term_a / "MQL5" / "Experts" / "AIAgent_EA.mq5").read_text(encoding="utf-8") == "// ea v1"

    # Second run is 100% idempotent (except if .mq5 updated independently)
    res_idem = adapter.sync_and_deploy_ea(
        source_path=src_mq5,
        bundled_ea_path=src_ex5,
        search_root=terminals_root,
        common_files_dir=common_dir,
        compile_if_needed=False,
        auto_restart=True,
    )
    assert res_idem.any_updated is False and res_idem.any_restarted is False

    # Update source .mq5 only without changing .ex5 -> mq5_updated=True
    src_mq5.write_text("// ea comment update", encoding="utf-8")
    res_src_only = adapter.sync_and_deploy_ea(
        source_path=src_mq5,
        bundled_ea_path=src_ex5,
        search_root=terminals_root,
        common_files_dir=common_dir,
        compile_if_needed=False,
    )
    assert res_src_only.any_updated is True and res_src_only.any_restarted is False

    # Cover auto_restart=False, pending, deferred, and install_ea failure branches
    src_ex5.write_bytes(b"EX5_PAYLOAD_V2")
    monkeypatch.setattr(
        ea_mod, "restart_mt5_terminal_safely", lambda **_k: (True, "restarted_heartbeat_pending", False, False)
    )
    res_pend = adapter.sync_and_deploy_ea(
        source_path=src_mq5,
        bundled_ea_path=src_ex5,
        search_root=terminals_root,
        common_files_dir=common_dir,
        compile_if_needed=False,
        auto_restart=True,
    )
    assert any("restarted_heartbeat_pending" in t.message for t in res_pend.terminals)

    src_ex5.write_bytes(b"EX5_PAYLOAD_V3")
    monkeypatch.setattr(
        ea_mod, "restart_mt5_terminal_safely", lambda **_k: (False, "deferred_active_positions", True, True)
    )
    res_def = adapter.sync_and_deploy_ea(
        source_path=src_mq5,
        bundled_ea_path=src_ex5,
        search_root=terminals_root,
        common_files_dir=common_dir,
        compile_if_needed=False,
        auto_restart=True,
    )
    assert any("deferred_active_positions" in t.message for t in res_def.terminals)

    src_ex5.write_bytes(b"EX5_PAYLOAD_V4")
    res_nors = adapter.sync_and_deploy_ea(
        source_path=src_mq5,
        bundled_ea_path=src_ex5,
        search_root=terminals_root,
        common_files_dir=common_dir,
        compile_if_needed=False,
        auto_restart=False,
    )
    assert res_nors.any_updated is True and res_nors.any_restarted is False

    src_ex5.write_bytes(b"EX5_PAYLOAD_V5")
    monkeypatch.setattr(
        adapter,
        "install_ea",
        lambda **_k: SimpleNamespace(
            installed=False, sha256="", ea_heartbeat_alive=False, ea_magic_match=False, message="disk err"
        ),
    )
    res_inst_fail = adapter.sync_and_deploy_ea(
        source_path=src_mq5,
        bundled_ea_path=src_ex5,
        search_root=terminals_root,
        common_files_dir=common_dir,
        compile_if_needed=False,
    )
    assert all(t.restart_skipped_reason == "install_failed" for t in res_inst_fail.terminals)
    monkeypatch.undo()

    # Cover CLI commands.__getattr__ & _cmd_sync_ea branches
    from monika.application.services import onboarding_wizard_service as ows_mod
    from monika.interfaces.cli import commands as cli_cmds, main as cli_main
    from monika.interfaces.cli.commands import inspect_ctrl

    assert callable(cli_cmds._cmd_sync_ea)
    assert callable(getattr(cli_main, "_cmd_sync_ea"))

    sync_payloads = [
        {
            "compile_result": {"compiled": True, "skipped_up_to_date": False, "message": "Compiled cleanly"},
            "terminals": [
                {
                    "data_dir": "D:/Term",
                    "ex5_updated": True,
                    "mq5_updated": True,
                    "restarted": True,
                    "restart_skipped_reason": "",
                    "message": "EA updated",
                }
            ],
            "any_updated": True,
            "any_restarted": True,
            "message": "EA sync completed cleanly",
        }
    ]
    monkeypatch.setattr(
        ows_mod.OnboardingWizardService, "sync_ea", staticmethod(lambda **_k: _async_val(sync_payloads[0]))
    )

    async def _run_cli() -> None:
        code_ok = await inspect_ctrl._cmd_sync_ea(SimpleNamespace(json=False, watch=False, pre_commit=False))
        assert code_ok == 0

        capsys.readouterr()
        code_json = await inspect_ctrl._cmd_sync_ea(SimpleNamespace(json=True, watch=False, pre_commit=False))
        assert code_json == 0
        assert json.loads(capsys.readouterr().out)["any_restarted"] is True

        # --pre-commit unavailable compiler -> 0; failed compile -> 1; compiled + unstaged ex5 -> 1; clean -> 0
        monkeypatch.setattr(
            ows_mod.OnboardingWizardService,
            "sync_ea",
            staticmethod(
                lambda **_k: _async_val(
                    {
                        "compile_result": {
                            "compiled": False,
                            "skipped_up_to_date": False,
                            "message": "metaeditor64.exe not found",
                        },
                        "terminals": [],
                    }
                )
            ),
        )
        assert await inspect_ctrl._cmd_sync_ea(SimpleNamespace(json=False, watch=False, pre_commit=True)) == 0

        monkeypatch.setattr(
            ows_mod.OnboardingWizardService,
            "sync_ea",
            staticmethod(
                lambda **_k: _async_val(
                    {
                        "compile_result": {"compiled": False, "skipped_up_to_date": False, "message": "syntax error"},
                        "terminals": [],
                    }
                )
            ),
        )
        assert await inspect_ctrl._cmd_sync_ea(SimpleNamespace(json=False, watch=False, pre_commit=True)) == 1

        monkeypatch.setattr(
            ows_mod.OnboardingWizardService,
            "sync_ea",
            staticmethod(
                lambda **_k: _async_val(
                    {
                        "compile_result": {"compiled": True, "skipped_up_to_date": False, "message": "ok"},
                        "terminals": [],
                    }
                )
            ),
        )
        with monkeypatch.context() as mp:
            mp.setattr(inspect_ctrl, "_check_unstaged_ex5_after_pre_commit", lambda: True)
            assert await inspect_ctrl._cmd_sync_ea(SimpleNamespace(json=False, watch=False, pre_commit=True)) == 1
            mp.setattr(inspect_ctrl, "_check_unstaged_ex5_after_pre_commit", lambda: False)
            assert await inspect_ctrl._cmd_sync_ea(SimpleNamespace(json=False, watch=False, pre_commit=True)) == 0

        # Non-compile failure without compile_result dict & skipping non-dict terminal items
        monkeypatch.setattr(
            ows_mod.OnboardingWizardService,
            "sync_ea",
            staticmethod(
                lambda **_k: _async_val({"compile_result": None, "terminals": ["bad_entry"], "message": "no bin"})
            ),
        )
        assert await inspect_ctrl._cmd_sync_ea(SimpleNamespace(json=False, watch=False, pre_commit=False)) == 0

        # --watch loop via injectable sleeper + max_watch_iterations (unchanged then changed) & stop_event
        fake_repo = tmp_path / "watch_repo"
        w_mq5 = fake_repo / "src" / "monika" / "infrastructure" / "brokers" / "ea_bridge" / "AIAgent_EA.mq5"
        w_mq5.parent.mkdir(parents=True)
        w_mq5.write_text("// init", encoding="utf-8")
        monkeypatch.setattr("monika.core.paths.get_repo_root", lambda: fake_repo)
        monkeypatch.setattr("monika.core.paths.is_packaged_runtime", lambda: False)

        tick_count = {"n": 0}

        async def fake_sleep(_s: float) -> None:
            tick_count["n"] += 1
            if tick_count["n"] >= 2:
                w_mq5.write_text("// changed", encoding="utf-8")
                ecr_mod.os.utime(w_mq5, (time.time() + 10, time.time() + 10))

        ev = asyncio.Event()
        assert (
            await inspect_ctrl._cmd_sync_ea(
                SimpleNamespace(json=False, watch=True, interval=0.5, pre_commit=False),
                max_watch_iterations=2,
                stop_event=ev,
                sleep_fn=fake_sleep,
            )
            == 0
        )
        ev.set()
        assert (
            await inspect_ctrl._cmd_sync_ea(
                SimpleNamespace(json=True, watch=True, interval=0.5, pre_commit=False),
                max_watch_iterations=1,
                stop_event=ev,
                sleep_fn=fake_sleep,
            )
            == 0
        )

    asyncio.run(_run_cli())

    # Direct _check_unstaged_ex5_after_pre_commit unit branches
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 0, " M file.ex5\n", ""))
    assert inspect_ctrl._check_unstaged_ex5_after_pre_commit() is True
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: subprocess.CompletedProcess([], 0, "M  file.ex5\n", ""))
    assert inspect_ctrl._check_unstaged_ex5_after_pre_commit() is False
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: (_ for _ in ()).throw(OSError("no git")))
    assert inspect_ctrl._check_unstaged_ex5_after_pre_commit() is False


async def _async_val(val: Any) -> Any:
    return val
