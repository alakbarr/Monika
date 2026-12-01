# ==============================================================================
# File: tests/telegram_bot/test_telegram_pairing.py
# ==============================================================================

"""
Unit tests for Paired DM Telegram Gateway Authorization (/pair).
Validates:
1. Stranger exclusion on normal commands while bypassing /pair.
2. In-band OTP generation and console challenge dispatch.
3. Verification of valid OTP and dynamic runtime authorization.
4. Rejection of invalid OTP attempts.
5. Idempotent check for already paired users.
"""

import os
import tempfile
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from telegram import Update, User, Message, Chat
from telegram.ext import ContextTypes

from monika.interfaces.telegram.command_router import CommandRouter, CommandType
from monika.interfaces.telegram.bot import TelegramBot
from monika.application.services.pairing_service import PairingManager, get_pairing_manager, reset_pairing_manager


@pytest.fixture
def temp_pairing_mgr():
    with tempfile.TemporaryDirectory() as tmpdir:
        store_file = os.path.join(tmpdir, "test_paired_users.json")
        mgr = PairingManager(store_path=store_file)
        prev = PairingManager._instance
        PairingManager._instance = mgr
        try:
            yield mgr
        finally:
            PairingManager._instance = prev
            reset_pairing_manager()


def make_mock_update(user_id: int, text: str, username: str = "testuser"):
    update = MagicMock(spec=Update)
    user = MagicMock(spec=User)
    user.id = user_id
    user.first_name = "Test"
    user.username = username
    update.effective_user = user

    chat = MagicMock(spec=Chat)
    chat.id = user_id
    chat.send_action = AsyncMock()

    msg = MagicMock(spec=Message)
    msg.text = text
    msg.chat = chat
    msg.reply_text = AsyncMock()
    update.message = msg
    return update


@pytest.mark.asyncio
async def test_command_router_blocks_stranger_on_normal_command(temp_pairing_mgr):
    from monika.interfaces.telegram.command_router import COMMAND_REGISTRY

    router = CommandRouter(admin_chat_id=111, allowed_user_ids={111})
    assert router.is_authorized(99999) is False
    spec = COMMAND_REGISTRY.get("status")
    assert spec is not None and spec.allow_unauthorized is False

    called = False

    async def _status(_update, _ctx):
        nonlocal called
        called = True

    class _FakeBot:
        def _is_authorized(self, upd):
            return router.is_authorized(upd.effective_user.id)

        def _is_admin(self, upd):
            return router.is_admin(upd.effective_user.id)

    guarded = COMMAND_REGISTRY.wrap_handler(_FakeBot(), spec, _status)
    await guarded(make_mock_update(99999, "/status"), MagicMock())
    assert called is False


def test_command_router_allows_pair_command_for_stranger(temp_pairing_mgr):
    from monika.interfaces.telegram.command_router import COMMAND_REGISTRY

    spec = COMMAND_REGISTRY.get("pair")
    assert spec is not None
    assert spec.command_type == CommandType.DIRECT
    assert spec.allow_unauthorized is True


@pytest.mark.asyncio
async def test_cmd_pair_lifecycle(temp_pairing_mgr):
    bot = TelegramBot(settings={})
    bot.admin_chat_id = 111
    bot.allowed_user_ids = {111}
    bot._router.admin_chat_id = 111
    bot._router.allowed_user_ids = {111}
    stranger_id = 88888
    username = "stranger_joe"

    # Step 1: User sends /pair without arguments
    update1 = make_mock_update(stranger_id, "/pair", username=username)
    ctx1 = MagicMock(spec=ContextTypes.DEFAULT_TYPE)
    ctx1.args = []

    await bot._cmd_pair(update1, ctx1)

    update1.message.reply_text.assert_called_once()
    reply_text1 = update1.message.reply_text.call_args[0][0]
    assert "PAIRING AUTHORIZATION REQUIRED" in reply_text1

    # Check pending request in manager
    key = f"telegram:{stranger_id}"
    req = temp_pairing_mgr._pending_requests.get(key)
    assert req is not None

    # Step 2: Attempt with wrong code
    update2 = make_mock_update(stranger_id, "/pair WRONG-CODE", username=username)
    ctx2 = MagicMock(spec=ContextTypes.DEFAULT_TYPE)
    ctx2.args = ["WRONG-CODE"]

    await bot._cmd_pair(update2, ctx2)
    reply_text2 = update2.message.reply_text.call_args[0][0]
    assert "Invalid pairing code" in reply_text2
    assert not temp_pairing_mgr.is_user_paired("telegram", str(stranger_id))

    # Step 3: Cooldown blocks resetting an active challenge for the same user,
    # while a fresh user pairing challenge succeeds when given the valid OTP
    msg_cd, raw_cd = temp_pairing_mgr.create_pairing_request("telegram", str(stranger_id), username=username)
    assert raw_cd == ""
    assert "already pending" in msg_cd

    fresh_id = 88889
    fresh_user = "stranger_jane"
    _user_msg, raw_code = temp_pairing_mgr.create_pairing_request("telegram", str(fresh_id), username=fresh_user)
    assert raw_code != ""

    update3 = make_mock_update(fresh_id, f"/pair {raw_code}", username=fresh_user)
    ctx3 = MagicMock(spec=ContextTypes.DEFAULT_TYPE)
    ctx3.args = [raw_code]

    await bot._cmd_pair(update3, ctx3)
    reply_text3 = update3.message.reply_text.call_args[0][0]
    assert "PAIRING COMPLETE" in reply_text3
    assert temp_pairing_mgr.is_user_paired("telegram", str(fresh_id))
    assert bot._router.is_authorized(fresh_id)

    # Step 4: Already paired user runs /pair again
    update4 = make_mock_update(fresh_id, "/pair", username=fresh_user)
    ctx4 = MagicMock(spec=ContextTypes.DEFAULT_TYPE)
    ctx4.args = []

    await bot._cmd_pair(update4, ctx4)
    reply_text4 = update4.message.reply_text.call_args[0][0]
    assert "already paired" in reply_text4
