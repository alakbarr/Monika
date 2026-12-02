"""Comprehensive unit and loopback-HTTP tests for FREDClientCoordinator."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import aiohttp
from aiohttp import web
import pytest

from monika.infrastructure.data_ingestion.sources._fred_client import (
    FREDClientCoordinator,
    fetch_fred_observations,
)
from monika.infrastructure.llm.rate_limiting import http_retry


@pytest.mark.asyncio
async def test_fred_client_cache_hit_upgrade_and_skip() -> None:
    FREDClientCoordinator.reset()
    coord = FREDClientCoordinator.get_instance()
    coord.configure(max_concurrent=2, min_interval_seconds=0.0)
    coord.configure(max_concurrent=2, min_interval_seconds=0.0)
    coord.configure(max_concurrent=3)

    assert await coord.fetch_observations("", "key") is None
    assert await coord.fetch_observations("DGS10", "") is None

    calls: list[dict[str, Any]] = []

    async def _fake_fetch(_url: str, *, params: dict[str, Any], **kw: Any) -> Any:
        calls.append(dict(params))
        sid = params["series_id"]
        if sid == "EMPTY":
            return {"observations": []}
        if sid == "BAD_TYPE":
            return {"observations": "invalid"}
        if sid == "FAIL":
            return None
        return {
            "observations": [
                {"date": "2026-12-02", "value": "4.20"},
                {"date": "2026-12-01", "value": "4.18"},
            ]
        }

    res_12 = await fetch_fred_observations("WALCL", "k", limit=12, fetch_fn=_fake_fetch)
    assert res_12 is not None and len(res_12) == 2
    assert len(calls) == 1

    res_1 = await coord.fetch_observations("WALCL", "k", limit=1, fetch_fn=_fake_fetch)
    assert res_1 is not None and len(res_1) == 1
    assert len(calls) == 1

    res_45 = await coord.fetch_observations("WALCL", "k", limit=45, fetch_fn=_fake_fetch)
    assert res_45 is not None and len(res_45) == 2
    assert len(calls) == 2

    res_nc = await coord.fetch_observations("WALCL", "k", limit=1, fetch_fn=_fake_fetch, use_cache=False)
    assert res_nc is not None and len(res_nc) == 2
    assert len(calls) == 3

    assert await coord.fetch_observations("EMPTY", "k", fetch_fn=_fake_fetch) == []
    assert await coord.fetch_observations("BAD_TYPE", "k", fetch_fn=_fake_fetch) == []
    assert await coord.fetch_observations("FAIL", "k", fetch_fn=_fake_fetch) is None


@pytest.mark.asyncio
async def test_fred_client_singleflight_coalescing_exception_and_cancel() -> None:
    FREDClientCoordinator.reset()
    coord = FREDClientCoordinator.get_instance()
    coord.configure(max_concurrent=2, min_interval_seconds=0.0)

    started = asyncio.Event()
    release = asyncio.Event()
    call_count = 0

    async def _slow_fetch(_url: str, **kw: Any) -> dict[str, Any]:
        nonlocal call_count
        call_count += 1
        started.set()
        await release.wait()
        return {"observations": [{"date": "2026-12-02", "value": "4.50"}]}

    t1 = asyncio.create_task(coord.fetch_observations("DGS10", "k", limit=45, fetch_fn=_slow_fetch, use_cache=False))
    await started.wait()
    t2 = asyncio.create_task(coord.fetch_observations("DGS10", "k", limit=45, fetch_fn=_slow_fetch, use_cache=False))
    t3 = asyncio.create_task(coord.fetch_observations("DGS10", "k", limit=45, fetch_fn=_slow_fetch, use_cache=False))
    await asyncio.sleep(0.01)
    release.set()
    r1, r2, r3 = await asyncio.gather(t1, t2, t3)
    assert call_count == 1
    assert r1 == r2 == r3

    async def _boom(_url: str, **kw: Any) -> Any:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await coord.fetch_observations("DGS2", "k", fetch_fn=_boom, use_cache=False)

    started_c = asyncio.Event()

    async def _hang(_url: str, **kw: Any) -> Any:
        started_c.set()
        await asyncio.sleep(10.0)
        return {"observations": []}

    tc = asyncio.create_task(coord.fetch_observations("DGS30", "k", fetch_fn=_hang, use_cache=False))
    await started_c.wait()
    tc.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tc


@pytest.mark.asyncio
async def test_fred_client_pacing_and_aimd_congestion() -> None:
    FREDClientCoordinator.reset()
    coord = FREDClientCoordinator.get_instance()
    coord.configure(max_concurrent=1, min_interval_seconds=0.0)

    coord._on_congestion(500, None)
    assert coord._cooldown_until == 0.0
    coord._on_congestion(429, 0.02)
    assert coord._cooldown_until > 0.0
    await coord._acquire_pacing_slot(asyncio.get_running_loop())

    coord.configure(max_concurrent=1, min_interval_seconds=0.02)
    coord._cooldown_until = 0.0
    coord._next_allowed_ts = 0.0
    loop = asyncio.get_running_loop()
    await coord._acquire_pacing_slot(loop)
    await coord._acquire_pacing_slot(loop)
    coord._on_congestion(500, None)
    assert coord.current_interval_seconds > coord.base_interval_seconds
    coord._on_success()
    assert coord.current_interval_seconds < coord.max_interval_seconds
    coord.configure(min_interval_seconds=0.02)
    coord._on_success()


@pytest.mark.asyncio
async def test_fred_client_real_loopback_500_recovery_and_redaction(caplog: pytest.LogCaptureFixture) -> None:
    FREDClientCoordinator.reset()
    http_retry._CIRCUIT_BREAKER.clear()
    http_retry._CIRCUIT_BREAKER_FAILURES.clear()

    attempts = 0

    async def _handler(_request: web.Request) -> web.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return web.json_response(
                {"error_code": 500, "error_message": "Internal Server Error"},
                status=500,
            )
        return web.json_response({"observations": [{"date": "2026-12-02", "value": "4.15"}]}, status=200)

    app = web.Application()
    app.router.add_get("/fred/series/observations", _handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    assert site._server is not None
    port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]
    api_url = f"http://127.0.0.1:{port}/fred/series/observations"
    secret = "TEST_FRED_SECRET_XYZ987"

    try:
        coord = FREDClientCoordinator.get_instance()
        coord.configure(max_concurrent=2, min_interval_seconds=0.01)
        async with aiohttp.ClientSession() as session:
            with caplog.at_level(logging.WARNING, logger="TradingAgent.HTTPRetry"):
                obs = await coord.fetch_observations(
                    "DGS10",
                    secret,
                    limit=45,
                    api_url=api_url,
                    session=session,
                    max_retries=3,
                    base_delay=0.01,
                    timeout=5,
                )
        assert obs == [{"date": "2026-12-02", "value": "4.15"}]
        assert attempts == 2
        assert "series_id=DGS10" in caplog.text
        assert "(attempt 1/3)" in caplog.text
        assert "Internal Server Error" in caplog.text
        assert secret not in caplog.text
    finally:
        http_retry._CIRCUIT_BREAKER.clear()
        http_retry._CIRCUIT_BREAKER_FAILURES.clear()
        await runner.cleanup()
