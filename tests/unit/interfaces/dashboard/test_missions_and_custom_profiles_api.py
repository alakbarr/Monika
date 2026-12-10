from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import AsyncMock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from monika.application.agent.missions.mission_service import (
    AutonomousMissionService,
    clear_autonomous_mission_service,
)
from monika.application.analysis.strategies.decay_monitor import StrategyDecayMonitor
from monika.application.services.config_management_service import (
    ConfigManagementService,
    PaperGraduationStatus,
)
from monika.application.services.dashboard_query_service import DashboardQueryService
from monika.core.config.custom_strategy_profiles import (
    CustomStrategyProfileSpec,
    StatisticalCertification,
    compute_certification_hmac,
)
from monika.core.config.strategy_profiles import StrategyProfileService
from monika.core.container import get_container
from monika.domain.ports.mission_store_port import (
    ExperimentTrialRecord,
    MissionApprovalRecord,
    MissionArchetype,
    MissionBudgetPolicy,
    MissionRecord,
    MissionStatus,
    MissionWaveRecord,
)
from monika.domain.risk._approval_models import configure_mandate_secret
from monika.interfaces.dashboard.routes import config as config_mod
from monika.interfaces.dashboard.routes import config_profiles as profiles_mod
from monika.interfaces.dashboard.routes import missions as missions_mod


def _make_app(authenticated: bool = True) -> FastAPI:
    app = FastAPI()

    @app.middleware("http")
    async def _inject_owner(request: Any, call_next: Any) -> Any:
        request.state.authenticated = authenticated
        request.state.principal_id = "owner" if authenticated else None
        return await call_next(request)

    app.include_router(missions_mod.missions_router)
    app.include_router(config_mod.config_router)
    return app


def _make_cert(
    profile_id: str, secret: bytes, *, all_passed: bool = True, tamper: bool = False
) -> StatisticalCertification:
    cert = StatisticalCertification(
        verified_run_id="run_unit_001",
        dataset_hash="b" * 32,
        n_trials_total=100,
        n_effective_trials=50,
        holdout_peeks=1,
        is_pf=2.4,
        oos_pf=2.2,
        oos_pf_lcb_95=1.45,
        dsr=0.97,
        fdr_q_value=0.02,
        cscv_pbo=0.18,
        jackknife_trimmed_pf=1.35,
        stressed_2x_pf=1.40,
        plateau_min_pf=1.30,
        oos_first_half_pf=1.50,
        oos_second_half_pf=1.60,
        max_single_symbol_share=0.45,
        mc_var95_dd=8.0,
        mc_var99_dd=11.0,
        risk_of_ruin_prob=0.002,
        oos_weeks=20,
        oos_trades=180,
        oos_trades_per_week=11.0,
        profitable_weeks_pct=70.0,
        worst_week_pnl_pct=-2.5,
        max_consecutive_losing_weeks=2,
        all_8_gates_passed=all_passed,
        certification_hmac="0" * 64,
        strategy_code_hashes={"custom_strat_1": "a" * 64},
    )
    sig = compute_certification_hmac(profile_id, cert, secret)
    if tamper:
        sig = ("f" if sig[0] != "f" else "0") + sig[1:]
    return cert.model_copy(update={"certification_hmac": sig})


def _make_custom_spec(profile_id: str, secret: bytes, *, tamper: bool = False) -> CustomStrategyProfileSpec:
    cert = _make_cert(profile_id, secret, tamper=tamper)
    return CustomStrategyProfileSpec(
        profile_id=profile_id,
        label="Custom Alpha",
        short_name="CAlpha",
        description="Custom certified profile",
        decision_mode="quant_profile",
        expected_trades_per_year="500",
        expected_win_rate_pct="65%",
        expected_cagr_pct="180%",
        expected_max_dd_pct="12%",
        risk={"risk_percent_per_trade": 1.25},
        strategies={"custom_strat_1": {"enabled": True}},
        asset_universe=["XAUUSD"],
        custom_strategy_ids=["custom_strat_1"],
        statistical_certification=cert,
    )


