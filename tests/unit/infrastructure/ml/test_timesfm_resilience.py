"""Regression & full-branch tests for TimesFM sidecar, server, and batch DB isolation."""

from __future__ import annotations

from datetime import timedelta
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient
import numpy as np
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

import monika.core.primitives.clock as clock
from monika.core.primitives.memory_guard import HostMemorySnapshot
from monika.infrastructure.database.models import PriceOHLCV, TechnicalIndicator, TimesFMForecast
import monika.infrastructure.ml.timesfm.engine as eng_mod
import monika.infrastructure.ml.timesfm.server as srv_mod
import monika.infrastructure.ml.timesfm.sidecar as sidecar_mod


async def _seed_bars(db_session, symbol: str, count: int = 35) -> None:
    now = clock.now()
    for i in range(count):
        t = now - timedelta(hours=(count - i))
        price = 100.0 + i * 0.2
        db_session.add(
            PriceOHLCV(
                symbol=symbol,
                timeframe="H1",
                timestamp=t,
                open=price - 0.5,
                high=price + 1.0,
                low=price - 1.0,
                close=price,
                volume=100.0,
            )
        )
    db_session.add(
        TechnicalIndicator(
            symbol=symbol,
            indicator_name="ATR_14",
            timeframe="H1",
            timestamp=now,
            value_json='{"atr": 1.5}',
        )
    )
    await db_session.commit()


