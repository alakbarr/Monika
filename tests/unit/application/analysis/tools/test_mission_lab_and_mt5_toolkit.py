"""Hermetic unit tests for Mission, Strategy Lab, and MT5 Trader Toolkit tools."""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from monika.application.agent.missions import AutonomousMissionService, clear_autonomous_mission_service
from monika.application.analysis.tools.definitions import _strategy_lab as defs
from monika.application.analysis.tools.handlers import (
    mission_tools as ms,
    mt5_trader_toolkit as mt,
    strategy_lab_tools as sl,
)
from monika.application.backtest.historical_data_provisioner import (
    HistoricalCoverageReport,
    HistoricalDataProvisioner,
    SymbolTimeframeCoverage,
)
from monika.application.services.custom_strategy_service import CustomStrategyService
from monika.core.config.custom_strategy_profiles import (
    CustomStrategyProfileSpec,
    StatisticalCertification,
    compute_certification_hmac,
)
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.core.container import clear_container_singleton, resolve_container_singleton
from monika.domain.ports.mission_store_port import (
    MissionApprovalRecord,
    MissionArchetype,
    MissionRecord,
    MissionStatus,
    MissionWaveRecord,
)
from monika.domain.risk._approval_models import _resolve_mandate_secret


class _FakeMissionStore:
    def __init__(self) -> None:
        self.missions: dict[str, MissionRecord] = {}
        self.waves: dict[str, list[MissionWaveRecord]] = {}
        self.approvals: list[MissionApprovalRecord] = []
        self.steering: list[tuple[str, str, str]] = []

    async def create_mission(self, record: MissionRecord) -> MissionRecord:
        self.missions[record.mission_id] = record
        return record

    async def get_mission(self, mission_id: str) -> MissionRecord | None:
        return self.missions.get(mission_id)

    async def find_active_by_goal_hash(self, goal_hash: str) -> MissionRecord | None:
        for m in self.missions.values():
            if m.goal_hash == goal_hash and m.status in (MissionStatus.QUEUED, MissionStatus.RUNNING):
                return m
        return None

    async def list_missions(
        self, *, statuses: list[MissionStatus] | None = None, limit: int = 25
    ) -> list[MissionRecord]:
        items = [m for m in self.missions.values() if not statuses or m.status in statuses]
        return items[:limit]

    async def list_recoverable_missions(self) -> list[MissionRecord]:
        return []

    async def update_mission_state(self, mission_id: str, **kwargs: object) -> MissionRecord | None:
        m = self.missions.get(mission_id)
        if m is not None and isinstance(kwargs.get("status"), MissionStatus):
            m.status = kwargs["status"]
        return m

    async def extend_mission_budget(self, mission_id: str, **kwargs: object) -> MissionRecord | None:
        m = self.missions.get(mission_id)
        if m is not None:
            m.budget = replace(m.budget, max_waves=m.budget.max_waves + int(str(kwargs.get("extra_waves", 0))))
        return m

    async def list_waves(self, mission_id: str, *, limit: int = 50) -> list[MissionWaveRecord]:
        return self.waves.get(mission_id, [])[:limit]

    async def list_pareto_frontier(self, mission_id: str, *, limit: int = 5) -> list[object]:
        _ = mission_id, limit
        return []

    async def list_pending_approvals(self, mission_id: str | None = None) -> list[MissionApprovalRecord]:
        return [a for a in self.approvals if mission_id is None or a.mission_id == mission_id]

    async def increment_holdout_audits(self, mission_id: str) -> tuple[bool, int, int]:
        m = self.missions.get(mission_id)
        if m is None:
            return False, 0, 0
        if m.holdout_audit_count >= m.budget.max_holdout_audits:
            return False, m.holdout_audit_count, m.budget.max_holdout_audits
        m.holdout_audit_count += 1
        return True, m.holdout_audit_count, m.budget.max_holdout_audits

    async def add_steering_event(self, mission_id: str, instruction: str, *, actor: str = "operator") -> int:
        self.steering.append((mission_id, instruction, actor))
        return len(self.steering)

    async def create_approval(self, approval: MissionApprovalRecord) -> MissionApprovalRecord:
        self.approvals.append(approval)
        return approval


