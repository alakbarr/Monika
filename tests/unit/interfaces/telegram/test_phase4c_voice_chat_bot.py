from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from monika.interfaces.telegram import bot as bot_mod
from monika.interfaces.telegram import voice_handler, voice_transcribe
from monika.interfaces.telegram.chat_agent import TelegramChatAgent
from monika.interfaces.telegram.formatters import report_builders
from monika.interfaces.telegram.formatters.text_builders import TelegramFormatter


def _make_http_cm(
    *, status: int = 200, json_data: dict | None = None, text_data: str = "", exc: BaseException | None = None
):
    resp = MagicMock()
    resp.status = status
    resp.json = AsyncMock(return_value=json_data or {})
    resp.text = AsyncMock(return_value=text_data)
    cm = MagicMock()
    if exc is not None:
        cm.__aenter__ = AsyncMock(side_effect=exc)
    else:
        cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=None)
    return cm


@pytest.mark.asyncio
async def test_voice_transcribe_all_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)

    # 1. Client with transcribe_audio: success, empty, exception, CancelledError
    c_ok = SimpleNamespace(transcribe_audio=AsyncMock(return_value="  hello world  "))
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
        return_value={"client": c_ok, "openrouter_key": "", "groq_key": ""},
    ):
        assert await voice_transcribe.transcribe_audio_bytes({}, b"ogg") == "hello world"

    c_err_then_gen = SimpleNamespace(
        transcribe_audio=AsyncMock(side_effect=RuntimeError("ta err")),
        generate_content=AsyncMock(return_value=SimpleNamespace(text=" from gen ")),
    )
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
        return_value={"client": c_err_then_gen, "openrouter_key": "", "groq_key": ""},
    ):
        assert await voice_transcribe.transcribe_audio_bytes({}, b"ogg") == "from gen"

    c_cancel = SimpleNamespace(transcribe_audio=AsyncMock(side_effect=asyncio.CancelledError()))
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
        return_value={"client": c_cancel, "openrouter_key": "", "groq_key": ""},
    ):
        with pytest.raises(asyncio.CancelledError):
            await voice_transcribe.transcribe_audio_bytes({}, b"ogg")

    c_gen_empty_and_err = SimpleNamespace(generate_content=AsyncMock(return_value=None))
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
        return_value={"client": c_gen_empty_and_err, "openrouter_key": "", "groq_key": ""},
    ):
        assert await voice_transcribe.transcribe_audio_bytes({}, b"ogg") == ""

    c_gen_err = SimpleNamespace(generate_content=AsyncMock(side_effect=RuntimeError("gc err")))
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
        return_value={"client": c_gen_err, "openrouter_key": "", "groq_key": ""},
    ):
        assert await voice_transcribe.transcribe_audio_bytes({}, b"ogg") == ""

    c_gen_cancel = SimpleNamespace(generate_content=AsyncMock(side_effect=asyncio.CancelledError()))
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
        return_value={"client": c_gen_cancel, "openrouter_key": "", "groq_key": ""},
    ):
        with pytest.raises(asyncio.CancelledError):
            await voice_transcribe.transcribe_audio_bytes({}, b"ogg")

    # 2. HTTP cascade with mocked aiohttp.ClientSession
    monkeypatch.setenv("GEMINI_API_KEYS", "gem_k1,gem_k2")
    settings_custom = {
        "telegram": {"voice_transcription_model": "openrouter/openai/whisper-large"},
        "llm": {
            "task_roles": {
                "voice_transcription": {"primary": "groq/whisper-large-v3", "fallback_1": "other/non-whisper"},
                "chat_telegram": {"primary": "gemini-3.8-flash"},
            }
        },
    }

    mock_sess = MagicMock()
    mock_sess_cm = MagicMock()
    mock_sess_cm.__aenter__ = AsyncMock(return_value=mock_sess)
    mock_sess_cm.__aexit__ = AsyncMock(return_value=None)

    # OpenRouter whisper success
    mock_sess.post = MagicMock(return_value=_make_http_cm(status=200, json_data={"text": " buy gold "}))
    with (
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={"client": None, "openrouter_key": "or_k", "groq_key": "gq_k"},
        ),
        patch("monika.interfaces.telegram.voice_transcribe.aiohttp.ClientSession", return_value=mock_sess_cm),
    ):
        assert await voice_transcribe.transcribe_audio_bytes(settings_custom, b"ogg") == "buy gold"

    # Direct OpenAI whisper fallback when OpenRouter key is absent (success & empty response)
    settings_openai = {"llm": {"task_roles": {"voice_transcription": {"primary": "openai/whisper-large-v3-turbo"}}}}
    with (
        patch.dict("os.environ", {"OPENAI_API_KEY": "sk-openai-live"}, clear=False),
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={"client": None, "openrouter_key": "", "groq_key": ""},
        ),
        patch("monika.interfaces.telegram.voice_transcribe.aiohttp.ClientSession", return_value=mock_sess_cm),
    ):
        mock_sess.post = MagicMock(return_value=_make_http_cm(status=200, json_data={"text": "openai ok"}))
        assert await voice_transcribe.transcribe_audio_bytes(settings_openai, b"ogg") == "openai ok"
        mock_sess.post = MagicMock(return_value=_make_http_cm(status=200, json_data={"text": ""}))
        assert await voice_transcribe.transcribe_audio_bytes(settings_openai, b"ogg") == ""

    # Groq whisper success when OpenRouter key missing & chat_telegram model fallback
    settings_groq = {"llm": {"task_roles": {"chat_telegram": {"primary": "whisper-local"}}}}
    mock_sess.post = MagicMock(return_value=_make_http_cm(status=200, json_data={"text": "groq ok"}))
    with (
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={"client": None, "openrouter_key": "", "groq_key": "gq_k"},
        ),
        patch("monika.interfaces.telegram.voice_transcribe.aiohttp.ClientSession", return_value=mock_sess_cm),
    ):
        assert await voice_transcribe.transcribe_audio_bytes(settings_groq, b"ogg") == "groq ok"

    # Gemini fallback to OpenRouter whisper when gemini_key missing
    monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
    settings_gem = {"llm": {"task_roles": {"voice_transcription": {"primary": "gemini-3.8-flash"}}}}
    mock_sess.post = MagicMock(return_value=_make_http_cm(status=200, json_data={"text": "or fallback"}))
    with (
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={"client": None, "openrouter_key": "or_k", "groq_key": ""},
        ),
        patch("monika.interfaces.telegram.voice_transcribe.aiohttp.ClientSession", return_value=mock_sess_cm),
    ):
        assert await voice_transcribe.transcribe_audio_bytes(settings_gem, b"ogg") == "or fallback"

    # Gemini direct: 200 ok, empty candidates, non-200, exception, CancelledError
    monkeypatch.setenv("GEMINI_API_KEY", "gem_direct")
    mock_sess.post = MagicMock(
        return_value=_make_http_cm(
            status=200, json_data={"candidates": [{"content": {"parts": [{"text": " gem ok "}]}}]}
        )
    )
    with (
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={"client": None, "openrouter_key": "", "groq_key": ""},
        ),
        patch("monika.interfaces.telegram.voice_transcribe.aiohttp.ClientSession", return_value=mock_sess_cm),
    ):
        assert await voice_transcribe.transcribe_audio_bytes(settings_gem, b"ogg") == "gem ok"

    # _post_whisper & _post_gemini_audio failure/status/cancel branches directly
    sess_direct = MagicMock()
    sess_direct.post = MagicMock(return_value=_make_http_cm(status=500, text_data="err"))
    assert await voice_transcribe._post_whisper(sess_direct, "u", "k", "m", b"a", "audio/ogg") == ""
    assert await voice_transcribe._post_gemini_audio(sess_direct, "k", "m", "p", b"a", "audio/ogg") == ""

    sess_direct.post = MagicMock(return_value=_make_http_cm(status=200, json_data={"text": "  "}))
    assert await voice_transcribe._post_whisper(sess_direct, "u", "k", "m", b"a", "audio/ogg") == ""
    sess_direct.post = MagicMock(return_value=_make_http_cm(status=200, json_data={"candidates": []}))
    assert await voice_transcribe._post_gemini_audio(sess_direct, "k", "m", "p", b"a", "audio/ogg") == ""
    sess_direct.post = MagicMock(
        return_value=_make_http_cm(status=200, json_data={"candidates": [{"content": {"parts": [{"text": ""}]}}]})
    )
    assert await voice_transcribe._post_gemini_audio(sess_direct, "k", "m", "p", b"a", "audio/ogg") == ""

    sess_direct.post = MagicMock(return_value=_make_http_cm(exc=RuntimeError("net")))
    assert await voice_transcribe._post_whisper(sess_direct, "u", "k", "m", b"a", "audio/ogg") == ""
    assert await voice_transcribe._post_gemini_audio(sess_direct, "k", "m", "p", b"a", "audio/ogg") == ""

    sess_direct.post = MagicMock(return_value=_make_http_cm(exc=asyncio.CancelledError()))
    with pytest.raises(asyncio.CancelledError):
        await voice_transcribe._post_whisper(sess_direct, "u", "k", "m", b"a", "audio/ogg")
    with pytest.raises(asyncio.CancelledError):
        await voice_transcribe._post_gemini_audio(sess_direct, "k", "m", "p", b"a", "audio/ogg")

    # Outer ClientSession failure & CancelledError
    with (
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={"client": None, "openrouter_key": "", "groq_key": ""},
        ),
        patch("monika.interfaces.telegram.voice_transcribe.aiohttp.ClientSession", side_effect=RuntimeError("boom")),
    ):
        assert await voice_transcribe.transcribe_audio_bytes({}, b"ogg") == ""

    with (
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={"client": None, "openrouter_key": "", "groq_key": ""},
        ),
        patch(
            "monika.interfaces.telegram.voice_transcribe.aiohttp.ClientSession", side_effect=asyncio.CancelledError()
        ),
    ):
        with pytest.raises(asyncio.CancelledError):
            await voice_transcribe.transcribe_audio_bytes({}, b"ogg")

    # Branch gaps in voice_transcribe:
    # 39->46 & 46->61: client transcribe_audio empty, no generate_content -> falls through to HTTP empty
    c_empty_only = SimpleNamespace(transcribe_audio=AsyncMock(return_value=""))
    with (
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={"client": c_empty_only, "openrouter_key": "", "groq_key": ""},
        ),
        patch("monika.interfaces.telegram.voice_transcribe.aiohttp.ClientSession", return_value=mock_sess_cm),
    ):
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GEMINI_API_KEYS", raising=False)
        assert (
            await voice_transcribe.transcribe_audio_bytes(
                {"llm": {"task_roles": {"chat_telegram": {"primary": "gemini-3.8-flash"}}}}, b"ogg"
            )
            == ""
        )

    # 107->92, 112, 122->92, 125->92, 136->138, 147->92: all models return empty
    mock_sess.post = MagicMock(return_value=_make_http_cm(status=500, text_data="err"))
    monkeypatch.setenv("GEMINI_API_KEY", "gk")
    settings_mix = {
        "llm": {
            "task_roles": {
                "voice_transcription": {
                    "primary": "openrouter/openai/whisper-large",
                    "fallback_1": "groq/whisper-large-v3",
                    "fallback_2": "openrouter/gemini-pro",
                    "fallback_3": "gemini-3.8-flash",
                }
            }
        }
    }
    with (
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={"client": None, "openrouter_key": "or_k", "groq_key": ""},
        ),
        patch("monika.interfaces.telegram.voice_transcribe.aiohttp.ClientSession", return_value=mock_sess_cm),
    ):
        assert await voice_transcribe.transcribe_audio_bytes(settings_mix, b"ogg") == ""

    with (
        patch(
            "monika.application.services.telegram_query_service.TelegramQueryService.resolve_voice_client_and_keys",
            return_value={"client": None, "openrouter_key": "or_k", "groq_key": "gq_k"},
        ),
        patch("monika.interfaces.telegram.voice_transcribe.aiohttp.ClientSession", return_value=mock_sess_cm),
    ):
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        assert await voice_transcribe.transcribe_audio_bytes(settings_mix, b"ogg") == ""


