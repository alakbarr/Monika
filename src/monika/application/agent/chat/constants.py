# ==============================================================================
# File: application/agent/chat/constants.py
# ==============================================================================

"""
Constants, limits, and Markdown sanitization utilities for chat interactions.
"""

from __future__ import annotations

import logging
import re

logger = logging.getLogger("TradingAgent.ChatAgent")

# Telegram message character limit
TELEGRAM_MAX_CHARS = 4096
HISTORY_WINDOW = 50  # Max conversation turns to include in context
MAX_HISTORY_CHARS = 32000  # ~8k tokens at ~4 characters/token
SESSION_TIMEOUT_HOURS = 24  # Jeda >24 jam memutus rantai riwayat sesi lama


def _sanitize_chat_format(text: str, *, interface: str = "telegram") -> str:
    return _sanitize_telegram_format_impl(text, interface=interface)


def _sanitize_telegram_format_impl(text: str, *, interface: str = "telegram") -> str:
    """
    Sanitasi respon teks agar 100% bebas dari emoticon dan kompatibel dengan Telegram/Web Markdown:
    1. Konversi heading markdown (#, ##, ###, ####) menjadi *Judul* (Bold) untuk Telegram fallback.
    2. Hapus 100% seluruh karakter emoji Unicode dan ASCII emoticons.
    3. Hapus halusinasi footer model di badan teks.
    4. Bersihkan spasi dan baris kosong berlebih.
    """
    if not text:
        return text

    # 0. Saring blok thinking (<think>), context tags internal, dan rahasia
    try:
        from monika.core.streaming.stream_scrubber import StatefulStreamScrubber

        scrubber = StatefulStreamScrubber()
        text = scrubber.process_delta(text) + scrubber.flush()
    except Exception as exc:
        logger.debug("Chat streaming think scrubber sanitize skipped: %s", exc)

    # 1. Lindungi blok kode fenced & inline backticks sebelum transformasi emoji/heading
    code_blocks: list[str] = []
    inline_codes: list[str] = []

    def _mask_fenced(match: re.Match[str]) -> str:
        code_blocks.append(match.group(0))
        return f"@@MNK_CB_{len(code_blocks) - 1}@@"

    def _mask_inline(match: re.Match[str]) -> str:
        inline_codes.append(match.group(0))
        return f"@@MNK_IC_{len(inline_codes) - 1}@@"

    text = re.sub(r"```[\s\S]*?```", _mask_fenced, text)
    text = re.sub(r"`[^`\n]+`", _mask_inline, text)

    # 2. Hapus emoji Unicode dan text emoticons secara mutlak
    try:
        from monika.core.streaming.sanitizer import strip_emojis_and_emoticons
        from monika.application.agent.harness.anti_slop_gate import AntiSlopQualityGate

        text = strip_emojis_and_emoticons(text)
        text = AntiSlopQualityGate.sanitize_surface_slop(text)
    except Exception as exc:
        logger.debug("Chat surface anti-slop sanitize skipped: %s", exc)

    # 3. Konversi heading markdown (#, ##, ###) menjadi *Judul* (Bold) hanya untuk Telegram
    if interface == "telegram":
        text = re.sub(r"(?m)^#{1,6}\s*(.+?)\s*$", r"*\1*", text)

    # 4. Bersihkan tag model yang mungkin dihalusinasikan oleh LLM di akhir teks
    text = re.sub(
        r"(?m)^\s*\[?_?(?:gemini|claude|deepseek|qwen|gpt|llama|groq|minimax|glm)[-\w\.:]*(?:\s*\|\s*\d+\s*in,\s*\d+\s*out)?_?\]?\s*$",
        "",
        text,
    )

    # 5. Pulihkan kembali blok kode & inline backticks asli
    for idx, block in enumerate(inline_codes):
        text = text.replace(f"@@MNK_IC_{idx}@@", block)
    for idx, block in enumerate(code_blocks):
        text = text.replace(f"@@MNK_CB_{idx}@@", block)

    # 6. Rapikan baris kosong berulang
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_sanitize_telegram_format = _sanitize_telegram_format_impl
