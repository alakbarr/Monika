"""Tests for Alembic migration 0010 idempotency/roundtrip and device/lease repositories."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
import io
from pathlib import Path
from typing import Any

from alembic import command
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from monika.core.security.device_tokens import generate_device_token, generate_salt, hash_device_token, hash_otp
from monika.infrastructure.database import alembic_runner
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import Base
from monika.infrastructure.database.repositories.device_pairing_repository import (
    SqlAlchemyAccountLeaseRepository,
    SqlAlchemyDevicePairingRepository,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
MIGRATION_0010 = (
    REPO_ROOT
    / "src"
    / "monika"
    / "infrastructure"
    / "database"
    / "migrations"
    / "versions"
    / "0010_paired_devices_and_node_leases.py"
)


def _load_mod(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_migration_0010_sqlite_roundtrip_idempotency_and_offline_sql(tmp_path: Path) -> None:
    db_file = tmp_path / "mig0010.db"
    cfg = alembic_runner.build_programmatic_alembic_config(sqlalchemy_url=f"sqlite+aiosqlite:///{db_file.as_posix()}")

    command.upgrade(cfg, "head")
    eng = sa.create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        tables = set(sa.inspect(eng).get_table_names())
        expected = {"paired_devices", "pairing_challenges", "account_execution_leases", "onboarding_state"}
        assert expected.issubset(tables)
        assert "alembic_version" in tables
        # Verify Total ORM table parity (91 + 10 runtime stores in 0011 + 5 orchestration in 0012 + 1 outbox in 0013 = 107 tables)
        assert len(Base.metadata.tables) == 107
        assert expected.issubset(set(Base.metadata.tables.keys()))

        # Verify zero role column on paired_devices (binary single-owner)
        pd_cols = {col["name"] for col in sa.inspect(eng).get_columns("paired_devices")}
        assert "role" not in pd_cols
    finally:
        eng.dispose()

    # Downgrade to 0009 then back to head
    command.downgrade(cfg, "0009_widen_model_provider_columns")
    eng_after_down = sa.create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        tables_down = set(sa.inspect(eng_after_down).get_table_names())
        assert {"paired_devices", "pairing_challenges", "account_execution_leases", "onboarding_state"}.isdisjoint(
            tables_down
        )
    finally:
        eng_after_down.dispose()

    command.upgrade(cfg, "head")

    # Direct idempotency + offline SQLite & PostgreSQL DDL checks
    m0010 = _load_mod(MIGRATION_0010, "m0010_test_mod")
    raw_eng = sa.create_engine(f"sqlite:///{db_file.as_posix()}")
    try:
        with raw_eng.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m0010.upgrade()  # Idempotent when tables+indexes exist
                assert m0010._list_indexes_raw(conn, "paired_devices")
                m0010.downgrade()
                m0010.downgrade()  # Idempotent when tables already gone
                m0010.upgrade()
    finally:
        raw_eng.dispose()

    # Offline SQLite & PostgreSQL branch checks (including pg_indexes query path via mock dialect)
    buf = io.StringIO()
    pg_ctx = MigrationContext.configure(
        dialect=sa.dialects.postgresql.dialect(),
        opts={"as_sql": True, "output_buffer": buf},
    )
    with Operations.context(pg_ctx):
        m0010.upgrade()
        m0010.downgrade()
    pg_sql = buf.getvalue()
    assert "CREATE TABLE paired_devices" in pg_sql
    assert "DROP TABLE onboarding_state" in pg_sql

    class _FakePgBind:
        dialect = type("D", (), {"name": "postgresql"})()

        def execute(self, _stmt: object, _params: object) -> object:
            return type("R", (), {"fetchall": staticmethod(lambda: [("idx_a",)])})()

    assert m0010._list_indexes_raw(_FakePgBind(), "paired_devices") == {"idx_a"}


@pytest.mark.asyncio
async def test_device_pairing_and_account_lease_repositories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "repo_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path.as_posix()}", echo=False)
    sess_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    now_mono = [1000.0]
    repo = SqlAlchemyDevicePairingRepository(tx_opener=sess_maker, clock=lambda: now_mono[0])
    lease_repo = SqlAlchemyAccountLeaseRepository(tx_opener=sess_maker)

    try:
        # No active challenge -> fails closed
        ok_empty, cid_empty, _ = await repo.consume_challenge(otp_code="2222-3333")
        assert ok_empty is False and cid_empty is None

        # Create OTP challenge, wrong attempt x2, right attempt consumes single-use
        otp_salt = generate_salt()
        otp_code = "ABCD-2345"
        await repo.create_challenge(
            challenge_id="chg_1",
            otp_salt=otp_salt,
            otp_hash=hash_otp(otp_code, otp_salt),
            expires_at=datetime.now(timezone.utc) + timedelta(seconds=120),
        )
        ok_bad, _, _ = await repo.consume_challenge(otp_code="9999-8888", max_attempts=3)
        assert ok_bad is False
        ok_good, matched_cid, _ = await repo.consume_challenge(otp_code="abcd2345", max_attempts=3)
        assert ok_good is True and matched_cid == "chg_1"
        ok_reuse, _, _ = await repo.consume_challenge(otp_code="abcd2345", max_attempts=3)
        assert ok_reuse is False

        # Create device + verify mkd_* token + push token + touch_seen throttle + revoke
        raw_tok = generate_device_token()
        salt = generate_salt()
        created_dev = await repo.create_device(
            device_id="dev_001",
            device_name="Pixel 9 Pro",
            platform="android",
            token_salt=salt,
            token_hash=hash_device_token(raw_tok, salt),
            public_key_b64="pub_key",
            last_ip="100.64.0.2",
        )
        assert created_dev.id == "dev_001"
        assert await repo.verify_device_token(raw_tok) == "dev_001"
        assert await repo.verify_device_token("mkd_wrong_value") is None
        assert await repo.verify_device_token("non_device_tok") is None

        assert await repo.update_push_token(device_id="dev_001", push_token="fcm_tok") is True
        await repo.touch_device_seen(device_id="dev_001", client_ip="100.64.0.3")
        await repo.touch_device_seen(device_id="dev_001", client_ip="100.64.0.4")  # throttled (<60s)
        now_mono[0] = 1070.0
        await repo.touch_device_seen(device_id="dev_001", client_ip=None)  # updates after 60s

        active_list = await repo.list_devices()
        assert (
            len(active_list) == 1 and active_list[0].last_ip == "100.64.0.3" and active_list[0].push_token == "fcm_tok"
        )

        assert await repo.revoke_device("dev_001") is True
        assert await repo.revoke_device("dev_001") is False
        assert await repo.update_push_token(device_id="dev_001", push_token="new_tok") is False
        assert await repo.verify_device_token(raw_tok) is None
        assert await repo.list_devices(include_revoked=False) == []
        assert len(await repo.list_devices(include_revoked=True)) == 1

        # Onboarding state singleton get & upsert (create then update + mark_completed)
        init_state = await repo.get_onboarding_state()
        assert init_state.installation_tier == "trial" and init_state.tour_completed is False
        saved_state = await repo.upsert_onboarding_state(
            installation_tier="full",
            deployment_mode="vps",
            steps_patch={"ai": True},
            tour_completed=False,
        )
        assert saved_state.installation_tier == "full" and saved_state.steps_json == {"ai": True}
        fetched_state = await repo.get_onboarding_state()
        assert fetched_state.deployment_mode == "vps"
        done_state = await repo.upsert_onboarding_state(
            steps_patch={"remote": True},
            tour_completed=True,
            mark_completed=True,
        )
        assert (
            done_state.tour_completed is True
            and done_state.completed_at is not None
            and done_state.steps_json["ai"] is True
        )
        # Re-update existing row exercising installation_tier override without steps/tour/re-stamp
        resaved_state = await repo.upsert_onboarding_state(
            installation_tier="trial",
            deployment_mode="local",
            mark_completed=True,
        )
        assert resaved_state.installation_tier == "trial" and resaved_state.completed_at is not None

        # AccountExecutionLease coordination: node A acquires, node B blocked, node A renews & releases
        ok_a, lease_a = await lease_repo.acquire_lease(
            account_key="mt5-demo:12345",
            holder_node_id="nd_aaaaaaaaaaaa",
            holder_node_tag="aaaa",
            holder_label="PC Lokal",
            holder_mode="local",
            ttl_seconds=90,
        )
        assert ok_a is True and lease_a is not None and lease_a.holder_node_tag == "aaaa"

        ok_b, holder_seen = await lease_repo.acquire_lease(
            account_key="mt5-demo:12345",
            holder_node_id="nd_bbbbbbbbbbbb",
            holder_node_tag="bbbb",
            holder_label="VPS SG",
            holder_mode="vps",
            ttl_seconds=90,
        )
        assert ok_b is False and holder_seen is not None and holder_seen.holder_node_id == "nd_aaaaaaaaaaaa"

        # Same node re-acquires/renews cleanly
        ok_a2, _ = await lease_repo.acquire_lease(
            account_key="mt5-demo:12345",
            holder_node_id="nd_aaaaaaaaaaaa",
            holder_node_tag="aaaa",
            holder_label="PC Lokal",
            holder_mode="local",
            ttl_seconds=90,
        )
        assert ok_a2 is True
        ok_ren, _ = await lease_repo.renew_lease(
            account_key="mt5-demo:12345",
            holder_node_id="nd_aaaaaaaaaaaa",
            ttl_seconds=90,
        )
        assert ok_ren is True
        ok_ren_bad, _ = await lease_repo.renew_lease(
            account_key="mt5-demo:12345",
            holder_node_id="nd_bbbbbbbbbbbb",
        )
        assert ok_ren_bad is False
        assert (await lease_repo.inspect_lease(account_key="mt5-demo:12345")) is not None
        assert (await lease_repo.inspect_lease()) is not None
        assert await lease_repo.release_lease(account_key="mt5-demo:12345", holder_node_id="nd_bbbbbbbbbbbb") is False
        assert await lease_repo.release_lease(account_key="mt5-demo:12345", holder_node_id="nd_aaaaaaaaaaaa") is True
        assert (await lease_repo.inspect_lease(account_key="mt5-demo:12345")) is None

        # Default db_mod session paths & fail-closed DB error in verify_device_token
        monkeypatch.setattr(db_mod, "get_read_session", sess_maker)
        monkeypatch.setattr(db_mod, "get_write_session", sess_maker)
        default_repo = SqlAlchemyDevicePairingRepository()
        default_lease_repo = SqlAlchemyAccountLeaseRepository()
        assert await default_repo.list_devices() == []
        assert await default_repo.revoke_device("missing_id") is False
        assert (await default_repo.get_onboarding_state()).installation_tier == "trial"
        assert (await default_lease_repo.inspect_lease()) is None
        ok_def_l, _ = await default_lease_repo.acquire_lease(
            account_key="acc:def",
            holder_node_id="nd_cccccccccccc",
            holder_node_tag="cccc",
            holder_label="L",
            holder_mode="local",
        )
        assert ok_def_l is True

        def _broken_sess() -> object:
            raise RuntimeError("db unavailable")

        monkeypatch.setattr(db_mod, "get_read_session", _broken_sess)
        assert await default_repo.verify_device_token("mkd_anything_valid_len") is None
    finally:
        await engine.dispose()
