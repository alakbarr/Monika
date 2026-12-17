# ==============================================================================
# File: infrastructure/database/repositories/turn_journal_repository.py
# ==============================================================================

"""SQLAlchemy repository implementing `TurnJournalStorePort` across SQLite and PostgreSQL 16."""

from __future__ import annotations

from contextlib import contextmanager
import json
import logging
from pathlib import Path
import threading
from typing import Iterator, Optional, Sequence, Union

from sqlalchemy import func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from monika.domain.ports.runtime_stores_port import TurnJournalStorePort
from monika.infrastructure.database.models import TurnJournalEntry
from monika.infrastructure.database.sync_engine import (
    create_sync_session_factory,
    ensure_tables_sync,
    get_sync_engine,
)

logger = logging.getLogger("TradingAgent.Infrastructure.TurnJournalRepository")

_JOURNAL_TABLES = ("turn_journals",)
_RECONCILE_EVENT_TYPE = "RECONCILIATION_LOCK"
_RECONCILE_TURN_PREFIX = "__reconcile__:"


def _reconcile_turn_id(session_id: str) -> str:
    return f"{_RECONCILE_TURN_PREFIX}{session_id}"


class SqlAlchemyTurnJournalRepository(TurnJournalStorePort):
    """Unified SQLAlchemy persistence for TurnJournal entries and broker reconciliation locks."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._isolated_engines: dict[str, Engine] = {}
        self._factories: dict[str, sessionmaker[Session]] = {}

    def _resolve_factory(self, db_path: Optional[Union[str, Path]] = None) -> tuple[Engine, sessionmaker[Session]]:
        key = "__canonical__" if db_path is None else str(db_path)
        with self._lock:
            if key in self._isolated_engines:
                return self._isolated_engines[key], self._factories[key]
            is_mem = db_path is not None and str(db_path) == ":memory:"
            eng = get_sync_engine(db_path, isolated=is_mem or db_path is not None)
            ensure_tables_sync(eng, _JOURNAL_TABLES)
            factory = create_sync_session_factory(eng)
            if db_path is not None:
                self._isolated_engines[key] = eng
                self._factories[key] = factory
            return eng, factory

    @contextmanager
    def _session_scope(self, db_path: Optional[Union[str, Path]] = None) -> Iterator[Session]:
        _, factory = self._resolve_factory(db_path)
        with factory() as sess:
            try:
                yield sess
                sess.commit()
            except Exception:
                sess.rollback()
                raise

    def ensure_store(self, db_path: Optional[Union[str, Path]] = None) -> None:
        self._resolve_factory(db_path)

    def get_max_sequence(
        self,
        turn_id: str,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> int:
        with self._lock, self._session_scope(db_path) as sess:
            val = sess.execute(
                select(func.coalesce(func.max(TurnJournalEntry.sequence_num), 0)).where(
                    TurnJournalEntry.turn_id == turn_id
                )
            ).scalar_one_or_none()
            return int(val or 0)

    def append_event(
        self,
        *,
        turn_id: str,
        session_id: str,
        sequence_num: int,
        event_type: str,
        payload_json: str,
        created_at: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        with self._lock, self._session_scope(db_path) as sess:
            sess.add(
                TurnJournalEntry(
                    turn_id=turn_id,
                    session_id=session_id,
                    sequence_num=int(sequence_num),
                    event_type=event_type,
                    payload=payload_json,
                    created_at=float(created_at),
                )
            )

    def has_turn_completed(
        self,
        turn_id: str,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> bool:
        with self._lock, self._session_scope(db_path) as sess:
            row = sess.execute(
                select(TurnJournalEntry.id)
                .where(
                    TurnJournalEntry.turn_id == turn_id,
                    TurnJournalEntry.event_type == "TURN_COMPLETED",
                )
                .limit(1)
            ).first()
            return row is not None

    def is_reconciliation_required(
        self,
        session_id: Optional[str] = None,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> bool:
        if not session_id:
            return False
        with self._lock, self._session_scope(db_path) as sess:
            row = sess.execute(
                select(TurnJournalEntry.id)
                .where(
                    TurnJournalEntry.session_id == session_id,
                    TurnJournalEntry.event_type == _RECONCILE_EVENT_TYPE,
                    TurnJournalEntry.lock_active == 1,
                )
                .limit(1)
            ).first()
            return row is not None

    def mark_reconciliation_required(
        self,
        session_id: str,
        reason: str,
        *,
        created_at: float,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        with self._lock, self._session_scope(db_path) as sess:
            existing = sess.execute(
                select(TurnJournalEntry).where(
                    TurnJournalEntry.session_id == session_id,
                    TurnJournalEntry.event_type == _RECONCILE_EVENT_TYPE,
                )
            ).scalar_one_or_none()
            if existing is not None:
                existing.lock_active = 1
                existing.lock_reason = reason
            else:
                sess.add(
                    TurnJournalEntry(
                        turn_id=_reconcile_turn_id(session_id),
                        session_id=session_id,
                        sequence_num=0,
                        event_type=_RECONCILE_EVENT_TYPE,
                        payload="{}",
                        lock_active=1,
                        lock_reason=reason,
                        created_at=float(created_at),
                    )
                )

    def clear_reconciliation_lock(
        self,
        session_id: Optional[str] = None,
        *,
        db_path: Optional[Union[str, Path]] = None,
        evidence: str = "",
        cleared_at: Optional[float] = None,
    ) -> None:
        with self._lock, self._session_scope(db_path) as sess:
            stmt = select(TurnJournalEntry).where(
                TurnJournalEntry.event_type == _RECONCILE_EVENT_TYPE,
                TurnJournalEntry.lock_active == 1,
            )
            if session_id is not None:
                stmt = stmt.where(TurnJournalEntry.session_id == session_id)
            rows = sess.execute(stmt).scalars().all()
            for row in rows:
                row.lock_active = 0
                row.payload = json.dumps({"cleared_at": cleared_at, "evidence": evidence})

    def list_incomplete_turns(
        self,
        session_id: Optional[str] = None,
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> list[tuple[str, str]]:
        with self._lock, self._session_scope(db_path) as sess:
            stmt = select(TurnJournalEntry.turn_id, TurnJournalEntry.session_id).where(
                TurnJournalEntry.event_type != _RECONCILE_EVENT_TYPE
            )
            if session_id:
                stmt = stmt.where(TurnJournalEntry.session_id == session_id)
            rows = sess.execute(stmt.distinct()).all()
            return [(str(r[0]), str(r[1])) for r in rows]

    def list_turn_entries(
        self,
        turn_id: str,
        *,
        session_id: Optional[str] = None,
        db_path: Optional[Union[str, Path]] = None,
    ) -> list[dict[str, object]]:
        with self._lock, self._session_scope(db_path) as sess:
            stmt = select(TurnJournalEntry).where(
                TurnJournalEntry.turn_id == turn_id,
                TurnJournalEntry.event_type != _RECONCILE_EVENT_TYPE,
            )
            if session_id is not None:
                stmt = stmt.where(TurnJournalEntry.session_id == session_id)
            stmt = stmt.order_by(TurnJournalEntry.sequence_num.asc())
            rows = sess.execute(stmt).scalars().all()
            return [
                {
                    "id": int(r.id),
                    "turn_id": str(r.turn_id),
                    "session_id": str(r.session_id),
                    "sequence_num": int(r.sequence_num),
                    "event_type": str(r.event_type),
                    "payload": str(r.payload),
                    "created_at": float(r.created_at),
                }
                for r in rows
            ]

    def mark_turns_interrupted(
        self,
        entries: Sequence[tuple[str, str, int, str, float]],
        locks: Sequence[tuple[str, str, float]],
        *,
        db_path: Optional[Union[str, Path]] = None,
    ) -> None:
        with self._lock, self._session_scope(db_path) as sess:
            for s_id, reason, created_ts in locks:
                existing = sess.execute(
                    select(TurnJournalEntry).where(
                        TurnJournalEntry.session_id == s_id,
                        TurnJournalEntry.event_type == _RECONCILE_EVENT_TYPE,
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    existing.lock_active = 1
                    existing.lock_reason = reason
                else:
                    sess.add(
                        TurnJournalEntry(
                            turn_id=_reconcile_turn_id(s_id),
                            session_id=s_id,
                            sequence_num=0,
                            event_type=_RECONCILE_EVENT_TYPE,
                            payload="{}",
                            lock_active=1,
                            lock_reason=reason,
                            created_at=float(created_ts),
                        )
                    )
            for t_id, s_id, seq, payload_str, ts in entries:
                sess.add(
                    TurnJournalEntry(
                        turn_id=t_id,
                        session_id=s_id,
                        sequence_num=int(seq),
                        event_type="TURN_INTERRUPTED",
                        payload=payload_str,
                        created_at=float(ts),
                    )
                )

    def close(self, *, db_path: Optional[Union[str, Path]] = None) -> None:
        with self._lock:
            key = "__canonical__" if db_path is None else str(db_path)
            eng = self._isolated_engines.pop(key, None)
            self._factories.pop(key, None)
            if eng is not None:
                try:
                    eng.dispose()
                except Exception as exc:
                    logger.debug("TurnJournal engine dispose skipped: %s", exc)


__all__ = ["SqlAlchemyTurnJournalRepository"]
