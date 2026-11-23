import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.interfaces.telegram.command_router import (
    COMMAND_REGISTRY,
    CommandRouter,
    CommandType,
)


class TestCommandRouter:
    @patch.dict(os.environ, {"TELEGRAM_ADMIN_CHAT_ID": "123", "TELEGRAM_ALLOWED_USERS": "123,456"})
    def test_init_from_env(self):
        router = CommandRouter()
        assert router.admin_chat_id == 123
        assert router.allowed_user_ids == {123, 456}

    @patch.dict(os.environ, {"TELEGRAM_ALLOWED_USERS": "", "TELEGRAM_ADMIN_CHAT_ID": ""}, clear=False)
    def test_is_authorized(self):
        router = CommandRouter(admin_chat_id=123, allowed_user_ids={123, 456})
        assert router.is_authorized(123)
        assert router.is_authorized(456)
        assert not router.is_authorized(789)

        # When only admin_chat_id is given and env has no ALLOWED_USERS,
        # router defaults to admin-only whitelist
        router2 = CommandRouter(admin_chat_id=123)
        assert router2.is_authorized(123)
        assert not router2.is_authorized(456)

    def test_is_admin(self):
        router = CommandRouter(admin_chat_id=123, allowed_user_ids={123, 456})
        assert router.is_admin(123) is True
        assert router.is_admin(456) is False
        assert router.is_admin(None) is False

    @pytest.mark.asyncio
    async def test_wrap_handler_blocks_unauthorized(self):
        router = CommandRouter(admin_chat_id=123)
        spec = COMMAND_REGISTRY.get("status")
        assert spec is not None

        called = False

        async def _status(_upd, _ctx):
            nonlocal called
            called = True

        class _Bot:
            def _is_authorized(self, upd):
                return router.is_authorized(upd.effective_user.id)

            def _is_admin(self, upd):
                return router.is_admin(upd.effective_user.id)

        guarded = COMMAND_REGISTRY.wrap_handler(_Bot(), spec, _status)
        upd = MagicMock()
        upd.effective_user.id = 999
        await guarded(upd, MagicMock())
        assert called is False

    @pytest.mark.asyncio
    async def test_wrap_handler_enforces_admin_only(self):
        router = CommandRouter(admin_chat_id=123, allowed_user_ids={123, 456})
        spec = COMMAND_REGISTRY.get("kill")
        assert spec is not None
        assert spec.command_type == CommandType.ADMIN
        assert spec.admin_only is True
        assert spec.bypass_guards is True

        calls: list[int] = []

        async def _kill(upd, _ctx):
            calls.append(upd.effective_user.id)

        class _Bot:
            def _is_authorized(self, upd):
                return router.is_authorized(upd.effective_user.id)

            def _is_admin(self, upd):
                return router.is_admin(upd.effective_user.id)

        guarded = COMMAND_REGISTRY.wrap_handler(_Bot(), spec, _kill)

        upd_user = MagicMock()
        upd_user.effective_user.id = 456
        upd_user.effective_message = None
        upd_user.message = MagicMock()
        upd_user.message.reply_text = AsyncMock()
        await guarded(upd_user, MagicMock())
        assert calls == []

        upd_admin = MagicMock()
        upd_admin.effective_user.id = 123
        await guarded(upd_admin, MagicMock())
        assert calls == [123]

    def test_build_help_text(self):
        text = CommandRouter.build_help_text()
        assert "Monika" in text
        assert "AI Trading Agent" in text
        assert "/status" in text
        assert "/fedwatch" in text
        assert "/yields" in text
        assert "/fear_greed" in text
        assert "/cot" in text

    def test_keyboards(self):
        kb1 = CommandRouter.build_confirm_keyboard("act123")
        assert kb1.inline_keyboard[0][0].callback_data == "confirm:act123"

        kb2 = CommandRouter.build_close_keyboard(999)
        assert kb2.inline_keyboard[0][0].callback_data == "close:999"

    def test_registry_market_intelligence_commands(self):
        for cmd in ["fedwatch", "yields", "fear_greed", "cot"]:
            spec = COMMAND_REGISTRY.get(cmd)
            assert spec is not None
            assert spec.name == cmd
            assert spec.command_type == CommandType.DIRECT
            assert not spec.admin_only

    def test_registry_playbook_and_skill_commands(self):
        for cmd in ["playbooks", "crystallized"]:
            spec = COMMAND_REGISTRY.get(cmd)
            assert spec is not None
            assert spec.command_type == CommandType.DIRECT
            assert not spec.admin_only

        rb = COMMAND_REGISTRY.get("rollback")
        assert rb is not None
        assert rb.command_type == CommandType.ADMIN
        assert rb.admin_only is True