@pytest.fixture(autouse=True)
def _clean_singletons() -> None:
    clear_autonomous_mission_service()
    clear_container_singleton("autonomous_mission_service")
    yield
    clear_autonomous_mission_service()
    clear_container_singleton("autonomous_mission_service")


def _install_fake_mission_service(max_concurrent: int = 2) -> tuple[AutonomousMissionService, _FakeMissionStore]:
    store = _FakeMissionStore()
    svc = AutonomousMissionService(store=store, max_concurrent_missions=max_concurrent)
    resolve_container_singleton("autonomous_mission_service", lambda: svc)
    return svc, store


def _make_bars(n: int = 120, *, start_price: float = 2000.0, step: float = 0.5) -> list[dict[str, object]]:
    base = datetime(2025, 1, 1, tzinfo=timezone.utc)
    return [
        {
            "timestamp": (base + timedelta(hours=i)).isoformat(),
            "open": start_price + i * step - 0.3,
            "high": start_price + i * step + 1.2,
            "low": start_price + i * step - 1.2,
            "close": start_price + i * step,
            "volume": 100.0,
        }
        for i in range(n)
    ]


def test_tool_definitions_counts_and_exports() -> None:
    assert len(defs.MISSION_TOOLS) == 8 and len(defs.STRATEGY_LAB_TOOLS) == 12
    assert (
        len(defs.MT5_TRADER_TOOLKIT_TOOLS) == 5 and len({t["name"] for t in defs.ALL_MISSION_LAB_AND_MT5_TOOLS}) == 25
    )


@pytest.mark.asyncio
async def test_mission_tools_lifecycle_and_errors() -> None:
    svc, store = _install_fake_mission_service(max_concurrent=1)

    assert (await ms.StartAutonomousMissionHandler().execute({"goal": ""}))["status"] == "error"
    assert (await ms.handle_start_autonomous_mission({"goal": "x", "archetype": "bad"}))["status"] == "error"

    res1 = await ms.StartAutonomousMissionHandler().execute(
        {"goal": "Find XAUUSD strategy", "archetype": MissionArchetype.STRATEGY_DISCOVERY.value, "auto_launch": False}
    )
    assert res1["status"] == "success" and res1["deduplicated"] is False
    mid = str(res1["mission_id"])

    res_dup = await ms.handle_start_autonomous_mission({"goal": "Find XAUUSD strategy"})
    assert res_dup["deduplicated"] is True

    svc._running_tasks["fake"] = type("_T", (), {"done": lambda self: False})()
    assert (await ms.handle_start_autonomous_mission({"goal": "Another"}))["status"] == "error"
    svc._running_tasks.clear()

    assert (await ms.GetMissionStatusHandler().execute({"mission_id": "missing"}))["status"] == "error"
    status = await ms.GetMissionStatusHandler().execute({"mission_id": mid})
    assert status["status"] == "success" and status["holdout_budget_remaining"] == 5

    assert (await ms.ListMissionsHandler().execute({"statuses": ["INVALID"]}))["status"] == "error"
    assert (await ms.ListMissionsHandler().execute({}))["count"] == 1
    assert (await ms.ListMissionsHandler().execute({"statuses": ["QUEUED"], "limit": "5"}))["count"] == 1

    assert (await ms.SteerMissionHandler().execute({"mission_id": mid, "instruction": ""}))["status"] == "error"
    assert (await ms.SteerMissionHandler().execute({"mission_id": mid, "instruction": "Focus H1"}))[
        "status"
    ] == "success"

    assert (await ms.PauseMissionHandler().execute({"mission_id": "none"}))["status"] == "error"
    assert (await ms.PauseMissionHandler().execute({"mission_id": mid}))["status"] == "success"
    assert (await ms.ResumeMissionHandler().execute({"mission_id": "none"}))["status"] == "error"
    assert (await ms.ResumeMissionHandler().execute({"mission_id": mid, "auto_launch": False}))["status"] == "success"
    assert (await ms.ExtendMissionBudgetHandler().execute({"mission_id": "none"}))["status"] == "error"
    assert (
        await ms.ExtendMissionBudgetHandler().execute(
            {"mission_id": mid, "extra_waves": "4", "extra_hours": "1.5", "auto_resume": False}
        )
    )["status"] == "success"
    assert (await ms.CancelMissionHandler().execute({"mission_id": "none"}))["status"] == "error"
    assert (await ms.CancelMissionHandler().execute({"mission_id": mid}))["status"] == "success"

    assert ms._safe_int(True, 7) == 7 and ms._safe_int("bad", 7) == 7 and ms._safe_int(1.5, 0) == 1
    assert ms._safe_float(None, 2.5) == 2.5 and ms._safe_float("bad", 2.5) == 2.5 and ms._safe_float(1.5, 0.0) == 1.5
    assert len(store.steering) == 1


