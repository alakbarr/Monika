"""Unit tests closing remaining coverage gaps in monika.infrastructure.ml.timesfm."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pandas as pd
import pytest

from monika.infrastructure.ml.timesfm import calibration as cal
from monika.infrastructure.ml.timesfm import engine as eng_mod
from monika.infrastructure.ml.timesfm import repository as repo_mod
from monika.infrastructure.ml.timesfm import server as srv_mod
from monika.infrastructure.ml.timesfm import sidecar as sc_mod


class _FakePostResp:
    def __init__(self, status: int, body: dict | None = None, text: str = "") -> None:
        self.status = status
        self._body = body or {}
        self._text = text

    async def __aenter__(self) -> _FakePostResp:
        return self

    async def __aexit__(self, _et, _ev, _tb) -> None:
        return None

    async def json(self) -> dict:
        return self._body

    async def text(self) -> str:
        return self._text


@pytest.mark.asyncio
async def test_sidecar_http_auth_refresh_errors_and_batch_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    sc_mod.reset_sidecar_circuit("http://127.0.0.1:8002")

    # _serialize_causal_covariates ignores non-finite series
    bad_cov = pd.Series([float("inf"), float("inf")], index=pd.date_range("2026-06-01", periods=2, tz="UTC"))
    assert sc_mod._serialize_causal_covariates({"bad": bad_cov}) is None

    from monika.infrastructure.database import db as db_mod

    # Non-test suite branch of _should_block_live_http_in_test
    monkeypatch.setattr(db_mod, "is_running_under_test_suite", lambda: False)
    assert sc_mod._should_block_live_http_in_test(False) is False
    monkeypatch.setattr(db_mod, "is_running_under_test_suite", lambda: True)

    # Blocked HTTP in test when default HttpClientFactory is active
    monkeypatch.setattr(sc_mod, "_should_block_live_http_in_test", lambda _f: True)
    assert await sc_mod.predict_via_sidecar_http("http://127.0.0.1:8002", 2.0, np.ones(16), 4) is None
    assert await sc_mod.predict_batch_via_sidecar_http("http://127.0.0.1:8002", 2.0, [{"context": [1.0] * 16}]) is None

    # Reject short / non-finite context
    monkeypatch.setattr(sc_mod, "_should_block_live_http_in_test", lambda _f: False)
    assert await sc_mod.predict_via_sidecar_http("http://127.0.0.1:8002", 2.0, np.ones(4), 4) is None
    assert (
        await sc_mod.predict_via_sidecar_http("http://127.0.0.1:8002", 2.0, np.array([1.0] * 12 + [float("nan")]), 4)
        is None
    )

    # Token refresh retry on 401 -> 200 in predict_via_sidecar_http
    tokens = iter(["tok1", "tok2"])
    monkeypatch.setattr(sc_mod, "_facade_attr", lambda _name, default: default)
    monkeypatch.setattr(sc_mod, "get_timesfm_sidecar_token", lambda: next(tokens))
    resps = [_FakePostResp(401, text="unauth"), _FakePostResp(200, {"quantiles": {"q50": [1.0]}})]
    fake_client = SimpleNamespace(post=lambda *_a, **_k: resps.pop(0))
    monkeypatch.setattr(
        sc_mod.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(get_local_session=AsyncMock(return_value=fake_client)),
    )
    out = await sc_mod.predict_via_sidecar_http("http://127.0.0.1:8002", 2.0, np.ones(16), 4)
    assert out == {"q50": [1.0]}

    # Batch 401 refresh -> 503 circuit trip -> None
    b_tokens = iter(["t1", "t2"])
    monkeypatch.setattr(sc_mod, "get_timesfm_sidecar_token", lambda: next(b_tokens))
    b_resps = [_FakePostResp(401, text="expired"), _FakePostResp(503, text="busy")]
    fake_b_client = SimpleNamespace(post=lambda *_a, **_k: b_resps.pop(0))
    monkeypatch.setattr(
        sc_mod.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(get_local_session=AsyncMock(return_value=fake_b_client)),
    )
    assert (
        await sc_mod.predict_batch_via_sidecar_http(
            "http://127.0.0.1:8002", 2.0, [{"context": [1.0] * 16, "horizon": 4}]
        )
        is None
    )
    assert sc_mod.is_sidecar_circuit_open("http://127.0.0.1:8002") is True

    # Batch TimeoutError & generic Exception
    monkeypatch.setattr(sc_mod, "get_timesfm_sidecar_token", lambda: "t")
    monkeypatch.setattr(
        sc_mod.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(
            get_local_session=AsyncMock(
                return_value=SimpleNamespace(post=lambda *_a, **_k: (_ for _ in ()).throw(TimeoutError()))
            )
        ),
    )
    assert (
        await sc_mod.predict_batch_via_sidecar_http(
            "http://127.0.0.1:8002", 2.0, [{"context": [1.0] * 16, "horizon": 4}]
        )
        is None
    )
    monkeypatch.setattr(
        sc_mod.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(
            get_local_session=AsyncMock(
                return_value=SimpleNamespace(post=lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("net")))
            )
        ),
    )
    assert (
        await sc_mod.predict_batch_via_sidecar_http(
            "http://127.0.0.1:8002", 2.0, [{"context": [1.0] * 16, "horizon": 4}]
        )
        is None
    )

    # Batch 404 fallback: missing 'context' returns None; predict returning None returns None
    resps_404 = [_FakePostResp(404), _FakePostResp(404)]
    monkeypatch.setattr(
        sc_mod.HttpClientFactory,
        "get_instance",
        lambda: SimpleNamespace(
            get_local_session=AsyncMock(return_value=SimpleNamespace(post=lambda *_a, **_k: resps_404.pop(0)))
        ),
    )
    assert await sc_mod.predict_batch_via_sidecar_http("http://127.0.0.1:8002", 2.0, [{"target_2d": [[1.0]]}]) is None
    monkeypatch.setattr(sc_mod, "predict_via_sidecar_http", AsyncMock(return_value=None))
    assert (
        await sc_mod.predict_batch_via_sidecar_http(
            "http://127.0.0.1:8002", 2.0, [{"context": [1.0] * 16, "horizon": 4}]
        )
        is None
    )
    sc_mod.reset_sidecar_circuit("http://127.0.0.1:8002")


@pytest.mark.asyncio
async def test_repository_calibration_engine_and_server_edges(monkeypatch: pytest.MonkeyPatch) -> None:
    # repository.py: 68, 144, 147, 163
    assert repo_mod._cross_yz_drivers_for_symbol("US500") == ("XAUUSD", "BTCUSD")
    assert repo_mod._cross_yz_drivers_for_symbol("XAUUSD") == ("US500", "BTCUSD")
    assert repo_mod._cross_yz_drivers_for_symbol("EURUSD") == ("US500", "XAUUSD")
    assert (
        await repo_mod._fetch_macro_table_series(
            SimpleNamespace(execute=AsyncMock()), "unknown_macro", datetime(2026, 8, 1, tzinfo=timezone.utc), 10
        )
        is None
    )

    # calibration.py: 344-345 (bad JSON), 412 (cap _MAX_WF_ENTRIES), 428-435 (load valid entries)
    sess_bad_cal = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(scalar_one_or_none=lambda: "{invalid"))
    )
    st = await cal.load_calibration_state(sess_bad_cal, "AAPL", "D1")
    assert st["s_lo"] == 1.0
    tr = cal.CausalExpandingScoreTracker([("2026-06-01", float(i)) for i in range(600)])
    tr.record_batch("2026-06-02", [1.0])
    assert len(tr._entries) <= 500
    sess_wf = SimpleNamespace(
        execute=AsyncMock(
            return_value=SimpleNamespace(
                scalar_one_or_none=lambda: json.dumps(
                    {"entries": [["2026-06-01", 0.5], ["bad"], ["2026-06-02", float("nan")]]}
                )
            )
        )
    )
    loaded = await cal.CausalExpandingScoreTracker.load(sess_wf, strategy_id="connors_rsi2_equity")
    assert len(loaded._entries) == 1

    # server.py: 281 (invalid target_2d channel count), 307-309 (bad past_future_covariates)
    from fastapi import HTTPException

    bad_req = srv_mod.PredictRequest(target_2d=[[1.0] * 12], horizon=4)
    with pytest.raises(HTTPException) as exc_2d:
        srv_mod._validate_predict_item(bad_req, 0)
    assert exc_2d.value.status_code == 400
    bad_pf = srv_mod.PredictRequest(context=[1.0] * 12, horizon=4, past_future_covariates=[[]])
    with pytest.raises(HTTPException) as exc_pf:
        srv_mod._validate_predict_item(bad_pf, 0)
    assert exc_pf.value.status_code == 400

    # engine.py: 106 (circuit open skips autospawn), 120-121 (Thread.start error swallowed)
    eng = eng_mod.TimesFMEngine(settings={"timesfm": {"enabled": True, "mode": "sidecar"}})
    monkeypatch.setattr(eng_mod, "is_sidecar_circuit_open", lambda _url: True)
    eng.trigger_autospawn_async()
    monkeypatch.setattr(eng_mod, "is_sidecar_circuit_open", lambda _url: False)
    monkeypatch.setattr(
        eng_mod.threading.Thread,
        "start",
        lambda _self: (_ for _ in ()).throw(RuntimeError("no threads")),
    )
    eng.trigger_autospawn_async()
