# ==============================================================================
# File: infrastructure/database/repositories/delivery_ledger_repo.py
# Description: Canonical SQLAlchemy Delivery Ledger Repository (delivery_records)
# ==============================================================================

from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any, Callable, Optional

from sqlalchemy import func, or_, select

from monika.domain.ports.delivery_ledger_port import (
    DeliveryEntry,
    DeliveryStatus,
    compute_idempotency_key,
    extract_flood_wait,
)
from monika.infrastructure.database.db import AsyncSessionLocal
from monika.infrastructure.database.domain_models.system import DeliveryRecord

logger = logging.getLogger("TradingAgent.Infra.DeliveryLedgerRepo")


def _row_to_entry(row: DeliveryRecord) -> DeliveryEntry:
    return DeliveryEntry(
        idempotency_key=row.idempotency_key,
        platform=row.platform,
        recipient_id=row.recipient_id,
        payload_hash=row.payload_hash,
        status=DeliveryStatus(row.status),
        attempts=int(row.attempts or 0),
        max_attempts=int(row.max_attempts or 3),
        created_at=float(row.created_at),
        updated_at=float(row.updated_at),
        delivered_at=float(row.delivered_at) if row.delivered_at is not None else None,
        error_message=row.error_message,
        payload_json=row.payload_json,
        flood_not_before=float(row.flood_not_before or 0.0),
    )


class SqlAlchemyDeliveryLedgerRepository:
    """Async repository over canonical `delivery_records` table (idempotent + 429 flood-aware)."""

    def __init__(self, session_factory: Optional[Callable[[], Any]] = None) -> None:
        self._session_factory = session_factory or AsyncSessionLocal

    @staticmethod
    def extract_flood_wait(error_str: str, default: float = 30.0) -> Optional[float]:
        return extract_flood_wait(error_str, default=default)

    @staticmethod
    def generate_idempotency_key(platform: str, recipient_id: str, content: str) -> str:
        return compute_idempotency_key(platform, recipient_id, content)

    async def register_intent(
        self,
        idempotency_key: str,
        platform: str,
        recipient_id: str,
        payload: Any,
        max_attempts: int = 3,
    ) -> tuple[bool, Optional[DeliveryEntry]]:
        payload_str = json.dumps(payload, sort_keys=True) if not isinstance(payload, str) else payload
        p_hash = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()
        now = time.time()

        async with self._session_factory() as session:
            existing = await session.get(DeliveryRecord, idempotency_key)
            if existing is not None:
                entry = _row_to_entry(existing)
                if entry.status == DeliveryStatus.DELIVERED:
                    return False, entry
                return True, entry

            rec = DeliveryRecord(
                idempotency_key=idempotency_key,
                platform=platform[:32],
                recipient_id=str(recipient_id)[:128],
                payload_hash=p_hash,
                status=DeliveryStatus.PENDING.value,
                attempts=0,
                max_attempts=max_attempts,
                created_at=now,
                updated_at=now,
                payload_json=payload_str[:4000],
                flood_not_before=0.0,
            )
            session.add(rec)
            await session.commit()
            return True, _row_to_entry(rec)

    async def mark_delivered(self, idempotency_key: str) -> None:
        now = time.time()
        async with self._session_factory() as session:
            rec = await session.get(DeliveryRecord, idempotency_key)
            if rec is None:
                return
            rec.status = DeliveryStatus.DELIVERED.value
            rec.delivered_at = now
            rec.updated_at = now
            rec.attempts = int(rec.attempts or 0) + 1
            await session.commit()

    async def mark_flood_delayed(self, idempotency_key: str, wait_seconds: float) -> None:
        now = time.time()
        not_before = now + max(float(wait_seconds), 1.0) + 0.5
        async with self._session_factory() as session:
            rec = await session.get(DeliveryRecord, idempotency_key)
            if rec is None:
                return
            rec.flood_not_before = not_before
            rec.updated_at = now
            rec.error_message = f"Flood control wait: {wait_seconds:.1f}s"
            await session.commit()

    async def mark_failed(self, idempotency_key: str, error: str) -> DeliveryStatus:
        flood_wait = extract_flood_wait(error)
        if flood_wait is not None:
            await self.mark_flood_delayed(idempotency_key, flood_wait)
            return DeliveryStatus.FAILED

        now = time.time()
        async with self._session_factory() as session:
            rec = await session.get(DeliveryRecord, idempotency_key)
            if rec is None:
                return DeliveryStatus.FAILED
            attempts = int(rec.attempts or 0) + 1
            max_attempts = int(rec.max_attempts or 3)
            new_status = DeliveryStatus.DEAD_LETTER if attempts >= max_attempts else DeliveryStatus.FAILED
            rec.status = new_status.value
            rec.attempts = attempts
            rec.updated_at = now
            rec.error_message = str(error)[:500]
            await session.commit()
            return new_status

    async def get_pending_deliveries(self, limit: int = 50) -> list[DeliveryEntry]:
        now = time.time()
        async with self._session_factory() as session:
            stmt = (
                select(DeliveryRecord)
                .where(
                    DeliveryRecord.status.in_([DeliveryStatus.PENDING.value, DeliveryStatus.FAILED.value]),
                    DeliveryRecord.attempts < DeliveryRecord.max_attempts,
                    or_(DeliveryRecord.flood_not_before.is_(None), DeliveryRecord.flood_not_before <= now),
                )
                .order_by(DeliveryRecord.created_at.asc())
                .limit(limit)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [_row_to_entry(r) for r in rows]

    async def get_record(self, idempotency_key: str) -> Optional[DeliveryEntry]:
        async with self._session_factory() as session:
            rec = await session.get(DeliveryRecord, idempotency_key)
            return _row_to_entry(rec) if rec is not None else None

    async def list_dead_letters(self, limit: int = 50) -> list[DeliveryEntry]:
        async with self._session_factory() as session:
            stmt = (
                select(DeliveryRecord)
                .where(DeliveryRecord.status == DeliveryStatus.DEAD_LETTER.value)
                .order_by(DeliveryRecord.updated_at.desc())
                .limit(limit)
            )
            rows = (await session.execute(stmt)).scalars().all()
            return [_row_to_entry(r) for r in rows]

    async def count_dead_letters(self) -> int:
        async with self._session_factory() as session:
            stmt = select(func.count(DeliveryRecord.idempotency_key)).where(
                DeliveryRecord.status == DeliveryStatus.DEAD_LETTER.value
            )
            val = (await session.execute(stmt)).scalar()
            return int(val or 0)


__all__ = [
    "DeliveryEntry",
    "DeliveryStatus",
    "SqlAlchemyDeliveryLedgerRepository",
    "compute_idempotency_key",
    "extract_flood_wait",
]
