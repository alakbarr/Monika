# ==============================================================================
# File: tests/test_cycle0c_providers_voice_telegram_regressions.py
# ==============================================================================
"""Cycle 0C regression tests for model alias unification, voice routing, and Telegram model menu."""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.infrastructure.providers.base_provider import resolve_catalog_wire_model
from monika.infrastructure.providers.llm_factory import LLMFactory
from monika.infrastructure.providers.nine_router_provider import normalize_9router_model_name
from monika.infrastructure.providers.provider_registry import ProviderRegistry
from monika.infrastructure.providers.typesafe_provider import TypeSafeProvider
from monika.interfaces.telegram.bot import TelegramBot as TelegramCallbackHandlerMixin
from monika.interfaces.telegram.voice_handler import VoiceHandler


def test_decision_model_aliases_unified_across_all_providers() -> None:
    """liquid-d1, mercury-decide, kev-4b, luna-decision must normalize identically across every layer."""
    expected = {
        "kev-4b": "jaredpalmer/kev-4b",
        "liquid-d1": "liquid/lfm-2.5-2.6b:free",
        "mercury-decide": "inception/mercury-2.5",
        "luna-decision": "openai/gpt-6-luna-decisions",
        "gpt-6-luna-decisions": "openai/gpt-6-luna-decisions",
    }
    env = {"OPENROUTER_API_KEY": "sk-or-test", "TYPESAFE_API_KEY": "sk-ts-test"}
    with patch.dict(os.environ, env, clear=False):
        factory = LLMFactory(settings={"model_catalog": {}, "llm": {"task_roles": {}}})
        for alias, canonical in expected.items():
            assert resolve_catalog_wire_model("openrouter", alias) == canonical
            ts = TypeSafeProvider(model=alias, api_key="sk-or-test")
            assert ts.model == canonical
            assert ts._get_openrouter_client().model == canonical

            reg_client = ProviderRegistry.create_client(
                provider_name="typesafe",
                model_name=alias,
                settings={},
                role_config={},
                api_key="sk-or-test",
            )
            assert reg_client is not None
            assert reg_client.model == canonical

            fac_client = factory._create_client_instance(alias, role_config={})
            assert fac_client is not None
            assert fac_client.model == canonical


def test_gemini_2_5_pro_not_silently_downgraded_to_flash() -> None:
    """gemini-2.5-pro must NEVER be silently rewritten to a flash model in OpenRouter or 9Router."""
    or_target = resolve_catalog_wire_model("openrouter", "gemini-2.5-pro")
    assert "flash" not in or_target.lower()
    assert "gemini-2.5-pro" in or_target

    nr_target = normalize_9router_model_name("gc/gemini-2.5-pro")
    assert "flash" not in nr_target.lower()
    assert nr_target == "gc/gemini-2.5-pro"


@pytest.mark.asyncio
async def test_voice_handler_protocol_dispatch_no_cross_protocol_misrouting() -> None:
    """VoiceHandler must NOT send openrouter/gemini models to OpenRouter Whisper or arbitrary models to Gemini."""
    vh = VoiceHandler(
        settings={
            "api_keys": {"openrouter": "sk-or", "gemini": "AIza-gem"},
            "llm": {
                "task_roles": {
                    "voice_transcription": {
                        "primary": "openrouter/google/gemini-3.8-flash",
                        "fallback_1": "gpt-6-luna",
                        "fallback_2": "openai/whisper-large-v3-turbo",
                        "fallback_3": "gemini-3.8-flash",
                    }
                }
            },
        }
    )
    called_urls: list[str] = []

    class _FakeResp:
        def __init__(self, status: int) -> None:
            self.status = status

        async def json(self) -> dict:
            return {}

        async def text(self) -> str:
            return "bad"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    fake_session = MagicMock()

    def _post(url, **kwargs):
        called_urls.append(url)
        return _FakeResp(400)

    fake_session.post = MagicMock(side_effect=_post)
    fake_session_ctx = MagicMock()
    fake_session_ctx.__aenter__ = AsyncMock(return_value=fake_session)
    fake_session_ctx.__aexit__ = AsyncMock(return_value=None)

    with (
        patch("monika.infrastructure.providers.llm_factory.get_client_for_task", return_value=None),
        patch("aiohttp.ClientSession", return_value=fake_session_ctx),
    ):
        await vh._transcribe(b"oggbytes", "audio/ogg")

    or_whisper_calls = [u for u in called_urls if "openrouter.ai/api/v1/audio/transcriptions" in u]
    assert len(or_whisper_calls) == 1
    assert not any("models/gpt-6-luna:generateContent" in u for u in called_urls)
    assert any("models/gemini-3.8-flash:generateContent" in u for u in called_urls)


