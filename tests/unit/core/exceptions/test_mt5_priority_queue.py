import asyncio
import threading
import pytest
from unittest.mock import AsyncMock, patch
from monika.core.exceptions import BrokerConnectionError
from monika.infrastructure.brokers.mt5.client import (
    MT5Client,
    PRIORITY_CRITICAL,
    PRIORITY_STANDARD,
    PRIORITY_BACKGROUND,
)


@pytest.mark.asyncio
async def test_mt5_priority_queue_preemption():
    """Verify that Critical (0) jumps ahead of Standard (5) and Background (10)."""
    client = MT5Client()
    execution_order = []
    started = threading.Event()
    release = threading.Event()

    def blocker_task():
        started.set()
        release.wait(timeout=2.0)
        execution_order.append("blocker")
        return "blocker_done"

    def bg_task():
        execution_order.append("background_10")
        return "bg_done"

    def std_task():
        execution_order.append("standard_5")
        return "std_done"

    def crit_task():
        execution_order.append("critical_0")
        return "crit_done"

    t_block = asyncio.create_task(client._run(blocker_task, priority=PRIORITY_BACKGROUND))
    try:
        assert await asyncio.to_thread(started.wait, 2.0)

        # While worker is blocked, enqueue background (10), standard (5), critical (0)
        t_bg = asyncio.create_task(client._run(bg_task, priority=PRIORITY_BACKGROUND))
        t_std = asyncio.create_task(client._run(std_task, priority=PRIORITY_STANDARD))
        t_crit = asyncio.create_task(client._run(crit_task, priority=PRIORITY_CRITICAL))
        await asyncio.sleep(0)
        release.set()

        await asyncio.gather(t_block, t_bg, t_std, t_crit)
    finally:
        release.set()

    # Critical (0) should execute first, then Standard (5), then Background (10)
    assert execution_order == ["blocker", "critical_0", "standard_5", "background_10"]


@pytest.mark.asyncio
async def test_mt5_disconnect_drains_pending_futures():
    """Verify that calling disconnect() rejects all pending tasks instead of hanging forever."""
    client = MT5Client()
    blocker_started = threading.Event()
    release = threading.Event()

    def slow_blocker():
        blocker_started.set()
        release.wait(timeout=2.0)
        return "done"

    def pending_task():
        return "should_not_run"

    t_block = asyncio.create_task(client._run(slow_blocker, priority=PRIORITY_BACKGROUND))
    try:
        assert await asyncio.to_thread(blocker_started.wait, 2.0)

        # Queue pending task while worker is actively occupied
        t_pending = asyncio.create_task(client._run(pending_task, priority=PRIORITY_BACKGROUND))
        await asyncio.sleep(0)

        # Trigger disconnect while pending_task is guaranteed in queue
        release.set()
        import sys
        from types import SimpleNamespace

        with patch.dict(sys.modules, {"MetaTrader5": SimpleNamespace(shutdown=lambda: None)}):
            await client.disconnect()
        await asyncio.gather(t_block, return_exceptions=True)

        # Pending task must receive ConnectionError instead of hanging forever
        with pytest.raises(ConnectionError, match="MT5 disconnected"):
            await t_pending
    finally:
        release.set()


@pytest.mark.asyncio
async def test_mt5_emergency_methods_and_aliases():
    """Verify emergency_close_all, kill_switch, and modify_order aliases and prioritization."""
    client = MT5Client()
    client._connected = True
    client.ensure_connected = AsyncMock(return_value=True)

    # Mock open positions
    mock_pos = [{"ticket": 101, "symbol": "EURUSD", "volume": 0.1}]
    client._run = AsyncMock()

    # Test close_all_positions calls _run with PRIORITY_CRITICAL
    client._run.side_effect = [
        mock_pos,  # for _get_open_positions
        {"success": True},  # for _close_position
    ]
    res = await client.emergency_close_all(comment="EMERGENCY")
    assert res["closed"] == 1
    # Check that _get_open_positions was enqueued with PRIORITY_CRITICAL
    assert client._run.call_args_list[0].kwargs.get("priority") == PRIORITY_CRITICAL

    # Test modify_order alias
    client.modify_position = AsyncMock(return_value={"success": True})
    mod_res = await client.modify_order(ticket=101, sl=1.0800, tp=1.0950)
    assert mod_res["success"] is True
    client.modify_position.assert_called_once_with(ticket=101, sl=1.0800, tp=1.0950)

    # Test kill_switch
    client.close_all_positions = AsyncMock(return_value={"closed": 1, "failed": 0})
    client.disconnect = AsyncMock()
    ks_res = await client.kill_switch("EMERGENCY")
    assert ks_res["closed"] == 1
    client.close_all_positions.assert_called_once()
    client.disconnect.assert_called_once()


@pytest.mark.asyncio
async def test_mt5_executor_self_healing_after_shutdown():
    """Verify that _ensure_worker resurrects ThreadPoolExecutor if it was shut down."""
    client = MT5Client()
    # Simulate prior shutdown
    client._executor.shutdown(wait=False)
    assert getattr(client._executor, "_shutdown", False) is True

    # Calling _ensure_worker should create a new live executor
    queue = client._ensure_worker()
    assert queue is not None
    assert getattr(client._executor, "_shutdown", False) is False

    # Clean up
    await client.disconnect()


