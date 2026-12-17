"""Unit tests for core.primitives.async_tasks tracked task spawning and draining."""

from __future__ import annotations

import asyncio
import logging

import pytest

from monika.core.primitives.async_tasks import cancel_and_await_task, drain_tracked_tasks, spawn_tracked_task


@pytest.mark.asyncio
async def test_spawn_tracked_task_success_and_discard(caplog: pytest.LogCaptureFixture) -> None:
    tasks: set[asyncio.Task[object]] = set()
    test_logger = logging.getLogger("test.async_tasks.success")

    async def _ok() -> str:
        await asyncio.sleep(0.01)
        return "done"

    loop = asyncio.get_running_loop()
    task = spawn_tracked_task(_ok(), task_set=tasks, name="ok_task", logger=test_logger, loop=loop)
    assert task in tasks
    assert await task == "done"
    await asyncio.sleep(0)
    assert task not in tasks
    assert not caplog.records


@pytest.mark.asyncio
async def test_spawn_tracked_task_logs_exception_and_handles_cancellation(caplog: pytest.LogCaptureFixture) -> None:
    tasks: set[asyncio.Task[object]] = set()
    test_logger = logging.getLogger("test.async_tasks.fail")

    async def _boom() -> None:
        raise RuntimeError("boom_bg")

    async def _sleep_forever() -> None:
        await asyncio.sleep(10)

    with caplog.at_level(logging.WARNING, logger="test.async_tasks.fail"):
        failing = spawn_tracked_task(_boom(), task_set=tasks, name="boom_task", logger=test_logger)
        await asyncio.gather(failing, return_exceptions=True)

    await asyncio.sleep(0)
    assert failing not in tasks
    assert any("boom_task" in rec.message and "boom_bg" in rec.message for rec in caplog.records)

    cancelled_task = spawn_tracked_task(_sleep_forever(), task_set=tasks, name="cancel_task", logger=test_logger)
    await asyncio.sleep(0)
    cancelled_task.cancel()
    await asyncio.gather(cancelled_task, return_exceptions=True)
    await asyncio.sleep(0)
    assert cancelled_task not in tasks


@pytest.mark.asyncio
async def test_drain_tracked_tasks_empty_completes_and_timeout_cancels() -> None:
    tasks: set[asyncio.Task[object]] = set()
    test_logger = logging.getLogger("test.async_tasks.drain")

    # Empty set fast-path
    await drain_tracked_tasks(tasks, timeout=0.1)
    assert not tasks

    # Fast completion without timeout cancellation
    async def _quick() -> None:
        await asyncio.sleep(0.01)

    spawn_tracked_task(_quick(), task_set=tasks, name="quick_task", logger=test_logger)
    await drain_tracked_tasks(tasks, timeout=1.0)
    assert not tasks

    # Straggler exceeded timeout -> cancelled and removed
    async def _slow() -> None:
        await asyncio.sleep(10)

    slow = spawn_tracked_task(_slow(), task_set=tasks, name="slow_task", logger=test_logger)
    await drain_tracked_tasks(tasks, timeout=0.02)
    assert slow.cancelled()
    assert not tasks


@pytest.mark.asyncio
async def test_cancel_and_await_task_branches(caplog: pytest.LogCaptureFixture) -> None:
    test_logger = logging.getLogger("test.async_tasks.cancel")

    # None or already done -> no-op
    await cancel_and_await_task(None, name="none_task", logger=test_logger)

    async def _quick() -> None:
        return None

    done_task = asyncio.create_task(_quick())
    await done_task
    await cancel_and_await_task(done_task, name="done_task", logger=test_logger)

    async def _already_failed() -> None:
        raise RuntimeError("already failed")

    failed_done = asyncio.create_task(_already_failed())
    await asyncio.sleep(0)
    with caplog.at_level(logging.DEBUG, logger="test.async_tasks.cancel"):
        await cancel_and_await_task(failed_done, name="failed_done", logger=test_logger)
    assert any("failed_done" in rec.message and "already failed" in rec.message for rec in caplog.records)

    async def _sleep_forever2() -> None:
        await asyncio.sleep(10)

    cancelled_done = asyncio.create_task(_sleep_forever2())
    cancelled_done.cancel()
    await asyncio.gather(cancelled_done, return_exceptions=True)
    await cancel_and_await_task(cancelled_done, name="cancelled_done", logger=test_logger)

    # Normal cancel -> child CancelledError absorbed when caller is NOT being cancelled
    async def _hang() -> None:
        await asyncio.sleep(10)

    hang_task = asyncio.create_task(_hang())
    await asyncio.sleep(0)
    await cancel_and_await_task(hang_task, name="hang_task", logger=test_logger)
    assert hang_task.cancelled()

    # Child raises Exception during shutdown await -> logged cleanly
    async def _error_on_cancel() -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError as exc:
            raise RuntimeError("cleanup boom") from exc

    err_task = asyncio.create_task(_error_on_cancel())
    await asyncio.sleep(0)
    with caplog.at_level(logging.DEBUG, logger="test.async_tasks.cancel"):
        await cancel_and_await_task(err_task, name="err_task", logger=test_logger)
    assert any("err_task" in rec.message and "cleanup boom" in rec.message for rec in caplog.records)

    # Outer task cancelled while awaiting child cancellation -> must propagate CancelledError
    async def _shielded_child() -> None:
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            await asyncio.sleep(0.05)
            raise

    child = asyncio.create_task(_shielded_child())
    await asyncio.sleep(0)

    async def _outer() -> None:
        await cancel_and_await_task(child, name="outer_cancel", logger=test_logger)

    outer = asyncio.create_task(_outer())
    await asyncio.sleep(0.01)
    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer
