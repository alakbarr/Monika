"""Full statement and branch coverage tests for infrastructure.lsp."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.core.security.nt_guard import SecurityViolationError
import monika.infrastructure.lsp.coordinator as coord_mod
from monika.infrastructure.lsp.ast_fallback import query_python_ast_fallback, search_workspace_for_symbol
from monika.infrastructure.lsp.client_process import LspClientProcess
from monika.infrastructure.lsp.coordinator import LspService, get_lsp_service
from monika.infrastructure.lsp.models import (
    LspLocation,
    LspPosition,
    LspQueryResult,
    LspRange,
    _MAX_CONTENT_LENGTH_BYTES,
    _MAX_FILE_BYTES,
    _MAX_HEADER_LINES,
    _MAX_OPENED_FILES,
    read_bounded_text,
    to_lsp_position,
    uri_to_path,
    validate_workspace_file,
)


def test_lsp_models_and_workspace_validation(tmp_path: Path) -> None:
    loc = LspLocation(
        uri="file:///tmp/a.py",
        range=LspRange(start=LspPosition(0, 0), end=LspPosition(0, 5)),
        path="a.py",
    )
    assert loc.path == "a.py"
    assert LspQueryResult(status="ok", operation="hover", server="ast").to_dict()["server"] == "ast"

    # uri_to_path non-windows-drive URI
    assert uri_to_path("file:///usr/local/test.py").endswith("test.py")

    # read_bounded_text size limits (both stat and read_bytes checks)
    f = tmp_path / "small.py"
    f.write_text("x = '😀'\n", encoding="utf-8")
    assert "x = " in read_bounded_text(f)
    with pytest.raises(ValueError, match="size cap"):
        read_bounded_text(f, max_bytes=2)

    fake_stat = MagicMock(st_size=2)
    with patch.object(Path, "stat", return_value=fake_stat), patch.object(Path, "read_bytes", return_value=b"12345"):
        with pytest.raises(ValueError, match="size cap"):
            read_bounded_text(f, max_bytes=4)

    # to_lsp_position encodings and out-of-range line
    txt = "a😀b\n"
    assert to_lsp_position("", 1, 1, "utf-16") == {"line": 0, "character": 0}
    assert to_lsp_position(txt, 5, 3, "utf-16") == {"line": 4, "character": 2}
    assert to_lsp_position(txt, 1, 3, "utf-16") == {"line": 0, "character": 3}  # surrogate pair = 2 utf-16 units
    assert to_lsp_position(txt, 1, 3, "utf-8") == {"line": 0, "character": 5}  # 1 + 4 utf-8 bytes
    assert to_lsp_position(txt, 1, 3, "utf-32") == {"line": 0, "character": 2}

    # validate_workspace_file: relative path, temp dir allowed, OSError on resolve, secret & .git rejection
    rel_file = tmp_path / "mod.py"
    rel_file.write_text("pass\n", encoding="utf-8")
    assert validate_workspace_file("mod.py", tmp_path) == rel_file.resolve()

    import tempfile

    with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as tf:
        temp_p = Path(tf.name)
    try:
        assert validate_workspace_file(temp_p, tmp_path, allow_temp_dir=True) == temp_p.resolve()
    finally:
        temp_p.unlink(missing_ok=True)

    # Candidate outside workspace & outside temp_dir with allow_temp_dir=True
    outside_p = Path("Z:/not_in_workspace_or_temp/foo.py") if sys.platform == "win32" else Path("/opt/outside/foo.py")
    with pytest.raises(SecurityViolationError):
        validate_workspace_file(outside_p, tmp_path, allow_temp_dir=True)

    # OSError during candidate.resolve() in allow_temp_dir branch
    orig_resolve = Path.resolve

    def _resolve_maybe_fail(self_p: Path, *args: object, **kwargs: object) -> Path:
        if self_p.name == "ose_trigger.py":
            raise OSError("resolve err")
        return orig_resolve(self_p)

    ose_file = tmp_path / "ose_trigger.py"
    ose_file.write_text("pass\n", encoding="utf-8")
    with patch.object(Path, "resolve", _resolve_maybe_fail):
        with pytest.raises(OSError):
            validate_workspace_file(ose_file, tmp_path, allow_temp_dir=True)

    # Protected secret & .git files rejected
    env_file = tmp_path / ".env"
    env_file.write_text("SECRET=1\n", encoding="utf-8")
    with pytest.raises(SecurityViolationError):
        validate_workspace_file(env_file, tmp_path)

    git_dir = tmp_path / ".git"
    git_dir.mkdir()
    git_cfg = git_dir / "config"
    git_cfg.write_text("[core]\n", encoding="utf-8")
    with pytest.raises(SecurityViolationError):
        validate_workspace_file(git_cfg, tmp_path)


def test_ast_fallback_all_branches(tmp_path: Path) -> None:
    # search_workspace_for_symbol when src/ missing
    assert search_workspace_for_symbol(tmp_path, "Foo") == []

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "notes.txt").write_text("ignore", encoding="utf-8")
    (src_dir / ".env").write_text("def Hidden(): pass\n", encoding="utf-8")
    (src_dir / "sym_a.py").write_text("def MyTarget():\n    return 1\n", encoding="utf-8")
    (src_dir / "sym_b.py").write_text("class MyTarget:\n    pass\n", encoding="utf-8")

    # Skip symlink dir / file checks by mocking is_symlink on a fake path
    orig_is_symlink = Path.is_symlink

    def _fake_symlink(self_p: Path) -> bool:
        if self_p.name == "sym_b.py":
            return True
        return orig_is_symlink(self_p)

    with patch.object(Path, "is_symlink", _fake_symlink):
        found = search_workspace_for_symbol(tmp_path, "MyTarget", max_results=1)
    assert len(found) == 1

    # Also test max_results=5 when no match in sym_a.py & sym_b.py is a symlink
    with patch.object(Path, "is_symlink", _fake_symlink):
        assert search_workspace_for_symbol(tmp_path, "NoSuchSym", max_results=5) == []

    # Unreadable file inside src/ hits except Exception: continue
    orig_read_bounded = sys.modules["monika.infrastructure.lsp.ast_fallback"].read_bounded_text

    def _fail_read_sym_a(p: Path) -> str:
        if p.name == "sym_a.py":
            raise OSError("unreadable")
        return orig_read_bounded(p)

    with patch("monika.infrastructure.lsp.ast_fallback.read_bounded_text", side_effect=_fail_read_sym_a):
        found_after_err = search_workspace_for_symbol(tmp_path, "MyTarget", max_results=5)
    assert len(found_after_err) == 1

    # max_results higher returns across files and skips .env (SecurityViolationError caught)
    found_all = search_workspace_for_symbol(tmp_path, "MyTarget", max_results=5)
    assert len(found_all) == 2

    # SyntaxError -> error result
    bad_py = tmp_path / "bad.py"
    bad_py.write_text("def broken(:\n", encoding="utf-8")
    err_res = query_python_ast_fallback(tmp_path, False, "hover", bad_py, 1, 1)
    assert err_res.status == "error"

    # Hover on async def, class, and unknown symbol + out-of-range line
    mod_py = tmp_path / "mod.py"
    mod_py.write_text(
        "async def run_job():\n    return 1\n\nclass Engine:\n    pass\n\ncall_missing = MyTarget()\n",
        encoding="utf-8",
    )
    h_async = query_python_ast_fallback(tmp_path, False, "hover", mod_py, 1, 12)
    assert "async def run_job" in (h_async.hover_text or "")

    h_unknown = query_python_ast_fallback(tmp_path, False, "hover", mod_py, 99, 1)
    assert h_unknown.hover_text == "Symbol: ``"

    # goToDefinition falling back to workspace search
    d_ws = query_python_ast_fallback(tmp_path, False, "goToDefinition", mod_py, 7, 17)
    assert len(d_ws.locations) == 2

    # findReferences with partial-word collision (`run_job_extra`) and empty symbol line
    ref_py = tmp_path / "refs.py"
    ref_py.write_text("val = 1\nval_extra = 2\nother = val + 3\n", encoding="utf-8")
    r_ok = query_python_ast_fallback(tmp_path, False, "findReferences", ref_py, 1, 1)
    assert len(r_ok.locations) == 2
    r_empty = query_python_ast_fallback(tmp_path, False, "findReferences", ref_py, 99, 1)
    assert r_empty.locations == []

    # Unsupported operation -> error
    u_res = query_python_ast_fallback(tmp_path, False, "rename", ref_py, 1, 1)
    assert u_res.status == "error"


@pytest.mark.asyncio
async def test_lsp_client_process_full_coverage(tmp_path: Path) -> None:
    proc_client = LspClientProcess("pyright", ["pyright-langserver", "--stdio"], tmp_path)

    # Start failure (create_subprocess_exec raises)
    with patch("asyncio.create_subprocess_exec", AsyncMock(side_effect=OSError("no bin"))):
        assert await proc_client.start() is False

    # Not running checks on _write_frame, _send_request, _send_notification
    with pytest.raises(RuntimeError, match="not running"):
        await proc_client._write_frame({"jsonrpc": "2.0"})
    with pytest.raises(RuntimeError, match="not running"):
        await proc_client._send_request("x", {})
    await proc_client._send_notification("x", {})

    # _drain_stderr & _read_loop edge cases when process is None
    await proc_client._drain_stderr()
    await proc_client._read_loop()

    # Fake process with real asyncio.StreamReader & mocked stdin
    stdout_reader = asyncio.StreamReader()
    stderr_reader = asyncio.StreamReader()
    written_frames: list[bytes] = []

    fake_stdin = MagicMock()
    fake_stdin.write = lambda b: written_frames.append(b)
    fake_stdin.drain = AsyncMock()
    fake_stdin.close = MagicMock()

    fake_proc = MagicMock()
    fake_proc.pid = 1234
    fake_proc.returncode = None
    fake_proc.stdin = fake_stdin
    fake_proc.stdout = stdout_reader
    fake_proc.stderr = stderr_reader
    fake_proc.terminate = MagicMock()
    fake_proc.kill = MagicMock()
    fake_proc.wait = AsyncMock(return_value=0)

    def _frame(obj: object) -> bytes:
        body = json.dumps(obj).encode("utf-8") if not isinstance(obj, bytes) else obj
        return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body

    # Test start() returning error response -> False
    async def _feed_init_error() -> None:
        await asyncio.sleep(0.01)
        stdout_reader.feed_data(_frame({"jsonrpc": "2.0", "id": 1, "error": {"code": -1}}))
        stdout_reader.feed_eof()
        stderr_reader.feed_data(b"warn line\n")
        stderr_reader.feed_eof()

    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=fake_proc)):
        feeder = asyncio.create_task(_feed_init_error())
        assert await proc_client.start() is False
        await feeder

    # Reset streams for successful start() + already-running start() + full _read_loop protocol cases
    stdout_reader = asyncio.StreamReader()
    stderr_reader = asyncio.StreamReader()
    fake_proc.stdout = stdout_reader
    fake_proc.stderr = stderr_reader
    proc_client._next_id = 1

    async def _feed_init_ok() -> None:
        await asyncio.sleep(0.01)
        stdout_reader.feed_data(
            _frame({"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {"positionEncoding": "utf-8"}}})
        )

    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=fake_proc)):
        feeder2 = asyncio.create_task(_feed_init_ok())
        assert await proc_client.start() is True
        await feeder2
        assert proc_client.position_encoding == "utf-8"
        # Calling start() again while running & initialized returns True immediately
        assert await proc_client.start() is True

        # Feed: empty header block (no content-length), invalid JSON, non-dict JSON, unknown id, valid query response
        py_file = tmp_path / "app.py"
        py_file.write_text("def f():\n    pass\n", encoding="utf-8")

        async def _feed_query_responses() -> None:
            while 2 not in proc_client._pending_requests:
                await asyncio.sleep(0.005)
            # Empty header block (content_length is None -> continue)
            stdout_reader.feed_data(b"\r\n")
            # Invalid JSON
            stdout_reader.feed_data(b"Content-Length: 4\r\n\r\n{bad")
            # Non-dict JSON
            stdout_reader.feed_data(_frame([1, 2, 3]))
            # Unknown msg_id
            stdout_reader.feed_data(_frame({"jsonrpc": "2.0", "id": 999, "result": None}))
            # Actual query id=2
            stdout_reader.feed_data(_frame({"jsonrpc": "2.0", "id": 2, "result": {"contents": "doc"}}))

        q_feeder = asyncio.create_task(_feed_query_responses())
        q_res = await proc_client.query("hover", py_file, 1, 5)
        await q_feeder
        assert q_res is not None and q_res["result"]["contents"] == "doc"

        # Unsupported operation raises ValueError
        with pytest.raises(ValueError, match="Unsupported LSP operation"):
            await proc_client.query("badOp", py_file, 1, 1)

        # findReferences + sync_file didChange + LRU eviction + non-file + close_file
        async def _feed_ref_response() -> None:
            while 3 not in proc_client._pending_requests:
                await asyncio.sleep(0.005)
            stdout_reader.feed_data(_frame({"jsonrpc": "2.0", "id": 3, "result": []}))

        ref_feeder = asyncio.create_task(_feed_ref_response())
        ref_res = await proc_client.query("findReferences", py_file, 1, 5)
        await ref_feeder
        assert ref_res is not None

        for idx in range(_MAX_OPENED_FILES + 1):
            p = tmp_path / f"f_{idx}.py"
            p.write_text("x = 1\n", encoding="utf-8")
            await proc_client.sync_file(p)
        await proc_client.sync_file(py_file)  # didChange
        await proc_client.sync_file(tmp_path / "missing.py")  # not regular file
        await proc_client.close_file(py_file)
        await proc_client.close_file(tmp_path / "never_opened.py")

        # _send_request timeout & write exception + _send_notification write exception
        assert await proc_client._send_request("textDocument/hover", {}, timeout_seconds=0.01) is None

        fake_stdin.drain = AsyncMock(side_effect=RuntimeError("pipe closed"))
        assert await proc_client._send_request("textDocument/hover", {}) is None
        await proc_client._send_notification("exit", {})
        fake_stdin.drain = AsyncMock()

        # Pending future rejected when _read_loop hits oversized content-length & closes
        pending = asyncio.create_task(proc_client._send_request("textDocument/definition", {}, timeout_seconds=5.0))
        await asyncio.sleep(0.01)
        stdout_reader.feed_data(f"Content-Length: {_MAX_CONTENT_LENGTH_BYTES + 1}\r\n\r\n".encode("ascii"))
        assert await pending is None

        # _read_loop header limit, malformed Content-Length, mid-header EOF, done future ignored, CancelledError, and error
        for bad_hdr_stream in (
            b"".join(b"X-H: 1\r\n" for _ in range(_MAX_HEADER_LINES + 1)),
            b"Content-Length: abc\r\n\r\n",
            b"Content-Length: 5",
        ):
            r = asyncio.StreamReader()
            r.feed_data(bad_hdr_stream)
            if bad_hdr_stream == b"Content-Length: 5":
                r.feed_eof()
            fake_proc.stdout = r
            await proc_client._read_loop()

        # Response arriving for an already-done future
        done_fut = asyncio.get_running_loop().create_future()
        done_fut.set_result("already")
        proc_client._pending_requests[555] = done_fut
        r_done = asyncio.StreamReader()
        r_done.feed_data(_frame({"jsonrpc": "2.0", "id": 555, "result": {}}))
        r_done.feed_eof()
        fake_proc.stdout = r_done
        await proc_client._read_loop()

        # CancelledError in _read_loop
        cancel_r = MagicMock()
        cancel_r.at_eof.return_value = False
        cancel_r.readline = AsyncMock(side_effect=asyncio.CancelledError())
        fake_proc.stdout = cancel_r
        with pytest.raises(asyncio.CancelledError):
            await proc_client._read_loop()

        err_r = MagicMock()
        err_r.at_eof.return_value = False
        err_r.readline = AsyncMock(side_effect=RuntimeError("stream boom"))
        fake_proc.stdout = err_r
        f777 = asyncio.get_running_loop().create_future()
        f778 = asyncio.get_running_loop().create_future()
        f778.set_result("done")
        proc_client._pending_requests[777] = f777
        proc_client._pending_requests[778] = f778
        await proc_client._read_loop()
        assert proc_client._pending_requests == {}
        assert f777.exception() is not None  # mark retrieved

        # _drain_stderr empty chunk & error branch
        empty_stderr = MagicMock()
        empty_stderr.at_eof.return_value = False
        empty_stderr.read = AsyncMock(return_value=b"")
        fake_proc.stderr = empty_stderr
        await proc_client._drain_stderr()

        err_stderr = MagicMock()
        err_stderr.at_eof.return_value = False
        err_stderr.read = AsyncMock(side_effect=RuntimeError("stderr boom"))
        fake_proc.stderr = err_stderr
        await proc_client._drain_stderr()

        # stop() with terminate/wait timeout -> kill & close exceptions swallowed + already-done future
        fake_proc.stdin.close = MagicMock(side_effect=RuntimeError("stdin close err"))
        fake_proc.wait = AsyncMock(side_effect=asyncio.TimeoutError())
        fake_proc.kill = MagicMock(side_effect=RuntimeError("kill err"))
        f888 = asyncio.get_running_loop().create_future()
        f889 = asyncio.get_running_loop().create_future()
        f889.set_result("done")
        proc_client._pending_requests[888] = f888
        proc_client._pending_requests[889] = f889
        with patch.object(fake_stdin, "write", side_effect=RuntimeError("exit err")):
            await proc_client.stop()
        assert f888.exception() is not None

        # _stop_unlocked when process.stdin is None
        proc_client.process = MagicMock(stdin=None, terminate=MagicMock(), wait=AsyncMock())
        await proc_client._stop_unlocked()


@pytest.mark.asyncio
async def test_lsp_coordinator_full_coverage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    svc = LspService(workspace_root=tmp_path)

    # _find_local_bin finds local venv/Scripts/pyright-langserver.cmd and PATH fallback
    venv_scripts = tmp_path / "venv" / "Scripts"
    venv_scripts.mkdir(parents=True)
    cmd_bin = venv_scripts / "pyright-langserver.cmd"
    cmd_bin.write_text("@echo off\n", encoding="utf-8")
    with monkeypatch.context() as mp:
        mp.setattr(coord_mod.sys, "platform", "win32")
        assert svc._find_local_bin("pyright-langserver") == str(cmd_bin)
        assert svc._resolve_server_command(".py")[0] == "pyright"

        # ts-langserver .cmd, then remove local .cmd bins to test shutil.which fallback
        ts_bin = venv_scripts / "typescript-language-server.cmd"
        ts_bin.write_text("@echo off\n", encoding="utf-8")
        assert svc._resolve_server_command(".ts")[0] == "typescript"
    cmd_bin.unlink()
    ts_bin.unlink()

    with patch("shutil.which", side_effect=lambda c: "rust-analyzer" if c == "rust-analyzer" else None):
        assert svc._resolve_server_command(".rs") == ("rust-analyzer", ["rust-analyzer"])
    with patch(
        "shutil.which",
        side_effect=lambda c: "typescript-language-server" if c == "typescript-language-server" else None,
    ):
        assert svc._resolve_server_command(".ts") == ("typescript", ["typescript-language-server", "--stdio"])
    with patch("shutil.which", side_effect=lambda c: "pyright-langserver" if c == "pyright-langserver" else None):
        assert svc._resolve_server_command(".py") == ("pyright", ["pyright-langserver", "--stdio"])

    # Check coordinator PATH fallback and missing commands
    with patch("shutil.which", side_effect=lambda c: "/usr/bin/mytool" if c == "mytool" else None):
        assert svc._find_local_bin("mytool") == "/usr/bin/mytool"
    with patch("shutil.which", return_value=None):
        assert svc._find_local_bin("definitely_missing_bin_xyz") is None
        assert svc._resolve_server_command(".rs") is None
        assert svc._resolve_server_command(".ts") is None
        assert svc._resolve_server_command(".unknown") is None

    # _get_or_create_server: start fails -> backoff; backoff active -> None; start succeeds -> cached
    fake_client = MagicMock()
    fake_client.start = AsyncMock(return_value=False)
    fake_client.process = MagicMock(returncode=None)
    fake_client.name = "pyright"
    fake_client.stop = AsyncMock()
    with (
        patch("shutil.which", side_effect=lambda c: "pyright-langserver" if c == "pyright-langserver" else None),
        patch.object(coord_mod, "LspClientProcess", return_value=fake_client),
    ):
        assert await svc._get_or_create_server(".py") is None
        # Immediate retry hits active backoff window -> None without calling start() again
        assert await svc._get_or_create_server(".py") is None
        svc._restart_backoff_until.clear()
        fake_client.start = AsyncMock(return_value=True)
        srv = await svc._get_or_create_server(".py")
        assert srv is fake_client
        # Subsequent call returns cached live server
        assert await svc._get_or_create_server(".py") is fake_client

    # query() security violation, oversized file, non-py without server
    sec_res = await svc.query("hover", "../outside.py", 1, 1)
    assert sec_res.status == "error"

    big_py = tmp_path / "big.py"
    big_py.write_text("x = 1\n", encoding="utf-8")
    with patch.object(Path, "stat", return_value=MagicMock(st_size=_MAX_FILE_BYTES + 1)):
        big_res = await svc.query("hover", big_py, 1, 1)
    assert big_res.status == "error" and "size cap" in (big_res.error or "")

    ts_file = tmp_path / "index.ts"
    ts_file.write_text("const a = 1;\n", encoding="utf-8")
    with patch("shutil.which", return_value=None):
        ts_res = await svc.query("hover", ts_file, 1, 1)
    assert ts_res.status == "error"

    # Server query: result, error response -> AST fallback, exception -> AST fallback
    ok_py = tmp_path / "ok.py"
    ok_py.write_text("def hello():\n    pass\n", encoding="utf-8")
    with patch("shutil.which", side_effect=lambda c: "pyright-langserver" if c == "pyright-langserver" else None):
        fake_client.query = AsyncMock(return_value={"result": {"contents": {"value": "hi"}}})
        res_srv = await svc.query("hover", ok_py, 1, 5)
        assert res_srv.status == "ok" and res_srv.hover_text == "hi"

        fake_client.query = AsyncMock(return_value={"error": {"message": "fail"}})
        res_err_fallback = await svc.query("hover", ok_py, 1, 5)
        assert res_err_fallback.server == "python-ast-fallback"

        fake_client.query = AsyncMock(side_effect=RuntimeError("rpc crash"))
        res_exc_fallback = await svc.query("hover", ok_py, 1, 5)
        assert res_exc_fallback.server == "python-ast-fallback"

        fake_client.query = AsyncMock(return_value={})
        res_empty_rpc = await svc.query("hover", ok_py, 1, 5)
        assert res_empty_rpc.server == "python-ast-fallback"
    assert svc._format_lsp_result("hover", "p", {"contents": 123}).hover_text == ""

    # _format_lsp_result variants
    assert svc._format_lsp_result("hover", "p", None).details["found"] == 0
    assert svc._format_lsp_result("hover", "p", {"contents": "plain"}).hover_text == "plain"
    assert svc._format_lsp_result("hover", "p", {"contents": [{"value": "a"}, "b"]}).hover_text == "a\n\nb"
    locs = svc._format_lsp_result(
        "goToDefinition",
        "p",
        [
            "skip-non-dict",
            {"range": {}},  # missing uri
            {
                "targetUri": ok_py.as_uri(),
                "targetSelectionRange": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 3}},
            },
        ],
    )
    assert len(locs.locations) == 1

    # _search_workspace_for_symbol & close() & singleton
    assert svc._search_workspace_for_symbol("Missing") == []
    await svc.close()

    coord_mod._GLOBAL_LSP_SERVICE = None
    g1 = get_lsp_service()
    g2 = get_lsp_service()
    assert g1 is g2
    await g1.close()
    coord_mod._GLOBAL_LSP_SERVICE = None
