"""
File: src/monika/core/streaming/stream_scrubber.py

Stateful Stream Scrubber Pipeline.
Buffers and scrubs reasoning tokens (<think>...</think>), internal context tags,
and sensitive credentials across streaming delta boundaries before dispatch to
Telegram, WebSocket UI, or logs.
"""

from functools import lru_cache
import re

from monika.core.streaming.sanitizer import ASCII_EMOTICON_PATTERN, EMOJI_PATTERN

_CLOSE_THINK_RE = re.compile(
    r"</\s*(?:think|thought|cognitive[_-]anatomy|reasoning[_-]scratchpad)\s*>",
    re.IGNORECASE,
)
_OPEN_TAG_RE = re.compile(r"<\s*([a-zA-Z0-9_\-]+)\b[^>]*>")
_MULTI_SPACE_RE = re.compile(r"[ \t]{2,}")
_INCOMPLETE_SECRET_RE = re.compile(
    r"(?:(?<![A-Za-z0-9_])sk-[A-Za-z0-9_-]{1,25}|(?<![A-Za-z0-9_])gsk_[A-Za-z0-9_-]{1,25}|AIza[0-9A-Za-z\-_]{0,34}|bot\d{1,12}(?::[A-Za-z0-9_-]{0,34})?|(?:api[_-]?key|token|secret|password|bearer)\s*[:=]\s*['\"]?[A-Za-z0-9_.-]{1,12})$",
    re.IGNORECASE,
)


@lru_cache(maxsize=16)
def _get_close_tag_re(tag_name: str) -> re.Pattern[str]:
    return re.compile(rf"</\s*{re.escape(tag_name)}\s*>", re.IGNORECASE)


