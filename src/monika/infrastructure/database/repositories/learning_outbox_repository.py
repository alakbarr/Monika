"""SQLAlchemy repository backing TradeCloseOutboxPort (atomic SQLite + PG16 conditional UPDATE)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, AsyncIterator, Callable, Optional

from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from monika.core.primitives.clock import ensure_utc as _ensure_utc
from monika.domain.ports.learning_outbox_port import (
    OutboxEventType,
    OutboxStatus,
    TradeCloseOutboxRow,
)
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import TradeCloseOutbox


def _normalize_event_type(raw: str) -> OutboxEventType:
    return "partial_tp" if raw == "partial_tp" else "final_close"


_STATUS_MAP: dict[str, OutboxStatus] = {
    "pending": "pending",
    "processing": "processing",
    "done": "done",
    "dead_letter": "dead_letter",
}


def _normalize_status(raw: str) -> OutboxStatus:
    return _STATUS_MAP.get(raw, "pending")


def _to_row_dto(model: TradeCloseOutbox) -> TradeCloseOutboxRow:
    now_fallback = datetime.now(timezone.utc)
    return TradeCloseOutboxRow(
        id=int(model.id),
        idempotency_key=str(model.idempotency_key),
        event_type=_normalize_event_type(str(model.event_type)),
        is_paper=bool(model.is_paper),
        symbol=str(model.symbol),
        position_id=int(model.position_id) if model.position_id is not None else None,
        paper_trade_id=int(model.paper_trade_id) if model.paper_trade_id is not None else None,
        broker_ticket=int(model.broker_ticket) if model.broker_ticket is not None else None,
        payload_json=str(model.payload_json),
        status=_normalize_status(str(model.status)),
        attempts=int(model.attempts or 0),
        max_attempts=int(model.max_attempts or 5),
        lease_until=_ensure_utc(model.lease_until),
        last_error=str(model.last_error) if model.last_error is not None else None,
        created_at=_ensure_utc(model.created_at) or now_fallback,
        updated_at=_ensure_utc(model.updated_at) or now_fallback,
        processed_at=_ensure_utc(model.processed_at),
    )


class SqlAlchemyLearningOutboxRepository:
    """SQLAlchemy repository implementing TradeCloseOutboxPort with SAVEPOINT dedupe & atomic lease claim."""

    def __init__(self, *, tx_opener: Optional[Callable[[], Any]] = None) -> None:
        self._tx_opener = tx_opener

    @asynccontextmanager
    async def _write_tx(self) -> AsyncIterator[Any]:
        if callable(self._tx_opener):
            async with self._tx_opener() as sess:
                yield sess
            return
        async with db_mod.get_write_session() as sess:
            yield sess

    @asynccontextmanager
    async def _read_tx(self) -> AsyncIterator[Any]:
        if callable(self._tx_opener):
            async with self._tx_opener() as sess:
                yield sess
            return
        async with db_mod.get_read_session() as sess:
            yield sess

    async def _insert_in_session(
        self,
        sess: Any,
        *,
        idempotency_key: str,
        event_type: OutboxEventType,
        is_paper: bool,
        symbol: str,
        payload_json: str,
        position_id: int | None,
        paper_trade_id: int | None,
        broker_ticket: int | None,
        max_attempts: int,
    ) -> bool:
        now = datetime.now(timezone.utc)
        row = TradeCloseOutbox(
            idempotency_key=idempotency_key,
            event_type=event_type,
            is_paper=bool(is_paper),
            symbol=symbol.strip().upper(),
            position_id=position_id,
            paper_trade_id=paper_trade_id,
            broker_ticket=broker_ticket,
            payload_json=payload_json,
            status="pending",
            attempts=0,
            max_attempts=max(1, int(max_attempts)),
            lease_until=None,
            last_error=None,
            created_at=now,
            updated_at=now,
            processed_at=None,
        )
        try:
            async with sess.begin_nested():
                sess.add(row)
                await sess.flush()
            return True
        except IntegrityError:
            return False

    async def enqueue_event(
        self,
        *,
        idempotency_key: str,
        event_type: OutboxEventType,
        is_paper: bool,
        symbol: str,
        payload_json: str,
        position_id: int | None = None,
        paper_trade_id: int | None = None,
        broker_ticket: int | None = None,
        max_attempts: int = 5,
        tx: object | None = None,
    ) -> bool:
        """Persist a new outbox event idempotently (SAVEPOINT guards PG16 transactions)."""
        if tx is not None:
            return await self._insert_in_session(
                tx,
                idempotency_key=idempotency_key,
                event_type=event_type,
                is_paper=is_paper,
                symbol=symbol,
                payload_json=payload_json,
                position_id=position_id,
                paper_trade_id=paper_trade_id,
                broker_ticket=broker_ticket,
                max_attempts=max_attempts,
            )
        async with self._write_tx() as sess:
            inserted = await self._insert_in_session(
                sess,
                idempotency_key=idempotency_key,
                event_type=event_type,
                is_paper=is_paper,
                symbol=symbol,
                payload_json=payload_json,
                position_id=position_id,
                paper_trade_id=paper_trade_id,
                broker_ticket=broker_ticket,
                max_attempts=max_attempts,
            )
            await sess.commit()
            return inserted

    async def claim_pending_batch(
        self,
        *,
        limit: int = 20,
        lease_seconds: int = 300,
        now_utc: datetime | None = None,
    ) -> list[TradeCloseOutboxRow]:
        """Atomically claim up to ``limit`` claimable rows via conditional UPDATE (SQLite + PG16 safe)."""
        eff_limit = max(1, int(limit))
        now = _ensure_utc(now_utc) or datetime.now(timezone.utc)
        lease_until = now + timedelta(seconds=max(1, int(lease_seconds)))
        claimable = and_(
            TradeCloseOutbox.attempts < TradeCloseOutbox.max_attempts,
            or_(
                and_(
                    TradeCloseOutbox.status == "pending",
                    or_(TradeCloseOutbox.lease_until.is_(None), TradeCloseOutbox.lease_until <= now),
                ),
                and_(
                    TradeCloseOutbox.status == "processing",
                    TradeCloseOutbox.lease_until.is_not(None),
                    TradeCloseOutbox.lease_until <= now,
                ),
            ),
        )
        claimed_ids: list[int] = []
        async with self._write_tx() as sess:
            cand_stmt = (
                select(TradeCloseOutbox.id)
                .where(claimable)
                .order_by(TradeCloseOutbox.created_at.asc(), TradeCloseOutbox.id.asc())
                .limit(eff_limit)
            )
            cand_ids = [int(x) for x in (await sess.execute(cand_stmt)).scalars().all()]
            for cid in cand_ids:
                upd_stmt = (
                    update(TradeCloseOutbox)
                    .where(and_(TradeCloseOutbox.id == cid, claimable))
                    .values(
                        status="processing",
                        attempts=TradeCloseOutbox.attempts + 1,
                        lease_until=lease_until,
                        updated_at=now,
                    )
                )
                res = await sess.execute(upd_stmt)
                if getattr(res, "rowcount", 0) == 1:
                    claimed_ids.append(cid)
            await sess.commit()
            if not claimed_ids:
                return []
            rows_stmt = (
                select(TradeCloseOutbox)
                .where(TradeCloseOutbox.id.in_(claimed_ids))
                .order_by(TradeCloseOutbox.created_at.asc(), TradeCloseOutbox.id.asc())
            )
            models = list((await sess.execute(rows_stmt)).scalars().all())
            return [_to_row_dto(m) for m in models]

    async def mark_done(
        self,
        outbox_id: int,
        *,
        now_utc: datetime | None = None,
    ) -> bool:
        """Mark an outbox row as completed."""
        now = _ensure_utc(now_utc) or datetime.now(timezone.utc)
        async with self._write_tx() as sess:
            res = await sess.execute(
                update(TradeCloseOutbox)
                .where(TradeCloseOutbox.id == int(outbox_id))
                .values(
                    status="done",
                    lease_until=None,
                    last_error=None,
                    processed_at=now,
                    updated_at=now,
                )
            )
            await sess.commit()
            return getattr(res, "rowcount", 0) == 1

    async def mark_failed(
        self,
        outbox_id: int,
        *,
        error: str,
        retry_delay_seconds: int = 30,
        now_utc: datetime | None = None,
    ) -> OutboxStatus:
        """Record failure; move to dead_letter once attempts >= max_attempts, else schedule retry."""
        now = _ensure_utc(now_utc) or datetime.now(timezone.utc)
        err_text = str(error or "unknown error")[:1000]
        async with self._write_tx() as sess:
            model = await sess.get(TradeCloseOutbox, int(outbox_id))
            if model is None:
                return "dead_letter"
            next_status: OutboxStatus = (
                "dead_letter" if int(model.attempts or 0) >= int(model.max_attempts or 5) else "pending"
            )
            next_lease = (
                None if next_status == "dead_letter" else now + timedelta(seconds=max(0, int(retry_delay_seconds)))
            )
            model.status = next_status
            model.lease_until = next_lease
            model.last_error = err_text
            model.updated_at = now
            await sess.commit()
            return next_status

    async def prune_terminal(
        self,
        *,
        retention_days: int = 30,
        now_utc: datetime | None = None,
    ) -> int:
        """Delete terminal ('done' or 'dead_letter') rows older than retention_days."""
        now = _ensure_utc(now_utc) or datetime.now(timezone.utc)
        cutoff = now - timedelta(days=max(1, int(retention_days)))
        async with self._write_tx() as sess:
            res = await sess.execute(
                delete(TradeCloseOutbox).where(
                    and_(
                        TradeCloseOutbox.status.in_(("done", "dead_letter")),
                        TradeCloseOutbox.updated_at < cutoff,
                    )
                )
            )
            await sess.commit()
            return int(getattr(res, "rowcount", 0) or 0)

    async def count_by_status(self) -> dict[str, int]:
        """Return counts grouped by outbox status."""
        async with self._read_tx() as sess:
            stmt = select(TradeCloseOutbox.status, func.count(TradeCloseOutbox.id)).group_by(TradeCloseOutbox.status)
            rows = (await sess.execute(stmt)).all()
            return {str(st): int(cnt) for st, cnt in rows}


__all__ = ["SqlAlchemyLearningOutboxRepository"]