def test_sidecar_circuit_backoff_memory_guard_and_log_redirection(tmp_path: Path, monkeypatch) -> None:
    sidecar_mod.reset_sidecar_circuit()
    sidecar_mod._LAST_SIDECAR_SPAWN_TS = 0.0

    # Circuit open/trip/expire/reset
    url = "http://127.0.0.1:8002"
    assert sidecar_mod.is_sidecar_circuit_open(url) is False
    sidecar_mod.trip_sidecar_circuit(url, cooldown_seconds=30.0)
    assert sidecar_mod.is_sidecar_circuit_open(url) is True
    sidecar_mod.reset_sidecar_circuit(url)
    assert sidecar_mod.is_sidecar_circuit_open(url) is False

    # Exponential backoff math
    assert sidecar_mod._compute_spawn_cooldown(0) == 60.0
    assert sidecar_mod._compute_spawn_cooldown(1) == 60.0
    assert sidecar_mod._compute_spawn_cooldown(2) == 120.0
    assert sidecar_mod._compute_spawn_cooldown(10) == 1800.0

    # check_timesfm_sidecar_ready: non-200, empty body, loading, ok, exception
    class _Resp:
        def __init__(self, status: int, body: bytes) -> None:
            self.status = status
            self._body = body

        def read(self) -> bytes:
            return self._body

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    with patch("urllib.request.urlopen", return_value=_Resp(503, b"")):
        assert sidecar_mod.check_timesfm_sidecar_ready(url) == (False, "http_503")
    with patch("urllib.request.urlopen", return_value=_Resp(200, b"")):
        assert sidecar_mod.check_timesfm_sidecar_ready(url) == (True, "ok")
    with patch(
        "urllib.request.urlopen",
        return_value=_Resp(200, json.dumps({"status": "loading", "model_loaded": False}).encode()),
    ):
        assert sidecar_mod.check_timesfm_sidecar_ready(url) == (False, "loading")
    with patch(
        "urllib.request.urlopen",
        return_value=_Resp(200, json.dumps({"status": "ok", "model_loaded": True}).encode()),
    ):
        assert sidecar_mod.check_timesfm_sidecar_ready(url) == (True, "ok")
    with patch("urllib.request.urlopen", side_effect=OSError("refused")):
        assert sidecar_mod.check_timesfm_sidecar_ready(url) == (False, "unreachable")

    # _open_sidecar_log_handle: unredirected in tests, normal append, truncate oversized, OSError fallback
    monkeypatch.delenv("MONIKA_DATA_DIR", raising=False)
    assert sidecar_mod._open_sidecar_log_handle(in_test_suite=True) == (None, None)

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    h1, p1 = sidecar_mod._open_sidecar_log_handle(in_test_suite=True)
    assert h1 is not None and p1 is not None
    h1.write("boot line\n")
    h1.close()

    with monkeypatch.context() as mp:
        mp.setattr(sidecar_mod, "_SIDECAR_MAX_LOG_BYTES", 1)
        h2, p2 = sidecar_mod._open_sidecar_log_handle(in_test_suite=False)
        assert h2 is not None and p2 == p1
        h2.close()

    with patch("builtins.open", side_effect=OSError("disk locked")):
        assert sidecar_mod._open_sidecar_log_handle(in_test_suite=False) == (None, None)

    # Pre-flight memory guard defers spawn cleanly
    low_snap = HostMemorySnapshot(
        available_ram_mb=128.0, total_ram_mb=8192.0, commit_free_mb=512.0, commit_percent=95.0
    )
    with (
        patch("monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", return_value=False),
        patch.object(sidecar_mod, "has_sufficient_host_memory", return_value=(False, low_snap)),
        patch("subprocess.Popen") as mock_popen,
    ):
        assert sidecar_mod.ensure_timesfm_sidecar_running(force_in_test=True) is False
        assert mock_popen.called is False
        assert sidecar_mod.is_sidecar_circuit_open(url) is True

    # Early exit via proc.poll() == -1073741819 (0xc0000005) aborts wait loop immediately & closes log handle safely
    sidecar_mod.reset_sidecar_circuit()
    sidecar_mod._LAST_SIDECAR_SPAWN_TS = 0.0
    ok_snap = HostMemorySnapshot(
        available_ram_mb=4096.0, total_ram_mb=16384.0, commit_free_mb=12000.0, commit_percent=25.0
    )
    crashed_proc = MagicMock()
    crashed_proc.poll.return_value = -1073741819
    bad_close_handle = MagicMock()
    bad_close_handle.close.side_effect = OSError("close err")

    with (
        monkeypatch.context() as mp,
        patch("monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", return_value=False),
        patch.object(sidecar_mod, "has_sufficient_host_memory", return_value=(True, ok_snap)),
        patch("subprocess.Popen", return_value=crashed_proc),
        patch("time.sleep"),
    ):
        mp.setattr(
            sidecar_mod, "_open_sidecar_log_handle", lambda *_a, **_kw: (bad_close_handle, tmp_path / "sidecar.log")
        )
        assert sidecar_mod.ensure_timesfm_sidecar_running(wait_seconds=10.0, force_in_test=True) is False
        assert crashed_proc.poll.call_count == 1
        assert sidecar_mod.is_sidecar_circuit_open(url) is True

    # Also cover early exit without log_path (log_hint empty)
    sidecar_mod.reset_sidecar_circuit()
    sidecar_mod._LAST_SIDECAR_SPAWN_TS = 0.0
    with (
        monkeypatch.context() as mp,
        patch("monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", return_value=False),
        patch.object(sidecar_mod, "has_sufficient_host_memory", return_value=(True, ok_snap)),
        patch("subprocess.Popen", return_value=crashed_proc),
        patch("time.sleep"),
    ):
        mp.setattr(sidecar_mod, "_open_sidecar_log_handle", lambda *_a, **_kw: (None, None))
        assert sidecar_mod.ensure_timesfm_sidecar_running(wait_seconds=10.0, force_in_test=True) is False

    sidecar_mod.reset_sidecar_circuit()
    sidecar_mod._LAST_SIDECAR_SPAWN_TS = 0.0


