"""
File: execution/idempotency_guard.py
PR-15: Idempotency Guard & Order-Position Deduplication Engine for Monika.
Guarantees at-most-once execution for all trade proposals and orders across restarts,
network reconnects, and concurrent scheduler triggers.
"""

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("TradingAgent.Execution.IdempotencyGuard")


class IdempotencyState(str, Enum):
    IN_FLIGHT = "IN_FLIGHT"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    EXPIRED = "EXPIRED"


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
        t = now or time.time()
        return self.expires_at > 0 and t > self.expires_at


class IdempotencyGuard:
    """
    In-memory and DB-backed idempotency sentinel preventing duplicate order placement.
    Handles network dropouts, retry storms, and broker disconnect race conditions.
    """

    DEFAULT_TTL_SECONDS = 90.0  # In-flight timeout window
    COMPLETION_COOLDOWN_SECONDS = 300.0  # Retain completed keys for 5 minutes

    def __init__(self):
        self._records: Dict[str, IdempotencyRecord] = {}
        self._lock = asyncio.Lock()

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

        # Time-bucketed hash (quantized to 15-min intervals)
        bucket = int(time.time() // (time_bucket_minutes * 60))
        px_quant = round(entry_price, 4)
        raw = f"quant_{sym}_{dir_clean}_{px_quant}_{bucket}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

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
        Returns:
            (acquired: bool, rejection_reason: Optional[str])
        """
        now = time.time()
        async with self._lock:
            # Clean expired records
            self._cleanup_expired(now)

            record = self._records.get(key)
            if record:
                if record.state == IdempotencyState.IN_FLIGHT and not record.is_expired(now):
                    return False, f"Order {key} is already IN_FLIGHT (created {now - record.created_at:.1f}s ago)"
                if record.state == IdempotencyState.COMPLETED and not record.is_expired(now):
                    return False, f"Order {key} already COMPLETED with MT5 ticket #{record.ticket}"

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

            # Acquire durable transactional lock in PostgreSQL/SQLAlchemy before broker write
            try:
                from sqlalchemy import select
                from sqlalchemy.exc import IntegrityError
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                async with get_session() as session:
                    bind = getattr(session, "bind", None) or (
                        session.get_bind() if hasattr(session, "get_bind") else None
                    )
                    is_pg = getattr(getattr(bind, "dialect", None), "name", None) == "postgresql"
                    stmt = select(IdempotencyInFlight).where(IdempotencyInFlight.idempotency_key == key)
                    if is_pg:
                        stmt = stmt.with_for_update()
                    res = await session.execute(stmt)
                    db_row = res.scalar_one_or_none()
                    if db_row is not None:
                        db_exp = db_row.expires_at
                        if db_exp.tzinfo is None:
                            db_exp = db_exp.replace(tzinfo=timezone.utc)
                        if (
                            db_row.status
                            in (
                                IdempotencyState.IN_FLIGHT.value,
                                IdempotencyState.COMPLETED.value,
                            )
                            and db_exp.timestamp() > now
                        ):
                            db_created = db_row.created_at
                            if db_created.tzinfo is None:
                                db_created = db_created.replace(tzinfo=timezone.utc)
                            self._records[key] = IdempotencyRecord(
                                key=key,
                                symbol=db_row.symbol,
                                direction=db_row.action,
                                state=IdempotencyState(db_row.status),
                                ticket=db_row.ticket,
                                nonce=getattr(db_row, "nonce", None) or nonce_val,
                                created_at=db_created.timestamp(),
                                expires_at=db_exp.timestamp(),
                                metadata=metadata or {},
                            )
                            if db_row.status == IdempotencyState.COMPLETED.value:
                                return False, f"Order {key} already COMPLETED with MT5 ticket #{db_row.ticket}"
                            return False, f"Order {key} is already IN_FLIGHT in database"
                        db_row.symbol = sym_clean
                        db_row.action = dir_clean
                        db_row.status = IdempotencyState.IN_FLIGHT.value
                        db_row.ticket = None
                        if hasattr(db_row, "nonce"):
                            db_row.nonce = nonce_val
                        db_row.payload_hash = payload_hash
                        db_row.created_at = now_dt
                        db_row.expires_at = exp_dt
                    else:
                        session.add(
                            IdempotencyInFlight(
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
                        )
                    try:
                        await session.commit()
                    except IntegrityError:
                        await session.rollback()
                        return False, f"Order {key} concurrent database lock conflict"
            except Exception as db_err:
                if require_durable:
                    logger.error(f"DB lock acquisition failed-closed for idempotency key {key}: {db_err}")
                    return False, f"DB_UNAVAILABLE: {db_err}"
                logger.debug(f"DB lock acquisition skipped (require_durable=False) for {key}: {db_err}")

            # Acquire exclusivity in memory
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

    async def mark_completed(self, key: str, ticket: int, metadata: Optional[Dict[str, Any]] = None) -> None:
        """Marks in-flight order as executed with assigned broker ticket."""
        now = time.time()
        async with self._lock:
            rec = self._records.get(key)
            if rec:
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

            # Persist completion to DB across restarts
            try:
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                now_dt = datetime.fromtimestamp(now, tz=timezone.utc)
                exp_dt = datetime.fromtimestamp(now + self.COMPLETION_COOLDOWN_SECONDS, tz=timezone.utc)
                async with get_session() as session:
                    db_row = await session.get(IdempotencyInFlight, key)
                    if db_row is not None:
                        db_row.status = IdempotencyState.COMPLETED.value
                        db_row.ticket = ticket
                        db_row.expires_at = exp_dt
                    else:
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
        """Marks in-flight order as failed."""
        now = time.time()
        async with self._lock:
            rec = self._records.get(key)
            if rec:
                rec.state = IdempotencyState.FAILED
                rec.error = error
                # Short cooldown on failure (30s) before allowing retry
                rec.expires_at = now + 30.0
            logger.warning(f"Idempotency key={key} marked FAILED: {error}")

            try:
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                exp_dt = datetime.fromtimestamp(now + 30.0, tz=timezone.utc)
                async with get_session() as session:
                    db_row = await session.get(IdempotencyInFlight, key)
                    if db_row is not None:
                        db_row.status = IdempotencyState.FAILED.value
                        db_row.expires_at = exp_dt
                        await session.commit()
            except Exception as db_err:
                logger.debug(f"DB mark_failed for idempotency key {key} non-fatal: {db_err}")

    async def release_lock(self, key: str) -> None:
        """Explicitly releases lock (e.g. if order was rejected by RiskGate before sending)."""
        async with self._lock:
            if key in self._records:
                del self._records[key]
                logger.debug(f"Idempotency lock released for key={key}")

            try:
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                async with get_session() as session:
                    db_row = await session.get(IdempotencyInFlight, key)
                    if db_row is not None:
                        await session.delete(db_row)
                        await session.commit()
            except Exception as db_err:
                logger.debug(f"DB delete for idempotency key {key} non-fatal: {db_err}")

    async def reconcile_with_broker(
        self,
        open_positions: List[Dict[str, Any]],
        pending_orders: Optional[List[Dict[str, Any]]] = None,
    ) -> int:
        """
        Reconciles DB-loaded & in-memory IN_FLIGHT keys against live broker positions and pending orders.
        Matches by ticket metadata, exact correlation nonce (m:<nonce>), or bounded position timestamp.
        """
        now = time.time()
        reconciled_count = 0
        async with self._lock:
            # Hydrate IN_FLIGHT keys from durable DB store across process restarts
            try:
                from sqlalchemy import select
                from monika.infrastructure.database.db import get_session
                from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                async with get_session() as session:
                    rows = (
                        (
                            await session.execute(
                                select(IdempotencyInFlight).where(
                                    IdempotencyInFlight.status == IdempotencyState.IN_FLIGHT.value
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
                                state=IdempotencyState.IN_FLIGHT,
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
                if rec.state == IdempotencyState.IN_FLIGHT:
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
                        if not matched_ticket and not rec_nonce:
                            sym_target = rec.symbol.upper()
                            dir_target = rec.direction.upper()
                            for p in open_positions or []:
                                p_sym = str(p.get("symbol", "")).upper()
                                p_dir = str(
                                    p.get("direction")
                                    or ("BUY" if p.get("type") == 0 else "SELL" if p.get("type") == 1 else "")
                                ).upper()
                                if p_sym == sym_target and p_dir == dir_target:
                                    p_ts = float(p.get("time", p.get("time_setup", 0)) or 0.0)
                                    if p_ts > 0.0 and abs(p_ts - rec.created_at) <= 120.0:
                                        cand_t = p.get("ticket")
                                        if cand_t:
                                            matched_ticket = int(cand_t)
                                            break
                    if matched_ticket:
                        rec.state = IdempotencyState.COMPLETED
                        rec.ticket = matched_ticket
                        rec.expires_at = now + self.COMPLETION_COOLDOWN_SECONDS
                        matched_records.append(rec)
                        reconciled_count += 1
                        logger.info(f"[Reconcile] In-flight key={key} matched live broker ticket=#{matched_ticket}")

            if matched_records:
                try:
                    from monika.infrastructure.database.db import get_session
                    from monika.infrastructure.database.domain_models.system import IdempotencyInFlight

                    exp_dt = datetime.fromtimestamp(now + self.COMPLETION_COOLDOWN_SECONDS, tz=timezone.utc)
                    async with get_session() as session:
                        for rec in matched_records:
                            db_row = await session.get(IdempotencyInFlight, rec.key)
                            if db_row is not None:
                                db_row.status = IdempotencyState.COMPLETED.value
                                db_row.ticket = rec.ticket
                                db_row.expires_at = exp_dt
                        await session.commit()
                except Exception as persist_err:
                    for rec in matched_records:
                        rec.metadata["needs_reconcile"] = True
                    logger.critical(f"CRITICAL: Failed persisting reconciled idempotency records to DB: {persist_err}")

        return reconciled_count

    def _cleanup_expired(self, now: float) -> None:
        """Evicts expired records from dictionary."""
        to_delete = [k for k, r in self._records.items() if r.is_expired(now)]
        for k in to_delete:
            del self._records[k]

    _instance: Optional["IdempotencyGuard"] = None

    @classmethod
    def get_instance(cls) -> "IdempotencyGuard":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        cls._instance = None


def get_idempotency_guard() -> IdempotencyGuard:
    return IdempotencyGuard.get_instance()
