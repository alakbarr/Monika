"""Hermetic unit tests for SQLiteMissionStoreRepo and HistoricalDataProvisioner."""

from __future__ import annotations

from collections.abc import AsyncIterator, Collection
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

import pytest

from monika.application.backtest.historical_data_provisioner import (
    MIN_BARS_BY_TF,
    HistoricalDataProvisioner,
    _to_utc_datetime,
)
from monika.domain.ports import backtest_port
from monika.domain.ports.mission_store_port import (
    ExperimentTrialRecord,
    MissionAcceptanceCriteria,
    MissionApprovalRecord,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
    MissionStorePort,
    MissionWaveRecord,
    compute_goal_hash,
)
from monika.infrastructure.database.repositories.mission_store_repo import SQLiteMissionStoreRepo


def _make_mission(
    mission_id: str = "m-1",
    *,
    goal: str = "Discover gold breakout",
    status: MissionStatus = MissionStatus.QUEUED,
    max_holdout_audits: int = 2,
) -> MissionRecord:
    return MissionRecord(
        mission_id=mission_id,
        goal=goal,
        goal_hash=compute_goal_hash(goal, MissionArchetype.STRATEGY_DISCOVERY),
        archetype=MissionArchetype.STRATEGY_DISCOVERY,
        status=status,
        origin_channel="telegram",
        origin_chat_id="chat-1",
        criteria=MissionAcceptanceCriteria(target_symbols=("XAUUSD",), target_timeframes=("D1",)),
        budget=MissionBudgetPolicy(max_holdout_audits=max_holdout_audits),
    )


def _make_trial(
    mission_id: str,
    param_hash: str,
    *,
    stage: str = "explore",
    score: float = 1.5,
    is_pf: float = 1.4,
    val_pf: float = 1.5,
    oos_pf: float | None = None,
    max_drawdown_pct: float = 5.0,
    passed_gate: bool = False,
) -> ExperimentTrialRecord:
    return ExperimentTrialRecord(
        mission_id=mission_id,
        wave_number=1,
        param_hash=param_hash,
        stage=stage,
        strategy_ids=["s1"],
        symbols=["XAUUSD"],
        timeframe="D1",
        score=score,
        is_pf=is_pf,
        val_pf=val_pf,
        oos_pf=oos_pf,
        max_drawdown_pct=max_drawdown_pct,
        passed_gate=passed_gate,
    )


@pytest.mark.asyncio
async def test_mission_store_default_path_and_wal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    repo = SQLiteMissionStoreRepo()
    assert isinstance(repo, MissionStorePort)
    expected_db = tmp_path / "monika.db"
    assert expected_db.exists()

    conn = sqlite3.connect(str(expected_db))
    try:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    finally:
        conn.close()
    assert str(mode).lower() == "wal"


