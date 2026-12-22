"""Wave 16E tests closing exact residual gaps in performance_metrics, cron_outbox, digest_slice_scheduler, position_state_cache, and core/models/store."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from monika.application.backtest import performance_metrics as pm_mod
from monika.application.scheduler import cron_outbox as co_mod
from monika.application.scheduler import digest_slice_scheduler as dss_mod
from monika.application.scheduler import position_state_cache as psc_mod
from monika.core.models import store as store_mod
from monika.core.native import rust_bridge as rb_mod


def test_performance_metrics_python_fallback_when_rust_returns_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers performance_metrics.py: 87-89 (rust_perf is None for n >= 32)
    monkeypatch.setattr(rb_mod, "sim_performance_summary_f64", lambda _arr: None)
    vals = [0.01 if i % 2 == 0 else -0.005 for i in range(40)]
    res = pm_mod.compute_trade_statistics(vals, window_days=365)
    assert res["annualized_sharpe"] is not None


def test_cron_outbox_async_dispatch_thread_and_sync_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers cron_outbox.py: 85-88 (async_dispatch with executor=None spawns thread, sync dispatch calls directly)
    dispatched: list[str] = []
    fake_dto = SimpleNamespace(
        job_id="j1",
        name="n",
        schedule_expr="* * * * *",
        job_type="shell",
        payload_json="{}",
        enabled=True,
        next_run_ts=1.0,
        last_run_ts=None,
        last_status="ok",
        last_error=None,
        consecutive_failures=0,
        max_retries=1,
        delivery_channel="telegram",
        monitor_script=None,
        timezone="UTC",
        created_at=1.0,
        updated_at=1.0,
        model_id=None,
    )
    monkeypatch.setattr(co_mod, "dto_to_cron_job", lambda d: SimpleNamespace(job_id=d.job_id))

    class _FakeThread:
        def __init__(self, target: object, args: tuple[object, ...], daemon: bool) -> None:
            self._t = target
            self._a = args

        def start(self) -> None:
            self._t(*self._a)

    monkeypatch.setattr(co_mod.threading, "Thread", _FakeThread)
    import threading

    engine = SimpleNamespace(
        db_path=":memory:",
        misfire_grace_seconds=60.0,
        _dispatch_executor=None,
        _dispatch_job=lambda j: dispatched.append(j.job_id),
        _lock=threading.Lock(),
        _allow_shell_execution=False,
        _get_store=lambda: SimpleNamespace(claim_due_jobs=lambda **_k: ([fake_dto], [])),
        parse_schedule_expression=lambda *_a, **_k: (2.0, "UTC"),
    )
    outbox = co_mod.CronOutboxManager(engine)
    outbox.evaluate_due_jobs(async_dispatch=True)
    outbox.evaluate_due_jobs(async_dispatch=False)
    assert dispatched == ["j1", "j1"]


@pytest.mark.asyncio
async def test_digest_slice_scheduler_wait_cancelled_returns_early(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Covers digest_slice_scheduler.py: 78-81 (unset _initial_scrape_complete + wait returns False)
    from monika.application.orchestrator import startup_choreography as sc_mod

    monkeypatch.setattr(sc_mod, "wait_cancellable_event", AsyncMock(return_value=False))
    sched = dss_mod.DigestSliceScheduler.__new__(dss_mod.DigestSliceScheduler)
    sched.interval_minutes = 60
    sched._running = False
    sched._stop_event = asyncio.Event()
    sched._initial_scrape_complete = asyncio.Event()
    await sched.start()
    assert sched._running is True


def test_position_state_cache_generation_mismatch_with_all_none_fields() -> None:
    # Covers position_state_cache.py: 116->118, 118->120, 120->122, 122->124
    cache = psc_mod.ActivePositionStateCache()
    ok = cache.update_snapshot(
        open_symbols=None,
        orphan_symbols=None,
        kill_switch_active=None,
        disk_kill_active=None,
        expected_generation=999,
    )
    assert ok is False


def test_model_catalog_store_stat_oserror_and_cache_eviction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    # Covers core/models/store.py: 112-113 (stat OSError -> cache_key=None), 115->121, 129->134
    cat = tmp_path / "models.yaml"
    cat.write_text("schema_version: 1\nproviders: {}\nmodels: {}\n", encoding="utf-8")
    orig_stat = Path.stat

    def _bad_stat(self: Path, *a: object, **kw: object) -> object:
        if self == cat:
            raise OSError("stat fail")
        return orig_stat(self, *a, **kw)

    monkeypatch.setattr(Path, "stat", _bad_stat)
    doc = store_mod.parse_catalog_document_cached(cat)
    assert doc.models == {}
    monkeypatch.setattr(Path, "stat", orig_stat)

    # Fill cache >= 8 entries to hit eviction (129->134)
    for i in range(9):
        p = tmp_path / f"m_{i}.yaml"
        p.write_text("schema_version: 1\nproviders: {}\nmodels: {}\n", encoding="utf-8")
        store_mod.parse_catalog_document_cached(p)
    assert len(store_mod._PARSED_DOC_CACHE) <= 8
