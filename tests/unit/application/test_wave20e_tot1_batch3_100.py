"""Wave 20E tests closing remaining tot=1 branch gaps across schedulers, timesfm repo, agent runtime, and chat."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pandas as pd
import pytest

from monika.application.scheduler import _trigger_actions as ta_mod
from monika.application.scheduler import digest_slice_scheduler as dss_mod
from monika.application.scheduler import macro_brief_scheduler as mbs_mod
from monika.core.container import ServiceContainer
from monika.domain.ports.scheduler_research_store_port import SchedulerResearchStorePort
from monika.infrastructure.ml.timesfm import repository as tfm_repo_mod


@pytest.mark.asyncio
async def test_digest_slice_scheduler_waits_and_runs_initial_slice(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers digest_slice_scheduler.py: 80->84 (wait_cancellable_event returns True -> proceeds to initial slice)
    from monika.application.orchestrator import startup_choreography as sc_mod

    monkeypatch.setattr(sc_mod, "wait_cancellable_event", AsyncMock(return_value=True))

    @asynccontextmanager
    async def _fake_tx(*, read_only: bool = False):
        yield SimpleNamespace()

    fake_store = MagicMock(spec=SchedulerResearchStorePort)
    fake_store.has_recent_digest_slice = AsyncMock(return_value=True)
    monkeypatch.setattr(dss_mod, "get_session", _fake_tx)
    c = ServiceContainer.get_instance()
    had, prev = (
        c.has("scheduler_research_store"),
        c.get("scheduler_research_store") if c.has("scheduler_research_store") else None,
    )
    c.register_instance("scheduler_research_store", fake_store)

    sched = dss_mod.DigestSliceScheduler(settings={})
    sched._initial_scrape_complete = asyncio.Event()
    sched._stop_event = asyncio.Event()
    sched._stop_event.set()
    try:
        await sched.start()
    finally:
        if had and prev is not None:
            c.register_instance("scheduler_research_store", prev)
    fake_store.has_recent_digest_slice.assert_awaited_once()


@pytest.mark.asyncio
async def test_macro_brief_scheduler_skips_already_set_barrier_events(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers macro_brief_scheduler.py: 183->180 (wait_cancellable_event returns True -> loops to next barrier attr)
    from monika.application.orchestrator import startup_choreography as sc_mod

    monkeypatch.setattr(sc_mod, "wait_cancellable_event", AsyncMock(return_value=True))
    sched = mbs_mod.MacroBriefScheduler(settings={})
    sched._running = True
    sched._stop_event = asyncio.Event()
    sched._startup_delay_seconds = 0.0
    ev1 = asyncio.Event()
    ev2 = asyncio.Event()
    ev2.set()
    sched._initial_scrape_complete = ev1
    sched._initial_macro_complete = ev2
    sched.is_active_mode = lambda: True
    sched._has_fresh_brief = AsyncMock(return_value=True)
    sched.run_once = AsyncMock()
    orig_wait_for = asyncio.wait_for

    async def _stop_on_second(coro, timeout=None):
        sched._running = False
        coro.close()
        return None

    mbs_mod.asyncio.wait_for = _stop_on_second
    try:
        await sched.start()
    finally:
        mbs_mod.asyncio.wait_for = orig_wait_for
    sched._has_fresh_brief.assert_awaited_once()


@pytest.mark.asyncio
async def test_trigger_actions_uncertain_without_per_asset() -> None:
    # Covers _trigger_actions.py: 173->176 (uncertain_ids branch when checker._per_asset is None)
    checker = SimpleNamespace(
        _uncertain_trigger_ids={99},
        _per_asset=None,
        _execution_service=None,
        _spawn_background_reanalysis=lambda _s: None,
    )
    trig = SimpleNamespace(id=99, trigger_type="price_above", condition_json='{"preplanned_order": {"x": 1}}')
    reanalyzed: list[str] = []
    await ta_mod.dispatch_fired_trigger_actions(checker, trig, "EURUSD", SimpleNamespace(), reanalyzed)
    assert reanalyzed == [] and 99 not in checker._uncertain_trigger_ids


@pytest.mark.asyncio
async def test_timesfm_repository_macro_covariate_with_na_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers timesfm/repository.py: 134->113 (aligned_m.isna().any() is True -> skips storing covariate)
    ts_list = [datetime(2026, 9, 1, 0, tzinfo=timezone.utc) + timedelta(hours=i) for i in range(32)]
    target_rows = [SimpleNamespace(timestamp=t, open=1.0, high=1.1, low=0.9, close=1.05, volume=10.0) for t in ts_list]

    class _Res:
        def __init__(self, rows):
            self._rows = rows

        def scalars(self):
            return SimpleNamespace(all=lambda: self._rows)

        def all(self):
            return self._rows

    exec_calls = iter([_Res(target_rows), _Res([])])
    sess = SimpleNamespace(execute=AsyncMock(side_effect=lambda *_a, **_k: next(exec_calls)))
    late_idx = pd.to_datetime([ts_list[-1]], utc=True)
    monkeypatch.setattr(
        tfm_repo_mod,
        "_fetch_macro_table_series",
        AsyncMock(return_value=pd.Series([100.0], index=late_idx)),
    )
    _df, covs = await tfm_repo_mod.fetch_multivariate_series(
        sess,
        symbol="EURUSD",
        timeframe="H1",
        limit=40,
        multivariate_covariates=["DXY"],
        as_of=ts_list[-1],
    )
    assert "DXY" not in covs


@pytest.mark.asyncio
async def test_paper_fill_evaluator_empty_bars_fallback() -> None:
    # Covers paper_fill_evaluator.py: 652->656 (fh_bars empty for H1 and H4)
    from monika.application.analytics import paper_fill_evaluator as pfe_mod

    ev = pfe_mod.PaperFillEvaluator.__new__(pfe_mod.PaperFillEvaluator)
    ev._bars_since_open = AsyncMock(return_value=[])
    trade = SimpleNamespace(
        opened_at=datetime(2026, 9, 1, tzinfo=timezone.utc),
        direction="buy",
        stop_loss=1.0,
        take_profit=2.0,
        entry_price=1.5,
        symbol="EURUSD",
    )
    res, _expired = await ev._apply_fixed_horizon_paper_exit(
        SimpleNamespace(),
        trade,
        {"max_hold_hours": 120.0},
        0.0001,
        AsyncMock(),
    )
    assert res is None
