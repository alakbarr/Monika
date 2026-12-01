# ==============================================================================
# File: core/streaming/markup_sanitizer.py
# Description: Omnichannel Markup Sanitizer and Zero-Emoji Formatter
# ==============================================================================

"""
Canonical omnichannel markup sanitizer re-exporting Telegram-safe HTML
conversion and zero-emoji/emoticon stripping from core.streaming.sanitizer.
"""

from monika.core.streaming.sanitizer import (
    ASCII_EMOTICON_PATTERN,
    EMOJI_PATTERN,
    balance_telegram_html,
    balance_telegram_html_chunk,
    render_unicode_table,
    sanitize_telegram_html,
    split_telegram_html,
    strip_emojis_and_emoticons,
)

__all__ = [
    "ASCII_EMOTICON_PATTERN",
    "EMOJI_PATTERN",
    "strip_emojis_and_emoticons",
    "render_unicode_table",
    "balance_telegram_html_chunk",
    "balance_telegram_html",
    "split_telegram_html",
    "sanitize_telegram_html",
]
