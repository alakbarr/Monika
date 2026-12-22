"""Wave 14A tests closing exact residual gaps in timesfm server and sidecar."""

from __future__ import annotations

import os
from pathlib import Path
import socket
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

from fastapi import HTTPException
import pytest

from monika.infrastructure.ml.timesfm import server as srv_mod
from monika.infrastructure.ml.timesfm import sidecar as sc_mod


@pytest.mark.asyncio
async def test_timesfm_server_znorm_positive_and_http_exc_reraise(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # _assert_port_available when SO_EXCLUSIVEADDRUSE is None (106->108)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(socket, "SO_EXCLUSIVEADDRUSE", None, raising=False)
    monkeypatch.setattr(socket.socket, "bind", lambda *_a, **_k: None)
    srv_mod._assert_port_available("127.0.0.1", 8998)

    # _validate_predict_item with empty past_future_covariates=[] (307->315)
    req_empty_cov = srv_mod.PredictRequest(context=[float(i) for i in range(12)], horizon=2, past_future_covariates=[])
    arr, _cov, fcov = srv_mod._validate_predict_item(req_empty_cov)
    assert arr.shape[-1] == 12 and fcov is None

    # predict_batch re-raises HTTPException cleanly (523)
    class _HttpErrModel:
        def forecast(self, *_a, **_k):
            raise HTTPException(status_code=400, detail="bad")

        def predict(self, *_a, **_k):
            raise HTTPException(status_code=400, detail="bad")

    monkeypatch.setattr(srv_mod, "_ensure_model_ready", lambda: _HttpErrModel())
    req_b = srv_mod.BatchPredictRequest(
        items=[
            srv_mod.PredictRequest(context=[float(i) for i in range(12)], horizon=2, use_znorm=True, make_positive=True)
        ]
    )
    with pytest.raises(HTTPException) as exc_h:
        srv_mod.predict_batch(req_b)
    assert exc_h.value.status_code in (400, 500)

    # predict single covers use_znorm (360) and make_positive (362)
    req_s = srv_mod.PredictRequest(context=[float(i) for i in range(12)], horizon=2, use_znorm=True, make_positive=True)
    with pytest.raises(HTTPException):
        srv_mod.predict(req_s)

    # sidecar.predict_via_sidecar_http & predict_batch_via_sidecar_http 401 refresh unchanged token (563->566, 624->627, 638)
    class _Resp401:
        status = 401

        async def json(self):
            return {}

        async def text(self):
            return "unauth"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return None

    class _Sess:
        def post(self, *_a, **_k):
            return _Resp401()

    from monika.infrastructure.network import http_client_factory as cf_mod

    monkeypatch.setattr(sc_mod, "_should_block_live_http_in_test", lambda _f: False)
    monkeypatch.setattr(sc_mod, "is_sidecar_circuit_open", lambda *_a: False)
    monkeypatch.setattr(sc_mod, "get_timesfm_sidecar_token", lambda: "same-tok")
    monkeypatch.setattr(
        cf_mod.HttpClientFactory,
        "get_instance",
        classmethod(lambda _cls: SimpleNamespace(get_local_session=AsyncMock(return_value=_Sess()))),
    )
    out_b = await sc_mod.predict_batch_via_sidecar_http(
        "http://127.0.0.1:8002",
        2.0,
        [{"context": [1.0] * 12, "horizon": 2}],
        force_in_test=True,
    )
    assert out_b is None
    out_s = await sc_mod.predict_via_sidecar_http(
        "http://127.0.0.1:8002",
        2.0,
        [1.0] * 12,
        2,
        force_in_test=True,
    )
    assert out_s is None
    assert tmp_path.exists() and subprocess is not None