class _InMemoryMissionStore:
    def __init__(self) -> None:
        self.missions: Dict[str, MissionRecord] = {}
        self.waves: Dict[str, List[MissionWaveRecord]] = {}
        self.pareto: Dict[str, List[ExperimentTrialRecord]] = {}
        self.approvals: Dict[str, MissionApprovalRecord] = {}
        self.steering: List[tuple[str, str, str]] = []

    async def create_mission(self, record: MissionRecord) -> MissionRecord:
        self.missions[record.mission_id] = record
        return record

    async def get_mission(self, mission_id: str) -> MissionRecord | None:
        return self.missions.get(mission_id)

    async def find_active_by_goal_hash(self, goal_hash: str) -> MissionRecord | None:
        return None

    async def list_missions(self, *, statuses: Any = None, limit: int = 25) -> List[MissionRecord]:
        items = list(self.missions.values())
        if statuses:
            allowed = {s.value if isinstance(s, MissionStatus) else str(s) for s in statuses}
            items = [m for m in items if m.status.value in allowed]
        return items[:limit]

    async def list_recoverable_missions(self) -> List[MissionRecord]:
        return []

    async def update_mission_state(self, mission_id: str, **kwargs: Any) -> MissionRecord | None:
        rec = self.missions.get(mission_id)
        if rec is None:
            return None
        if kwargs.get("status") is not None:
            rec.status = kwargs["status"]
        return rec

    async def extend_mission_budget(self, mission_id: str, **kwargs: Any) -> MissionRecord | None:
        rec = self.missions.get(mission_id)
        if rec is None:
            return None
        rec.budget = replace(
            rec.budget,
            max_waves=rec.budget.max_waves + int(kwargs.get("extra_waves", 0)),
        )
        return rec

    async def record_wave(self, wave: MissionWaveRecord) -> None:
        self.waves.setdefault(wave.mission_id, []).append(wave)

    async def list_waves(self, mission_id: str, *, limit: int = 50) -> List[MissionWaveRecord]:
        return list(self.waves.get(mission_id, []))[:limit]

    async def record_experiment(self, trial: ExperimentTrialRecord) -> tuple[bool, int]:
        return True, 1

    async def list_experiments(
        self, mission_id: str, *, stage: str | None = None, limit: int = 50
    ) -> List[ExperimentTrialRecord]:
        return []

    async def list_pareto_frontier(self, mission_id: str, *, limit: int = 5) -> List[ExperimentTrialRecord]:
        return list(self.pareto.get(mission_id, []))[:limit]

    async def increment_holdout_audits(self, mission_id: str) -> tuple[bool, int, int]:
        return True, 0, 5

    async def add_steering_event(self, mission_id: str, instruction: str, *, actor: str = "operator") -> int:
        self.steering.append((mission_id, instruction, actor))
        return len(self.steering)

    async def pop_pending_steering_events(self, mission_id: str) -> List[Any]:
        return []

    async def create_approval(self, approval: MissionApprovalRecord) -> MissionApprovalRecord:
        self.approvals[approval.approval_id] = approval
        return approval

    async def get_approval(self, approval_id: str) -> MissionApprovalRecord | None:
        return self.approvals.get(approval_id)

    async def list_pending_approvals(self, mission_id: str | None = None) -> List[MissionApprovalRecord]:
        return [
            a
            for a in self.approvals.values()
            if a.status == "PENDING" and (mission_id is None or a.mission_id == mission_id)
        ]

    async def resolve_approval(
        self, approval_id: str, *, status: str, resolved_by: str, resolution_note: str = ""
    ) -> MissionApprovalRecord | None:
        app = self.approvals.get(approval_id)
        if app is None:
            return None
        app.status = status
        app.resolved_by = resolved_by
        app.resolution_note = resolution_note
        return app


