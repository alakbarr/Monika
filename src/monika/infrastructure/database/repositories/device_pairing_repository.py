# ==============================================================================
# File: infrastructure/database/repositories/device_pairing_repository.py
# ==============================================================================

"""SQLAlchemy persistence repositories for DevicePairingStorePort and AccountLeasePort."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import logging
import time
from typing import Any, AsyncIterator, Callable, Optional

from sqlalchemy import select, update

from monika.core.primitives.clock import ensure_utc as _ensure_utc
from monika.core.security.device_tokens import (
    is_device_token,
    verify_device_token_hash,
    verify_otp_hash,
)
from monika.domain.ports.device_pairing_port import (
    OnboardingStateDTO,
    PairedDeviceDTO,
    PairingChallengeDTO,
)
from monika.domain.ports.node_lease_port import AccountLeaseDTO
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import (
    AccountExecutionLease,
    OnboardingState,
    PairedDevice,
    PairingChallenge,
)

logger = logging.getLogger("Monika.Infrastructure.DevicePairingRepository")

_TOUCH_SEEN_MIN_INTERVAL_SECONDS = 60.0


def _to_device_dto(row: PairedDevice) -> PairedDeviceDTO:
    return PairedDeviceDTO(
        id=row.id,
        device_name=row.device_name,
        platform=row.platform,
        token_salt=row.token_salt,
        token_hash=row.token_hash,
        public_key_b64=row.public_key_b64,
        push_token=row.push_token,
        last_ip=row.last_ip,
        last_seen_at=_ensure_utc(row.last_seen_at),
        created_at=_ensure_utc(row.created_at) or datetime.now(timezone.utc),
        revoked_at=_ensure_utc(row.revoked_at),
    )


def _to_challenge_dto(row: PairingChallenge) -> PairingChallengeDTO:
    return PairingChallengeDTO(
        id=row.id,
        otp_salt=row.otp_salt,
        otp_hash=row.otp_hash,
        expires_at=_ensure_utc(row.expires_at) or datetime.now(timezone.utc),
        attempts=int(row.attempts or 0),
        consumed_at=_ensure_utc(row.consumed_at),
        created_at=_ensure_utc(row.created_at) or datetime.now(timezone.utc),
    )


def _to_onboarding_dto(row: OnboardingState) -> OnboardingStateDTO:
    return OnboardingStateDTO(
        id=row.id,
        installation_tier=row.installation_tier,
        deployment_mode=row.deployment_mode,
        steps_json=dict(row.steps_json) if isinstance(row.steps_json, dict) else {},
        tour_completed=bool(row.tour_completed),
        completed_at=_ensure_utc(row.completed_at),
        updated_at=_ensure_utc(row.updated_at) or datetime.now(timezone.utc),
    )


def _to_lease_dto(row: AccountExecutionLease) -> AccountLeaseDTO:
    return AccountLeaseDTO(
        account_key=row.account_key,
        holder_node_id=row.holder_node_id,
        holder_node_tag=row.holder_node_tag,
        holder_label=row.holder_label,
        holder_mode=row.holder_mode,
        acquired_at=_ensure_utc(row.acquired_at) or datetime.now(timezone.utc),
        heartbeat_at=_ensure_utc(row.heartbeat_at) or datetime.now(timezone.utc),
        expires_at=_ensure_utc(row.expires_at) or datetime.now(timezone.utc),
    )


class SqlAlchemyDevicePairingRepository:
    """SQLAlchemy repository backing `DevicePairingStorePort`."""

    def __init__(
        self,
        *,
        tx_opener: Optional[Callable[[], Any]] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._tx_opener = tx_opener
        self._clock = clock
        self._last_seen_write: dict[str, float] = {}

    @asynccontextmanager
    async def _read_tx(self) -> AsyncIterator[Any]:
        if callable(self._tx_opener):
            async with self._tx_opener() as sess:
                yield sess
            return
        async with db_mod.get_read_session() as sess:
            yield sess

    @asynccontextmanager
    async def _write_tx(self) -> AsyncIterator[Any]:
        if callable(self._tx_opener):
            async with self._tx_opener() as sess:
                yield sess
                await sess.commit()
            return
        async with db_mod.get_write_session() as sess:
            yield sess

    async def create_challenge(
        self,
        *,
        challenge_id: str,
        otp_salt: str,
        otp_hash: str,
        expires_at: datetime,
    ) -> PairingChallengeDTO:
        now = datetime.now(timezone.utc)
        row = PairingChallenge(
            id=challenge_id,
            otp_salt=otp_salt,
            otp_hash=otp_hash,
            expires_at=_ensure_utc(expires_at) or now,
            attempts=0,
            consumed_at=None,
            created_at=now,
        )
        async with self._write_tx() as sess:
            sess.add(row)
        return _to_challenge_dto(row)

    async def consume_challenge(
        self,
        *,
        otp_code: str,
        max_attempts: int = 3,
    ) -> tuple[bool, Optional[str], str]:
        now = datetime.now(timezone.utc)
        async with self._write_tx() as sess:
            stmt = (
                select(PairingChallenge)
                .where(
                    PairingChallenge.consumed_at.is_(None),
                    PairingChallenge.expires_at > now,
                    PairingChallenge.attempts < max(1, int(max_attempts)),
                )
                .order_by(PairingChallenge.created_at.desc())
            )
            rows = (await sess.execute(stmt)).scalars().all()
            if not rows:
                return False, None, "No active pairing challenge found or OTP expired."

            matched: Optional[PairingChallenge] = None
            for cand in rows:
                if verify_otp_hash(otp_code, cand.otp_salt, cand.otp_hash):
                    matched = cand
                    break

            if matched is not None:
                upd_res = await sess.execute(
                    update(PairingChallenge)
                    .where(
                        PairingChallenge.id == matched.id,
                        PairingChallenge.consumed_at.is_(None),
                        PairingChallenge.expires_at > now,
                        PairingChallenge.attempts < max(1, int(max_attempts)),
                    )
                    .values(consumed_at=now)
                    .execution_options(synchronize_session=False)
                )
                if int(getattr(upd_res, "rowcount", 0) or 0) != 1:
                    return False, None, "OTP challenge already consumed or expired."
                return True, matched.id, "OTP verified."

            cand_ids = [cand.id for cand in rows]
            await sess.execute(
                update(PairingChallenge)
                .where(
                    PairingChallenge.id.in_(cand_ids),
                    PairingChallenge.consumed_at.is_(None),
                )
                .values(attempts=PairingChallenge.attempts + 1)
                .execution_options(synchronize_session=False)
            )
            return False, None, "Invalid OTP pairing code."

    async def create_device(
        self,
        *,
        device_id: str,
        device_name: str,
        platform: str,
        token_salt: str,
        token_hash: str,
        public_key_b64: Optional[str] = None,
        last_ip: Optional[str] = None,
    ) -> PairedDeviceDTO:
        now = datetime.now(timezone.utc)
        row = PairedDevice(
            id=device_id,
            device_name=device_name[:120],
            platform=platform[:24],
            token_salt=token_salt,
            token_hash=token_hash,
            public_key_b64=public_key_b64,
            push_token=None,
            last_ip=last_ip,
            last_seen_at=now,
            created_at=now,
            revoked_at=None,
        )
        async with self._write_tx() as sess:
            sess.add(row)
        return _to_device_dto(row)

    async def verify_device_token(self, token: str) -> Optional[str]:
        if not is_device_token(token):
            return None
        try:
            async with self._read_tx() as sess:
                stmt = select(PairedDevice).where(PairedDevice.revoked_at.is_(None))
                rows = (await sess.execute(stmt)).scalars().all()
                for row in rows:
                    if verify_device_token_hash(token, row.token_salt, row.token_hash):
                        return row.id
        except Exception as exc:
            logger.warning("[DeviceAuth] Fail-closed device token lookup error: %s", exc)
            return None
        return None

    async def list_devices(self, *, include_revoked: bool = False) -> list[PairedDeviceDTO]:
        async with self._read_tx() as sess:
            stmt = select(PairedDevice).order_by(PairedDevice.created_at.desc())
            if not include_revoked:
                stmt = stmt.where(PairedDevice.revoked_at.is_(None))
            rows = (await sess.execute(stmt)).scalars().all()
            return [_to_device_dto(row) for row in rows]

    async def revoke_device(self, device_id: str) -> bool:
        now = datetime.now(timezone.utc)
        async with self._write_tx() as sess:
            stmt = (
                update(PairedDevice)
                .where(PairedDevice.id == device_id, PairedDevice.revoked_at.is_(None))
                .values(revoked_at=now)
            )
            res = await sess.execute(stmt)
            self._last_seen_write.pop(device_id, None)
            return int(getattr(res, "rowcount", 0) or 0) > 0

    async def update_push_token(self, *, device_id: str, push_token: str) -> bool:
        async with self._write_tx() as sess:
            stmt = (
                update(PairedDevice)
                .where(PairedDevice.id == device_id, PairedDevice.revoked_at.is_(None))
                .values(push_token=push_token[:512])
            )
            res = await sess.execute(stmt)
            return int(getattr(res, "rowcount", 0) or 0) > 0

    async def touch_device_seen(
        self,
        *,
        device_id: str,
        client_ip: Optional[str] = None,
    ) -> None:
        now_mono = self._clock()
        last_written = self._last_seen_write.get(device_id)
        if last_written is not None and (now_mono - last_written) < _TOUCH_SEEN_MIN_INTERVAL_SECONDS:
            return
        now_utc = datetime.now(timezone.utc)
        values: dict[str, Any] = {"last_seen_at": now_utc}
        if client_ip is not None:
            values["last_ip"] = client_ip[:64]
        async with self._write_tx() as sess:
            stmt = update(PairedDevice).where(PairedDevice.id == device_id).values(**values)
            await sess.execute(stmt)
        self._last_seen_write[device_id] = now_mono

    async def get_onboarding_state(self) -> OnboardingStateDTO:
        async with self._read_tx() as sess:
            row = await sess.get(OnboardingState, "singleton")
            if row is not None:
                return _to_onboarding_dto(row)
        now = datetime.now(timezone.utc)
        return OnboardingStateDTO(
            id="singleton",
            installation_tier="trial",
            deployment_mode="local",
            steps_json={},
            tour_completed=False,
            completed_at=None,
            updated_at=now,
        )

    async def upsert_onboarding_state(
        self,
        *,
        installation_tier: Optional[str] = None,
        deployment_mode: Optional[str] = None,
        steps_patch: Optional[dict[str, object]] = None,
        tour_completed: Optional[bool] = None,
        mark_completed: bool = False,
    ) -> OnboardingStateDTO:
        now = datetime.now(timezone.utc)
        async with self._write_tx() as sess:
            row = await sess.get(OnboardingState, "singleton")
            if row is None:
                merged_steps = dict(steps_patch) if steps_patch else {}
                row = OnboardingState(
                    id="singleton",
                    installation_tier=installation_tier or "trial",
                    deployment_mode=deployment_mode or "local",
                    steps_json=merged_steps,
                    tour_completed=bool(tour_completed) if tour_completed is not None else False,
                    completed_at=now if mark_completed else None,
                    updated_at=now,
                )
                sess.add(row)
            else:
                if installation_tier is not None:
                    row.installation_tier = installation_tier
                if deployment_mode is not None:
                    row.deployment_mode = deployment_mode
                if steps_patch:
                    current_steps = dict(row.steps_json) if isinstance(row.steps_json, dict) else {}
                    current_steps.update(steps_patch)
                    row.steps_json = current_steps
                if tour_completed is not None:
                    row.tour_completed = bool(tour_completed)
                if mark_completed and row.completed_at is None:
                    row.completed_at = now
                row.updated_at = now
            return _to_onboarding_dto(row)


class SqlAlchemyAccountLeaseRepository:
    """SQLAlchemy repository backing `AccountLeasePort` for exclusive live broker leases."""

    def __init__(self, *, tx_opener: Optional[Callable[[], Any]] = None) -> None:
        self._tx_opener = tx_opener

    @asynccontextmanager
    async def _read_tx(self) -> AsyncIterator[Any]:
        if callable(self._tx_opener):
            async with self._tx_opener() as sess:
                yield sess
            return
        async with db_mod.get_read_session() as sess:
            yield sess

    @asynccontextmanager
    async def _write_tx(self) -> AsyncIterator[Any]:
        if callable(self._tx_opener):
            async with self._tx_opener() as sess:
                yield sess
                await sess.commit()
            return
        async with db_mod.get_write_session() as sess:
            yield sess

    async def acquire_lease(
        self,
        *,
        account_key: str,
        holder_node_id: str,
        holder_node_tag: str,
        holder_label: str,
        holder_mode: str,
        ttl_seconds: int = 90,
    ) -> tuple[bool, Optional[AccountLeaseDTO]]:
        from sqlalchemy import or_
        from sqlalchemy.exc import IntegrityError

        now = datetime.now(timezone.utc)
        exp = now + timedelta(seconds=max(10, int(ttl_seconds)))
        clean_key = account_key.strip()[:160]
        async with self._write_tx() as sess:
            # RC-19: Attempt atomic CAS UPDATE first (no prior SELECT snapshot pinning on SQLite WAL!).
            cas_res = await sess.execute(
                update(AccountExecutionLease)
                .where(
                    AccountExecutionLease.account_key == clean_key,
                    or_(
                        AccountExecutionLease.holder_node_id == holder_node_id[:64],
                        AccountExecutionLease.expires_at <= now,
                    ),
                )
                .values(
                    holder_node_id=holder_node_id[:64],
                    holder_node_tag=holder_node_tag[:8],
                    holder_label=holder_label[:120],
                    holder_mode=holder_mode[:16],
                    heartbeat_at=now,
                    expires_at=exp,
                )
                .execution_options(synchronize_session=False)
            )
            if int(getattr(cas_res, "rowcount", 0) or 0) == 1:
                row_upd = (
                    await sess.execute(
                        select(AccountExecutionLease).where(AccountExecutionLease.account_key == clean_key)
                    )
                ).scalar_one()
                await sess.refresh(row_upd)
                return True, _to_lease_dto(row_upd)

            existing = (
                await sess.execute(select(AccountExecutionLease).where(AccountExecutionLease.account_key == clean_key))
            ).scalar_one_or_none()
            if existing is not None:
                return False, _to_lease_dto(existing)

            row = AccountExecutionLease(
                account_key=clean_key,
                holder_node_id=holder_node_id[:64],
                holder_node_tag=holder_node_tag[:8],
                holder_label=holder_label[:120],
                holder_mode=holder_mode[:16],
                acquired_at=now,
                heartbeat_at=now,
                expires_at=exp,
            )
            try:
                async with sess.begin_nested():
                    sess.add(row)
                    await sess.flush()
                return True, _to_lease_dto(row)
            except IntegrityError:
                holder = (
                    await sess.execute(
                        select(AccountExecutionLease).where(AccountExecutionLease.account_key == clean_key)
                    )
                ).scalar_one_or_none()
                return False, (_to_lease_dto(holder) if holder is not None else None)

    async def renew_lease(
        self,
        *,
        account_key: str,
        holder_node_id: str,
        ttl_seconds: int = 90,
    ) -> tuple[bool, Optional[AccountLeaseDTO]]:
        now = datetime.now(timezone.utc)
        exp = now + timedelta(seconds=max(10, int(ttl_seconds)))
        clean_key = account_key.strip()[:160]
        async with self._write_tx() as sess:
            cas_res = await sess.execute(
                update(AccountExecutionLease)
                .where(
                    AccountExecutionLease.account_key == clean_key,
                    AccountExecutionLease.holder_node_id == holder_node_id[:64],
                )
                .values(heartbeat_at=now, expires_at=exp)
                .execution_options(synchronize_session=False)
            )
            existing = await sess.get(AccountExecutionLease, clean_key)
            if int(getattr(cas_res, "rowcount", 0) or 0) != 1:
                return False, (_to_lease_dto(existing) if existing is not None else None)
            if existing is not None:
                await sess.refresh(existing)
            return True, (_to_lease_dto(existing) if existing is not None else None)

    async def release_lease(self, *, account_key: str, holder_node_id: str) -> bool:
        from sqlalchemy import delete

        clean_key = account_key.strip()[:160]
        async with self._write_tx() as sess:
            res = await sess.execute(
                delete(AccountExecutionLease)
                .where(
                    AccountExecutionLease.account_key == clean_key,
                    AccountExecutionLease.holder_node_id == holder_node_id[:64],
                )
                .execution_options(synchronize_session=False)
            )
            return int(getattr(res, "rowcount", 0) or 0) > 0

    async def inspect_lease(self, *, account_key: Optional[str] = None) -> Optional[AccountLeaseDTO]:
        now = datetime.now(timezone.utc)
        async with self._read_tx() as sess:
            if account_key:
                row = await sess.get(AccountExecutionLease, account_key.strip()[:160])
                if row is not None and (_ensure_utc(row.expires_at) or now) > now:
                    return _to_lease_dto(row)
                return None
            stmt = (
                select(AccountExecutionLease)
                .where(AccountExecutionLease.expires_at > now)
                .order_by(AccountExecutionLease.heartbeat_at.desc())
            )
            row = (await sess.execute(stmt)).scalars().first()
            return _to_lease_dto(row) if row is not None else None


__all__ = [
    "SqlAlchemyAccountLeaseRepository",
    "SqlAlchemyDevicePairingRepository",
]