@pytest.mark.asyncio
async def test_predict_via_sidecar_http_trips_circuit_on_503() -> None:
    sidecar_mod.reset_sidecar_circuit()
    url = "http://127.0.0.1:8002"

    class _Resp503:
        status = 503

        async def text(self) -> str:
            return "loading"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    class _Resp500:
        status = 500

        async def text(self) -> str:
            return "boom"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    fake_client = MagicMock()
    fake_factory = MagicMock(get_local_session=AsyncMock(return_value=fake_client))
    ctx = np.linspace(1.0, 2.0, 20)

    fake_client.post.return_value = _Resp500()
    with patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=fake_factory):
        assert await sidecar_mod.predict_via_sidecar_http(url, 1.0, ctx, 4) is None
    assert sidecar_mod.is_sidecar_circuit_open(url) is False

    fake_client.post.return_value = _Resp503()
    with patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=fake_factory):
        assert await sidecar_mod.predict_via_sidecar_http(url, 1.0, ctx, 4) is None
    assert sidecar_mod.is_sidecar_circuit_open(url) is True
    sidecar_mod.reset_sidecar_circuit()


def test_server_nonblocking_lifespan_health_and_loading_503() -> None:
    orig_model = srv_mod._model
    orig_loading = srv_mod._model_loading
    orig_err = srv_mod._model_load_error
    orig_tok = srv_mod._SIDECAR_AUTH_TOKEN
    try:
        srv_mod._SIDECAR_AUTH_TOKEN = "tok"
        headers = {"Authorization": "Bearer tok"}
        client = TestClient(srv_mod.app)

        # Health while loading & /predict returns 503 loading
        srv_mod._model = None
        srv_mod._model_loading = True
        srv_mod._model_load_error = None
        h_load = client.get("/health").json()
        assert h_load["status"] == "loading" and h_load["model_loaded"] is False
        r_load = client.post("/predict", json={"context": [1.0] * 10, "horizon": 2}, headers=headers)
        assert r_load.status_code == 503 and "still loading" in r_load.text

        # Background loader failure populates _model_load_error -> /health error & /predict 503 error
        srv_mod._model_loading = False
        with patch.object(srv_mod, "init_timesfm_model", side_effect=RuntimeError("weights missing")):
            srv_mod._load_model_in_background()
        assert srv_mod._model_loading is False
        assert srv_mod._model_load_error is not None and "weights missing" in srv_mod._model_load_error
        h_err = client.get("/health").json()
        assert h_err["status"] == "error" and "weights missing" in h_err["error"]
        r_err = client.post("/predict", json={"context": [1.0] * 10, "horizon": 2}, headers=headers)
        assert r_err.status_code == 503 and "failed to load" in r_err.text

        # Background loader success & lifespan startup (both when _model is None and when already loaded)
        srv_mod._model = None
        srv_mod._model_load_error = None
        with patch.object(srv_mod, "init_timesfm_model", side_effect=lambda *_a: setattr(srv_mod, "_model", object())):
            with TestClient(srv_mod.app) as live_client:
                assert live_client.get("/health").status_code == 200

        # Lifespan when _model is already loaded (bg_task stays None)
        srv_mod._model = object()
        with TestClient(srv_mod.app) as loaded_client:
            assert loaded_client.get("/health").json()["status"] == "ok"

        # Lifespan shutdown cancellation when bg_task is still running
        import threading

        gate = threading.Event()
        srv_mod._model = None
        srv_mod._model_loading = False

        def _slow_init(*_a) -> None:
            gate.wait(timeout=2.0)

        with patch.object(srv_mod, "init_timesfm_model", side_effect=_slow_init):
            with TestClient(srv_mod.app):
                pass
            gate.set()
    finally:
        srv_mod._model = orig_model
        srv_mod._model_loading = orig_loading
        srv_mod._model_load_error = orig_err
        srv_mod._SIDECAR_AUTH_TOKEN = orig_tok


