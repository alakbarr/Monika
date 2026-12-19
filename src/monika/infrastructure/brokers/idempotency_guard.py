"""
File: execution/idempotency_guard.py
PR-15: Idempotency Guard & Order-Position Deduplication Engine for Monika.
Guarantees at-most-once execution for all trade proposals and orders across restarts,
network reconnects, and concurrent scheduler triggers.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
import inspect
import json
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)
from monika.core.primitives.async_locks import LoopBoundAsyncLock

logger = logging.getLogger("TradingAgent.Execution.IdempotencyGuard")


class IdempotencyState(str, Enum):
    IN_FLIGHT = "IN_FLIGHT"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    AMBIGUOUS_RECONCILE = "AMBIGUOUS_RECONCILE"
    EXPIRED = "EXPIRED"


_NON_RECLAIMABLE_LIVE_STATES = frozenset(
    {
        IdempotencyState.IN_FLIGHT.value,
        IdempotencyState.COMPLETED.value,
        IdempotencyState.FAILED.value,
    }
)


@dataclass
class IdempotencyRecord:
    key: str
    symbol: str
    direction: str
    state: IdempotencyState
    ticket: Optional[int] = None
    nonce: Optional[str] = None
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def is_expired(self, now: Optional[float] = None) -> bool:
        if self.state == IdempotencyState.AMBIGUOUS_RECONCILE:
            return False
        t = now or time.time()
        return self.expires_at > 0 and t > self.expires_at


class IdempotencyGuard(metaclass=ContainerSingletonMeta):
    """
    In-memory and DB-backed idempotency sentinel preventing duplicate order placement.
    Handles network dropouts, retry storms, and broker disconnect race conditions.
    """

    _singleton_key = "singleton:idempotency_guard"
    DEFAULT_TTL_SECONDS = 90.0  # In-flight timeout window
    COMPLETION_COOLDOWN_SECONDS = 300.0  # Retain completed keys for 5 minutes
    FAILURE_COOLDOWN_SECONDS = 30.0  # Retain definitive rejection cooldown for 30 seconds
    AMBIGUOUS_HOLD_SECONDS = 3600.0  # DB display TTL; AMBIGUOUS_RECONCILE never auto-expires

    def __init__(self) -> None:
        self._records: Dict[str, IdempotencyRecord] = {}
        self._lock = LoopBoundAsyncLock()

    @classmethod
    def generate_key(
        cls,
        symbol: str,
        direction: str,
        entry_price: float,
        analysis_id: Optional[int] = None,
        proposal_id: Optional[str] = None,
        time_bucket_minutes: int = 15,
    ) -> str:
        """
        Derives a deterministic idempotency key.
        Uses proposal_id if present; otherwise quantizes price and time to 15-minute buckets.
        """
        sym = symbol.strip().upper()
        dir_clean = direction.strip().upper()

        if proposal_id:
            raw = f"prop_{proposal_id}_{sym}_{dir_clean}"
            return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

        if analysis_id:
            raw = f"aid_{analysis_id}_{sym}_{dir_clean}"
            return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

        bucket = int(time.time() // (time_bucket_minutes * 60))
        px_quant = round(entry_price, 4)
        raw = f"quant_{sym}_{dir_clean}_{px_quant}_{bucket}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    @staticmethod
    def _rejection_for_record(key: str, record: IdempotencyRecord, now: float, *, from_db: bool = False) -> str:
        if record.state == IdempotencyState.AMBIGUOUS_RECONCILE:
            suffix = " in database" if from_db else ""
            return f"Order {key} is AMBIGUOUS_RECONCILE{suffix}; broker reconciliation required"
        if record.state == IdempotencyState.COMPLETED:
            return f"Order {key} already COMPLETED with MT5 ticket #{record.ticket}"
        if record.state == IdempotencyState.FAILED:
            remaining = max(0.0, record.expires_at - now)
            return f"Order {key} is in FAILED cooldown ({remaining:.1f}s remaining)"
        if from_db:
            return f"Order {key} is already IN_FLIGHT in database"
        return f"Order {key} is already IN_FLIGHT (created {now - record.created_at:.1f}s ago)"

    async def acquire_lock(
        self,
        key: str,
        symbol: str,
        direction: str,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        metadata: Optional[Dict[str, Any]] = None,
        require_durable: bool = True,
    ) -> Tuple[bool, Optional[str]]:
        """
        Attempts to acquire execution exclusivity for a given idempotency key.
        Fails closed when DB persistence fails unless ``require_durable=False``.
        Uses SQLite ``BEGIN IMMEDIATE`` + atomic CAS ``UPDATE`` + ``SAVEPOINT`` insert
        to eliminate cross-process TOCTOU reclamation races.
        """
        now = time.time()
        async with self._lock:
            self._cleanup_expired(now)

            record = self._records.get(key)
            if record is not None:
                if record.state == IdempotencyState.AMBIGUOUS_RECONCILE:
                    return False, self._rejection_for_record(key, record, now)
                if record.state.value in _NON_RECLAIMABLE_LIVE_STATES and not record.is_expired(now):
                    return False, self._rejection_for_record(key, record, now)

            sym_clean = symbol.strip().upper()
            dir_clean = direction.strip().upper()
            raw_nonce = (metadata or {}).get("nonce")
            nonce_val = str(raw_nonce).strip() if raw_nonce is not None and str(raw_nonce).strip() else None
            now_dt = datetime.fromtimestamp(now, tz=timezone.utc)
            exp_dt = datetime.fromtimestamp(now + ttl_seconds, tz=timezone.utc)
            payload_hash = hashlib.sha256(
                json.dumps(
                    {"symbol": sym_clean, "direction": dir_clean, "metadata": metadata or {}},
                    sort_keys=True,
                    default=str,
                ).encode("utf-8")
            ).hexdigest()

            try:
                from sqlalchemy import or_, select, update
                from sqlalchemy.exc import IntegrityError
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                async with get_session(immediate_write=True) as session:
                    bind = getattr(session, "bind", None) or (
                        session.get_bind() if hasattr(session, "get_bind") else None
                    )
                    is_pg = getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"
                    stmt = select(IdempotencyInFlight).where(IdempotencyInFlight.idempotency_key == key)
                    if is_pg:
                        stmt = stmt.with_for_update()
                    db_row = (await session.execute(stmt)).scalar_one_or_none()
                    if db_row is not None:
                        db_status = str(db_row.status or "")
                        db_exp = db_row.expires_at
                        if db_exp.tzinfo is None:
                            db_exp = db_exp.replace(tzinfo=timezone.utc)
                        db_created = db_row.created_at
                        if db_created.tzinfo is None:
                            db_created = db_created.replace(tzinfo=timezone.utc)

                        is_ambiguous = db_status == IdempotencyState.AMBIGUOUS_RECONCILE.value
                        is_live = db_status in _NON_RECLAIMABLE_LIVE_STATES and db_exp.timestamp() > now
                        if is_ambiguous or is_live:
                            state_enum = (
                                IdempotencyState.AMBIGUOUS_RECONCILE if is_ambiguous else IdempotencyState(db_status)
                            )
                            hydrated = IdempotencyRecord(
                                key=key,
                                symbol=db_row.symbol,
                                direction=db_row.action,
                                state=state_enum,
                                ticket=db_row.ticket,
                                nonce=getattr(db_row, "nonce", None) or nonce_val,
                                created_at=db_created.timestamp(),
                                expires_at=db_exp.timestamp(),
                                metadata=metadata or {},
                            )
                            self._records[key] = hydrated
                            return False, self._rejection_for_record(key, hydrated, now, from_db=True)

                        # Atomic optimistic CAS reclaim (prevents multi-process SQLite TOCTOU).
                        update_values: Dict[str, Any] = {
                            "symbol": sym_clean,
                            "action": dir_clean,
                            "status": IdempotencyState.IN_FLIGHT.value,
                            "ticket": None,
                            "payload_hash": payload_hash,
                            "created_at": now_dt,
                            "expires_at": exp_dt,
                        }
                        if hasattr(db_row, "nonce"):
                            update_values["nonce"] = nonce_val
                        cas_stmt = (
                            update(IdempotencyInFlight)
                            .where(
                                IdempotencyInFlight.idempotency_key == key,
                                IdempotencyInFlight.status != IdempotencyState.AMBIGUOUS_RECONCILE.value,
                                or_(
                                    IdempotencyInFlight.expires_at <= now_dt,
                                    IdempotencyInFlight.status == IdempotencyState.EXPIRED.value,
                                ),
                            )
                            .values(**update_values)
                            .execution_options(synchronize_session=False)
                        )
                        cas_res = await session.execute(cas_stmt)
                        raw_rc = getattr(cas_res, "rowcount", None)
                        if isinstance(raw_rc, int) and not isinstance(raw_rc, bool) and raw_rc != 1:
                            await session.rollback()
                            return False, f"Order {key} concurrent database lock conflict"
                        await session.commit()
                    else:
                        new_row = IdempotencyInFlight(
                            idempotency_key=key,
                            symbol=sym_clean,
                            action=dir_clean,
                            status=IdempotencyState.IN_FLIGHT.value,
                            ticket=None,
                            nonce=nonce_val,
                            payload_hash=payload_hash,
                            created_at=now_dt,
                            expires_at=exp_dt,
                        )
                        try:
                            from sqlalchemy.ext.asyncio import AsyncSession

                            sess_obj: object = session
                            if isinstance(sess_obj, AsyncSession):
                                async with sess_obj.begin_nested():
                                    sess_obj.add(new_row)
                                    await sess_obj.flush()
                            else:
                                session.add(new_row)
                                flush_fn = getattr(sess_obj, "flush", None)
                                if callable(flush_fn):
                                    flush_res = flush_fn()
                                    if inspect.isawaitable(flush_res):
                                        await flush_res
                            await session.commit()
                        except IntegrityError:
                            await session.rollback()
                            return False, f"Order {key} concurrent database lock conflict"
            except Exception as db_err:
                if require_durable:
                    logger.error(f"DB lock acquisition failed-closed for idempotency key {key}: {db_err}")
                    return False, f"DB_UNAVAILABLE: {db_err}"
                logger.debug(f"DB lock acquisition skipped (require_durable=False) for {key}: {db_err}")

            self._records[key] = IdempotencyRecord(
                key=key,
                symbol=sym_clean,
                direction=dir_clean,
                state=IdempotencyState.IN_FLIGHT,
                nonce=nonce_val,
                created_at=now,
                expires_at=now + ttl_seconds,
                metadata=metadata or {},
            )
            logger.info(f"[{symbol}] Idempotency lock acquired for key={key} (TTL={ttl_seconds}s)")
            return True, None

    async def mark_completed(
        self,
        key: str,
        ticket: Optional[int],
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Marks in-flight order as executed with assigned broker ticket (or None for synthetic paper)."""
        now = time.time()
        async with self._lock:
            rec = self._records.get(key)
            if rec is not None:
                rec.state = IdempotencyState.COMPLETED
                rec.ticket = ticket
                rec.expires_at = now + self.COMPLETION_COOLDOWN_SECONDS
                if metadata:
                    rec.metadata.update(metadata)
            else:
                rec = IdempotencyRecord(
                    key=key,
                    symbol="UNKNOWN",
                    direction="UNKNOWN",
                    state=IdempotencyState.COMPLETED,
                    ticket=ticket,
                    created_at=now,
                    expires_at=now + self.COMPLETION_COOLDOWN_SECONDS,
                    metadata=metadata or {},
                )
                self._records[key] = rec
            logger.info(f"Idempotency key={key} marked COMPLETED (ticket=#{ticket})")

            try:
                from sqlalchemy import update
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                now_dt = datetime.fromtimestamp(now, tz=timezone.utc)
                exp_dt = datetime.fromtimestamp(now + self.COMPLETION_COOLDOWN_SECONDS, tz=timezone.utc)
                async with get_session(immediate_write=True) as session:
                    upd = await session.execute(
                        update(IdempotencyInFlight)
                        .where(IdempotencyInFlight.idempotency_key == key)
                        .values(
                            status=IdempotencyState.COMPLETED.value,
                            ticket=ticket,
                            expires_at=exp_dt,
                        )
                        .execution_options(synchronize_session=False)
                    )
                    if int(getattr(upd, "rowcount", 0) or 0) == 0:
                        payload_hash = hashlib.sha256(
                            json.dumps(
                                {"symbol": rec.symbol, "direction": rec.direction, "ticket": ticket},
                                sort_keys=True,
                                default=str,
                            ).encode("utf-8")
                        ).hexdigest()
                        session.add(
                            IdempotencyInFlight(
                                idempotency_key=key,
                                symbol=rec.symbol,
                                action=rec.direction,
                                status=IdempotencyState.COMPLETED.value,
                                ticket=ticket,
                                payload_hash=payload_hash,
                                created_at=now_dt,
                                expires_at=exp_dt,
                            )
                        )
                    await session.commit()
            except Exception as db_err:
                rec.metadata["needs_reconcile"] = True
                logger.critical(
                    f"CRITICAL: DB persist failed for completed idempotency key={key} ticket=#{ticket}; "
                    f"marked needs_reconcile=True: {db_err}"
                )

    async def mark_failed(self, key: str, error: str) -> None:
        """Marks in-flight order as definitively rejected with cooldown preventing rapid retry."""
        now = time.time()
        async with self._lock:
            rec = self._records.get(key)
            if rec is not None and rec.state in (
                IdempotencyState.COMPLETED,
                IdempotencyState.AMBIGUOUS_RECONCILE,
            ):
                logger.warning(f"Ignoring mark_failed for protected idempotency key={key} in state={rec.state.value}")
                return
            if rec is not None:
                rec.state = IdempotencyState.FAILED
                rec.error = error
                rec.expires_at = now + self.FAILURE_COOLDOWN_SECONDS
            logger.warning(f"Idempotency key={key} marked FAILED: {error}")

            try:
                from sqlalchemy import update
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                exp_dt = datetime.fromtimestamp(now + self.FAILURE_COOLDOWN_SECONDS, tz=timezone.utc)
                async with get_session(immediate_write=True) as session:
                    await session.execute(
                        update(IdempotencyInFlight)
                        .where(
                            IdempotencyInFlight.idempotency_key == key,
                            IdempotencyInFlight.status.notin_(
                                (
                                    IdempotencyState.COMPLETED.value,
                                    IdempotencyState.AMBIGUOUS_RECONCILE.value,
                                )
                            ),
                        )
                        .values(status=IdempotencyState.FAILED.value, expires_at=exp_dt)
                        .execution_options(synchronize_session=False)
                    )
                    await session.commit()
            except Exception as db_err:
                logger.debug(f"DB mark_failed for idempotency key {key} non-fatal: {db_err}")

    async def mark_ambiguous(self, key: str, reason: str, metadata: Optional[Dict[str, Any]] = None) -> None:
        """Lock key fail-closed until broker reconciliation proves whether the order landed."""
        now = time.time()
        async with self._lock:
            rec = self._records.get(key)
            if rec is not None and rec.state == IdempotencyState.COMPLETED:
                logger.warning(f"Keeping COMPLETED state for key={key} despite ambiguous signal: {reason}")
                return
            if rec is not None:
                rec.state = IdempotencyState.AMBIGUOUS_RECONCILE
                rec.error = reason
                rec.expires_at = now + self.AMBIGUOUS_HOLD_SECONDS
                rec.metadata["needs_reconcile"] = True
                if metadata:
                    rec.metadata.update(metadata)
            else:
                rec_meta = dict(metadata or {})
                rec_meta["needs_reconcile"] = True
                rec = IdempotencyRecord(
                    key=key,
                    symbol="UNKNOWN",
                    direction="UNKNOWN",
                    state=IdempotencyState.AMBIGUOUS_RECONCILE,
                    created_at=now,
                    expires_at=now + self.AMBIGUOUS_HOLD_SECONDS,
                    error=reason,
                    metadata=rec_meta,
                )
                self._records[key] = rec
            logger.critical(f"Idempotency key={key} locked as AMBIGUOUS_RECONCILE: {reason}")

            try:
                from sqlalchemy import update
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                now_dt = datetime.fromtimestamp(now, tz=timezone.utc)
                exp_dt = datetime.fromtimestamp(now + self.AMBIGUOUS_HOLD_SECONDS, tz=timezone.utc)
                async with get_session(immediate_write=True) as session:
                    upd = await session.execute(
                        update(IdempotencyInFlight)
                        .where(
                            IdempotencyInFlight.idempotency_key == key,
                            IdempotencyInFlight.status != IdempotencyState.COMPLETED.value,
                        )
                        .values(status=IdempotencyState.AMBIGUOUS_RECONCILE.value, expires_at=exp_dt)
                        .execution_options(synchronize_session=False)
                    )
                    if int(getattr(upd, "rowcount", 0) or 0) == 0:
                        existing = await session.get(IdempotencyInFlight, key)
                        if existing is None:
                            payload_hash = hashlib.sha256(
                                json.dumps(
                                    {"symbol": rec.symbol, "direction": rec.direction, "reason": reason},
                                    sort_keys=True,
                                    default=str,
                                ).encode("utf-8")
                            ).hexdigest()
                            session.add(
                                IdempotencyInFlight(
                                    idempotency_key=key,
                                    symbol=rec.symbol,
                                    action=rec.direction,
                                    status=IdempotencyState.AMBIGUOUS_RECONCILE.value,
                                    ticket=None,
                                    payload_hash=payload_hash,
                                    created_at=now_dt,
                                    expires_at=exp_dt,
                                )
                            )
                    await session.commit()
            except Exception as db_err:
                logger.critical(f"CRITICAL: DB persist failed for AMBIGUOUS_RECONCILE key={key}: {db_err}")

    async def release_lock(self, key: str, *, force: bool = False) -> bool:
        """Release lock unless protected by COMPLETED or AMBIGUOUS_RECONCILE (unless ``force=True``)."""
        async with self._lock:
            rec = self._records.get(key)
            if (
                not force
                and rec is not None
                and rec.state
                in (
                    IdempotencyState.COMPLETED,
                    IdempotencyState.AMBIGUOUS_RECONCILE,
                )
            ):
                logger.warning(f"Refusing to release protected idempotency key={key} in state={rec.state.value}")
                return False

            removed_mem = key in self._records
            if removed_mem:
                del self._records[key]
                logger.debug(f"Idempotency lock released for key={key}")

            try:
                from sqlalchemy import delete
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                async with get_session(immediate_write=True) as session:
                    del_stmt = delete(IdempotencyInFlight).where(IdempotencyInFlight.idempotency_key == key)
                    if not force:
                        del_stmt = del_stmt.where(
                            IdempotencyInFlight.status.notin_(
                                (
                                    IdempotencyState.COMPLETED.value,
                                    IdempotencyState.AMBIGUOUS_RECONCILE.value,
                                )
                            )
                        )
                    res = await session.execute(del_stmt.execution_options(synchronize_session=False))
                    await session.commit()
                    return removed_mem or int(getattr(res, "rowcount", 0) or 0) > 0
            except Exception as db_err:
                logger.debug(f"DB delete for idempotency key {key} non-fatal: {db_err}")
                return removed_mem

    async def release_if_unsettled(self, key: str) -> bool:
        """Release only strict IN_FLIGHT keys; preserves COMPLETED, FAILED, and AMBIGUOUS_RECONCILE."""
        async with self._lock:
            rec = self._records.get(key)
            if rec is not None and rec.state != IdempotencyState.IN_FLIGHT:
                return False

            removed_mem = rec is not None
            if removed_mem:
                del self._records[key]
                logger.debug(f"Unsettled IN_FLIGHT idempotency lock released for key={key}")

            try:
                from sqlalchemy import delete
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                async with get_session(immediate_write=True) as session:
                    res = await session.execute(
                        delete(IdempotencyInFlight)
                        .where(
                            IdempotencyInFlight.idempotency_key == key,
                            IdempotencyInFlight.status == IdempotencyState.IN_FLIGHT.value,
                        )
                        .execution_options(synchronize_session=False)
                    )
                    await session.commit()
                    return removed_mem or int(getattr(res, "rowcount", 0) or 0) > 0
            except Exception as db_err:
                logger.debug(f"DB release_if_unsettled for idempotency key {key} non-fatal: {db_err}")
                return removed_mem

    async def reconcile_with_broker(
        self,
        open_positions: List[Dict[str, Any]],
        pending_orders: Optional[List[Dict[str, Any]]] = None,
    ) -> int:
        """
        Reconciles DB-loaded & in-memory IN_FLIGHT / AMBIGUOUS_RECONCILE keys against live broker state.
        Matches strictly by broker ticket or >=8-char correlation nonce (m:<nonce>).
        """
        now = time.time()
        reconciled_count = 0
        async with self._lock:
            try:
                from sqlalchemy import select
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                async with get_session(read_only=True) as session:
                    rows = (
                        (
                            await session.execute(
                                select(IdempotencyInFlight).where(
                                    IdempotencyInFlight.status.in_(
                                        (
                                            IdempotencyState.IN_FLIGHT.value,
                                            IdempotencyState.AMBIGUOUS_RECONCILE.value,
                                        )
                                    )
                                )
                            )
                        )
                        .scalars()
                        .all()
                    )
                    for row in rows:
                        if row.idempotency_key not in self._records:
                            c_ts = row.created_at.timestamp() if row.created_at else now
                            e_ts = row.expires_at.timestamp() if row.expires_at else (now + self.DEFAULT_TTL_SECONDS)
                            self._records[row.idempotency_key] = IdempotencyRecord(
                                key=row.idempotency_key,
                                symbol=row.symbol,
                                direction=row.action,
                                state=IdempotencyState(row.status),
                                ticket=row.ticket,
                                nonce=getattr(row, "nonce", None),
                                created_at=c_ts,
                                expires_at=e_ts,
                            )
            except Exception as load_err:
                logger.debug(f"[Reconcile] Durable IN_FLIGHT boot hydration note: {load_err}")

            active_tickets = {int(p["ticket"]) for p in (open_positions or []) if "ticket" in p and p["ticket"]}
            if pending_orders:
                for o in pending_orders:
                    if "ticket" in o and o["ticket"]:
                        active_tickets.add(int(o["ticket"]))

            all_broker_items = list(open_positions or ()) + list(pending_orders or ())
            matched_records: list[IdempotencyRecord] = []

            for key, rec in list(self._records.items()):
                if rec.state in (IdempotencyState.IN_FLIGHT, IdempotencyState.AMBIGUOUS_RECONCILE):
                    t = rec.metadata.get("ticket") or rec.ticket
                    matched_ticket: Optional[int] = None
                    if t and int(t) in active_tickets:
                        matched_ticket = int(t)
                    else:
                        rec_nonce = str(rec.nonce or rec.metadata.get("nonce") or "").strip()
                        if len(rec_nonce) >= 8:
                            marker = f"m:{rec_nonce}"
                            for item in all_broker_items:
                                cmt = str(item.get("comment", "") or "")
                                if marker in cmt or rec_nonce in cmt:
                                    cand_t = item.get("ticket")
                                    if cand_t:
                                        matched_ticket = int(cand_t)
                                        break
                    if matched_ticket:
                        rec.state = IdempotencyState.COMPLETED
                        rec.ticket = matched_ticket
                        rec.expires_at = now + self.COMPLETION_COOLDOWN_SECONDS
                        rec.metadata.pop("needs_reconcile", None)
                        matched_records.append(rec)
                        reconciled_count += 1
                        logger.info(f"[Reconcile] Key={key} matched live broker ticket=#{matched_ticket}")

            if matched_records:
                try:
                    from sqlalchemy import update
                    from monika.infrastructure.database.db import get_session
                    from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                    exp_dt = datetime.fromtimestamp(now + self.COMPLETION_COOLDOWN_SECONDS, tz=timezone.utc)
                    async with get_session(immediate_write=True) as session:
                        for rec in matched_records:
                            await session.execute(
                                update(IdempotencyInFlight)
                                .where(IdempotencyInFlight.idempotency_key == rec.key)
                                .values(status=IdempotencyState.COMPLETED.value, ticket=rec.ticket, expires_at=exp_dt)
                                .execution_options(synchronize_session=False)
                            )
                        await session.commit()
                except Exception as persist_err:
                    for rec in matched_records:
                        rec.metadata["needs_reconcile"] = True
                    logger.critical(f"CRITICAL: Failed persisting reconciled idempotency records to DB: {persist_err}")

        return reconciled_count

    def _cleanup_expired(self, now: float) -> None:
        """Evicts expired non-ambiguous records from dictionary."""
        to_delete = [k for k, r in self._records.items() if r.is_expired(now)]
        for k in to_delete:
            del self._records[k]

    @classmethod
    def get_instance(cls) -> "IdempotencyGuard":
        return resolve_container_singleton(cls._singleton_key, cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)


def get_idempotency_guard() -> IdempotencyGuard:
    return IdempotencyGuard.get_instance()
