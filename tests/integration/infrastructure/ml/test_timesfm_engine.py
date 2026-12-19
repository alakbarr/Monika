import pytest
from datetime import timedelta
from unittest.mock import patch
from monika.infrastructure.database.models import PriceOHLCV, TechnicalIndicator, TimesFMForecast
from monika.infrastructure.ml.timesfm_engine import TimesFMEngine
import monika.core.primitives.clock as clock


@pytest.mark.asyncio
async def test_timesfm_engine_initialization():
    settings = {
        "timesfm": {
            "enabled": True,
            "device": "cpu",
            "horizon_hours": 24,
            "cache_ttl_hours": 8.0,
        }
    }
    engine = TimesFMEngine(settings)
    assert engine.enabled is True
    assert engine.sidecar_timeout == 15.0
    assert engine.horizon_hours == 24
    assert engine.cache_ttl_hours == 8.0


async def _seed_test_bars(db_session, symbol="XAUUSD", count=40):
    now = clock.now()
    for i in range(count):
        t = now - timedelta(hours=(count - i))
        price = 2000.0 + (i * 0.5)
        bar = PriceOHLCV(
            symbol=symbol,
            timeframe="H1",
            timestamp=t,
            open=price - 1.0,
            high=price + 2.0,
            low=price - 2.0,
            close=price,
            volume=100.0,
        )
        db_session.add(bar)

    atr_ind = TechnicalIndicator(
        symbol=symbol,
        indicator_name="ATR_14",
        timeframe="H1",
        timestamp=now,
        value_json='{"atr": 5.0}',
    )
    db_session.add(atr_ind)
    await db_session.commit()


@pytest.mark.asyncio
async def test_timesfm_compute_and_save_forecast(db_session):
    await _seed_test_bars(db_session, "XAUUSD")

    from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository

    mock_quantiles = {f"q{d * 10}": [2000.0 + d * 1.5] * 24 for d in range(1, 10)}

    class _FakeResp:
        status = 200

        async def json(self):
            return {"quantiles": mock_quantiles}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    class _FakeHttpClient:
        def post(self, *_args, **_kwargs):
            return _FakeResp()

    class _FakeFactory:
        async def get_local_session(self):
            return _FakeHttpClient()

    engine = TimesFMEngine({"timesfm": {"enabled": True, "mode": "sidecar"}})
    assert engine.allow_statistical_fallback is False
    with patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=_FakeFactory()):
        forecast = await engine.compute_forecast(db_session, "XAUUSD", timeframe="H1", horizon_steps=24)

    assert forecast is not None
    assert forecast["is_fallback"] is False
    assert forecast["symbol"] == "XAUUSD"
    assert forecast["horizon_steps"] == 24
    assert "quantiles" in forecast
    assert len(forecast["quantiles"]["q50"]) == 24
    assert forecast["expected_range"] > 0
    assert "quantile_skew" in forecast
    assert "volatility_expansion_ratio" in forecast
    assert len(forecast["reachability_envelope"]) == 24

    # Save neural forecast to database
    saved = await engine.save_forecast(db_session, forecast)
    await db_session.commit()
    assert saved.id is not None

    # Guardrail: synthetic fallback forecasts must never be persisted
    with pytest.raises(ValueError, match="is_fallback=True"):
        await engine.save_forecast(db_session, {**forecast, "is_fallback": True})

    # Seed a legacy synthetic fallback row newer than neural row -> both DB read paths must ignore it
    poisoned = TimesFMForecast(
        symbol="XAUUSD",
        timeframe="H1",
        generated_at=clock.now() + timedelta(minutes=5),
        horizon_steps=24,
        quantiles_json='{"q50": [9999.0]}',
        expected_range=999.0,
        quantile_skew=0.9,
        volatility_expansion_ratio=9.0,
        reachability_envelope="[]",
        model_backend="statistical_garch_fallback",
        is_fallback=True,
    )
    db_session.add(poisoned)
    await db_session.commit()

    # Retrieve from database via engine and risk repo -> canonical neural envelope only
    retrieved = await engine.get_latest_forecast(db_session, "XAUUSD", timeframe="H1", max_age_hours=8.0)
    assert retrieved is not None
    assert retrieved["symbol"] == "XAUUSD"
    assert retrieved["is_fallback"] is False
    assert retrieved["expected_range"] == forecast["expected_range"]
    assert retrieved["quantile_skew"] == forecast["quantile_skew"]

    repo = SqlAlchemyRiskRepository(db_session)
    risk_fc = await repo.get_latest_timesfm_forecast(
        symbol="XAUUSD", timeframe="H1", max_age_hours=8.0, session=db_session
    )
    assert risk_fc is not None
    assert risk_fc["is_fallback"] is False
    assert "quantiles" in risk_fc
    assert risk_fc["volatility_expansion_ratio"] == forecast["volatility_expansion_ratio"]


