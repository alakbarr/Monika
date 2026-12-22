"""Wave 17G tests closing residual tot=2 gaps in shutdown marker, entrypoints, kill helpers, fortress pipeline, submission gateway, and brief hub."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.execution.service import _emergency_kill_helpers as ekh_mod
from monika.application.execution.service import fortress_pipeline as fp_mod
from monika.application.execution.service import submission_gateway as sg_mod
from monika.application.orchestrator import _shutdown_marker as sm_mod
from monika.application.orchestrator import entrypoints as ep_mod
from monika.application.services import brief_data_hub_service as bdh_mod


def test_shutdown_marker_consume_handles_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers _shutdown_marker.py: 26-27 (except Exception during clean_shutdown.flag check)
    monkeypatch.setattr(sm_mod, "get_data_dir", lambda: (_ for _ in ()).throw(OSError("disk error")))
    assert sm_mod.consume_clean_shutdown_flag() is None


def test_entrypoints_release_pid_lock_guard_handles_exit_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers entrypoints.py: 83-84 (except Exception during guard.__exit__)
    class _BadGuard:
        def __exit__(self, *_a: object) -> None:
            raise OSError("unlock boom")

    monkeypatch.setattr(ep_mod, "_PID_LOCK_GUARD", _BadGuard())
    ep_mod._release_pid_lock_guard()
    assert ep_mod._PID_LOCK_GUARD is None


@pytest.mark.asyncio
async def test_emergency_kill_helpers_claim_closed_without_fn() -> None:
    # Covers _emergency_kill_helpers.py: 378 (not callable(claim_fn) -> return True)
    ok = await ekh_mod.claim_position_closed_safe(
        sync_store=SimpleNamespace(),
        db_pos=SimpleNamespace(id=1),
        is_partial=False,
        was_open=True,
        session=SimpleNamespace(),
    )
    assert ok is True


def test_fortress_pipeline_ambiguous_status_prefix() -> None:
    # Covers fortress_pipeline.py: 93 (status_str.startswith("AMBIGUOUS"))
    assert fp_mod.FortressAdmissionPipeline.is_ambiguous_result({"status": "AMBIGUOUS_TIMEOUT"}) is True


@pytest.mark.asyncio
async def test_submission_gateway_mark_ambiguous_no_methods_and_sync_refresh(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers submission_gateway.py: 168->exit (neither mark_ambiguous nor mark_failed), 267->272 (non-awaitable refresh)
    bare_guard = SimpleNamespace()
    await sg_mod.OrderSubmissionGateway.mark_idempotency_ambiguous(bare_guard, "k1", "timeout")

    refreshed: list[bool] = []
    fake_store = SimpleNamespace(refresh_tx_for_write=lambda **_k: refreshed.append(True))
    monkeypatch.setattr(
        sg_mod,
        "resolve_port",
        lambda name, _tp: fake_store if name == "execution_order_store" else None,
    )
    async with sg_mod.OrderSubmissionGateway.acquire_symbol_locks(
        session=SimpleNamespace(), symbols=[], include_portfolio_lock=False
    ) as acquired:
        assert acquired is True
    assert refreshed == [True]


@pytest.mark.asyncio
async def test_brief_data_hub_service_twitter_feed_returns_health(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Covers brief_data_hub_service.py: 388-389 (twitter feed return dict with session_health)
    fake_store = SimpleNamespace(list_twitter_feed=AsyncMock(return_value=([{"id": 1}], 1, ["@fx"])))
    monkeypatch.setattr(
        bdh_mod,
        "resolve_port",
        lambda name, _tp: fake_store if name == "brief_data_hub_store" else None,
    )
    res = await bdh_mod.BriefDataHubService.get_twitter_feed(session_dir=tmp_path)
    assert res["total"] == 1 and "session_health" in res
