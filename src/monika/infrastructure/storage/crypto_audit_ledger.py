# ==============================================================================
# File: infrastructure/storage/crypto_audit_ledger.py
# Monika Cryptographic Tamper-Evident Audit Ledger
# ==============================================================================

"""Append-Only Cryptographic Hash/HMAC-Chained Audit Ledger.

Maintains an immutable chain of audit records for trade proposals, RiskGate
clearance verdicts, and broker order executions.

Guarantees:
- Chained SHA-256 or keyed HMAC-SHA256 records anchored to GENESIS_PREV_HASH.
- O(1) tail & O(delta) incremental verification on subsequent appends (supports >64 KB records).
- Fail-closed cross-process locking via FileLockGuard (raises LedgerLockError on timeout/error).
- Async offload helper (`append_async`) via `asyncio.to_thread` so event loops never block.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import threading
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from monika.core.paths import get_data_dir
from monika.core.primitives.file_lock import FileLockGuard

logger = logging.getLogger("TradingAgent.Infrastructure.AuditLedger")

GENESIS_PREV_HASH = "0" * 64


class LedgerCorruptionError(Exception):
    """Raised when ledger integrity verification fails due to tampering or file truncation."""


class LedgerLockError(RuntimeError):
    """Raised when exclusive OS file lock acquisition fails for audit ledger writes."""


LedgerTamperedError = LedgerCorruptionError


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    prev_record_hash: str
    record_hash: str
    timestamp_utc: str
    action: str
    payload: dict[str, Any]

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))


class CryptographicAuditLedger:
    """Append-only tamper-evident audit ledger on local filesystem implementing AuditLedgerPort."""

    def __init__(
        self,
        ledger_path: str | Path | None = None,
        *,
        secret: bytes | None = None,
    ):
        self.ledger_path = (
            Path(ledger_path) if ledger_path is not None else (get_data_dir() / "audit" / "fortress_audit_ledger.jsonl")
        )
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        env_secret = os.getenv("MONIKA_AUDIT_SECRET", "").strip()
        self._hmac_secret: bytes | None = (
            secret if secret is not None else (env_secret.encode("utf-8") if env_secret else None)
        )
        self._last_record: AuditRecord | None = None
        self._last_verified_size: int = 0
        self._load_error: str | None = None
        self._lock = threading.RLock()
        self._lock_path = self.ledger_path.with_name(f"{self.ledger_path.name}.lock")
        try:
            self._init_or_load()
        except LedgerCorruptionError as err:
            self._load_error = str(err)

    def _compute_hash(
        self,
        seq: int,
        prev_hash: str,
        timestamp_utc: str,
        action: str,
        payload: dict[str, Any],
    ) -> str:
        """Deterministically hashes (or HMAC-SHA256 seals) an audit entry using canonical JSON."""
        payload_str = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        canonical_bytes = f"{seq}|{prev_hash}|{timestamp_utc}|{action}|{payload_str}".encode("utf-8")
        if self._hmac_secret:
            return hmac.new(self._hmac_secret, canonical_bytes, hashlib.sha256).hexdigest()
        return hashlib.sha256(canonical_bytes).hexdigest()

    def _parse_line(self, line: str, line_no: int) -> AuditRecord:
        try:
            data = json.loads(line)
            return AuditRecord(
                seq=data["seq"],
                prev_record_hash=data["prev_record_hash"],
                record_hash=data["record_hash"],
                timestamp_utc=data["timestamp_utc"],
                action=data["action"],
                payload=data["payload"],
            )
        except Exception as err:
            raise LedgerCorruptionError(f"Corrupt JSON at line {line_no} in {self.ledger_path}: {err}") from err

    def _init_or_load(self) -> None:
        """Loads and verifies existing ledger file from genesis to tail."""
        if not self.ledger_path.exists() or self.ledger_path.stat().st_size == 0:
            self._last_record = None
            self._last_verified_size = 0
            return

        records = self.read_all()
        if not records:
            self._last_record = None
            self._last_verified_size = self.ledger_path.stat().st_size
            return

        expected_prev = GENESIS_PREV_HASH
        for idx, rec in enumerate(records):
            if rec.seq != idx:
                raise LedgerCorruptionError(f"Sequence mismatch at line {idx}: expected {idx}, got {rec.seq}")
            if not hmac.compare_digest(rec.prev_record_hash, expected_prev):
                raise LedgerCorruptionError(f"Broken hash chain at seq {rec.seq}: prev_hash mismatch")

            computed = self._compute_hash(rec.seq, rec.prev_record_hash, rec.timestamp_utc, rec.action, rec.payload)
            if not hmac.compare_digest(computed, rec.record_hash):
                raise LedgerCorruptionError(f"Tampered record at seq {rec.seq}: hash mismatch")
            expected_prev = rec.record_hash

        self._last_record = records[-1]
        self._last_verified_size = self.ledger_path.stat().st_size

    def _read_last_non_empty_line(self, current_size: int) -> str:
        """Read the final non-empty JSONL record from tail without truncating records >64 KB."""
        chunk_size = 65536
        offset = current_size
        trailing = b""
        with open(self.ledger_path, "rb") as fb:
            while offset > 0:
                read_len = min(offset, chunk_size)
                offset -= read_len
                fb.seek(offset, os.SEEK_SET)
                buf = fb.read(read_len) + trailing
                stripped = buf.rstrip(b"\r\n\t ")
                if not stripped:
                    trailing = b""
                    continue
                nl_idx = stripped.rfind(b"\n")
                if nl_idx != -1 or offset == 0:
                    last_bytes = stripped[nl_idx + 1 :] if nl_idx != -1 else stripped
                    return last_bytes.decode("utf-8", errors="strict").strip()
                trailing = stripped
        raise LedgerCorruptionError("Audit ledger tail missing expected final record.")

    def _verify_delta_from_last(self, current_size: int) -> None:
        """O(delta) incremental chain verification from the last verified file offset."""
        if self._last_record is None or self._last_verified_size <= 0:
            self._init_or_load()
            return

        expected_seq = self._last_record.seq + 1
        expected_prev = self._last_record.record_hash
        last_rec = self._last_record

        with open(self.ledger_path, "rb") as fb:
            fb.seek(self._last_verified_size, os.SEEK_SET)
            delta_raw = fb.read(current_size - self._last_verified_size).decode("utf-8", errors="strict")

        lines = [ln.strip() for ln in delta_raw.splitlines() if ln.strip()]
        if not lines:
            return

        for idx, line in enumerate(lines):
            rec = self._parse_line(line, expected_seq + idx)
            if rec.seq != expected_seq + idx:
                raise LedgerCorruptionError(f"Sequence mismatch at seq {expected_seq + idx}: got {rec.seq}")
            if not hmac.compare_digest(rec.prev_record_hash, expected_prev):
                raise LedgerCorruptionError(f"Broken hash chain at seq {rec.seq}: prev_hash mismatch")
            computed = self._compute_hash(rec.seq, rec.prev_record_hash, rec.timestamp_utc, rec.action, rec.payload)
            if not hmac.compare_digest(computed, rec.record_hash):
                raise LedgerCorruptionError(f"Tampered record at seq {rec.seq}: hash mismatch")
            expected_prev = rec.record_hash
            last_rec = rec

        self._last_record = last_rec
        self._last_verified_size = current_size

    def _verify_tail_o1(self) -> None:
        """O(1)/O(delta) tail verification prior to append."""
        if not self.ledger_path.exists():
            if self._last_record is not None or self._last_verified_size > 0:
                raise LedgerCorruptionError("Audit ledger file vanished or was truncated.")
            return

        current_size = self.ledger_path.stat().st_size
        if current_size < self._last_verified_size:
            raise LedgerCorruptionError(
                f"Audit ledger truncation detected ({current_size} < {self._last_verified_size} bytes)."
            )

        if self._last_record is None:
            if current_size > 0:
                self._init_or_load()
            return

        if current_size > self._last_verified_size:
            self._verify_delta_from_last(current_size)
            return

        tail_line = self._read_last_non_empty_line(current_size)
        tail_rec = self._parse_line(tail_line, self._last_record.seq)
        if tail_rec.seq != self._last_record.seq or not hmac.compare_digest(
            tail_rec.record_hash, self._last_record.record_hash
        ):
            raise LedgerCorruptionError(f"Tail record tampering detected at seq {self._last_record.seq}.")
        recomputed = self._compute_hash(
            tail_rec.seq,
            tail_rec.prev_record_hash,
            tail_rec.timestamp_utc,
            tail_rec.action,
            tail_rec.payload,
        )
        if not hmac.compare_digest(recomputed, tail_rec.record_hash):
            raise LedgerCorruptionError(f"Tail record digest mismatch at seq {self._last_record.seq}.")

    def append(self, action: str, payload: dict[str, Any]) -> AuditRecord:
        """Appends a new verified audit record with fail-closed OS FileLockGuard and fsync durability."""
        with self._lock:
            if self._load_error:
                raise LedgerCorruptionError(f"Cannot append to corrupted audit ledger: {self._load_error}")

            try:
                with FileLockGuard(self._lock_path, timeout=5.0):
                    try:
                        self._verify_tail_o1()
                    except LedgerCorruptionError as err:
                        self._load_error = str(err)
                        raise

                    seq = (self._last_record.seq + 1) if self._last_record is not None else 0
                    prev_hash = self._last_record.record_hash if self._last_record is not None else GENESIS_PREV_HASH
                    ts_utc = datetime.now(UTC).isoformat()

                    rec_hash = self._compute_hash(seq, prev_hash, ts_utc, action, payload)
                    record = AuditRecord(
                        seq=seq,
                        prev_record_hash=prev_hash,
                        record_hash=rec_hash,
                        timestamp_utc=ts_utc,
                        action=action,
                        payload=payload,
                    )

                    line = record.to_json() + "\n"
                    with open(self.ledger_path, "a", encoding="utf-8") as f:
                        f.write(line)
                        f.flush()
                        os.fsync(f.fileno())

                    self._last_record = record
                    self._last_verified_size = self.ledger_path.stat().st_size
                    return record
            except (TimeoutError, OSError) as lock_err:
                raise LedgerLockError(
                    f"Failed acquiring audit ledger lock on {self._lock_path}: {lock_err}"
                ) from lock_err

    async def append_async(self, action: str, payload: dict[str, Any]) -> AuditRecord:
        """Non-blocking async offload wrapper for appending an audit record."""
        return await asyncio.to_thread(self.append, action, payload)

    def read_all(self) -> list[AuditRecord]:
        """Reads all records from disk."""
        if not self.ledger_path.exists():
            return []

        records: list[AuditRecord] = []
        with open(self.ledger_path, encoding="utf-8") as f:
            for line_no, raw_line in enumerate(f):
                line = raw_line.strip()
                if not line:
                    continue
                records.append(self._parse_line(line, line_no))
        return records

    def verify_integrity(self) -> bool:
        """Verifies the complete ledger from genesis to tail."""
        try:
            self._init_or_load()
            return True
        except LedgerCorruptionError as err:
            logger.error("Ledger integrity verification failed: %s", err)
            return False

    def verify_chain_integrity(self) -> tuple[bool, str]:
        """Verifies complete ledger from genesis to tail, returning (is_valid, message)."""
        if self._load_error is not None:
            return False, f"Tampered ledger: {self._load_error}"
        try:
            self._init_or_load()
            return True, "Chain integrity verified"
        except LedgerCorruptionError as err:
            logger.error("Ledger integrity verification failed: %s", err)
            return False, f"Tampered ledger: {err}"

    def append_record(self, action: str, payload: dict[str, Any]) -> AuditRecord:
        """AuditLedgerPort contract method."""
        return self.append(action, payload)

    def append_audit_record(self, action: str, payload: dict[str, Any]) -> AuditRecord:
        """Alias for append."""
        return self.append(action, payload)


CryptoAuditLedger = CryptographicAuditLedger

__all__ = [
    "AuditRecord",
    "CryptoAuditLedger",
    "CryptographicAuditLedger",
    "GENESIS_PREV_HASH",
    "LedgerCorruptionError",
    "LedgerLockError",
    "LedgerTamperedError",
]
