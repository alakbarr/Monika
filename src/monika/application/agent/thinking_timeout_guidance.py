# ==============================================================================
# File: agent/thinking_timeout_guidance.py
# ==============================================================================

"""
Reasoning Model Timeout Diagnostic & Mitigation Guidance.
Backward-compatibility facade for monika.application.agent.harness.turn_failure_diagnostics.
"""

from __future__ import annotations

from monika.application.agent.harness.turn_failure_diagnostics import (
    ThinkingTimeoutGuidance,
    detect_thinking_timeout,
)

__all__ = [
    "ThinkingTimeoutGuidance",
    "detect_thinking_timeout",
]