SECRET_PATTERNS = [
    (
        re.compile(
            r"(?:api[_-]?key|token|secret|password|bearer)\s*[:=]\s*['\"]?([A-Za-z0-9_\-\.]{12,})['\"]?", re.IGNORECASE
        ),
        "[REDACTED_SECRET]",
    ),
    (re.compile(r"bot\d{8,12}:[A-Za-z0-9_-]{35,}", re.IGNORECASE), "[REDACTED_TELEGRAM_TOKEN]"),
    (re.compile(r"(?<![A-Za-z0-9_])sk-[A-Za-z0-9_\-]{20,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"gsk_[A-Za-z0-9_-]{20,}", re.IGNORECASE), "[REDACTED_GROQ_KEY]"),
    (re.compile(r"AIza[0-9A-Za-z\-_]{35}", re.IGNORECASE), "[REDACTED_GEMINI_KEY]"),
]

STRIP_TAG_PAIRS = [
    ("think", "think"),
    ("thought", "thought"),
    ("cognitive_anatomy", "cognitive_anatomy"),
    ("cognitive-anatomy", "cognitive-anatomy"),
    ("REASONING_SCRATCHPAD", "REASONING_SCRATCHPAD"),
    ("reasoning_scratchpad", "reasoning_scratchpad"),
    ("memory-context", "memory-context"),
    ("market-memory-context", "market-memory-context"),
    ("untrusted_external_content", "untrusted_external_content"),
    ("volatile_overlay", "volatile_overlay"),
]


class StatefulStreamScrubber:
    """
    Stateful streaming text scrubber with boundary buffering.
    Safely eliminates reasoning blocks, internal metadata, and emojis/emoticons across partial stream chunks.
    """

    def __init__(
        self,
        strip_thinking: bool = True,
        strip_internal_tags: bool = True,
        redact_secrets: bool = True,
        strip_emojis: bool = True,
    ):
        self.strip_thinking = strip_thinking
        self.strip_internal_tags = strip_internal_tags
        self.redact_secrets = redact_secrets
        self.strip_emojis = strip_emojis

        self._buffer: str = ""
        self._in_think: bool = False
        self._in_internal_tag: str | None = None
        self._accumulated_thinking: list[str] = []

        # Build set of monitored tags
        self._target_tags: set[str] = set()
        if self.strip_thinking:
            self._target_tags.update(
                [
                    "think",
                    "thought",
                    "cognitive_anatomy",
                    "cognitive-anatomy",
                    "reasoning_scratchpad",
                    "reasoning-scratchpad",
                ]
            )
        if self.strip_internal_tags:
            self._target_tags.update(
                ["memory-context", "market-memory-context", "untrusted_external_content", "volatile_overlay"]
            )
        self._trailing_token_buf: str = ""

    @property
    def accumulated_thinking(self) -> str:
        """Full reasoning trace extracted from stream, suitable for DB trace storage."""
        return "".join(self._accumulated_thinking).strip()

    def process_delta(self, delta: str) -> str:
        """
        Ingest a streaming delta and return sanitized visible text.
        Buffers incomplete tags at chunk boundaries.
        """
        if not delta:
            return ""

        self._buffer += delta
        output_chunks: list[str] = []

        while self._buffer:
            if self._in_think:
                # Look for closing </think>, </thought>, </cognitive_anatomy>, or </reasoning_scratchpad>
                close_match = _CLOSE_THINK_RE.search(self._buffer)
                if close_match:
                    # Capture thinking content before close
                    self._accumulated_thinking.append(self._buffer[: close_match.start()])
                    self._buffer = self._buffer[close_match.end() :]
                    self._in_think = False
                else:
                    # Still inside thinking block; save thinking and check boundary
                    if "<" in self._buffer:
                        idx = self._buffer.rfind("<")
                        if len(self._buffer) - idx < 50:
                            self._accumulated_thinking.append(self._buffer[:idx])
                            self._buffer = self._buffer[idx:]
                        else:
                            self._accumulated_thinking.append(self._buffer)
                            self._buffer = ""
                    else:
                        self._accumulated_thinking.append(self._buffer)
                        self._buffer = ""
                    break

            elif self._in_internal_tag:
                # Look for closing internal tag
                close_match = _get_close_tag_re(self._in_internal_tag).search(self._buffer)
                if close_match:
                    self._buffer = self._buffer[close_match.end() :]
                    self._in_internal_tag = None
                else:
                    if "<" in self._buffer:
                        idx = self._buffer.rfind("<")
                        if len(self._buffer) - idx < 50:
                            self._buffer = self._buffer[idx:]
                        else:
                            self._buffer = ""
                    else:
                        self._buffer = ""
                    break

            else:
                # Outside any strip block: skip regex scan when no tag delimiter is buffered
                if "<" not in self._buffer:
                    output_chunks.append(self._buffer)
                    self._buffer = ""
                    break
                # Scan for opening tags
                match = _OPEN_TAG_RE.search(self._buffer)
                if match:
                    tag_candidate = match.group(1).lower()
                    if tag_candidate in self._target_tags:
                        # Emit text prior to tag
                        prior_text = self._buffer[: match.start()]
                        if prior_text:
                            output_chunks.append(prior_text)

                        self._buffer = self._buffer[match.end() :]
                        if tag_candidate in (
                            "think",
                            "thought",
                            "cognitive_anatomy",
                            "cognitive-anatomy",
                            "reasoning_scratchpad",
                            "reasoning-scratchpad",
                        ):
                            self._in_think = True
                        else:
                            self._in_internal_tag = tag_candidate
                        continue
                    else:
                        # Legitimate tag (or HTML/markdown), emit up to tag end
                        output_chunks.append(self._buffer[: match.end()])
                        self._buffer = self._buffer[match.end() :]
                        continue
                else:
                    # No complete opening tag found ('<' is known present in _buffer)
                    last_lt = self._buffer.rfind("<")
                    # If the '<' is near end of buffer (< 50 chars), retain for next delta
                    if len(self._buffer) - last_lt < 50:
                        output_chunks.append(self._buffer[:last_lt])
                        self._buffer = self._buffer[last_lt:]
                        break
                    # No potential tag prefix near tail, flush entire buffer
                    output_chunks.append(self._buffer)
                    self._buffer = ""
                    break

        emitted = "".join(output_chunks)
        if self.strip_emojis and emitted:
            emitted = EMOJI_PATTERN.sub("", emitted)
            emitted = ASCII_EMOTICON_PATTERN.sub("", emitted)
            emitted = _MULTI_SPACE_RE.sub(" ", emitted)

        if self.redact_secrets:
            candidate = self._trailing_token_buf + emitted
            redacted = self._apply_redactions(candidate)
            m = _INCOMPLETE_SECRET_RE.search(redacted)
            if m:
                tail = m.group(0)
                safe_text = redacted[: -len(tail)]
                self._trailing_token_buf = tail
                return safe_text
            else:
                self._trailing_token_buf = ""
                return redacted

        return emitted

    def flush(self) -> str:
        """
        Flush any remaining buffered text when stream finishes.
        """
        remaining = self._trailing_token_buf + self._buffer
        self._buffer = ""
        self._trailing_token_buf = ""
        if self._in_think or self._in_internal_tag:
            return ""
        if self.strip_emojis and remaining:
            remaining = EMOJI_PATTERN.sub("", remaining)
            remaining = ASCII_EMOTICON_PATTERN.sub("", remaining)
            remaining = _MULTI_SPACE_RE.sub(" ", remaining)
        if self.redact_secrets and remaining:
            remaining = self._apply_redactions(remaining)
        return remaining

    def _apply_redactions(self, text: str) -> str:
        res = text
        for pattern, replacement in SECRET_PATTERNS:
            res = pattern.sub(replacement, res)
        return res

    @classmethod
    def scrub_text(
        cls,
        text: str,
        strip_thinking: bool = True,
        strip_internal_tags: bool = True,
        redact_secrets: bool = True,
        strip_emojis: bool = True,
    ) -> str:
        """Convenience method to scrub a complete text string in one pass."""
        if not text:
            return ""
        scrubber = cls(
            strip_thinking=strip_thinking,
            strip_internal_tags=strip_internal_tags,
            redact_secrets=redact_secrets,
            strip_emojis=strip_emojis,
        )
        emitted = scrubber.process_delta(text)
        flushed = scrubber.flush()
        return (emitted + flushed).strip()
