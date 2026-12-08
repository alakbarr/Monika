"""Unit and real-subprocess tests for isolated MT5 worker entrypoint."""

from __future__ import annotations

import io
import logging
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import numpy as np
import pytest

from monika.infrastructure.brokers.mt5 import _ipc_protocol as proto
from monika.infrastructure.brokers.mt5 import _worker_entry as we


def _run_loop_roundtrip(
    requests: list[dict[str, Any]],
    ops: dict[str, Any],
    *,
    with_logs: bool = True,
) -> list[tuple[dict[str, Any], list[bytes]]]:
    in_buf = io.BytesIO()
    for req in requests:
        proto.write_frame(in_buf, req)
    in_buf.seek(0)
    out_buf = io.BytesIO()

    cap = we._CaptureLogHandler() if with_logs else None
    if cap is not None:
        cap.setFormatter(logging.Formatter("%(message)s"))
    we.run_worker_loop(in_buf, out_buf, ops, log_capture=cap, trade_mode_reader=lambda: 0)

    out_buf.seek(0)
    responses: list[tuple[dict[str, Any], list[bytes]]] = []
    while out_buf.tell() < len(out_buf.getvalue()):
        responses.append(proto.read_frame(out_buf))
    return responses


def test_worker_loop_all_branches_and_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.infrastructure.brokers.mt5 import primitives

    monkeypatch.setattr(primitives, "_LAST_CONNECTED_TRADE_MODE", None)
    reg = we.build_op_registry()
    assert "__ping__" in reg and reg["__ping__"]() == "pong"
    for expected in (
        "_connect",
        "_disconnect",
        "_place_order",
        "_copy_rates_from_pos",
        "_get_terminal_info",
        "_probe_vix_sync",
    ):
        assert expected in reg

    assert we._current_trade_mode() is None
    monkeypatch.setattr(primitives, "_LAST_CONNECTED_TRADE_MODE", 0)
    assert we._current_trade_mode() == 0
    monkeypatch.setattr(primitives, "_LAST_CONNECTED_TRADE_MODE", True)
    assert we._current_trade_mode() is None

    def _echo_array(n: int) -> np.ndarray:
        logging.getLogger("TradingAgent.MT5.WorkerTest").info(f"producing {n}")
        return np.arange(n, dtype=np.int64)

    def _fail_op() -> None:
        raise RuntimeError("boom inside worker")

    cap_logger = logging.getLogger("TradingAgent.MT5.WorkerTest")
    cap_handler = we._CaptureLogHandler()
    cap_handler.setFormatter(logging.Formatter("%(message)s"))
    cap_logger.addHandler(cap_handler)
    cap_logger.setLevel(logging.INFO)
    try:
        ops = {
            "__ping__": we._ping,
            "echo_arr": _echo_array,
            "fail_op": _fail_op,
            "_disconnect": lambda: None,
        }
        resps = _run_loop_roundtrip(
            [
                {"id": 1, "op": "__ping__", "args": [], "kwargs": {}},
                {"id": 2, "op": "echo_arr", "args": [3], "kwargs": {}},
                {"id": 3, "op": "not_allowed", "args": [], "kwargs": {}},
                {"id": 4, "op": "fail_op", "args": [], "kwargs": {}},
                {"id": 5, "op": "__shutdown__", "args": [], "kwargs": {}},
            ],
            ops,
            with_logs=True,
        )
    finally:
        cap_logger.removeHandler(cap_handler)

    assert len(resps) == 5
    assert proto.decode_value(resps[0][0]["result"], resps[0][1]) == "pong"
    assert np.array_equal(proto.decode_value(resps[1][0]["result"], resps[1][1]), np.array([0, 1, 2], dtype=np.int64))
    assert resps[2][0]["ok"] is False and resps[2][0]["err_type"] == "ValueError"
    assert resps[3][0]["ok"] is False and resps[3][0]["err_type"] == "RuntimeError"
    assert resps[4][0]["ok"] is True and resps[4][0]["trade_mode"] is None

    # No log_capture + failing _disconnect + no _disconnect + EOF exit
    resps_no_logs = _run_loop_roundtrip(
        [
            {"id": 10, "op": "not_allowed"},
            {"id": 11, "op": "fail_op"},
            {"id": 12, "op": "__shutdown__"},
        ],
        {"fail_op": _fail_op, "_disconnect": lambda: (_ for _ in ()).throw(RuntimeError("disc fail"))},
        with_logs=False,
    )
    assert len(resps_no_logs) == 3

    resps_disc_err_logged = _run_loop_roundtrip(
        [{"id": 13, "op": "__shutdown__"}],
        {"_disconnect": lambda: (_ for _ in ()).throw(RuntimeError("disc fail"))},
        with_logs=True,
    )
    assert resps_disc_err_logged[0][0]["ok"] is True

    # Shutdown without _disconnect + immediate EOF without __shutdown__
    resps_eof = _run_loop_roundtrip([{"id": 14, "op": "__ping__"}], {"__ping__": we._ping}, with_logs=False)
    assert len(resps_eof) == 1
    resps_no_disc = _run_loop_roundtrip([{"id": 15, "op": "__shutdown__"}], {}, with_logs=False)
    assert len(resps_no_disc) == 1