@pytest.mark.asyncio
async def test_strategy_lab_tools_full_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, store = _install_fake_mission_service()

    cov_report = HistoricalCoverageReport(
        items=[
            SymbolTimeframeCoverage(
                symbol="XAUUSD",
                timeframe="H1",
                bar_count=500,
                earliest_utc=datetime(2024, 1, 1, tzinfo=timezone.utc),
                latest_utc=datetime(2025, 1, 1, tzinfo=timezone.utc),
                span_weeks=52.0,
                sufficient_for_3way_split=True,
                data_source="local_db",
            )
        ],
        all_sufficient=True,
        missing_targets=[],
        warnings=[],
    )

    async def _fake_inspect(self: object, syms: list[str], tfs: list[str], **kw: object) -> HistoricalCoverageReport:
        _ = self, syms, tfs, kw
        return cov_report

    monkeypatch.setattr(HistoricalDataProvisioner, "inspect_coverage", _fake_inspect)
    monkeypatch.setattr(HistoricalDataProvisioner, "ensure_backtest_history", _fake_inspect)

    assert (await sl.InspectHistoricalDataCoverageHandler().execute({"symbols": []}))["status"] == "error"
    assert (await sl.InspectHistoricalDataCoverageHandler().execute({"symbols": ["XAUUSD"], "timeframes": ["H1"]}))[
        "all_sufficient"
    ] is True
    assert (await sl.SyncHistoricalDataForBacktestHandler().execute({"symbols": []}))["status"] == "error"
    assert (await sl.SyncHistoricalDataForBacktestHandler().execute({"symbols": ["XAUUSD"], "timeframes": ["H1"]}))[
        "status"
    ] == "success"
    assert (await sl.ListStrategyIndicatorsHandler().execute({}))["count"] > 0

    async def _fake_list_strats(*, active_only: bool = False) -> list[dict[str, object]]:
        return [{"strategy_id": "cs_1", "active_only": active_only}]

    async def _fake_create_strat(payload: dict[str, object]) -> dict[str, object]:
        return {"strategy_id": "cs_new", **payload}

    async def _fake_update_strat(sid: str, payload: dict[str, object]) -> dict[str, object] | None:
        return None if sid == "missing" else {"strategy_id": sid, **payload}

    async def _fake_run_bt(**kw: object) -> int:
        _ = kw
        return 77

    async def _fake_analytics(run_id: int) -> dict[str, object]:
        return {"run_id": run_id, "tearsheet": {"pf": 1.5}}

    monkeypatch.setattr(CustomStrategyService, "list_strategies", staticmethod(_fake_list_strats))
    monkeypatch.setattr(CustomStrategyService, "create_strategy", classmethod(lambda cls, p: _fake_create_strat(p)))
    monkeypatch.setattr(
        CustomStrategyService, "update_strategy", classmethod(lambda cls, s, p: _fake_update_strat(s, p))
    )
    monkeypatch.setattr(CustomStrategyService, "run_custom_backtest", staticmethod(_fake_run_bt))
    monkeypatch.setattr(CustomStrategyService, "get_run_analytics", staticmethod(_fake_analytics))

    assert (await sl.ListCustomStrategiesHandler().execute({"active_only": True}))["count"] == 1
    assert (await sl.CreateOrUpdateCustomStrategyHandler().execute({"name": "S1", "mode": "python"}))[
        "action"
    ] == "created"
    assert (
        await sl.CreateOrUpdateCustomStrategyHandler().execute(
            {"strategy_id": "missing", "name": "S1", "mode": "python"}
        )
    )["status"] == "error"
    assert (
        await sl.CreateOrUpdateCustomStrategyHandler().execute({"strategy_id": "cs_1", "name": "S1", "mode": "python"})
    )["action"] == "updated"

    assert (await sl.RunCustomStrategyBacktestHandler().execute({"strategy_id": ""}))["status"] == "error"
    bt = await sl.RunCustomStrategyBacktestHandler().execute({"strategy_id": "cs_1"})
    assert bt["holdout_withheld"] is True and bt["run_id"] == 77

    bars = _make_bars(240)
    signals = [{"bar_index": i, "direction": "BUY", "sl_pips": 2.0, "tp_pips": 4.0} for i in range(15, 220, 8)]
    streams = [
        {
            "strategy_id": "s1",
            "symbol": "XAUUSD",
            "timeframe": "H1",
            "bars": bars,
            "signals": signals,
            "risk_per_trade_pct": 1.0,
        }
    ]

    assert (await sl.EvaluateStrategyPortfolioHandler().execute({"streams": []}))["status"] == "error"
    assert (await sl.EvaluateStrategyPortfolioHandler().execute({"streams": ["bad"]}))["status"] == "error"
    assert (await sl.EvaluateStrategyPortfolioHandler().execute({"streams": [{"bars": "no"}]}))["status"] == "error"
    p_res = await sl.EvaluateStrategyPortfolioHandler().execute(
        {"streams": streams, "risk_config": {"initial_equity": 10000}, "embargo_bars": 4}
    )
    assert p_res["status"] == "success" and p_res["stage"] == "explore"

    assert (await sl.AuditCandidateOnSealedHoldoutHandler().execute({"mission_id": "", "profile_id": "p"}))[
        "status"
    ] == "error"
    mid = str(
        (
            await ms.handle_start_autonomous_mission(
                {"goal": "Holdout test", "budget": {"max_holdout_audits": 1}, "auto_launch": False}
            )
        )["mission_id"]
    )

    assert (
        await sl.AuditCandidateOnSealedHoldoutHandler().execute({"mission_id": mid, "profile_id": "p1", "streams": []})
    )["status"] == "error"
    assert (
        await sl.AuditCandidateOnSealedHoldoutHandler().execute(
            {"mission_id": mid, "profile_id": "p1", "streams": streams}
        )
    )["code"] == "HOLDOUT_CAP_EXCEEDED"

    store.missions[mid].holdout_audit_count = 0
    hold_ok = await sl.AuditCandidateOnSealedHoldoutHandler().execute(
        {
            "mission_id": mid,
            "profile_id": "p1",
            "streams": streams,
            "is_pf": 1.8,
            "embargo_bars": 4,
            "exploration_trial_srs": [0.2, 0.3],
            "exploration_p_values": [0.01, "bad"],
            "strategy_code_hashes": {"s1": "abc"},
        }
    )
    assert hold_ok["status"] == "success" and "passed" in hold_ok

    assert (await sl.ListStrategyProfilesHandler().execute({}))["count"] >= 1

    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MONIKA_MANDATE_SECRET", "test-secret-key-32-bytes-minimum!!")
    secret, _, key_id = _resolve_mandate_secret()
    cert = StatisticalCertification.model_validate(
        {
            "verified_run_id": "run_1",
            "mission_id": mid,
            "key_id": key_id,
            "certification_hmac": "0" * 64,
            "strategy_code_hashes": {"cs_1": "a" * 64},
            "dataset_hash": "b" * 64,
            "data_source": "local_db",
            "n_trials_total": 10,
            "n_effective_trials": 4,
            "holdout_peeks": 1,
            "is_pf": 1.9,
            "oos_pf": 1.6,
            "oos_pf_lcb_95": 1.2,
            "dsr": 0.8,
            "fdr_q_value": 0.01,
            "cscv_pbo": 0.1,
            "jackknife_trimmed_pf": 1.5,
            "stressed_2x_pf": 1.3,
            "plateau_min_pf": 1.2,
            "oos_first_half_pf": 1.5,
            "oos_second_half_pf": 1.7,
            "max_single_symbol_share": 0.5,
            "mc_var95_dd": 5.0,
            "mc_var99_dd": 7.0,
            "risk_of_ruin_prob": 0.01,
            "oos_weeks": 52,
            "oos_trades": 120,
            "oos_trades_per_week": 2.3,
            "profitable_weeks_pct": 70.0,
            "worst_week_pnl_pct": -2.0,
            "max_consecutive_losing_weeks": 2,
            "all_8_gates_passed": True,
        }
    )
    sig = compute_certification_hmac("custom_gold_h1", cert, secret)
    cert = cert.model_copy(update={"certification_hmac": sig})
    spec = CustomStrategyProfileSpec.model_validate(
        {
            "profile_id": "custom_gold_h1",
            "label": "Custom Gold H1",
            "short_name": "Gold H1",
            "description": "Tested custom gold profile",
            "expected_trades_per_year": "120/yr",
            "expected_win_rate_pct": "55%",
            "expected_cagr_pct": "24%",
            "expected_max_dd_pct": "6%",
            "asset_universe": ["XAUUSD"],
            "custom_strategy_ids": ["cs_1"],
            "statistical_certification": cert.model_dump(),
        }
    )

    assert (await sl.CreateCustomStrategyProfileHandler().execute({"profile": "bad"}))["status"] == "error"
    assert (await sl.CreateCustomStrategyProfileHandler().execute({"profile": spec.model_dump()}))[
        "status"
    ] == "success"
    bad_spec = spec.model_copy(
        update={"statistical_certification": cert.model_copy(update={"certification_hmac": "0" * 64})}
    )
    assert (await sl.CreateCustomStrategyProfileHandler().execute({"profile": bad_spec.model_dump()}))[
        "status"
    ] == "error"

    assert (await sl.ProposeActivateStrategyProfileHandler().execute({"profile_id": "nonexistent_xyz"}))[
        "status"
    ] == "error"
    builtin_id = str((await sl.ListStrategyProfilesHandler().execute({}))["profiles"][0]["profile_id"])
    builtin_prop = await sl.ProposeActivateStrategyProfileHandler().execute({"profile_id": builtin_id})
    assert builtin_prop["requires_hitl"] is True and builtin_prop["applied"] is False
    prop = await sl.ProposeActivateStrategyProfileHandler().execute({"profile_id": "custom_gold_h1", "mission_id": mid})
    assert prop["requires_hitl"] is True and prop["applied"] is False

    monkeypatch.setattr(sl, "load_custom_profiles", lambda: {})
    assert (await sl.ProposeActivateStrategyProfileHandler().execute({"profile_id": "custom_gold_h1"}))[
        "status"
    ] == "error"
    monkeypatch.undo()
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MONIKA_MANDATE_SECRET", "test-secret-key-32-bytes-minimum!!")

    custom_file = tmp_path / "profiles" / "custom_profiles.json"
    custom_file.write_text(custom_file.read_text(encoding="utf-8").replace(sig, "f" * 64), encoding="utf-8")
    assert (await sl.ProposeActivateStrategyProfileHandler().execute({"profile_id": "custom_gold_h1"}))[
        "status"
    ] == "error"

    assert (await sl.RollbackStrategyProfileHandler().execute({}))["requires_hitl"] is True
    rb_pending = await sl.RollbackStrategyProfileHandler().execute({"mission_id": mid})
    assert rb_pending["requires_hitl"] is True and rb_pending["applied"] is False

    monkeypatch.setattr(
        StrategyProfileService,
        "rollback_previous_profile",
        classmethod(lambda cls, target_path=None: ("safe_balanced", Path(tmp_path / "settings.yaml"))),
    )
    rb_ok = await sl.RollbackStrategyProfileHandler().execute({"confirmed": True})
    assert rb_ok["applied"] is True and rb_ok["rolled_back_to"] == "safe_balanced"

    def _boom_rb(cls: object, target_path: object = None) -> tuple[str, Path]:
        raise RuntimeError("no previous profile")

    monkeypatch.setattr(StrategyProfileService, "rollback_previous_profile", classmethod(_boom_rb))
    assert (await sl.RollbackStrategyProfileHandler().execute({"confirmed": True}))["status"] == "error"

    assert sl._as_str_list("bad") == []
    assert sl._as_int(True, 3) == 3 and sl._as_int("x", 3) == 3 and sl._as_int(1.5, 0) == 1
    assert sl._as_float(True, 1.5) == 1.5 and sl._as_float("x", 1.5) == 1.5 and sl._as_float(1.5, 0.0) == 1.5
    assert sl._as_float_list("bad") == []
    assert len(sl._parse_portfolio_inputs([{"bars": [{"open": 1}], "signals": []}])) == 1


