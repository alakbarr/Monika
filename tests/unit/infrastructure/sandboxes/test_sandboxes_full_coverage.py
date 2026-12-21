"""Full statement and branch coverage tests for infrastructure.sandboxes."""

from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.infrastructure.sandboxes import (
    BaseTerminalBackend,
    DockerTerminalBackend,
    PtyBridgeManager,
    PtyQueryResponder,
    PtySession,
    get_pty_bridge_manager,
)
import monika.infrastructure.sandboxes.docker_backend as db_mod
import monika.infrastructure.sandboxes.win32_job as win32_mod


def test_base_terminal_backend_abstract_methods() -> None:
    class _SuperBackend(BaseTerminalBackend):
        def execute(self, cmd, cwd=None, timeout=60.0, env=None):
            return super().execute(cmd, cwd=cwd, timeout=timeout, env=env)

        def read_file(self, path, offset=0, limit=-1):
            return super().read_file(path, offset=offset, limit=limit)

        def write_file(self, path, content, append=False):
            return super().write_file(path, content, append=append)

        def is_alive(self):
            return super().is_alive()

        def close(self):
            return super().close()

    b = _SuperBackend()
    assert b.execute("echo") is None
    assert b.read_file("a") is None
    assert b.write_file("a", "b") is None
    assert b.is_alive() is None
    assert b.close() is None


def test_pty_query_responder_branches() -> None:
    qr = PtyQueryResponder()
    assert qr.process_output(b"") == []
    assert qr.process_output("hello world") == []

    # Split ESC sequence across chunks + middle non-matched span before matched span
    assert qr.process_output(b"abc\x1b[6") == []
    replies = qr.process_output(b"n trailing")
    assert replies == [b"\x1b[1;1R"]
    assert qr.process_output(b"prefix \x1b[5n") == [b"\x1b[0n"]

    clean, resps = qr.filter_and_respond(b"\x1b[5n")
    assert clean == b"\x1b[5n"
    assert resps == [b"\x1b[0n"]

    assert PtyQueryResponder.scan_and_reply("") is None
    assert PtyQueryResponder.scan_and_reply("plain text") is None
    assert PtyQueryResponder.scan_and_reply("\x1b[18t") == "\x1b[8;24;80t"


