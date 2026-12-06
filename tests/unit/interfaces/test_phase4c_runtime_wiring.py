from __future__ import annotations

import asyncio
import importlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
import warnings

import pytest
from fastapi import APIRouter

import monika.interfaces.runtime_wiring as rw
from monika.core.container import ServiceContainer


def test_assemble_unified_dashboard_app_idempotent_and_error_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    def _is_gateway_or_catch_all(route: object) -> bool:
        return getattr(route, "original_router", None) is rw.gateway_router or getattr(route, "path", None) in (
            "/v1/chat/completions",
            "/{full_path:path}",
        )

    # 1. Include a synthetic /{full_path:path} catch-all and strip gateway mounts to exercise reordering
    fake_catch_all = SimpleNamespace(path="/{full_path:path}")
    orig_routes = list(rw.dashboard_app.router.routes)
    orig_schema = rw.dashboard_app.openapi_schema
    try:
        rw.dashboard_app.router.routes[:] = [r for r in orig_routes if not _is_gateway_or_catch_all(r)] + [
            fake_catch_all
        ]
        app = rw.assemble_unified_dashboard_app()
        assert getattr(app.router.routes[-1], "path", None) == "/{full_path:path}"
        route_count = len(app.router.routes)
        assert any(getattr(r, "original_router", None) is rw.gateway_router for r in app.router.routes)

        # 2. Second real call must be genuinely idempotent without duplicate gateway routes or OpenAPI warnings
        app2 = rw.assemble_unified_dashboard_app()
        assert app2 is app
        assert len(app2.router.routes) == route_count
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", UserWarning)
            _ = app2.openapi()
        dup_warnings = [w for w in caught if "Duplicate Operation ID" in str(w.message)]
        assert dup_warnings == []

        # 3. Also cover `if catch_all:` False branch when no catch-all route exists
        rw.dashboard_app.router.routes[:] = [
            r for r in rw.dashboard_app.router.routes if not _is_gateway_or_catch_all(r)
        ]
        rw.assemble_unified_dashboard_app()

        # 4. WebhookSignalService failure branch (lines 37-38)
        with patch.object(rw, "WebhookSignalService", side_effect=RuntimeError("boom")):
            rw.assemble_unified_dashboard_app()
    finally:
        rw.dashboard_app.router.routes[:] = orig_routes
        rw.dashboard_app.openapi_schema = orig_schema


@pytest.mark.asyncio
async def test_build_interface_overrides_telegram_factory_and_dashboard_runner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "")
    monkeypatch.setenv("DASHBOARD_HOST", "127.0.0.1")
    monkeypatch.setenv("DASHBOARD_PORT", "8765")

    overrides = rw.build_interface_overrides(is_dry_run=True)
    assert overrides["dry_run"] is True

    fake_tg = MagicMock()
    with patch.object(rw, "TelegramBot", return_value=fake_tg) as mock_tg_cls:
        bot = overrides["telegram_bot_factory"](settings={"a": 1}, execution_service="exec", cycle_scheduler="sched")
        assert bot is fake_tg
        mock_tg_cls.assert_called_once_with(settings={"a": 1}, execution_service="exec", cycle_scheduler="sched")

    runner = overrides["dashboard_runner"]

    # Case A: agent.container is NOT a ServiceContainer -> fallback to global container; shutdown already set
    ev_done = asyncio.Event()
    ev_done.set()
    agent_no_container = SimpleNamespace(
        container=None,
        execution_service=SimpleNamespace(risk_gate="rg"),
        risk_parameter_reloader="reloader",
        cycle_scheduler="cs",
        mt5_client="mt5",
        settings={},
        position_guardian="pg",
        shutdown_event=ev_done,
    )
    with (
        patch.object(rw, "assemble_unified_dashboard_app"),
        patch.object(rw.OnboardingService, "run_dashboard_startup_recovery", new_callable=AsyncMock),
        patch.object(rw, "set_dashboard_dependencies") as mock_set_deps,
    ):
        await runner(agent_no_container)
        assert mock_set_deps.called

    # Case B: agent.container IS a ServiceContainer; loop exercises:
    # 1) normal return without shutdown -> sleep(2)
    # 2) Exception without shutdown -> sleep(5)
    # 3) normal return with shutdown set -> break
    # 4) Exception with shutdown set -> break
    sc = ServiceContainer()

    async def _run_sequence(scenario: str) -> None:
        ev = asyncio.Event()
        agent = SimpleNamespace(
            container=sc,
            execution_service=SimpleNamespace(risk_gate="rg"),
            risk_parameter_reloader="reloader",
            cycle_scheduler="cs",
            mt5_client="mt5",
            settings={},
            position_guardian="pg",
            shutdown_event=ev,
        )
        calls = 0

        async def _fake_run_dashboard(**_kwargs):
            nonlocal calls
            calls += 1
            if scenario == "normal_then_stop":
                if calls == 1:
                    return None
                ev.set()
                return None
            if scenario == "error_then_stop":
                if calls == 1:
                    raise RuntimeError("bind error")
                ev.set()
                raise SystemExit(1)

        sleep_calls: list[float] = []

        async def _fake_sleep(delay: float) -> None:
            sleep_calls.append(delay)

        with (
            patch.object(rw, "assemble_unified_dashboard_app"),
            patch.object(rw.OnboardingService, "run_dashboard_startup_recovery", new_callable=AsyncMock),
            patch.object(rw, "set_dashboard_dependencies"),
            patch.object(rw, "run_dashboard_async", side_effect=_fake_run_dashboard),
            patch.object(rw.asyncio, "sleep", side_effect=_fake_sleep),
        ):
            await runner(agent)
        if scenario == "normal_then_stop":
            assert sleep_calls == [2]
        else:
            assert sleep_calls == [5]

    await _run_sequence("normal_then_stop")
    await _run_sequence("error_then_stop")


def test_runtime_wiring_registration_exception_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.application.bootstrap as bootstrap_mod

    monkeypatch.setattr(
        bootstrap_mod,
        "register_interface_overrides_builder",
        MagicMock(side_effect=RuntimeError("reg failed")),
    )
    reloaded = importlib.reload(rw)
    assert reloaded is rw
    # Restore normal registration
    monkeypatch.undo()
    importlib.reload(rw)
