# ==============================================================================
# File: agent/moa_alternation.py
# ==============================================================================

"""
Reactive same-role message alternation merger for MoA and multi-turn LLM requests.
Backward-compatibility facade for monika.application.agent.harness.message_repair.
"""

from __future__ import annotations

from monika.application.agent.harness.message_repair import (
    destination_key,
    is_role_alternation_rejection,
    merge_same_role_messages,
    repair_alternating_messages,
)

__all__ = [
    "destination_key",
    "is_role_alternation_rejection",
    "merge_same_role_messages",
    "repair_alternating_messages",
]
