"""Unit tests for Commit 4: TimesFM padding_mode, all_variate outputs, and horizon-safe ACI dedup."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
import numpy as np
import pytest

from monika.infrastructure.database.domain_models.market import PriceOHLCV
from monika.infrastructure.database.models import TimesFMForecast
from monika.infrastructure.ml.timesfm import server as srv_mod
from monika.infrastructure.ml.timesfm.calibration import load_calibration_state
from monika.infrastructure.ml.timesfm.sidecar import predict_batch_via_sidecar_http, predict_via_sidecar_http
from monika.infrastructure.ml.timesfm.sota_pipeline import update_realized_calibration


def test_server_predict_and_batch_fallback_extract_all_variates_without_invalid_kwarg() -> None:
    seen_kwargs: list[dict[str, object]] = []

    class _FakeOut:
        def __init__(self, q: np.ndarray) -> None:
            self.quantiles = q

    class _NoBatchModel:
        def predict(self, *, context: np.ndarray, horizon: int, **kwargs: object) -> _FakeOut:
            del context
            seen_kwargs.append(dict(kwargs))
            assert "return_all_variates" not in kwargs
            return _FakeOut(np.full((2, horizon, 9), 3.0))

    orig_model, orig_tok, orig_load = srv_mod._model, srv_mod._SIDECAR_AUTH_TOKEN, srv_mod._model_loading
    try:
        srv_mod._model = _NoBatchModel()
        srv_mod._SIDECAR_AUTH_TOKEN = "tok-c4"
        srv_mod._model_loading = False
        client = TestClient(srv_mod.app)
        hdrs = {"Authorization": "Bearer tok-c4"}

        r1 = client.post(
            "/predict",
            headers=hdrs,
            json={"context": [1.0] * 16, "horizon": 3, "padding_mode": "edge", "return_all_variates": True},
        )
        assert r1.status_code == 200
        assert seen_kwargs[-1]["padding_mode"] == "edge"
        assert len(r1.json()["all_variate_quantiles"]) == 2

        r2 = client.post(
            "/predict_batch",
            headers=hdrs,
            json={
                "items": [
                    {"context": [1.0] * 16, "horizon": 3, "padding_mode": "edge", "return_all_variates": True},
                    {"context": [2.0] * 16, "horizon": 3, "padding_mode": "none", "return_all_variates": False},
                ]
            },
        )
        assert r2.status_code == 200
        body2 = r2.json()
        assert len(body2["all_variate_results"]) == 2
        assert len(body2["all_variate_results"][0]) == 2
        assert body2["all_variate_results"][1] is None
    finally:
        srv_mod._model = orig_model
        srv_mod._SIDECAR_AUTH_TOKEN = orig_tok
        srv_mod._model_loading = orig_load


@pytest.mark.asyncio
async def test_sidecar_forwards_padding_mode_and_raw_past_only_covariates() -> None:
    captured_payloads: list[dict[str, object]] = []

    class _FakeResp:
        def __init__(self, status: int, data: dict[str, object]) -> None:
            self.status = status
            self._data = data

        async def json(self) -> dict[str, object]:
            return self._data

        async def text(self) -> str:
            return "not found"

        async def __aenter__(self) -> _FakeResp:
            return self

        async def __aexit__(self, *_a: object) -> None:
            return None

    class _FakeClient:
        def post(self, url: str, json: dict[str, object], **_kw: object) -> _FakeResp:
            captured_payloads.append({"url": url, **json})
            if url.endswith("/predict_batch"):
                return _FakeResp(404, {})
            return _FakeResp(200, {"quantiles": {"q50": [1.0, 2.0]}})

    fake_factory = MagicMock()
    fake_factory.get_local_session = AsyncMock(return_value=_FakeClient())
    with patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=fake_factory):
        out = await predict_via_sidecar_http(
            "http://127.0.0.1:8002",
            5.0,
            np.linspace(1.0, 2.0, 16),
            2,
            past_only_covariates={"x": [0.5] * 16},
            padding_mode="edge",
            force_in_test=True,
        )
        assert out == {"q50": [1.0, 2.0]}
        assert captured_payloads[0]["padding_mode"] == "edge"
        assert captured_payloads[0]["past_only_covariates"] == {"x": [0.5] * 16}

        b_out = await predict_batch_via_sidecar_http(
            "http://127.0.0.1:8002",
            5.0,
            [
                {
                    "context": [1.0] * 16,
                    "horizon": 2,
                    "past_only_covariates": {"y": [0.2] * 16},
                    "padding_mode": "edge",
                }
            ],
            force_in_test=True,
        )
        assert b_out == [{"q50": [1.0, 2.0]}]
        assert captured_payloads[-1]["padding_mode"] == "edge"
        assert captured_payloads[-1]["past_only_covariates"] == {"y": [0.2] * 16}


@pytest.mark.asyncio
async def test_update_realized_calibration_is_idempotent_across_repeated_calls(db_session: Any) -> None:
    t0 = datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc)
    sess = db_session
    for i in range(25):
        sess.add(
            PriceOHLCV(
                symbol="TESTC4",
                timeframe="H1",
                timestamp=t0 + timedelta(hours=i),
                open=100.0 + i * 0.2,
                high=101.0 + i * 0.2,
                low=99.0 + i * 0.2,
                close=100.0 + i * 0.2,
                volume=10.0,
            )
        )
    q_base = {f"q{d * 10}": [100.0 + (d - 5) * 0.5] for d in range(1, 10)}
    q_base["_sota_meta"] = {"raw_q50": 100.0}
    sess.add(
        TimesFMForecast(
            symbol="TESTC4",
            timeframe="H1",
            generated_at=t0 + timedelta(hours=2),
            horizon_steps=2,
            quantiles_json=json.dumps(q_base),
            expected_range=2.0,
            quantile_skew=0.0,
            volatility_expansion_ratio=1.0,
            reachability_envelope=2.0,
            is_fallback=False,
        )
    )
    sess.add(
        TimesFMForecast(
            symbol="TESTC4",
            timeframe="H1",
            generated_at=t0 + timedelta(hours=4),
            horizon_steps=3,
            quantiles_json=json.dumps(q_base),
            expected_range=2.0,
            quantile_skew=0.0,
            volatility_expansion_ratio=1.0,
            reachability_envelope=2.0,
            is_fallback=False,
        )
    )
    await sess.commit()

    eng = SimpleNamespace(conformal_cfg={"enabled": True, "aci_gamma": 0.05})
    with patch("monika.infrastructure.ml.timesfm.sota_pipeline.clock.now", return_value=t0 + timedelta(hours=24)):
        await update_realized_calibration(eng, sess, "TESTC4", "H1", 2)
        st1 = await load_calibration_state(sess, "TESTC4", "H1")
        for _ in range(5):
            await update_realized_calibration(eng, sess, "TESTC4", "H1", 2)
        st2 = await load_calibration_state(sess, "TESTC4", "H1")
    assert st1["s_lo"] == st2["s_lo"]
    assert st1["s_hi"] == st2["s_hi"]
    assert len(st2["processed_forecast_ids"]) == 2

    # Subsequent batch of 2 newly resolved forecasts updates sequentially (non-empty seen_ids path)
    for h_off in (6, 8):
        sess.add(
            TimesFMForecast(
                symbol="TESTC4",
                timeframe="H1",
                generated_at=t0 + timedelta(hours=h_off),
                horizon_steps=2,
                quantiles_json=json.dumps(q_base),
                expected_range=2.0,
                quantile_skew=0.0,
                volatility_expansion_ratio=1.0,
                reachability_envelope=2.0,
                is_fallback=False,
            )
        )
    await sess.commit()
    with patch("monika.infrastructure.ml.timesfm.sota_pipeline.clock.now", return_value=t0 + timedelta(hours=24)):
        await update_realized_calibration(eng, sess, "TESTC4", "H1", 2)
        st3 = await load_calibration_state(sess, "TESTC4", "H1")
    assert len(st3["processed_forecast_ids"]) == 4
