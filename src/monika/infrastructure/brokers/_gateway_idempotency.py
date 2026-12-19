"""Extracted MT5 gateway idempotency cache (keeps mt5_gateway_server.py <=800 LOC)."""

from __future__ import annotations

from dataclasses import dataclass
import time
from typing import Any, Dict, Literal, Optional

from monika.core.primitives.async_locks import LoopBoundAsyncLock


@dataclass
class _IdempotencyEntry:
    state: Literal["IN_FLIGHT", "COMPLETED", "AMBIGUOUS_RECONCILE"]
    expires_at: float
    result: Optional[Dict[str, Any]] = None


class GatewayIdempotencyCache:
    """Async-safe TTL idempotency cache preventing duplicate remote order submissions."""

    def __init__(
        self,
        *,
        inflight_ttl_seconds: float = 90.0,
        completed_ttl_seconds: float = 300.0,
        max_entries: int = 4096,
    ) -> None:
        self._inflight_ttl = float(inflight_ttl_seconds)
        self._completed_ttl = float(completed_ttl_seconds)
        self._max_entries = max(16, int(max_entries))
        self._entries: Dict[str, _IdempotencyEntry] = {}
        self._lock = LoopBoundAsyncLock()

    def _prune_unlocked(self, now: float) -> None:
        # RC-36: Never TTL-prune AMBIGUOUS_RECONCILE entries — require explicit reconciliation.
        expired = [k for k, v in self._entries.items() if v.state != "AMBIGUOUS_RECONCILE" and v.expires_at <= now]
        for k in expired:
            self._entries.pop(k, None)
        while len(self._entries) >= self._max_entries:
            evict_key = next(
                (k for k, v in self._entries.items() if v.state != "AMBIGUOUS_RECONCILE"),
                None,
            )
            if evict_key is None:
                break
            self._entries.pop(evict_key, None)

    async def begin(
        self, key: str
    ) -> tuple[Literal["ACQUIRED", "IN_FLIGHT", "COMPLETED", "AMBIGUOUS_RECONCILE"], Optional[Dict[str, Any]]]:
        now = time.monotonic()
        async with self._lock:
            self._prune_unlocked(now)
            existing = self._entries.get(key)
            if existing is not None:
                if existing.state == "COMPLETED" and existing.result is not None:
                    return "COMPLETED", dict(existing.result)
                if existing.state == "AMBIGUOUS_RECONCILE":
                    return "AMBIGUOUS_RECONCILE", dict(existing.result) if existing.result is not None else None
                return "IN_FLIGHT", None
            self._entries[key] = _IdempotencyEntry(state="IN_FLIGHT", expires_at=now + self._inflight_ttl)
            return "ACQUIRED", None

    async def complete(self, key: str, result: Dict[str, Any]) -> None:
        async with self._lock:
            self._entries[key] = _IdempotencyEntry(
                state="COMPLETED",
                expires_at=time.monotonic() + self._completed_ttl,
                result=dict(result),
            )

    async def mark_ambiguous(self, key: str, reason: str) -> None:
        """Lock key fail-closed until explicitly reconciled or cleared."""
        async with self._lock:
            self._entries[key] = _IdempotencyEntry(
                state="AMBIGUOUS_RECONCILE",
                expires_at=float("inf"),
                result={"success": False, "ambiguous": True, "error": reason},
            )

    async def release(self, key: str, *, force: bool = False) -> None:
        async with self._lock:
            existing = self._entries.get(key)
            if not force and existing is not None and existing.state in ("COMPLETED", "AMBIGUOUS_RECONCILE"):
                return
            self._entries.pop(key, None)
