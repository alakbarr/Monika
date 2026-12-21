"""Wave 3B-2b Batch 2: 100% statement + branch coverage for tools/kernel/* modules."""

from __future__ import annotations

import asyncio
import json
import socket
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from monika.application.analysis.tools.kernel import (
    _ptc_sdk_executor,
    code_execution_rpc,
    output_spiller,
    persistent_kernel,
    persistent_session_kernel,
    sandbox_runner,
)
from monika.core.security.tool_classification import ToolCapability


# ---------------------------------------------------------------------------
# output_spiller.py
# ---------------------------------------------------------------------------


def test_output_spiller_full(tmp_path):
    assert output_spiller.truncate_and_spill_output("small", "t", max_chars=100) == ("small", False)

    # Explicit cache_dir + normal write
    text, truncated = output_spiller.truncate_and_spill_output("A" * 200, "t", max_chars=100, cache_dir=tmp_path)
    assert truncated is True
    assert "spilled to disk:" in text

    # Default cache_dir with SandboxAndStoragePort succeeding
    fake_port = SimpleNamespace(save_spill_text=lambda kind, name, body: SimpleNamespace(path=str(tmp_path / "p.txt")))
    with patch("monika.core.container.resolve_port", return_value=fake_port):
        text_port, trunc_port = output_spiller.truncate_and_spill_output("P" * 200, "", max_chars=100)
    assert trunc_port is True and "spilled to disk:" in text_port

    # Default cache_dir with SandboxAndStoragePort failure -> fallback to get_data_dir()
    with (
        patch("monika.core.container.resolve_port", side_effect=RuntimeError("no port")),
        patch("monika.core.paths.get_data_dir", return_value=tmp_path),
    ):
        text2, truncated2 = output_spiller.truncate_and_spill_output("B" * 200, "t", max_chars=100)
    assert truncated2 is True
    assert "spilled to disk:" in text2

    # Write failure -> graceful notice without path
    with patch("builtins.open", side_effect=OSError("disk full")):
        text3, truncated3 = output_spiller.truncate_and_spill_output("C" * 200, "t", max_chars=100, cache_dir=tmp_path)
    assert truncated3 is True
    assert "[Full output had 200 chars]" in text3


# ---------------------------------------------------------------------------
# persistent_kernel.py
# ---------------------------------------------------------------------------


def test_persistent_kernel_unsafe_branches():
    kern = persistent_kernel.PersistentCodeKernel(session_id="k1", sandbox_mode=False)

    # No output
    out, ok = kern.execute("x = 42")
    assert ok is True
    assert out == "[Execution succeeded with no stdout/stderr]"

    # Stderr + stdout via print + sys.stderr
    out2, ok2 = kern.execute("import sys; print('hi'); sys.stderr.write('warn\\n')")
    assert ok2 is True
    assert "[STDERR]:" in out2

    # Exception traceback
    out3, ok3 = kern.execute("1 / 0")
    assert ok3 is False
    assert "ZeroDivisionError" in out3

    kern.reset()
    assert kern.execution_count == 0
    assert "x" not in kern.namespace


# ---------------------------------------------------------------------------
# sandbox_runner.py
# ---------------------------------------------------------------------------


