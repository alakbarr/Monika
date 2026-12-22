"""Wave 15G tests closing exact residual gaps in playbook_curator.py."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest

from monika.application.scheduler import playbook_curator as pc_mod
from monika.application.orchestrator import startup_choreography as sc_mod


@pytest.mark.asyncio
async def test_playbook_curator_warmup_stabilization_and_interval_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers playbook_curator.py: 315-316 (warmup returns False), 319 (stab_delay returns False),
    # 329 (asyncio.TimeoutError on interval wait)
    curator = pc_mod.PlaybookCurator.__new__(pc_mod.PlaybookCurator)
    curator._running = False
    curator._stop_event = asyncio.Event()
    curator._warmup_complete = asyncio.Event()
    curator.startup_stabilization_seconds = 10.0
    curator.run_once = AsyncMock()

    # Case 1: warmup cancelled / stop requested -> early return (315-316)
    monkeypatch.setattr(sc_mod, "wait_cancellable_event", AsyncMock(return_value=False))
    await curator.start(interval_hours=1)
    assert curator.run_once.await_count == 0 and curator._running is False

    # Case 2: warmup succeeds, stabilization sleep returns False -> early return (319)
    monkeypatch.setattr(sc_mod, "wait_cancellable_event", AsyncMock(return_value=True))
    monkeypatch.setattr(sc_mod, "wait_cancellable_sleep", AsyncMock(return_value=False))
    await curator.start(interval_hours=1)
    assert curator.run_once.await_count == 0 and curator._running is False

    # Case 3: stabilization succeeds, first wait_for raises TimeoutError (329), second run sets stop_event
    monkeypatch.setattr(sc_mod, "wait_cancellable_sleep", AsyncMock(return_value=True))
    calls = {"n": 0}

    async def _run_once() -> None:
        calls["n"] += 1
        if calls["n"] >= 2:
            curator._stop_event.set()

    curator.run_once = AsyncMock(side_effect=_run_once)
    real_wait_for = asyncio.wait_for

    async def _fast_wait(coro: object, timeout: float | None = None) -> object:
        return await real_wait_for(coro, timeout=0.01 if timeout and timeout > 1 else timeout)

    monkeypatch.setattr(pc_mod.asyncio, "wait_for", _fast_wait)
    await curator.start(interval_hours=1)
    assert calls["n"] == 2 and curator._running is False
