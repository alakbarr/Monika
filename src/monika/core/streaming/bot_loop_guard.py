# ==============================================================================
# File: core/streaming/bot_loop_guard.py
# Description: Hardened Omnichannel Bot Ping-Pong Loop Guard & Echo Breaker
# ==============================================================================

from __future__ import annotations

import difflib
import hashlib
import logging
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Deque, Optional, Tuple

logger = logging.getLogger("TradingAgent.Core.BotLoopGuard")

MAX_MESSAGES_WINDOW = 5
WINDOW_SECONDS = 4.0
SIMILARITY_THRESHOLD = 0.85
MAX_TRACKED_CONVERSATIONS = 1024

_EMERGENCY_BYPASS_PREFIXES = (
    "/kill",
    "/emergency",
    "/pause",
    "/closeall",
    "/interrupt",
)


@dataclass(frozen=True)
class MessageFingerprint:
    hash_str: str
    timestamp: float
    text_preview: str


class BotLoopGuard:
    """
    Monitors incoming message cadence and similarity using monotonic clocks,
    deterministic BLAKE2b digests, and bounded LRU conversation tracking.
    Safety/emergency commands ALWAYS bypass the guard.
    """

    def __init__(
        self,
        window_seconds: float = WINDOW_SECONDS,
        max_messages: int = MAX_MESSAGES_WINDOW,
        similarity_threshold: float = SIMILARITY_THRESHOLD,
        max_conversations: int = MAX_TRACKED_CONVERSATIONS,
    ) -> None:
        self.window_seconds = float(window_seconds)
        self.max_messages = int(max_messages)
        self.similarity_threshold = float(similarity_threshold)
        self.max_conversations = max(1, int(max_conversations))
        self._history: OrderedDict[str, Deque[MessageFingerprint]] = OrderedDict()

    @staticmethod
    def _is_emergency_bypass(text_clean: str) -> bool:
        cmd_token = text_clean.split(None, 1)[0].split("@", 1)[0] if text_clean else ""
        return cmd_token in _EMERGENCY_BYPASS_PREFIXES

    def check_and_record(
        self,
        platform: str,
        chat_id: str,
        sender_id: str,
        text: str,
    ) -> Tuple[bool, Optional[str]]:
        """Evaluate whether an incoming message is part of an automated loop."""
        if not text or not text.strip():
            return True, None

        text_clean = text.strip().lower()
        if self._is_emergency_bypass(text_clean):
            return True, None

        lower_raw = text.lower()
        if "[monika_echo]" in lower_raw or "x-bot-loop-prevent: true" in lower_raw:
            return False, "Bot echo header detected in message body."

        key = f"{platform.lower()}:{chat_id}"
        now = time.monotonic()
        msg_hash = hashlib.blake2b(text_clean.encode("utf-8"), digest_size=16).hexdigest()

        if key in self._history:
            self._history.move_to_end(key)
        else:
            while len(self._history) >= self.max_conversations:
                self._history.popitem(last=False)
            self._history[key] = deque(maxlen=max(2, self.max_messages * 2))

        history = self._history[key]

        while history and (now - history[0].timestamp) > self.window_seconds:
            history.popleft()

        identical_count = sum(1 for item in history if item.hash_str == msg_hash)
        if identical_count >= 2:
            reason = f"Bot loop detected: {identical_count + 1} identical messages within {self.window_seconds}s."
            logger.warning("[BotLoopGuard] Blocked message from '%s' on '%s': %s", sender_id, key, reason)
            return False, reason

        if len(history) >= self.max_messages:
            similar_count = 0
            for item in history:
                ratio = difflib.SequenceMatcher(None, text_clean[:240], item.text_preview).ratio()
                if ratio >= self.similarity_threshold:
                    similar_count += 1
            if similar_count >= 3:
                reason = (
                    f"Bot ping-pong storm detected: {similar_count} highly similar messages in {self.window_seconds}s."
                )
                logger.warning("[BotLoopGuard] Blocked message from '%s' on '%s': %s", sender_id, key, reason)
                return False, reason

        history.append(
            MessageFingerprint(
                hash_str=msg_hash,
                timestamp=now,
                text_preview=text_clean[:240],
            )
        )
        return True, None


__all__ = [
    "BotLoopGuard",
    "MAX_MESSAGES_WINDOW",
    "MAX_TRACKED_CONVERSATIONS",
    "MessageFingerprint",
    "SIMILARITY_THRESHOLD",
    "WINDOW_SECONDS",
]