def test_sandbox_runner_ast_and_execution(tmp_path):
    # SyntaxError
    ok, msg = sandbox_runner.validate_code_ast("def broken(:")
    assert not ok and "SyntaxError" in msg

    # ImportFrom with module=None (relative import), safe ImportFrom, Call with non-Name/non-Attr,
    # Attribute read (non-Call), Subscript with non-str slice and safe str slice
    safe_code = (
        "from . import rel\n"
        "from math import sqrt\n"
        "d = {'safe': 1}\n"
        "v = d['safe']\n"
        "item = [1, 2][0]\n"
        "res = (lambda a: a + 1)(2)\n"
    )
    ok_safe, msg_safe = sandbox_runner.validate_code_ast(safe_code)
    assert ok_safe is True and msg_safe == ""

    ok_attr, msg_attr = sandbox_runner.validate_code_ast("x = (1).__class__")
    assert not ok_attr and "reflective attribute" in msg_attr

    ok_call_attr, msg_call_attr = sandbox_runner.validate_code_ast("x.system()")
    assert not ok_call_attr and "dangerous attribute" in msg_call_attr

    ok_sub, msg_sub = sandbox_runner.validate_code_ast("y = d['__builtins__']")
    assert not ok_sub and "Subscript access" in msg_sub

    runner = sandbox_runner.SandboxedKernel(session_id="sb1")
    out_unsafe, ok_u = runner.execute("import os")
    assert not ok_u and "[SANDBOX ERROR]" in out_unsafe

    # Empty stdout/stderr from subprocess + temp_file.exists() False branch
    with (
        patch("subprocess.run", return_value=SimpleNamespace(returncode=0, stdout="", stderr="")),
        patch.object(Path, "exists", return_value=False),
    ):
        out_empty, ok_e = runner.execute("x = 1")
    assert ok_e is True and out_empty == "[Execution succeeded with no stdout/stderr]"

    # Generic exception during subprocess.run + temp_file.unlink() failure
    with (
        patch("subprocess.run", side_effect=RuntimeError("subproc crash")),
        patch.object(Path, "unlink", side_effect=OSError("locked")),
    ):
        out_exc, ok_x = runner.execute("x = 1")
    assert not ok_x and "subproc crash" in out_exc

    # NamedTemporaryFile fails before temp_file is set -> temp_file is None in finally
    with patch("tempfile.NamedTemporaryFile", side_effect=OSError("tmp fail")):
        out_tmp, ok_t = runner.execute("x = 1")
    assert not ok_t and "tmp fail" in out_tmp


# ---------------------------------------------------------------------------
# code_execution_rpc.py
# ---------------------------------------------------------------------------