@pytest.mark.asyncio
async def test_mission_crud_queries_and_updates(tmp_path: Path) -> None:
    db_path = tmp_path / "missions.db"
    repo = SQLiteMissionStoreRepo(db_path=db_path)

    m1 = _make_mission("m-1", goal="Goal A", status=MissionStatus.QUEUED)
    m2 = _make_mission("m-2", goal="Goal B", status=MissionStatus.RUNNING)
    m3 = _make_mission("m-3", goal="Goal C", status=MissionStatus.COMPLETED)
    await repo.create_mission(m1)
    await repo.create_mission(m2)
    await repo.create_mission(m3)

    assert await repo.get_mission("missing") is None
    loaded = await repo.get_mission("m-1")
    assert loaded is not None and loaded.goal == "Goal A"

    active = await repo.find_active_by_goal_hash(m2.goal_hash)
    assert active is not None and active.mission_id == "m-2"
    assert await repo.find_active_by_goal_hash(m3.goal_hash) is None

    assert len(await repo.list_missions()) == 3
    assert await repo.list_missions(statuses=[]) == []
    running_only = await repo.list_missions(statuses=[MissionStatus.RUNNING])
    assert [m.mission_id for m in running_only] == ["m-2"]

    recoverable = await repo.list_recoverable_missions()
    assert {m.mission_id for m in recoverable} == {"m-1", "m-2"}

    assert await repo.update_mission_state("missing", current_wave=1) is None
    noop_update = await repo.update_mission_state("m-1")
    assert noop_update is not None and noop_update.current_wave == 0

    updated = await repo.update_mission_state(
        "m-1",
        status=MissionStatus.AWAITING_OPERATOR_DECISION,
        current_wave=3,
        no_improvement_waves=4,
        best_score=2.25,
        paid_cost_usd_delta=1.5,
        free_tier_tokens_delta=1200,
        winning_profile_id="prof-1",
        deliverable_paths=["report.md"],
        summary_text="wave 3 summary",
        last_error="none",
    )
    assert updated is not None
    assert updated.status == MissionStatus.AWAITING_OPERATOR_DECISION
    assert updated.current_wave == 3
    assert updated.no_improvement_waves == 4
    assert updated.best_score == 2.25
    assert updated.paid_cost_usd == 1.5
    assert updated.free_tier_tokens == 1200
    assert updated.winning_profile_id == "prof-1"
    assert updated.deliverable_paths == ["report.md"]
    assert updated.summary_text == "wave 3 summary"
    assert updated.last_error == "none"

    assert await repo.extend_mission_budget("missing") is None
    extended = await repo.extend_mission_budget(
        "m-1",
        extra_waves=200,
        extra_hours=100.0,
        extra_paid_cost_usd=200.0,
        extra_holdout_audits=50,
    )
    assert extended is not None
    assert extended.status == MissionStatus.QUEUED
    assert extended.no_improvement_waves == 0
    assert extended.budget.max_waves == 100
    assert extended.budget.max_wall_clock_hours == 48.0
    assert extended.budget.max_paid_cost_usd == 100.0
    assert extended.budget.max_holdout_audits == 15

    await repo.update_mission_state("m-2", status=MissionStatus.PAUSED)
    paused_ext = await repo.extend_mission_budget("m-2", extra_waves=1)
    assert paused_ext is not None and paused_ext.status == MissionStatus.PAUSED


@pytest.mark.asyncio
async def test_waves_experiments_pareto_and_holdout_cap(tmp_path: Path) -> None:
    repo = SQLiteMissionStoreRepo(db_path=tmp_path / "missions.db")
    await repo.create_mission(_make_mission("m-1", max_holdout_audits=2))

    await repo.record_wave(
        MissionWaveRecord(
            mission_id="m-1",
            wave_number=1,
            status="COMPLETED",
            summary="Wave 1 done",
            best_score_after=1.8,
            trials_added=2,
        )
    )
    waves = await repo.list_waves("m-1")
    assert len(waves) == 1 and waves[0].summary == "Wave 1 done"

    inserted1, count1 = await repo.record_experiment(_make_trial("m-1", "h1", score=1.2, val_pf=1.3))
    assert (inserted1, count1) == (True, 1)

    dup_inserted, dup_count = await repo.record_experiment(_make_trial("m-1", "h1", score=9.9))
    assert (dup_inserted, dup_count) == (False, 1)

    # Foreign key violation on non-existent mission also returns (False, 0) safely
    fk_inserted, fk_count = await repo.record_experiment(_make_trial("missing-mission", "h-fk"))
    assert (fk_inserted, fk_count) == (False, 0)

    holdout_ins, holdout_cnt = await repo.record_experiment(
        _make_trial("m-1", "h2", stage="sealed_holdout", score=2.1, oos_pf=2.3, passed_gate=True)
    )
    assert (holdout_ins, holdout_cnt) == (True, 1)

    await repo.record_experiment(_make_trial("m-1", "h3", score=1.9, val_pf=1.8, max_drawdown_pct=3.0))

    assert len(await repo.list_experiments("m-1")) == 3
    assert len(await repo.list_experiments("m-1", stage="explore")) == 2

    pareto = await repo.list_pareto_frontier("m-1", limit=2)
    assert [t.param_hash for t in pareto] == ["h2", "h3"]

    assert await repo.increment_holdout_audits("missing") == (False, 0, 0)
    assert await repo.increment_holdout_audits("m-1") == (True, 1, 2)
    assert await repo.increment_holdout_audits("m-1") == (True, 2, 2)
    assert await repo.increment_holdout_audits("m-1") == (False, 2, 2)


