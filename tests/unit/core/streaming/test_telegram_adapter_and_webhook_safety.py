# ==============================================================================
# File: tests/gateway/test_telegram_adapter_and_webhook_safety.py
# ==============================================================================

import asyncio
from unittest.mock import AsyncMock

import pytest

from monika.core.streaming.bot_loop_guard import BotLoopGuard
from monika.core.streaming.message_debouncer import MessageDebouncer
from monika.interfaces.gateway.webhook_ingress import normalize_tradingview_payload
from monika.interfaces.telegram.command_router import DIRECT_COMMANDS, CommandType


def test_tradingview_normalization_close_and_fail_closed():
    """Verify TradingView Pine Script alert normalization for exit signals and unknown actions."""
    # 1. Close alert mapping
    close_payload = {"ticker": "EURUSD", "action": "close", "volume": "0.05"}
    norm_close = normalize_tradingview_payload(close_payload)
    assert norm_close["symbol"] == "EURUSD"
    assert norm_close["direction"] == "CLOSE"
    assert norm_close["event_type"] == "close_signal"
    assert norm_close["volume"] == 0.05

    # 2. Exit alert mapping
    exit_payload = {"ticker": "OANDA:XAUUSD", "action": "exit_long"}
    norm_exit = normalize_tradingview_payload(exit_payload)
    assert norm_exit["symbol"] == "XAUUSD"
    assert norm_exit["direction"] == "CLOSE"
    assert norm_exit["event_type"] == "close_signal"

    # 3. Buy alert mapping
    buy_payload = {"ticker": "BTCUSD", "action": "buy", "volume": 0.1}
    norm_buy = normalize_tradingview_payload(buy_payload)
    assert norm_buy["direction"] == "BUY"
    assert norm_buy["event_type"] == "trade_signal"

    # 4. Unknown alert must fail closed (raise ValueError)
    invalid_payload = {"ticker": "EURUSD", "action": "unknown_garbage_signal"}
    with pytest.raises(ValueError, match="Unknown alert action"):
        normalize_tradingview_payload(invalid_payload)


@pytest.mark.asyncio
async def test_telegram_loop_guard_not_inverted():
    """Verify normal messages are not falsely blocked by BotLoopGuard."""
    guard = BotLoopGuard()
    ok, reason = guard.check_and_record("telegram", "12345", "user_1", "Hello Monika")
    assert ok is True
    assert reason is None


@pytest.mark.asyncio
async def test_telegram_debounce_resolves_all_futures():
    """Verify burst messages debouncing resolves all pending futures without deadlock."""
    debouncer = MessageDebouncer(window_s=0.05)

    async def echo_handler(text: str) -> str:
        return f"Echoed: {text}"

    tasks = [
        asyncio.create_task(debouncer.submit("tg:100:u1", "msg 1", echo_handler)),
        asyncio.create_task(debouncer.submit("tg:100:u1", "msg 2", echo_handler)),
        asyncio.create_task(debouncer.submit("tg:100:u1", "msg 3", echo_handler)),
    ]

    results = await asyncio.gather(*tasks)
    assert len(results) == 3
    for res in results:
        assert res == "Echoed: msg 1\nmsg 2\nmsg 3"

    await debouncer.shutdown()


@pytest.mark.asyncio
async def test_agent_notifier_send_routes_chat_id():
    """Verify AgentNotifier delivers notification with idempotency ledger tracking."""
    from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

    notifier = AgentNotifier()
    notifier.token = "tok_test"
    notifier.admin_id = "987654"
    fake_bot = AsyncMock()
    notifier.bot = fake_bot

    fake_ledger = AsyncMock()
    fake_ledger.register_intent = AsyncMock(return_value=(True, None))
    fake_ledger.mark_delivered = AsyncMock()
    notifier._get_delivery_ledger = lambda: fake_ledger

    await notifier._send("Trade alert test")
    assert fake_bot.send_message.await_count == 1
    sent_kwargs = fake_bot.send_message.await_args.kwargs
    assert sent_kwargs["chat_id"] == "987654"
    assert "Trade alert test" in sent_kwargs["text"]
    assert fake_ledger.register_intent.await_count == 1
    assert fake_ledger.mark_delivered.await_count == 1


def test_command_registry_admin_permissions():
    """Verify critical commands require admin role in DIRECT_COMMANDS."""
    assert DIRECT_COMMANDS["cron"]["admin_only"] is True
    assert DIRECT_COMMANDS["cron"]["type"] == CommandType.ADMIN
    assert DIRECT_COMMANDS["model"]["admin_only"] is True
    assert DIRECT_COMMANDS["model"]["type"] == CommandType.ADMIN