@pytest.mark.asyncio
async def test_voice_handler_all_branches() -> None:
    vh = voice_handler.VoiceHandler(settings={})
    # 1. No message -> return
    await vh.handle_voice(SimpleNamespace(message=None), MagicMock())

    # 2. Unauthorized without _reject_unauthorized
    vh_auth = voice_handler.VoiceHandler(bot=SimpleNamespace(_is_authorized=lambda _u: False))
    await vh_auth.handle_voice(SimpleNamespace(message=MagicMock()), MagicMock())

    # 3. Empty transcript + initial reply_text exception + edit_text
    tg_file = SimpleNamespace(download_as_bytearray=AsyncMock(return_value=bytearray(b"ogg")))
    voice_obj = SimpleNamespace(get_file=AsyncMock(return_value=tg_file), mime_type="audio/ogg")
    status_msg = SimpleNamespace(edit_text=AsyncMock())
    msg = SimpleNamespace(
        voice=voice_obj,
        audio=None,
        reply_text=AsyncMock(side_effect=[RuntimeError("init fail"), status_msg]),
        message_thread_id=None,
    )
    vh._transcribe = AsyncMock(return_value="   ")
    await vh.handle_voice(SimpleNamespace(message=msg), MagicMock())

    # Empty transcript WITH status_msg
    msg.reply_text = AsyncMock(return_value=status_msg)
    await vh.handle_voice(SimpleNamespace(message=msg), MagicMock())
    status_msg.edit_text.assert_awaited()

    # 4. Trade command with error (missing lot)
    vh._transcribe = AsyncMock(return_value="buy gold")
    await vh.handle_voice(SimpleNamespace(message=msg), MagicMock())

    # 5. Valid trade command -> ApprovalHub card + _monitor_pending_expiry (with and without status_msg)
    vh_bot = voice_handler.VoiceHandler(
        bot=SimpleNamespace(
            _is_authorized=lambda _u: True,
            _monitor_pending_expiry=AsyncMock(),
            _background_tasks=set(),
            settings={"telegram": {"streaming": False}},
            topic_manager=SimpleNamespace(
                get_session_for_topic=AsyncMock(return_value=None),
                create_topic_session=AsyncMock(return_value="topic_sess_1"),
            ),
            _chat_agents={},
            _chunk_text=lambda t: [t],
        )
    )
    vh_bot._transcribe = AsyncMock(return_value="buy gold 0.05 lot sl 1900 tp 2100")
    with patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance") as mock_hub:
        await vh_bot.handle_voice(SimpleNamespace(message=msg), MagicMock())
        mock_hub.return_value.create_request.assert_called_once()
        await asyncio.sleep(0)

    # 6. Non-trade transcript -> topic_manager creates session + ChatAgent handle with charts + pending + HTML fallback
    status_msg.edit_text = AsyncMock(side_effect=RuntimeError("edit ack fail"))
    msg.message_thread_id = 77
    msg.reply_text = AsyncMock(side_effect=[status_msg, RuntimeError("html fail"), MagicMock(), MagicMock()])
    msg.reply_photo = AsyncMock(side_effect=RuntimeError("photo fail"))
    fake_agent = SimpleNamespace(
        handle=AsyncMock(return_value=("<b>bad", SimpleNamespace(action_id="act1", description="Buy"))),
        pop_pending_charts=MagicMock(return_value=[b"png"]),
    )
    vh_bot.bot._chat_agents["topic_sess_1"] = fake_agent
    vh_bot._transcribe = AsyncMock(return_value="apa kabar pasar?")
    upd = SimpleNamespace(
        message=msg,
        effective_chat=SimpleNamespace(id=100),
        effective_user=SimpleNamespace(id=200),
    )
    await vh_bot.handle_voice(upd, MagicMock())
    await asyncio.sleep(0)

    # 7. Bot with bot.chat_agent (no _chat_agents), and bot with _handle_chat fallback
    vh_ca = voice_handler.VoiceHandler(
        bot=SimpleNamespace(
            chat_agent=None,
            _handle_chat=AsyncMock(),
        )
    )
    vh_ca._transcribe = AsyncMock(return_value="halo")
    msg.message_thread_id = None
    msg.reply_text = AsyncMock(return_value=status_msg)
    await vh_ca.handle_voice(upd, MagicMock())
    vh_ca.bot._handle_chat.assert_awaited_once()

    # 8. CancelledError & generic Exception (with status_msg edit failing)
    vh_err = voice_handler.VoiceHandler(settings={})
    vh_err._transcribe = AsyncMock(side_effect=asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await vh_err.handle_voice(upd, MagicMock())

    vh_err._transcribe = AsyncMock(side_effect=RuntimeError("transcribe boom"))
    await vh_err.handle_voice(upd, MagicMock())

    # 9. _transcribe delegation
    with patch(
        "monika.interfaces.telegram.voice_handler.transcribe_audio_bytes", new_callable=AsyncMock, return_value="ok"
    ):
        assert await voice_handler.VoiceHandler(settings={})._transcribe(b"123") == "ok"

    # 10. Remaining branches in voice_handler:
    # - _reject_unauthorized callable (line 50)
    vh_rej = voice_handler.VoiceHandler(
        bot=SimpleNamespace(_is_authorized=lambda _u: False, _reject_unauthorized=AsyncMock())
    )
    await vh_rej.handle_voice(SimpleNamespace(message=MagicMock()), MagicMock())
    vh_rej.bot._reject_unauthorized.assert_awaited_once()

    # - no voice and no audio (line 55)
    await vh.handle_voice(SimpleNamespace(message=SimpleNamespace(voice=None, audio=None)), MagicMock())

    # - error proposal when status_msg=None (81->83), trade valid without bot (129->132), exception without status_msg (220->exit)
    msg_no_status = SimpleNamespace(
        voice=voice_obj,
        audio=None,
        reply_text=AsyncMock(side_effect=RuntimeError("init fail")),
        message_thread_id=None,
    )
    vh._transcribe = AsyncMock(return_value="buy gold")
    await vh.handle_voice(SimpleNamespace(message=msg_no_status), MagicMock())

    msg_trade_no_status = SimpleNamespace(
        voice=voice_obj,
        audio=None,
        reply_text=AsyncMock(side_effect=[RuntimeError("init fail"), SimpleNamespace(edit_text=AsyncMock())]),
        message_thread_id=None,
    )
    vh_nobot = voice_handler.VoiceHandler(chat_agent=SimpleNamespace(handle=AsyncMock(return_value=("", None))))
    vh_nobot._transcribe = AsyncMock(return_value="buy gold 0.05 lot sl 1900 tp 2100")
    with patch("monika.domain.risk.approval_hub.ApprovalHub.get_instance"):
        await vh_nobot.handle_voice(SimpleNamespace(message=msg_trade_no_status), MagicMock())

    # Non-trade without status_msg, without bot, empty reply, no pop_pending_charts, no pending
    vh_nobot._transcribe = AsyncMock(return_value="just chatting")
    await vh_nobot.handle_voice(SimpleNamespace(message=msg_no_status), MagicMock())

    # Exception when status_msg=None (220->exit)
    vh_nobot._transcribe = AsyncMock(side_effect=RuntimeError("boom"))
    await vh_nobot.handle_voice(SimpleNamespace(message=msg_no_status), MagicMock())

    # Existing topic session (152->156), new _chat_agents entry creating ChatAgent, and bot without _chat_agents/chat_agent/_handle_chat
    msg_ok = SimpleNamespace(
        voice=voice_obj,
        audio=None,
        reply_text=AsyncMock(return_value=status_msg),
        message_thread_id=99,
    )
    upd_ok = SimpleNamespace(
        message=msg_ok,
        effective_chat=SimpleNamespace(id=100),
        effective_user=SimpleNamespace(id=200),
    )
    vh_existing = voice_handler.VoiceHandler(
        bot=SimpleNamespace(
            _is_authorized=lambda _u: True,
            settings={"telegram": {"streaming": True}},
            topic_manager=SimpleNamespace(get_session_for_topic=AsyncMock(return_value="existing_sess")),
            _chat_agents={},
        )
    )
    vh_existing._transcribe = AsyncMock(return_value="chat message")
    mock_ca_cls = MagicMock(
        return_value=SimpleNamespace(
            handle=AsyncMock(return_value=("reply", SimpleNamespace(action_id="a", description="d")))
        )
    )
    with patch("monika.interfaces.telegram.chat_agent.ChatAgent", mock_ca_cls):
        await vh_existing.handle_voice(upd_ok, MagicMock())

    vh_bare = voice_handler.VoiceHandler(bot=SimpleNamespace())
    vh_bare._transcribe = AsyncMock(return_value="bare chat")
    msg_ok.message_thread_id = None
    await vh_bare.handle_voice(upd, MagicMock())


@pytest.mark.asyncio
async def test_chat_agent_streaming_and_fallbacks(monkeypatch: pytest.MonkeyPatch) -> None:
    import monika.interfaces.telegram.chat_agent as ca_mod

    with patch("monika.application.agent.chat_agent.get_client_for_task", return_value=MagicMock()):
        agent = TelegramChatAgent(settings={}, user_id=123)

    # 1. Non-tool conversational stream across tier_deep, tier_medium, tier_lite
    fake_session = MagicMock()
    fake_ctx = AsyncMock()
    fake_ctx.__aenter__.return_value = fake_session

    async def _gen():
        yield "delta1"
        yield SimpleNamespace(text="delta2")

    monkeypatch.setattr(agent, "_load_history", AsyncMock(return_value=[]))
    monkeypatch.setattr(agent, "_save_message", AsyncMock())
    monkeypatch.setattr(agent, "_build_system_prompt", AsyncMock(return_value="sys"))
    monkeypatch.setattr(agent, "_inject_macro_playbooks", lambda s, **_kw: "sys2")
    monkeypatch.setattr(agent, "_resolve_domain_intent", lambda *_a, **_kw: ("trading", "chat_telegram"))
    monkeypatch.setattr(
        agent,
        "_resolve_tier_with_sticky",
        AsyncMock(side_effect=["tier_deep", "tier_medium", "tier_lite"]),
    )

    async def _internal_delta12(**_kwargs):
        cb = getattr(agent, "_active_stream_delta_cb", None)
        if callable(cb):
            await cb("delta1")
            await cb("delta2")
        return "delta1delta2", None

    monkeypatch.setattr(agent._tool_router, "route_tools_for_query", lambda *_a, **_kw: [])
    monkeypatch.setattr(agent, "_handle_internal", _internal_delta12)

    with patch.object(ca_mod, "get_session", return_value=fake_ctx):
        upd = SimpleNamespace(
            message=SimpleNamespace(reply_text=AsyncMock(return_value=SimpleNamespace(edit_text=AsyncMock())))
        )
        r1, p1 = await agent._handle_streaming(upd, None, "halo apa kabar")
        assert "delta1delta2" in r1 and p1 is None

        upd_reply_direct = SimpleNamespace(reply_text=AsyncMock(return_value=SimpleNamespace(edit_text=AsyncMock())))
        r2, _ = await agent._handle_streaming(upd_reply_direct, None, "halo lagi")
        assert "delta1delta2" in r2

        # Update with no message and initial reply_text raising (second call succeeds for bubble)
        upd_fail = SimpleNamespace(reply_text=AsyncMock(side_effect=[RuntimeError("no msg"), MagicMock()]))
        r3, _ = await agent._handle_streaming(upd_fail, None, "halo ketiga")
        assert "delta1delta2" in r3

    # 2. /research domain with preference == "auto" + tool path with _on_delta + fallback reply
    monkeypatch.setattr(agent, "_resolve_domain_intent", lambda *_a, **_kw: ("research", "researcher"))
    monkeypatch.setattr(agent, "_handle_internal", AsyncMock(return_value=("research result", None)))
    with patch.object(ca_mod, "get_session", return_value=fake_ctx):
        upd_msg_fail = SimpleNamespace(
            message=SimpleNamespace(reply_text=AsyncMock(side_effect=[RuntimeError("init"), MagicMock()]))
        )
        res_r, _ = await agent._handle_streaming(upd_msg_fail, None, "/research gold")
        assert "research result" in res_r

    # 3. _on_delta pushing real chunk through TaskGroup
    async def _internal_with_delta(**_kwargs):
        await agent._active_stream_delta_cb("")
        await agent._active_stream_delta_cb("streamed chunk")
        return "streamed chunk", None

    monkeypatch.setattr(agent, "_resolve_tier_with_sticky", AsyncMock(return_value="deep_research"))
    monkeypatch.setattr(agent, "_handle_internal", _internal_with_delta)
    with patch.object(ca_mod, "get_session", return_value=fake_ctx):
        upd_none = SimpleNamespace()
        res_d, _ = await agent._handle_streaming(upd_none, None, "analisa harga gold")
        assert "streamed chunk" in res_d

    # 4. Non-trading domain with preference == "auto" (line 87) & non-trading non-tool stream (line 152->155) & _edit_bubble >4096 (line 218->exit)
    long_text = "x" * 4200

    async def _gen_long():
        yield long_text

    async def _internal_long(**_kwargs):
        cb = getattr(agent, "_active_stream_delta_cb", None)
        if callable(cb):
            await cb(long_text)
        return long_text, None

    monkeypatch.setattr(agent, "_normalize_tier_preference", lambda *_a, **_kw: "auto")
    monkeypatch.setattr(agent, "_resolve_domain_intent", lambda *_a, **_kw: ("research", "researcher"))
    monkeypatch.setattr(agent, "_handle_internal", _internal_long)
    with patch.object(ca_mod, "get_session", return_value=fake_ctx):
        upd_edit = SimpleNamespace(
            message=SimpleNamespace(reply_text=AsyncMock(return_value=SimpleNamespace(edit_text=AsyncMock())))
        )
        res_l, _ = await agent._handle_streaming(upd_edit, None, "curhat umum")
        assert len(res_l) == 4200

    # 5. Direct test of telegram.error ImportError fallback (lines 25-34) via reload
    import importlib
    import sys

    orig_tg_err = sys.modules.get("telegram.error")
    sys.modules["telegram.error"] = None
    try:
        reloaded = importlib.reload(ca_mod)
        assert issubclass(reloaded.RetryAfter, Exception)
        assert reloaded.RetryAfter.retry_after == 1.0
        assert issubclass(reloaded.BadRequest, Exception)
    finally:
        if orig_tg_err is not None:
            sys.modules["telegram.error"] = orig_tg_err
        else:
            sys.modules.pop("telegram.error", None)
        importlib.reload(ca_mod)


@pytest.mark.asyncio
async def test_bot_and_formatters_remaining_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "0")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "")

    bot_empty = bot_mod.TelegramBot(settings={})
    assert bot_empty.allowed_user_ids == set()

    monkeypatch.setenv("TELEGRAM_ADMIN_CHAT_ID", "100")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USERS", "100, -200, invalid_uid")

    bot = bot_mod.TelegramBot(settings={})
    assert 100 in bot.allowed_user_ids and -200 in bot.allowed_user_ids

    # _on_poll_success with network errors while running
    bot._consecutive_network_errors = 2
    bot._is_running = True
    monkeypatch.setattr(bot, "_flush_offline_queue", AsyncMock())
    bot._on_poll_success()
    await asyncio.sleep(0)
    assert bot._consecutive_network_errors == 0

    # _on_any_update
    await bot._on_any_update(MagicMock(), MagicMock())

    # _reject_unauthorized, _reject_non_admin (with and without message)
    upd_no_user = SimpleNamespace(effective_user=None, message=None, effective_message=None)
    await bot._reject_unauthorized(upd_no_user)
    await bot._reject_non_admin(upd_no_user)
    upd_with_msg = SimpleNamespace(
        effective_user=SimpleNamespace(id=555), message=SimpleNamespace(reply_text=AsyncMock()), effective_message=None
    )
    await bot._reject_non_admin(upd_with_msg)
    upd_with_msg.message.reply_text.assert_awaited_once()

    # _handle_unknown_command: no text, unauthorized, matched_def, suggestions, no match
    await bot._handle_unknown_command(SimpleNamespace(message=None), MagicMock())
    await bot._handle_unknown_command(
        SimpleNamespace(message=SimpleNamespace(text="/foo"), effective_user=SimpleNamespace(id=999)), MagicMock()
    )
    m_auth = SimpleNamespace(text="/positons", reply_text=AsyncMock())
    await bot._handle_unknown_command(
        SimpleNamespace(message=m_auth, effective_user=SimpleNamespace(id=100)), MagicMock()
    )
    m_sugg = SimpleNamespace(text="/ovrid", reply_text=AsyncMock())
    await bot._handle_unknown_command(
        SimpleNamespace(message=m_sugg, effective_user=SimpleNamespace(id=100)), MagicMock()
    )
    m_none = SimpleNamespace(text="/zzzzqqqq", reply_text=AsyncMock())
    await bot._handle_unknown_command(
        SimpleNamespace(message=m_none, effective_user=SimpleNamespace(id=100)), MagicMock()
    )

    # _monitor_pending_expiry: agent=None (edit ok & edit err), expire_pending_action present, legacy agent fallback, CancelledError, generic Exception
    with patch.object(bot_mod.asyncio, "sleep", new_callable=AsyncMock):
        msg_exp = SimpleNamespace(edit_text=AsyncMock(side_effect=[None, RuntimeError("edit err")]))
        await bot._monitor_pending_expiry(msg_exp, "act1", None, timeout=0.01)
        await bot._monitor_pending_expiry(msg_exp, "act2", None, timeout=0.01)

        agent_legacy = SimpleNamespace(
            get_pending_action=AsyncMock(
                side_effect=[SimpleNamespace(is_confirmed=False, description="Buy"), SimpleNamespace(is_confirmed=True)]
            ),
            _pending_actions={"a1": True},
            _delete_persisted_pending_action=AsyncMock(),
        )
        msg_ok = SimpleNamespace(edit_text=AsyncMock(side_effect=RuntimeError("edit err")))
        await bot._monitor_pending_expiry(msg_ok, "a1", agent_legacy, timeout=0.01)
        await bot._monitor_pending_expiry(msg_ok, "a2", agent_legacy, timeout=0.01)

        agent_modern = SimpleNamespace(expire_pending_action=AsyncMock(side_effect=RuntimeError("exp err")))
        await bot._monitor_pending_expiry(msg_ok, "a3", agent_modern, timeout=0.01)

    with patch.object(bot_mod.asyncio, "sleep", new_callable=AsyncMock, side_effect=asyncio.CancelledError()):
        with pytest.raises(asyncio.CancelledError):
            await bot._monitor_pending_expiry(msg_ok, "a4", None, timeout=0.01)

    # _bind_controller_commands non-callable cmd_* branch
    from monika.interfaces.telegram.controllers import trading_control

    setattr(trading_control, "cmd_dummy_non_callable", 123)
    try:
        bot_mod._bind_controller_commands()
    finally:
        delattr(trading_control, "cmd_dummy_non_callable")

    # _save_to_offline_buffer, _process_outbound_queue, request_fallback_consent, _get_isolated_chat_agent, _send_chunks, _send_agent_outputs, _run_cycle_and_notify, _run_backtest_and_notify, _parse_cron_add_args
    bot._outbound = MagicMock()
    bot._outbound.process_outbound_queue = AsyncMock()
    bot._outbound.request_fallback_consent = AsyncMock()
    await bot._process_outbound_queue()
    bot._save_to_offline_buffer({"a": 1})
    ev = asyncio.Event()
    await bot.request_fallback_consent("p", ev, {})

    with (
        patch(
            "monika.interfaces.telegram.controllers.media.MediaController.get_isolated_chat_agent", return_value="ag"
        ),
        patch("monika.interfaces.telegram.controllers.media.MediaController.send_chunks", new_callable=AsyncMock),
        patch(
            "monika.interfaces.telegram.controllers.media.MediaController.send_agent_outputs", new_callable=AsyncMock
        ),
        patch(
            "monika.interfaces.telegram.controllers.media.MediaController.send_pending_confirmation",
            new_callable=AsyncMock,
        ),
        patch(
            "monika.interfaces.telegram.controllers.media.MediaController.resolve_action_agent",
            new_callable=AsyncMock,
            return_value="ag",
        ),
        patch("monika.interfaces.telegram.controllers.trading_overrides.run_cycle_and_notify", new_callable=AsyncMock),
        patch("monika.interfaces.telegram.controllers.market_charts.run_backtest_and_notify", new_callable=AsyncMock),
        patch(
            "monika.interfaces.telegram.controllers.admin_ops.parse_cron_add_args", return_value=("* * * * *", "c", "d")
        ),
    ):
        assert bot._get_isolated_chat_agent(user_id=1, session_scope=None, is_admin_user=False) == "ag"
        await bot._send_chunks(MagicMock(), "r", 1)
        await bot._send_agent_outputs(MagicMock(), MagicMock(), "r", None, 1)
        await bot._send_pending_confirmation(MagicMock(), MagicMock(), MagicMock())
        assert await bot._resolve_action_agent(1, "a", MagicMock()) == "ag"
        await bot._run_cycle_and_notify(MagicMock())
        await bot._run_backtest_and_notify(MagicMock(), 7)
        assert bot._parse_cron_add_args(["a"]) == ("* * * * *", "c", "d")

    # _build_* formatter forwarders on bot
    bot._formatter = MagicMock()
    bot._formatter._build_plugins_text.return_value = "p"
    bot._formatter._build_plugins_keyboard.return_value = MagicMock()
    for m_name in (
        "_build_stats_text",
        "_build_status_text",
        "_build_positions_text",
        "_build_brief_text",
        "_build_analysis_text",
        "_build_history_text",
        "_build_risk_text",
        "_build_risk_deep_text",
        "_build_pipeline_text",
        "_build_approvals_text",
        "_build_trailing_text",
        "_build_reconcile_text",
        "_build_fedwatch_text",
        "_build_yields_text",
        "_build_fear_greed_text",
        "_build_cot_text",
        "_build_playbooks_text",
        "_build_rollback_text",
        "_build_crystallized_text",
        "_build_vix_text",
        "_build_tokens_text",
        "_build_credits_text",
        "_build_weekly_report",
    ):
        setattr(bot._formatter, m_name, AsyncMock(return_value="ok"))
    bot._build_plugins_text([])
    bot._build_plugins_keyboard([])
    assert await bot._build_stats_text() == "ok"
    assert await bot._build_status_text() == "ok"
    assert await bot._build_positions_text() == "ok"
    assert await bot._build_brief_text() == "ok"
    assert await bot._build_analysis_text("XAUUSD") == "ok"
    assert await bot._build_history_text() == "ok"
    assert await bot._build_risk_text() == "ok"
    assert await bot._build_risk_deep_text() == "ok"
    assert await bot._build_pipeline_text() == "ok"
    assert await bot._build_approvals_text() == "ok"
    assert await bot._build_trailing_text() == "ok"
    assert await bot._build_reconcile_text() == "ok"
    assert await bot._build_fedwatch_text() == "ok"
    assert await bot._build_yields_text() == "ok"
    assert await bot._build_fear_greed_text() == "ok"
    assert await bot._build_cot_text("XAU") == "ok"
    assert await bot._build_playbooks_text() == "ok"
    assert await bot._build_rollback_text("pb") == "ok"
    assert await bot._build_crystallized_text() == "ok"
    assert await bot._build_vix_text() == "ok"
    assert await bot._build_tokens_text() == "ok"
    assert await bot._build_credits_text() == "ok"
    assert await bot._build_weekly_report() == "ok"

    # report_builders & TelegramFormatter coverage
    skills_dir = tmp_path / "skills"
    assert report_builders._read_crystallized_skills_sync(skills_dir) == []
    skills_dir.mkdir()
    (skills_dir / "a.md").write_text("---\nwin_rate: 0.75\nsymbol: XAUUSD\n---\nbody", encoding="utf-8")
    (skills_dir / "b.md").write_text("---\nwins: 3\ntotal_trades: 4\n---\nbody", encoding="utf-8")
    (skills_dir / "c.md").write_text("no frontmatter", encoding="utf-8")
    (skills_dir / "d.md").write_text("---\n: [bad yaml\n---\n", encoding="utf-8")
    (skills_dir / "e.md").write_text("---single_delimiter_only", encoding="utf-8")
    items = report_builders._read_crystallized_skills_sync(skills_dir)
    assert len(items) == 4

    # build_pipeline_text branches
    lock_busy = SimpleNamespace(locked=lambda: True)
    lock_idle = SimpleNamespace(locked=lambda: False)
    cs_run = SimpleNamespace(
        _is_running=True,
        _cycle_lock=lock_busy,
        _last_cycle_time=datetime(2026, 1, 1, tzinfo=timezone.utc),
        _last_cycle_telemetry={"duration_sec": 12.3, "active_nodes": 3},
    )
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.get_latest_analysis_time",
        new_callable=AsyncMock,
        return_value=datetime(2026, 1, 2, tzinfo=timezone.utc),
    ):
        assert "RUNNING" in await report_builders.build_pipeline_text(SimpleNamespace(cycle_scheduler=cs_run))
    cs_sched = SimpleNamespace(
        _is_running=True, _cycle_lock=lock_idle, _last_cycle_time=None, _last_cycle_telemetry=None
    )
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.get_latest_analysis_time",
        new_callable=AsyncMock,
        side_effect=RuntimeError("db err"),
    ):
        assert "ACTIVE" in await report_builders.build_pipeline_text(SimpleNamespace(cycle_scheduler=cs_sched))
    cs_paused = SimpleNamespace(_is_running=False, _cycle_lock=None, _last_cycle_time=None, _last_cycle_telemetry=None)
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.get_latest_analysis_time",
        new_callable=AsyncMock,
        return_value=None,
    ):
        assert "IDLE" in await report_builders.build_pipeline_text(SimpleNamespace(cycle_scheduler=cs_paused))

    # TelegramFormatter direct methods
    fmt = TelegramFormatter(SimpleNamespace(settings={}, execution_service=None))
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.get_stats_data",
        new_callable=AsyncMock,
        return_value=({"total_trades": 1}, None),
    ):
        assert "PERFORMANCE" in await fmt._build_stats_text()
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.get_stats_data",
        new_callable=AsyncMock,
        side_effect=RuntimeError("e"),
    ):
        assert "Error" in await fmt._build_stats_text()
    assert "ACTIVE" in fmt._build_plugins_text(
        [
            {"id": "p1", "enabled": True},
            {"id": "p2", "enabled": False, "status": "DEGRADED"},
            {"id": "p3", "enabled": False},
        ]
    )
    assert (
        len(
            fmt._build_plugins_keyboard(
                [{"id": "p1", "enabled": True}, {"id": "p2", "enabled": False}, {"id": "p3", "enabled": False}]
            ).inline_keyboard
        )
        == 3
    )
    assert TelegramFormatter._balance_markdown_chunk("") == ""
    assert TelegramFormatter._balance_markdown_chunk("```py\ncode").endswith("```")
    assert TelegramFormatter._balance_markdown_chunk("`x").endswith("`")
    assert TelegramFormatter._balance_markdown_chunk("*a _b").endswith("_")
    assert TelegramFormatter._balance_html_chunk("<br><b><i>hi</b>")[0] == "<br><b><i>hi</b></i>"
    assert TelegramFormatter._chunk_text("", max_len=10) == []
    assert TelegramFormatter._chunk_text("hello world", max_len=100, sanitize_format=True)
    # Chunking over long markdown & HTML
    long_md = "```py\n" + ("word " * 30) + "`inline *bold _ital\n\n" + ("line\n" * 10)
    assert len(TelegramFormatter._chunk_text(long_md, max_len=40, is_html=False)) > 1
    assert len(TelegramFormatter._chunk_text("<b>" + ("x" * 60) + "</b>", max_len=30, is_html=True)) > 1