@pytest.fixture
def mission_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    clear_autonomous_mission_service()
    store = _InMemoryMissionStore()
    get_container().register("mission_store_port", store)

    runner = SimpleNamespace(
        push_steering=AsyncMock(side_effect=store.add_steering_event),
        run_mission=AsyncMock(return_value=None),
    )
    svc = AutonomousMissionService(store=store, runner=runner)  # type: ignore[arg-type]
    monkeypatch.setattr(missions_mod, "get_autonomous_mission_service", lambda: svc)
    monkeypatch.setattr(missions_mod, "broadcast_live_event", AsyncMock())
    monkeypatch.setattr(profiles_mod, "broadcast_live_event", AsyncMock())
    monkeypatch.setattr(DashboardQueryService, "record_activity", AsyncMock())

    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text(
        "trading:\n  strategy_profile: penta_multi_asset\n  decision_mode: ai_only\n  paper_trading:\n    enabled: true\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config_mod, "_resolve_settings_path", lambda: str(settings_file))
    monkeypatch.setattr(config_mod, "reload_runtime_components", lambda settings, container=None: True)

    secret = b"unit-test-mandate-secret-32-bytes!"
    configure_mandate_secret(secret)

    yield SimpleNamespace(
        store=store,
        svc=svc,
        settings_file=settings_file,
        secret=secret,
        tmp_path=tmp_path,
    )
    clear_autonomous_mission_service()


def test_missions_rbac_and_lifecycle_endpoints(mission_env: SimpleNamespace) -> None:
    store: _InMemoryMissionStore = mission_env.store
    rec = MissionRecord(
        mission_id="msn_001",
        goal="Discover XAUUSD strategy",
        goal_hash="abc123",
        archetype=MissionArchetype.STRATEGY_DISCOVERY,
        status=MissionStatus.RUNNING,
        origin_channel="dashboard",
        origin_chat_id="default",
        budget=MissionBudgetPolicy(max_holdout_audits=5),
        holdout_audit_count=2,
        deliverable_paths=["", "/", "../..", "reports/final\\summary.md"],
    )
    store.missions[rec.mission_id] = rec
    store.waves[rec.mission_id] = [
        MissionWaveRecord(mission_id=rec.mission_id, wave_number=1, status="COMPLETED", summary="ok")
    ]
    store.pareto[rec.mission_id] = [
        ExperimentTrialRecord(
            mission_id=rec.mission_id,
            wave_number=1,
            param_hash="ph1",
            stage="explore",
            strategy_ids=["s1"],
            symbols=["XAUUSD"],
            timeframe="H1",
            score=1.5,
        )
    ]

    unauth_client = TestClient(_make_app(False))
    assert unauth_client.post(f"/api/v1/missions/{rec.mission_id}/pause").status_code == 401

    admin_client = TestClient(_make_app())

    # List missions: all, blank status, valid status, invalid status
    assert admin_client.get("/api/v1/missions").json()["count"] == 1
    assert admin_client.get("/api/v1/missions?status=%20").json()["count"] == 1
    assert admin_client.get("/api/v1/missions?status=RUNNING").json()["count"] == 1
    assert admin_client.get("/api/v1/missions?status=PAUSED").json()["count"] == 0
    assert admin_client.get("/api/v1/missions?status=INVALID_STAT").status_code == 422

    # Detail: 404 and 200
    assert admin_client.get("/api/v1/missions/missing").status_code == 404
    detail = admin_client.get(f"/api/v1/missions/{rec.mission_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["remaining_holdout_audits"] == 3
    assert len(body["waves"]) == 1
    assert len(body["pareto_frontier"]) == 1
    assert body["deliverables"] == [{"name": "summary.md", "path": "reports/final/summary.md", "extension": ".md"}]

    # Deliverables: 404 and 200
    assert admin_client.get("/api/v1/missions/missing/deliverables").status_code == 404
    deliv = admin_client.get(f"/api/v1/missions/{rec.mission_id}/deliverables")
    assert deliv.status_code == 200
    assert deliv.json()["count"] == 1

    # Steer: blank (422), missing (404), happy (200)
    assert admin_client.post(f"/api/v1/missions/{rec.mission_id}/steer", json={"instruction": "   "}).status_code == 422
    assert admin_client.post("/api/v1/missions/missing/steer", json={"instruction": "focus gold"}).status_code == 404
    steer_ok = admin_client.post(f"/api/v1/missions/{rec.mission_id}/steer", json={"instruction": "focus gold"})
    assert steer_ok.status_code == 200
    assert steer_ok.json()["event_id"] == 1

    # Pause, Resume, Extend, Cancel: 404 & 200
    for action, payload in [("pause", None), ("resume", None), ("extend", {"extra_waves": 5}), ("cancel", None)]:
        assert admin_client.post(f"/api/v1/missions/missing/{action}", json=payload).status_code == 404
        res = admin_client.post(f"/api/v1/missions/{rec.mission_id}/{action}", json=payload)
        assert res.status_code == 200
        assert res.json()["mission_id"] == rec.mission_id


def test_mission_approve_and_reject_profile_branches(
    mission_env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    store: _InMemoryMissionStore = mission_env.store
    rec = MissionRecord(
        mission_id="msn_002",
        goal="Custom profile",
        goal_hash="def456",
        archetype=MissionArchetype.STRATEGY_DISCOVERY,
        status=MissionStatus.AWAITING_APPROVAL,
        origin_channel="dashboard",
        origin_chat_id="default",
    )
    store.missions[rec.mission_id] = rec
    admin_client = TestClient(_make_app())

    # Not found / wrong mission / non-pending
    assert (
        admin_client.post("/api/v1/missions/msn_002/approve-profile", json={"approval_id": "nope"}).status_code == 404
    )
    assert admin_client.post("/api/v1/missions/msn_002/reject-profile", json={"approval_id": "nope"}).status_code == 404

    store.approvals["app_wrong"] = MissionApprovalRecord(
        approval_id="app_wrong",
        mission_id="other_mission",
        action_type="activate_strategy_profile",
        profile_id="penta_multi_asset",
        target_mode="PAPER",
        status="PENDING",
    )
    assert (
        admin_client.post("/api/v1/missions/msn_002/approve-profile", json={"approval_id": "app_wrong"}).status_code
        == 404
    )
    assert (
        admin_client.post("/api/v1/missions/msn_002/reject-profile", json={"approval_id": "app_wrong"}).status_code
        == 404
    )

    store.approvals["app_done"] = MissionApprovalRecord(
        approval_id="app_done",
        mission_id="msn_002",
        action_type="activate_strategy_profile",
        profile_id="penta_multi_asset",
        target_mode="PAPER",
        status="APPROVED",
    )
    assert (
        admin_client.post("/api/v1/missions/msn_002/approve-profile", json={"approval_id": "app_done"}).status_code
        == 422
    )
    assert (
        admin_client.post("/api/v1/missions/msn_002/reject-profile", json={"approval_id": "app_done"}).status_code
        == 422
    )

    # Reject happy path
    store.approvals["app_rej"] = MissionApprovalRecord(
        approval_id="app_rej",
        mission_id="msn_002",
        action_type="activate_strategy_profile",
        profile_id="penta_multi_asset",
        target_mode="PAPER",
        status="PENDING",
    )
    rej_res = admin_client.post(
        "/api/v1/missions/msn_002/reject-profile", json={"approval_id": "app_rej", "note": "no"}
    )
    assert rej_res.status_code == 200
    assert rej_res.json()["approval_status"] == "REJECTED"

    # Unknown profile in approve
    store.approvals["app_unknown_prof"] = MissionApprovalRecord(
        approval_id="app_unknown_prof",
        mission_id="msn_002",
        action_type="activate_strategy_profile",
        profile_id="nonexistent_profile_xyz",
        target_mode="PAPER",
        status="PENDING",
    )
    assert (
        admin_client.post(
            "/api/v1/missions/msn_002/approve-profile", json={"approval_id": "app_unknown_prof"}
        ).status_code
        == 422
    )

    # Custom profile missing on disk
    custom_spec = _make_custom_spec("custom_alpha", mission_env.secret)
    fake_profile = SimpleNamespace(
        profile_id="custom_alpha",
        is_custom=True,
        asset_universe=[],
        custom_strategy_ids=["custom_strat_1"],
    )
    monkeypatch.setattr(StrategyProfileService, "get_profile", classmethod(lambda cls, pid: fake_profile))
    monkeypatch.setattr(missions_mod, "load_custom_profiles", lambda: {})
    store.approvals["app_cust_missing"] = MissionApprovalRecord(
        approval_id="app_cust_missing",
        mission_id="msn_002",
        action_type="activate_strategy_profile",
        profile_id="custom_alpha",
        target_mode="PAPER",
        status="PENDING",
    )
    assert (
        admin_client.post(
            "/api/v1/missions/msn_002/approve-profile", json={"approval_id": "app_cust_missing"}
        ).status_code
        == 422
    )

    # Custom profile tampered HMAC -> 422 fail-closed
    tampered_spec = _make_custom_spec("custom_alpha", mission_env.secret, tamper=True)
    monkeypatch.setattr(missions_mod, "load_custom_profiles", lambda: {"custom_alpha": tampered_spec})
    assert (
        admin_client.post(
            "/api/v1/missions/msn_002/approve-profile", json={"approval_id": "app_cust_missing"}
        ).status_code
        == 422
    )

    # Valid custom profile in Paper mode -> seeds EvidenceStore & StrategyDecayMonitor
    monkeypatch.setattr(missions_mod, "load_custom_profiles", lambda: {"custom_alpha": custom_spec})
    seeded: List[tuple[str, bool]] = []
    recorded_ev: List[Dict[str, Any]] = []
    decay_stub = SimpleNamespace(
        seed_certified_strategy=lambda sid, live_certified=False: seeded.append((sid, live_certified))
    )
    ev_stub = SimpleNamespace(record_evidence=lambda **kw: recorded_ev.append(kw))
    monkeypatch.setattr(StrategyDecayMonitor, "get_instance", classmethod(lambda cls: decay_stub))
    monkeypatch.setattr(missions_mod, "get_default_evidence_store", lambda: ev_stub)
    monkeypatch.setattr(
        StrategyProfileService,
        "apply_profile",
        classmethod(lambda cls, pid, **kw: mission_env.settings_file),
    )

    ok_paper = admin_client.post("/api/v1/missions/msn_002/approve-profile", json={"approval_id": "app_cust_missing"})
    assert ok_paper.status_code == 200
    assert seeded == [("custom_strat_1", False)]
    assert len(recorded_ev) == 1

    # Live mode: FR-5.3 blocked -> 422; FR-5.3 passed -> 200 with live_certified=True & ev_store=None branch
    mission_env.settings_file.write_text(
        "trading:\n  strategy_profile: penta_multi_asset\n  paper_trading:\n    enabled: false\n",
        encoding="utf-8",
    )
    store.approvals["app_live"] = MissionApprovalRecord(
        approval_id="app_live",
        mission_id="msn_002",
        action_type="activate_strategy_profile",
        profile_id="custom_alpha",
        target_mode="LIVE",
        status="PENDING",
    )
    monkeypatch.setattr(
        ConfigManagementService,
        "check_paper_graduation",
        AsyncMock(return_value=PaperGraduationStatus(False, 5, 30, 40.0, 50.0, "Blocked")),
    )
    assert (
        admin_client.post("/api/v1/missions/msn_002/approve-profile", json={"approval_id": "app_live"}).status_code
        == 422
    )

    monkeypatch.setattr(
        ConfigManagementService,
        "check_paper_graduation",
        AsyncMock(return_value=PaperGraduationStatus(True, 40, 30, 65.0, 50.0, "OK")),
    )
    monkeypatch.setattr(missions_mod, "get_default_evidence_store", lambda: None)
    seeded.clear()
    ok_live = admin_client.post("/api/v1/missions/msn_002/approve-profile", json={"approval_id": "app_live"})
    assert ok_live.status_code == 200
    assert seeded == [("custom_strat_1", True)]

    # Built-in profile with missing settings file before apply_profile creates it
    mission_env.settings_file.unlink()
    builtin_fake = SimpleNamespace(
        profile_id="penta_multi_asset",
        is_custom=False,
        asset_universe=["XAUUSD"],
        custom_strategy_ids=[],
        risk={},
    )
    monkeypatch.setattr(StrategyProfileService, "get_profile", classmethod(lambda cls, pid: builtin_fake))

    def _apply_and_create(cls: Any, pid: str, **kw: Any) -> Path:
        mission_env.settings_file.write_text("trading:\n  strategy_profile: penta_multi_asset\n", encoding="utf-8")
        return mission_env.settings_file

    monkeypatch.setattr(StrategyProfileService, "apply_profile", classmethod(_apply_and_create))
    store.approvals["app_builtin"] = MissionApprovalRecord(
        approval_id="app_builtin",
        mission_id="msn_002",
        action_type="activate_strategy_profile",
        profile_id="penta_multi_asset",
        target_mode="PAPER",
        status="PENDING",
    )
    assert (
        admin_client.post("/api/v1/missions/msn_002/approve-profile", json={"approval_id": "app_builtin"}).status_code
        == 200
    )

    # Rollback action_type: error (422) and success (200)
    store.approvals["app_rb"] = MissionApprovalRecord(
        approval_id="app_rb",
        mission_id="msn_002",
        action_type="rollback_strategy_profile",
        profile_id="penta_multi_asset",
        target_mode="PAPER",
        status="PENDING",
    )
    monkeypatch.setattr(
        StrategyProfileService,
        "rollback_previous_profile",
        classmethod(lambda cls, **kw: (_ for _ in ()).throw(ValueError("no prev"))),
    )
    assert (
        admin_client.post("/api/v1/missions/msn_002/approve-profile", json={"approval_id": "app_rb"}).status_code == 422
    )

    mission_env.settings_file.write_text("trading:\n  strategy_profile: penta_multi_asset\n", encoding="utf-8")
    monkeypatch.setattr(
        StrategyProfileService,
        "rollback_previous_profile",
        classmethod(lambda cls, **kw: ("penta_multi_asset", mission_env.settings_file)),
    )
    rb_ok = admin_client.post("/api/v1/missions/msn_002/approve-profile", json={"approval_id": "app_rb"})
    assert rb_ok.status_code == 200
    assert rb_ok.json()["approval_status"] == "APPROVED"


def test_config_profiles_list_select_toggle_and_rollback(
    mission_env: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin_client = TestClient(_make_app())

    # _read_text_sync helper
    assert "penta_multi_asset" in profiles_mod._read_text_sync(str(mission_env.settings_file))

    # list_strategy_profiles with custom profile + missing file fallback + load_settings error fallback
    custom_spec = _make_custom_spec("custom_alpha", mission_env.secret)
    monkeypatch.setattr(
        "monika.core.config.custom_strategy_profiles.load_custom_profiles", lambda: {"custom_alpha": custom_spec}
    )
    custom_p = SimpleNamespace(
        profile_id="custom_alpha",
        label="Custom",
        short_name="C",
        description="desc",
        decision_mode="quant_profile",
        ai_engine="classic_confluence",
        expected_trades_per_year="500",
        expected_win_rate_pct="65%",
        expected_cagr_pct="180%",
        expected_max_dd_pct="12%",
        risk={},
        asset_universe=["XAUUSD"],
        strategies={},
        aliases=(),
        auto_execute_min_confluence=None,
        is_custom=True,
        custom_strategy_ids=("custom_strat_1",),
    )
    builtin_p = SimpleNamespace(
        profile_id="penta_multi_asset",
        label="Monika Penta",
        short_name="Penta",
        description="desc",
        decision_mode="hybrid",
        expected_trades_per_year="400",
        expected_win_rate_pct="76%",
        expected_cagr_pct="200%",
        expected_max_dd_pct="10%",
        risk={},
        asset_universe=["XAUUSD"],
        strategies={},
        aliases=("default",),
        auto_execute_min_confluence=14,
        is_custom=False,
    )
    monkeypatch.setattr(StrategyProfileService, "list_profiles", classmethod(lambda cls: [custom_p, builtin_p]))

    res_list = admin_client.get("/api/v1/config/strategy-profiles")
    assert res_list.status_code == 200
    assert len(res_list.json()["profiles"]) == 2
    assert res_list.json()["profiles"][0]["statistical_certification"] is not None

    # Fallback when file missing and when load_settings raises
    mission_env.settings_file.write_text("trading: [invalid", encoding="utf-8")
    assert admin_client.get("/api/v1/config/strategy-profiles").status_code == 200
    mission_env.settings_file.unlink()
    assert admin_client.get("/api/v1/config/strategy-profiles").status_code == 200

    # select_strategy_profile branches
    monkeypatch.setattr(StrategyProfileService, "get_profile", classmethod(lambda cls, pid: builtin_p))
    monkeypatch.setattr(
        StrategyProfileService,
        "apply_profile",
        classmethod(lambda cls, pid, **kw: mission_env.settings_file),
    )
    mission_env.settings_file.write_text(
        "trading:\n  strategy_profile: penta_multi_asset\n  previous_strategy_profile: penta_multi_asset\n",
        encoding="utf-8",
    )

    assert (
        admin_client.post(
            "/api/v1/config/strategy-profile", json={"profile_id": "penta_multi_asset", "decision_mode": "bad"}
        ).status_code
        == 422
    )
    assert (
        admin_client.post(
            "/api/v1/config/strategy-profile",
            json={"profile_id": "penta_multi_asset", "decision_mode": "quant_profile", "clear_max_risk_usd_cap": True},
        ).status_code
        == 200
    )
    assert (
        admin_client.post(
            "/api/v1/config/strategy-profile",
            json={"profile_id": "penta_multi_asset", "decision_mode": "hybrid", "max_risk_amount_usd": 5.0},
        ).status_code
        == 422
    )
    assert (
        admin_client.post(
            "/api/v1/config/strategy-profile",
            json={"profile_id": "penta_multi_asset", "decision_mode": "ai_only", "max_risk_amount_usd": 50.0},
        ).status_code
        == 200
    )

    monkeypatch.setattr(
        StrategyProfileService,
        "get_profile",
        classmethod(lambda cls, pid: (_ for _ in ()).throw(ValueError("bad pid"))),
    )
    assert admin_client.post("/api/v1/config/strategy-profile", json={"profile_id": "nope"}).status_code == 422

    monkeypatch.setattr(StrategyProfileService, "get_profile", classmethod(lambda cls, pid: builtin_p))
    monkeypatch.setattr(
        StrategyProfileService,
        "apply_profile",
        classmethod(lambda cls, pid, **kw: (_ for _ in ()).throw(RuntimeError("disk full"))),
    )
    assert (
        admin_client.post("/api/v1/config/strategy-profile", json={"profile_id": "penta_multi_asset"}).status_code
        == 422
    )

    # toggle_strategy_state branches (blank, missing file, non-dict yaml, existing file, write error)
    assert (
        admin_client.post("/api/v1/config/strategy-toggle", json={"strategy_id": "  ", "enabled": True}).status_code
        == 422
    )

    mission_env.settings_file.unlink()
    assert (
        admin_client.post(
            "/api/v1/config/strategy-toggle", json={"strategy_id": "connors_rsi2_equity", "enabled": True}
        ).status_code
        == 200
    )

    mission_env.settings_file.write_text("- not_a_dict\n", encoding="utf-8")
    assert (
        admin_client.post(
            "/api/v1/config/strategy-toggle", json={"strategy_id": "connors_rsi2_equity", "enabled": False}
        ).status_code
        == 200
    )

    assert (
        admin_client.post(
            "/api/v1/config/strategy-toggle", json={"strategy_id": "connors_rsi2_equity", "enabled": True}
        ).status_code
        == 200
    )

    monkeypatch.setattr(
        profiles_mod, "_toggle_strategy_write_sync", lambda *a: (_ for _ in ()).throw(ValueError("invalid"))
    )
    assert (
        admin_client.post(
            "/api/v1/config/strategy-toggle", json={"strategy_id": "connors_rsi2_equity", "enabled": False}
        ).status_code
        == 422
    )

    # rollback_strategy_profile branches (422 and 200)
    monkeypatch.setattr(
        StrategyProfileService,
        "rollback_previous_profile",
        classmethod(lambda cls, **kw: (_ for _ in ()).throw(ValueError("no previous profile"))),
    )
    assert admin_client.post("/api/v1/config/strategy-profile/rollback").status_code == 422

    mission_env.settings_file.write_text(
        "trading:\n  strategy_profile: penta_multi_asset\n  previous_strategy_profile: penta_multi_asset\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(
        StrategyProfileService,
        "rollback_previous_profile",
        classmethod(lambda cls, **kw: ("penta_multi_asset", mission_env.settings_file)),
    )
    rb_res = admin_client.post("/api/v1/config/strategy-profile/rollback")
    assert rb_res.status_code == 200
    assert rb_res.json()["rolled_back_to"] == "penta_multi_asset"
    assert rb_res.json()["previous_profile"] == "penta_multi_asset"
