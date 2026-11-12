# ==============================================================================
# File: analysis/tools/domain/deliverables_tool.py
# ==============================================================================

"""
Deliverables Domain Tool Wrapper.
Re-exports present_deliverables tool from application.agent.harness.turn_deliverables.
"""

from __future__ import annotations

from monika.application.agent.harness.turn_deliverables import (
    PresentDeliverablesInput,
    handle_present_deliverables,
)

__all__ = [
    "PresentDeliverablesInput",
    "handle_present_deliverables",
]