@pytest.mark.asyncio
async def test_batch_timesfm_savepoint_isolation_and_sidecar_short_circuit(db_session) -> None:
    sidecar_mod.reset_sidecar_circuit()
    for sym in ("EURUSD", "XAGUSD", "XAUUSD"):
        await _seed_bars(db_session, sym)

    eng = eng_mod.TimesFMEngine({"timesfm": {"enabled": True, "mode": "sidecar", "autospawn": False}})
    eng._model_initialized = False

    # 1. Batch pre-check short-circuits when sidecar is not ready (loading or unreachable)
    with patch.object(eng_mod, "check_timesfm_sidecar_ready", return_value=(False, "unreachable")):
        res_unavail = await eng.generate_and_store_universe_forecasts(db_session, ["EURUSD", "XAGUSD", "XAUUSD"])
    assert res_unavail["status"] == "sidecar_unavailable" and res_unavail["count"] == 0
    assert sidecar_mod.is_sidecar_circuit_open(eng.sidecar_url) is True

    # 2. Subsequent call skips immediately because circuit is open
    res_open = await eng.generate_and_store_universe_forecasts(db_session, ["EURUSD", "XAGUSD", "XAUUSD"])
    assert res_open["status"] == "sidecar_unavailable" and res_open["count"] == 0

    # Also test state_label == "loading" branch
    sidecar_mod.reset_sidecar_circuit()
    with patch.object(eng_mod, "check_timesfm_sidecar_ready", return_value=(False, "loading")):
        res_loading = await eng.generate_and_store_universe_forecasts(db_session, ["EURUSD"])
    assert res_loading["status"] == "sidecar_unavailable"

    # 3. Mid-batch circuit trip aborts remaining symbols immediately
    sidecar_mod.reset_sidecar_circuit()
    calls: list[str] = []

    async def _trip_on_first(_sess, sym, **_kw):
        calls.append(sym)
        sidecar_mod.trip_sidecar_circuit(eng.sidecar_url)
        return None

    with (
        patch.object(eng_mod, "check_timesfm_sidecar_ready", return_value=(True, "ok")),
        patch.object(eng, "compute_forecast", side_effect=_trip_on_first),
    ):
        res_mid = await eng.generate_and_store_universe_forecasts(db_session, ["EURUSD", "XAGUSD", "XAUUSD"])
    assert calls == ["EURUSD"]
    assert res_mid["count"] == 0

    # 4. Savepoint isolation on REAL AsyncSession: SQL error on XAGUSD must NOT poison XAUUSD
    sidecar_mod.reset_sidecar_circuit()
    good_q = {f"q{d * 10}": [100.0 + d] * 24 for d in range(1, 10)}

    async def _side_effect_compute(sess, sym, timeframe="H1", horizon_steps=24, as_of=None):
        if sym == "XAGUSD":
            raise OperationalError("SELECT 1", {}, Exception("simulated block read error"))
        return {
            "symbol": sym,
            "timeframe": timeframe,
            "generated_at": clock.now(),
            "horizon_steps": horizon_steps,
            "current_price": 105.0,
            "baseline_atr": 1.5,
            "quantiles": good_q,
            "expected_range": 4.0,
            "quantile_skew": 0.1,
            "volatility_expansion_ratio": 1.2,
            "reachability_envelope": [1.0] * horizon_steps,
            "model_backend": "neural_timesfm_3.0_sidecar",
            "is_fallback": False,
        }

    with (
        patch.object(eng_mod, "check_timesfm_sidecar_ready", return_value=(True, "ok")),
        patch.object(eng, "compute_forecast", side_effect=_side_effect_compute),
    ):
        res_iso = await eng.generate_and_store_universe_forecasts(db_session, ["EURUSD", "XAGUSD", "XAUUSD"])
    await db_session.commit()
    assert res_iso["status"] == "success"
    assert res_iso["count"] == 2
    assert set(res_iso["forecasts"].keys()) == {"EURUSD", "XAUUSD"}

    persisted = (await db_session.execute(select(TimesFMForecast.symbol))).scalars().all()
    assert set(persisted) == {"EURUSD", "XAUUSD"}

    # 5. Auto-spawn thread exception is safely caught without failing __init__
    sidecar_mod.reset_sidecar_circuit()
    with patch.object(eng_mod.threading, "Thread", side_effect=RuntimeError("thread cap")):
        eng_err = eng_mod.TimesFMEngine({"timesfm": {"enabled": True, "mode": "sidecar", "autospawn": True}})
    assert eng_err.enabled is True
    sidecar_mod.reset_sidecar_circuit()
