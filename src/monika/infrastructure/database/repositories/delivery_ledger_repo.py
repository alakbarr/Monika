# ==============================================================================
# File: infrastructure/database/repositories/delivery_ledger_repo.py
# Description: Canonical SQLAlchemy Delivery Ledger Repository (delivery_records)
# ==============================================================================

from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any, Callable, Optional, Sequence

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from monika.core.security.log_redactor import redact_sensitive_text
from monika.domain.ports.delivery_ledger_port import (
    DeliveryEntry,
    DeliveryStatus,
    OutboundRecord,
    compute_idempotency_key,
    extract_flood_wait,
    html_to_plain_summary,
)
from monika.infrastructure.database.db import AsyncSessionLocal, get_write_session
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

    def _write_session_cm(self) -> Any:
        if self._session_factory is AsyncSessionLocal:
            return get_write_session()
        return self._session_factory()

    async def register_intent(
        self,
        idempotency_key: str,
        platform: str,
        recipient_id: str,
        payload: Any,
        max_attempts: int = 3,
    ) -> tuple[bool, Optional[DeliveryEntry]]:
        raw_payload = json.dumps(payload, sort_keys=True, default=str) if not isinstance(payload, str) else payload
        payload_str = redact_sensitive_text(raw_payload)
        p_hash = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()
        now = time.time()

        async with self._write_session_cm() as session:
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
                payload_json=payload_str[:16000],
                flood_not_before=0.0,
            )
            try:
                if isinstance(session, AsyncSession):
                    async with session.begin_nested():
                        session.add(rec)
                        await session.flush()
                else:
                    session.add(rec)
                await session.commit()
                return True, _row_to_entry(rec)
            except IntegrityError:
                await session.rollback()
                raced = await session.get(DeliveryRecord, idempotency_key)
                if raced is None:
                    raise
                entry = _row_to_entry(raced)
                return (entry.status != DeliveryStatus.DELIVERED), entry

    async def mark_delivered(self, idempotency_key: str) -> None:
        now = time.time()
        async with self._write_session_cm() as session:
            await session.execute(
                update(DeliveryRecord)
                .where(DeliveryRecord.idempotency_key == idempotency_key)
                .values(
                    status=DeliveryStatus.DELIVERED.value,
                    delivered_at=now,
                    updated_at=now,
                    attempts=func.coalesce(DeliveryRecord.attempts, 0) + 1,
                )
                .execution_options(synchronize_session=False)
            )
            await session.commit()

    async def mark_flood_delayed(self, idempotency_key: str, wait_seconds: float) -> None:
        now = time.time()
        not_before = now + max(float(wait_seconds), 1.0) + 0.5
        async with self._write_session_cm() as session:
            await session.execute(
                update(DeliveryRecord)
                .where(DeliveryRecord.idempotency_key == idempotency_key)
                .values(
                    flood_not_before=not_before,
                    updated_at=now,
                    error_message=f"Flood control wait: {wait_seconds:.1f}s",
                )
                .execution_options(synchronize_session=False)
            )
            await session.commit()

    async def mark_failed(self, idempotency_key: str, error: str) -> DeliveryStatus:
        flood_wait = extract_flood_wait(error)
        if flood_wait is not None:
            await self.mark_flood_delayed(idempotency_key, flood_wait)
            return DeliveryStatus.FAILED

        now = time.time()
        async with self._write_session_cm() as session:
            res = await session.execute(
                update(DeliveryRecord)
                .where(DeliveryRecord.idempotency_key == idempotency_key)
                .values(
                    attempts=func.coalesce(DeliveryRecord.attempts, 0) + 1,
                    updated_at=now,
                    error_message=str(error)[:500],
                )
                .execution_options(synchronize_session=False)
            )
            if getattr(res, "rowcount", 0) == 0:
                await session.commit()
                return DeliveryStatus.FAILED
            rec = (
                await session.execute(
                    select(DeliveryRecord.attempts, DeliveryRecord.max_attempts).where(
                        DeliveryRecord.idempotency_key == idempotency_key
                    )
                )
            ).first()
            attempts = int((rec[0] if rec else 1) or 1)
            max_attempts = int((rec[1] if rec else 3) or 3)
            new_status = DeliveryStatus.DEAD_LETTER if attempts >= max_attempts else DeliveryStatus.FAILED
            await session.execute(
                update(DeliveryRecord)
                .where(DeliveryRecord.idempotency_key == idempotency_key)
                .values(status=new_status.value, updated_at=now)
                .execution_options(synchronize_session=False)
            )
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

    async def record_delivered_message(
        self,
        *,
        platform: str,
        recipient_id: str,
        category: str,
        title: str,
        plain_text: str,
        metadata: Optional[dict[str, Any]] = None,
        tx: Optional[object] = None,
    ) -> str:
        """Persist a redacted delivered system outbound message/artifact/command output."""
        now = time.time()
        safe_title = redact_sensitive_text(str(title or ""))[:180]
        safe_plain = redact_sensitive_text(str(plain_text or ""))[:12000]
        payload_obj: dict[str, Any] = {
            "category": str(category or "system_info")[:48],
            "title": safe_title,
            "plain_text": safe_plain,
        }
        if metadata:
            payload_obj["metadata"] = metadata
        payload_str = redact_sensitive_text(json.dumps(payload_obj, ensure_ascii=False, default=str))[:16000]
        p_hash = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()
        idem_key = hashlib.sha256(
            f"{platform}:{recipient_id}:{category}:{time.time_ns()}:{p_hash[:16]}".encode("utf-8")
        ).hexdigest()
        rec = DeliveryRecord(
            idempotency_key=idem_key,
            platform=str(platform or "telegram")[:32],
            recipient_id=str(recipient_id or "default")[:128],
            payload_hash=p_hash,
            status=DeliveryStatus.DELIVERED.value,
            attempts=1,
            max_attempts=1,
            created_at=now,
            updated_at=now,
            delivered_at=now,
            payload_json=payload_str,
            flood_not_before=0.0,
        )
        if tx is not None:
            session: Any = tx
            session.add(rec)
            await session.flush()
            return idem_key
        async with self._session_factory() as session:
            session.add(rec)
            await session.commit()
        return idem_key

    async def list_recent_delivered(
        self,
        *,
        recipient_ids: Sequence[str],
        since_ts: float,
        category: Optional[str] = None,
        query: Optional[str] = None,
        limit: int = 10,
        tx: Optional[object] = None,
    ) -> list[OutboundRecord]:
        """Return newest-first delivered outbound records scoped strictly to `recipient_ids`."""
        clean_ids = [str(r).strip() for r in recipient_ids if str(r or "").strip()]
        if not clean_ids:
            return []
        eff_limit = max(1, min(int(limit or 10), 50))
        ts_col = func.coalesce(DeliveryRecord.delivered_at, DeliveryRecord.updated_at, DeliveryRecord.created_at)
        stmt = (
            select(DeliveryRecord)
            .where(
                DeliveryRecord.status == DeliveryStatus.DELIVERED.value,
                DeliveryRecord.recipient_id.in_(clean_ids),
                ts_col >= float(since_ts),
            )
            .order_by(ts_col.desc())
            .limit(max(eff_limit * 4, 20))
        )
        if tx is not None:
            session: Any = tx
            rows = (await session.execute(stmt)).scalars().all()
        else:
            async with self._session_factory() as session:
                rows = (await session.execute(stmt)).scalars().all()

        cat_filter = str(category or "").strip().lower()
        q_tokens = [tok for tok in str(query or "").lower().split() if len(tok) >= 2]
        out: list[OutboundRecord] = []
        for r in rows:
            raw_pj = getattr(r, "payload_json", None) or ""
            parsed: Any = None
            if isinstance(raw_pj, str) and raw_pj.strip().startswith("{"):
                try:
                    parsed = json.loads(raw_pj)
                except ValueError:
                    parsed = None
            rec_meta: dict[str, Any] = {}
            if isinstance(parsed, dict):
                rec_cat = str(parsed.get("category") or "system_info")
                rec_title = str(parsed.get("title") or parsed.get("prefix") or "")
                rec_plain = str(parsed.get("plain_text") or "")
                raw_meta = parsed.get("metadata")
                if isinstance(raw_meta, dict):
                    rec_meta = {str(k): v for k, v in raw_meta.items()}
            else:
                rec_cat = "system_info"
                rec_title, rec_plain = html_to_plain_summary(str(raw_pj))

            if not rec_plain and not rec_title:
                continue
            if cat_filter and rec_cat.lower() != cat_filter:
                continue
            if q_tokens:
                haystack = f"{rec_cat} {rec_title} {rec_plain}".lower()
                if not all(tok in haystack for tok in q_tokens):
                    continue

            deliv_ts = float(
                getattr(r, "delivered_at", None)
                or getattr(r, "updated_at", None)
                or getattr(r, "created_at", 0.0)
                or 0.0
            )
            out.append(
                OutboundRecord(
                    idempotency_key=str(r.idempotency_key),
                    platform=str(r.platform),
                    recipient_id=str(r.recipient_id),
                    category=rec_cat,
                    title=rec_title,
                    plain_text=rec_plain,
                    delivered_at=deliv_ts,
                    metadata=rec_meta,
                )
            )
            if len(out) >= eff_limit:
                break
        return out


__all__ = [
    "DeliveryEntry",
    "DeliveryStatus",
    "OutboundRecord",
    "SqlAlchemyDeliveryLedgerRepository",
    "compute_idempotency_key",
    "extract_flood_wait",
]
