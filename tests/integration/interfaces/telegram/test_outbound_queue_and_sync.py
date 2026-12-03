# ==============================================================================
# File: tests/telegram_bot/test_fase6_outbound_queue_and_sync.py
# Description: Unit tests for Phase 6 (Telegram Outbound Queue, Anti-FloodWait,
#              Offline Disk Buffer, and API Gateway Contract Synchronization)
# ==============================================================================

import asyncio
import contextlib
import os
import json
import time
from types import SimpleNamespace
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from fastapi.testclient import TestClient
from telegram.error import NetworkError, RetryAfter, TimedOut

from monika.interfaces.telegram.bot import TelegramBot, _PollingBotProxy
from monika.interfaces.dashboard.api import app, _allowed_origins
from tests.conftest import create_mock_async_session


@pytest.mark.asyncio
async def test_telegram_outbound_queue_send_and_rate_limiting(tmp_path, monkeypatch):
    """Verify outbound queue worker consumes items with token-bucket rate limiting."""
    import monika.interfaces.telegram.controllers.outbound as outbound_mod

    bot = TelegramBot(settings={})
    bot.admin_chat_id = 12345
    bot._is_running = True
    bot._offline_queue_file = str(tmp_path / "offline_queue.jsonl")

    sent_done = asyncio.Event()
    now = [1000.0]
    orig_sleep = asyncio.sleep

    async def _fast_sleep(delay: float) -> None:
        now[0] += max(0.0, delay)
        await orig_sleep(0)

    monkeypatch.setattr(
        outbound_mod,
        "time",
        SimpleNamespace(time=lambda: now[0], monotonic=time.monotonic),
    )
    monkeypatch.setattr(outbound_mod.asyncio, "sleep", _fast_sleep)

    async def _on_send(*args, **kwargs):
        if mock_send.call_count >= 2:
            sent_done.set()

    mock_send = AsyncMock(side_effect=_on_send)
    mock_app = MagicMock()
    mock_app.bot.send_message = mock_send
    bot._app = mock_app

    worker = asyncio.create_task(bot._process_outbound_queue())
    bot._outbound_worker_task = worker

    # Send 2 notifications
    await bot.send_notification("Message 1")
    await bot.send_notification("Message 2")

    await asyncio.wait_for(sent_done.wait(), timeout=1.0)

    bot._is_running = False
    worker.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await worker

    assert mock_send.call_count == 2


@pytest.mark.asyncio
async def test_telegram_outbound_retry_after_backoff(tmp_path, monkeypatch):
    """Verify RetryAfter exception pauses queue and retries successfully."""
    import monika.interfaces.telegram.controllers.outbound as outbound_mod

    bot = TelegramBot(settings={})
    bot.admin_chat_id = 12345
    bot._is_running = True
    bot._offline_queue_file = str(tmp_path / "offline_queue.jsonl")

    now_mono = [100.0]
    orig_sleep = asyncio.sleep

    async def _fast_sleep(delay: float) -> None:
        now_mono[0] += max(0.0, delay)
        await orig_sleep(0)

    monkeypatch.setattr(
        outbound_mod,
        "time",
        SimpleNamespace(time=time.time, monotonic=lambda: now_mono[0]),
    )
    monkeypatch.setattr(outbound_mod.asyncio, "sleep", _fast_sleep)

    retried = asyncio.Event()

    async def _send_with_retry(*args, **kwargs):
        if mock_send.call_count == 1:
            raise RetryAfter(0.05)
        retried.set()
        return MagicMock()

    mock_send = AsyncMock(side_effect=_send_with_retry)

    mock_app = MagicMock()
    mock_app.bot.send_message = mock_send
    bot._app = mock_app

    worker = asyncio.create_task(bot._process_outbound_queue())
    bot._outbound_worker_task = worker

    await bot.send_notification("Alert with flood control")
    await asyncio.wait_for(retried.wait(), timeout=1.0)

    bot._is_running = False
    worker.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await worker

    assert mock_send.call_count == 2


@pytest.mark.asyncio
async def test_telegram_offline_buffer_persistence_and_flush(tmp_path):
    """Verify critical alerts persist to disk during network error and flush upon reconnection."""
    offline_file = str(tmp_path / "offline_queue.jsonl")
    bot = TelegramBot(settings={})
    bot.admin_chat_id = 12345
    bot._is_running = True
    bot._offline_queue_file = offline_file

    saved = asyncio.Event()
    orig_save = bot._outbound.save_to_offline_buffer_async

    async def _save_and_signal(item):
        await orig_save(item)
        saved.set()

    bot._outbound.save_to_offline_buffer_async = _save_and_signal

    mock_send = AsyncMock(side_effect=NetworkError("Connection refused"))
    mock_app = MagicMock()
    mock_app.bot.send_message = mock_send
    bot._app = mock_app

    worker = asyncio.create_task(bot._process_outbound_queue())
    bot._outbound_worker_task = worker

    # Critical alert that matches keyword "RiskGate"
    await bot.send_notification("🚨 RiskGate Breach: Max Drawdown Exceeded", is_critical=True)
    await asyncio.wait_for(saved.wait(), timeout=1.0)

    bot._is_running = False
    worker.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await worker

    # Verify saved to disk buffer
    assert os.path.exists(offline_file)
    with open(offline_file, "r", encoding="utf-8") as f:
        content = f.read()
    assert "RiskGate Breach" in content

    # Now simulate recovery and flush
    bot._is_running = True
    await bot._flush_offline_queue()

    # Outbound queue should now have the recovered item
    assert bot._outbound_queue.qsize() == 1
    recovered_item = await bot._outbound_queue.get()
    assert "RECOVERED OFFLINE ALERT" in recovered_item["text"]
    assert not os.path.exists(offline_file)