@pytest.mark.asyncio
async def test_steering_events_and_approvals_persist_across_instances(tmp_path: Path) -> None:
    db_path = tmp_path / "missions.db"
    repo1 = SQLiteMissionStoreRepo(db_path=db_path)
    await repo1.create_mission(_make_mission("m-1"))

    assert await repo1.pop_pending_steering_events("m-1") == []
    ev1 = await repo1.add_steering_event("m-1", "Focus on H1", actor="owner")
    ev2 = await repo1.add_steering_event("m-1", "Tighten DD", actor="owner")
    assert ev2 > ev1

    popped = await repo1.pop_pending_steering_events("m-1")
    assert [e.instruction for e in popped] == ["Focus on H1", "Tighten DD"]
    assert all(e.consumed for e in popped)
    assert await repo1.pop_pending_steering_events("m-1") == []

    approval = MissionApprovalRecord(
        approval_id="app-1",
        mission_id="m-1",
        action_type="activate_strategy_profile",
        profile_id="prof-1",
        target_mode="PAPER",
        status="PENDING",
        payload={"pf": 2.1},
        hmac_signature="sig-1",
    )
    await repo1.create_approval(approval)

    repo2 = SQLiteMissionStoreRepo(db_path=db_path)
    assert await repo2.get_approval("missing") is None
    loaded = await repo2.get_approval("app-1")
    assert loaded is not None and loaded.payload == {"pf": 2.1}
    assert len(await repo2.list_pending_approvals()) == 1
    assert len(await repo2.list_pending_approvals("m-1")) == 1

    assert await repo2.resolve_approval("missing", status="APPROVED", resolved_by="op") is None
    resolved = await repo2.resolve_approval(
        "app-1",
        status="APPROVED",
        resolved_by="owner",
        resolution_note="Looks good",
    )
    assert resolved is not None and resolved.status == "APPROVED"
    assert resolved.resolved_by == "owner"
    assert await repo2.list_pending_approvals("m-1") == []


class _FakeBacktestPort:
    def __init__(self, bars_by_key: dict[str, list[dict[str, object]]]) -> None:
        self.bars_by_key = bars_by_key

    async def get_ohlcv_bars(
        self,
        symbols: Collection[str],
        timeframe: str,
        *,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        as_of: datetime | None = None,
        limit: int | None = None,
        ascending: bool = True,
        use_canonical_ts: bool = False,
    ) -> list[dict[str, object]]:
        for sym in symbols:
            key = f"{sym}:{timeframe}"
            if key in self.bars_by_key:
                return list(self.bars_by_key[key])
        return []


def _generate_bars(count: int, span_weeks: int) -> list[dict[str, object]]:
    end = datetime.now(timezone.utc)
    start = end - timedelta(weeks=span_weeks)
    if count <= 1:
        return [{"timestamp": end}]
    step = (end - start) / (count - 1)
    return [{"timestamp": start + step * idx} for idx in range(count)]


@pytest.mark.asyncio
async def test_to_utc_datetime_variants() -> None:
    naive = datetime(2025, 1, 1, 12, 0)
    aware = datetime(2025, 1, 1, 12, 0, tzinfo=timezone.utc)
    assert _to_utc_datetime(naive) == aware
    assert _to_utc_datetime(aware) == aware
    assert _to_utc_datetime("2025-01-01T12:00:00") == aware
    assert _to_utc_datetime("2025-01-01T12:00:00+00:00") == aware
    assert _to_utc_datetime("not-a-date") is None
    assert _to_utc_datetime(12345) is None


@pytest.mark.asyncio
async def test_provisioner_port_unavailable_and_session_getters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(backtest_port, "_BACKTEST_DATA_PORT_FACTORY", None)
    prov = HistoricalDataProvisioner()
    report = await prov.inspect_coverage(["XAUUSD"], ["D1"])
    assert not report.all_sufficient
    assert report.missing_targets == [("XAUUSD", "D1")]
    assert "BacktestDataPort unavailable" in report.warnings[0]

    # Async context manager session_getter + sync callable session_getter
    fake_port = _FakeBacktestPort({"XAUUSD:D1": _generate_bars(MIN_BARS_BY_TF["D1"], 52)})
    monkeypatch.setattr(backtest_port, "_BACKTEST_DATA_PORT_FACTORY", lambda _s: fake_port)

    @asynccontextmanager
    async def _ctx() -> AsyncIterator[object]:
        yield object()

    prov_ctx = HistoricalDataProvisioner(session_getter=_ctx)
    rep_ctx = await prov_ctx.inspect_coverage(["XAUUSD"], ["D1"])
    assert rep_ctx.all_sufficient
    assert rep_ctx.items[0].data_source == "local_db"

    prov_sync = HistoricalDataProvisioner(session_getter=lambda: object())
    rep_sync = await prov_sync.ensure_backtest_history(["XAUUSD"], ["D1"])
    assert rep_sync.all_sufficient