@pytest.mark.asyncio
async def test_timesfm_sidecar_prediction(db_session):
    from unittest.mock import patch

    await _seed_test_bars(db_session, "XAUUSD")
    engine = TimesFMEngine({"timesfm": {"enabled": True, "mode": "sidecar", "sidecar_url": "http://127.0.0.1:8002"}})
    assert engine.mode == "sidecar"

    mock_quantiles = {f"q{d * 10}": [2000.0 + d * 0.5] * 24 for d in range(1, 10)}

    class _FakeResp:
        status = 200

        async def json(self):
            return {"quantiles": mock_quantiles}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    class _FakeHttpClient:
        def post(self, *_args, **_kwargs):
            return _FakeResp()

    class _FakeFactory:
        async def get_local_session(self):
            return _FakeHttpClient()

    with patch("monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=_FakeFactory()):
        fc = await engine.compute_forecast(db_session, "XAUUSD", timeframe="H1", horizon_steps=24)

    assert fc is not None
    assert fc["model_backend"] == "neural_timesfm_3.0_sidecar"
    assert fc["is_fallback"] is False
    assert fc["quantiles"] == mock_quantiles


@pytest.mark.asyncio
async def test_timesfm_sidecar_fallback_when_offline(db_session):
    from unittest.mock import patch

    await _seed_test_bars(db_session, "XAUUSD")

    class _OfflineResp:
        status = 503

        async def text(self):
            return "sidecar offline"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    class _OfflineHttpClient:
        def post(self, *_args, **_kwargs):
            return _OfflineResp()

    class _OfflineFactory:
        async def get_local_session(self):
            return _OfflineHttpClient()

    # 1. Fail-closed default: returns None when neural backend is unreachable
    engine_closed = TimesFMEngine(
        {"timesfm": {"enabled": True, "mode": "sidecar", "sidecar_url": "http://127.0.0.1:8002"}}
    )
    with (
        patch(
            "monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=_OfflineFactory()
        ),
        patch.object(TimesFMEngine, "get_model", return_value=None),
    ):
        assert await engine_closed.compute_forecast(db_session, "XAUUSD", timeframe="H1", horizon_steps=24) is None

    # 2. Explicit opt-in allow_statistical_fallback=True produces statistical prediction without DB persistence
    engine_opt_in = TimesFMEngine(
        {
            "timesfm": {
                "enabled": True,
                "mode": "sidecar",
                "sidecar_url": "http://127.0.0.1:8002",
                "allow_statistical_fallback": True,
            }
        }
    )
    with (
        patch(
            "monika.infrastructure.ml.timesfm.sidecar.HttpClientFactory.get_instance", return_value=_OfflineFactory()
        ),
        patch.object(TimesFMEngine, "get_model", return_value=None),
    ):
        fc = await engine_opt_in.get_or_generate_forecast(db_session, "XAUUSD", timeframe="H1", horizon=24)

    assert fc is not None
    assert fc["model_backend"] == "statistical_garch_fallback"
    assert fc["is_fallback"] is True
    assert "q50" in fc["quantiles"]
    assert await engine_opt_in.get_latest_forecast(db_session, "XAUUSD", timeframe="H1", max_age_hours=8.0) is None


def test_check_timesfm_sidecar_health():
    from unittest.mock import MagicMock, patch
    from monika.infrastructure.ml.timesfm_engine import check_timesfm_sidecar_health

    mock_resp = MagicMock()
    mock_resp.status = 200
    mock_resp.__enter__.return_value = mock_resp

    with patch("urllib.request.urlopen", return_value=mock_resp):
        assert check_timesfm_sidecar_health("http://127.0.0.1:8002") is True

    with patch("urllib.request.urlopen", side_effect=Exception("Connection refused")):
        assert check_timesfm_sidecar_health("http://127.0.0.1:8002") is False


def test_ensure_timesfm_sidecar_running_already_healthy():
    from unittest.mock import patch
    from monika.infrastructure.ml.timesfm_engine import ensure_timesfm_sidecar_running

    with patch("monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health", return_value=True):
        assert ensure_timesfm_sidecar_running(force_in_test=True) is True


def test_ensure_timesfm_sidecar_running_spawns_process():
    import os
    from unittest.mock import MagicMock, patch
    from monika.infrastructure.ml.timesfm_engine import ensure_timesfm_sidecar_running

    mock_proc = MagicMock()
    with patch(
        "monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health",
        side_effect=[False, True],
    ):
        with patch("subprocess.Popen", return_value=mock_proc) as mock_popen:
            success = ensure_timesfm_sidecar_running(wait_seconds=1.0, force_in_test=True)
            assert success is True
            assert mock_popen.called
            call_args = mock_popen.call_args[0][0]
            assert any("--parent-pid" in arg for arg in call_args)
            assert "monika.infrastructure.ml.timesfm.server" in call_args
            assert "--port" in call_args
            assert call_args[call_args.index("--port") + 1] == "8002"
            if os.name == "nt":
                flags = mock_popen.call_args.kwargs["creationflags"]
                assert flags & 0x08000000
                assert flags & 0x00000200
                assert not (flags & 0x00000008)


def test_ensure_timesfm_sidecar_running_dynamic_port():
    from unittest.mock import MagicMock, patch
    from monika.infrastructure.ml.timesfm_engine import ensure_timesfm_sidecar_running

    mock_proc = MagicMock()
    with patch(
        "monika.infrastructure.ml.timesfm_engine.check_timesfm_sidecar_health",
        side_effect=[False, True],
    ):
        with patch("subprocess.Popen", return_value=mock_proc) as mock_popen:
            success = ensure_timesfm_sidecar_running(
                sidecar_url="http://127.0.0.1:9095",
                wait_seconds=1.0,
                force_in_test=True,
            )
            assert success is True
            assert mock_popen.called
            call_args = mock_popen.call_args[0][0]
            assert "--port" in call_args
            assert call_args[call_args.index("--port") + 1] == "9095"


def test_timesfm_server_watchdog_graceful_shutdown_and_run_dir(tmp_path, monkeypatch):
    import threading
    from monika.infrastructure.ml.timesfm.server import _resolve_run_dir, parent_watchdog

    class _FakeServer:
        should_exit: bool = False

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    assert _resolve_run_dir() == tmp_path / "run" / "timesfm"

    stop_event = threading.Event()
    fake_server = _FakeServer()
    # Non-existent PID must trigger graceful uvicorn shutdown flag rather than os._exit
    parent_watchdog(parent_pid=999999999, stop_event=stop_event, server=fake_server, poll_interval=0.01)
    assert fake_server.should_exit is True
    assert stop_event.is_set() is True
