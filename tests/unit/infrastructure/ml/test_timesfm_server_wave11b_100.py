"""Wave 11B tests closing edge coverage gaps in infrastructure/ml/timesfm/server.py."""

from __future__ import annotations

import os
from pathlib import Path
import socket
import sys

from fastapi import HTTPException
import pytest

from monika.infrastructure.ml.timesfm import server as srv


def test_timesfm_server_os_and_port_guards(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(srv, "get_timesfm_run_dir", lambda: tmp_path / "run")
    monkeypatch.setattr(os, "name", "nt")
    d = srv._resolve_run_dir()
    assert d.is_dir()

    tok = srv._init_sidecar_auth_token(d)
    assert len(tok) >= 10

    monkeypatch.setattr(socket, "SO_EXCLUSIVEADDRUSE", 4, raising=False)
    monkeypatch.setattr(socket.socket, "setsockopt", lambda *_a, **_k: None)
    monkeypatch.setattr(socket.socket, "bind", lambda *_a, **_k: None)
    srv._assert_port_available("127.0.0.1", 8999)


def test_timesfm_server_batch_errors_and_main_guards(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Covariate length mismatch/overflow (307->315)
    bad_req = srv.BatchPredictRequest(
        items=[
            srv.PredictRequest(
                context=[float(i) for i in range(12)],
                horizon=2,
                past_future_covariates=[[]],
            )
        ]
    )
    with pytest.raises(HTTPException) as exc_cov:
        srv._validate_predict_item(bad_req.items[0])
    assert exc_cov.value.status_code == 400

    # Generic exception in predict_batch returns 500 (522-526)
    class _BoomModel:
        def forecast(self, *_a, **_k):
            raise RuntimeError("boom")

        def predict(self, *_a, **_k):
            raise RuntimeError("boom")

    monkeypatch.setattr(srv, "_ensure_model_ready", lambda: _BoomModel())
    ok_req = srv.BatchPredictRequest(items=[srv.PredictRequest(context=[float(i) for i in range(12)], horizon=2)])
    with pytest.raises(HTTPException) as exc_500:
        srv.predict_batch(ok_req)
    assert exc_500.value.status_code == 500

    # main() lock timeout returns 3 (590-592)
    from monika.core.primitives import file_lock as fl_mod

    monkeypatch.setattr(srv, "_resolve_run_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "argv", ["server", "--host", "127.0.0.1", "--port", "8011"])

    class _BusyLock:
        def __init__(self, *_a, **_k) -> None:
            pass

        def __enter__(self):
            raise TimeoutError("busy")

        def __exit__(self, *_a) -> None:
            return None

    monkeypatch.setattr(fl_mod, "FileLockGuard", _BusyLock)
    assert srv.main() == 3

    # main() port bind failure releases lock and returns 3 (597-600)
    exited = {"ok": False}

    class _FreeLock:
        def __init__(self, *_a, **_k) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a) -> None:
            exited["ok"] = True

    monkeypatch.setattr(fl_mod, "FileLockGuard", _FreeLock)
    monkeypatch.setattr(srv, "_assert_port_available", lambda *_a: (_ for _ in ()).throw(RuntimeError("in use")))
    assert srv.main() == 3 and exited["ok"] is True
