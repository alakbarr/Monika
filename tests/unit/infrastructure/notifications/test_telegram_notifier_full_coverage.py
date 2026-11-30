"""Full statement and branch coverage tests for infrastructure.notifications.telegram_notifier."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from telegram.error import BadRequest, RetryAfter, TelegramError

from monika.core.container import get_container
from monika.infrastructure.notifications import AgentNotifier, get_notifier
from monika.infrastructure.notifications.telegram_notifier import (
    _DISCORD_ALLOWED_HOSTS,
    _clamp_telegram_message,
    validate_notifier_webhook_url,
)


@pytest.fixture(autouse=True)
def _clean_notifier_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MONIKA_DATA_DIR", str(tmp_path))
    get_container().register("notifier_telegram_bot", None)
    AgentNotifier._outbox.clear()
    AgentNotifier._loaded_from_disk = False
    AgentNotifier._flush_lock = None
    AgentNotifier._flush_lock_loop = None
    yield
    AgentNotifier._outbox.clear()
    AgentNotifier._loaded_from_disk = False
    get_container().register("notifier_telegram_bot", None)


def test_webhook_validator_clamp_and_keyboards() -> None:
    assert validate_notifier_webhook_url("", _DISCORD_ALLOWED_HOSTS) is None
    assert validate_notifier_webhook_url("http://discord.com/api/webhooks/1/2", _DISCORD_ALLOWED_HOSTS) is None
    assert validate_notifier_webhook_url("https://u:p@discord.com/api/webhooks/1/2", _DISCORD_ALLOWED_HOSTS) is None
    assert validate_notifier_webhook_url("https://evil.com/hook", _DISCORD_ALLOWED_HOSTS) is None
    assert (
        validate_notifier_webhook_url("https://discord.com/api/webhooks/1/2", _DISCORD_ALLOWED_HOSTS)
        == "https://discord.com/api/webhooks/1/2"
    )

    long_msg = "x" * 5000
    clamped = _clamp_telegram_message(long_msg, max_len=100)
    assert len(clamped) == 100
    assert clamped.endswith("\n...[truncated]")

    kb1 = AgentNotifier.build_confirm_keyboard("act-1")
    assert len(kb1.inline_keyboard) == 2
    kb2 = AgentNotifier.build_trade_proposal_keyboard("an-1")
    assert len(kb2.inline_keyboard) == 1


def test_outbox_load_save_and_eviction(tmp_path: Path) -> None:
    outbox_file = tmp_path / "notifier_outbox.json"
    # Non-list JSON -> ignored cleanly
    outbox_file.write_text(json.dumps({"not": "a list"}), encoding="utf-8")
    AgentNotifier._loaded_from_disk = False
    AgentNotifier._ensure_loaded()

    # Valid list with mixed entries
    AgentNotifier._loaded_from_disk = False
    outbox_file.write_text(json.dumps(["bad", {"no_text": 1}, {"text": "saved_alert"}]), encoding="utf-8")
    AgentNotifier._ensure_loaded()
    assert len(AgentNotifier._outbox) == 1
    assert AgentNotifier._outbox[0]["text"] == "saved_alert"

    # Corrupt JSON -> caught cleanly
    AgentNotifier._loaded_from_disk = False
    outbox_file.write_text("{corrupt", encoding="utf-8")
    AgentNotifier._ensure_loaded()

    # _save_outbox_to_disk exception path
    with patch(
        "monika.infrastructure.notifications.telegram_notifier.atomic_write_text", side_effect=OSError("disk full")
    ):
        AgentNotifier._save_outbox_to_disk()

    # Eviction when full: non-critical evicted first, then pop() when all critical
    AgentNotifier._outbox.clear()
    for i in range(49):
        AgentNotifier._enqueue_outbox_item(f"crit_{i}", critical=True)
    AgentNotifier._enqueue_outbox_item("non_crit", critical=False)
    # 50 items: 49 critical + 1 non-critical -> adding critical evicts non-critical
    AgentNotifier._enqueue_outbox_item("crit_new", critical=True)
    assert all(item["critical"] for item in AgentNotifier._outbox)
    # Now all 50 are critical -> adding another critical hits pop()
    AgentNotifier._enqueue_outbox_item("crit_overflow", critical=True)
    assert AgentNotifier._outbox[0]["text"] == "crit_overflow"


@pytest.mark.asyncio
async def test_notifier_flush_lock_bot_cache_and_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok-1")
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "42")

    with patch("monika.infrastructure.notifications.telegram_notifier.Bot") as mock_bot:
        n1 = get_notifier()
        # Second init reuses cached bot from container
        n2 = AgentNotifier()
        assert mock_bot.call_count == 1
        assert n1.bot is n2.bot

    # flush_outbox early return when empty
    assert await n1.flush_outbox() == 0

    # flush_outbox with critical item + transient error (breaks loop, sent_count == 0)
    n1.bot.send_message = AsyncMock(side_effect=RuntimeError("transient"))
    n1._enqueue_outbox_item("m1")
    n1._enqueue_outbox_item("m_crit", critical=True)
    assert await n1.flush_outbox() == 0
    # Call again in same loop to hit _flush_lock reuse
    assert await n1.flush_outbox() == 0

    # flush_outbox_loop executes one iteration + swallows non-fatal error
    call_count = 0

    async def _fake_flush() -> int:
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError("loop flush error")
        raise asyncio.CancelledError()

    with patch.object(n1, "flush_outbox", side_effect=_fake_flush):
        with pytest.raises(asyncio.CancelledError):
            await n1.flush_outbox_loop(interval_seconds=0)
    assert call_count == 2


@pytest.mark.asyncio
async def test_discord_and_slack_forwarding_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "1234567890:ABCdefGHIjklMNOpqrsTUVwxyz")
    assert AgentNotifier().bot is None
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_ADMIN_CHAT_ID", raising=False)
    notifier = AgentNotifier()

    # Blocked invalid webhook URLs log warning
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "http://insecure.local/hook")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://evil.com/hook")
    await notifier.send_info("test")

    # Valid Discord & Slack URLs returning HTTP 500 + CancelledError + generic error
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/1/2")
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "https://hooks.slack.com/services/a/b/c")

    class _OkResp:
        status = 200

        async def __aenter__(self) -> _OkResp:
            return self

        async def __aexit__(self, *_args: object) -> bool:
            return False

    class _ErrResp:
        status = 500

        async def __aenter__(self) -> _ErrResp:
            return self

        async def __aexit__(self, *_args: object) -> bool:
            return False

    fake_session = MagicMock()
    fake_session.post.return_value = _OkResp()
    fake_factory = MagicMock()
    fake_factory.get_session = AsyncMock(return_value=fake_session)

    with patch(
        "monika.infrastructure.network.http_client_factory.HttpClientFactory.get_instance", return_value=fake_factory
    ):
        await notifier._forward_slack("ok msg")
        fake_session.post.return_value = _ErrResp()
        await notifier._forward_discord("msg")
        await notifier._forward_slack("msg")

        # Generic exception in post
        fake_session.post.side_effect = RuntimeError("net fail")
        await notifier._forward_discord("msg")
        await notifier._forward_slack("msg")

        # CancelledError propagates
        fake_session.post.side_effect = asyncio.CancelledError()
        with pytest.raises(asyncio.CancelledError):
            await notifier._forward_discord("msg")
        with pytest.raises(asyncio.CancelledError):
            await notifier._forward_slack("msg")


@pytest.mark.asyncio
async def test_send_all_branches_and_cycle_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok-2")
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "42")
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)

    with patch("monika.infrastructure.notifications.telegram_notifier.Bot"):
        notifier = AgentNotifier()

    fake_ledger = MagicMock()
    fake_ledger.register_intent = AsyncMock(return_value=(True, None))
    fake_ledger.mark_delivered = AsyncMock()
    fake_ledger.mark_flood_delayed = AsyncMock()
    fake_ledger.mark_failed = AsyncMock()

    with (
        patch(
            "monika.infrastructure.database.repositories.delivery_ledger_repo.SqlAlchemyDeliveryLedgerRepository",
            return_value=fake_ledger,
        ),
        patch("monika.infrastructure.notifications.telegram_notifier.get_activity_logger") as mock_act,
    ):
        act_logger = MagicMock()
        act_logger.telegram = AsyncMock()
        mock_act.return_value = act_logger

        # 1. With reply_markup on send_proposal & send_markdown & send_message
        notifier.bot.send_message = AsyncMock()
        kb = AgentNotifier.build_confirm_keyboard("a1")
        await notifier.send_proposal("prop", reply_markup=kb)
        await notifier.send_markdown("md")
        await notifier.send_message("alias")

        # 2. Duplicate skipped when ledger returns is_new=False
        fake_ledger.register_intent = AsyncMock(return_value=(False, None))
        await notifier.send_info("dup")
        assert fake_ledger.mark_delivered.await_count == 3

        # 3. BadRequest -> fallback plain text (with and without reply_markup)
        fake_ledger.register_intent = AsyncMock(return_value=(True, None))
        notifier.bot.send_message = AsyncMock(side_effect=[BadRequest("bad html"), None, BadRequest("bad html"), None])
        await notifier.send_info("bad1", reply_markup=kb)
        await notifier.send_info("bad2")

        # 4. TelegramError (non-RetryAfter) -> fallback plain text (with and without reply_markup)
        notifier.bot.send_message = AsyncMock(
            side_effect=[TelegramError("tg err"), None, TelegramError("tg err"), None]
        )
        await notifier.send_info("tg1", reply_markup=kb)
        await notifier.send_info("tg2")

        # 5. mark_delivered & activity logger exceptions swallowed
        fake_ledger.mark_delivered = AsyncMock(side_effect=RuntimeError("mark err"))
        act_logger.telegram = AsyncMock(side_effect=RuntimeError("act err"))
        notifier.bot.send_message = AsyncMock()
        await notifier.send_info("ok_with_log_err")

        # 6. RetryAfter -> mark_flood_delayed (plus error branch) + outbox
        notifier._outbox.clear()
        notifier.bot.send_message = AsyncMock(side_effect=RetryAfter(5))
        fake_ledger.mark_flood_delayed = AsyncMock(side_effect=RuntimeError("flood err"))
        await notifier.send_info("flood")

        # 7. Unrecoverable BadRequest on plain fallback -> mark_failed (plus error branch)
        notifier._outbox.clear()
        notifier.bot.send_message = AsyncMock(side_effect=[BadRequest("bad"), BadRequest("bad")])
        fake_ledger.mark_failed = AsyncMock(side_effect=RuntimeError("fail err"))
        await notifier.send_info("poison")

        # 8. Generic exception -> mark_failed (plus error branch) + outbox
        notifier._outbox.clear()
        notifier.bot.send_message = AsyncMock(side_effect=RuntimeError("network"))
        await notifier.send_info("generic_err")

        # 9. CancelledError propagates
        notifier._outbox.clear()
        notifier.bot.send_message = AsyncMock(side_effect=asyncio.CancelledError())
        with pytest.raises(asyncio.CancelledError):
            await notifier.send_info("cancel")

        # 10. Ledger register_intent exception still sends
        notifier._outbox.clear()
        fake_ledger.register_intent = AsyncMock(side_effect=RuntimeError("reg err"))
        notifier.bot.send_message = AsyncMock()
        await notifier.send_info("ledger_reg_err")

    # 11. _get_delivery_ledger returns None on import/init error and _send still works (including RetryAfter numeric + without ledger)
    with patch(
        "monika.infrastructure.database.repositories.delivery_ledger_repo.SqlAlchemyDeliveryLedgerRepository",
        side_effect=RuntimeError("repo err"),
    ):
        assert notifier._get_delivery_ledger() is None

        notifier._outbox.clear()

        class _NumericRetryAfter(RetryAfter):
            @property
            def retry_after(self):
                return 3.0

        notifier.bot.send_message = AsyncMock(side_effect=_NumericRetryAfter(3))
        await notifier.send_info("flood_no_ledger")

        notifier._outbox.clear()
        notifier.bot.send_message = AsyncMock(side_effect=[BadRequest("bad"), BadRequest("bad")])
        await notifier.send_info("poison_no_ledger")

        notifier._outbox.clear()
        notifier.bot.send_message = AsyncMock()
        # send_cycle_summary covering empty dict + all SKIP reasons + non-dict entry
        await notifier.send_cycle_summary({})
        await notifier.send_cycle_summary(
            {
                "per_asset": {
                    "BAD": "not-a-dict",
                    "S1": {"decision": "SKIP", "skipped_by_prescreen": True},
                    "S2": {"decision": "SKIP", "skipped_by_data_quality": True},
                    "S3": {"decision": "SKIP", "skipped_by_weekend_guard": True},
                    "S4": {"decision": "SKIP", "skipped_by_brief_staleness": True},
                    "S5": {"decision": "SKIP", "skipped_no_brief": True},
                    "S6": {"decision": "SKIP"},
                }
            }
        )


@pytest.mark.asyncio
async def test_telegram_notifier_formats_blank_timeout_error(monkeypatch, caplog):
    """Blank TimeoutError in _send() logs 'TimeoutError' cleanly instead of an empty string."""
    import logging

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456789:REAL_TEST_TOKEN_ABCDEF")
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "999999")
    monkeypatch.delenv("DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)

    with patch("monika.infrastructure.notifications.telegram_notifier.Bot"):
        notifier = AgentNotifier()

    notifier.bot = MagicMock()
    notifier.bot.send_message = AsyncMock(side_effect=TimeoutError())
    with (
        patch(
            "monika.infrastructure.database.repositories.delivery_ledger_repo.SqlAlchemyDeliveryLedgerRepository",
            side_effect=RuntimeError("no ledger"),
        ),
        caplog.at_level(logging.ERROR, logger="TradingAgent.Notifier"),
    ):
        await notifier.send_info("timeout test")
    assert any("Failed to send Telegram notification: TimeoutError." in r.message for r in caplog.records)
