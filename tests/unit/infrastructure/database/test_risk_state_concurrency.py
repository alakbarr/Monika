"""Deterministic WAL concurrency tests for RiskState, Position close claim, Leases, and OTP (RC-03, RC-19, RC-32, RC-39)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from monika.core.security.device_tokens import hash_otp
from monika.infrastructure.database.models import AccountExecutionLease, PairingChallenge, Position, RiskState
from monika.infrastructure.database.repositories.device_pairing_repository import (
    SqlAlchemyAccountLeaseRepository,
    SqlAlchemyDevicePairingRepository,
)
from monika.infrastructure.database.repositories.execution_sync_store_repository import (
    SqlAlchemyExecutionSyncStoreRepository,
)
from monika.infrastructure.database.repositories.risk_repository import SqlAlchemyRiskRepository


@pytest.mark.asyncio
async def test_risk_state_concurrent_deltas_no_lost_update_or_dup_row(wal_db_engine: Any) -> None:
    sm = async_sessionmaker(wal_db_engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    barrier = asyncio.Barrier(6)

    async def _apply_loss() -> dict[str, Any]:
        async with sm() as sess:
            repo = SqlAlchemyRiskRepository(sess)
            await barrier.wait()
            res = await repo.apply_risk_state_pnl_delta(
                pnl_delta=-100.0,
                equity=10000.0,
                max_daily_drawdown_pct=5.0,
                today_start=today_start,
                session=sess,
            )
            await sess.commit()
            return res

    await asyncio.gather(*[_apply_loss() for _ in range(6)])
    async with sm() as verify:
        rows = (await verify.execute(select(RiskState))).scalars().all()
        assert len(rows) == 1
        assert rows[0].daily_pnl == pytest.approx(-600.0)
        assert rows[0].current_drawdown == pytest.approx(-600.0)
        assert rows[0].trading_paused is True


@pytest.mark.asyncio
async def test_position_claim_closed_exactly_once(wal_db_engine: Any) -> None:
    sm = async_sessionmaker(wal_db_engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(timezone.utc)
    async with sm() as seed:
        pos = Position(
            symbol="EURUSD",
            direction="buy",
            volume=0.1,
            entry_price=1.1,
            mt5_ticket=55501,
            status="open",
            is_paper=False,
            opened_at=now,
        )
        seed.add(pos)
        await seed.commit()
        pos_id = int(pos.id)

    barrier = asyncio.Barrier(4)

    async def _closer(reason: str) -> bool:
        async with sm() as sess:
            repo = SqlAlchemyExecutionSyncStoreRepository()
            await barrier.wait()
            won = await repo.claim_position_closed(
                pos_id,
                closed_at=now,
                exit_price=1.102,
                exit_reason=reason,
                pnl=20.0,
                accounting_status="ok",
                tx=sess,
            )
            await sess.commit()
            return won

    outcomes = await asyncio.gather(_closer("a"), _closer("b"), _closer("c"), _closer("d"))
    assert sum(1 for x in outcomes if x) == 1


@pytest.mark.asyncio
async def test_account_execution_lease_and_device_otp_atomic(wal_db_engine: Any) -> None:
    sm = async_sessionmaker(wal_db_engine, class_=AsyncSession, expire_on_commit=False)
    now = datetime.now(timezone.utc)

    # 1. Expired AccountExecutionLease takeover -> exactly 1 winner
    async with sm() as seed:
        seed.add(
            AccountExecutionLease(
                account_key="acct_live_1",
                holder_node_id="old_node",
                holder_node_tag="OLD",
                holder_label="Old",
                holder_mode="desktop",
                acquired_at=now - timedelta(minutes=5),
                heartbeat_at=now - timedelta(minutes=5),
                expires_at=now - timedelta(seconds=10),
            )
        )
        salt = "salt_0123456789abcdef"
        otp_hash = hash_otp("12345678", salt)
        seed.add(
            PairingChallenge(
                id="otp_single",
                otp_salt=salt,
                otp_hash=otp_hash,
                expires_at=now + timedelta(minutes=5),
                attempts=0,
                consumed_at=None,
                created_at=now,
            )
        )
        await seed.commit()

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _tx_opener() -> Any:
        async with sm() as sess:
            await sess.connection(execution_options={"immediate_write": True, "read_only": False})
            yield sess

    lease_repo = SqlAlchemyAccountLeaseRepository(tx_opener=_tx_opener)
    b_lease = asyncio.Barrier(4)

    async def _take(i: int) -> bool:
        await b_lease.wait()
        ok, _dto = await lease_repo.acquire_lease(
            account_key="acct_live_1",
            holder_node_id=f"node_{i}",
            holder_node_tag=f"N{i}",
            holder_label=f"Node {i}",
            holder_mode="vps",
            ttl_seconds=90,
        )
        return ok

    lease_res = await asyncio.gather(*[_take(i) for i in range(4)])
    assert sum(1 for r in lease_res if r) == 1

    # 2. Single-use DevicePairing OTP -> exactly 1/6 wins
    pair_repo = SqlAlchemyDevicePairingRepository(tx_opener=_tx_opener)
    b_otp = asyncio.Barrier(6)

    async def _redeem() -> bool:
        await b_otp.wait()
        ok, _cid, _msg = await pair_repo.consume_challenge(otp_code="12345678", max_attempts=3)
        return ok

    otp_res = await asyncio.gather(*[_redeem() for _ in range(6)])
    assert sum(1 for r in otp_res if r) == 1