@pytest.mark.asyncio
async def test_provisioner_backfill_and_fallback_flows(monkeypatch: pytest.MonkeyPatch) -> None:
    store: dict[str, list[dict[str, object]]] = {}
    fake_port = _FakeBacktestPort(store)
    monkeypatch.setattr(backtest_port, "_BACKTEST_DATA_PORT_FACTORY", lambda _s: fake_port)

    # 1. No backfill or fallback configured -> fail-closed with warning
    prov_none = HistoricalDataProvisioner()
    rep_none = await prov_none.ensure_backtest_history(["XAUUSD"], ["D1"])
    assert not rep_none.all_sufficient
    assert any("No backfill or fallback" in w for w in rep_none.warnings)

    # 2. Primary backfill succeeds and populates sufficient bars
    async def _backfill_ok(
        _session: object, symbols: list[str], timeframes: list[str], _count: int
    ) -> dict[str, object]:
        for sym in symbols:
            for tf in timeframes:
                store[f"{sym}:{tf}"] = _generate_bars(MIN_BARS_BY_TF[tf], 52)
        return {"ok": True}

    prov_bf = HistoricalDataProvisioner(backfill_fn=_backfill_ok)
    rep_bf = await prov_bf.ensure_backtest_history(["XAUUSD"], ["D1"])
    assert rep_bf.all_sufficient
    assert rep_bf.items[0].data_source == "local_db"

    # 3. Primary backfill fails -> fallback succeeds -> data_source="fallback_provider"
    store.clear()

    async def _backfill_fail(
        _session: object, _symbols: list[str], _timeframes: list[str], _count: int
    ) -> dict[str, object]:
        raise RuntimeError("MT5 offline")

    async def _fallback_ok(symbols: list[str], timeframes: list[str], _count: int) -> dict[str, object]:
        for sym in symbols:
            for tf in timeframes:
                store[f"{sym}:{tf}"] = _generate_bars(MIN_BARS_BY_TF[tf], 52)
        return {"ok": True}

    prov_fb = HistoricalDataProvisioner(backfill_fn=_backfill_fail, fallback_fetch_fn=_fallback_ok)
    rep_fb = await prov_fb.ensure_backtest_history(["XAUUSD"], ["D1"])
    assert rep_fb.all_sufficient
    assert rep_fb.items[0].data_source == "fallback_provider"
    assert any("Primary backfill failed" in w for w in rep_fb.warnings)

    # 4. Primary backfill fails without fallback
    store.clear()
    prov_bf_only_fail = HistoricalDataProvisioner(backfill_fn=_backfill_fail)
    rep_bf_fail = await prov_bf_only_fail.ensure_backtest_history(["XAUUSD"], ["D1"])
    assert not rep_bf_fail.all_sufficient

    # 5. Direct fallback fails -> fail-closed with warning
    async def _fallback_fail(_symbols: list[str], _timeframes: list[str], _count: int) -> dict[str, object]:
        raise OSError("network down")

    prov_fb_fail = HistoricalDataProvisioner(fallback_fetch_fn=_fallback_fail)
    rep_fb_fail = await prov_fb_fail.ensure_backtest_history(["XAUUSD"], ["D1"])
    assert not rep_fb_fail.all_sufficient
    assert any("Fallback data fetch failed" in w for w in rep_fb_fail.warnings)

    # 6. Direct fallback succeeds without primary backfill
    prov_fb_direct = HistoricalDataProvisioner(fallback_fetch_fn=_fallback_ok)
    rep_fb_direct = await prov_fb_direct.ensure_backtest_history(["XAUUSD"], ["D1"])
    assert rep_fb_direct.all_sufficient
    assert rep_fb_direct.items[0].data_source == "fallback_provider"
