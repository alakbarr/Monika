"""
Multi-Provider Audio Transcription Cascade for Telegram VoiceHandler.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import os
from typing import Any

import aiohttp

logger = logging.getLogger("TradingAgent.VoiceHandler")


async def transcribe_audio_bytes(
    settings: dict[str, Any],
    audio: bytes,
    mime_type: str = "audio/ogg",
) -> str:
    """Transcribe audio bytes using LLM client, OpenRouter Whisper, Groq Whisper, or Gemini."""
    from monika.application.services.telegram_query_service import TelegramQueryService

    prompt = (
        "Transcribe this audio accurately. Financial trading domain: XAUUSD, EURUSD, GBPUSD, USDJPY, "
        "BTCUSD, XTIUSD, NFP, CPI, FOMC, SL, TP, PnL, lot size, FVG, BOS. Return only the transcription text."
    )

    voice_ctx = TelegramQueryService.resolve_voice_client_and_keys(settings)
    client = voice_ctx["client"]
    if client:
        client_any: Any = client
        if hasattr(client, "transcribe_audio"):
            try:
                async with asyncio.timeout(30.0):
                    res = await client_any.transcribe_audio(audio, mime_type=mime_type)
                if res:
                    return str(res).strip()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"[VoiceHandler] transcribe_audio failed: {e}")

        if hasattr(client, "generate_content"):
            try:
                async with asyncio.timeout(30.0):
                    res = await client_any.generate_content(
                        system_prompt="You are an expert audio transcription assistant. Output ONLY the transcription of the speech.",
                        user_message=prompt,
                        audio_data={"mime_type": mime_type, "data": audio},
                    )
                if res:
                    return getattr(res, "text", str(res)).strip()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.debug(f"[VoiceHandler] client.generate_content failed: {e}")

    task_roles = (settings or {}).get("llm", {}).get("task_roles", {})
    voice_role = task_roles.get("voice_transcription", {})
    candidate_models: list[str] = []
    custom_tg_model = (settings or {}).get("telegram", {}).get("voice_transcription_model")
    if custom_tg_model:
        candidate_models.append(custom_tg_model)

    for k in ("primary", "model", "fallback_1", "fallback_2", "fallback_3", "fallback_4"):
        m = voice_role.get(k)
        if m and m not in candidate_models:
            candidate_models.append(m)

    if not candidate_models:
        chat_role = task_roles.get("chat_fast") or task_roles.get("chat_telegram", {})
        chat_m = chat_role.get("primary") or chat_role.get("model")
        if chat_m:
            candidate_models.append(chat_m)
        fallback_voice: list[str] = []
        try:
            from monika.core.models.store import ModelCatalogStore

            snap = ModelCatalogStore.get_instance().get_snapshot()
            for mid, spec in snap.document.models.items():
                if spec.status == "active" and spec.capabilities.model_class == "transcription":
                    fallback_voice.append(mid)
        except OSError, ValueError, RuntimeError:
            fallback_voice = []
        for live_m in (*fallback_voice, "openai/whisper-large-v3-turbo", "gemini-3.8-flash", "gemini-4-argon"):
            if live_m not in candidate_models:
                candidate_models.append(live_m)

    openrouter_key = voice_ctx["openrouter_key"]
    groq_key = voice_ctx["groq_key"]
    openai_key = (settings or {}).get("api_keys", {}).get("openai") or os.getenv("OPENAI_API_KEY")
    gemini_key = (settings or {}).get("api_keys", {}).get("gemini") or os.getenv("GEMINI_API_KEY")
    if not gemini_key:
        keys = os.getenv("GEMINI_API_KEYS", "")
        if keys:
            gemini_key = keys.split(",")[0].strip()

    try:
        async with aiohttp.ClientSession() as http_session:
            for model_name in candidate_models:
                m_lower = model_name.lower()

                if "whisper" in m_lower and "/" in m_lower and not m_lower.startswith("groq/"):
                    if openrouter_key:
                        clean_model = model_name.removeprefix("openrouter/")
                        res_text = await _post_whisper(
                            http_session,
                            "https://openrouter.ai/api/v1/audio/transcriptions",
                            openrouter_key,
                            clean_model,
                            audio,
                            mime_type,
                        )
                        if res_text:
                            return res_text
                    if openai_key and m_lower.startswith("openai/"):
                        res_text = await _post_whisper(
                            http_session,
                            "https://api.openai.com/v1/audio/transcriptions",
                            openai_key,
                            "whisper-1",
                            audio,
                            mime_type,
                        )
                        if res_text:
                            return res_text
                    continue

                elif "whisper" in m_lower and ("/" not in m_lower or m_lower.startswith("groq/")):
                    if not groq_key:
                        continue
                    groq_model = model_name[len("groq/") :] if m_lower.startswith("groq/") else model_name
                    res_text = await _post_whisper(
                        http_session,
                        "https://api.groq.com/openai/v1/audio/transcriptions",
                        groq_key,
                        groq_model,
                        audio,
                        mime_type,
                    )
                    if res_text:
                        return res_text

                elif "gemini" in m_lower and not m_lower.startswith("openrouter/"):
                    gemini_audio_fn = voice_ctx.get("gemini_audio_fn")
                    if callable(gemini_audio_fn):
                        import inspect

                        raw_res = gemini_audio_fn(
                            http_session,
                            model_name.removeprefix("google/"),
                            prompt,
                            audio,
                            mime_type,
                        )
                        res_text = str(await raw_res) if inspect.isawaitable(raw_res) else str(raw_res or "")
                        if res_text:
                            return res_text
                        if openrouter_key:
                            res_text = await _post_whisper(
                                http_session,
                                "https://openrouter.ai/api/v1/audio/transcriptions",
                                openrouter_key,
                                "openai/whisper-large-v3-turbo",
                                audio,
                                mime_type,
                            )
                            if res_text:
                                return res_text
                        continue
                    if not gemini_key:
                        if openrouter_key:
                            res_text = await _post_whisper(
                                http_session,
                                "https://openrouter.ai/api/v1/audio/transcriptions",
                                openrouter_key,
                                "openai/whisper-large-v3-turbo",
                                audio,
                                mime_type,
                            )
                            if res_text:
                                return res_text
                        continue
                    res_text = await _post_gemini_audio(
                        http_session,
                        gemini_key,
                        model_name.removeprefix("google/"),
                        prompt,
                        audio,
                        mime_type,
                    )
                    if res_text:
                        return res_text
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning(f"[VoiceHandler] Transcription execution failed: {e}")

    return ""


async def _post_whisper(
    http_session: aiohttp.ClientSession,
    url: str,
    api_key: str,
    model_name: str,
    audio: bytes,
    mime_type: str,
) -> str:
    try:
        form = aiohttp.FormData()
        form.add_field("file", audio, filename="audio.ogg", content_type=mime_type)
        form.add_field("model", model_name)
        form.add_field(
            "prompt",
            "Trading symbols: XAUUSD, EURUSD, GBPUSD, USDJPY, AUDUSD, XTIUSD, BTCUSD, "
            "NFP, CPI, FOMC, FVG, Order Block, BOS, CHoCH, Breakeven, Take Profit, Stop Loss, Lot Size, PnL, Drawdown.",
        )
        headers = {"Authorization": f"Bearer {api_key}"}
        async with asyncio.timeout(35.0):
            async with http_session.post(url, data=form, headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    text = data.get("text", "")
                    if text and str(text).strip():
                        return str(text).strip()
                else:
                    err_body = await resp.text()
                    logger.warning(f"[VoiceHandler] Whisper ({model_name}) status {resp.status}: {err_body}")
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning(f"[VoiceHandler] Whisper transcription failed for {model_name}: {e}")
    return ""


async def _post_gemini_audio(
    http_session: aiohttp.ClientSession,
    gemini_key: str,
    clean_gemini_model: str,
    prompt: str,
    audio: bytes,
    mime_type: str,
) -> str:
    b64_audio = base64.b64encode(audio).decode("utf-8") if isinstance(audio, (bytes, bytearray)) else audio
    headers = {"x-goog-api-key": gemini_key, "Content-Type": "application/json"}
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": prompt},
                    {"inlineData": {"mimeType": mime_type, "data": b64_audio}},
                ],
            }
        ]
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_gemini_model}:generateContent"
    try:
        async with asyncio.timeout(35.0):
            async with http_session.post(url, json=payload, headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    candidates = data.get("candidates", [])
                    if candidates:
                        parts = candidates[0].get("content", {}).get("parts", [])
                        text = "".join(p.get("text", "") for p in parts)
                        if text:
                            return text.strip()
                else:
                    err_body = await resp.text()
                    logger.warning(
                        f"[VoiceHandler] Direct Gemini transcription ({clean_gemini_model}) status {resp.status}: {err_body}"
                    )
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logger.warning(f"[VoiceHandler] Direct Gemini transcription failed for {clean_gemini_model}: {e}")
    return ""