@pytest.mark.asyncio
async def test_mt5_priority_queue_bounded_rejection():
    """Verify that bounded PriorityQueue(maxsize=256) rejects overflow with BrokerConnectionError."""
    client = MT5Client()
    blocker_started = threading.Event()
    release = threading.Event()

    def slow_blocker():
        blocker_started.set()
        release.wait(timeout=2.0)
        return "blocker_done"

    t_block = asyncio.create_task(client._run(slow_blocker, priority=PRIORITY_BACKGROUND))
    try:
        assert await asyncio.to_thread(blocker_started.wait, 2.0)

        # Queue should now have maxsize=256
        queue = client._ensure_worker()
        assert queue.maxsize == 256

        loop = asyncio.get_running_loop()
        # Directly fill queue to capacity (256 items) with unique counters
        i = 0
        while not queue.full():
            i += 1
            fut = loop.create_future()
            queue.put_nowait((10, i, lambda: 1, (), {}, fut))

        # The 257th item must raise BrokerConnectionError immediately (fail-closed)
        with pytest.raises(BrokerConnectionError, match="MT5 worker queue full"):
            await client._run(lambda: 1, priority=PRIORITY_STANDARD)
    finally:
        release.set()
        await client.disconnect()
        await asyncio.gather(t_block, return_exceptions=True)


@pytest.mark.asyncio
async def test_mt5_consecutive_timeouts_heals_worker():
    """Verify that 3 consecutive timeouts reset the worker ThreadPoolExecutor and mark client disconnected."""
    client = MT5Client()
    client._connected = True
    release = threading.Event()

    def hanging_task():
        release.wait(timeout=2.0)
        return "done"

    initial_executor = client._executor
    try:
        # First 2 timeouts
        with pytest.raises(TimeoutError):
            await client._run(hanging_task, timeout=0.01)
        assert client._consecutive_timeouts == 1
        assert client._connected is True

        with pytest.raises(TimeoutError):
            await client._run(hanging_task, timeout=0.01)
        assert client._consecutive_timeouts == 2
        assert client._connected is True

        # 3rd timeout triggers healing
        with pytest.raises(TimeoutError):
            await client._run(hanging_task, timeout=0.01)

        assert client._connected is False
        assert client._consecutive_timeouts == 0
        assert client._executor is not initial_executor
    finally:
        release.set()
        await client.disconnect()


@pytest.mark.asyncio
async def test_mt5_worker_recovers_immediately_while_old_thread_still_hung():
    """After 3 timeouts, new tasks MUST succeed on healed executor even while old thread remains blocked."""
    client = MT5Client()
    client._connected = True
    release_stuck = threading.Event()
    started = threading.Event()

    def permanently_hung_ipc():
        started.set()
        release_stuck.wait(timeout=10.0)
        return "late"

    try:
        # Enqueue 1 stuck task + 5 concurrent timeouts in generation 0 -> only 1 reset must happen!
        t_first = asyncio.create_task(client._run(permanently_hung_ipc, timeout=0.04))
        await asyncio.to_thread(started.wait, 2.0)

        # Also queue a waiter whose outer task gets cancelled (tests CancelledError -> future.cancel())
        async def _cancelled_caller():
            async with asyncio.timeout(0.02):
                return await client._run(lambda: "never", timeout=5.0)

        with pytest.raises(TimeoutError):
            await _cancelled_caller()

        # Launch 5 concurrent callers on the same hung generation 0
        concurrent_tasks = [asyncio.create_task(client._run(lambda: "queued", timeout=0.04)) for _ in range(5)]
        results = await asyncio.gather(t_first, *concurrent_tasks, return_exceptions=True)
        assert all(isinstance(r, TimeoutError) for r in results)

        # Generation MUST have incremented exactly once (0 -> 1), preventing a reset storm
        assert client._worker_generation == 1
        assert client._connected is False
        assert client._consecutive_timeouts == 0

        # Stale generation reset call is an idempotent no-op
        assert client._reset_worker_pipeline(expected_generation=0) is False

        # While the old OS thread is STILL blocked (release_stuck NOT set), new task runs IMMEDIATELY
        assert not release_stuck.is_set()
        recovered = await client._run(lambda: "healed_ok", timeout=0.5)
        assert recovered == "healed_ok"

        # Resetting when worker/queue are already None also works cleanly
        await client.disconnect()
        assert client._reset_worker_pipeline(expected_generation=client._worker_generation) is True
    finally:
        release_stuck.set()
        await client.disconnect()


@pytest.mark.asyncio
async def test_mt5_ensure_connected_ttl_caches_and_invalidates_fail_closed():
    """ensure_connected() reuses a 2s TTL after a live is_connected() probe and immediately invalidates on timeout/reset."""
    client = MT5Client()
    client._connected = True
    calls = {"n": 0}
    orig_run = client._run

    async def _counting_run(fn, *args, **kwargs):
        calls["n"] += 1
        return True

    client._run = _counting_run
    try:
        # 1st ensure_connected performs live is_connected probe -> caches TTL
        assert await client.ensure_connected() is True
        assert calls["n"] == 1

        # 2nd ensure_connected within 2s hits TTL fast-path without enqueuing another IPC call
        assert await client.ensure_connected() is True
        assert calls["n"] == 1

        # Resetting worker invalidates TTL immediately (fail-closed)
        assert client._reset_worker_pipeline(expected_generation=client._worker_generation) is True
        assert client._last_connected_ok_mono == 0.0
    finally:
        client._run = orig_run
        await client.disconnect()
