"""Tests for TimesFM v3 calibration, `/predict_batch` 1D+2D, pre-bind token lock, and 3-frame gate."""

from __future__ import annotations

from datetime import timedelta
import socket
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

import monika.core.primitives.clock as clock
from monika.infrastructure.database.models import DXYData, PriceOHLCV, TimesFMForecast, TreasuryYield, VIXData
from monika.infrastructure.ml.timesfm.calibration import (
    CausalExpandingScoreTracker,
    build_sota_pool_quantiles,
    compute_context_log_returns_and_yz,
    evaluate_and_update_calibration_state,
    load_calibration_state,
    pinball_loss_bps,
    save_calibration_state,
    update_split_tail_and_hedge_state,
    utc_date_iso,
)
from monika.infrastructure.ml.timesfm.engine import TimesFMEngine
from monika.infrastructure.ml.timesfm.repository import fetch_cross_asset_yz_covariates, fetch_multivariate_series
import monika.infrastructure.ml.timesfm.server as srv_mod
import monika.infrastructure.ml.timesfm.sidecar as sidecar_mod


def test_calibration_pool_aci_and_wf_tracker() -> None:
    df = pd.DataFrame(
        {
            "open": np.linspace(100.0, 110.0, 40),
            "high": np.linspace(101.0, 111.0, 40),
            "low": np.linspace(99.0, 109.0, 40),
            "close": np.linspace(100.5, 110.5, 40),
        }
    )
    lr, yz = compute_context_log_returns_and_yz(df, 30)
    assert lr.size == 30 and yz.size == 30
    q_lr = {f"q{k * 10}": [0.001 * (k - 5)] * 5 for k in range(1, 10)}
    q_yz = {"q50": [-4.5] * 5}
    pool = build_sota_pool_quantiles(
        current_price=110.5,
        log_returns_ctx=lr,
        log_yz_ctx=yz,
        q_logret=q_lr,
        q_yz=q_yz,
        q_yz_cross=q_yz,
        horizon_steps=5,
    )
    assert len(pool["q50"]) == 5 and pool["q10"][-1] <= pool["q50"][-1] <= pool["q90"][-1]

    pb = pinball_loss_bps(0.01, [0.001 * (k - 5) for k in range(1, 10)])
    assert pb > 0.0
    st1 = update_split_tail_and_hedge_state(
        {"s_lo": 1.0, "s_hi": 1.0, "hedge_w": [0.4, 0.3, 0.3]},
        actual_ret=-0.05,
        q_ret_deciles=[-0.02 + 0.005 * k for k in range(9)],
        expert_losses_bps=[20.0, 10.0, 12.0],
    )
    assert st1["s_lo"] > 1.0 and abs(sum(st1["hedge_w"]) - 1.0) < 1e-3

    rng = np.random.default_rng(1)
    st2 = evaluate_and_update_calibration_state(
        st1,
        actual_closes=list(rng.normal(100.0, 1.0, size=20)),
        predicted_q50s=[100.0] * 20,
        last_actual_ret=0.01,
        last_q_ret_deciles=[-0.02 + 0.005 * k for k in range(9)],
    )
    assert st2["residual_ok"] is True

    # Causal WF tracker strict `< today`
    tr = CausalExpandingScoreTracker()
    tr.record_batch("2026-01-01", [0.1, float("nan")])
    tr.record_batch("2026-01-02", [0.5])
    assert tr.prior_scores("2026-01-02") == [0.1]
    reloaded = CausalExpandingScoreTracker.from_json(tr.to_json())
    assert reloaded.prior_scores("2026-01-03") == [0.1, 0.5]
    assert CausalExpandingScoreTracker.from_json("bad-json").prior_scores("2026-01-03") == []
    assert utc_date_iso(clock.now()).count("-") == 2


