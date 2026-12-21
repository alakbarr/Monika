"""Tests for Phase 1 Durable Orchestration Control Plane (0012 migration, ORM, Repo, Port, Config, Events)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.core.config._schemas_orchestration import AutonomousOrchestratorConfig
from monika.core.config.schemas import TradingAgentConfig
from monika.core.container import resolve_port
from monika.core.primitives.event_bus import (
    AgentDirectiveCompletedEvent,
    AgentDirectiveIssuedEvent,
    AgentFeedbackIssuedEvent,
    AgentObstacleReportedEvent,
    AutonomousIncidentEvent,
    ExecutiveDigestReadyEvent,
    ProactiveProposalSubmittedEvent,
    RoleExecutionObservedEvent,
)
from monika.domain.ports.orchestration_store_port import OrchestrationStorePort
from monika.infrastructure.database.models import Base
from monika.infrastructure.database.repositories.orchestration_repository import (
    SqlAlchemyOrchestrationRepository,
)


def test_autonomous_orchestrator_config_and_events() -> None:
    cfg = AutonomousOrchestratorConfig()
    assert cfg.enabled is True
    assert cfg.cycle_limits_enforce is False
    assert cfg.max_autonomous_actions_per_hour == 0
    assert cfg.digest_schedule_utc_hours == [7, 19]

    # Unlimited high cap permitted without artificial upper bound
    custom = AutonomousOrchestratorConfig(cycle_limits_enforce=True, max_autonomous_actions_per_hour=100000)
    assert custom.max_autonomous_actions_per_hour == 100000

    root_cfg = TradingAgentConfig.model_validate({})
    assert root_cfg.autonomous_orchestrator is not None
    assert root_cfg.autonomous_orchestrator.enabled is True

    # Instantiation checks for all 8 typed orchestration events
    assert (
        RoleExecutionObservedEvent(task_role="stage1_fundamental", status="failed", error="timeout").status == "failed"
    )
    assert AgentDirectiveIssuedEvent(directive_id="d1", group_id="macro").directive_id == "d1"
    assert AgentDirectiveCompletedEvent(directive_id="d1", status="completed").status == "completed"
    assert AgentObstacleReportedEvent(group_id="news", agent_role="decision_news_realtime").severity == "P1"
    assert AgentFeedbackIssuedEvent(feedback_id="f1", verdict="COACHING_FEEDBACK").verdict == "COACHING_FEEDBACK"
    assert ProactiveProposalSubmittedEvent(proposal_id="p1", title="Audit CPI").title == "Audit CPI"
    assert AutonomousIncidentEvent(incident_id="i1", tier=0).tier == 0
    assert ExecutiveDigestReadyEvent(digest_id="dg1", incident_count=2).incident_count == 2


def test_alembic_0012_upgrade_downgrade_idempotent(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_0012.db"
    alembic_cfg = Config()
    repo_root = Path(__file__).resolve().parents[4]
    alembic_cfg.set_main_option(
        "script_location", str(repo_root / "src" / "monika" / "infrastructure" / "database" / "migrations")
    )
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_file}")
    alembic_cfg.set_main_option("custom_sqlalchemy_url", f"sqlite:///{db_file}")

    command.upgrade(alembic_cfg, "head")
    eng = sa.create_engine(f"sqlite:///{db_file}")
    try:
        tables = set(sa.inspect(eng).get_table_names())
        expected = {
            "orchestration_leases",
            "agent_directives",
            "autonomous_incidents",
            "proactive_proposals",
            "agent_feedback_records",
        }
        assert expected.issubset(tables)

        # Downgrade to 0011 and re-upgrade to 0012 cleanly
        command.downgrade(alembic_cfg, "0011_unify_runtime_stores")
        tables_after_down = set(sa.inspect(eng).get_table_names())
        assert expected.isdisjoint(tables_after_down)

        command.upgrade(alembic_cfg, "head")
        tables_reup = set(sa.inspect(eng).get_table_names())
        assert expected.issubset(tables_reup)
    finally:
        eng.dispose()


@pytest.mark.asyncio
async def test_orchestration_repository_crud_fencing_and_idempotency(tmp_path: Path) -> None:
    db_url = f"sqlite+aiosqlite:///{tmp_path / 'orch_ctrl.db'}"
    engine = create_async_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

        @asynccontextmanager
        async def _tx() -> Any:
            async with maker() as s:
                yield s

        repo = SqlAlchemyOrchestrationRepository()
        assert isinstance(repo, OrchestrationStorePort)
        resolved = resolve_port("orchestration_store", OrchestrationStorePort)
        assert isinstance(resolved, OrchestrationStorePort)

        # 1. Lease acquisition, contention blocking, renewal, release, and fencing increment
        ok_a, tok_a, lease_a = await repo.acquire_or_renew_lease(
            lease_key="monika_leader", owner_id="node_a", ttl_seconds=60, metadata_json='{"v":1}', tx_opener=_tx
        )
        assert ok_a is True and tok_a == 1 and lease_a["owner_id"] == "node_a"

        # Same owner renews
        ok_ren, tok_ren, _ = await repo.acquire_or_renew_lease(
            lease_key="monika_leader", owner_id="node_a", ttl_seconds=60, metadata_json='{"v":2}', tx_opener=_tx
        )
        assert ok_ren is True and tok_ren == 1

        # Node B blocked while lease valid
        ok_b, tok_b, _ = await repo.acquire_or_renew_lease(
            lease_key="monika_leader", owner_id="node_b", ttl_seconds=60, tx_opener=_tx
        )
        assert ok_b is False and tok_b == 1
        assert await repo.get_active_lease(lease_key="monika_leader", tx_opener=_tx) is not None

        # Non-owner cannot release
        assert await repo.release_lease(lease_key="monika_leader", owner_id="node_b", tx_opener=_tx) is False
        assert await repo.release_lease(lease_key="monika_leader", owner_id="node_a", tx_opener=_tx) is True
        assert await repo.get_active_lease(lease_key="monika_leader", tx_opener=_tx) is None

        # Now Node B acquires -> fencing token increments to 2
        ok_b2, tok_b2, _ = await repo.acquire_or_renew_lease(
            lease_key="monika_leader", owner_id="node_b", ttl_seconds=60, tx_opener=_tx
        )
        assert ok_b2 is True and tok_b2 == 2

        # 2. Directives: idempotency + transitions + filtering
        d1, created1 = await repo.create_directive(
            directive_id="dir_1",
            group_id="macro",
            target_role="stage1_fundamental",
            issuer_role="monika",
            objective="Analyze FOMC minutes",
            idempotency_key="idem_fomc_1",
            fencing_token=tok_b2,
            priority=1,
            tx_opener=_tx,
        )
        assert created1 is True and d1["status"] == "pending"

        d_dup, created_dup = await repo.create_directive(
            directive_id="dir_1_dup",
            group_id="macro",
            target_role="stage1_fundamental",
            issuer_role="monika",
            objective="Analyze FOMC minutes",
            idempotency_key="idem_fomc_1",
            fencing_token=tok_b2,
            tx_opener=_tx,
        )
        assert created_dup is False and d_dup["directive_id"] == "dir_1"

        assert await repo.get_directive(directive_id="dir_1", tx_opener=_tx) is not None
        assert await repo.update_directive_status(directive_id="missing", status="failed", tx_opener=_tx) is None
        upd = await repo.update_directive_status(
            directive_id="dir_1",
            status="completed",
            result_summary="Hawkish hold confirmed",
            revision_count=1,
            tx_opener=_tx,
        )
        assert upd is not None and upd["status"] == "completed" and upd["revision_count"] == 1
        assert len(await repo.list_directives(group_id="macro", status="completed", tx_opener=_tx)) == 1

        # 3. Incidents: fingerprint dedup & resolve
        inc1, inc_new1 = await repo.create_or_update_incident(
            incident_id="inc_1",
            fingerprint="slot_runner:timeout:news_digest",
            severity="P1",
            tier=0,
            component="news_digest",
            summary="Provider 429 timeout",
            tx_opener=_tx,
        )
        assert inc_new1 is True and inc1["occurrence_count"] == 1
        inc2, inc_new2 = await repo.create_or_update_incident(
            incident_id="inc_2",
            fingerprint="slot_runner:timeout:news_digest",
            severity="P0",
            tier=1,
            component="news_digest",
            summary="Provider 429 timeout repeated",
            actions_taken_json='["reset_breaker"]',
            tx_opener=_tx,
        )
        assert inc_new2 is False and inc2["occurrence_count"] == 2
        assert len(await repo.list_incidents(status="open", tx_opener=_tx)) == 1
        assert await repo.resolve_incident(incident_id="missing", tx_opener=_tx) is None
        resolved_inc = await repo.resolve_incident(
            incident_id="inc_1",
            status="resolved",
            resolution_notes="Recovered automatically",
            actions_taken_json='["reset_breaker","verified_ok"]',
            tx_opener=_tx,
        )
        assert resolved_inc is not None and resolved_inc["status"] == "resolved"

        # 4. Proposals & Feedback
        prop = await repo.create_proposal(
            proposal_id="prop_1",
            group_id="macro",
            proposer_role="stage1_fundamental",
            title="Re-audit DXY correlation",
            rationale="Yields diverged > 2 sigma",
            proposed_action_json='{"symbol":"XAUUSD"}',
            priority=1,
            tx_opener=_tx,
        )
        assert prop["status"] == "pending"
        assert len(await repo.list_proposals(status="pending", tx_opener=_tx)) == 1
        assert (
            await repo.decide_proposal(proposal_id="nope", status="approved", decided_by="monika", tx_opener=_tx)
            is None
        )
        decided = await repo.decide_proposal(
            proposal_id="prop_1",
            status="approved",
            decided_by="monika",
            decision_notes="Approved for immediate execution",
            tx_opener=_tx,
        )
        assert decided is not None and decided["status"] == "approved"

        fb = await repo.record_feedback(
            feedback_id="fb_1",
            group_id="macro",
            target_role="stage1_fundamental",
            verdict="COACHING_FEEDBACK",
            feedback_summary="Cite FedWatch odds numerically.",
            eval_source="llm",
            directive_id="dir_1",
            memory_key="coaching_fedwatch",
            tx_opener=_tx,
        )
        assert fb["verdict"] == "COACHING_FEEDBACK"
        fbs = await repo.list_feedback(group_id="macro", target_role="stage1_fundamental", tx_opener=_tx)
        assert len(fbs) == 1 and fbs[0]["memory_key"] == "coaching_fedwatch"

        # 5. Exercise remaining optional/unfiltered list variants & expired lease takeover
        assert await repo.get_active_lease(lease_key="nonexistent_lease", tx_opener=_tx) is None
        assert len(await repo.list_directives(tx_opener=_tx)) >= 1
        assert len(await repo.list_incidents(tx_opener=_tx)) >= 1
        assert len(await repo.list_proposals(tx_opener=_tx)) >= 1
        assert len(await repo.list_feedback(tx_opener=_tx)) >= 1
        upd_min = await repo.update_directive_status(
            directive_id="dir_1", status="running", error_text="warn", tx_opener=_tx
        )
        assert upd_min is not None and upd_min["error_text"] == "warn"
        inc_upd_min, _ = await repo.create_or_update_incident(
            incident_id="inc_x",
            fingerprint="slot_runner:timeout:news_digest",
            severity="P1",
            tier=1,
            component="news_digest",
            summary="Min update",
            status="open",
            resolution_notes="Investigating",
            tx_opener=_tx,
        )
        assert inc_upd_min["status"] == "open" and inc_upd_min["resolution_notes"] == "Investigating"
        res_min = await repo.resolve_incident(incident_id="inc_1", status="suppressed", tx_opener=_tx)
        assert res_min is not None and res_min["status"] == "suppressed"
        ok_no_meta, _, _ = await repo.acquire_or_renew_lease(
            lease_key="monika_leader", owner_id="node_b", ttl_seconds=60, tx_opener=_tx
        )
        assert ok_no_meta is True

        # 6. Simulate IntegrityError race conditions cleanly (1st execute returns None so insert path triggers IntegrityError)
        from sqlalchemy.exc import IntegrityError

        @asynccontextmanager
        async def _racing_tx(drop_second_row: bool = False) -> Any:
            async with maker() as real_s:
                orig_exec = real_s.execute

                class _NoneResult:
                    def scalar_one_or_none(self) -> None:
                        return None

                calls = 0

                async def _race_commit() -> Any:
                    raise IntegrityError("stmt", {}, Exception("dup"))

                async def _exec(stmt: Any, *a: Any, **kw: Any) -> Any:
                    nonlocal calls
                    calls += 1
                    if calls == 1 or drop_second_row:
                        return _NoneResult()
                    return await orig_exec(stmt, *a, **kw)

                setattr(real_s, "commit", _race_commit)
                setattr(real_s, "execute", _exec)
                yield real_s

        # Race on lease insert when concurrent row exists vs doesn't
        won_race, tok_race, _ = await repo.acquire_or_renew_lease(
            lease_key="monika_leader",
            owner_id="node_b",
            ttl_seconds=60,
            tx_opener=lambda: _racing_tx(drop_second_row=False),
        )
        won_empty, tok_empty, lease_empty = await repo.acquire_or_renew_lease(
            lease_key="monika_leader",
            owner_id="node_c",
            ttl_seconds=60,
            tx_opener=lambda: _racing_tx(drop_second_row=True),
        )
        assert (won_empty, tok_empty, lease_empty) == (False, 0, {})
        assert won_race is True and tok_race >= 1

        # Race on directive insert (returns existing row if found, raises if missing)
        d_race, d_new = await repo.create_directive(
            directive_id="dir_race",
            group_id="macro",
            target_role="stage1_fundamental",
            issuer_role="monika",
            objective="Test",
            idempotency_key="idem_fomc_1",
            tx_opener=lambda: _racing_tx(drop_second_row=False),
        )
        assert d_new is False and d_race["directive_id"] == "dir_1"
        with pytest.raises(IntegrityError):
            await repo.create_directive(
                directive_id="dir_race_err",
                group_id="macro",
                target_role="stage1_fundamental",
                issuer_role="monika",
                objective="Test",
                idempotency_key="idem_never_exists",
                tx_opener=lambda: _racing_tx(drop_second_row=True),
            )

        # Race on incident insert (returns existing row if found, raises if missing)
        i_race, i_new = await repo.create_or_update_incident(
            incident_id="inc_race",
            fingerprint="slot_runner:timeout:news_digest",
            severity="P1",
            tier=1,
            component="news_digest",
            summary="Race",
            tx_opener=lambda: _racing_tx(drop_second_row=False),
        )
        assert i_new is False and i_race["fingerprint"] == "slot_runner:timeout:news_digest"
        with pytest.raises(IntegrityError):
            await repo.create_or_update_incident(
                incident_id="inc_race_err",
                fingerprint="never_exists_fp",
                severity="P1",
                tier=1,
                component="news_digest",
                summary="Race",
                tx_opener=lambda: _racing_tx(drop_second_row=True),
            )
    finally:
        await engine.dispose()
