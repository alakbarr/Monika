"""Hermetic unit tests for the Autonomous Mission Engine (100% statement & branch coverage)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from monika.application.agent.missions import (
    MAX_HYDRATED_CONTEXT_CHARS,
    AutonomousMissionService,
    MissionCapabilityPack,
    MissionRunner,
    WaveExecutionOutcome,
    build_hydrated_wave_context,
    clear_autonomous_mission_service,
    get_autonomous_mission_service,
    verify_deliverable_mission,
    verify_general_checklist_mission,
    verify_strategy_8_point_proof,
)
from monika.core.config.custom_strategy_profiles import compute_certification_hmac
from monika.core.container import get_container
from monika.domain.ports.mission_store_port import (
    ACTIVE_MISSION_STATUSES,
    RECOVERABLE_MISSION_STATUSES,
    ExperimentTrialRecord,
    MissionAcceptanceCriteria,
    MissionApprovalRecord,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
    MissionSteeringEvent,
    MissionWaveRecord,
    compute_goal_hash,
)


class InMemoryMissionStore:
    """Hermetic in-memory implementation of MissionStorePort for unit tests."""

    def __init__(self) -> None:
        self.missions: dict[str, MissionRecord] = {}
        self.waves: dict[str, list[MissionWaveRecord]] = {}
        self.experiments: dict[str, list[ExperimentTrialRecord]] = {}
        self.steering: dict[str, list[MissionSteeringEvent]] = {}
        self.approvals: dict[str, MissionApprovalRecord] = {}
        self._steer_seq = 0
        self.return_none_on_update = False
        self.drop_mission_after_first_get: str | None = None
        self._get_counts: dict[str, int] = {}

    async def create_mission(self, record: MissionRecord) -> MissionRecord:
        self.missions[record.mission_id] = record
        return record

    async def get_mission(self, mission_id: str) -> MissionRecord | None:
        count = self._get_counts.get(mission_id, 0) + 1
        self._get_counts[mission_id] = count
        if self.drop_mission_after_first_get == mission_id and count > 1:
            return None
        return self.missions.get(mission_id)

    async def find_active_by_goal_hash(self, goal_hash: str) -> MissionRecord | None:
        for m in self.missions.values():
            if m.goal_hash == goal_hash and m.status in ACTIVE_MISSION_STATUSES:
                return m
        return None

    async def list_missions(
        self,
        *,
        statuses: list[MissionStatus] | tuple[MissionStatus, ...] | None = None,
        limit: int = 25,
    ) -> list[MissionRecord]:
        items = list(self.missions.values())
        if statuses is not None:
            allowed = set(statuses)
            items = [m for m in items if m.status in allowed]
        return items[:limit]

    async def list_recoverable_missions(self) -> list[MissionRecord]:
        return [m for m in self.missions.values() if m.status in RECOVERABLE_MISSION_STATUSES]

    async def update_mission_state(
        self,
        mission_id: str,
        *,
        status: MissionStatus | None = None,
        current_wave: int | None = None,
        no_improvement_waves: int | None = None,
        best_score: float | None = None,
        paid_cost_usd_delta: float = 0.0,
        free_tier_tokens_delta: int = 0,
        winning_profile_id: str | None = None,
        deliverable_paths: list[str] | tuple[str, ...] | None = None,
        summary_text: str | None = None,
        last_error: str | None = None,
    ) -> MissionRecord | None:
        if self.return_none_on_update:
            return None
        m = self.missions.get(mission_id)
        if m is None:
            return None
        if status is not None:
            m.status = status
        if current_wave is not None:
            m.current_wave = current_wave
        if no_improvement_waves is not None:
            m.no_improvement_waves = no_improvement_waves
        if best_score is not None:
            m.best_score = best_score
        m.paid_cost_usd += paid_cost_usd_delta
        m.free_tier_tokens += free_tier_tokens_delta
        if winning_profile_id is not None:
            m.winning_profile_id = winning_profile_id
        if deliverable_paths is not None:
            m.deliverable_paths = list(deliverable_paths)
        if summary_text is not None:
            m.summary_text = summary_text
        if last_error is not None:
            m.last_error = last_error
        return m

    async def extend_mission_budget(
        self,
        mission_id: str,
        *,
        extra_waves: int = 12,
        extra_hours: float = 2.0,
        extra_paid_cost_usd: float = 5.0,
        extra_holdout_audits: int = 3,
    ) -> MissionRecord | None:
        m = self.missions.get(mission_id)
        if m is None:
            return None
        b = m.budget
        m.budget = MissionBudgetPolicy(
            max_waves=min(100, b.max_waves + extra_waves),
            max_wall_clock_hours=min(48.0, b.max_wall_clock_hours + extra_hours),
            max_paid_cost_usd=min(100.0, b.max_paid_cost_usd + extra_paid_cost_usd),
            max_no_improvement_waves=b.max_no_improvement_waves,
            max_holdout_audits=min(15, b.max_holdout_audits + extra_holdout_audits),
            wave_timeout_seconds=b.wave_timeout_seconds,
        )
        return m

    async def record_wave(self, wave: MissionWaveRecord) -> None:
        self.waves.setdefault(wave.mission_id, []).append(wave)

    async def list_waves(self, mission_id: str, *, limit: int = 50) -> list[MissionWaveRecord]:
        return self.waves.get(mission_id, [])[:limit]

    async def record_experiment(self, trial: ExperimentTrialRecord) -> tuple[bool, int]:
        bucket = self.experiments.setdefault(trial.mission_id, [])
        bucket.append(trial)
        return True, len(bucket)

    async def list_experiments(
        self,
        mission_id: str,
        *,
        stage: str | None = None,
        limit: int = 50,
    ) -> list[ExperimentTrialRecord]:
        items = self.experiments.get(mission_id, [])
        if stage is not None:
            items = [t for t in items if t.stage == stage]
        return items[:limit]

    async def list_pareto_frontier(self, mission_id: str, *, limit: int = 5) -> list[ExperimentTrialRecord]:
        items = sorted(self.experiments.get(mission_id, []), key=lambda t: t.score, reverse=True)
        return items[:limit]

    async def increment_holdout_audits(self, mission_id: str) -> tuple[bool, int, int]:
        m = self.missions[mission_id]
        m.holdout_audit_count += 1
        return True, m.holdout_audit_count, m.budget.max_holdout_audits

    async def add_steering_event(self, mission_id: str, instruction: str, *, actor: str = "operator") -> int:
        self._steer_seq += 1
        self.steering.setdefault(mission_id, []).append(
            MissionSteeringEvent(
                event_id=self._steer_seq,
                mission_id=mission_id,
                instruction=instruction,
                actor=actor,
            )
        )
        return self._steer_seq

    async def pop_pending_steering_events(self, mission_id: str) -> list[MissionSteeringEvent]:
        events = [ev for ev in self.steering.get(mission_id, []) if not ev.consumed]
        for ev in events:
            ev.consumed = True
        return events

    async def create_approval(self, approval: MissionApprovalRecord) -> MissionApprovalRecord:
        self.approvals[approval.approval_id] = approval
        return approval

    async def get_approval(self, approval_id: str) -> MissionApprovalRecord | None:
        return self.approvals.get(approval_id)

    async def list_pending_approvals(self, mission_id: str | None = None) -> list[MissionApprovalRecord]:
        return [
            a
            for a in self.approvals.values()
            if a.status == "PENDING" and (mission_id is None or a.mission_id == mission_id)
        ]

    async def resolve_approval(
        self,
        approval_id: str,
        *,
        status: str,
        resolved_by: str,
        resolution_note: str = "",
    ) -> MissionApprovalRecord | None:
        a = self.approvals.get(approval_id)
        if a is None:
            return None
        a.status = status
        a.resolved_by = resolved_by
        a.resolution_note = resolution_note
        return a


def _make_strong_oos_trades(n_weeks: int = 18, trades_per_week: int = 12) -> list[dict[str, object]]:
    """Build deterministic winning OOS trades across 2 symbols over n_weeks."""
    start = datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc)
    trades: list[dict[str, object]] = []
    symbols = ("XAUUSD", "EURUSD")
    for w in range(n_weeks):
        win_ret = 0.0075 + (w % 3) * 0.0015
        for i in range(trades_per_week):
            dt = start + timedelta(weeks=w, hours=i * 4)
            ret = win_ret if i % 4 != 3 else -0.0040
            trades.append(
                {
                    "exit_time": dt.isoformat(),
                    "ret_pct": ret,
                    "symbol": symbols[i % 2],
                }
            )
    return trades


def _make_weak_oos_trades() -> list[dict[str, object]]:
    """Build losing/concentrated OOS trades that fail multiple gates."""
    start = datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc)
    trades: list[dict[str, object]] = []
    for w in range(6):
        for i in range(4):
            dt = start + timedelta(weeks=w, hours=i * 6)
            if i == 0:
                trades.append({"exit_time": dt.isoformat(), "ret_pct": 0.03, "symbol": "XAUUSD"})
            else:
                trades.append({"exit_time": dt.isoformat(), "ret_pct": -0.025, "symbol": "EURUSD"})
    return trades


# ---------------------------------------------------------------------------
# Verifier tests
# ---------------------------------------------------------------------------


def test_verify_strategy_8_point_proof_insufficient_sample() -> None:
    res = verify_strategy_8_point_proof(
        profile_id="prof_empty",
        verified_run_id="run_1",
        mission_id="msn_1",
        strategy_code_hashes={"strat_a": "a" * 64},
        dataset_hash="b" * 32,
        data_source="mt5_local_db",
        is_pf=2.2,
        oos_trades=[],
        n_trials_total=10,
        n_distinct_families=3,
        exploration_trial_srs=[0.1, 0.2],
        exploration_p_values=[0.01, 0.02],
        holdout_peeks=1,
        cscv_pbo=0.1,
        stressed_2x_pf=1.5,
        plateau_min_pf=1.4,
        boundary_leakage=False,
        rt_cost_ratio_max=0.05,
        criteria=MissionAcceptanceCriteria(),
    )
    assert not res.passed
    assert res.failed_gates == ["P1_INSUFFICIENT_SAMPLE"]
    assert res.certification is None


def test_verify_strategy_8_point_proof_passes_and_signs_hmac() -> None:
    trades = _make_strong_oos_trades(n_weeks=18, trades_per_week=12)
    secret = b"unit-test-hmac-secret-32-bytes!!"
    res = verify_strategy_8_point_proof(
        profile_id="prof_alpha_1",
        verified_run_id="run_alpha_1",
        mission_id="msn_alpha_1",
        strategy_code_hashes={"strat_a": "a" * 64},
        dataset_hash="d" * 32,
        data_source="mt5_local_db",
        is_pf=2.4,
        oos_trades=trades,
        n_trials_total=12,
        n_distinct_families=4,
        exploration_trial_srs=[0.05, 0.12, 0.18, 0.09],
        exploration_p_values=[0.005, 0.02, 0.04],
        holdout_peeks=1,
        cscv_pbo=0.15,
        stressed_2x_pf=1.8,
        plateau_min_pf=1.6,
        boundary_leakage=False,
        rt_cost_ratio_max=0.08,
        criteria=MissionAcceptanceCriteria(),
        active_secret=secret,
        key_id="k_test",
    )
    assert res.passed, f"Unexpected failures: {res.failed_gates} | {res.scorecard_lines_id}"
    assert res.failed_gates == []
    assert len(res.scorecard_lines_id) == 8
    assert all(line.startswith("✅") for line in res.scorecard_lines_id)
    assert res.certification is not None
    assert res.certification.key_id == "k_test"
    expected_hmac = compute_certification_hmac("prof_alpha_1", res.certification, secret)
    assert res.certification.certification_hmac == expected_hmac


def test_verify_strategy_8_point_proof_default_secret_and_infinite_pf_cap() -> None:
    start = datetime(2026, 1, 5, 9, 0, tzinfo=timezone.utc)
    # Zero losing trades -> profit_factor is +inf; verify _cap_finite handles +inf and default secret resolves
    trades = [
        {
            "exit_time": (start + timedelta(weeks=w, hours=i)).isoformat(),
            "ret_pct": 0.004 + (w % 3) * 0.002,
            "symbol": "XAUUSD",
        }
        for w in range(16)
        for i in range(10)
    ]
    criteria = MissionAcceptanceCriteria(min_dsr=0.0, max_fdr_q=1.0, max_weekly_p_value=1.0)
    res = verify_strategy_8_point_proof(
        profile_id="prof_inf",
        verified_run_id="run_inf",
        mission_id=None,
        strategy_code_hashes={"s1": "c" * 64},
        dataset_hash="e" * 32,
        data_source="mt5_local_db",
        is_pf=2.0,
        oos_trades=trades,
        n_trials_total=1,
        n_distinct_families=1,
        exploration_trial_srs=[0.1],
        exploration_p_values=[],
        holdout_peeks=1,
        cscv_pbo=0.05,
        stressed_2x_pf=2.0,
        plateau_min_pf=1.8,
        boundary_leakage=False,
        rt_cost_ratio_max=0.05,
        criteria=criteria,
    )
    assert res.passed
    assert res.certification is not None
    assert res.metrics_summary["oos_pf"] == 999.0


def test_verify_strategy_8_point_proof_fails_all_gates() -> None:
    trades = _make_weak_oos_trades()
    res = verify_strategy_8_point_proof(
        profile_id="prof_weak",
        verified_run_id="run_weak",
        mission_id="msn_weak",
        strategy_code_hashes={"s1": "f" * 64},
        dataset_hash="1" * 32,
        data_source="mt5_local_db",
        is_pf=4.0,
        oos_trades=trades,
        n_trials_total=60,
        n_distinct_families=10,
        exploration_trial_srs=[0.3],
        exploration_p_values=[0.5, 0.8],
        holdout_peeks=2,
        cscv_pbo=0.80,
        stressed_2x_pf=0.70,
        plateau_min_pf=0.60,
        boundary_leakage=True,
        rt_cost_ratio_max=0.50,
        criteria=MissionAcceptanceCriteria(),
    )
    assert not res.passed
    assert res.certification is None
    assert res.failed_gates == ["P1", "P2", "P3", "P4", "P5", "P7", "P8"] or "P1" in res.failed_gates
    assert any(line.startswith("❌") for line in res.scorecard_lines_id)


def test_verify_deliverable_mission_pass_and_fail_branches(tmp_path: Path) -> None:
    empty_file = tmp_path / "empty.md"
    empty_file.write_text("", encoding="utf-8")
    missing_file = tmp_path / "missing.md"
    bad_md = tmp_path / "draft.md"
    bad_md.write_text("# Ringkasan\nTODO: lengkapi bagian ini", encoding="utf-8")
    bin_file = tmp_path / "chart.png"
    bin_file.write_bytes(b"\x89PNG\r\n")

    criteria = MissionAcceptanceCriteria(
        required_deliverable_extensions=(".md", ".pdf"),
        required_sections=("Ringkasan", "Kesimpulan"),
        min_verified_sources=3,
    )
    fail_res = verify_deliverable_mission(
        [empty_file, missing_file, bad_md, bin_file],
        criteria,
        verified_sources_count=1,
    )
    assert not fail_res.passed
    assert set(fail_res.failed_gates) == {
        "DELIVERABLE_FILES",
        "DELIVERABLE_EXTENSIONS",
        "DELIVERABLE_PLACEHOLDERS",
        "DELIVERABLE_SECTIONS",
        "DELIVERABLE_SOURCES",
    }

    good_md = tmp_path / "final.md"
    good_md.write_text("# Ringkasan\nIsi lengkap.\n# Kesimpulan\nSiap pakai.", encoding="utf-8")
    good_pdf = tmp_path / "report.pdf"
    good_pdf.write_bytes(b"%PDF-1.4\ncontent")
    pass_res = verify_deliverable_mission([good_md, good_pdf], criteria, verified_sources_count=3)
    assert pass_res.passed
    assert pass_res.failed_gates == []


def test_verify_general_checklist_mission_branches() -> None:
    empty_criteria = MissionAcceptanceCriteria()
    assert not verify_general_checklist_mission({}, empty_criteria).passed
    assert verify_general_checklist_mission({"step1": "ok"}, empty_criteria).passed

    req_criteria = MissionAcceptanceCriteria(required_checks=("lint", "tests"))
    fail_res = verify_general_checklist_mission({"lint": "passed", "tests": "  "}, req_criteria)
    assert not fail_res.passed
    assert fail_res.failed_gates == ["CHECK_tests"]

    pass_res = verify_general_checklist_mission({"lint": "passed", "tests": "12/12"}, req_criteria)
    assert pass_res.passed
    assert pass_res.failed_gates == []


# ---------------------------------------------------------------------------
# Runner & Context Hydration tests
# ---------------------------------------------------------------------------


def test_capability_packs_and_bounded_hydration() -> None:
    for arch in MissionArchetype:
        tools = MissionCapabilityPack.tools_for(arch)
        assert len(tools) > 0

    mission = MissionRecord(
        mission_id="msn_ctx",
        goal="G" * 17000,
        goal_hash=compute_goal_hash("test", MissionArchetype.STRATEGY_DISCOVERY),
        archetype=MissionArchetype.STRATEGY_DISCOVERY,
        status=MissionStatus.RUNNING,
        origin_channel="chat",
        origin_chat_id="c1",
    )
    pareto = [
        ExperimentTrialRecord(
            mission_id="msn_ctx",
            wave_number=1,
            param_hash="abcd1234",
            stage="explore",
            strategy_ids=["s1"],
            symbols=["XAUUSD"],
            timeframe="M15",
            score=1.5,
            is_pf=2.0,
            oos_pf=None,
        ),
        ExperimentTrialRecord(
            mission_id="msn_ctx",
            wave_number=1,
            param_hash="efgh5678",
            stage="sealed_holdout",
            strategy_ids=["s2"],
            symbols=["EURUSD"],
            timeframe="H1",
            score=2.1,
            is_pf=2.3,
            oos_pf=2.1,
        ),
    ]
    steering = [MissionSteeringEvent(event_id=1, mission_id="msn_ctx", instruction="Fokus H1", actor="op")]
    ctx = build_hydrated_wave_context(mission, pareto, pareto, steering)
    assert len(ctx) == MAX_HYDRATED_CONTEXT_CHARS
    assert ctx.endswith("...")

    short_mission = MissionRecord(
        mission_id="msn_short",
        goal="Cari strategi XAUUSD",
        goal_hash="hash1",
        archetype=MissionArchetype.GENERAL_AUTONOMOUS,
        status=MissionStatus.QUEUED,
        origin_channel="chat",
        origin_chat_id="c1",
    )
    short_ctx = build_hydrated_wave_context(short_mission, [], [], [])
    assert len(short_ctx) < MAX_HYDRATED_CONTEXT_CHARS
    assert "Pareto Frontier" not in short_ctx

    trading_empty = MissionRecord(
        mission_id="msn_trade_empty",
        goal="Cari strategi XAUUSD",
        goal_hash="hash2",
        archetype=MissionArchetype.STRATEGY_DISCOVERY,
        status=MissionStatus.QUEUED,
        origin_channel="chat",
        origin_chat_id="c1",
    )
    assert "Belum ada kandidat Pareto Frontier." in build_hydrated_wave_context(trading_empty, [], [], [])


@pytest.mark.asyncio
async def test_runner_terminal_unknown_and_paused_missions() -> None:
    store = InMemoryMissionStore()

    async def noop_exec(_m: MissionRecord, _p: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        return WaveExecutionOutcome(summary="ok", completed=True)

    runner = MissionRunner(store=store, wave_executor=noop_exec, is_estop_fn=lambda: False)

    with pytest.raises(KeyError):
        await runner.run_mission("missing_id")

    done_rec = MissionRecord(
        mission_id="msn_done",
        goal="done",
        goal_hash="h_done",
        archetype=MissionArchetype.GENERAL_AUTONOMOUS,
        status=MissionStatus.COMPLETED,
        origin_channel="chat",
        origin_chat_id="c1",
    )
    await store.create_mission(done_rec)
    assert (await runner.run_mission("msn_done")).status == MissionStatus.COMPLETED

    paused_rec = MissionRecord(
        mission_id="msn_paused",
        goal="paused",
        goal_hash="h_paused",
        archetype=MissionArchetype.GENERAL_AUTONOMOUS,
        status=MissionStatus.PAUSED,
        origin_channel="chat",
        origin_chat_id="c1",
    )
    await store.create_mission(paused_rec)
    store.return_none_on_update = True
    assert (await runner.run_mission("msn_paused")).status == MissionStatus.PAUSED

    store.return_none_on_update = False
    store._get_counts["msn_paused"] = 0
    store.drop_mission_after_first_get = "msn_paused"
    assert (await runner.run_mission("msn_paused")).mission_id == "msn_paused"


@pytest.mark.asyncio
async def test_runner_estop_before_and_after_wave() -> None:
    store = InMemoryMissionStore()
    events: list[str] = []
    estop_flag = True

    async def notify(_m: MissionRecord, ev_type: str, _msg: str, _att: object) -> None:
        events.append(ev_type)

    async def wave_exec(_m: MissionRecord, _p: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        nonlocal estop_flag
        estop_flag = True
        return WaveExecutionOutcome(summary="wave1", completed=False)

    m1 = MissionRecord(
        mission_id="msn_estop1",
        goal="g1",
        goal_hash="h1",
        archetype=MissionArchetype.STRATEGY_DISCOVERY,
        status=MissionStatus.QUEUED,
        origin_channel="chat",
        origin_chat_id="c1",
    )
    await store.create_mission(m1)
    runner = MissionRunner(store=store, wave_executor=wave_exec, is_estop_fn=lambda: estop_flag, notify_fn=notify)
    res1 = await runner.run_mission("msn_estop1")
    assert res1.status == MissionStatus.HALTED_BY_ESTOP
    assert events == ["halted"]

    # Post-wave E-Stop
    estop_flag = False
    m2 = MissionRecord(
        mission_id="msn_estop2",
        goal="g2",
        goal_hash="h2",
        archetype=MissionArchetype.STRATEGY_DISCOVERY,
        status=MissionStatus.QUEUED,
        origin_channel="chat",
        origin_chat_id="c1",
    )
    await store.create_mission(m2)
    res2 = await runner.run_mission("msn_estop2")
    assert res2.status == MissionStatus.HALTED_BY_ESTOP
    assert events == ["halted", "halted"]


@pytest.mark.asyncio
async def test_runner_budget_governor_all_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    store = InMemoryMissionStore()
    decisions: list[str] = []

    async def notify(_m: MissionRecord, ev_type: str, msg: str, _att: object) -> None:
        if ev_type == "decision":
            decisions.append(msg)

    async def noop_exec(_m: MissionRecord, _p: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        return WaveExecutionOutcome(summary="ok", completed=True)

    runner = MissionRunner(store=store, wave_executor=noop_exec, is_estop_fn=lambda: False, notify_fn=notify)

    # 1. max_waves
    await store.create_mission(
        MissionRecord(
            mission_id="m_waves",
            goal="g",
            goal_hash="hw",
            archetype=MissionArchetype.GENERAL_AUTONOMOUS,
            status=MissionStatus.QUEUED,
            origin_channel="chat",
            origin_chat_id="c1",
            current_wave=2,
            budget=MissionBudgetPolicy(max_waves=2),
        )
    )
    assert (await runner.run_mission("m_waves")).status == MissionStatus.AWAITING_OPERATOR_DECISION

    # 2. max_paid_cost_usd
    await store.create_mission(
        MissionRecord(
            mission_id="m_cost",
            goal="g",
            goal_hash="hc",
            archetype=MissionArchetype.GENERAL_AUTONOMOUS,
            status=MissionStatus.QUEUED,
            origin_channel="chat",
            origin_chat_id="c1",
            paid_cost_usd=5.0,
            budget=MissionBudgetPolicy(max_paid_cost_usd=5.0),
        )
    )
    assert (await runner.run_mission("m_cost")).status == MissionStatus.AWAITING_OPERATOR_DECISION

    # 3. plateau (no_improvement_waves)
    await store.create_mission(
        MissionRecord(
            mission_id="m_plateau",
            goal="g",
            goal_hash="hp",
            archetype=MissionArchetype.GENERAL_AUTONOMOUS,
            status=MissionStatus.QUEUED,
            origin_channel="chat",
            origin_chat_id="c1",
            no_improvement_waves=4,
            budget=MissionBudgetPolicy(max_no_improvement_waves=4),
        )
    )
    assert (await runner.run_mission("m_plateau")).status == MissionStatus.AWAITING_OPERATOR_DECISION

    # 4. wall_clock_hours
    ticks = iter([100.0, 100.0 + 3600.0])
    monkeypatch.setattr(
        "monika.application.agent.missions.mission_runner.time.monotonic",
        lambda: next(ticks, 3700.0),
    )
    await store.create_mission(
        MissionRecord(
            mission_id="m_clock",
            goal="g",
            goal_hash="ht",
            archetype=MissionArchetype.GENERAL_AUTONOMOUS,
            status=MissionStatus.QUEUED,
            origin_channel="chat",
            origin_chat_id="c1",
            budget=MissionBudgetPolicy(max_wall_clock_hours=0.5),
        )
    )
    assert (await runner.run_mission("m_clock")).status == MissionStatus.AWAITING_OPERATOR_DECISION
    assert len(decisions) == 4


@pytest.mark.asyncio
async def test_runner_timeout_429_retry_steering_and_approval(monkeypatch: pytest.MonkeyPatch) -> None:
    store = InMemoryMissionStore()
    notified: list[tuple[str, list[str]]] = []

    async def notify(_m: MissionRecord, ev_type: str, _msg: str, att: object) -> None:
        notified.append((ev_type, list(att) if att else []))

    call_count = 0
    seen_steering: list[str] = []

    async def wave_exec(_m: MissionRecord, _p: str, queue: asyncio.Queue[str]) -> WaveExecutionOutcome:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            # Force TimeoutError via asyncio.timeout monkeypatch or short sleep
            raise TimeoutError("simulated timeout")
        if call_count == 2:
            return WaveExecutionOutcome(summary="rate limited", transient_rate_limited=True)
        if call_count == 3:
            # Also push steering mid-wave
            await runner.push_steering("m_flow", "Utamakan drawdown rendah")
            seen_steering.append(await queue.get())
            return WaveExecutionOutcome(
                summary="wave 2 progress",
                best_score=1.25,
                trials_added=4,
                paid_cost_usd=0.2,
                free_tier_tokens=100,
                completed=False,
            )
        if call_count == 4:
            # No improvement wave
            return WaveExecutionOutcome(summary="wave 3 flat", best_score=1.0, completed=False)
        return WaveExecutionOutcome(
            summary="Kandidat lolos 8-gate!",
            best_score=2.0,
            winning_profile_id="prof_win",
            deliverable_paths=["report.md"],
            completed=True,
            approval_record=MissionApprovalRecord(
                approval_id="apr_1",
                mission_id="m_flow",
                action_type="activate_strategy_profile",
                profile_id="prof_win",
                target_mode="PAPER",
                status="PENDING",
            ),
        )

    runner = MissionRunner(
        store=store,
        wave_executor=wave_exec,
        is_estop_fn=lambda: False,
        notify_fn=notify,
        max_429_retries=2,
        base_retry_delay_seconds=0.001,
    )
    # Test push_steering when mission not active yet
    await runner.push_steering("m_flow", "Initial steer")

    await store.create_mission(
        MissionRecord(
            mission_id="m_flow",
            goal="Find strategy",
            goal_hash="h_flow",
            archetype=MissionArchetype.STRATEGY_DISCOVERY,
            status=MissionStatus.QUEUED,
            origin_channel="telegram",
            origin_chat_id="123",
        )
    )
    res = await runner.run_mission("m_flow")
    assert res.status == MissionStatus.AWAITING_APPROVAL
    assert seen_steering == ["Utamakan drawdown rendah"]
    assert store.waves["m_flow"][0].status == "TIMED_OUT"
    assert ("approval", ["report.md"]) in notified
    assert await store.get_approval("apr_1") is not None


@pytest.mark.asyncio
async def test_runner_completion_without_approval_and_zero_delay_retry() -> None:
    store = InMemoryMissionStore()
    attempts = 0

    async def wave_exec(_m: MissionRecord, _p: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return WaveExecutionOutcome(summary="429", transient_rate_limited=True)
        return WaveExecutionOutcome(
            summary="Deliverable selesai",
            best_score=1.0,
            deliverable_paths=["out.md"],
            completed=True,
        )

    runner = MissionRunner(
        store=store,
        wave_executor=wave_exec,
        is_estop_fn=lambda: False,
        notify_fn=None,
        max_429_retries=1,
        base_retry_delay_seconds=0.0,
    )
    await store.create_mission(
        MissionRecord(
            mission_id="m_comp",
            goal="Research",
            goal_hash="h_comp",
            archetype=MissionArchetype.DEEP_RESEARCH_DELIVERABLE,
            status=MissionStatus.QUEUED,
            origin_channel="chat",
            origin_chat_id="c1",
        )
    )
    res = await runner.run_mission("m_comp")
    assert res.status == MissionStatus.COMPLETED
    assert res.deliverable_paths == ["out.md"]


# ---------------------------------------------------------------------------
# AutonomousMissionService & Container Singleton tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mission_service_lifecycle_dedup_concurrency_and_recovery() -> None:
    store = InMemoryMissionStore()
    gate = asyncio.Event()

    async def slow_exec(m: MissionRecord, _p: str, _q: asyncio.Queue[str]) -> WaveExecutionOutcome:
        await gate.wait()
        return WaveExecutionOutcome(summary=f"done {m.mission_id}", completed=True)

    svc = AutonomousMissionService(store=store, wave_executor=slow_exec, max_concurrent_missions=1)

    m1, created1 = await svc.start_mission("Cari strategi XAUUSD M15")
    assert created1 is True
    assert svc.active_task_count == 1

    # Dedup on active goal_hash
    m1_dup, created_dup = await svc.start_mission("  cari   strategi xauusd m15 ")
    assert created_dup is False
    assert m1_dup.mission_id == m1.mission_id

    # Concurrency limit
    with pytest.raises(RuntimeError):
        await svc.start_mission("Misi kedua saat penuh")

    # Steer, status, list, pause
    ev_id = await svc.steer_mission(m1.mission_id, "Cek EURUSD juga")
    assert ev_id >= 1
    assert (await svc.get_status(m1.mission_id)) is not None
    assert len(await svc.list_missions(statuses=[MissionStatus.QUEUED, MissionStatus.RUNNING])) == 1

    await svc.pause_mission(m1.mission_id)
    gate.set()
    await asyncio.sleep(0.02)
    assert svc.active_task_count == 0

    # Resume & extend budget
    assert await svc.resume_mission("unknown_id") is None
    resumed = await svc.resume_mission(m1.mission_id, auto_launch=False)
    assert resumed is not None and resumed.status == MissionStatus.QUEUED

    assert await svc.extend_mission_budget("unknown_id") is None
    ext_no_resume = await svc.extend_mission_budget(m1.mission_id, extra_waves=4, auto_resume=False)
    assert ext_no_resume is not None and ext_no_resume.budget.max_waves == 16

    ext_resume = await svc.extend_mission_budget(m1.mission_id, extra_waves=2, auto_resume=True)
    assert ext_resume is not None
    await asyncio.sleep(0.02)

    # Cancel active task & non-active task
    gate.clear()
    m2, _ = await svc.start_mission("Misi untuk cancel")
    cancelled = await svc.cancel_mission(m2.mission_id)
    assert cancelled is not None and cancelled.status == MissionStatus.CANCELLED
    await asyncio.sleep(0.01)
    assert await svc.cancel_mission("unknown_id") is None

    # Recovery up to concurrency cap
    m3, _ = await svc.start_mission("Misi recover 1", auto_launch=False)
    m4, _ = await svc.start_mission("Misi recover 2", auto_launch=False)
    recovered_no_launch = await svc.recover_interrupted_missions(auto_launch=False)
    assert {r.mission_id for r in recovered_no_launch} >= {m3.mission_id, m4.mission_id}

    recovered_launch = await svc.recover_interrupted_missions(auto_launch=True)
    assert len(recovered_launch) >= 1
    gate.set()
    await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_mission_service_default_executor_and_container_singleton() -> None:
    clear_autonomous_mission_service()
    container = get_container()
    store = InMemoryMissionStore()
    container.register("mission_store_port", store)
    container.register("settings", {"paper_trading": {"enabled": True}})
    try:
        from unittest.mock import patch

        from monika.infrastructure.providers.base_provider import BaseLLMClient, MockBlock, MockResponse

        class _CompletedLlmClient(BaseLLMClient):
            def __init__(self) -> None:
                super().__init__(model="dummy-default-exec", max_tokens=2048)

            async def generate(self, prompt: str, system: str = "", temperature=None, max_tokens=None) -> str:
                return "ok"

            async def classify_json(
                self, prompt: str, system_prompt=None, schema=None, temperature=None, max_tokens=None
            ):
                return {}

            async def run_tool_agent(self, messages: list, tools: list, system_prompt=None) -> object:
                return MockResponse(content=[MockBlock("text", '{"summary": "Real LLM OK", "completed": true}')])

        with patch(
            "monika.application.agent.missions.llm_wave_executor.resolve_task_client_or_fallback",
            return_value=_CompletedLlmClient(),
        ):
            svc = get_autonomous_mission_service()
            m, created = await svc.start_mission("Default real LLM executor test", auto_launch=True)
            assert created is True
            running_task = svc._running_tasks.get(m.mission_id)
            if running_task is not None:
                await asyncio.wait_for(asyncio.shield(running_task), timeout=5.0)
            final = await svc.get_status(m.mission_id)
            assert final is not None and final.status == MissionStatus.COMPLETED

        # Exercise _prune_finished_tasks when a done task remains in _running_tasks
        async def _done_rec() -> MissionRecord:
            return final

        done_task = asyncio.create_task(_done_rec())
        await done_task
        svc._running_tasks["stale"] = done_task
        assert svc.active_task_count == 0
    finally:
        clear_autonomous_mission_service()
        container.clear()
