# ==============================================================================
# File: core/config/file_lock.py
# ==============================================================================

"""
Unified re-entrant sync/async/cross-process advisory lock for configuration YAML files.

Consolidates per-task async serialization, per-process thread serialization, and OS-level
file locking (via `FileLockGuard`) while safely supporting:
  - Same-task nested async re-entrancy (`async with` -> `async with`)
  - Async-to-worker-thread handoff (`async with` -> `await asyncio.to_thread(sync_fn)` using `with`)
  - Same-thread nested sync re-entrancy (`with` -> `with`)
  - Blocking spawned tasks (`asyncio.create_task(...)`) from illegally inheriting parent lock ownership
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import AbstractAsyncContextManager, AbstractContextManager, asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
import secrets
import threading
from types import TracebackType
import time
from typing import Optional
import weakref

from monika.core.paths import get_config_dir
from monika.core.primitives.file_lock import FileLockGuard


@dataclass
class _TokenState:
    owner_task_id: Optional[int]
    sync_gate: threading.Lock = field(default_factory=threading.Lock)
    active_sync_thread: Optional[int] = None
    sync_depth: int = 0
    async_depth: int = 0


_REGISTRY_LOCK = threading.Lock()
_PROCESS_GATES: dict[str, threading.Lock] = {}
_LOOP_ASYNC_GATES: dict[tuple[str, int], asyncio.Lock] = {}
_LOOP_REFS: dict[int, weakref.ref[asyncio.AbstractEventLoop]] = {}
_TOKEN_STATES: dict[str, _TokenState] = {}

_LOCK_CTX: ContextVar[Optional[dict[str, str]]] = ContextVar("monika_config_lock_tokens", default=None)


def _canonical_lock_key(config_dir: Path | str | None = None) -> tuple[str, Path]:
    base_dir = Path(config_dir).resolve() if config_dir is not None else get_config_dir().resolve()
    lock_path = base_dir / ".monika_config.lock"
    return str(base_dir).lower(), lock_path


def _get_process_gate(dir_key: str) -> threading.Lock:
    with _REGISTRY_LOCK:
        gate = _PROCESS_GATES.get(dir_key)
        if gate is None:
            gate = threading.Lock()
            _PROCESS_GATES[dir_key] = gate
        return gate


def _get_loop_gate(dir_key: str, loop: asyncio.AbstractEventLoop) -> asyncio.Lock:
    loop_id = id(loop)
    cache_key = (dir_key, loop_id)
    with _REGISTRY_LOCK:
        stale_loops = [lid for lid, ref in _LOOP_REFS.items() if ref() is None]
        for lid in stale_loops:
            _LOOP_REFS.pop(lid, None)
            for k in [key for key in _LOOP_ASYNC_GATES if key[1] == lid]:
                _LOOP_ASYNC_GATES.pop(k, None)

        gate = _LOOP_ASYNC_GATES.get(cache_key)
        if gate is None:
            gate = asyncio.Lock()
            _LOOP_ASYNC_GATES[cache_key] = gate
            _LOOP_REFS[loop_id] = weakref.ref(loop)
        return gate


def _current_task_id() -> Optional[int]:
    try:
        task = asyncio.current_task()
    except RuntimeError:
        return None
    return id(task) if task is not None else None


def _acquire_process_and_os_lock(
    process_gate: threading.Lock,
    lock_path: Path,
    timeout: float,
) -> FileLockGuard:
    effective_timeout = max(0.05, float(timeout))
    deadline = time.monotonic() + effective_timeout
    if not process_gate.acquire(timeout=effective_timeout):
        raise TimeoutError(f"Could not acquire process config lock for {lock_path} within {timeout}s")

    remaining = max(0.05, deadline - time.monotonic())
    guard = FileLockGuard(lock_path, timeout=remaining)
    try:
        guard.__enter__()
    except Exception:
        process_gate.release()
        raise
    return guard


def _release_process_and_os_lock(guard: FileLockGuard, process_gate: threading.Lock) -> None:
    try:
        guard.__exit__(None, None, None)
    finally:
        process_gate.release()


class ConfigFileLock:
    """Dual sync/async re-entrant cross-process lock bound to a configuration directory."""

    def __init__(self, config_dir: Path | str | None = None, *, timeout: float = 30.0) -> None:
        self._explicit_dir = Path(config_dir) if config_dir is not None else None
        self.timeout = float(timeout)
        self._sync_cms: list[AbstractContextManager[None]] = []
        self._async_cms: list[AbstractAsyncContextManager[None]] = []

    def _resolve(self) -> tuple[str, Path]:
        return _canonical_lock_key(self._explicit_dir)

    @contextmanager
    def sync_lock(self) -> Iterator[None]:
        """Acquire exclusive lock synchronously (safe for nested calls and `asyncio.to_thread` handoff)."""
        dir_key, lock_path = self._resolve()
        tokens = _LOCK_CTX.get() or {}
        token = tokens.get(dir_key)
        state = _TOKEN_STATES.get(token) if token else None
        cur_task = _current_task_id()
        cur_thread = threading.get_ident()

        if state is not None and state.active_sync_thread == cur_thread and state.sync_depth > 0:
            state.sync_depth += 1
            try:
                yield
            finally:
                state.sync_depth -= 1
            return

        if state is not None and cur_task is None:
            with state.sync_gate:
                state.active_sync_thread = cur_thread
                state.sync_depth = 1
                try:
                    yield
                finally:
                    state.sync_depth = 0
                    state.active_sync_thread = None
            return

        process_gate = _get_process_gate(dir_key)
        guard = _acquire_process_and_os_lock(process_gate, lock_path, self.timeout)
        new_token = secrets.token_hex(8)
        new_state = _TokenState(
            owner_task_id=cur_task,
            active_sync_thread=cur_thread,
            sync_depth=1,
        )
        _TOKEN_STATES[new_token] = new_state
        new_map = dict(tokens)
        new_map[dir_key] = new_token
        ctx_tok = _LOCK_CTX.set(new_map)
        try:
            yield
        finally:
            try:
                _TOKEN_STATES.pop(new_token, None)
                _LOCK_CTX.reset(ctx_tok)
            finally:
                _release_process_and_os_lock(guard, process_gate)

    @asynccontextmanager
    async def async_lock(self) -> AsyncIterator[None]:
        """Acquire exclusive lock asynchronously with same-task re-entrancy and child-task isolation."""
        dir_key, lock_path = self._resolve()
        tokens = _LOCK_CTX.get() or {}
        token = tokens.get(dir_key)
        state = _TOKEN_STATES.get(token) if token else None
        cur_task = _current_task_id()

        if state is not None and cur_task is not None and state.owner_task_id == cur_task:
            state.async_depth += 1
            try:
                yield
            finally:
                state.async_depth -= 1
            return

        loop = asyncio.get_running_loop()
        loop_gate = _get_loop_gate(dir_key, loop)
        async with asyncio.timeout(self.timeout):
            await loop_gate.acquire()

        try:
            process_gate = _get_process_gate(dir_key)
            guard = await asyncio.to_thread(_acquire_process_and_os_lock, process_gate, lock_path, self.timeout)
        except Exception:
            loop_gate.release()
            raise

        new_token = secrets.token_hex(8)
        new_state = _TokenState(owner_task_id=cur_task, async_depth=1)
        _TOKEN_STATES[new_token] = new_state
        new_map = dict(tokens)
        new_map[dir_key] = new_token
        ctx_tok = _LOCK_CTX.set(new_map)
        try:
            yield
        finally:
            try:
                _TOKEN_STATES.pop(new_token, None)
                _LOCK_CTX.reset(ctx_tok)
            finally:
                try:
                    await asyncio.shield(asyncio.to_thread(_release_process_and_os_lock, guard, process_gate))
                finally:
                    loop_gate.release()

    def __enter__(self) -> None:
        cm = self.sync_lock()
        cm.__enter__()
        self._sync_cms.append(cm)

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        cm = self._sync_cms.pop()
        cm.__exit__(exc_type, exc_val, exc_tb)

    async def __aenter__(self) -> None:
        cm = self.async_lock()
        await cm.__aenter__()
        self._async_cms.append(cm)

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        cm = self._async_cms.pop()
        await cm.__aexit__(exc_type, exc_val, exc_tb)


def config_file_lock(config_dir: Path | str | None = None, *, timeout: float = 30.0) -> ConfigFileLock:
    """Create a unified re-entrant config file lock for the target config directory."""
    return ConfigFileLock(config_dir=config_dir, timeout=timeout)


__all__ = ["ConfigFileLock", "config_file_lock"]