def test_code_execution_rpc_full():
    with pytest.raises(ValueError, match="JSON object"):
        code_execution_rpc._parse_rpc_json_strict("[1, 2]")
    with pytest.raises(ValueError, match="PTC_INVALID_NUMBER"):
        code_execution_rpc._parse_rpc_json_strict('{"a": NaN}')

    srv = code_execution_rpc.CodeExecutionRpcServer(allowed_tools=frozenset({"get_market_quote"}), max_tool_calls=1)
    assert srv.token == srv.rpc_token
    assert srv._server is None
    asyncio.run(srv.wait_closed())
    srv.close()

    # stop() when server_sock is None and client thread is alive/dead
    alive_t = MagicMock(is_alive=MagicMock(return_value=True))
    dead_t = MagicMock(is_alive=MagicMock(return_value=False))
    srv._client_threads = [alive_t, dead_t]
    srv._thread = alive_t
    srv.stop()
    alive_t.join.assert_called()

    # stop() when server_sock.close() raises OSError
    srv2 = code_execution_rpc.CodeExecutionRpcServer()
    bad_sock = MagicMock()
    bad_sock.close.side_effect = OSError("close err")
    srv2.server_sock = bad_sock
    srv2.stop()

    # _server_loop when server_sock is None or stop_event already set
    srv2.server_sock = None
    srv2._server_loop()
    srv2.server_sock = MagicMock()
    srv2.stop_event.set()
    srv2._server_loop()

    # _default_dispatch branches: with running loop vs asyncio.run
    fake_uni = MagicMock()
    fake_uni.dispatch = MagicMock(return_value="coro_placeholder")
    fake_entry_mut = SimpleNamespace(capability=ToolCapability.BROKER_WRITE)
    fake_entry_ok = SimpleNamespace(capability=ToolCapability.READ)

    with patch("monika.application.analysis.tools.unified_registry.unified_tool_registry", fake_uni):
        # Test _handle_request with dispatch_fn=None: broker write, disallowed capability, missing entry, budget, exception, log trim
        srv3 = code_execution_rpc.CodeExecutionRpcServer(
            allowed_tools=frozenset({"t_mut", "t_missing", "t_ok"}), max_tool_calls=1
        )
        resp_bw = json.loads(srv3._handle_request({"token": srv3.rpc_token, "tool": "place_order"}))
        assert "Broker-write" in resp_bw["error"]
        fake_uni.get_tool.return_value = fake_entry_mut
        resp_cap = json.loads(srv3._handle_request({"token": srv3.rpc_token, "tool": "t_mut"}))
        assert "PTC_CAPABILITY_DENIED" in resp_cap["error"]

        fake_uni.get_tool.return_value = fake_entry_ok
        srv3.max_tool_calls = 2

        async def _ok_coro_first():
            return "ok_first"

        fake_uni.dispatch = MagicMock(side_effect=lambda name, args: _ok_coro_first())
        assert srv3._handle_request({"token": srv3.rpc_token, "tool": "t_ok"}) == "ok_first"

        fake_uni.get_tool.return_value = None
        srv3.tool_call_log = [{"tool": "x"}] * 200

        async def _ok_coro():
            return "ok_async"

        fake_uni.dispatch = MagicMock(side_effect=lambda name, args: _ok_coro())
        resp_ok = json.loads(
            json.dumps(
                {
                    "val": srv3._handle_request(
                        {"token": srv3.rpc_token, "tool": "t_missing", "args": {"background": True}}
                    )
                }
            )
        )
        assert resp_ok["val"] == "ok_async"
        assert len(srv3.tool_call_log) == 101

        # Budget exceeded
        resp_budget = json.loads(srv3._handle_request({"token": srv3.rpc_token, "tool": "t_missing"}))
        assert "budget exceeded" in resp_budget["error"]

        # Running loop branch in _default_dispatch
        fake_loop = MagicMock(is_running=MagicMock(return_value=True))
        srv3.loop = fake_loop
        fake_fut = MagicMock(result=MagicMock(return_value="from_loop"))
        with (
            patch("asyncio.run_coroutine_threadsafe", return_value=fake_fut),
            patch("asyncio.get_running_loop", side_effect=RuntimeError),
        ):
            fake_uni.dispatch = MagicMock(return_value="coro")
            assert srv3._default_dispatch("t_ok", {}) == "from_loop"

        srv3.loop = None
        with (
            patch("asyncio.get_running_loop", return_value=fake_loop),
            patch("asyncio.run_coroutine_threadsafe", return_value=fake_fut),
        ):
            assert srv3._default_dispatch("t_ok", {}) == "from_loop"

    # dispatcher exception branch
    srv4 = code_execution_rpc.CodeExecutionRpcServer(
        allowed_tools=frozenset({"t_err"}),
        dispatch_fn=lambda n, a: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    assert "Error executing tool 't_err': boom" in srv4._handle_request({"token": srv4.rpc_token, "tool": "t_err"})

    # _handle_client edge cases: timeout, blank line, invalid JSON, >5MB limit, OSError on recv & close
    srv5 = code_execution_rpc.CodeExecutionRpcServer(allowed_tools=frozenset({"t1"}), dispatch_fn=lambda n, a: "ok")
    conn_msgs = [
        socket.timeout("timed"),
        b"\n",
        b"{bad json\n",
        b"",
    ]
    mock_conn = MagicMock()
    mock_conn.recv.side_effect = conn_msgs
    srv5._handle_client(mock_conn)
    assert any(b"Invalid RPC payload" in call.args[0] for call in mock_conn.sendall.call_args_list)

    # >5MB limit
    mock_conn_big = MagicMock()
    mock_conn_big.recv.return_value = b"x" * (5 * 1024 * 1024 + 10)
    srv5._handle_client(mock_conn_big)
    assert any(b"exceeds 5MB limit" in call.args[0] for call in mock_conn_big.sendall.call_args_list)

    # OSError on recv and close
    mock_conn_os = MagicMock()
    mock_conn_os.recv.side_effect = OSError("recv err")
    mock_conn_os.close.side_effect = OSError("close err")
    srv5._handle_client(mock_conn_os)

    # Outer Exception in _handle_client
    mock_conn_outer = MagicMock()
    mock_conn_outer.settimeout.side_effect = RuntimeError("bad socket")
    srv5._handle_client(mock_conn_outer)

    # _client_worker removes thread when present AND when not present
    srv5._client_threads.clear()
    srv5._client_worker(mock_conn_outer)
    srv5._client_threads.append(threading.current_thread())
    srv5._client_worker(mock_conn_outer)

    # _handle_client exits while loop when stop_event becomes set
    srv5.stop_event.set()
    srv5._handle_client(MagicMock())


# ---------------------------------------------------------------------------
# _ptc_sdk_executor.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ptc_sdk_executor_full(monkeypatch):
    # generate_monika_tools_client_code: tool_schemas + registry fallback + missing entry + invalid identifier prop + registry exception
    schemas = [
        {"name": ""},
        {
            "name": "custom_tool",
            "description": "Custom desc\nline2",
            "parameters": {
                "properties": {
                    "bad-name": {"type": "string"},
                    "req_p": {"type": ["string", "null"]},
                    "opt_p": {"type": "integer"},
                },
                "required": ["req_p"],
            },
        },
    ]
    fake_entry = SimpleNamespace(
        description="Reg desc",
        get_parameters_schema=lambda: {"properties": {"x": {"type": "number"}}, "required": []},
    )
    fake_reg = SimpleNamespace(get_tool=lambda name: fake_entry if name == "reg_tool" else None)
    with patch("monika.application.analysis.tools.unified_registry.unified_tool_registry", fake_reg):
        code = _ptc_sdk_executor.generate_monika_tools_client_code(
            port=12345,
            token="tok",
            allowed_tools={"custom_tool", "reg_tool", "missing_tool"},
            tool_schemas=schemas,
        )
    assert "def custom_tool(req_p: str, opt_p: int = None, **kwargs)" in code
    assert "def reg_tool(" in code
    assert "def missing_tool(**kwargs)" in code

    # Exception when importing/accessing unified_tool_registry
    with patch(
        "monika.application.analysis.tools.unified_registry.unified_tool_registry",
        new=SimpleNamespace(get_tool=MagicMock(side_effect=RuntimeError("reg err"))),
    ):
        code_err = _ptc_sdk_executor.generate_monika_tools_client_code(port=1, token="t", allowed_tools={"t1"})
    assert "def t1(**kwargs)" in code_err

    # render_tools_sdk_py
    sdk_empty = _ptc_sdk_executor.render_tools_sdk_py([])
    assert "class Tools(Protocol):" in sdk_empty and "pass" in sdk_empty
    sdk_full = _ptc_sdk_executor.render_tools_sdk_py(
        [
            {"name": ""},
            {"name": "no_props", "description": ""},
            {
                "function": {
                    "name": "with_props",
                    "description": "Line 1\nLine 2",
                    "parameters": {
                        "properties": {
                            "sym": {"type": "string", "description": "Symbol"},
                            "limit": {"type": "integer"},
                        },
                        "required": ["sym"],
                    },
                }
            },
        ]
    )
    assert "class WithPropsArgs(TypedDict, total=False):" in sdk_full
    assert "def with_props(self, sym: str, limit: Optional[int] = None, **kwargs: Any) -> str:" in sdk_full

    # PTCExecutor._validate_code_ast additional branches
    assert _ptc_sdk_executor.PTCExecutor._validate_code_ast("import math, json")[0] is True
    assert _ptc_sdk_executor.PTCExecutor._validate_code_ast("from math import sqrt")[0] is True
    assert _ptc_sdk_executor.PTCExecutor._validate_code_ast("from os import path")[0] is False
    assert _ptc_sdk_executor.PTCExecutor._validate_code_ast("x = eval")[0] is False

    # _start_tool_rpc_server._sync_dispatch branches
    ptc_none = _ptc_sdk_executor.PTCExecutor(tool_executor=None)
    srv_none, _ = await ptc_none._start_tool_rpc_server(allowed_tools=["t_ok"])
    try:
        assert "not in allowed_tools" in srv_none.dispatch_fn("t_bad", {})
        assert "No tool_executor" in srv_none.dispatch_fn("t_ok", {})
    finally:
        srv_none.stop()

    ptc_sync = _ptc_sdk_executor.PTCExecutor(tool_executor=SimpleNamespace(execute=lambda n, a: "sync_ok"))
    srv_sync, _ = await ptc_sync._start_tool_rpc_server(allowed_tools=["t_ok"])
    try:
        assert srv_sync.dispatch_fn("t_ok", {}) == "sync_ok"
    finally:
        srv_sync.stop()

    async def _async_exec(name, args):
        return {"ok": name}

    ptc_async = _ptc_sdk_executor.PTCExecutor(tool_executor=SimpleNamespace(execute=_async_exec))
    srv_async, _ = await ptc_async._start_tool_rpc_server(allowed_tools=["t_ok"])
    try:
        # Execute from a worker thread (no running loop in thread -> asyncio.run branch)
        res_thread = await asyncio.to_thread(srv_async.dispatch_fn, "t_ok", {})
        assert json.loads(res_thread) == {"ok": "t_ok"}

        # Execute with get_running_loop returning running loop -> run_coroutine_threadsafe branch
        coro_mock = _async_exec("t_ok", {})
        fake_loop = MagicMock()
        fake_fut = MagicMock(result=MagicMock(return_value="via_fut"))
        ptc_async.tool_executor = SimpleNamespace(execute=lambda n, a: coro_mock)
        with (
            patch("asyncio.get_running_loop", return_value=fake_loop),
            patch("asyncio.run_coroutine_threadsafe", return_value=fake_fut),
        ):
            assert srv_async.dispatch_fn("t_ok", {}) == "via_fut"
        coro_mock.close()
    finally:
        srv_async.stop()

    # PTCExecutor.execute timeout & non-win32 & os.remove OSError
    ptc_exec = _ptc_sdk_executor.PTCExecutor(tool_executor=SimpleNamespace(execute=lambda n, a: "ok"))
    fake_proc_to = MagicMock(args=["py"], returncode=-1)
    fake_proc_to.communicate.side_effect = [subprocess.TimeoutExpired("py", 30.0), ("out", "err")]
    with (
        monkeypatch.context() as mp_win,
        patch("subprocess.Popen", return_value=fake_proc_to),
        patch("subprocess.run"),
        patch("os.remove", side_effect=OSError("locked")),
    ):
        mp_win.setattr(sys, "platform", "win32")
        with pytest.raises(subprocess.TimeoutExpired):
            await ptc_exec.execute("x = 1")

    monkeypatch.setattr(sys, "platform", "linux")
    fake_proc_lin = MagicMock(args=["py"], pid=123, returncode=-1)
    fake_proc_lin.communicate.side_effect = [subprocess.TimeoutExpired("py", 30.0), ("out", "err")]
    with (
        patch("subprocess.Popen", return_value=fake_proc_lin),
        patch("os.getpgid", side_effect=OSError("no pg"), create=True),
        patch("os.killpg", create=True),
        patch("signal.SIGKILL", 9, create=True),
        patch("os.remove"),
    ):
        with pytest.raises(subprocess.TimeoutExpired):
            await ptc_exec.execute("x = 1")
    fake_proc_lin.kill.assert_called_once()

    fake_proc_lin.communicate.side_effect = [subprocess.TimeoutExpired("py", 30.0), ("out", "err")]
    with (
        patch("subprocess.Popen", return_value=fake_proc_lin),
        patch("os.getpgid", return_value=0, create=True),
        patch("os.getpgrp", return_value=1234, create=True),
        patch("os.killpg", create=True) as mock_zero_kpg,
        patch("signal.SIGKILL", 9, create=True),
        patch("os.remove"),
    ):
        with pytest.raises(subprocess.TimeoutExpired):
            await ptc_exec.execute("x = 1")
    mock_zero_kpg.assert_not_called()

    fake_proc_lin.communicate.side_effect = [subprocess.TimeoutExpired("py", 30.0), ("out", "err")]
    with (
        patch("subprocess.Popen", return_value=fake_proc_lin),
        patch("os.getpgid", return_value=99999, create=True),
        patch("os.getpgrp", return_value=1234, create=True),
        patch("os.killpg", create=True) as mock_ok_kpg,
        patch("signal.SIGKILL", 9, create=True),
        patch("os.remove"),
    ):
        with pytest.raises(subprocess.TimeoutExpired):
            await ptc_exec.execute("x = 1")
    mock_ok_kpg.assert_called_once_with(99999, 9)


# ---------------------------------------------------------------------------
# persistent_session_kernel.py
# ---------------------------------------------------------------------------


def test_persistent_session_kernel_full(tmp_path, monkeypatch):
    # Pre-existing cwd, windll=None, DuplicateHandle=0, _IS_WINDOWS job fail
    kern = persistent_session_kernel.PersistentSessionKernel(session_id="psk1", working_dir=str(tmp_path))

    fake_proc = MagicMock(pid=101, stdin=MagicMock(), stdout=MagicMock(), stderr=MagicMock())
    fake_proc.poll.return_value = None
    fake_proc.stderr.read.side_effect = [b"stderr chunk", RuntimeError("drain err")]

    fake_rt = MagicMock()
    fake_rt.create_win32_confined_job.return_value = 99
    fake_rt.assign_process_to_win32_job.return_value = False

    with (
        patch("ctypes.windll", None, create=True),
        patch("subprocess.Popen", return_value=fake_proc),
        patch("monika.core.container.resolve_port", return_value=fake_rt),
        monkeypatch.context() as mp,
    ):
        mp.setattr(persistent_session_kernel, "_IS_WINDOWS", True)
        kern._ensure_started()
    fake_rt.terminate_win32_job.assert_called_once_with(99)

    # Non-win32 pipe path + _IS_WINDOWS=False
    monkeypatch.setattr(sys, "platform", "linux")
    kern_lin = persistent_session_kernel.PersistentSessionKernel(session_id="psk_lin", working_dir=str(tmp_path))
    fake_proc_lin = MagicMock(pid=102, stdin=MagicMock(), stdout=MagicMock(), stderr=None)
    fake_proc_lin.poll.return_value = None
    with (
        patch("os.pipe", return_value=(10, 11)),
        patch("os.set_inheritable"),
        patch("subprocess.Popen", return_value=fake_proc_lin),
        patch("os.close", side_effect=OSError("fd err")),
        monkeypatch.context() as mp,
    ):
        mp.setattr(persistent_session_kernel, "_IS_WINDOWS", False)
        kern_lin._ensure_started()
        kern_lin.terminate()
    monkeypatch.undo()

    # Win32 DuplicateHandle failure -> returns 0
    kern_dup0 = persistent_session_kernel.PersistentSessionKernel(session_id="psk_dup0", working_dir=str(tmp_path))
    fake_k32 = MagicMock()
    fake_k32.DuplicateHandle.return_value = 0
    fake_windll = SimpleNamespace(kernel32=fake_k32)
    with (
        patch("ctypes.windll", fake_windll, create=True),
        patch("subprocess.Popen", return_value=fake_proc_lin),
        patch(
            "monika.core.container.resolve_port",
            return_value=SimpleNamespace(create_win32_confined_job=lambda: None),
        ),
        monkeypatch.context() as mp,
    ):
        mp.setattr(persistent_session_kernel, "_IS_WINDOWS", True)
        kern_dup0._ensure_started()
        kern_dup0.proc = None

    with (
        patch("ctypes.windll", fake_windll, create=True),
        patch("subprocess.Popen", return_value=fake_proc_lin),
        patch("monika.core.container.resolve_port", side_effect=RuntimeError("no job port")),
        monkeypatch.context() as mp,
    ):
        mp.setattr(persistent_session_kernel, "_IS_WINDOWS", True)
        kern_dup0._ensure_started()
        kern_dup0.proc = None

    # execute() error branches: stdin None, BrokenPipeError, TimeoutError, generic error, stderr output, empty output
    kern_exec = persistent_session_kernel.PersistentSessionKernel(session_id="psk_exec", working_dir=str(tmp_path))
    kern_exec._ensure_started = MagicMock()
    kern_exec.proc = SimpleNamespace(
        stdin=None, stdout=None, stderr=None, poll=lambda: None, kill=MagicMock(), wait=MagicMock()
    )
    assert "not initialized" in kern_exec.execute("x = 1")[0]

    bad_stdin = MagicMock()
    bad_stdin.write.side_effect = BrokenPipeError("broken")
    kern_exec.proc = SimpleNamespace(
        stdin=bad_stdin, stdout=None, stderr=None, poll=lambda: None, kill=MagicMock(), wait=MagicMock()
    )
    assert "died before writing" in kern_exec.execute("x = 1")[0]

    kern_exec.proc = SimpleNamespace(
        stdin=MagicMock(), stdout=MagicMock(), stderr=MagicMock(), poll=lambda: None, kill=MagicMock(), wait=MagicMock()
    )
    with monkeypatch.context() as mp:
        mp.setattr(kern_exec, "_read_framed_response", MagicMock(side_effect=TimeoutError("to")))
        assert "timed out" in kern_exec.execute("x = 1")[0]

    kern_exec.proc = SimpleNamespace(
        stdin=MagicMock(), stdout=MagicMock(), stderr=MagicMock(), poll=lambda: None, kill=MagicMock(), wait=MagicMock()
    )
    with monkeypatch.context() as mp:
        mp.setattr(kern_exec, "_read_framed_response", MagicMock(side_effect=ValueError("bad frame")))
        assert "Kernel communication error" in kern_exec.execute("x = 1")[0]

    kern_exec.proc = SimpleNamespace(
        stdin=MagicMock(), stdout=MagicMock(), stderr=MagicMock(), poll=lambda: None, kill=MagicMock(), wait=MagicMock()
    )
    with monkeypatch.context() as mp:
        mp.setattr(
            kern_exec, "_read_framed_response", MagicMock(return_value={"status": "ok", "stdout": "", "stderr": "warn"})
        )
        out_se, ok_se = kern_exec.execute("x = 1")
    assert ok_se is True and "[STDERR]:" in out_se

    with monkeypatch.context() as mp:
        mp.setattr(
            kern_exec, "_read_framed_response", MagicMock(return_value={"status": "ok", "stdout": "", "stderr": ""})
        )
        out_emp, ok_emp = kern_exec.execute("x = 1")
    assert ok_emp is True and out_emp == "[Execution succeeded with no output]"

    # reset() failure
    with monkeypatch.context() as mp:
        mp.setattr(kern_exec, "_read_framed_response", MagicMock(side_effect=RuntimeError("reset boom")))
        msg_r, ok_r = kern_exec.reset()
    assert not ok_r and "reset boom" in msg_r

    # _read_framed_response branches: stdout None, premature EOF, bad sentinel line + exception, timeout
    kern_rf = persistent_session_kernel.PersistentSessionKernel(session_id="psk_rf", working_dir=str(tmp_path))
    with pytest.raises(RuntimeError, match="not available"):
        kern_rf._read_framed_response(1.0)

    eof_stdout = MagicMock()
    eof_stdout.read.return_value = b""
    kern_rf.proc = SimpleNamespace(stdout=eof_stdout)
    with pytest.raises(RuntimeError, match="prematurely"):
        kern_rf._read_framed_response(1.0)

    seq = [bytes([c]) for c in (kern_rf.sentinel + " badlen\n").encode()] + [ValueError("read err")]
    bad_stdout = MagicMock()
    bad_stdout.read.side_effect = seq
    kern_rf.proc = SimpleNamespace(stdout=bad_stdout)
    with pytest.raises(ValueError, match="read err"):
        kern_rf._read_framed_response(1.0)

    slow_stdout = MagicMock()
    slow_stdout.read.side_effect = lambda n: threading.Event().wait(0.2) or b""
    kern_rf.proc = SimpleNamespace(stdout=slow_stdout)
    with pytest.raises(TimeoutError, match="timeout"):
        kern_rf._read_framed_response(0.01)

    # terminate() error handling on streams, kill, _h_job, _temp_dir
    kern_term = persistent_session_kernel.PersistentSessionKernel(session_id="psk_term", working_dir=str(tmp_path))
    bad_stream = MagicMock()
    bad_stream.close.side_effect = OSError("close err")
    bad_proc = MagicMock(stdin=bad_stream, stdout=bad_stream, stderr=bad_stream)
    bad_proc.kill.side_effect = OSError("kill err")
    kern_term.proc = bad_proc
    kern_term._h_job = 123
    kern_term._temp_dir = MagicMock()
    kern_term._temp_dir.cleanup.side_effect = OSError("cleanup err")
    with patch("monika.core.container.resolve_port", side_effect=RuntimeError("port err")):
        kern_term.terminate()
    assert kern_term.proc is None and kern_term._h_job is None and kern_term._temp_dir is None

    # terminate() with None streams
    kern_term2 = persistent_session_kernel.PersistentSessionKernel(session_id="psk_term2", working_dir=str(tmp_path))
    kern_term2.proc = MagicMock(stdin=None, stdout=None, stderr=None)
    kern_term2.terminate()