def test_worker_entry_main_isolation_with_mocked_fds(monkeypatch: pytest.MonkeyPatch) -> None:
    in_buf = io.BytesIO()
    proto.write_frame(in_buf, {"id": 1, "op": "__ping__", "args": [], "kwargs": {}})
    in_buf.seek(0)
    out_buf = io.BytesIO()

    class _ClosingIn:
        def __init__(self, target: io.BytesIO) -> None:
            self._t = target

        def read(self, n: int) -> bytes:
            return self._t.read(n)

        def close(self) -> None:
            return None

    fake_in = _ClosingIn(in_buf)

    class _ClosingOut:
        def __init__(self, target: io.BytesIO) -> None:
            self._t = target

        def write(self, data: bytes) -> int:
            return self._t.write(data)

        def flush(self) -> None:
            self._t.flush()

        def close(self) -> None:
            raise OSError("close failed")

    fake_out = _ClosingOut(out_buf)
    monkeypatch.setattr(we.os, "dup", lambda fd: fd + 10)
    monkeypatch.setattr(we.os, "dup2", lambda _a, _b: None)
    monkeypatch.setattr(we.os, "fdopen", lambda fd, *_a, **_kw: fake_in if fd == 10 else fake_out)
    monkeypatch.setattr(we, "build_op_registry", lambda: {"__ping__": we._ping})
    orig_root_handlers = list(logging.getLogger().handlers)
    orig_stdout = sys.stdout
    try:
        we.main()
    finally:
        sys.stdout = orig_stdout
        root_l = logging.getLogger()
        root_l.handlers.clear()
        root_l.handlers.extend(orig_root_handlers)

    out_buf.seek(0)
    resp, _ = proto.read_frame(out_buf)
    assert resp["ok"] is True and resp["result"] == "pong"

    # Exercise if src_root not in sys.path and if __name__ == "__main__": main()
    import runpy

    src_root = str(Path(we.__file__).resolve().parents[4])
    trimmed_path = [p for p in sys.path if p != src_root]
    in_buf2 = io.BytesIO()
    in_buf2.seek(0)
    monkeypatch.setattr(sys, "path", trimmed_path)
    monkeypatch.setattr(os, "dup", lambda fd: fd + 10)
    monkeypatch.setattr(os, "dup2", lambda _a, _b: None)
    monkeypatch.setattr(os, "fdopen", lambda fd, *_a, **_kw: _ClosingIn(in_buf2) if fd == 10 else io.BytesIO())
    try:
        runpy.run_path(str(Path(we.__file__).resolve()), run_name="__main__")
    finally:
        sys.stdout = orig_stdout
        root_l = logging.getLogger()
        root_l.handlers.clear()
        root_l.handlers.extend(orig_root_handlers)
    assert src_root in sys.path


def test_worker_entry_real_subprocess_roundtrip() -> None:
    """Spawn the real _worker_entry.py process over OS pipes and verify __ping__ + __shutdown__."""
    worker_path = Path(we.__file__).resolve()
    env = os.environ.copy()
    env.pop("COVERAGE_PROCESS_START", None)
    proc = subprocess.Popen(
        [sys.executable, "-u", str(worker_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        env=env,
    )
    try:
        assert proc.stdin is not None and proc.stdout is not None
        proto.write_frame(proc.stdin, {"id": 1, "op": "__ping__", "args": [], "kwargs": {}})
        resp, _ = proto.read_frame(proc.stdout)
        assert resp["id"] == 1 and resp["ok"] is True and resp["result"] == "pong"

        proto.write_frame(proc.stdin, {"id": 2, "op": "__shutdown__", "args": [], "kwargs": {}})
        resp2, _ = proto.read_frame(proc.stdout)
        assert resp2["id"] == 2 and resp2["ok"] is True
        rc = proc.wait(timeout=5.0)
        assert rc == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)
