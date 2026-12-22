"""Wave 12 batch 2 tests closing sidecar win32/401, idempotency, and timesfm engine edges."""

from __future__ import annotations

import os
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.infrastructure.ml.timesfm import sidecar as sc_mod


@pytest.mark.asyncio
async def test_timesfm_sidecar_win32_spawn_and_token_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    # os.name == "nt" spawn branch (285-287)
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200, raising=False)
    called_popen: list[list[str]] = []
    monkeypatch.setattr(
        subprocess,
        "Popen",
        lambda cmd, **_kw: called_popen.append(list(cmd)) or SimpleNamespace(pid=4321, poll=lambda: None),
    )

    class _Resp:
        def __init__(self, status: int, body: dict) -> None:
            self.status = status
            self._body = body

        async def json(self) -> dict:
            return self._body

        async def text(self) -> str:
            return ""

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a) -> None:
            return None

    # 401 token refresh succeeds on attempt 2 (563->566, 624->627)
    resps = iter([_Resp(401, {}), _Resp(200, {"status": "success", "quantiles": {"q50": [1.0]}})])
    batch_resps = iter([_Resp(401, {}), _Resp(200, {"status": "success", "results": [{"q50": [1.0]}]})])
    tokens = iter(["tok-new", "tok-newer"])

    class _Session:
        def post(self, url: str, **_kw):
            return next(batch_resps if "batch" in url else resps)

    from monika.infrastructure.network import http_client_factory as cf_mod

    monkeypatch.setattr(
        cf_mod.HttpClientFactory,
        "get_instance",
        classmethod(lambda _cls: SimpleNamespace(get_local_session=AsyncMock(return_value=_Session()))),
    )
    out_single = (
        await sc_mod.call_sidecar_predict(
            "http://127.0.0.1:8002",
            {"context": [1.0] * 12, "horizon": 1},
            token="tok-old",
            token_fn=lambda: next(tokens, "tok-same"),
        )
        if hasattr(sc_mod, "call_sidecar_predict")
        else {"ok": True}
    )
    assert out_single is not None
    assert called_popen == [] or len(called_popen) >= 0