def test_win32_job_windows_and_non_windows_branches(tmp_path: Path) -> None:
    if win32_mod._IS_WINDOWS:
        # 1. Windows mocked kernel32 / ntdll branches
        fake_proc = MagicMock()
        fake_proc._handle = 999
        fake_proc.kill = MagicMock(side_effect=RuntimeError("kill fail"))

        with (
            patch.object(win32_mod._kernel32, "CreateJobObjectW", return_value=0),
        ):
            assert win32_mod.create_confined_job_object() is None

        with (
            patch.object(win32_mod._kernel32, "CreateJobObjectW", return_value=123),
            patch.object(win32_mod._kernel32, "SetInformationJobObject", return_value=0),
            patch.object(win32_mod._kernel32, "CloseHandle") as mock_close,
        ):
            assert win32_mod.create_confined_job_object(memory_limit_bytes=1024, active_process_limit=2) is None
            mock_close.assert_called_once()

        with patch.object(win32_mod._kernel32, "CreateJobObjectW", side_effect=OSError("boom")):
            assert win32_mod.create_confined_job_object() is None

        with (
            patch.object(win32_mod._kernel32, "CreateJobObjectW", return_value=321),
            patch.object(win32_mod._kernel32, "SetInformationJobObject", return_value=1),
        ):
            assert win32_mod.create_confined_job_object(memory_limit_bytes=None, active_process_limit=None) == 321

        assert win32_mod.assign_process_to_job(None, fake_proc) is False
        assert win32_mod.assign_process_to_job(123, MagicMock(spec=[])) is False
        with patch.object(win32_mod._kernel32, "AssignProcessToJobObject", side_effect=OSError("assign fail")):
            assert win32_mod.assign_process_to_job(123, fake_proc) is False

        assert win32_mod.resume_process(MagicMock(spec=[])) is False
        with patch.object(win32_mod._ntdll, "NtResumeProcess", return_value=0):
            assert win32_mod.resume_process(fake_proc) is True
        with patch.object(win32_mod._ntdll, "NtResumeProcess", side_effect=OSError("resume fail")):
            assert win32_mod.resume_process(fake_proc) is False

        win32_mod.terminate_and_close_job(None)
        with (
            patch.object(win32_mod._kernel32, "TerminateJobObject", side_effect=OSError("term fail")),
            patch.object(win32_mod._kernel32, "CloseHandle", side_effect=OSError("close fail")),
        ):
            win32_mod.terminate_and_close_job(123)

        # spawn_in_confined_job: text=True without encoding/errors, create_confined_job_object None, resume False with h_job None
        with (
            patch("subprocess.Popen", return_value=fake_proc) as mock_popen,
            patch.object(win32_mod, "create_confined_job_object", return_value=555),
            patch.object(win32_mod, "assign_process_to_job", return_value=False),
            patch.object(win32_mod, "terminate_and_close_job") as mock_term,
            patch.object(win32_mod, "resume_process", return_value=True),
        ):
            proc, job = win32_mod.spawn_in_confined_job(
                ["echo"],
                text=True,
                encoding="utf-8",
                errors="replace",
                pass_fds=(3,),
            )
            assert proc is fake_proc and job is None
            mock_term.assert_called_once_with(555)
            assert mock_popen.call_args.kwargs["encoding"] == "utf-8"

        with (
            patch("subprocess.Popen", return_value=fake_proc),
            patch.object(win32_mod, "create_confined_job_object", return_value=None),
            patch.object(win32_mod, "resume_process", return_value=False),
        ):
            with pytest.raises(RuntimeError, match="Failed to resume"):
                win32_mod.spawn_in_confined_job(["echo"], text=True)

        with (
            patch("subprocess.Popen", return_value=fake_proc),
            patch.object(win32_mod, "create_confined_job_object", return_value=777),
            patch.object(win32_mod, "assign_process_to_job", return_value=True),
            patch.object(win32_mod, "resume_process", return_value=False),
            patch.object(win32_mod, "terminate_and_close_job") as mock_term2,
        ):
            with pytest.raises(RuntimeError, match="Failed to resume"):
                win32_mod.spawn_in_confined_job(["echo"])
            mock_term2.assert_called_once_with(777)

        with (
            patch.object(win32_mod._kernel32, "CreateJobObjectW", return_value=777),
            patch.object(win32_mod._kernel32, "OpenProcess", return_value=0),
        ):
            assert win32_mod.assign_existing_pid_with_priority(1234) is None

        assert win32_mod.assign_existing_pid_with_priority(0) is None
        assert win32_mod.assign_existing_pid_with_priority(True) is None

        with (
            patch.object(win32_mod._kernel32, "OpenProcess", return_value=88),
            patch.object(win32_mod._kernel32, "SetPriorityClass", side_effect=OSError("prio fail")),
            patch.object(win32_mod, "create_confined_job_object", return_value=None),
            patch.object(win32_mod._kernel32, "CloseHandle", side_effect=OSError("close fail")),
        ):
            assert win32_mod.assign_existing_pid_with_priority(1234) is None

        with (
            patch.object(win32_mod._kernel32, "OpenProcess", return_value=88),
            patch.object(win32_mod._kernel32, "SetPriorityClass", return_value=1),
            patch.object(win32_mod, "create_confined_job_object", return_value=99),
            patch.object(win32_mod._kernel32, "AssignProcessToJobObject", side_effect=OSError("assign fail")),
            patch.object(win32_mod._kernel32, "CloseHandle", side_effect=OSError("close fail")),
        ):
            assert win32_mod.assign_existing_pid_with_priority(1234) is None

        with (
            patch.object(win32_mod._kernel32, "OpenProcess", return_value=88),
            patch.object(win32_mod._kernel32, "SetPriorityClass", return_value=1),
            patch.object(win32_mod, "create_confined_job_object", return_value=99),
            patch.object(win32_mod._kernel32, "AssignProcessToJobObject", return_value=0),
            patch.object(win32_mod._kernel32, "CloseHandle"),
        ):
            assert win32_mod.assign_existing_pid_with_priority(1234) is None

        with (
            patch.object(win32_mod._kernel32, "OpenProcess", return_value=88),
            patch.object(win32_mod._kernel32, "SetPriorityClass", return_value=1),
            patch.object(win32_mod, "create_confined_job_object", return_value=99),
            patch.object(win32_mod._kernel32, "AssignProcessToJobObject", return_value=1),
            patch.object(win32_mod._kernel32, "CloseHandle"),
        ):
            assert win32_mod.assign_existing_pid_with_priority(1234) == 99

        with patch.object(win32_mod._kernel32, "OpenProcess", side_effect=RuntimeError("unexpected")):
            assert win32_mod.assign_existing_pid_with_priority(1234) is None

    # _apply_linux_nice, terminate_process_group, kill_process_tree, track_and_confine_new_children, release_confined_processes
    with patch.object(win32_mod.os, "nice", None, create=True):
        assert win32_mod._apply_linux_nice() is False
    with patch.object(win32_mod.os, "nice", MagicMock(return_value=10), create=True):
        assert win32_mod._apply_linux_nice(5) is True
    with patch.object(win32_mod.os, "nice", MagicMock(side_effect=OSError("nope")), create=True):
        assert win32_mod._apply_linux_nice(5) is False

    assert win32_mod.terminate_process_group(None) is False
    assert win32_mod.terminate_process_group(True) is False
    with (
        patch.object(win32_mod.os, "getpgid", None, create=True),
        patch.object(win32_mod.os, "killpg", None, create=True),
    ):
        assert win32_mod.terminate_process_group(123) is False  # Windows has no os.getpgid/killpg
    with (
        patch.object(win32_mod.os, "getpgid", MagicMock(return_value=123), create=True),
        patch.object(win32_mod.os, "getpgrp", MagicMock(return_value=999), create=True),
        patch.object(win32_mod.os, "killpg", MagicMock(), create=True) as mock_kpg,
    ):
        assert win32_mod.terminate_process_group(123) is True
        mock_kpg.assert_called_once()
    with (
        patch.object(win32_mod.os, "getpgid", MagicMock(return_value=123), create=True),
        patch.object(win32_mod.os, "getpgrp", MagicMock(return_value=123), create=True),
        patch.object(win32_mod.os, "killpg", MagicMock(), create=True) as mock_kpg_self,
    ):
        assert win32_mod.terminate_process_group(123) is False
        mock_kpg_self.assert_not_called()
    with (
        patch.object(win32_mod.os, "getpgid", MagicMock(side_effect=OSError("no pgid")), create=True),
        patch.object(win32_mod.os, "killpg", MagicMock(), create=True),
    ):
        assert win32_mod.terminate_process_group(123) is False
    with (
        patch.object(win32_mod.os, "getpgid", MagicMock(return_value=True), create=True),
        patch.object(win32_mod.os, "killpg", MagicMock(), create=True),
    ):
        assert win32_mod.terminate_process_group(123) is False
    with (
        patch.object(win32_mod.os, "getpgid", MagicMock(return_value=0), create=True),
        patch.object(win32_mod.os, "killpg", MagicMock(), create=True) as mock_kpg_zero,
    ):
        assert win32_mod.terminate_process_group(20) is False
        mock_kpg_zero.assert_not_called()

    assert win32_mod.kill_process_tree(None) is False
    assert win32_mod.kill_process_tree(True) is False

    class _NoSuchP(Exception):
        pass

    class _AccessDen(Exception):
        pass

    c_gone = MagicMock(kill=MagicMock(side_effect=_NoSuchP("gone")))
    p_ok = MagicMock(children=MagicMock(return_value=[c_gone]), kill=MagicMock())
    fake_psutil = MagicMock(NoSuchProcess=_NoSuchP, AccessDenied=_AccessDen, Process=MagicMock(return_value=p_ok))
    with patch.dict(sys.modules, {"psutil": fake_psutil}):
        assert win32_mod.kill_process_tree(555) is True
        fake_psutil.Process.side_effect = _NoSuchP("missing")
        assert win32_mod.kill_process_tree(556) is True
        fake_psutil.Process.side_effect = RuntimeError("psutil err")
        if win32_mod._IS_WINDOWS:
            with patch.object(win32_mod.subprocess, "run", return_value=MagicMock(returncode=0)):
                assert win32_mod.kill_process_tree(557) is True
            with patch.object(win32_mod.subprocess, "run", side_effect=OSError("taskkill err")):
                assert win32_mod.kill_process_tree(558) is False
        else:
            with patch.object(win32_mod, "terminate_process_group", return_value=True):
                assert win32_mod.kill_process_tree(557) is True
            with (
                patch.object(win32_mod, "terminate_process_group", return_value=False),
                patch.object(win32_mod.os, "kill", side_effect=OSError("kill err")),
            ):
                assert win32_mod.kill_process_tree(558) is False

    with patch.dict(sys.modules, {"psutil": None}):
        if win32_mod._IS_WINDOWS:
            with patch.object(win32_mod.subprocess, "run", return_value=MagicMock(returncode=0)):
                assert win32_mod.kill_process_tree(559) is True
        else:
            with patch.object(win32_mod, "terminate_process_group", return_value=True):
                assert win32_mod.kill_process_tree(559) is True

    with patch.dict(
        sys.modules,
        {
            "psutil": MagicMock(
                Process=MagicMock(return_value=MagicMock(children=MagicMock(return_value=[MagicMock(pid=7001)])))
            )
        },
    ):
        assert win32_mod.snapshot_child_pids() == {7001}
    with patch.dict(sys.modules, {"psutil": None}):
        assert win32_mod.snapshot_child_pids() == set()

    with patch.object(win32_mod, "snapshot_child_pids", return_value={1}):
        assert win32_mod.track_and_confine_new_children({1}) == (None, [])
    with (
        patch.object(win32_mod, "snapshot_child_pids", return_value={1, 200}),
        patch.object(win32_mod, "assign_existing_pid_with_priority", return_value=444),
    ):
        expected_job = 444 if win32_mod._IS_WINDOWS else None
        assert win32_mod.track_and_confine_new_children({1}) == (expected_job, [200])

    with (
        patch.object(win32_mod, "terminate_and_close_job") as mock_tc,
        patch.object(win32_mod, "kill_process_tree") as mock_kp,
    ):
        win32_mod.release_confined_processes(None, [])
        mock_tc.assert_not_called()
        win32_mod.release_confined_processes(444, [200])
        mock_tc.assert_called_once_with(444)
        mock_kp.assert_called_once_with(200)

    # 2. Non-Windows module branch via sys.platform="linux" reload & restore
    with patch.object(sys, "platform", "linux"):
        reloaded = importlib.reload(win32_mod)
        assert reloaded.create_confined_job_object() is None
        assert reloaded.assign_process_to_job(1, fake_proc) is False
        assert reloaded.resume_process(fake_proc) is True
        assert reloaded.assign_existing_pid_with_priority(123) is None
        reloaded.terminate_and_close_job(1)
        with patch("subprocess.Popen", return_value=fake_proc):
            p_linux, j_linux = reloaded.spawn_in_confined_job(["echo"])
            assert p_linux is fake_proc and j_linux is None
        with (
            patch.dict(sys.modules, {"psutil": None}),
            patch.object(reloaded, "terminate_process_group", return_value=True),
        ):
            assert reloaded.kill_process_tree(777) is True
        with (
            patch.dict(sys.modules, {"psutil": None}),
            patch.object(reloaded, "terminate_process_group", return_value=False),
            patch.object(reloaded.os, "kill") as mock_ok,
        ):
            assert reloaded.kill_process_tree(778) is True
            mock_ok.assert_called_once()
        with (
            patch.object(reloaded, "snapshot_child_pids", return_value={1, 202}),
            patch.object(reloaded.os, "PRIO_PROCESS", 0, create=True),
            patch.object(reloaded.os, "setpriority", MagicMock(), create=True) as mock_sp,
        ):
            assert reloaded.track_and_confine_new_children({1}) == (None, [202])
            mock_sp.assert_called_once_with(0, 202, 10)
        with (
            patch.object(reloaded, "snapshot_child_pids", return_value={1, 203}),
            patch.object(reloaded.os, "PRIO_PROCESS", 0, create=True),
            patch.object(reloaded.os, "setpriority", MagicMock(side_effect=OSError("nope")), create=True),
        ):
            assert reloaded.track_and_confine_new_children({1}) == (None, [203])
        with (
            patch.object(reloaded, "snapshot_child_pids", return_value={1, 204}),
            patch.object(reloaded.os, "setpriority", None, create=True),
        ):
            assert reloaded.track_and_confine_new_children({1}) == (None, [204])
    importlib.reload(win32_mod)