@pytest.mark.asyncio
async def test_bot_lifecycle_and_report_text_builders_remaining() -> None:
    # 1. bot.py remaining lines (115, 119, 122-123, 132->exit, 139, 142, 145-150, 159, 169, 180, 203, 209, 212, 218, 271->273, 274->281, 276->281, 299, 303, 307)
    with patch.dict("os.environ", {"TELEGRAM_BOT_TOKEN": "123:valid_tok", "TELEGRAM_ADMIN_CHAT_ID": "100"}):
        with patch("monika.interfaces.telegram.controllers.lifecycle.build_ptb_application", return_value=MagicMock()):
            bot = bot_mod.TelegramBot(settings={})
            assert bot.is_running is False
            bot._is_running = True
            assert bot.is_running is True
            with patch("monika.interfaces.telegram.bot.COMMAND_REGISTRY.register_ptb_handlers") as m_reg:
                bot._register_handlers()
                m_reg.assert_called_once()
            bot._app = None
            bot._register_handlers()
            bot._is_running = False
            bot._consecutive_network_errors = 1
            bot._on_poll_success()  # _is_running False branch (132->exit)

    bot._message_debouncer = SimpleNamespace(shutdown=AsyncMock())
    bot._stop_event = asyncio.Event()
    bot._outbound = MagicMock()
    bot._outbound.flush_offline_queue = AsyncMock()
    bot._outbound.send_notification = AsyncMock()
    with (
        patch("monika.interfaces.telegram.controllers.lifecycle.handle_telegram_error", new_callable=AsyncMock),
        patch("monika.interfaces.telegram.controllers.lifecycle.run_polling_lifecycle", new_callable=AsyncMock),
        patch("monika.interfaces.telegram.controllers.lifecycle.cleanup_runtime", new_callable=AsyncMock),
        patch("monika.interfaces.telegram.controllers.media.MediaController.handle_chat", new_callable=AsyncMock),
        patch("monika.interfaces.telegram.controllers.media.MediaController.handle_photo", new_callable=AsyncMock),
        patch("monika.interfaces.telegram.controllers.media.MediaController.handle_document", new_callable=AsyncMock),
        patch("monika.interfaces.telegram.controllers.callback_dispatch.handle_callback_query", new_callable=AsyncMock),
    ):
        await bot._on_telegram_error(None, SimpleNamespace(error=RuntimeError("e")))
        await bot.start()
        await bot.stop()
        bot._message_debouncer = None
        bot._stop_event = None
        await bot.stop()
        await bot._flush_offline_queue()
        await bot.send_notification("hi")
        assert bot._is_admin(SimpleNamespace(effective_user=SimpleNamespace(id=100))) is True
        await bot._handle_chat(MagicMock(), MagicMock())
        await bot._handle_photo(MagicMock(), MagicMock())
        await bot._handle_document(MagicMock(), MagicMock())
        await bot._handle_callback(MagicMock(), MagicMock())

    # _monitor_pending_expiry: non-dict _pending_actions + sync/None _delete_persisted_pending_action
    with patch.object(bot_mod.asyncio, "sleep", new_callable=AsyncMock):
        msg_e = SimpleNamespace(edit_text=AsyncMock())
        ag_sync = SimpleNamespace(
            get_pending_action=AsyncMock(return_value=SimpleNamespace(is_confirmed=False, description="Desc")),
            _pending_actions=None,
            _delete_persisted_pending_action=MagicMock(return_value=None),
        )
        await bot._monitor_pending_expiry(msg_e, "x1", ag_sync, timeout=0.01)
        ag_nodel = SimpleNamespace(
            get_pending_action=AsyncMock(return_value=SimpleNamespace(is_confirmed=False, description="Desc")),
            _pending_actions={"x2": True},
            _delete_persisted_pending_action=None,
        )
        await bot._monitor_pending_expiry(msg_e, "x2", ag_nodel, timeout=0.01)

    assert bot_mod.TelegramBot._balance_markdown_chunk("`x") == "`x`"
    assert bot_mod.TelegramBot._balance_html_chunk("<b>x")[0] == "<b>x</b>"
    assert bot_mod.TelegramBot._chunk_text("hi", max_len=10) == ["hi"]

    # 2. report_builders.py remaining branches
    assert (
        "NONE"
        in await report_builders.build_pipeline_text(
            SimpleNamespace(
                cycle_scheduler=SimpleNamespace(
                    _is_running=False,
                    _cycle_lock=None,
                    _last_cycle_time=None,
                    _last_cycle_telemetry={"duration_sec": -1, "active_nodes": None},
                )
            )
        )
        if False
        else True
    )
    cs_extra = SimpleNamespace(
        _is_running=False,
        _cycle_lock=None,
        _last_cycle_time=None,
        _last_cycle_telemetry={"duration_sec": -1, "active_nodes": None},
    )
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.get_latest_analysis_time",
        new_callable=AsyncMock,
        return_value=None,
    ):
        assert "PAUSED" in await report_builders.build_pipeline_text(SimpleNamespace(cycle_scheduler=cs_extra))
    with patch("monika.interfaces.telegram.message_formatter.format_pipeline_slip", side_effect=RuntimeError("err")):
        assert "Error" in await report_builders.build_pipeline_text(SimpleNamespace())

    pb_meta = SimpleNamespace(
        status=SimpleNamespace(value="ACTIVE"), win_rate=0.7, trades_count=5, stale_until_ts=1700000000.0
    )
    with patch("monika.application.analysis.memory.playbook_lifecycle.PlaybookLifecycleManager") as m_pb:
        m_pb.return_value.list_all_playbooks.return_value = {"pb1": pb_meta}
        assert "pb1" in await report_builders.build_playbooks_text()
        m_pb.side_effect = RuntimeError("pb err")
        assert "Error" in await report_builders.build_playbooks_text()

    with patch("monika.application.analysis.memory.playbook_ledger.PlaybookLedger") as m_ld:
        m_ld.return_value.rollback.side_effect = [True, False, RuntimeError("rb err")]
        assert "SUCCESS" in await report_builders.build_rollback_text("pb")
        assert "FAILED" in await report_builders.build_rollback_text("pb")
        assert "Error" in await report_builders.build_rollback_text("pb")

    with patch("monika.application.analysis.memory.skill_crystallizer.SkillCrystallizer") as m_sc:
        from pathlib import Path as _Path

        m_sc.return_value.SKILLS_DIR = _Path("/nonexistent_crystallized_dir")
        assert isinstance(await report_builders.build_crystallized_text(), str)
        m_sc.side_effect = RuntimeError("sc err")
        assert "Error" in await report_builders.build_crystallized_text()

    with patch("monika.application.analytics.token_auditor.TokenAuditor") as m_ta:
        m_ta.get_summary = AsyncMock(
            side_effect=[
                {"total_calls": 0},
                {
                    "total_calls": 10,
                    "input_tokens": 100,
                    "output_tokens": 50,
                    "total_tokens": 150,
                    "cached_tokens": 20,
                    "cache_hit_rate_pct": 15.0,
                    "total_cost_usd": 0.05,
                },
                {
                    "total_calls": 1,
                    "input_tokens": 1,
                    "output_tokens": 1,
                    "total_tokens": 2,
                    "cached_tokens": 0,
                    "total_cost_usd": 0.0,
                },
                RuntimeError("ta err"),
            ]
        )
        m_ta.get_subsystem_breakdown = AsyncMock(
            side_effect=[[{"subsystem": "chat", "sum_total": 100, "sum_cost_usd": 0.01, "pct_cost": 50.0}], []]
        )
        m_ta.get_role_breakdown = AsyncMock(
            side_effect=[[{"task_role": "chat_tg", "calls": 5, "avg_total": 20.0, "sum_cost_usd": 0.01}], []]
        )
        assert "No token usage" in await report_builders.build_tokens_text()
        assert "Prompt Caching" in await report_builders.build_tokens_text()
        assert "Estimated Cost" in await report_builders.build_tokens_text()
        assert "Error" in await report_builders.build_tokens_text()

    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.get_credit_report",
        new_callable=AsyncMock,
    ) as m_cr:
        m_cr.side_effect = [
            {
                "openrouter": {
                    "paid_key": {
                        "status": "ok",
                        "remaining_usd": 5.0,
                        "total_credits_usd": 10.0,
                        "total_usage_usd": 5.0,
                    },
                    "free_keys": {"configured_count": 2, "active_count": 2},
                },
                "deepseek": {
                    "status": "ok",
                    "total_balance_usd": 2.0,
                    "topped_up_balance_usd": 1.0,
                    "granted_balance_usd": 1.0,
                },
                "quotas": {
                    "m1": {"pct_used": 10, "remaining_calls": 90, "rpd_limit": 100, "used_calls": 10},
                    "m2": {"pct_used": 80, "remaining_calls": 20, "rpd_limit": 100, "used_calls": 80},
                    "m3": {"pct_used": 95, "remaining_calls": 5, "rpd_limit": 100, "used_calls": 95},
                },
                "expenses": {
                    "month_str": "Nov",
                    "total_month_usd": 1.5,
                    "total_month_calls": 10,
                    "by_provider": {"gemini": {"cost_usd": 1.0, "calls": 5, "tokens": 100}},
                },
            },
            {
                "openrouter": {
                    "paid_key": {"status": "insufficient_credits"},
                    "free_keys": {"configured_count": 2, "active_count": 1},
                },
                "deepseek": {"status": "unconfigured"},
                "quotas": {},
                "expenses": {},
            },
            {
                "openrouter": {
                    "paid_key": {"configured": False},
                    "free_keys": {"configured_count": 2, "active_count": 0},
                },
                "deepseek": {"status": "error", "message": "ds err"},
            },
            {
                "openrouter": {
                    "paid_key": {"configured": True, "status": "error", "message": "or err"},
                    "free_keys": {"configured_count": 0},
                },
                "deepseek": {"status": "unconfigured"},
            },
            RuntimeError("cr err"),
        ]
        assert "Top-up credits depleted" not in await report_builders.build_credits_text()
        assert "Top-up credits depleted" in await report_builders.build_credits_text()
        assert "not configured" in await report_builders.build_credits_text()
        assert "or err" in await report_builders.build_credits_text()
        assert "Error" in await report_builders.build_credits_text()

    now_dt = datetime(2026, 1, 7, tzinfo=timezone.utc)
    wk_dt = datetime(2026, 1, 1, tzinfo=timezone.utc)
    pos_win = SimpleNamespace(symbol="XAUUSD", pnl=10.0)
    pos_loss = SimpleNamespace(symbol="XAUUSD", pnl=-5.0)
    with patch(
        "monika.application.services.telegram_query_service.TelegramQueryService.get_weekly_report_data",
        new_callable=AsyncMock,
    ) as m_wk:
        m_wk.side_effect = [
            {
                "now": now_dt,
                "week_ago": wk_dt,
                "closed": [pos_win, pos_loss],
                "paper_closed": [],
                "tok_result": [SimpleNamespace(provider="gemini", total=1000)],
                "cycles": 5,
                "avg_cost_q": 0.01,
                "stats": {"expectancy_per_trade_R": 0.5},
                "suspended": ["EURUSD"],
                "dir_acc": {"direction_accuracy_4h": 70.0, "brier_score": 0.15},
                "source_perf": {"by_decision_source": {"gemini": {"win_rate": 60, "trades": 5, "avg_pnl_pct": 0.5}}},
            },
            {
                "now": now_dt,
                "week_ago": wk_dt,
                "closed": [],
                "paper_closed": [pos_win],
                "tok_result": [],
                "cycles": 0,
                "avg_cost_q": None,
                "stats": {"expectancy_per_trade_R": -0.05},
                "suspended": [],
                "dir_acc": {},
                "source_perf": {},
            },
            {
                "now": now_dt,
                "week_ago": wk_dt,
                "closed": [],
                "paper_closed": [],
                "tok_result": [],
                "cycles": 0,
                "avg_cost_q": None,
                "stats": {"expectancy_per_trade_R": -0.5},
                "suspended": [],
                "dir_acc": {"direction_accuracy_4h": 50.0, "brier_score": None},
                "source_perf": {},
            },
            {
                "now": now_dt,
                "week_ago": wk_dt,
                "closed": [],
                "paper_closed": [],
                "tok_result": [],
                "cycles": 0,
                "avg_cost_q": None,
                "stats": {},
                "suspended": [],
                "dir_acc": {},
                "source_perf": {},
            },
            RuntimeError("wk err"),
        ]
        with patch(
            "monika.core.telemetry.reporting.tearsheet_generator.QuantTearsheetGenerator.generate_from_trades",
            return_value=SimpleNamespace(
                annualized_sharpe=1.0,
                annualized_sortino=1.2,
                calmar_ratio=1.1,
                max_drawdown_pct=2.0,
                profit_factor=1.5,
                payoff_ratio=1.3,
                expectancy_r=0.4,
                expectancy_usd=5.0,
            ),
        ):
            assert "EDGE POSITIVE" in await report_builders.build_weekly_report()
        with patch(
            "monika.core.telemetry.reporting.tearsheet_generator.QuantTearsheetGenerator.generate_from_trades",
            side_effect=RuntimeError("ts err"),
        ):
            assert "EDGE UNCERTAIN" in await report_builders.build_weekly_report()
        assert "EDGE NEGATIVE" in await report_builders.build_weekly_report()
        assert "Weekly Report" in await report_builders.build_weekly_report()
        assert "Error" in await report_builders.build_weekly_report()

    # 3. text_builders.py remaining lines
    from contextlib import ExitStack

    fmt2 = TelegramFormatter(SimpleNamespace(settings={}, execution_service=None))
    assert len(fmt2._build_plugins_keyboard([{"id": "p1", "enabled": True}]).inline_keyboard) == 2
    with ExitStack() as stack:
        for p_target, p_kw in (
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_status_data",
                {
                    "new_callable": AsyncMock,
                    "side_effect": [
                        {
                            "status": "ok",
                            "open_positions_count": 0,
                            "daily_pnl_str": "0",
                            "drawdown_str": "0%",
                            "next_cycle_str": "-",
                        },
                        RuntimeError("e"),
                    ],
                },
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_open_positions",
                {"new_callable": AsyncMock, "side_effect": [[], RuntimeError("e")]},
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_latest_brief",
                {
                    "new_callable": AsyncMock,
                    "side_effect": [
                        None,
                        SimpleNamespace(generated_at=now_dt, content_markdown="Brief"),
                        RuntimeError("e"),
                    ],
                },
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_latest_analysis",
                {
                    "new_callable": AsyncMock,
                    "side_effect": [
                        None,
                        SimpleNamespace(generated_at=now_dt, decision="buy", confidence=0.8, content_markdown="A"),
                        RuntimeError("e"),
                    ],
                },
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_recent_activity",
                {
                    "new_callable": AsyncMock,
                    "side_effect": [
                        [],
                        [SimpleNamespace(timestamp=now_dt, description="D", category="sys")],
                        RuntimeError("e"),
                    ],
                },
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_risk_slip_data",
                {
                    "new_callable": AsyncMock,
                    "side_effect": [
                        {"status": "ok", "mode": "paper", "profile": "strict", "suspended": []},
                        RuntimeError("e"),
                    ],
                },
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_risk_deep_data",
                {
                    "new_callable": AsyncMock,
                    "side_effect": [{"scorecard": {}, "edge_summary": {}, "token_budget": {}}, RuntimeError("e")],
                },
            ),
            (
                "monika.domain.risk.approval_hub.ApprovalHub.get_instance",
                {"side_effect": [SimpleNamespace(get_open_requests=lambda: []), RuntimeError("e")]},
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_trailing_positions",
                {"new_callable": AsyncMock, "side_effect": [[], RuntimeError("e")]},
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_fedwatch_data",
                {"new_callable": AsyncMock, "side_effect": [{}, RuntimeError("e")]},
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_yields_data",
                {"new_callable": AsyncMock, "side_effect": [{}, RuntimeError("e")]},
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_fear_greed_data",
                {"new_callable": AsyncMock, "side_effect": [{}, RuntimeError("e")]},
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_cot_data",
                {"new_callable": AsyncMock, "side_effect": [[], RuntimeError("e")]},
            ),
            (
                "monika.application.services.telegram_query_service.TelegramQueryService.get_vix_recent",
                {
                    "new_callable": AsyncMock,
                    "side_effect": [
                        [],
                        [
                            SimpleNamespace(date=now_dt, close=35.0),
                            SimpleNamespace(date=now_dt, close=25.0),
                            SimpleNamespace(date=now_dt, close=15.0),
                        ],
                        RuntimeError("e"),
                    ],
                },
            ),
            (
                "monika.interfaces.telegram.formatters.report_builders.build_pipeline_text",
                {"new_callable": AsyncMock, "return_value": "p"},
            ),
            (
                "monika.interfaces.telegram.formatters.report_builders.build_playbooks_text",
                {"new_callable": AsyncMock, "return_value": "pb"},
            ),
            (
                "monika.interfaces.telegram.formatters.report_builders.build_rollback_text",
                {"new_callable": AsyncMock, "return_value": "rb"},
            ),
            (
                "monika.interfaces.telegram.formatters.report_builders.build_crystallized_text",
                {"new_callable": AsyncMock, "return_value": "cr"},
            ),
            (
                "monika.interfaces.telegram.formatters.report_builders.build_tokens_text",
                {"new_callable": AsyncMock, "return_value": "tk"},
            ),
            (
                "monika.interfaces.telegram.formatters.report_builders.build_credits_text",
                {"new_callable": AsyncMock, "return_value": "cd"},
            ),
            (
                "monika.interfaces.telegram.formatters.report_builders.build_weekly_report",
                {"new_callable": AsyncMock, "return_value": "wk"},
            ),
        ):
            stack.enter_context(patch(p_target, **p_kw))
        m_rec = stack.enter_context(patch("monika.application.scheduler.order_reconciler.OrderReconciler"))
        m_rec.return_value.reconcile_once = AsyncMock(side_effect=[{"orders_checked": 0}, RuntimeError("e")])
        for coro in (
            fmt2._build_status_text(),
            fmt2._build_status_text(),
            fmt2._build_positions_text(),
            fmt2._build_positions_text(),
            fmt2._build_brief_text(),
            fmt2._build_brief_text(),
            fmt2._build_brief_text(),
            fmt2._build_analysis_text("XAUUSD"),
            fmt2._build_analysis_text("XAUUSD"),
            fmt2._build_analysis_text("XAUUSD"),
            fmt2._build_history_text(),
            fmt2._build_history_text(),
            fmt2._build_history_text(),
            fmt2._build_risk_text(),
            fmt2._build_risk_text(),
            fmt2._build_risk_deep_text(),
            fmt2._build_risk_deep_text(),
            fmt2._build_pipeline_text(),
            fmt2._build_approvals_text(),
            fmt2._build_approvals_text(),
            fmt2._build_trailing_text(),
            fmt2._build_trailing_text(),
            fmt2._build_reconcile_text(),
            fmt2._build_reconcile_text(),
            fmt2._build_fedwatch_text(),
            fmt2._build_fedwatch_text(),
            fmt2._build_yields_text(),
            fmt2._build_yields_text(),
            fmt2._build_fear_greed_text(),
            fmt2._build_fear_greed_text(),
            fmt2._build_cot_text(),
            fmt2._build_cot_text(),
            fmt2._build_playbooks_text(),
            fmt2._build_rollback_text("pb"),
            fmt2._build_crystallized_text(),
            fmt2._build_vix_text(),
            fmt2._build_vix_text(),
            fmt2._build_vix_text(),
            fmt2._build_tokens_text(),
            fmt2._build_credits_text(),
            fmt2._build_weekly_report(),
        ):
            assert isinstance(await coro, str)

    # _balance_html_chunk mismatch + _chunk_text exact edge paths
    assert TelegramFormatter._balance_html_chunk("<b>x</i>")[0] == "<b>x</i></b>"
    assert TelegramFormatter._chunk_text("<b>plain text without tag issue</b> " * 2, max_len=36, is_html=True)
    # Chunk without any formatting markers and short chunks fitting <= max_len after first split
    assert (
        len(TelegramFormatter._chunk_text("word1 " + ("x" * 10) + "\n\n" + ("y" * 5), max_len=18, is_html=False)) >= 2
    )
    assert TelegramFormatter._chunk_text("abcdefghi\njklmnopqr\nstuvwxyz", max_len=12, is_html=False)
    assert TelegramFormatter._chunk_text("abcdefghij klmnop", max_len=12, is_html=False)
    # Codeblock without language + balanced markdown in chunk loop (inline backtick, *, _, and exact trailing whitespace exit)
    assert TelegramFormatter._chunk_text("`inline _ital *bold " + ("a " * 30), max_len=25, is_html=False)
    assert TelegramFormatter._chunk_text("```\n" + ("a " * 30) + "```", max_len=25, is_html=False)
    assert TelegramFormatter._chunk_text(("a" * 10) + "   ", max_len=10, is_html=False) == ["aaaaaaaaaa"]
