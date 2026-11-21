# ==============================================================================
# File: tests/telegram_bot/test_plugins_telegram.py
# Description: Unit tests for Telegram Bot plugin commands and keyboard builders
# ==============================================================================

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from monika.interfaces.telegram.bot import TelegramBot
from monika.interfaces.telegram.command_router import CommandRouter, CommandType


@pytest.mark.asyncio
async def test_command_router_plugin_commands():
    from monika.interfaces.telegram.command_router import COMMAND_REGISTRY

    router = CommandRouter(admin_chat_id=123, allowed_user_ids={123, 456})

    plugins_spec = COMMAND_REGISTRY.get("plugins")
    catalog_spec = COMMAND_REGISTRY.get("plugin_catalog")
    install_spec = COMMAND_REGISTRY.get("plugin_install")
    assert plugins_spec is not None and not plugins_spec.admin_only
    assert catalog_spec is not None and not catalog_spec.admin_only
    assert install_spec is not None and install_spec.admin_only

    class _FakeBot:
        def _is_authorized(self, upd):
            return router.is_authorized(upd.effective_user.id)

        def _is_admin(self, upd):
            return router.is_admin(upd.effective_user.id)

    calls: list[int] = []

    async def _raw_install(upd, _ctx):
        calls.append(upd.effective_user.id)

    guarded_install = COMMAND_REGISTRY.wrap_handler(_FakeBot(), install_spec, _raw_install)

    # Non-admin user (456) is rejected from /plugin_install
    update_install = MagicMock()
    update_install.effective_user.id = 456
    update_install.effective_message = None
    update_install.message = MagicMock()
    update_install.message.reply_text = AsyncMock()
    await guarded_install(update_install, MagicMock())
    assert calls == []

    # Admin user (123) is allowed to run /plugin_install
    update_install.effective_user.id = 123
    await guarded_install(update_install, MagicMock())
    assert calls == [123]


def test_telegram_bot_plugin_builders():
    bot = TelegramBot(settings={})
    sample_plugins = [
        {
            "id": "macro_to_asset",
            "name": "Macro To Asset",
            "category": "analysis_pipeline",
            "version": "1.0.0",
            "enabled": True,
            "status": "ACTIVE",
            "description": "Fundamental analysis",
        },
        {
            "id": "technical_scalping",
            "name": "Technical Scalping",
            "category": "analysis_pipeline",
            "version": "1.0.0",
            "enabled": False,
            "status": "DISABLED",
            "description": "Scalping analysis",
        },
    ]

    text = bot._build_plugins_text(sample_plugins)
    assert "MONIKA PLUG-IN HARNESS" in text
    assert "Macro To Asset" in text
    assert "Technical Scalping" in text
    assert "[AKTIF]" in text
    assert "[NONAKTIF]" in text

    markup = bot._build_plugins_keyboard(sample_plugins)
    assert markup is not None
    buttons = [btn for row in markup.inline_keyboard for btn in row]
    btn_texts = [btn.text for btn in buttons]
    callbacks = [btn.callback_data for btn in buttons]

    assert any("[AKTIF]" in t and "Macro To Asset" in t for t in btn_texts)
    assert any("[NONAKTIF]" in t and "Technical" in t for t in btn_texts)
    assert any("plg:t:macro_to_asset" in c for c in callbacks)
    assert any("plg:cat" in c for c in callbacks)
    assert any("plg:ref" in c for c in callbacks)
