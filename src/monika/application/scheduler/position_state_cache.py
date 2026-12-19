"""
Package: monika.application.scheduler
File: position_state_cache.py
Description: Fast, lightweight, thread/async-safe in-memory cache for open positions
and emergency kill-switch state to eliminate tick-path database query storms.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Optional, Set

logger = logging.getLogger("TradingAgent.PositionStateCache")

DEFAULT_CACHE_TTL_SECONDS = 5.0


class ActivePositionStateCache:
    """
    In-memory state cache of active positions and kill switch status.
    Eliminates high-frequency database sessions on incoming tick evaluation when
    the system has no open positions or when kill switch is disarmed.
    """

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_CACHE_TTL_SECONDS,
        is_paper: Optional[bool] = None,
    ) -> None:
        self.ttl_seconds: float = max(0.5, float(ttl_seconds))
        self._is_paper: Optional[bool] = is_paper
        self._open_symbols: Set[str] = set()
        self._orphan_symbols: Set[str] = set()
        self._kill_switch_active: bool = False
        self._disk_kill_active: bool = False
        self._last_refresh_mono: float = 0.0
        self._last_positions_refresh_mono: float = 0.0
        self._last_kill_refresh_mono: float = 0.0
        self._generation: int = 0
        self._state_lock: threading.Lock = threading.Lock()
        from monika.core.primitives.async_locks import LoopBoundAsyncLock

        self._lock = LoopBoundAsyncLock()

    @staticmethod
    def _normalize(symbol: str) -> str:
        from monika.domain.market.instrument_identity import canonical_tick_symbol

        return canonical_tick_symbol(symbol)

    @property
    def generation(self) -> int:
        """Atomic generation counter bumped on each state mutation."""
        return self._generation

    def is_positions_fresh(self, now_mono: Optional[float] = None) -> bool:
        """Returns True if position snapshot was refreshed within ttl_seconds."""
        now = now_mono if now_mono is not None else time.monotonic()
        return self._last_positions_refresh_mono > 0.0 and (now - self._last_positions_refresh_mono) < self.ttl_seconds

    def is_kill_fresh(self, now_mono: Optional[float] = None) -> bool:
        """Returns True if kill-switch state was refreshed within ttl_seconds."""
        now = now_mono if now_mono is not None else time.monotonic()
        return self._last_kill_refresh_mono > 0.0 and (now - self._last_kill_refresh_mono) < self.ttl_seconds

    def is_fresh(self, now_mono: Optional[float] = None) -> bool:
        """Returns True if cache was refreshed within ttl_seconds."""
        now = now_mono if now_mono is not None else time.monotonic()
        return self._last_refresh_mono > 0.0 and (now - self._last_refresh_mono) < self.ttl_seconds

    def invalidate(self) -> None:
        """Force the cache to be considered stale immediately."""
        with self._state_lock:
            self._last_refresh_mono = 0.0
            self._last_positions_refresh_mono = 0.0
            self._last_kill_refresh_mono = 0.0
            self._generation += 1

    def mark_symbol_open(self, symbol: str) -> None:
        """Record a symbol as having an active position."""
        norm = self._normalize(symbol)
        if norm:
            with self._state_lock:
                self._open_symbols.add(norm)
                self._generation += 1

    def mark_symbol_closed(self, symbol: str, *, expected_generation: Optional[int] = None) -> bool:
        """Remove a symbol from open and orphan tracking; returns False if generation changed."""
        norm = self._normalize(symbol)
        with self._state_lock:
            if expected_generation is not None and self._generation != expected_generation:
                self._last_refresh_mono = 0.0
                self._last_positions_refresh_mono = 0.0
                return False
            self._open_symbols.discard(norm)
            self._orphan_symbols.discard(norm)
            self._generation += 1
            return True

    def update_snapshot(
        self,
        open_symbols: Optional[Set[str]] = None,
        orphan_symbols: Optional[Set[str]] = None,
        kill_switch_active: Optional[bool] = None,
        disk_kill_active: Optional[bool] = None,
        *,
        expected_generation: Optional[int] = None,
    ) -> bool:
        """Update snapshot with optional generation-guarded fail-closed conservative merge."""
        now = time.monotonic()
        with self._state_lock:
            if expected_generation is not None and self._generation != expected_generation:
                # RC-06: Conservative merge never drops newly opened symbols or latched kill-switch.
                if open_symbols is not None:
                    self._open_symbols |= {self._normalize(s) for s in open_symbols if s}
                if orphan_symbols is not None:
                    self._orphan_symbols |= {self._normalize(s) for s in orphan_symbols if s}
                if kill_switch_active is not None:
                    self._kill_switch_active = self._kill_switch_active or bool(kill_switch_active)
                if disk_kill_active is not None:
                    self._disk_kill_active = self._disk_kill_active or bool(disk_kill_active)
                self._last_refresh_mono = 0.0
                self._last_positions_refresh_mono = 0.0
                self._generation += 1
                return False

            if open_symbols is not None:
                self._open_symbols = {self._normalize(s) for s in open_symbols if s}
                self._last_positions_refresh_mono = now
                self._last_refresh_mono = now
            if orphan_symbols is not None:
                self._orphan_symbols = {self._normalize(s) for s in orphan_symbols if s}
            if kill_switch_active is not None:
                self._kill_switch_active = bool(kill_switch_active)
                self._last_kill_refresh_mono = now
            if disk_kill_active is not None:
                self._disk_kill_active = bool(disk_kill_active)
                self._last_kill_refresh_mono = now
            self._generation += 1
            return True

    @property
    def kill_switch_active(self) -> bool:
        """True if either database or disk kill switch is latched."""
        return self._kill_switch_active or self._disk_kill_active

    @property
    def disk_kill_active(self) -> bool:
        """True if physical kill_switch.flag exists on disk."""
        return self._disk_kill_active

    @property
    def has_any_open_positions(self) -> bool:
        """True if there is at least one tracked open position."""
        return len(self._open_symbols) > 0

    @property
    def open_symbols(self) -> Set[str]:
        """Set of currently tracked open position symbols."""
        return set(self._open_symbols)

    @property
    def orphan_symbols(self) -> Set[str]:
        """Set of currently tracked orphan position symbols."""
        return set(self._orphan_symbols)

    def has_open_position(self, symbol: str) -> bool:
        """Check if an open position exists for the given symbol."""
        return self._normalize(symbol) in self._open_symbols

    def has_orphan_position(self, symbol: str) -> bool:
        """Check if an orphan position exists for the given symbol."""
        return self._normalize(symbol) in self._orphan_symbols

    def has_active_or_orphan_position(self, symbol: str) -> bool:
        """Check if an open or orphan position exists for the given symbol."""
        norm = self._normalize(symbol)
        return (norm in self._open_symbols) or (norm in self._orphan_symbols)

    async def ensure_fresh(
        self,
        session_factory: Any = None,
        is_paper: Optional[bool] = None,
    ) -> None:
        """
        Refreshes cache from database if position or kill-switch TTL expired.
        Consolidates kill_switch status and mode-filtered position lookups into ONE read transaction.
        If database query fails, fails closed by leaving cache marked as stale.
        """
        if self.is_fresh() and self.is_kill_fresh():
            return

        eff_is_paper = self._is_paper if is_paper is None else bool(is_paper)
        async with self._lock:
            if self.is_fresh() and self.is_kill_fresh():
                return

            from monika.core.container import resolve_port
            from monika.core.paths import get_data_dir
            from monika.domain.ports.scheduler_risk_store_port import SchedulerRiskStorePort

            disk_flag = (get_data_dir() / "kill_switch.flag").exists()
            store = resolve_port("scheduler_risk_store", SchedulerRiskStorePort)
            target_factory = store.open_tx if session_factory is None else session_factory

            try:
                with self._state_lock:
                    gen_before = self._generation
                async with target_factory() as session:
                    snap = await store.fetch_position_cache_snapshot(is_paper=eff_is_paper, tx=session)

                new_open: Set[str] = {self._normalize(s) for s in snap.open_symbols if self._normalize(s)}
                new_orphan: Set[str] = {self._normalize(s) for s in snap.orphan_symbols if self._normalize(s)}

                self.update_snapshot(
                    open_symbols=new_open,
                    orphan_symbols=new_orphan,
                    kill_switch_active=snap.db_kill_active,
                    disk_kill_active=disk_flag,
                    expected_generation=gen_before,
                )
            except Exception as e:
                logger.warning(f"[ActivePositionStateCache] Refresh failed (failing closed): {e}")
                self._last_refresh_mono = 0.0


_GLOBAL_POSITION_STATE_CACHE: Optional[ActivePositionStateCache] = None


def get_position_state_cache() -> ActivePositionStateCache:
    """Singleton getter for shared application-wide ActivePositionStateCache."""
    global _GLOBAL_POSITION_STATE_CACHE
    if _GLOBAL_POSITION_STATE_CACHE is None:
        _GLOBAL_POSITION_STATE_CACHE = ActivePositionStateCache()
    return _GLOBAL_POSITION_STATE_CACHE


def reset_position_state_cache() -> None:
    """Reset singleton cache for test isolation and environment reloads."""
    global _GLOBAL_POSITION_STATE_CACHE
    if _GLOBAL_POSITION_STATE_CACHE is not None:
        _GLOBAL_POSITION_STATE_CACHE.invalidate()
    _GLOBAL_POSITION_STATE_CACHE = None


__all__ = [
    "DEFAULT_CACHE_TTL_SECONDS",
    "ActivePositionStateCache",
    "get_position_state_cache",
    "reset_position_state_cache",
]
