# ==============================================================================
# File: tests/notifications/test_notifications_hardening.py
# Description: Wave 7 tests for AgentNotifier outbox priority, poison-pill eviction,
#              secret redaction, Discord webhook forwarding, and CancelledError propagation
# ==============================================================================

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.error import BadRequest, NetworkError

from monika.infrastructure.notifications.telegram_notifier import AgentNotifier


@pytest.fixture(autouse=True)
def _reset_notifier_state():
    AgentNotifier._outbox.clear()
    AgentNotifier._loaded_from_disk = True
    AgentNotifier._flush_lock = None
    AgentNotifier._flush_lock_loop = None
    yield
    AgentNotifier._outbox.clear()


@pytest.mark.asyncio
async def test_notifier_poison_pill_evicted_while_transient_retained(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """4xx BadRequest drops the unsendable poison-pill item instead of deadlocking later alerts."""
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "999")

    with patch("monika.infrastructure.notifications.telegram_notifier.Bot") as mock_bot_cls:
        bot = MagicMock()
        bot.send_message = AsyncMock(side_effect=[BadRequest("Message is too long"), BadRequest("Bad HTML"), "ok"])
        mock_bot_cls.return_value = bot

        notifier = AgentNotifier()
        notifier._enqueue_outbox_item("bad poison item")
        notifier._enqueue_outbox_item("good alert item")

        sent = await notifier.flush_outbox()
        # Poison item was dropped cleanly on 4xx BadRequest and good item delivered in the same pass
        assert sent == 1
        assert len(notifier._outbox) == 0

        # Transient NetworkError keeps item queued in outbox
        bot.send_message = AsyncMock(side_effect=NetworkError("DNS timeout"))
        await notifier.send_warning("Secret sk-live-abcdef12345678901234567890")
        assert len(notifier._outbox) == 1
        assert "sk-live-abcdef12345678901234567890" not in notifier._outbox[0]["text"]


@pytest.mark.asyncio
async def test_notifier_critical_priority_and_discord_without_telegram(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Critical alerts flush ahead of info alerts; Discord webhook dispatches even when Telegram is unconfigured."""
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_ADMIN_CHAT_ID", raising=False)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.example/api/webhooks/123/abc")

    posted: list[tuple[str, dict]] = []

    class _FakeResp:
        status = 204

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

    class _FakeSession:
        closed = False

        def post(self, url, json=None, **_):
            posted.append((url, json or {}))
            return _FakeResp()

    fake_factory = MagicMock()
    fake_factory.get_session = AsyncMock(return_value=_FakeSession())

    with patch(
        "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance",
        return_value=fake_factory,
    ):
        notifier = AgentNotifier()
        await notifier.send_critical("Drawdown breach detected")

    assert len(posted) == 1
    assert "Drawdown breach detected" in posted[0][1]["content"]

    # Priority ordering check on outbox
    notifier._enqueue_outbox_item("low info", critical=False)
    notifier._enqueue_outbox_item("urgent crit", critical=True)
    assert notifier._outbox[0]["text"] == "urgent crit"


@pytest.mark.asyncio
async def test_notifier_flush_outbox_loop_propagates_cancelled_error():
    """flush_outbox_loop must re-raise asyncio.CancelledError cleanly per AGENTS.md §5.3."""
    with patch.dict(os.environ, {}, clear=True):
        notifier = AgentNotifier()
    task = asyncio.create_task(notifier.flush_outbox_loop(interval_seconds=60))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
