"""Unit and concurrency stress tests for `monika.core.config.file_lock`."""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading

import pytest

from monika.core.config.atomic_writer import AtomicConfigWriter
from monika.core.config.file_lock import config_file_lock
from monika.core.paths import get_config_dir


def test_sync_lock_reentrant_and_context_manager(tmp_path: Path) -> None:
    lock = config_file_lock(tmp_path)
    events: list[str] = []

    with lock:
        events.append("outer")
        with lock:
            events.append("inner")
        AtomicConfigWriter.write(tmp_path / "settings.yaml", {"app_name": "Monika", "n": 1}, create_backup=False)
        AtomicConfigWriter.update_in_place(tmp_path / "settings.yaml", {"n": 2}, create_backup=False)

    assert events == ["outer", "inner"]
    assert (tmp_path / "settings.yaml").is_file()


def test_default_config_dir_resolution_and_exception_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MONIKA_CONFIG_DIR", str(tmp_path))
    assert get_config_dir().resolve() == tmp_path.resolve()

    lock = config_file_lock()
    with pytest.raises(RuntimeError, match="boom"):
        with lock:
            raise RuntimeError("boom")

    # Lock must be cleanly released after exception so subsequent acquire succeeds
    with lock:
        acquired = True
    assert acquired is True


@pytest.mark.asyncio
async def test_async_reentrant_to_thread_handoff_and_child_task_isolation(tmp_path: Path) -> None:
    lock = config_file_lock(tmp_path)
    trace: list[str] = []

    async def child_worker() -> None:
        async with lock:
            trace.append("child_enter")
            trace.append("child_exit")

    async with lock:
        trace.append("parent_enter")
        async with lock:
            trace.append("parent_nested_async")

        # Worker thread inside asyncio.to_thread must reuse lock without deadlocking
        await asyncio.to_thread(
            AtomicConfigWriter.write,
            tmp_path / "models.yaml",
            {"schema_version": 1, "providers": {}, "models": {}},
            create_backup=False,
        )

        # Spawned task inherits ContextVar copy, yet must NOT enter before parent releases!
        child = asyncio.create_task(child_worker())
        await asyncio.sleep(0.03)
        trace.append("parent_before_exit")

    await child
    assert trace.index("parent_before_exit") < trace.index("child_enter")
    assert trace == [
        "parent_enter",
        "parent_nested_async",
        "parent_before_exit",
        "child_enter",
        "child_exit",
    ]


@pytest.mark.asyncio
async def test_async_exception_cleanup_and_parallel_to_thread_serialization(tmp_path: Path) -> None:
    lock = config_file_lock(tmp_path)

    with pytest.raises(ValueError, match="async_boom"):
        async with lock:
            raise ValueError("async_boom")

    concurrent_inside = 0
    max_concurrent = 0
    counter_guard = threading.Lock()

    def _work() -> None:
        nonlocal concurrent_inside, max_concurrent
        with lock:
            with counter_guard:
                concurrent_inside += 1
                max_concurrent = max(max_concurrent, concurrent_inside)
            threading.Event().wait(0.015)
            with counter_guard:
                concurrent_inside -= 1

    async with lock:
        await asyncio.gather(asyncio.to_thread(_work), asyncio.to_thread(_work))

    assert max_concurrent == 1


def test_gc_loop_lock_pruning_and_os_timeout(tmp_path: Path) -> None:
    async def _run_on_ephemeral_loop() -> None:
        async with config_file_lock(tmp_path):
            assert True

    asyncio.run(_run_on_ephemeral_loop())
    asyncio.run(_run_on_ephemeral_loop())

    # Verify contention timeout across OS threads using different directories or short timeout
    holder_entered = threading.Event()
    release_holder = threading.Event()

    def _hold() -> None:
        with config_file_lock(tmp_path, timeout=2.0):
            holder_entered.set()
            release_holder.wait(2.0)

    t = threading.Thread(target=_hold)
    t.start()
    try:
        assert holder_entered.wait(2.0)
        with pytest.raises(TimeoutError, match="Could not acquire"):
            with config_file_lock(tmp_path, timeout=0.06):
                raise AssertionError("Should not acquire held OS lock")
    finally:
        release_holder.set()
        t.join(timeout=3.0)


def test_cross_process_os_lock_hold_cleans_up_process_gate(tmp_path: Path) -> None:
    from monika.core.primitives.file_lock import FileLockGuard

    with FileLockGuard(tmp_path / ".monika_config.lock", timeout=2.0):
        with pytest.raises(TimeoutError):
            with config_file_lock(tmp_path, timeout=0.06):
                raise AssertionError("Should not acquire OS-held lock")


async def test_async_timeout_when_held_by_other_thread(tmp_path: Path) -> None:
    holder_entered = threading.Event()
    release_holder = threading.Event()

    def _hold() -> None:
        with config_file_lock(tmp_path, timeout=2.0):
            holder_entered.set()
            release_holder.wait(2.0)

    t = threading.Thread(target=_hold)
    t.start()
    try:
        assert holder_entered.wait(2.0)
        with pytest.raises(TimeoutError):
            async with config_file_lock(tmp_path, timeout=0.08):
                raise AssertionError("Should not acquire held lock")
    finally:
        release_holder.set()
        t.join(timeout=3.0)
