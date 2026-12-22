"""Wave 14F tests closing exact residual gaps in macro_data_scheduler.py."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from monika.application.scheduler import macro_data_scheduler as mds_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.scheduler_cycle_store_port import SchedulerCycleStorePort
from monika.domain.ports.scheduler_ingestion_port import SchedulerIngestionPort


class _DummyTx:
    async def __aenter__(self) -> object:
        return SimpleNamespace(commit=AsyncMock(), rollback=AsyncMock())

    async def __aexit__(self, *_a: object) -> None:
        return None


def _swap(container: ServiceContainer, key: str, value: object) -> tuple[bool, object]:
    had = container.has(key)
    prev = container.get(key) if had else None
    container.register_instance(key, value)
    return had, prev


def _restore(container: ServiceContainer, key: str, had: bool, prev: object) -> None:
    if had and prev is not None:
        container.register_instance(key, prev)


@pytest.mark.asyncio
async def test_macro_data_scheduler_weekend_vix_and_macro_event(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers 164->193 (_weekend_vix_checked already True), 183 (latest_vix None -> stale),
    # 184->193 (fresh VIX -> skip catchup fetch), 526 (macro_evt.set())
    container = ServiceContainer.get_instance()
    fake_cycle = MagicMock(spec=SchedulerCycleStorePort)
    fake_ing = MagicMock(spec=SchedulerIngestionPort)
    vix_fetcher = SimpleNamespace(fetch=AsyncMock(return_value=10))
    other_fetcher = SimpleNamespace(fetch=AsyncMock(return_value=0))
    fake_ing.create_macro_fetcher = lambda name, *_a, **_k: vix_fetcher if name == "vix" else other_fetcher

    had_c, prev_c = _swap(container, "scheduler_cycle_store", fake_cycle)
    had_i, prev_i = _swap(container, "scheduler_ingestion_port", fake_ing)

    monkeypatch.setattr(mds_mod, "is_forex_market_closed", lambda _dt: True)
    monkeypatch.setattr(mds_mod, "get_session", lambda **_k: _DummyTx())

    try:
        sched = mds_mod.MacroDataScheduler(settings={})
        sched.fetch_timeout_secs = 5.0

        # 1) Missing VIX (183) -> fetches catch-up VIX
        fake_cycle.get_latest_vix = AsyncMock(return_value=None)
        sched._weekend_vix_checked = False
        res1 = await sched.refresh_macro_data()
        assert res1["vix"]["weekend_catchup"] is True

        # 2) Already checked on weekend (164->193)
        res2 = await sched.refresh_macro_data()
        assert res2["vix"].get("status") == "skipped_market_closed"

        # 3) Fresh VIX (184->193) -> skips catch-up fetch
        fake_cycle.get_latest_vix = AsyncMock(
            return_value=SimpleNamespace(date=datetime.now(timezone.utc) - timedelta(hours=2))
        )
        sched._weekend_vix_checked = False
        vix_fetcher.fetch.reset_mock()
        await sched.refresh_macro_data()
        assert vix_fetcher.fetch.await_count == 0

        # 4) start() sets _initial_macro_complete event (526)
        macro_evt = asyncio.Event()
        sched._initial_macro_complete = macro_evt
        sched._running = False
        sched.interval_seconds = 0.01
        monkeypatch.setattr(
            sched, "refresh_macro_data", AsyncMock(side_effect=lambda: setattr(sched, "_running", False))
        )
        await sched.start()
        assert macro_evt.is_set() is True
    finally:
        _restore(container, "scheduler_cycle_store", had_c, prev_c)
        _restore(container, "scheduler_ingestion_port", had_i, prev_i)