@pytest.mark.asyncio
async def test_telegram_outbound_transient_network_error_retry(tmp_path, monkeypatch):
    """Verify outbound queue worker retries transient NetworkError/TimedOut up to 3 times before dropping."""
    bot = TelegramBot(settings={})
    bot.admin_chat_id = 12345
    bot._is_running = True
    bot._offline_queue_file = str(tmp_path / "offline_queue.jsonl")

    call_count = 0
    done = asyncio.Event()

    async def flaky_send(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count <= 2:
            raise TimedOut("Connection timed out")
        done.set()
        return MagicMock()

    mock_app = MagicMock()
    mock_app.bot.send_message = AsyncMock(side_effect=flaky_send)
    bot._app = mock_app

    worker = asyncio.create_task(bot._process_outbound_queue())
    bot._outbound_worker_task = worker

    orig_sleep = asyncio.sleep

    async def fast_sleep(_s):
        await orig_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    await bot.send_notification("Transient test notification", is_critical=False)

    await asyncio.wait_for(done.wait(), timeout=1.0)

    bot._is_running = False
    worker.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await worker

    assert call_count == 3


@pytest.mark.asyncio
async def test_telegram_idle_polling_recovery_observation(tmp_path):
    """Verify _PollingBotProxy observes successful idle get_updates, resets consecutive errors, and auto-flushes offline buffer."""
    offline_file = str(tmp_path / "offline_queue.jsonl")
    bot = TelegramBot(settings={})
    bot.admin_chat_id = 12345
    bot._is_running = True
    bot._offline_queue_file = offline_file
    bot._consecutive_network_errors = 5

    # Write a test offline message
    with open(offline_file, "w", encoding="utf-8") as f:
        f.write('{"chat_id": 12345, "text": "Urgent alert", "timestamp": "2026-11-10T18:00:00Z"}\n')

    flushed = asyncio.Event()
    orig_flush = bot._outbound.flush_offline_queue

    async def _flush_and_signal():
        await orig_flush()
        flushed.set()

    bot._outbound.flush_offline_queue = _flush_and_signal

    # Mock real bot returning empty updates (idle condition)
    mock_real_bot = AsyncMock()
    mock_real_bot.get_updates = AsyncMock(return_value=())

    proxy = _PollingBotProxy(mock_real_bot, on_poll_success=bot._on_poll_success)

    # Call get_updates on proxy (simulating idle polling iteration in Updater)
    res = await proxy.get_updates(offset=100)
    assert res == ()

    # Verify recovery: counter reset to 0
    assert bot._consecutive_network_errors == 0

    # Wait deterministically for flush background task
    await asyncio.wait_for(flushed.wait(), timeout=1.0)

    # Verify offline file was flushed
    assert not os.path.exists(offline_file)
    assert bot._outbound_queue.qsize() == 1
    item = await bot._outbound_queue.get()
    assert "RECOVERED OFFLINE ALERT" in item["text"]


@pytest.mark.asyncio
async def test_action_close_batch_contract_synchronization(db_session, monkeypatch):
    """Verify POST /api/actions/close-batch aligns contract with frontend expectations."""
    import httpx
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
    import monika.infrastructure.database.db as database_db

    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database_db, "AsyncSessionLocal", factory)
    monkeypatch.setattr(database_db, "get_sessionmaker", lambda: factory)

    env = {"DASHBOARD_API_KEYS": "admin:test_adm_key"}
    transport = httpx.ASGITransport(app=app)
    with patch.dict(os.environ, env):
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://test",
            headers={"X-API-Key": "test_adm_key"},
        ) as client:
            resp = await client.post(
                "/api/v1/actions/close-batch",
                json={"tickets": [101, 102], "reason": "Test close batch"},
            )

            assert resp.status_code == 200
            data = resp.json()
            assert data["status"] == "success"
            assert "closed_count" in data
            assert "failed_count" in data
            assert "message" in data
            assert "result" in data


def test_dashboard_cors_origins():
    """Verify 127.0.0.1 Vite dev server origins are authorized in CORS."""
    assert "http://127.0.0.1:5173" in _allowed_origins
    assert "http://127.0.0.1:4173" in _allowed_origins
