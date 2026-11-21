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
    sanitize_telegram_html,
    strip_emojis_and_emoticons,
)

__all__ = [
    "ASCII_EMOTICON_PATTERN",
    "EMOJI_PATTERN",
    "strip_emojis_and_emoticons",
    "sanitize_telegram_html",
]
