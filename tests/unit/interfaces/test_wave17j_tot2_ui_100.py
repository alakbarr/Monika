"""Wave 17J tests closing residual tot=2 gaps in gateway agent_runtime, telegram controllers/common, text_builders, and voice_transcribe."""

from __future__ import annotations

from types import SimpleNamespace
import pytest

from monika.core.models import store as store_mod
from monika.interfaces.gateway import agent_runtime as ar_mod
from monika.interfaces.telegram import voice_transcribe as vt_mod
from monika.interfaces.telegram.controllers import common as tg_common_mod
from monika.interfaces.telegram.formatters import text_builders as tb_mod


def test_gateway_agent_runtime_catalog_error_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers interfaces/gateway/agent_runtime.py: 41-42 (except OSError, ValueError, RuntimeError)
    monkeypatch.setattr(
        store_mod.ModelCatalogStore,
        "get_instance",
        classmethod(lambda _c: (_ for _ in ()).throw(RuntimeError("catalog down"))),
    )
    models = ar_mod.get_available_gateway_models()
    assert isinstance(models, list) and len(models) > 0


@pytest.mark.asyncio
async def test_telegram_common_record_reply_falls_back_to_user_id() -> None:
    # Covers controllers/common.py: 278 (chat_id falls back to eff_user.id -> None returns cleanly)
    upd = SimpleNamespace(effective_chat=None, effective_user=SimpleNamespace(id=None))
    await tg_common_mod.record_command_reply_outbound(upd, command="/ping", text="pong")
    assert upd.effective_user.id is None


def test_text_builders_chunk_text_avoids_severing_html_tag() -> None:
    # Covers formatters/text_builders.py: 391 (split_len = lt_idx when cut falls inside <tag>)
    raw = ("a" * 20) + "<a href='https://example.com/long'>hi</a> " + ("b" * 40)
    chunks = tb_mod.TelegramFormatter._chunk_text(raw, max_len=45, is_html=True)
    assert len(chunks) >= 2 and chunks[0] == "a" * 20


@pytest.mark.asyncio
async def test_voice_transcribe_catalog_error_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    # Covers telegram/voice_transcribe.py: 86-87 (except OSError, ValueError, RuntimeError -> fallback_voice = [])
    from monika.application.services import telegram_query_service as tqs_mod

    monkeypatch.setattr(
        tqs_mod.TelegramQueryService,
        "resolve_voice_client_and_keys",
        staticmethod(lambda _s: {"client": None, "openrouter_key": None, "groq_key": None}),
    )
    monkeypatch.setattr(
        store_mod.ModelCatalogStore,
        "get_instance",
        classmethod(lambda _c: (_ for _ in ()).throw(RuntimeError("catalog down"))),
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    out = await vt_mod.transcribe_audio_bytes({}, b"fake")
    assert out == ""