class _DummyMenuCallbackBot(TelegramCallbackHandlerMixin):
    def __init__(self, *, admin: bool = True) -> None:
        self._admin = admin
        self.settings = {
            "llm": {
                "task_roles": {
                    "chat_telegram": {"primary": "gemini-3.8-flash"},
                    "debate_judge": {"primary": "gemini-4-argon"},
                }
            },
            "model_catalog": {
                "gemini-3.8-flash": {"provider": "gemini"},
                "gemini-4-argon": {"provider": "gemini"},
                "kev-4b": {"provider": "typesafe"},
                "liquid-d1": {"provider": "openrouter"},
            },
        }
        self._chat_agents = {}
        self.execution_service = None

    def _is_authorized(self, update: object) -> bool:
        return True

    def _is_admin(self, update: object) -> bool:
        return self._admin


@pytest.mark.asyncio
async def test_telegram_model_menu_uses_valid_chat_telegram_role_dynamic_models_and_admin_guard() -> None:
    """mdl:menu and mdl:r: must enforce admin guard, use chat_telegram (not jev_telegram_chat), and populate active models."""
    non_admin_bot = _DummyMenuCallbackBot(admin=False)
    q_unauth = MagicMock()
    q_unauth.data = "mdl:menu"
    q_unauth.answer = AsyncMock()
    q_unauth.edit_message_text = AsyncMock()
    upd_unauth = MagicMock(callback_query=q_unauth, effective_user=SimpleNamespace(id=999))
    await non_admin_bot._handle_callback(upd_unauth, MagicMock())
    q_unauth.edit_message_text.assert_not_awaited()

    bot = _DummyMenuCallbackBot(admin=True)
    q_menu = MagicMock()
    q_menu.data = "mdl:menu"
    q_menu.answer = AsyncMock()
    q_menu.edit_message_text = AsyncMock()
    upd_menu = MagicMock(callback_query=q_menu, effective_user=SimpleNamespace(id=123))
    await bot._handle_callback(upd_menu, MagicMock())

    markup = q_menu.edit_message_text.call_args[1]["reply_markup"]
    cb_datas = [btn.callback_data for row in markup.inline_keyboard for btn in row]
    assert "mdl:r:chat_telegram" in cb_datas
    assert "mdl:r:jev_telegram_chat" not in cb_datas

    q_role = MagicMock()
    q_role.data = "mdl:r:chat_telegram"
    q_role.answer = AsyncMock()
    q_role.edit_message_text = AsyncMock()
    upd_role = MagicMock(callback_query=q_role, effective_user=SimpleNamespace(id=123))
    await bot._handle_callback(upd_role, MagicMock())

    role_markup = q_role.edit_message_text.call_args[1]["reply_markup"]
    model_cbs = [
        btn.callback_data
        for row in role_markup.inline_keyboard
        for btn in row
        if btn.callback_data.startswith("mdl:s:")
    ]
    assert any("gemini-3.8-flash" in cb for cb in model_cbs)
    assert any("gemini-4-argon" in cb for cb in model_cbs)
    assert all(len(cb.encode("utf-8")) <= 64 for cb in model_cbs)
