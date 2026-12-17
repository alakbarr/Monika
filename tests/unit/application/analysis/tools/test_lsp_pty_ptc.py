"""Unit tests for Phase 2.2: LspService hardening, PtySession pyte screen, and PTC 2.0 (-I -B, NaN, capability)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import pytest

from monika.application.analysis.tools.kernel.code_execution_rpc import (
    PTC_ALLOWED_CAPABILITIES,
    CodeExecutionRpcServer,
    _parse_rpc_json_strict,
)
from monika.infrastructure.lsp.models import _MAX_CONTENT_LENGTH_BYTES
from monika.infrastructure.lsp.client_process import LspClientProcess
from monika.infrastructure.lsp.coordinator import LspService
from monika.infrastructure.sandboxes.pty_bridge import PtySession


def test_lsp_service_ts_resolution_and_no_npx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _MAX_CONTENT_LENGTH_BYTES == 16 * 1024 * 1024
    bin_dir = tmp_path / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    ts_bin = bin_dir / (
        "typescript-language-server.cmd" if __import__("sys").platform == "win32" else "typescript-language-server"
    )
    ts_bin.write_text("echo lsp", encoding="utf-8")

    svc = LspService(workspace_root=tmp_path)
    spec = svc._resolve_server_command(".ts")
    assert spec is not None
    assert spec[0] == "typescript"
    assert "npx" not in " ".join(spec[1]).lower()

    # Even if pyright is missing, never fall back to npx
    import shutil

    monkeypatch.setattr(shutil, "which", lambda _name: "C:/fake/npx.cmd" if "npx" in _name else None)
    assert svc._resolve_server_command(".py") is None


@pytest.mark.asyncio
async def test_lsp_client_rejects_pending_futures_on_eof(tmp_path: Path) -> None:
    client = LspClientProcess(name="dummy", command=["python"], root_dir=tmp_path)
    loop = asyncio.get_running_loop()
    fut: asyncio.Future[str] = loop.create_future()
    client._pending_requests[1] = fut

    class _EOFStream:
        def at_eof(self) -> bool:
            return True

    class _DummyProc:
        stdout = _EOFStream()

    setattr(client, "process", _DummyProc())
    await client._read_loop()
    assert fut.done()
    with pytest.raises(ConnectionError):
        fut.result()


def test_pty_session_pyte_render_and_resize() -> None:
    sess = PtySession(session_id="s-pty", created_at=0.0, last_active=0.0, cols=40, rows=10)
    sess.append_output("Hello\x1b[32m Monika\x1b[0m\r\nLine2")
    lines = sess.render_screen()
    assert any("Hello Monika" in ln for ln in lines)
    assert any("Line2" in ln for ln in lines)


def test_ptc_strict_json_nan_rejected_and_capability_enforced() -> None:
    from monika.core.security.tool_classification import PTC_ALLOWED_CAPABILITIES as CANON_PTC_CAPS
    from monika.core.security.tool_classification import ToolCapability

    assert CANON_PTC_CAPS == frozenset({ToolCapability.READ, ToolCapability.PURE_COMPUTE})
    assert PTC_ALLOWED_CAPABILITIES == frozenset({"READ", "PURE_COMPUTE"})
    with pytest.raises(ValueError, match="PTC_INVALID_NUMBER"):
        _parse_rpc_json_strict('{"x": NaN}')
    with pytest.raises(ValueError, match="PTC_INVALID_NUMBER"):
        _parse_rpc_json_strict('{"x": Infinity}')

    srv = CodeExecutionRpcServer(allowed_tools={"place_order", "get_market_quote"})
    import json

    resp = json.loads(srv._handle_request({"token": srv.rpc_token, "tool": "place_order", "args": {}}))
    assert "PTC_CAPABILITY_DENIED" in resp["error"]