@pytest.mark.asyncio
async def test_mt5_trader_toolkit_all_5_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    assert (await mt.AuditMt5ExecutionQualityHandler().execute({}))["status"] == "empty"

    class _FakeIntelStore:
        @asynccontextmanager
        async def open_tx(self):
            yield object()

        async def list_closed_positions_since(self, *, tx: object, cutoff: object) -> list[dict[str, object]]:
            _ = tx, cutoff
            return [{"symbol": "XAUUSD", "profit": 10.0, "lots": 0.1}]

    monkeypatch.setattr(mt, "resolve_port", lambda *a, **kw: _FakeIntelStore())
    assert (await mt.AuditMt5ExecutionQualityHandler().execute({}))["deal_count"] == 1
    monkeypatch.setattr(mt, "resolve_port", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom")))
    assert await mt._resolve_deals({}, days=1) == []

    deals = [
        {
            "symbol": "XAUUSD",
            "time_utc": "2025-01-08T02:00:00Z",
            "slippage_pips": 0.4,
            "commission": -3.5,
            "swap": -4.2,
            "profit": 120.0,
            "lots": 1.0,
        },
        {
            "symbol": "EURUSD",
            "time_utc": "2025-01-09T09:00:00Z",
            "slippage_pips": 0.2,
            "commission": -1.75,
            "swap": 0.0,
            "profit": -40.0,
            "lots": 0.5,
        },
        {
            "symbol": "GBPUSD",
            "time_utc": "2025-01-09T15:00:00Z",
            "slippage_pips": 0.3,
            "commission": -1.75,
            "swap": 0.0,
            "profit": 80.0,
            "lots": 0.5,
        },
        {
            "symbol": "USDJPY",
            "time_utc": "2025-01-09T22:00:00Z",
            "slippage_pips": 0.5,
            "commission": 0.0,
            "swap": 0.0,
            "profit": 10.0,
            "lots": 0.2,
        },
    ]
    eq_res = await mt.AuditMt5ExecutionQualityHandler().execute({"deals": deals})
    assert eq_res["status"] == "success" and eq_res["wednesday_triple_swap_deals"] == 1

    assert (await mt.RunBehavioralDisciplineAuditHandler().execute({}))["status"] == "empty"
    beh_deals = [
        {
            "symbol": "XAUUSD",
            "open_time": "2025-01-06T08:00:00Z",
            "close_time": "2025-01-06T08:20:00Z",
            "profit": -50.0,
            "lots": 0.5,
            "direction": "BUY",
        },
        {
            "symbol": "XAUUSD",
            "open_time": "2025-01-06T08:25:00Z",
            "close_time": "2025-01-06T08:40:00Z",
            "profit": -20.0,
            "lots": 1.0,
            "direction": "SELL",
        },
        {
            "symbol": "XAUUSD",
            "open_time": "2025-01-06T09:30:00Z",
            "close_time": "2025-01-06T09:50:00Z",
            "profit": 90.0,
            "lots": 0.5,
            "direction": "SELL",
            "mae_pips": 8.0,
            "mfe_pips": 25.0,
        },
        {
            "symbol": "XAUUSD",
            "open_time": "2025-01-06T10:00:00Z",
            "close_time": "2025-01-06T10:30:00Z",
            "profit": 60.0,
            "lots": 0.5,
            "direction": "BUY",
        },
        {"symbol": "XAUUSD", "profit": 10.0, "lots": 0.1, "direction": "BUY"},
    ]
    beh_res = await mt.RunBehavioralDisciplineAuditHandler().execute(
        {"deals": beh_deals, "max_trades_per_day": 2, "revenge_window_minutes": 15}
    )
    assert beh_res["revenge_trading_count"] == 1 and len(beh_res["overtrading_days"]) == 1

    prop_res = await mt.EvaluatePropFirmReadinessHandler().execute(
        {
            "preset": "custom",
            "custom_rules": {"max_daily_dd_pct": 4.0, "phase1_target_pct": 6.0},
            "initial_balance": 100000,
            "current_equity": 103000,
            "high_water_mark": 104000,
            "daily_start_equity": 103500,
            "deals": [
                {"open_time": "2025-01-06T13:30:00Z", "profit": 1500.0},
                {"open_time": "2025-01-07T10:00:00Z", "profit": 1500.0},
                {"profit": 100.0},
            ],
            "news_events": ["bad", {"time_utc": "2025-01-06T13:31:00Z"}],
        }
    )
    assert prop_res["news_window_violations"] == 1 and prop_res["monte_carlo_pass_probability"]["sims"] == 1000
    assert (await mt.EvaluatePropFirmReadinessHandler().execute({"preset": "ftmo", "deals": []}))["preset"] == "ftmo"
    assert (await mt.EvaluatePropFirmReadinessHandler().execute({"preset": "custom", "deals": []}))[
        "preset"
    ] == "custom"
    assert mt._mc_pass_probability([], target_pct=5.0, max_total_dd_pct=10.0) == 0.0
    assert mt._mc_pass_probability([0.1], target_pct=50.0, max_total_dd_pct=10.0, n_sims=2, horizon_trades=2) == 0.0
    assert mt._mc_pass_probability([-50.0], target_pct=10.0, max_total_dd_pct=5.0, n_sims=5, horizon_trades=3) == 0.0

    assert (await mt.ScanWatchlistSetupsHandler().execute({"symbols": []}))["status"] == "error"
    htf = _make_bars(60, start_price=100.0, step=0.5)
    ltf = _make_bars(20, start_price=125.0, step=0.5)
    ltf[-1]["close"] = ltf[-2]["high"] + 1.0
    scan_res = await mt.ScanWatchlistSetupsHandler().execute(
        {
            "symbols": ["XAUUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD"],
            "news_blackout_symbols": ["EURUSD"],
            "market_data": {
                "XAUUSD": {"htf_bars": htf, "ltf_bars": ltf, "spread_pips": 1.0, "pip_size": 0.01},
                "GBPUSD": {"htf_bars": htf[:2], "ltf_bars": ltf[:2]},
                "USDJPY": {"htf_bars": htf, "ltf_bars": _make_bars(20, start_price=150.0, step=-0.5)},
                "AUDUSD": {"htf_bars": htf, "ltf_bars": ltf, "spread_pips": 5000.0, "pip_size": 0.01},
            },
            "min_rr": 1.5,
        }
    )
    assert len(scan_res["setups"]) == 1 and scan_res["setups"][0]["symbol"] == "XAUUSD"
    low_rr = await mt.ScanWatchlistSetupsHandler().execute(
        {"symbols": ["XAUUSD"], "market_data": {"XAUUSD": {"htf_bars": htf, "ltf_bars": ltf}}, "min_rr": 5.0}
    )
    assert low_rr["skipped"][0]["reason"] == "below_min_rr"

    class _FakePort:
        async def get_ohlcv_bars(self, syms: set[str], tf: str, **kw: object) -> list[dict[str, object]]:
            _ = syms, kw
            return htf if tf == "H4" else ltf

    monkeypatch.setattr(mt, "get_backtest_data_port", lambda s: None)
    assert (await mt.ScanWatchlistSetupsHandler().execute({"symbols": ["XAUUSD"]}))["skipped"][0][
        "reason"
    ] == "insufficient_bars"
    monkeypatch.setattr(mt, "get_backtest_data_port", lambda s: _FakePort())
    assert len((await mt.ScanWatchlistSetupsHandler().execute({"symbols": ["XAUUSD"]}))["setups"]) == 1

    assert (await mt.SchedulePreNewsShieldHandler().execute({"events": []}))["status"] == "error"
    shield = await mt.SchedulePreNewsShieldHandler().execute(
        {
            "events": [
                "bad",
                {"time_utc": "invalid"},
                {"title": "NFP", "currency": "USD", "time_utc": "2025-01-10T13:30:00Z"},
            ],
            "symbols": ["XAUUSD"],
        }
    )
    assert shield["scheduled_count"] == 1

    assert mt._f(True, 1.0) == 1.0 and mt._f("bad", 1.0) == 1.0 and mt._i(True, 2) == 2 and mt._i("bad", 2) == 2
    assert (
        mt._parse_utc(datetime(2025, 1, 1)) is not None and mt._parse_utc(None) is None and mt._parse_utc("bad") is None
    )
    assert mt._session_for_utc(None) == "Unknown" and mt._bucket_stats([])["win_rate_pct"] == 0.0