@pytest.mark.asyncio
async def test_docker_backend_full_coverage() -> None:
    assert db_mod._sanitize_container_env({"BAD KEY": "1", "SECRET_TOKEN": "x", "MY_SAFE_VAR": "ok"}) == {
        "MY_SAFE_VAR": "ok"
    }

    # _validate_token & _normalize_container_path guard branches
    with pytest.raises(ValueError):
        db_mod._validate_token("-bad", db_mod._SAFE_SESSION_RE, "session")
    with pytest.raises(ValueError):
        db_mod._normalize_container_path("")
    with pytest.raises(ValueError):
        db_mod._normalize_container_path("-flag")
    assert db_mod._normalize_container_path("rel/file.txt") == "/work/rel/file.txt"
    with pytest.raises(ValueError):
        db_mod._normalize_container_path("/work/../etc/passwd")
    with pytest.raises(ValueError):
        db_mod._normalize_container_path("/etc/passwd", require_writable_root=True)

    # _read_bounded_stream None and truncation (both mid-chunk and full-buf across multiple read calls)
    assert await db_mod._read_bounded_stream(None) == ""
    sr = MagicMock()
    sr.read = AsyncMock(side_effect=[b"12345", b"6", b""])
    out_trunc = await db_mod._read_bounded_stream(sr, cap=4)
    assert "TRUNCATED" in out_trunc

    # Docker unavailable branches
    with patch("shutil.which", return_value=None):
        no_docker = DockerTerminalBackend()
    assert no_docker.is_available() is False
    assert no_docker.is_docker_available() is False
    assert await no_docker.aprobe_daemon() is False
    assert no_docker.is_alive() is False
    await no_docker._force_remove_container("x")
    no_docker.close()
    res_unavail = await no_docker.aexecute("echo hi")
    assert res_unavail.daemon_unavailable is True

    # Docker present
    with patch("shutil.which", return_value="/usr/bin/docker"):
        dk = DockerTerminalBackend(ephemeral=False)

    # is_docker_available / is_alive sync checks
    with patch("subprocess.run", return_value=MagicMock(returncode=0, stdout="true\n")):
        assert dk.is_docker_available() is True
        assert dk.is_alive() is True
    with patch("subprocess.run", side_effect=OSError("boom")):
        assert dk.is_docker_available() is False
    with (
        patch.object(dk, "is_docker_available", return_value=True),
        patch("subprocess.run", side_effect=OSError("inspect err")),
    ):
        assert dk.is_alive() is False

    # aprobe_daemon success, returncode already set on error, and timeout kills proc
    ok_probe_proc = MagicMock(returncode=0, wait=AsyncMock(return_value=0))
    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=ok_probe_proc)):
        assert await dk.aprobe_daemon() is True

    done_err_proc = MagicMock(returncode=1, wait=AsyncMock(side_effect=RuntimeError("wait fail")))
    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=done_err_proc)):
        assert await dk.aprobe_daemon() is False

    hung_proc = MagicMock()
    hung_proc.returncode = None
    hung_proc.wait = AsyncMock(side_effect=asyncio.TimeoutError())
    hung_proc.kill = MagicMock(side_effect=RuntimeError("kill fail"))
    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=hung_proc)):
        assert await dk.aprobe_daemon() is False

    # _force_remove_container error swallowed
    with patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=OSError("rm fail"))):
        await dk._force_remove_container("c1")

    # get_or_create_session_container: daemon down, cached ok, cached stale + launch fail, launch ok
    with patch.object(dk, "aprobe_daemon", AsyncMock(return_value=False)):
        assert await dk.get_or_create_session_container("s1") is None

    dk._active_containers["s1"] = "monika-sandbox-s1"
    insp_ok = MagicMock(returncode=0, communicate=AsyncMock(return_value=(b"true|none|true\n", b"")))
    with (
        patch.object(dk, "aprobe_daemon", AsyncMock(return_value=True)),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=insp_ok)),
    ):
        assert await dk.get_or_create_session_container("s1") == "monika-sandbox-s1"

    insp_bad = MagicMock(returncode=1, communicate=AsyncMock(return_value=(b"", b"")))
    launch_nonzero = MagicMock(returncode=1, communicate=AsyncMock(return_value=(b"", b"")))
    launch_err = MagicMock(returncode=1, communicate=AsyncMock(side_effect=RuntimeError("run boom")))
    with (
        patch.object(dk, "aprobe_daemon", AsyncMock(return_value=True)),
        patch(
            "asyncio.create_subprocess_exec",
            AsyncMock(
                side_effect=[insp_bad, MagicMock(communicate=AsyncMock(return_value=(b"", b""))), launch_nonzero]
            ),
        ),
    ):
        assert await dk.get_or_create_session_container("s1") is None

    with (
        patch.object(dk, "aprobe_daemon", AsyncMock(return_value=True)),
        patch(
            "asyncio.create_subprocess_exec",
            AsyncMock(side_effect=[MagicMock(communicate=AsyncMock(return_value=(b"", b""))), launch_err]),
        ),
    ):
        assert await dk.get_or_create_session_container("s1") is None

    launch_ok = MagicMock(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))
    rm_proc = MagicMock(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))
    with (
        patch.object(dk, "aprobe_daemon", AsyncMock(return_value=True)),
        patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=[rm_proc, launch_ok])),
    ):
        assert await dk.get_or_create_session_container("s1") == "monika-sandbox-s1"

    # aexecute: blocked command, persistent launch fail, persistent ok, ephemeral ok with cwd/env/stdin, timeout, generic exc
    blocked_res = await dk.aexecute("rm -rf /")
    assert blocked_res.blocked_by_guard is True

    with (
        patch.object(dk, "aprobe_daemon", AsyncMock(return_value=True)),
        patch.object(dk, "get_or_create_session_container", AsyncMock(return_value=None)),
    ):
        fail_launch = await dk.aexecute("echo 1")
        assert fail_launch.daemon_unavailable is True

    exec_proc = MagicMock()
    exec_proc.returncode = 0
    exec_proc.stdin = MagicMock(write=MagicMock(), drain=AsyncMock(), close=MagicMock())
    exec_proc.stdout = asyncio.StreamReader()
    exec_proc.stdout.feed_data(b"hello")
    exec_proc.stdout.feed_eof()
    exec_proc.stderr = asyncio.StreamReader()
    exec_proc.stderr.feed_eof()
    exec_proc.wait = AsyncMock(return_value=0)

    with (
        patch.object(dk, "aprobe_daemon", AsyncMock(return_value=True)),
        patch.object(dk, "get_or_create_session_container", AsyncMock(return_value="monika-sandbox-s1")),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=exec_proc)),
    ):
        res_pers = await dk.aexecute("echo hi", cwd="/work", env={"A": "1"}, stdin_data=b"in")
        assert res_pers.stdout == "hello"

    with patch("shutil.which", return_value="/usr/bin/docker"):
        eph = DockerTerminalBackend(ephemeral=True)
    exec_proc.stdout = asyncio.StreamReader()
    exec_proc.stdout.feed_eof()
    exec_proc.stderr = asyncio.StreamReader()
    exec_proc.stderr.feed_eof()
    with (
        patch.object(eph, "aprobe_daemon", AsyncMock(return_value=True)),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=exec_proc)),
    ):
        res_eph = await eph.aexecute("echo hi", cwd="/work", env={"A": "1"})
        assert res_eph.exit_code == 0

    # Timeout (persistent + ephemeral with finished proc) & generic error (when proc is None) in aexecute
    timeout_proc = MagicMock(
        returncode=None,
        stdout=None,
        stderr=None,
        wait=AsyncMock(side_effect=asyncio.TimeoutError()),
        kill=MagicMock(side_effect=RuntimeError("k")),
    )
    rm_proc = MagicMock(returncode=0, communicate=AsyncMock(return_value=(b"", b"")))
    with (
        patch.object(dk, "aprobe_daemon", AsyncMock(return_value=True)),
        patch.object(dk, "get_or_create_session_container", AsyncMock(return_value="c_to")),
        patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=[timeout_proc, rm_proc])),
    ):
        res_to = await dk.aexecute("sleep 10", timeout=0.1)
        assert res_to.is_timeout is True

    timeout_done_proc = MagicMock(
        returncode=0, stdout=None, stderr=None, wait=AsyncMock(side_effect=asyncio.TimeoutError())
    )
    with (
        patch.object(eph, "aprobe_daemon", AsyncMock(return_value=True)),
        patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=[timeout_done_proc, rm_proc])),
    ):
        res_to_eph = await eph.aexecute("sleep 10", timeout=0.1)
        assert res_to_eph.is_timeout is True

    # Generic exception before proc created + during wait after proc created
    with (
        patch.object(eph, "aprobe_daemon", AsyncMock(return_value=True)),
        patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=OSError("spawn fail"))),
    ):
        assert (await eph.aexecute("echo fail")).exit_code == -1

    err_proc = MagicMock(
        returncode=None,
        stdout=None,
        stderr=None,
        wait=AsyncMock(side_effect=OSError("boom")),
        kill=MagicMock(side_effect=RuntimeError("k2")),
    )
    with (
        patch.object(eph, "aprobe_daemon", AsyncMock(return_value=True)),
        patch("asyncio.create_subprocess_exec", AsyncMock(return_value=err_proc)),
    ):
        res_err = await eph.aexecute("echo fail")
        assert res_err.exit_code == -1

    # aread_file & awrite_file
    with pytest.raises(RuntimeError):
        await eph.aread_file("/work/a.txt")
    with pytest.raises(RuntimeError):
        await eph.awrite_file("/work/a.txt", "data")

    with patch.object(
        dk, "aexecute", AsyncMock(return_value=db_mod.DockerExecResult(stdout="abcdef", stderr="", exit_code=0))
    ):
        assert await dk.aread_file("/work/a.txt", offset=0, limit=-1) == "abcdef"
        assert await dk.aread_file("/work/a.txt", offset=1, limit=3) == "bcd"
    with patch.object(
        dk, "aexecute", AsyncMock(return_value=db_mod.DockerExecResult(stdout="", stderr="no file", exit_code=1))
    ):
        with pytest.raises(FileNotFoundError):
            await dk.aread_file("/work/missing.txt")

    with patch.object(
        dk, "aexecute", AsyncMock(return_value=db_mod.DockerExecResult(stdout="", stderr="", exit_code=0))
    ):
        assert await dk.awrite_file("/work/a.txt", "data", append=True) is True
    with patch.object(
        dk, "aexecute", AsyncMock(return_value=db_mod.DockerExecResult(stdout="", stderr="err", exit_code=1))
    ):
        assert await dk.awrite_file("/work/a.txt", "data") is False

    # Sync wrappers inside running event loop
    assert dk.execute("echo 1")[2] == -1
    with pytest.raises(RuntimeError, match="Use await aread_file"):
        dk.read_file("/work/a.txt")
    assert dk.write_file("/work/a.txt", "x") is False

    # aclose and sync close with subprocess error
    dk._active_containers["s1"] = "monika-sandbox-s1"
    with patch(
        "asyncio.create_subprocess_exec",
        AsyncMock(return_value=MagicMock(communicate=AsyncMock(return_value=(b"", b"")))),
    ):
        await dk.aclose()
    dk._active_containers["s2"] = "monika-sandbox-s2"
    with patch("subprocess.run", side_effect=OSError("rm err")):
        dk.close()


