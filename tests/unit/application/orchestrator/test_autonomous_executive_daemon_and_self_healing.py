"""Comprehensive Phase 3 tests for Executive Reporting, Self-Healing 6-Lock Vault, Daemon, and Wiring."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.application.analysis.strategies.decay_monitor import DecayState, StrategyDecayMonitor
from monika.application.bootstrap import ensure_infra_ports_registered
from monika.application.orchestrator._executive_wiring import (
    get_autonomous_daemon,
    get_executive_reporting_service,
    get_self_healing_engine,
    reset_executive_wiring_singletons,
    start_executive_orchestration,
    stop_executive_orchestration,
)
from monika.application.orchestrator.autonomous_executive_daemon import (
    LEADER_LEASE_KEY,
    AutonomousExecutiveDaemon,
    _parse_iso_dt,
)
from monika.application.orchestrator.autonomous_self_healing import AutonomousSelfHealingEngine
from monika.application.orchestrator.executive_reporting_service import (
    ExecutiveReportingService,
    is_in_quiet_hours,
)
from monika.application.services.agent_interrupt_registry import get_agent_interrupt_registry
from monika.application.services.agent_memory_service import AgentMemoryService
from monika.application.services.executive_feedback_evaluator import reset_executive_feedback_evaluator
from monika.application.services.role_activity_bridge import reset_role_activity_bridge
from monika.core.config.custom_strategy_profiles import (
    CustomStrategyProfileSpec,
    StatisticalCertification,
    compute_certification_hmac,
)
from monika.core.container import get_container
from monika.core.primitives.event_bus import AutonomousIncidentEvent, EventBus
from monika.domain.ports.agent_chat_store_port import AgentChatStorePort
from monika.domain.ports.agent_runtime_ops_port import AgentRuntimeOpsPort
from monika.domain.ports.notifier import NotifierPort, register_notifier_factory
from monika.domain.ports.orchestrator_store_port import OrchestratorStorePort
from monika.domain.ports.settings_vault_port import SettingsRuntimeOpsPort
from monika.domain.risk._approval_models import _resolve_mandate_secret
from monika.infrastructure.database.models import Base
from monika.infrastructure.database.repositories.agent_workspace_repositories import (
    SqlAlchemyAgentMemoryRepository,
    SqlAlchemyAgentRoomRepository,
)
from monika.infrastructure.database.repositories.orchestration_repository import SqlAlchemyOrchestrationRepository


def _build_signed_custom_profile(
    *,
    profile_id: str = "alpha_paper_v1",
    strategy_id: str = "strat_alpha_paper",
    min_rr_ratio: float = 1.65,
    code_hash: str | None = None,
) -> tuple[CustomStrategyProfileSpec, str]:
    active_sec, _, key_id = _resolve_mandate_secret()
    digest = code_hash or hashlib.sha256(b"alpha_paper_strategy_source").hexdigest()
    cert_fields: dict[str, Any] = {
        "verified_run_id": "run_verified_01",
        "mission_id": "m_alpha_01",
        "key_id": key_id,
        "strategy_code_hashes": {strategy_id: digest},
        "dataset_hash": "d" * 32,
        "data_source": "mt5_local_db",
        "n_trials_total": 10,
        "n_effective_trials": 4,
        "holdout_peeks": 1,
        "is_pf": 1.9,
        "oos_pf": 1.65,
        "oos_pf_lcb_95": 1.42,
        "dsr": 0.96,
        "fdr_q_value": 0.01,
        "cscv_pbo": 0.08,
        "jackknife_trimmed_pf": 1.55,
        "stressed_2x_pf": 1.38,
        "plateau_min_pf": 1.32,
        "oos_first_half_pf": 1.55,
        "oos_second_half_pf": 1.62,
        "max_single_symbol_share": 0.4,
        "mc_var95_dd": 4.2,
        "mc_var99_dd": 6.8,
        "risk_of_ruin_prob": 0.002,
        "oos_weeks": 24,
        "oos_trades": 96,
        "oos_trades_per_week": 4.0,
        "profitable_weeks_pct": 72.0,
        "worst_week_pnl_pct": -2.1,
        "max_consecutive_losing_weeks": 2,
        "all_8_gates_passed": True,
        "scorecard_lines_id": ["All 8 gates verified"],
    }
    hmac_hex = compute_certification_hmac(profile_id, cert_fields, active_sec)
    cert = StatisticalCertification(**cert_fields, certification_hmac=hmac_hex)
    spec = CustomStrategyProfileSpec(
        profile_id=profile_id,
        label="Alpha Paper V1",
        short_name="AlphaV1",
        description="Certified custom quant profile for paper testing.",
        decision_mode="quant_profile",
        ai_engine="classic_confluence",
        expected_trades_per_year="180",
        expected_win_rate_pct="58%",
        expected_cagr_pct="24%",
        expected_max_dd_pct="6%",
        risk={
            "risk_percent_per_trade": 0.8,
            "max_daily_drawdown_percent": 3.5,
            "max_weekly_drawdown_percent": 7.0,
            "min_rr_ratio": min_rr_ratio,
        },
        strategies={strategy_id: {"enabled": True}},
        custom_strategy_ids=[strategy_id],
        asset_universe=["EURUSD", "XAUUSD"],
        statistical_certification=cert,
    )
    return spec, digest


@pytest.mark.asyncio
async def test_executive_reporting_management_by_exception_and_digest(tmp_path: Path) -> None:
    assert is_in_quiet_hours("") is False
    assert is_in_quiet_hours("invalid") is False
    assert is_in_quiet_hours("2200-06:00") is False
    assert is_in_quiet_hours("aa:bb-06:00") is False
    assert is_in_quiet_hours("25:00-06:00") is False
    assert is_in_quiet_hours("06:00-06:00") is False
    assert is_in_quiet_hours("09:00-17:00", datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)) is True
    assert is_in_quiet_hours("09:00-17:00", datetime(2026, 12, 18, 20, 0, tzinfo=timezone.utc)) is False
    assert is_in_quiet_hours("22:00-06:00", datetime(2026, 12, 18, 23, 30, tzinfo=timezone.utc)) is True
    assert is_in_quiet_hours("22:00-06:00", datetime(2026, 12, 18, 14, 0, tzinfo=timezone.utc)) is False

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'reporting.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    @asynccontextmanager
    async def _tx() -> Any:
        async with maker() as s:
            yield s

    c = get_container()
    ensure_infra_ports_registered()
    prev_ports = {k: c.get(k) for k in ("orchestration_store", "agent_room_store", "agent_runtime_ops_port")}
    prev_notifier_factory = None
    try:
        from monika.domain.ports import notifier as notifier_mod

        prev_notifier_factory = notifier_mod._NOTIFIER_FACTORY
        c.pop_singleton("orchestration_store")
        c.pop_singleton("agent_room_store")
        c.pop_singleton("agent_runtime_ops_port")
        register_notifier_factory(None)

        mono_now = [1000.0]
        svc = ExecutiveReportingService(
            settings={
                "autonomous_orchestrator": {
                    "quiet_hours_utc": "22:00-06:00",
                    "digest_schedule_utc_hours": [7, 19],
                }
            },
            p1_dedup_seconds=1800.0,
            clock_fn=lambda: mono_now[0],
            session_factory=_tx,
        )
        svc.configure(settings=None)
        svc.configure(
            settings={
                "autonomous_orchestrator": {
                    "quiet_hours_utc": "22:00-06:00",
                    "digest_schedule_utc_hours": [7, 19],
                }
            }
        )

        # Without orchestration_store or notifier -> P0 & briefing succeed cleanly
        brief_bare = await svc.build_executive_briefing()
        assert brief_bare["open_incidents_count"] == 0
        p0_no_notifier = await svc.dispatch_alert(
            severity="P0", fingerprint="no_notif", title="No notif", summary="Check None path"
        )
        assert p0_no_notifier["action"] == "sent_p0" and p0_no_notifier["delivered"] is False

        # No notifier registered -> still succeeds cleanly without blocking
        p0_no_notif = await svc.dispatch_alert(
            severity="unknown_sev",  # coerced to P2
            fingerprint="p2_1",
            title="Routine note",
            summary="Normalized to P2",
        )
        assert p0_no_notif["action"] == "queued_digest"

        # Register failing ops port -> fallback to get_notifier() mock
        fake_notifier = MagicMock(spec=NotifierPort)
        fake_notifier.send_critical = AsyncMock()
        fake_notifier.send_warning = AsyncMock()
        fake_notifier.send_info = AsyncMock()
        register_notifier_factory(lambda: fake_notifier)

        bad_ops = MagicMock(spec=AgentRuntimeOpsPort)
        bad_ops.create_notifier.side_effect = RuntimeError("ops unavailable")
        c.register("agent_runtime_ops_port", bad_ops)

        # P0 pierces quiet hours
        p0 = await svc.dispatch_alert(
            severity="P0",
            fingerprint="kill_trip",
            title="Critical Alert",
            summary="Kill switch triggered",
            now_utc=datetime(2026, 12, 18, 23, 0, tzinfo=timezone.utc),
        )
        assert p0["action"] == "sent_p0" and p0["delivered"] is True
        fake_notifier.send_critical.assert_awaited_once()

        # P1 quiet hours queue, then awake dispatch + dedup suppression
        p1_q = await svc.dispatch_alert(
            severity="P1",
            fingerprint="p1_fp",
            title="Quiet Alert",
            summary="Queued at night",
            now_utc=datetime(2026, 12, 18, 23, 15, tzinfo=timezone.utc),
        )
        assert p1_q["action"] == "queued_quiet_hours"

        # Ops port working now + room store active (including error-tolerant room post)
        good_ops = MagicMock(spec=AgentRuntimeOpsPort)
        good_ops.create_notifier.return_value = fake_notifier
        c.register("agent_runtime_ops_port", good_ops)
        room_repo = SqlAlchemyAgentRoomRepository()
        orch_repo = SqlAlchemyOrchestrationRepository()
        c.register("agent_room_store", room_repo)
        c.register("orchestration_store", orch_repo)

        p1_sent = await svc.dispatch_alert(
            severity="P1",
            fingerprint="p1_fp",
            title="Day Alert",
            summary="Sent once",
            now_utc=datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc),
        )
        assert p1_sent["action"] == "sent_p1" and p1_sent["delivered"] is True
        p1_dedup = await svc.dispatch_alert(
            severity="P1",
            fingerprint="p1_fp",
            title="Day Alert",
            summary="Dup",
            now_utc=datetime(2026, 12, 18, 12, 5, tzinfo=timezone.utc),
        )
        assert p1_dedup["action"] == "dedup_suppressed"

        # Test queue overflow (>100 items) & notifier failure swallow
        for idx in range(105):
            await svc.dispatch_alert(severity="P3", fingerprint=f"f{idx}", title=f"T{idx}", summary="S")
        fake_notifier.send_info.side_effect = RuntimeError("tg fail")
        with patch(
            "monika.application.services.agent_room_service.AgentRoomService.post_room_activity",
            new=AsyncMock(side_effect=RuntimeError("room fail")),
        ):
            res_out_sched = await svc.send_executive_digest(now_utc=datetime(2026, 12, 18, 11, 0, tzinfo=timezone.utc))
            assert res_out_sched == {"sent": False, "reason": "outside_schedule"}

            # Seed decaying strategy so build_executive_briefing reports it
            decay_mon = StrategyDecayMonitor.get_instance()
            h_dec = decay_mon.get_health("strat_decayed_brief")
            h_dec.state = DecayState.DECAYED

            for slot in range(50):
                svc._sent_digest_slots.add(f"old_{slot}")
            digest_ok = await svc.send_executive_digest(now_utc=datetime(2026, 12, 18, 7, 0, tzinfo=timezone.utc))
            assert digest_ok["sent"] is True and digest_ok["delivered"] is False
            assert "strat_decayed_brief" in digest_ok["briefing"]["decayed_strategies"]

            digest_dup = await svc.send_executive_digest(now_utc=datetime(2026, 12, 18, 7, 30, tzinfo=timezone.utc))
            assert digest_dup == {"sent": False, "reason": "already_sent_in_slot"}

            forced = await svc.send_executive_digest(
                now_utc=datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc), force=True
            )
            assert forced["sent"] is True and forced["queued_flushed"] == 0
    finally:
        register_notifier_factory(prev_notifier_factory)
        StrategyDecayMonitor.get_instance()._health_map.pop("strat_decayed_brief", None)
        for k, prev in prev_ports.items():
            if prev is not None:
                c.register(k, prev)
            else:
                c.pop_singleton(k)
        await engine.dispose()


@pytest.mark.asyncio
async def test_autonomous_self_healing_tiers_flap_and_6lock_vault(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'healing.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    @asynccontextmanager
    async def _tx() -> Any:
        async with maker() as s:
            yield s

    c = get_container()
    ensure_infra_ports_registered()
    prev_ports = {
        k: c.get(k)
        for k in (
            "orchestration_store",
            "orchestrator_store",
            "agent_memory_store",
            "agent_chat_store",
            "agent_room_store",
        )
    }
    try:
        orch_repo = SqlAlchemyOrchestrationRepository()
        mem_repo = SqlAlchemyAgentMemoryRepository()
        c.register("orchestration_store", orch_repo)
        c.register("agent_memory_store", mem_repo)
        c.register("agent_room_store", SqlAlchemyAgentRoomRepository())

        fake_orch_store = MagicMock(spec=OrchestratorStorePort)
        fake_orch_store.run_startup_repair_ledger.return_value = {"total_repairs": 2}
        c.register("orchestrator_store", fake_orch_store)

        fake_chat_store = MagicMock(spec=AgentChatStorePort)
        fake_chat_store.open_tx = _tx
        fake_chat_store.upsert_pending_action = AsyncMock()
        c.register("agent_chat_store", fake_chat_store)

        clock_t = [100.0]
        healing = AutonomousSelfHealingEngine(
            settings={
                "trading": {"paper_trading": {"enabled": True}},
                "autonomous_orchestrator": {"self_healing_tier1_enabled": True},
            },
            max_flaps_per_window=3,
            flap_window_seconds=1800.0,
            clock_fn=lambda: clock_t[0],
            session_factory=_tx,
        )

        # Tier 3 RiskGate -> FAIL CLOSED + P0
        res_t3 = await healing.remediate_incident(
            fingerprint="rg_anomaly",
            component="risk_gate",
            summary="Spread guard anomaly",
            tier=1,
        )
        assert res_t3["status"] == "fail_closed_escalated" and res_t3["tier"] == 3

        # Tier 0 WAL + stale interrupt (also leave one running interrupt untouched to exercise guard)
        cur_task = asyncio.current_task()
        assert cur_task is not None
        reg = get_agent_interrupt_registry()
        reg.register_running_task("news", cur_task)
        reg.request_interrupt("news", reason="still running", requested_by="test")
        reg.request_interrupt("macro", reason="stale", requested_by="test")
        res_t0 = await healing.remediate_incident(
            fingerprint="wal_fix",
            component="repair_ledger_stale_task",
            summary="WAL & interrupt cleanup",
            tier=0,
        )
        reg.unregister_running_task("news", cur_task)
        reg.clear_interrupt("news")
        assert res_t0["status"] == "remediated" and any("repair_ledger" in a for a in res_t0["actions"])
        healing.configure(settings=None)

        # Pre-DB Flap breaker: 3 remediations succeed, 4th trips; after window passes, old entries prune cleanly
        for i in range(3):
            ok = await healing.remediate_incident(
                fingerprint="flappy_fp",
                component="macro_feed",
                summary=f"Flap #{i}",
                tier=1,
            )
            assert ok["status"] == "remediated"
        tripped = await healing.remediate_incident(
            fingerprint="flappy_fp",
            component="macro_feed",
            summary="Flap #4",
            tier=1,
        )
        assert tripped["status"] == "flap_breaker_escalated"
        clock_t[0] += 2000.0
        recovered = await healing.remediate_incident(
            fingerprint="flappy_fp",
            component="macro_feed",
            summary="After cooldown",
            tier=1,
        )
        assert recovered["status"] == "remediated"

        # Tier 1 disabled escalates cleanly
        healing.configure(
            settings={
                "trading": {"paper_trading": {"enabled": True}},
                "autonomous_orchestrator": {"self_healing_tier1_enabled": False},
            }
        )
        t1_off = await healing.remediate_incident(
            fingerprint="t1_off", component="news_feed", summary="Disabled", tier=1
        )
        assert t1_off["status"] == "escalated"

        # Tier 2 isolated SubagentWorktree + WorkspaceSnapshot + HITL PendingAction
        ws_dir = tmp_path / "ws_tier2"
        ws_dir.mkdir()
        (ws_dir / "sample.py").write_text("x = 1\n", encoding="utf-8")
        res_t2 = await healing.remediate_incident(
            fingerprint="t2_code",
            component="code_mutation",
            summary="Fix module bug safely in isolated worktree",
            tier=2,
            base_dir=ws_dir,
        )
        assert res_t2["status"] == "staged_hitl" and res_t2["tier"] == 2
        assert Path(res_t2["worktree_dir"]).exists()
        fake_chat_store.upsert_pending_action.assert_awaited()

        # Check without orchestration_store / agent_chat_store cleanly returns None/False
        c.pop_singleton("orchestration_store")
        c.pop_singleton("agent_chat_store")
        assert await healing.check_strategy_decay_and_rollback() is None
        res_nostore = await healing.remediate_incident(
            fingerprint="no_store_fp", component="risk_gate", summary="Blocked without DB", tier=3
        )
        assert res_nostore["status"] == "fail_closed_escalated"
        c.register("orchestration_store", orch_repo)

        # 6-Lock Paper Strategy Vault tests
        live_settings = {"trading": {"paper_trading": {"enabled": False}}}
        lock1_live = await healing.auto_activate_paper_strategy(profile_id="alpha_paper_v1", settings=live_settings)
        assert lock1_live["activated"] is False and lock1_live["lock_failed"] == "lock1_paper_mode_required"

        paper_settings = {
            "trading": {"paper_trading": {"enabled": True}},
            "autonomous_orchestrator": {"paper_strategy_auto_activate_enabled": True},
        }
        healing.configure(settings=paper_settings)
        custom_path = tmp_path / "custom_profiles.json"
        custom_path.write_text(json.dumps({"profiles": {}}), encoding="utf-8")
        lock2 = await healing.auto_activate_paper_strategy(
            profile_id="missing_prof", settings=paper_settings, custom_profiles_path=custom_path
        )
        assert lock2["lock_failed"] == "lock2_custom_profile_not_found"

        # Invalid HMAC fails Lock 3
        bad_spec, good_digest = _build_signed_custom_profile(profile_id="bad_sig_v1")
        bad_dict = bad_spec.model_dump()
        bad_dict["statistical_certification"]["certification_hmac"] = "0" * 64
        custom_path.write_text(json.dumps({"profiles": {"bad_sig_v1": bad_dict}}), encoding="utf-8")
        lock3 = await healing.auto_activate_paper_strategy(
            profile_id="bad_sig_v1", settings=paper_settings, custom_profiles_path=custom_path
        )
        assert lock3["lock_failed"] == "lock3_certification_hmac"

        # Min R:R < 1.50 fails Lock 4
        low_rr_spec, _ = _build_signed_custom_profile(profile_id="low_rr_v1", min_rr_ratio=1.25)
        custom_path.write_text(json.dumps({"profiles": {"low_rr_v1": low_rr_spec.model_dump()}}), encoding="utf-8")
        lock4 = await healing.auto_activate_paper_strategy(
            profile_id="low_rr_v1", settings=paper_settings, custom_profiles_path=custom_path
        )
        assert lock4["lock_failed"] == "lock4_min_rr_floor"

        # Full 6-Lock Pass + StrategyDecayMonitor seed & auto-rollback
        ok_spec, ok_digest = _build_signed_custom_profile(
            profile_id="ok_paper_v1", strategy_id="strat_paper_vault", min_rr_ratio=1.70
        )
        custom_path.write_text(json.dumps({"profiles": {"ok_paper_v1": ok_spec.model_dump()}}), encoding="utf-8")
        target_yaml = tmp_path / "settings.yaml"
        target_yaml.write_text(
            "trading:\n  paper_trading:\n    enabled: true\n  strategy_profile: penta_multi_asset\n", encoding="utf-8"
        )
        with (
            patch(
                "monika.core.config.strategy_profiles.StrategyProfileService.apply_profile",
                return_value=target_yaml,
            ) as mock_apply,
            patch(
                "monika.core.config.strategy_profiles.StrategyProfileService.rollback_previous_profile",
                return_value=("penta_multi_asset", target_yaml),
            ) as mock_rollback,
        ):
            activated = await healing.auto_activate_paper_strategy(
                profile_id="ok_paper_v1",
                settings=paper_settings,
                custom_profiles_path=custom_path,
                target_settings_path=target_yaml,
                current_strategy_code_hashes={"strat_paper_vault": ok_digest},
            )
            assert activated["activated"] is True and activated["seeded_strategies"] == ["strat_paper_vault"]
            mock_apply.assert_called_once()
            _, kw = mock_apply.call_args
            assert kw["preserve_paper_trading"] is True
            assert kw["preserve_live_if_graduated"] is False
            assert kw["account_fr53_graduated"] is False

            # Healthy -> no rollback yet
            assert await healing.check_strategy_decay_and_rollback(target_settings_path=target_yaml) is None

            # Decay -> automatic rollback!
            decay_mon = StrategyDecayMonitor.get_instance()
            decay_mon.get_health("strat_paper_vault").state = DecayState.DECAYED
            rb = await healing.check_strategy_decay_and_rollback(target_settings_path=target_yaml)
            assert rb is not None and rb["rolled_back_to"] == "penta_multi_asset"
            mock_rollback.assert_called_once()

        # EventBus lifecycle & AutonomousIncidentEvent reaction
        bus = EventBus()
        healing.stop()  # not started -> no-op
        healing.start(bus=bus)
        healing.start()  # idempotent
        await bus.publish(
            AutonomousIncidentEvent(
                incident_id="inc_closed",
                fingerprint="closed_fp",
                severity="P2",
                tier=0,
                component="db",
                summary="Already resolved",
                status="resolved",
            )
        )
        await bus.publish(
            AutonomousIncidentEvent(
                incident_id="inc_open",
                fingerprint="open_ev_fp",
                severity="P1",
                tier=0,
                component="db",
                summary="Open incident via event bus",
                status="open",
            )
        )
        healing.stop()
    finally:
        StrategyDecayMonitor.get_instance()._health_map.pop("strat_paper_vault", None)
        get_agent_interrupt_registry().reset()
        AgentMemoryService.clear_cache()
        for k, prev in prev_ports.items():
            if prev is not None:
                c.register(k, prev)
            else:
                c.pop_singleton(k)
        await engine.dispose()


@pytest.mark.asyncio
async def test_autonomous_executive_daemon_and_wiring_lifecycle(tmp_path: Path) -> None:
    assert _parse_iso_dt("") is None
    assert _parse_iso_dt("not-a-date") is None
    dt_now = datetime(2026, 12, 18, 7, 5, tzinfo=timezone.utc)
    assert _parse_iso_dt(datetime(2026, 12, 18, 7, 5)) == dt_now

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'daemon.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    @asynccontextmanager
    async def _tx() -> Any:
        async with maker() as s:
            yield s

    c = get_container()
    ensure_infra_ports_registered()
    prev_ports = {
        k: c.get(k) for k in ("orchestration_store", "agent_room_store", "agent_memory_store", "settings_runtime_ops")
    }
    try:
        reset_executive_wiring_singletons()
        reset_role_activity_bridge()
        reset_executive_feedback_evaluator()

        orch_repo = SqlAlchemyOrchestrationRepository()
        room_repo = SqlAlchemyAgentRoomRepository()
        mem_repo = SqlAlchemyAgentMemoryRepository()
        c.pop_singleton("orchestration_store")
        c.pop_singleton("settings_runtime_ops")

        clk = [100.0]
        daemon = AutonomousExecutiveDaemon(
            settings={"autonomous_orchestrator": {"enabled": False}},
            owner_id="node_a",
            clock_fn=lambda: clk[0],
            session_factory=_tx,
        )
        assert (await daemon.run_tick())["status"] == "disabled"

        daemon.configure(
            settings={
                "autonomous_orchestrator": {
                    "enabled": True,
                    "cycle_limits_enforce": True,
                    "max_autonomous_actions_per_hour": 1,
                    "max_revision_loops": 1,
                    "digest_schedule_utc_hours": [7, 19],
                }
            }
        )
        assert (await daemon.run_tick())["status"] == "store_unavailable"

        # Register orchestration_store + standby split-brain prevention
        c.register("orchestration_store", orch_repo)
        c.register("agent_room_store", room_repo)
        c.register("agent_memory_store", mem_repo)

        daemon_b = AutonomousExecutiveDaemon(
            settings={"autonomous_orchestrator": {"enabled": True}},
            owner_id="node_b",
            session_factory=_tx,
        )
        first_res = await daemon.run_tick(now_utc=dt_now)
        assert first_res["status"] == "leader_tick_ok"
        assert daemon.is_leader is True and daemon.fencing_token == 1 and daemon.owner_id == "node_a"
        assert daemon.status_snapshot()["is_leader"] is True

        standby_res = await daemon_b.run_tick(now_utc=dt_now)
        assert standby_res["status"] == "standby"
        assert daemon_b.is_leader is False

        # Budget paused skip & runtime exception fallback
        ops_mock = MagicMock(spec=SettingsRuntimeOpsPort)
        ops_mock.get_budget_status = AsyncMock(return_value={"autonomous": {"paused": True}})
        c.register("settings_runtime_ops", ops_mock)
        paused_res = await daemon.run_tick(now_utc=dt_now)
        assert paused_res["status"] == "budget_paused"

        ops_mock.get_budget_status = AsyncMock(side_effect=RuntimeError("budget err"))
        res_err_budget = await daemon.run_tick(now_utc=dt_now)
        assert res_err_budget["status"] == "leader_tick_ok"

        # Hourly cap sliding window + Proposals (safe Tier 0/1 vs sensitive held, bad group skipped)
        clk[0] = 500.0
        await orch_repo.create_proposal(
            proposal_id="prop_sensitive",
            group_id="macro",
            proposer_role="stage1_fundamental",
            title="Live order switch",
            rationale="Move to live_trading immediately",
            tx_opener=_tx,
        )
        await orch_repo.create_proposal(
            proposal_id="prop_bad_group",
            group_id="unknown_room",
            proposer_role="nobody",
            title="Safe fix",
            rationale="Bad group",
            tx_opener=_tx,
        )
        await orch_repo.create_proposal(
            proposal_id="prop_safe_1",
            group_id="macro",
            proposer_role="stage1_fundamental",
            title="Refresh G10 CPI brief",
            rationale="New CPI release arrived",
            priority=1,
            tx_opener=_tx,
        )
        await orch_repo.create_proposal(
            proposal_id="prop_safe_2_capped",
            group_id="news",
            proposer_role="decision_news_realtime",
            title="Monitor FX headlines",
            rationale="Session open",
            priority=2,
            tx_opener=_tx,
        )
        # Seed stale directives (fresh vs nudge vs exceed revision cap -> failed + incident)
        await orch_repo.create_directive(
            directive_id="dir_fresh",
            group_id="macro",
            target_role="stage1_fundamental",
            issuer_role="monika",
            objective="Fresh check",
            idempotency_key="idem_fresh",
            tx_opener=_tx,
        )
        await orch_repo.create_directive(
            directive_id="dir_nudge",
            group_id="macro",
            target_role="stage1_fundamental",
            issuer_role="monika",
            objective="Stalled check",
            idempotency_key="idem_nudge",
            revision_count=0,
            tx_opener=_tx,
        )
        await orch_repo.create_directive(
            directive_id="dir_escalate",
            group_id="news",
            target_role="decision_news_realtime",
            issuer_role="monika",
            objective="Exhausted check",
            idempotency_key="idem_esc",
            revision_count=2,
            tx_opener=_tx,
        )

        # Tick at current UTC preserves dir_fresh and tests hourly proposal cap; tick +2h processes remainder & stalled directives
        real_now = datetime.now(timezone.utc)
        daemon.configure(
            settings={
                "autonomous_orchestrator": {
                    "enabled": True,
                    "cycle_limits_enforce": True,
                    "max_autonomous_actions_per_hour": 1,
                    "max_revision_loops": 1,
                    "digest_schedule_utc_hours": [real_now.hour],
                }
            }
        )
        tick_fresh = await daemon.run_tick(now_utc=real_now)
        assert tick_fresh["proposals_processed"] == 1 and tick_fresh["stalled_handled"] == 0

        daemon.configure(
            settings={
                "autonomous_orchestrator": {
                    "enabled": True,
                    "cycle_limits_enforce": False,
                    "max_revision_loops": 1,
                    "digest_schedule_utc_hours": [real_now.hour],
                }
            }
        )
        future_now = real_now + timedelta(hours=2)
        await orch_repo.update_directive_status(directive_id="dir_fresh", status="completed", tx_opener=_tx)
        daemon.configure(settings=None)
        c.pop_singleton("agent_room_store")
        tick2 = await daemon.run_tick(now_utc=future_now)
        c.register("agent_room_store", room_repo)
        assert tick2["proposals_processed"] == 1 and tick2["stalled_handled"] >= 2

        # Cover hourly cap enforcement (prune >3600s old tick action, allow 1, block 2nd, prune again)
        clk[0] += 4000.0
        daemon.configure(
            settings={
                "autonomous_orchestrator": {
                    "enabled": True,
                    "cycle_limits_enforce": True,
                    "max_autonomous_actions_per_hour": 1,
                }
            }
        )
        assert daemon._consume_hourly_action_budget() is True
        assert daemon._consume_hourly_action_budget() is False
        clk[0] += 4000.0
        assert daemon._consume_hourly_action_budget() is True

        # Check infinite-cap branch when cycle_limits_enforce=True and cap=0
        daemon.configure(
            settings={
                "autonomous_orchestrator": {
                    "enabled": True,
                    "cycle_limits_enforce": True,
                    "max_autonomous_actions_per_hour": 0,
                }
            }
        )
        assert daemon._consume_hourly_action_budget() is True

        # run_forever loop resilience (exception once, then stop cleanly) + CancelledError re-raise
        calls = [0]

        async def _flaky_tick() -> dict[str, Any]:
            calls[0] += 1
            if calls[0] == 1:
                raise RuntimeError("transient tick error")
            await daemon.stop()
            return {"status": "ok"}

        daemon._settings["autonomous_orchestrator"]["tick_interval_seconds"] = 0.05
        with patch.object(daemon, "run_tick", side_effect=_flaky_tick):
            await daemon.run_forever()
        assert calls[0] == 2

        with patch.object(daemon, "run_tick", side_effect=asyncio.CancelledError()):
            with pytest.raises(asyncio.CancelledError):
                await daemon.run_forever()

        # Release lease on stop & tolerate release exception
        await daemon.run_tick(now_utc=future_now)
        assert daemon.is_leader is True
        with patch.object(orch_repo, "release_lease", new=AsyncMock(side_effect=RuntimeError("db closed"))):
            await daemon.stop()
        assert daemon.is_leader is False
        assert await orch_repo.get_active_lease(lease_key=LEADER_LEASE_KEY, tx_opener=_tx) is not None

        # _executive_wiring start & stop paths
        reset_executive_wiring_singletons()
        disabled_orch = SimpleNamespace(settings={"autonomous_orchestrator": {"enabled": False}})
        await start_executive_orchestration(disabled_orch)
        assert not hasattr(disabled_orch, "executive_daemon")
        await stop_executive_orchestration(disabled_orch)  # stop before daemon started -> safe

        launched: list[str] = []
        active_orch = SimpleNamespace(
            settings={"autonomous_orchestrator": {"enabled": True, "feedback_evaluator_enabled": True}}
        )
        with patch.object(AgentMemoryService, "warm_cache", new=AsyncMock(side_effect=RuntimeError("warm fail"))):
            await start_executive_orchestration(
                active_orch,
                launch_task=lambda name, _fn, task_id: launched.append(f"{name}:{task_id}"),
            )
        assert launched == ["AutonomousExecutiveDaemon:autonomous_executive_daemon"]
        assert active_orch.executive_daemon is get_autonomous_daemon()
        assert active_orch.self_healing_engine is get_self_healing_engine()
        assert active_orch.executive_reporting is get_executive_reporting_service()

        # False feedback_evaluator_enabled + warm_cache success path
        reset_executive_wiring_singletons()
        reset_role_activity_bridge()
        reset_executive_feedback_evaluator()
        orch_no_eval = SimpleNamespace(
            settings={"autonomous_orchestrator": {"enabled": True, "feedback_evaluator_enabled": False}}
        )
        with patch.object(AgentMemoryService, "warm_cache", new=AsyncMock(return_value=3)):
            await start_executive_orchestration(orch_no_eval)
        await stop_executive_orchestration(orch_no_eval)

        # Missing agent_memory_store cleanly skips warm_cache branch
        c.pop_singleton("agent_memory_store")
        reset_executive_wiring_singletons()
        await start_executive_orchestration(orch_no_eval)
        await stop_executive_orchestration(orch_no_eval)
    finally:
        reset_executive_wiring_singletons()
        reset_role_activity_bridge()
        reset_executive_feedback_evaluator()
        AgentMemoryService.clear_cache()
        for k, prev in prev_ports.items():
            if prev is not None:
                c.register(k, prev)
            else:
                c.pop_singleton(k)
        await engine.dispose()