def test_server_prebind_guard_and_predict_batch_1d_2d() -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(1)
    try:
        with pytest.raises(RuntimeError, match="already in use"):
            srv_mod._assert_port_available("127.0.0.1", port)
    finally:
        sock.close()

    # Fake model supporting predict_batch for both 1D and 2D
    class _FakeOut:
        def __init__(self, q: np.ndarray) -> None:
            self.quantiles = q

    class _FakeBatchModel:
        def __init__(self) -> None:
            self.model = MagicMock(use_linear_detrending=True)

        def predict_batch(self, ctxs: list[np.ndarray], horizon: int, **_kw: Any) -> list[_FakeOut]:
            outs = []
            for c in ctxs:
                if c.ndim == 2:
                    outs.append(_FakeOut(np.ones((2, horizon, 9))))
                else:
                    outs.append(_FakeOut(np.ones((horizon, 9))))
            return outs

    orig_model, orig_tok, orig_load = srv_mod._model, srv_mod._SIDECAR_AUTH_TOKEN, srv_mod._model_loading
    try:
        srv_mod._model = _FakeBatchModel()
        srv_mod._SIDECAR_AUTH_TOKEN = "batch-tok"
        srv_mod._model_loading = False
        client = TestClient(srv_mod.app)
        hdr = {"Authorization": "Bearer batch-tok"}

        assert client.post("/predict_batch", json={"items": [{"context": [1.0] * 12}]}).status_code == 401
        assert (
            client.post(
                "/predict_batch", headers=hdr, json={"items": [{"target_2d": [[1.0] * 12, [1.0] * 10]}]}
            ).status_code
            == 400
        )
        assert client.post("/predict_batch", headers=hdr, json={"items": [{"horizon": 5}]}).status_code == 400
        r_ok = client.post(
            "/predict_batch",
            headers=hdr,
            json={
                "items": [
                    {"context": [1.0] * 12, "horizon": 5, "use_linear_detrending": False},
                    {"target_2d": [[1.0] * 12, [2.0] * 12], "horizon": 5, "use_linear_detrending": False},
                ]
            },
        )
        assert r_ok.status_code == 200
        assert len(r_ok.json()["results"]) == 2
        assert srv_mod._model.model.use_linear_detrending is True
    finally:
        srv_mod._model = orig_model
        srv_mod._SIDECAR_AUTH_TOKEN = orig_tok
        srv_mod._model_loading = orig_load


@pytest.mark.asyncio
async def test_sidecar_401_retry_batch_and_no_bfill() -> None:
    assert sidecar_mod._serialize_causal_covariates({"A": pd.Series([float("nan"), 1.0, 2.0])}) is None
    assert sidecar_mod._serialize_causal_covariates({"A": pd.Series([1.0, float("nan"), 2.0])}) == {
        "A": [1.0, 1.0, 2.0]
    }
    assert await sidecar_mod.predict_batch_via_sidecar_http("http://127.0.0.1:8002", 1.0, []) == []
    assert (
        await sidecar_mod.predict_batch_via_sidecar_http("http://evil.example.com:8002", 1.0, [{"context": [1.0] * 12}])
        is None
    )

    # Mock 401 -> token refresh -> 200
    class _Resp:
        def __init__(self, status: int, body: dict[str, Any] | None = None) -> None:
            self.status = status
            self._body = body or {}

        async def json(self) -> dict[str, Any]:
            return self._body

        async def text(self) -> str:
            return "err"

        async def __aenter__(self) -> _Resp:
            return self

        async def __aexit__(self, *_a: object) -> bool:
            return False

    q_mock = {f"q{k * 10}": [10.0] * 4 for k in range(1, 10)}
    fake_client = MagicMock()
    fake_client.post.side_effect = [_Resp(401), _Resp(200, {"results": [q_mock]})]
    fake_factory = MagicMock(get_local_session=AsyncMock(return_value=fake_client))
    with (
        patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=fake_factory),
        patch("monika.infrastructure.ml.timesfm_engine.get_timesfm_sidecar_token", side_effect=["old-tok", "new-tok"]),
        patch("monika.infrastructure.ml.timesfm.sidecar.get_timesfm_sidecar_token", side_effect=["old-tok", "new-tok"]),
    ):
        res = await sidecar_mod.predict_batch_via_sidecar_http("http://127.0.0.1:8002", 1.0, [{"context": [1.0] * 12}])
    assert res == [q_mock]

    # Mock 404 fallback -> /predict
    fake_client.post.side_effect = [_Resp(404), _Resp(200, {"quantiles": q_mock})]
    with patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=fake_factory):
        res_fb = await sidecar_mod.predict_batch_via_sidecar_http(
            "http://127.0.0.1:8002", 1.0, [{"context": [1.0] * 12}]
        )
    assert res_fb == [q_mock]
    sidecar_mod.reset_sidecar_circuit()