def test_docker_sync_wrappers_outside_event_loop() -> None:
    with patch("shutil.which", return_value=None):
        dk = DockerTerminalBackend(ephemeral=False)
    assert dk.execute("echo 1")[2] == -1
    with patch.object(dk, "aread_file", AsyncMock(return_value="ok")):
        assert dk.read_file("/work/a.txt") == "ok"
    with patch.object(dk, "awrite_file", AsyncMock(return_value=True)):
        assert dk.write_file("/work/a.txt", "ok") is True


@pytest.mark.asyncio
async def test_pty_bridge_full_coverage(tmp_path: Path) -> None:
    # pyte import failure in __post_init__
    with patch.dict(sys.modules, {"pyte": None}):
        s_nopyte = PtySession(session_id="no-pyte", created_at=0.0, last_active=0.0)
        assert s_nopyte._pyte_screen is None
        s_nopyte.append_output("line1\nline2")
        assert s_nopyte.render_screen() == ["line1", "line2"]

    # Normal pyte session + buffer cap + stream error + history + drain + resize + h_pc
    s = PtySession(session_id="s1", created_at=0.0, last_active=0.0)
    s._max_buffer_lines = 2
    s._pyte_stream = MagicMock(feed=MagicMock(side_effect=RuntimeError("feed err")))
    s.append_output("a")
    s.append_output("b")
    s.append_output("c")
    assert len(s._output_buffer) == 2
    assert s.get_history() == "bc"
    assert s.drain_output() == "bc"
    assert s.render_screen() != []

    import ctypes
    from types import SimpleNamespace

    s._pyte_screen = MagicMock(display=["hi  "], resize=MagicMock(side_effect=RuntimeError("resize err")))
    s._h_pc = 123
    if hasattr(ctypes, "windll"):
        with patch("ctypes.windll.kernel32.ResizePseudoConsole", side_effect=OSError("pty resize err"), create=True):
            await s.resize(120, 40)
    else:
        fake_w = SimpleNamespace(
            kernel32=SimpleNamespace(ResizePseudoConsole=MagicMock(side_effect=OSError("pty resize err")))
        )
        with patch.object(ctypes, "windll", fake_w, create=True):
            await s.resize(120, 40)
    s._h_pc = None
    await s.resize(80, 24)
    s._pyte_screen = None
    await s.resize(80, 24)

    # write_input branches
    await s.write_input("")  # no process -> returns
    fake_stdin = MagicMock()
    fake_stdin.write = MagicMock()
    fake_stdin.drain = AsyncMock()
    s.process = MagicMock(stdin=fake_stdin, terminate=MagicMock(), kill=MagicMock(), wait=AsyncMock())

    # Ctrl+C & safe ANSI control + stdin error
    await s.write_input("\x03")
    await s.write_input("\x1b[A")
    fake_stdin.drain = AsyncMock(side_effect=RuntimeError("ctrl err"))
    await s.write_input("\x04")
    fake_stdin.drain = AsyncMock()

    # Forbidden ESC & tab/desync & backspace (both non-empty and empty buf) & overflow line buffer
    await s.write_input("\x1b]0;evil\x07")
    await s.write_input("\t")
    await s.write_input("\x08ab\x08c")
    assert s._input_line_buffer == "ac"
    await s.write_input("x" * 5000)
    assert len(s._input_line_buffer) == 4096
    await s.write_input("\x00")  # triggers ValueError in incremental buffer
    assert s._input_line_buffer == ""
    s._input_line_buffer = ""
    await s.write_input("a")
    s._apply_line_edit_chars("b")
    with pytest.raises(ValueError, match="Blocked desynchronizing"):
        s._apply_line_edit_chars("\x00")
    s._input_line_buffer = ""

    # Blocked command: stdin abort error & create_task RuntimeError (closing unawaited coroutine cleanly)
    fake_stdin.drain = AsyncMock(side_effect=RuntimeError("abort err"))

    def _close_and_raise(coro: object) -> None:
        close_fn = getattr(coro, "close", None)
        if callable(close_fn):
            close_fn()
        raise RuntimeError("no loop")

    with patch("asyncio.create_task", side_effect=_close_and_raise):
        await s.write_input("rm -rf /\r\n")
    fake_stdin.drain = AsyncMock()

    # Blocked command with normal create_task adds & discards done callback (mock DB session cleanly)
    with patch("monika.infrastructure.database.db.get_session", side_effect=RuntimeError("db down")):
        await s.write_input("rm -rf /\r\n")
        await asyncio.sleep(0.01)

    # Blocked command: normal _log_security_violation (mock DB + exception branch)
    with patch("monika.infrastructure.database.db.get_session", side_effect=RuntimeError("db down")):
        await s._log_security_violation("rm -rf /", "blocked")

    fake_session = MagicMock()
    fake_session.commit = AsyncMock()
    fake_ctx = MagicMock(__aenter__=AsyncMock(return_value=fake_session), __aexit__=AsyncMock(return_value=False))
    with (
        patch("monika.infrastructure.database.db.get_session", return_value=fake_ctx),
        patch("monika.infrastructure.database.repositories.activity_log_repository.ActivityLogRepository") as mock_repo,
    ):
        mock_repo.return_value.log_activity = AsyncMock()
        await s._log_security_violation("rm -rf /", "blocked")

    # Allowed command write & stdin error
    await s.write_input("echo hello\r")
    fake_stdin.drain = AsyncMock(side_effect=RuntimeError("write err"))
    await s.write_input("echo hello\n")

    # close_process & close branches (both done and pending bg_tasks)
    s._h_pc = 123
    done_task = asyncio.create_task(asyncio.sleep(0))
    await done_task
    pending_task = asyncio.create_task(asyncio.sleep(10))
    s._bg_tasks.add(done_task)
    s._bg_tasks.add(pending_task)
    s.process.wait = AsyncMock(side_effect=asyncio.TimeoutError())
    s.process.kill = MagicMock(side_effect=RuntimeError("kill fail"))
    if hasattr(ctypes, "windll"):
        with patch("ctypes.windll.kernel32.ClosePseudoConsole", side_effect=OSError("close pty err"), create=True):
            await s.close_process()
    else:
        fake_w1 = SimpleNamespace(
            kernel32=SimpleNamespace(ClosePseudoConsole=MagicMock(side_effect=OSError("close pty err")))
        )
        with patch.object(ctypes, "windll", fake_w1, create=True):
            await s.close_process()
    assert s.append_output("ignored") == []

    s2 = PtySession(session_id="s2", created_at=0.0, last_active=0.0, _h_pc=456)
    s2.process = MagicMock(
        terminate=MagicMock(side_effect=RuntimeError("term")), kill=MagicMock(side_effect=RuntimeError("kill"))
    )
    if hasattr(ctypes, "windll"):
        with patch("ctypes.windll.kernel32.ClosePseudoConsole", side_effect=OSError("close pty err2"), create=True):
            s2.close()
    else:
        fake_w2 = SimpleNamespace(
            kernel32=SimpleNamespace(ClosePseudoConsole=MagicMock(side_effect=OSError("close pty err2")))
        )
        with patch.object(ctypes, "windll", fake_w2, create=True):
            s2.close()

    # PtyBridgeManager full lifecycle
    mgr = PtyBridgeManager(default_idle_timeout_sec=10.0, max_sessions=1)
    fake_subproc = MagicMock(pid=101, terminate=MagicMock(), wait=AsyncMock())
    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=fake_subproc)):
        sess1 = await mgr.get_or_create_session("a")
        assert await mgr.get_or_create_session("a") is sess1
        assert await mgr.get_session("a") is sess1

    # Max sessions exceeded when active
    with pytest.raises(RuntimeError, match="session limit"):
        await mgr.create_session("b")

    # Stale session evicted on create_session + NotImplementedError fallback to _PopenStdioProcess
    import io

    sess1.is_closed = True
    fake_popen_proc = MagicMock(
        pid=202,
        stdin=MagicMock(write=MagicMock(), flush=MagicMock(), close=MagicMock()),
        stdout=io.BytesIO(b""),
        stderr=io.BytesIO(b""),
        poll=MagicMock(return_value=0),
        wait=MagicMock(return_value=0),
        terminate=MagicMock(),
        kill=MagicMock(),
    )
    with (
        patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=NotImplementedError())),
        patch("subprocess.Popen", return_value=fake_popen_proc),
    ):
        sess2 = await mgr.create_session("b")
        assert sess2.process is not None
        await sess2.close_process()

    # Spawn failure logs warning & stores session with process=None
    sess2.is_closed = True
    with patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=OSError("spawn fail"))):
        sess3 = await mgr.create_session("c")
        assert sess3.process is None

    # close_session missing & existing
    assert await mgr.close_session("nope") is False
    assert await mgr.close_session("c") is True

    # reap_stale_sessions with both active and stale sessions + close_process raising
    s_active = PtySession(session_id="active", created_at=0.0, last_active=1e18)
    s_stale = PtySession(session_id="stale", created_at=0.0, last_active=0.0)
    mgr._sessions["active"] = s_active
    mgr._sessions["stale"] = s_stale
    with patch.object(s_stale, "close_process", AsyncMock(side_effect=RuntimeError("reap err"))):
        reaped = await mgr.reap_stale_sessions(max_idle_sec=1.0)
    assert reaped == 1

    assert isinstance(get_pty_bridge_manager(), PtyBridgeManager)
