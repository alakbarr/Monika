"""Full statement and branch coverage tests for infrastructure.ml."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
import sys
import threading
import types
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
import numpy as np
import pandas as pd
import pytest

import monika.core.primitives.clock as clock
from monika.infrastructure.ml.timesfm import TimesFMEngine
import monika.infrastructure.ml.timesfm.engine as eng_mod
import monika.infrastructure.ml.timesfm.in_process as inproc_mod
import monika.infrastructure.ml.timesfm.quantiles as quant_mod
import monika.infrastructure.ml.timesfm.repository as repo_mod
import monika.infrastructure.ml.timesfm.server as srv_mod
import monika.infrastructure.ml.timesfm.sidecar as sidecar_mod


def test_quantiles_all_branches() -> None:
    q = {f"q{d * 10}": [100.0 + d] * 4 for d in range(1, 10)}
    m = quant_mod.compute_metrics_from_quantiles(q, baseline_atr=0.0, current_price=100.0)
    assert m["expected_range"] > 0

    # Short / non-positive close series + covariates with DXY USD base / quote / cross / exception + non-DXY
    short_df = pd.DataFrame({"close": [0.0, 10.0]})
    out_short = quant_mod.generate_statistical_quantiles(short_df, covariates=None, horizon_steps=3)
    assert len(out_short["q50"]) == 3

    idx = pd.date_range("2026-01-01", periods=60, freq="h")
    long_df = pd.DataFrame({"close": np.linspace(100.0, 120.0, 60)}, index=idx)
    cov_series = pd.Series(np.linspace(100.0, 110.0, 25), index=idx[-25:])
    short_cov = pd.Series([1.0, 2.0])
    covs = {"DXY": cov_series, "US10Y": cov_series, "SHORT": short_cov}

    assert "q50" in quant_mod.generate_statistical_quantiles(long_df, covs, 2, symbol="USDJPY")
    assert "q50" in quant_mod.generate_statistical_quantiles(long_df, covs, 2, symbol="EURUSD")
    assert "q50" in quant_mod.generate_statistical_quantiles(long_df, covs, 2, symbol="EURGBP")
    assert "q50" in quant_mod.generate_statistical_quantiles(long_df, {"DXY": cov_series}, 2, symbol=None)

    with patch(
        "monika.domain.market.instrument_identity.resolve_instrument_identity", side_effect=RuntimeError("id err")
    ):
        assert "q50" in quant_mod.generate_statistical_quantiles(long_df, {"DXY": cov_series}, 2, symbol="XAUUSD")


@pytest.mark.asyncio
async def test_repository_all_branches() -> None:
    now = clock.now()

    # fetch_multivariate_series: <30 rows -> empty; >=30 rows with matching symbol cov & short/valid covs
    fake_session = MagicMock()
    short_res = MagicMock()
    short_res.scalars.return_value.all.return_value = []
    fake_session.execute = AsyncMock(return_value=short_res)
    df_empty, cov_empty = await repo_mod.fetch_multivariate_series(fake_session, "XAUUSD", ["DXY"])
    assert df_empty.empty and cov_empty == {}

    bars = [
        MagicMock(
            timestamp=now - timedelta(hours=40 - i),
            open=100.0,
            high=102.0,
            low=99.0,
            close=101.0 + i * 0.1,
            volume=None,
        )
        for i in range(35)
    ]
    target_res = MagicMock()
    target_res.scalars.return_value.all.return_value = list(reversed(bars))
    cov_ok_rows = [(b.timestamp, b.close) for b in reversed(bars[:25])]
    cov_short_rows = [(b.timestamp, b.close) for b in reversed(bars[:5])]
    c_res_ok = MagicMock(all=MagicMock(return_value=cov_ok_rows))
    c_res_short = MagicMock(all=MagicMock(return_value=cov_short_rows))
    c_res_macro_empty = MagicMock(all=MagicMock(return_value=[]))
    fake_session.execute = AsyncMock(side_effect=[target_res, c_res_ok, c_res_short, c_res_macro_empty])
    df_ok, cov_ok = await repo_mod.fetch_multivariate_series(fake_session, "XAUUSD", ["XAUUSD", "DXY", "US10Y"])
    assert len(df_ok) == 35 and "DXY" in cov_ok and "US10Y" not in cov_ok

    # get_baseline_atr: numeric JSON, dict JSON, invalid JSON, missing
    for row_obj in (
        MagicMock(value_json="4.5"),
        MagicMock(value_json='{"value": 6.5}'),
        MagicMock(value_json='["list"]'),
        MagicMock(value_json="{bad"),
        None,
    ):
        r = MagicMock(scalar_one_or_none=MagicMock(return_value=row_obj))
        fake_session.execute = AsyncMock(return_value=r)
        val = await repo_mod.get_baseline_atr(fake_session, "XAUUSD")
        assert isinstance(val, float)

    # save_neural_forecast with ISO string generated_at
    fake_session.add = MagicMock()
    fake_session.flush = AsyncMock()
    rec = await repo_mod.save_neural_forecast(
        fake_session,
        {
            "symbol": "XAUUSD",
            "generated_at": "2026-11-24T00:00:00Z",
            "quantiles": {"q50": [1.0]},
            "expected_range": 1.0,
            "quantile_skew": 0.0,
            "volatility_expansion_ratio": 1.0,
        },
    )
    assert rec.symbol == "XAUUSD"

    # fetch_latest_neural_forecast: coroutine scalar_one_or_none, non-exec result, invalid JSON
    async def _async_rec():
        return MagicMock(
            id=1,
            symbol="XAUUSD",
            timeframe="H1",
            generated_at=now,
            horizon_steps=24,
            quantiles_json='{"q50": [1.0]}',
            expected_range=1.0,
            quantile_skew=0.0,
            volatility_expansion_ratio=1.0,
            reachability_envelope=None,
            is_fallback=False,
        )

    exec_coro = MagicMock(scalar_one_or_none=MagicMock(return_value=_async_rec()))
    fake_session.execute = AsyncMock(return_value=exec_coro)
    fc = await repo_mod.fetch_latest_neural_forecast(fake_session, "XAUUSD")
    assert fc is not None and fc["reachability_envelope"] == []

    exec_bad_json = MagicMock(
        scalar_one_or_none=MagicMock(
            return_value=MagicMock(quantiles_json="{bad", reachability_envelope="[]", is_fallback=False)
        )
    )
    fake_session.execute = AsyncMock(return_value=exec_bad_json)
    assert await repo_mod.fetch_latest_neural_forecast(fake_session, "XAUUSD") is None

    fake_session.execute = AsyncMock(return_value=object())
    assert await repo_mod.fetch_latest_neural_forecast(fake_session, "XAUUSD") is None


@pytest.mark.asyncio
async def test_sidecar_and_in_process_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("MONIKA_TIMESFM_TOKEN", raising=False)
    assert sidecar_mod.get_timesfm_sidecar_token() is None

    run_dir = sidecar_mod.get_timesfm_run_dir()
    run_dir.mkdir(parents=True, exist_ok=True)
    tok_file = run_dir / ".sidecar_token"
    tok_file.write_text("file-tok", encoding="utf-8")
    assert sidecar_mod.get_timesfm_sidecar_token() == "file-tok"

    with patch.object(Path, "read_text", side_effect=OSError("read err")):
        assert sidecar_mod.get_timesfm_sidecar_token() is None

    monkeypatch.setenv("MONIKA_TIMESFM_TOKEN", "env-tok")
    assert sidecar_mod.get_timesfm_sidecar_token() == "env-tok"

    # ensure_timesfm_sidecar_running branches
    assert sidecar_mod.ensure_timesfm_sidecar_running(enabled=False) is False
    assert sidecar_mod.ensure_timesfm_sidecar_running(sidecar_url="http://evil.com:8002") is False
    with patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=True):
        assert sidecar_mod.ensure_timesfm_sidecar_running(force_in_test=False) is False

    # Cooldown throttle when not force_in_test
    sidecar_mod._LAST_SIDECAR_SPAWN_TS = 1e18
    with (
        patch("monika.infrastructure.database.db.is_running_under_test_suite", return_value=False),
        patch("monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", return_value=False),
    ):
        assert sidecar_mod.ensure_timesfm_sidecar_running(force_in_test=False) is False

    # Observed spawn ts changed -> health_fn returns True inside lock
    sidecar_mod._LAST_SIDECAR_SPAWN_TS = 1.0
    health_calls = 0

    def _health_side_effect(*_a: object, **_kw: object) -> bool:
        nonlocal health_calls
        health_calls += 1
        if health_calls == 1:
            sidecar_mod._LAST_SIDECAR_SPAWN_TS = 2.0
            return False
        return True

    with patch("monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", side_effect=_health_side_effect):
        assert sidecar_mod.ensure_timesfm_sidecar_running(force_in_test=True) is True

    # Non-nt Popen & wait timeout returning False (both PYTHONPATH unset and set), plus Popen exception
    sidecar_mod._LAST_SIDECAR_SPAWN_TS = 0.0
    monkeypatch.delenv("PYTHONPATH", raising=False)
    with (
        patch("monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", return_value=False),
        patch.object(sidecar_mod.os, "name", "posix"),
        patch("subprocess.Popen") as mock_popen_no_pp,
        patch("time.sleep"),
    ):
        assert sidecar_mod.ensure_timesfm_sidecar_running(wait_seconds=0.01, force_in_test=True) is False
        assert mock_popen_no_pp.call_args.kwargs["env"]["PYTHONUTF8"] == "1"

    monkeypatch.setenv("PYTHONPATH", "existing_pp_dir")
    with (
        patch("monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", return_value=False),
        patch.object(sidecar_mod.os, "name", "posix"),
        patch("subprocess.Popen") as mock_popen_with_pp,
        patch("time.sleep"),
    ):
        assert sidecar_mod.ensure_timesfm_sidecar_running(wait_seconds=0.01, force_in_test=True) is False
        assert "existing_pp_dir" in mock_popen_with_pp.call_args.kwargs["env"]["PYTHONPATH"]

    with (
        patch("monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", return_value=False),
        patch("subprocess.Popen", side_effect=OSError("spawn fail")),
    ):
        assert sidecar_mod.ensure_timesfm_sidecar_running(wait_seconds=0.01, force_in_test=True) is False

    # predict_via_sidecar_http branches: bad URL, list 2D response, exception
    ctx = np.linspace(1.0, 2.0, 20)
    assert await sidecar_mod.predict_via_sidecar_http("http://evil.com:8002", 1.0, ctx, 4) is None

    class _ListResp:
        status = 200

        async def json(self):
            return {"quantiles": [[float(d) for d in range(1, 10)] for _ in range(4)]}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    fake_client = MagicMock(post=MagicMock(return_value=_ListResp()))
    fake_factory = MagicMock(get_local_session=AsyncMock(return_value=fake_client))
    cov_s = {"timestamp": pd.Series([1, 2]), "DXY": pd.Series([1.0, 2.0])}
    with patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=fake_factory):
        res_list = await sidecar_mod.predict_via_sidecar_http("http://127.0.0.1:8002", 1.0, ctx, 4, cov_s)
    assert res_list is not None and "q90" in res_list

    # Covariates dict containing only "timestamp" -> empty covar_dict
    with patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=fake_factory):
        assert (
            await sidecar_mod.predict_via_sidecar_http(
                "http://127.0.0.1:8002", 1.0, ctx, 4, {"timestamp": pd.Series([1])}
            )
            is not None
        )

    # Status 200 with 1D list quantiles & non-dict/non-list quantiles payload -> returns None
    class _WeirdResp:
        status = 200

        def __init__(self, payload: object) -> None:
            self._payload = payload

        async def json(self):
            return {"quantiles": self._payload}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    fake_client.post.side_effect = [_WeirdResp([1.0, 2.0]), _WeirdResp("bad")]
    with patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=fake_factory):
        assert await sidecar_mod.predict_via_sidecar_http("http://127.0.0.1:8002", 1.0, ctx, 4) is None
        assert await sidecar_mod.predict_via_sidecar_http("http://127.0.0.1:8002", 1.0, ctx, 4) is None
    fake_client.post.side_effect = None

    # Request raises TimeoutError and generic RuntimeError -> returns None with explicit warnings
    fake_client.post.side_effect = TimeoutError()
    with patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=fake_factory):
        assert await sidecar_mod.predict_via_sidecar_http("http://127.0.0.1:8002", 1.0, ctx, 4) is None

    fake_client.post.side_effect = RuntimeError("http boom")
    with patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=fake_factory):
        assert await sidecar_mod.predict_via_sidecar_http("http://127.0.0.1:8002", 1.0, ctx, 4) is None

    # build_past_only_covariates_matrix all branches (empty, zero len, timestamp/non-finite, longer, shorter, exact)
    assert quant_mod.build_past_only_covariates_matrix(None, 10) is None
    assert quant_mod.build_past_only_covariates_matrix({"DXY": [1.0]}, 0) is None
    assert quant_mod.build_past_only_covariates_matrix({"timestamp": [1.0, 2.0]}, 2) is None
    assert quant_mod.build_past_only_covariates_matrix({"DXY": [float("nan")]}, 2) is None
    mat = quant_mod.build_past_only_covariates_matrix(
        {
            "timestamp": [1.0, 2.0, 3.0, 4.0],
            "EMPTY": [float("nan"), float("inf")],
            "EXACT": [10.0, 11.0, 12.0, 13.0],
            "LONGER": [1.0, 2.0, 3.0, 4.0, 5.0, 6.0],
            "SHORTER": [99.0, 100.0],
        },
        4,
    )
    assert mat is not None and mat.shape == (3, 4)
    assert list(mat[0]) == [10.0, 11.0, 12.0, 13.0]
    assert list(mat[1]) == [3.0, 4.0, 5.0, 6.0]
    assert list(mat[2]) == [99.0, 99.0, 99.0, 100.0]

    # in_process.py edge branches: sidecar mode uninitialized, get_model_attr=None, timestamp-only covar, None output, short forecast tuple
    assert (
        await inproc_mod.run_in_process_inference(
            "XAUUSD",
            ctx,
            4,
            {},
            mode="sidecar",
            settings={},
            model_initialized=False,
            get_model_attr=None,
            cls_get_model_fn=None,
            has_instance_get_model=False,
            orig_get_model_fn=None,
        )
    )[2] is True
    assert (
        await inproc_mod.run_in_process_inference(
            "XAUUSD",
            ctx,
            4,
            {},
            mode="in_process",
            settings={},
            model_initialized=False,
            get_model_attr=None,
            cls_get_model_fn=None,
            has_instance_get_model=False,
            orig_get_model_fn=None,
        )
    )[2] is True

    class _PredModel:
        def predict(self, context, horizon, return_quantiles):  # no past_only_covariates -> triggers TypeError fallback
            arr = np.tile(np.linspace(1.0, 2.0, 9), (horizon, 1))
            return MagicMock(quantiles=arr)

    q_p, b_p, fb_p = await inproc_mod.run_in_process_inference(
        "XAUUSD",
        ctx,
        4,
        {"timestamp": pd.Series([1, 2])},
        mode="in_process",
        settings={},
        model_initialized=False,
        get_model_attr=lambda _s: _PredModel(),
        cls_get_model_fn=None,
        has_instance_get_model=False,
        orig_get_model_fn=None,
    )
    assert fb_p is False and b_p == "neural_timesfm_3.0" and q_p is not None

    q_p2, b_p2, fb_p2 = await inproc_mod.run_in_process_inference(
        "XAUUSD",
        ctx,
        4,
        {"DXY": pd.Series([1.0, 2.0])},
        mode="in_process",
        settings={},
        model_initialized=False,
        get_model_attr=lambda _s: _PredModel(),
        cls_get_model_fn=None,
        has_instance_get_model=False,
        orig_get_model_fn=None,
    )
    assert fb_p2 is False and b_p2 == "neural_timesfm_3.0" and q_p2 is not None

    assert (
        await inproc_mod.run_in_process_inference(
            "XAUUSD",
            ctx,
            4,
            {},
            mode="in_process",
            settings={},
            model_initialized=True,
            get_model_attr=lambda _s: MagicMock(predict=MagicMock(return_value=None)),
            cls_get_model_fn=None,
            has_instance_get_model=False,
            orig_get_model_fn=None,
        )
    )[2] is True

    assert (
        await inproc_mod.run_in_process_inference(
            "XAUUSD",
            ctx,
            4,
            {},
            mode="in_process",
            settings={},
            model_initialized=True,
            get_model_attr=lambda _s: MagicMock(predict=None, forecast=MagicMock(return_value=(None,))),
            cls_get_model_fn=None,
            has_instance_get_model=False,
            orig_get_model_fn=None,
        )
    )[2] is True

    # Model predict with covariates accepted, but degenerate quantiles (<1e-4 spread)
    class _DegenerateModel:
        def predict(self, context, horizon, return_quantiles, past_only_covariates=None):
            return MagicMock(quantiles=np.ones((horizon, 9)))

    _, _, fb_deg = await inproc_mod.run_in_process_inference(
        "XAUUSD",
        ctx,
        4,
        {"DXY": pd.Series([1.0, 2.0])},
        mode="in_process",
        settings={},
        model_initialized=True,
        get_model_attr=lambda _s: _DegenerateModel(),
        cls_get_model_fn=None,
        has_instance_get_model=False,
        orig_get_model_fn=None,
    )
    assert fb_deg is True

    # Legacy forecast() with TypeError fallback + exception
    class _LegacyModel:
        def forecast(self, inputs, horizon=4):
            return (None, np.ones((1, horizon, 9)))

    q_leg, b_leg, fb_leg = await inproc_mod.run_in_process_inference(
        "XAUUSD",
        ctx,
        4,
        {},
        mode="in_process",
        settings={},
        model_initialized=True,
        get_model_attr=lambda _s: _LegacyModel(),
        cls_get_model_fn=None,
        has_instance_get_model=False,
        orig_get_model_fn=None,
    )
    assert b_leg == "neural_timesfm_legacy" and fb_leg is False and q_leg is not None

    # Unsupported model (neither predict nor forecast) & exception during predict
    _, _, fb_none = await inproc_mod.run_in_process_inference(
        "XAUUSD",
        ctx,
        4,
        {},
        mode="in_process",
        settings={},
        model_initialized=True,
        get_model_attr=lambda _s: object(),
        cls_get_model_fn=None,
        has_instance_get_model=False,
        orig_get_model_fn=None,
    )
    assert fb_none is True

    class _BoomModel:
        def predict(self, **_kw):
            raise RuntimeError("forward boom")

    _, _, fb_boom = await inproc_mod.run_in_process_inference(
        "XAUUSD",
        ctx,
        4,
        {},
        mode="in_process",
        settings={},
        model_initialized=True,
        get_model_attr=lambda _s: _BoomModel(),
        cls_get_model_fn=None,
        has_instance_get_model=False,
        orig_get_model_fn=None,
    )
    assert fb_boom is True


@pytest.mark.asyncio
async def test_engine_all_branches() -> None:
    # autospawn thread exception
    with patch.object(eng_mod.threading, "Thread", side_effect=RuntimeError("thread fail")):
        TimesFMEngine({"timesfm": {"enabled": True, "mode": "sidecar", "autospawn": True}})

    # get_model branches: ImportError, TimesFM3Forecaster (local_files_only fallback), TimesFm legacy, Exception, cached
    TimesFMEngine._model_initialized = False
    TimesFMEngine._model_instance = None

    with patch("importlib.import_module", side_effect=ImportError("no torch")):
        assert TimesFMEngine.get_model({}) is None
        assert TimesFMEngine.get_model({}) is None  # cached hit

    # Double-checked lock hit inside get_model (simulate another thread initializing while acquiring lock)
    class _FlipLock:
        def __enter__(self) -> None:
            TimesFMEngine._model_initialized = True
            TimesFMEngine._model_instance = "cached-in-lock"

        def __exit__(self, *args: object) -> bool:
            return False

    orig_lock = TimesFMEngine._model_lock
    TimesFMEngine._model_initialized = False
    TimesFMEngine._model_instance = None
    TimesFMEngine._model_lock = _FlipLock()
    try:
        assert TimesFMEngine.get_model({}) == "cached-in-lock"
    finally:
        TimesFMEngine._model_lock = orig_lock

    # TimesFM3Forecaster with set_num_threads error & local_files_only error fallback
    fake_torch = types.SimpleNamespace(
        set_num_threads=MagicMock(side_effect=RuntimeError("threads")),
        cuda=types.SimpleNamespace(is_available=lambda: False),
    )
    v3_cls = MagicMock()
    v3_cls.from_pretrained.side_effect = [RuntimeError("no local"), "v3-model"]
    fake_tfm_v3 = types.SimpleNamespace(TimesFM3Forecaster=v3_cls)

    TimesFMEngine._model_initialized = False
    with patch("importlib.import_module", side_effect=[fake_torch, fake_tfm_v3]):
        assert TimesFMEngine.get_model({"timesfm": {"device": "cuda"}}) == "v3-model"

    # Legacy TimesFm (with and without load_from_checkpoint)
    leg_inst = MagicMock()
    fake_tfm_leg = types.SimpleNamespace(TimesFm=MagicMock(return_value=leg_inst))
    TimesFMEngine._model_initialized = False
    with patch("importlib.import_module", side_effect=[fake_torch, fake_tfm_leg]):
        assert TimesFMEngine.get_model({"timesfm": {"device": "cpu"}}) is leg_inst

    leg_no_ckpt = object()
    TimesFMEngine._model_initialized = False
    with patch(
        "importlib.import_module",
        side_effect=[fake_torch, types.SimpleNamespace(TimesFm=MagicMock(return_value=leg_no_ckpt))],
    ):
        assert TimesFMEngine.get_model({"timesfm": {"device": "cpu"}}) is leg_no_ckpt

    # Generic timesfm load error
    TimesFMEngine._model_initialized = False
    with patch("importlib.import_module", side_effect=[fake_torch, RuntimeError("tfm boom")]):
        assert TimesFMEngine.get_model({}) is None

    # Timesfm module without known classes
    TimesFMEngine._model_initialized = False
    with patch("importlib.import_module", side_effect=[fake_torch, types.SimpleNamespace()]):
        assert TimesFMEngine.get_model({}) is None

    TimesFMEngine._model_initialized = False
    TimesFMEngine._model_instance = None

    # Disabled engine
    eng_off = TimesFMEngine({"timesfm": {"enabled": False}})
    fake_sess = MagicMock(flush=AsyncMock())
    assert await eng_off.compute_forecast(fake_sess, "XAUUSD") is None
    assert await eng_off.generate_and_store_universe_forecasts(fake_sess, ["XAUUSD"]) == {
        "status": "disabled",
        "count": 0,
    }

    # Enabled engine: empty df, baseline_atr <= 0, in-process hit, save error, universe batch
    eng_on = TimesFMEngine({"timesfm": {"enabled": True, "mode": "in_process", "autospawn": False}})
    with patch.object(eng_mod, "fetch_multivariate_series", AsyncMock(return_value=(pd.DataFrame(), {}))):
        assert await eng_on.compute_forecast(fake_sess, "XAUUSD") is None

    df_bars = pd.DataFrame({"high": [101.0, 102.0], "low": [99.0, 100.0], "close": [100.0, 101.0]})
    neural_q = {f"q{d * 10}": [100.0 + d] * 4 for d in range(1, 10)}
    with (
        patch.object(eng_mod, "fetch_multivariate_series", AsyncMock(return_value=(df_bars, {}))),
        patch.object(eng_mod, "get_baseline_atr", AsyncMock(return_value=0.0)),
        patch.object(
            eng_mod, "run_in_process_inference", AsyncMock(return_value=(neural_q, "neural_timesfm_3.0", False))
        ),
    ):
        fc = await eng_on.compute_forecast(fake_sess, "XAUUSD", horizon_steps=4)
        assert fc is not None and fc["baseline_atr"] > 0

    # get_or_generate_forecast: cached hit + computed neural save success & error + computed None
    with patch.object(eng_on, "get_latest_forecast", AsyncMock(return_value={"cached": True})):
        assert await eng_on.get_or_generate_forecast(fake_sess, "XAUUSD") == {"cached": True}

    with (
        patch.object(eng_on, "get_latest_forecast", AsyncMock(return_value=None)),
        patch.object(eng_on, "compute_forecast", AsyncMock(return_value=fc)),
        patch.object(eng_on, "save_forecast", AsyncMock()),
    ):
        assert await eng_on.get_or_generate_forecast(fake_sess, "XAUUSD") == fc

    with (
        patch.object(eng_on, "get_latest_forecast", AsyncMock(return_value=None)),
        patch.object(eng_on, "compute_forecast", AsyncMock(return_value=fc)),
        patch.object(eng_on, "save_forecast", AsyncMock(side_effect=RuntimeError("db fail"))),
    ):
        assert await eng_on.get_or_generate_forecast(fake_sess, "XAUUSD") == fc

    with (
        patch.object(eng_on, "get_latest_forecast", AsyncMock(return_value=None)),
        patch.object(eng_on, "compute_forecast", AsyncMock(return_value=None)),
    ):
        assert await eng_on.get_or_generate_forecast(fake_sess, "XAUUSD") is None

    # generate_and_store_universe_forecasts: success + None + exception
    with (
        patch.object(eng_on, "compute_forecast", AsyncMock(side_effect=[fc, None, RuntimeError("sym fail")])),
        patch.object(eng_on, "save_forecast", AsyncMock()),
    ):
        batch = await eng_on.generate_and_store_universe_forecasts(fake_sess, ["XAUUSD", "NONE_SYM", "BADSYM"])
    assert batch["count"] == 1


def test_timesfm_server_all_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))

    # _resolve_run_dir & _init_sidecar_auth_token non-nt chmod branches (pre-resolve WindowsPath before os.name="posix")
    pre_run_dir = tmp_path / "run" / "timesfm"
    with (
        patch.object(srv_mod, "get_timesfm_run_dir", return_value=pre_run_dir),
        patch.object(srv_mod.os, "name", "posix"),
        patch.object(srv_mod.os, "chmod", side_effect=OSError("chmod")),
    ):
        rd = srv_mod._resolve_run_dir()
        tok = srv_mod._init_sidecar_auth_token(rd)
        assert tok

    # init_timesfm_model branches
    srv_mod._model = "already"
    assert srv_mod.init_timesfm_model("m", "cpu") == "already"

    fake_torch = types.SimpleNamespace(
        set_num_threads=MagicMock(side_effect=RuntimeError("t")),
        cuda=types.SimpleNamespace(is_available=lambda: False),
    )
    v3_cls = MagicMock()
    v3_cls.from_pretrained.side_effect = [RuntimeError("no local"), MagicMock(name="m3")]
    srv_mod._model = None
    with patch("importlib.import_module", side_effect=[fake_torch, types.SimpleNamespace(TimesFM3Forecaster=v3_cls)]):
        assert srv_mod.init_timesfm_model("m3", "cpu") is not None

    leg_cls = MagicMock()
    srv_mod._model = None
    with patch("importlib.import_module", side_effect=[fake_torch, types.SimpleNamespace(TimesFm=leg_cls)]):
        assert srv_mod.init_timesfm_model("m2", "cpu") is not None

    srv_mod._model = None
    with patch("importlib.import_module", side_effect=[fake_torch, types.SimpleNamespace()]):
        with pytest.raises(RuntimeError, match="Compatible TimesFM class"):
            srv_mod.init_timesfm_model("m0", "cpu")

    # FastAPI endpoints via TestClient
    client = TestClient(srv_mod.app)
    assert client.get("/health").status_code == 200

    # Auth failures: uninitialized token (503), missing Bearer (401), wrong token (401)
    srv_mod._SIDECAR_AUTH_TOKEN = ""
    assert client.post("/predict", json={"context": list(range(10)), "horizon": 2}).status_code == 503
    srv_mod._SIDECAR_AUTH_TOKEN = "secret-tok"
    assert client.post("/predict", json={"context": list(range(10)), "horizon": 2}).status_code == 401
    assert (
        client.post(
            "/predict",
            json={"context": list(range(10)), "horizon": 2},
            headers={"Authorization": "Bearer wrong"},
        ).status_code
        == 401
    )

    headers = {"Authorization": "Bearer secret-tok"}

    # Lazy init leaving _model=None -> 503
    srv_mod._model = None
    with patch.object(srv_mod, "init_timesfm_model", return_value=None):
        assert (
            client.post("/predict", json={"context": list(range(10)), "horizon": 2}, headers=headers).status_code == 503
        )

    # Input validation errors on direct predict() and via HTTP
    srv_mod._model = MagicMock(predict=MagicMock(return_value=MagicMock(quantiles=np.ones((2, 9)))))
    with pytest.raises(HTTPException) as exc_short:
        srv_mod.predict(srv_mod.PredictRequest.model_construct(context=[1.0], horizon=2))
    assert exc_short.value.status_code == 400

    with pytest.raises(HTTPException) as exc_nan:
        srv_mod.predict(srv_mod.PredictRequest(context=[1.0] * 9 + [float("nan")], horizon=2))
    assert exc_nan.value.status_code == 400

    too_many_covs = {f"c{i}": [1.0] for i in range(srv_mod._MAX_COVARIATE_SERIES + 1)}
    assert (
        client.post(
            "/predict",
            json={"context": [float(i) for i in range(10)], "horizon": 2, "past_only_covariates": too_many_covs},
            headers=headers,
        ).status_code
        == 400
    )

    with pytest.raises(HTTPException) as exc_bad_cov:
        srv_mod.predict(
            srv_mod.PredictRequest.model_construct(
                context=[1.0] * 10,
                horizon=2,
                past_only_covariates={"DXY": [float("inf")]},
            )
        )
    assert exc_bad_cov.value.status_code == 400

    # Valid predict with TypeError fallback (model.predict doesn't accept past_only_covariates)
    class _PredictFallback:
        def predict(self, context, horizon, return_quantiles):
            return MagicMock(quantiles=np.ones((horizon, 9)))

    srv_mod._model = _PredictFallback()
    r_ok = client.post(
        "/predict",
        json={"context": [float(i) for i in range(10)], "horizon": 2, "past_only_covariates": {"DXY": [1.0, 2.0]}},
        headers=headers,
    )
    assert r_ok.status_code == 200

    # Valid predict receiving 2D np.ndarray past_only_covariates matching TimesFM 3.0 contract
    seen_cov: list[object] = []

    class _PredictWithCovariates:
        def predict(self, context, horizon, return_quantiles, past_only_covariates=None):
            seen_cov.append(past_only_covariates)
            return MagicMock(quantiles=np.ones((horizon, 9)))

    srv_mod._model = _PredictWithCovariates()
    r_cov = client.post(
        "/predict",
        json={"context": [float(i) for i in range(10)], "horizon": 2, "past_only_covariates": {"DXY": [1.0, 2.0]}},
        headers=headers,
    )
    assert r_cov.status_code == 200
    assert len(seen_cov) == 1 and isinstance(seen_cov[0], np.ndarray) and seen_cov[0].shape == (1, 10)

    # Bad quantiles shape / missing quantiles / legacy forecast / unsupported model -> 500 or 200
    srv_mod._model = MagicMock(predict=MagicMock(return_value=MagicMock(quantiles=np.ones((2, 2)))))
    assert (
        client.post(
            "/predict", json={"context": [float(i) for i in range(10)], "horizon": 2}, headers=headers
        ).status_code
        == 500
    )

    srv_mod._model = MagicMock(predict=MagicMock(return_value=object()))
    assert (
        client.post(
            "/predict", json={"context": [float(i) for i in range(10)], "horizon": 2}, headers=headers
        ).status_code
        == 500
    )

    srv_mod._model = types.SimpleNamespace(forecast=lambda inputs, horizon: (None, np.ones((1, horizon, 9))))
    assert (
        client.post(
            "/predict", json={"context": [float(i) for i in range(10)], "horizon": 2}, headers=headers
        ).status_code
        == 200
    )

    srv_mod._model = object()
    assert (
        client.post(
            "/predict", json={"context": [float(i) for i in range(10)], "horizon": 2}, headers=headers
        ).status_code
        == 500
    )

    # HTTPException raised inside model.predict propagates cleanly
    srv_mod._model = MagicMock(predict=MagicMock(side_effect=HTTPException(status_code=418, detail="teapot")))
    assert (
        client.post(
            "/predict", json={"context": [float(i) for i in range(10)], "horizon": 2}, headers=headers
        ).status_code
        == 418
    )

    # parent_watchdog when process is running then exits + when stop_event already set & server=None
    stop_ev = threading.Event()
    fake_proc = MagicMock()
    fake_proc.is_running.side_effect = [True, False]
    fake_proc.status.return_value = "running"
    fake_srv = MagicMock(should_exit=False)
    with patch("psutil.Process", return_value=fake_proc):
        srv_mod.parent_watchdog(1234, stop_ev, server=fake_srv, poll_interval=0.001)
    assert fake_srv.should_exit is True

    stop_ev_set = threading.Event()
    stop_ev_set.set()
    srv_mod.parent_watchdog(1234, stop_ev_set, server=None, poll_interval=0.001)

    # main() non-loopback rejection, normal startup (with and without --parent-pid), and __main__ entrypoint
    with patch.object(sys, "argv", ["srv", "--host", "0.0.0.0"]):
        with pytest.raises(SystemExit, match="non-loopback"):
            srv_mod.main()

    mock_uvicorn_srv = MagicMock()
    with (
        patch.object(sys, "argv", ["srv", "--host", "127.0.0.1", "--port", "8099", "--parent-pid", "999999"]),
        patch.object(srv_mod, "init_timesfm_model"),
        patch("uvicorn.Server", return_value=mock_uvicorn_srv),
        patch.object(srv_mod.threading, "Thread") as mock_thread,
    ):
        assert srv_mod.main() == 0
        mock_uvicorn_srv.run.assert_called_once()
        mock_thread.assert_called_once()

    with (
        patch.object(sys, "argv", ["srv", "--host", "127.0.0.1", "--port", "8099"]),
        patch.object(srv_mod, "init_timesfm_model"),
        patch("uvicorn.Server", return_value=mock_uvicorn_srv),
    ):
        assert srv_mod.main() == 0

    import runpy

    v3_ok = MagicMock()
    v3_ok.from_pretrained.return_value = MagicMock()
    with (
        patch.object(sys, "argv", ["srv", "--host", "127.0.0.1", "--port", "8099"]),
        patch("uvicorn.Server", return_value=mock_uvicorn_srv),
        patch.dict(
            sys.modules,
            {"torch": fake_torch, "timesfm": types.SimpleNamespace(TimesFM3Forecaster=v3_ok)},
        ),
    ):
        sys.modules.pop("monika.infrastructure.ml.timesfm.server", None)
        with pytest.raises(SystemExit) as sys_exit:
            runpy.run_module("monika.infrastructure.ml.timesfm.server", run_name="__main__")
        assert sys_exit.value.code == 0

    srv_mod._model = None
    srv_mod._SIDECAR_AUTH_TOKEN = ""


def test_timesfm_shutdown_endpoint_and_stop_helper(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import contextlib
    import threading
    from types import SimpleNamespace
    import psutil
    from fastapi.testclient import TestClient
    import monika.infrastructure.ml.timesfm.server as srv_mod
    import monika.infrastructure.ml.timesfm.sidecar as sidecar_mod

    # 1. Server /shutdown endpoint auth & behavior (with and without active server/event)
    monkeypatch.setattr(srv_mod, "_SIDECAR_AUTH_TOKEN", "tfm-secret")
    fake_srv = SimpleNamespace(should_exit=False)
    ev = threading.Event()
    monkeypatch.setattr(srv_mod, "_active_server", fake_srv)
    monkeypatch.setattr(srv_mod, "_active_stop_event", ev)
    client = TestClient(srv_mod.app)
    assert client.post("/shutdown").status_code == 401
    res = client.post("/shutdown", headers={"Authorization": "Bearer tfm-secret"})
    assert res.status_code == 200 and res.json() == {"status": "shutting_down"}
    assert fake_srv.should_exit is True and ev.is_set() is True

    monkeypatch.setattr(srv_mod, "_active_server", None)
    monkeypatch.setattr(srv_mod, "_active_stop_event", None)
    res_none = client.post("/shutdown", headers={"Authorization": "Bearer tfm-secret"})
    assert res_none.status_code == 200

    # 2. stop_timesfm_sidecar branches
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sidecar_mod, "_OWNED_SIDECAR_TARGET", None)
    assert sidecar_mod.stop_timesfm_sidecar(only_if_owned=True) is False
    assert sidecar_mod.stop_timesfm_sidecar("http://evil.com:8002", only_if_owned=False) is False

    monkeypatch.setattr(sidecar_mod, "get_timesfm_sidecar_token", lambda: "tfm-tok")
    monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_kw: contextlib.nullcontext())
    monkeypatch.setattr(sidecar_mod, "_OWNED_SIDECAR_TARGET", ("http://127.0.0.1:8002", 4242))
    monkeypatch.setattr(
        "monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", lambda *_a, **_kw: False
    )
    assert sidecar_mod.stop_timesfm_sidecar() is True
    assert sidecar_mod._OWNED_SIDECAR_TARGET is None

    # No token + HTTP error + polling until stopped + different URL keeps owner
    monkeypatch.setattr(sidecar_mod, "get_timesfm_sidecar_token", lambda: None)
    monkeypatch.setattr("urllib.request.urlopen", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("down")))
    monkeypatch.setattr("time.sleep", lambda _s: None)
    monkeypatch.setattr(sidecar_mod, "_OWNED_SIDECAR_TARGET", ("http://127.0.0.1:8002", 4242))
    poll_seq = iter([True, False])
    mono_seq = iter([0.0, 0.1, 0.2])
    monkeypatch.setattr(
        "monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", lambda *_a, **_kw: next(poll_seq)
    )
    monkeypatch.setattr(sidecar_mod.time, "monotonic", lambda: next(mono_seq, 5.0))
    assert sidecar_mod.stop_timesfm_sidecar("http://127.0.0.1:9099", only_if_owned=False, timeout=1.0) is True
    assert sidecar_mod._OWNED_SIDECAR_TARGET == ("http://127.0.0.1:8002", 4242)

    # Owner mutated mid-shutdown preserves new owner
    def _mutate_owner(*_a: object, **_kw: object) -> object:
        sidecar_mod._OWNED_SIDECAR_TARGET = ("http://127.0.0.1:8002", 8888)
        return contextlib.nullcontext()

    monkeypatch.setattr("urllib.request.urlopen", _mutate_owner)
    monkeypatch.setattr(
        "monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", lambda *_a, **_kw: False
    )
    assert sidecar_mod.stop_timesfm_sidecar() is True
    assert sidecar_mod._OWNED_SIDECAR_TARGET == ("http://127.0.0.1:8002", 8888)

    # Fallback _terminate_timesfm_pid branches via stop_timesfm_sidecar
    run_dir = sidecar_mod.get_timesfm_run_dir()
    run_dir.mkdir(parents=True, exist_ok=True)
    pid_path = run_dir / ".sidecar.pid"
    tok_path = run_dir / ".sidecar_token"
    monkeypatch.setattr("monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", lambda *_a, **_kw: True)
    monkeypatch.setattr(sidecar_mod.time, "monotonic", lambda: 100.0)

    # Invalid pid file -> fallback to owned_pid=None -> returns False
    pid_path.write_text("not-an-int", encoding="utf-8")
    monkeypatch.setattr(sidecar_mod, "_OWNED_SIDECAR_TARGET", ("http://127.0.0.1:8002", None))
    assert sidecar_mod.stop_timesfm_sidecar(timeout=0.0) is False

    # Valid pid file with non-timesfm cmdline -> refuses fail-closed
    pid_path.write_text("33333", encoding="utf-8")
    with patch.object(psutil, "Process", return_value=SimpleNamespace(cmdline=lambda: ["notepad.exe"])):
        assert sidecar_mod._terminate_timesfm_pid(None) is False

    # Valid pid file raising NoSuchProcess
    with patch.object(psutil, "Process", side_effect=psutil.NoSuchProcess(33333)):
        assert sidecar_mod._terminate_timesfm_pid(None) is False

    # Missing pid file uses owned_pid; kills children (one raises psutil.Error) and proc (wait timeout -> kill)
    pid_path.unlink(missing_ok=True)
    tok_path.write_text("secret", encoding="utf-8")
    pid_path.write_text("44444", encoding="utf-8")
    ok_child = MagicMock()
    err_child = MagicMock()
    err_child.terminate.side_effect = psutil.NoSuchProcess(1)
    proc_mock = MagicMock()
    proc_mock.cmdline.return_value = ["python", "-m", "monika.infrastructure.ml.timesfm.server"]
    proc_mock.children.return_value = [err_child, ok_child]
    proc_mock.wait.side_effect = psutil.TimeoutExpired(1.5)
    with patch.object(psutil, "Process", return_value=proc_mock):
        assert sidecar_mod._terminate_timesfm_pid(None) is True
    ok_child.terminate.assert_called_once()
    proc_mock.terminate.assert_called_once()
    proc_mock.kill.assert_called_once()
    assert not pid_path.exists() and not tok_path.exists()

    # Clean wait without timeout using owned_pid when pid file absent
    proc_clean = MagicMock()
    proc_clean.cmdline.return_value = ["python", "-m", "monika.infrastructure.ml.timesfm.server"]
    proc_clean.children.return_value = []
    with patch.object(psutil, "Process", return_value=proc_clean):
        assert sidecar_mod._terminate_timesfm_pid(55555) is True
    proc_clean.kill.assert_not_called()

    monkeypatch.setattr(sidecar_mod, "_OWNED_SIDECAR_TARGET", None)
