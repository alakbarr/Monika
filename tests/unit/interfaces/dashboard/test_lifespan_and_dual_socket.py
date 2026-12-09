"""Tests for non-blocking Dashboard lifespan (G41), timeout-bounded warmup, /setup redirect, and Dual-Socket Uvicorn (G49)."""

from __future__ import annotations

import asyncio
import socket
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
import pytest

from monika.application.services.onboarding_service import OnboardingService
from monika.infrastructure.database.repositories.service_operator_store_repository import (
    SqlAlchemyServiceOperatorStoreRepository,
)
from monika.interfaces.dashboard import api as api_mod


@pytest.mark.asyncio
async def test_dashboard_lifespan_is_non_blocking_when_recovery_stalls(monkeypatch: pytest.MonkeyPatch) -> None:
    stall_event = asyncio.Event()
    cancelled_seen = False

    async def _stalled_recovery() -> None:
        nonlocal cancelled_seen
        try:
            await stall_event.wait()
        except asyncio.CancelledError:
            cancelled_seen = True
            raise

    monkeypatch.setattr(OnboardingService, "run_dashboard_startup_recovery", staticmethod(_stalled_recovery))
    fake_app = FastAPI()
    fake_app.state.container = None

    started = time.monotonic()
    async with api_mod._dashboard_lifespan(fake_app):
        elapsed = time.monotonic() - started
        assert elapsed < 0.5, f"Lifespan blocked startup for {elapsed:.2f}s"
        assert fake_app.state.startup_recovery_task is not None
    assert cancelled_seen is True

    # Background recovery error is logged cleanly without breaking lifespan
    monkeypatch.setattr(
        OnboardingService,
        "run_dashboard_startup_recovery",
        staticmethod(AsyncMock(side_effect=RuntimeError("pg offline"))),
    )
    async with api_mod._dashboard_lifespan(fake_app):
        await asyncio.sleep(0.02)
    assert fake_app.state.container is not None


@pytest.mark.asyncio
async def test_onboarding_service_warmup_timeouts_and_operator_alembic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    slow_gate = asyncio.Event()

    async def _hang() -> None:
        await slow_gate.wait()

    real_timeout = asyncio.timeout
    monkeypatch.setattr(asyncio, "timeout", lambda _secs: real_timeout(0.01))
    monkeypatch.setattr("monika.application.services.agent_memory_service.AgentMemoryService.warm_cache", _hang)
    monkeypatch.setattr(
        "monika.application.services.skill_workspace_service.SkillWorkspaceService.hydrate_consumer_cache", _hang
    )
    await OnboardingService.warm_startup_caches()

    # Repository programmatic alembic execution
    repo = SqlAlchemyServiceOperatorStoreRepository()
    sqlite_target = tmp_path / "repo_alembic.db"
    ok, msg = await repo.run_alembic_upgrade(target_url=f"sqlite:///{sqlite_target.as_posix()}")
    assert ok is True
    assert "migrated:" in msg


@pytest.mark.asyncio
async def test_dual_socket_uvicorn_validation_and_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    for bad_host in ("0.0.0.0", "::", "*", ""):
        with pytest.raises(ValueError, match="Forbidden wildcard"):
            api_mod._validate_bind_host(bad_host)

    # Probe two free loopback ports via ephemeral port 0
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    free_port = probe.getsockname()[1]
    probe.close()

    monkeypatch.setenv("DASHBOARD_EXTRA_BIND_HOSTS", "127.0.0.1, , 127.0.0.1")
    captured_sockets: list[list[socket.socket]] = []

    class _SocketCaptureServer:
        def __init__(self, config: object) -> None:
            self.config = config
            self.should_exit = False

        async def serve(self, sockets: list[socket.socket] | None = None) -> None:
            captured_sockets.append(list(sockets or []))

    with patch("uvicorn.Server", _SocketCaptureServer):
        await api_mod.run_dashboard_async(host="127.0.0.1", port=free_port)
    assert len(captured_sockets) == 1 and len(captured_sockets[0]) == 1

    # Verify close-error resilience when owned socket fails on close
    class _BadCloseSock(socket.socket):
        def close(self) -> None:
            try:
                super().close()
            finally:
                raise OSError("already closed")

    monkeypatch.setenv("DASHBOARD_EXTRA_BIND_HOSTS", "127.0.0.1")
    with patch("monika.interfaces.dashboard.api.socket.socket", _BadCloseSock):
        with patch("uvicorn.Server", _SocketCaptureServer):
            await api_mod.run_dashboard_async(host="127.0.0.1", port=free_port)
    assert len(captured_sockets) == 2

    # Explicit sockets passed by caller are forwarded and NOT closed by run_dashboard_async
    explicit_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    explicit_sock.bind(("127.0.0.1", 0))
    try:
        with patch("uvicorn.Server", _SocketCaptureServer):
            await api_mod.run_dashboard_async(host="127.0.0.1", port=free_port, sockets=[explicit_sock])
        assert captured_sockets[-1] == [explicit_sock]
        assert explicit_sock.fileno() != -1
    finally:
        explicit_sock.close()

    # Forbidden extra bind host fails closed and cleans up any sockets bound earlier
    monkeypatch.setenv("DASHBOARD_EXTRA_BIND_HOSTS", "0.0.0.0")
    with pytest.raises(ValueError, match="Forbidden wildcard"):
        api_mod._build_dual_bind_sockets("127.0.0.1", free_port)

    # Binding error on second invalid host cleans up first bound socket
    monkeypatch.setenv("DASHBOARD_EXTRA_BIND_HOSTS", "192.0.2.254")
    with pytest.raises(OSError):
        api_mod._build_dual_bind_sockets("127.0.0.1", free_port)


@pytest.mark.asyncio
async def test_runtime_wiring_nonblocking_recovery_error_and_cancel(monkeypatch: pytest.MonkeyPatch) -> None:
    from monika.core.container import ServiceContainer
    from monika.interfaces import runtime_wiring as rw

    overrides = rw.build_interface_overrides(is_dry_run=True)
    runner = overrides["dashboard_runner"]

    async def _run_case(*, fail_recovery: bool) -> None:
        ev = asyncio.Event()
        stall = asyncio.Event()
        cancelled = False

        async def _fake_rec() -> None:
            nonlocal cancelled
            if fail_recovery:
                raise RuntimeError("pg down")
            try:
                await stall.wait()
            except asyncio.CancelledError:
                cancelled = True
                raise

        async def _fake_dash(**_kw: object) -> None:
            await asyncio.sleep(0.01)
            ev.set()

        agent = SimpleNamespace(
            container=ServiceContainer(),
            execution_service=SimpleNamespace(risk_gate="rg"),
            risk_parameter_reloader=None,
            cycle_scheduler=None,
            mt5_client=None,
            settings={},
            shutdown_event=ev,
        )
        with (
            patch.object(rw, "assemble_unified_dashboard_app"),
            patch.object(rw.OnboardingService, "run_dashboard_startup_recovery", side_effect=_fake_rec),
            patch.object(rw, "set_dashboard_dependencies"),
            patch.object(rw, "run_dashboard_async", side_effect=_fake_dash),
        ):
            await runner(agent)
        if not fail_recovery:
            assert cancelled is True

    await _run_case(fail_recovery=True)
    await _run_case(fail_recovery=False)