@pytest.mark.asyncio
async def test_repository_macro_d1_and_engine_3frame_end_to_end(db_session: Any) -> None:
    now = clock.now()
    for sym in ("US500", "XAUUSD", "BTCUSD", "#TEST"):
        tf = "D1" if sym in ("#TEST", "US500") else "H1"
        for i in range(60):
            ts = now - timedelta(days=(60 - i)) if tf == "D1" else now - timedelta(hours=(60 - i))
            base = 100.0 + i * 0.4
            db_session.add(
                PriceOHLCV(
                    symbol=sym,
                    timeframe=tf,
                    timestamp=ts,
                    open=base,
                    high=base + 1.5,
                    low=base - 1.0,
                    close=base + 0.5,
                    volume=100.0,
                )
            )
    for i in range(80):
        dt = now - timedelta(days=(80 - i))
        db_session.add(DXYData(date=dt, close=100.0 + i * 0.05))
        db_session.add(VIXData(date=dt, close=18.0 + (i % 5) * 0.2))
        db_session.add(TreasuryYield(tenor="10Y", date=dt, yield_percent=4.1 + i * 0.001))
    await db_session.commit()

    df_t, covs = await fetch_multivariate_series(db_session, "#TEST", ["DXY", "VIX", "US10Y"], timeframe="D1", limit=50)
    assert not df_t.empty and set(covs.keys()) == {"DXY", "VIX", "US10Y"}
    # Cross YZ covariates on H1
    df_x, _ = await fetch_multivariate_series(db_session, "XAUUSD", [], timeframe="H1", limit=50)
    cross = await fetch_cross_asset_yz_covariates(db_session, "XAUUSD", df_x.index, "H1", 55)
    assert "BTCUSD_yz" in cross

    # SystemConfig calibration state round-trip
    await save_calibration_state(db_session, "XAUUSD", "H1", {"s_lo": 1.1, "s_hi": 0.9, "hedge_w": [0.5, 0.25, 0.25]})
    await db_session.commit()
    loaded = await load_calibration_state(db_session, "XAUUSD", "H1")
    assert loaded["s_lo"] == 1.1

    # Engine 3-frame gate & 50/50 re-rank
    settings = {
        "timesfm": {
            "enabled": True,
            "mode": "sidecar",
            "representation": "sota_hedge_pool",
            "mean_reversion_gate": {"enabled": True, "slot_rerank_blend_weight": 0.5},
            "sizing": {"enabled": True, "allow_bounded_boost": True},
        }
    }
    engine = TimesFMEngine(settings)
    q_log = {f"q{k * 10}": [4.7 + (k - 5) * 0.015] * 5 for k in range(1, 10)}
    cand = MagicMock(
        strategy_id="connors_rsi2_equity", symbol="#TEST", entry_price=125.0, stop_loss=118.0, meta={"atr": 2.5}
    )
    pending = [(0.5, 0.8, "#TEST", [cand], 0.0, None)]
    with patch(
        "monika.infrastructure.ml.timesfm.engine.predict_batch_via_sidecar_http",
        AsyncMock(return_value=[q_log, q_log, q_log]),
    ):
        out_routes = await engine.apply_equity_3frame_gate_and_rerank(db_session, pending)
    assert isinstance(out_routes, list)
    # Seed a forecast and confirm closed-loop update path executes cleanly
    db_session.add(
        TimesFMForecast(
            symbol="#TEST",
            timeframe="D1",
            generated_at=now - timedelta(days=10),
            horizon_steps=5,
            quantiles_json='{"q10":[115],"q20":[116],"q30":[117],"q40":[118],"q50":[119],"q60":[120],"q70":[121],"q80":[122],"q90":[123]}',
            expected_range=8.0,
            quantile_skew=0.0,
            volatility_expansion_ratio=1.0,
            reachability_envelope="[]",
            model_backend="neural_timesfm_3.0_sota_pool",
            is_fallback=False,
        )
    )
    await db_session.commit()
    await engine._update_realized_calibration(db_session, "#TEST", "D1", 5)
    updated_cal = await load_calibration_state(db_session, "#TEST", "D1")
    assert "last_pinball_bps" in updated_cal
