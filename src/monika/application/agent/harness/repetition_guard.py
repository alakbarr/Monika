# ==============================================================================
# File: analysis/harness/repetition_guard.py
# Description: Degenerate Repetition Loop Guard for Assistant Text Generation
# ==============================================================================

"""
Monitors assistant text generation for degenerate repetition loops.
Detects when a model becomes stuck repeating identical sentence or paragraph fragments
(common in quant reasoning models when context limits or hallucination thresholds are reached).
"""

import logging
from typing import Optional, Tuple

from monika.application.agent.repetition_guard import (
    REPETITION_LOOP_INTERRUPTED,
    _line_repetition_dominated,
    is_repetition_dominated,
    is_runaway_repetition,
    sanitize_repetition_in_transcript,
)

__all__ = [
    "REPETITION_LOOP_INTERRUPTED",
    "detect_text_repetition",
    "is_repetition_dominated",
    "is_runaway_repetition",
    "sanitize_repetition_in_transcript",
]

logger = logging.getLogger("TradingAgent.Harness.RepetitionGuard")


def _is_structural_markdown_line(fragment: str) -> bool:
    stripped = fragment.strip()
    if not stripped:
        return True
    # Ignore pure table dividers or horizontal rules (e.g., |---|---|)
    return bool(set(stripped) <= {"|", "-", ":", " ", "+", "=", "_"})


def detect_text_repetition(
    text: str,
    min_phrase_len: int = 60,
    min_repeats: int = 3,
    dominance_ratio: float = 0.50,
) -> Tuple[bool, Optional[str]]:
    """
    Detect degenerate repeating phrases in model output.
    Delegates structural/multi-line runaway checks to `agent.repetition_guard` to prevent
    false positives on formatted Markdown/SQL tables while catching custom short loops.
    """
    if not text or len(text) < min_phrase_len * min_repeats:
        return False, None

    if min_phrase_len >= 60:
        if is_runaway_repetition(text):
            first_sample = next((ln.strip()[:80] for ln in text.splitlines() if ln.strip()), text[:80])
            logger.warning(f"[RepetitionGuard] Runaway repetition detected by canonical guard: '{first_sample}'")
            return True, first_sample
        if "\n" in text and text.count("\n") >= 4 and not _line_repetition_dominated(text, len(text)):
            return False, None

    text_len = len(text)
    max_scan_len = min(300, text_len // min_repeats)

    for win_len in range(min_phrase_len, max_scan_len + 1, 20):
        for start_idx in range(0, min(text_len - win_len, 500), 40):
            candidate = text[start_idx : start_idx + win_len]
            clean_cand = candidate.strip()
            if len(clean_cand) < min_phrase_len or _is_structural_markdown_line(clean_cand):
                continue

            count = text.count(clean_cand)
            if count >= min_repeats:
                covered_chars = count * len(clean_cand)
                if (covered_chars / text_len) >= dominance_ratio:
                    snippet = clean_cand[:80] + ("..." if len(clean_cand) > 80 else "")
                    logger.warning(
                        f"[RepetitionGuard] Degenerate loop detected! Phrase ({len(clean_cand)} chars) "
                        f"repeated {count}x, dominating {covered_chars / text_len:.1%} of response: '{snippet}'"
                    )
                    return True, snippet

    return False, None
