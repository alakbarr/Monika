"""Wave 15D tests closing exact residual gaps in device_pairing_repository.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.exc import IntegrityError

from monika.core.security.device_tokens import generate_device_token, generate_salt, hash_device_token, hash_otp
from monika.infrastructure.database.models import AccountExecutionLease, PairedDevice, PairingChallenge
from monika.infrastructure.database.repositories.device_pairing_repository import (
    SqlAlchemyAccountLeaseRepository,
    SqlAlchemyDevicePairingRepository,
)


class _DummyTx:
    def __init__(self, sess: object) -> None:
        self._sess = sess

    async def __aenter__(self) -> object:
        return self._sess

    async def __aexit__(self, *_a: object) -> None:
        return None


class _NestedTx:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *_a: object) -> None:
        return None


def _exec_result(*, scalar: object = None, scalars_all: list[object] | None = None, rowcount: int = 0) -> object:
    return SimpleNamespace(
        scalar_one_or_none=lambda: scalar,
        scalars=lambda: SimpleNamespace(all=lambda: scalars_all if scalars_all is not None else []),
        rowcount=rowcount,
    )


@pytest.mark.asyncio
async def test_device_pairing_repo_consume_race_and_verify_miss() -> None:
    # Covers 189 (CAS rowcount!=1 on consume_challenge), 240->246 (verify_device_token loop miss)
    now = datetime.now(timezone.utc)
    salt = generate_salt()
    otp = "12345678"
    challenge = PairingChallenge(
        id="ch-1",
        otp_salt=salt,
        otp_hash=hash_otp(otp, salt),
        expires_at=now + timedelta(minutes=5),
        attempts=0,
        consumed_at=None,
        created_at=now,
    )
    other_tok = generate_device_token()
    stored_tok = generate_device_token()
    t_salt = generate_salt()
    dev = PairedDevice(
        id="dev-1",
        device_name="phone",
        platform="android",
        token_salt=t_salt,
        token_hash=hash_device_token(stored_tok, t_salt),
        last_seen_at=now,
        created_at=now,
        revoked_at=None,
    )

    class _ConsumeSess:
        def __init__(self) -> None:
            self._n = 0

        async def execute(self, *_a: object, **_k: object) -> object:
            self._n += 1
            if self._n == 1:
                return _exec_result(scalars_all=[challenge])
            return _exec_result(rowcount=0)

        async def commit(self) -> None:
            return None

    class _VerifySess:
        async def execute(self, *_a: object, **_k: object) -> object:
            return _exec_result(scalars_all=[dev])

        async def commit(self) -> None:
            return None

    sessions = iter([_ConsumeSess(), _VerifySess()])
    repo = SqlAlchemyDevicePairingRepository(tx_opener=lambda: _DummyTx(next(sessions)))
    ok, cid, msg = await repo.consume_challenge(otp_code=otp)
    assert ok is False and cid is None and "expired" in msg.lower()

    assert await repo.verify_device_token(other_tok) is None


@pytest.mark.asyncio
async def test_account_lease_repo_integrity_race_and_deleted_on_renew() -> None:
    # Covers 446-452 (IntegrityError race in acquire_lease), 477->479 (existing None after CAS rowcount=1)
    now = datetime.now(timezone.utc)
    holder = AccountExecutionLease(
        account_key="acct-1",
        holder_node_id="node-b",
        holder_node_tag="TAGB",
        holder_label="Peer",
        holder_mode="paper",
        acquired_at=now,
        heartbeat_at=now,
        expires_at=now + timedelta(seconds=90),
    )

    class _AcquireRaceSess:
        def __init__(self) -> None:
            self._sel = 0

        async def execute(self, *_a: object, **_k: object) -> object:
            self._sel += 1
            return _exec_result(scalar=None if self._sel == 1 else holder)

        def begin_nested(self) -> _NestedTx:
            return _NestedTx()

        def add(self, _row: object) -> None:
            return None

        async def flush(self) -> None:
            raise IntegrityError("INSERT", {}, Exception("dup"))

        async def commit(self) -> None:
            return None

    class _RenewDeletedSess:
        def __init__(self) -> None:
            self.refresh = AsyncMock()

        async def execute(self, *_a: object, **_k: object) -> object:
            return _exec_result(rowcount=1)

        async def get(self, _cls: object, _key: str) -> object:
            return None

        async def commit(self) -> None:
            return None

    repo_acq = SqlAlchemyAccountLeaseRepository(tx_opener=lambda: _DummyTx(_AcquireRaceSess()))
    acquired, lease = await repo_acq.acquire_lease(
        account_key="acct-1",
        holder_node_id="node-a",
        holder_node_tag="TAGA",
        holder_label="Local",
        holder_mode="paper",
    )
    assert acquired is False and lease is not None and lease.holder_node_id == "node-b"

    renew_sess = _RenewDeletedSess()
    repo_ren = SqlAlchemyAccountLeaseRepository(tx_opener=lambda: _DummyTx(renew_sess))
    renewed, dto = await repo_ren.renew_lease(account_key="acct-1", holder_node_id="node-a")
    assert renewed is True and dto is None
    assert renew_sess.refresh.await_count == 0
