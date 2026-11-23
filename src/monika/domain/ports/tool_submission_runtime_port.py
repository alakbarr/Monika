# ==============================================================================
# File: domain/ports/tool_submission_runtime_port.py
# ==============================================================================

"""
Typed Domain Runtime Port for ToolExecutor Post-Processing
(PR R3.4 Slice B).

Encapsulates genuine stateful/I/O LLM runtime boundaries needed by ToolExecutor
(persistence-backed ToolObservationCondenser spill condensation) while pure
stateless prompt/compression/dedup/validator utilities live in `monika.core.llm`
and `monika.domain.market.feed_validators`.
"""

from __future__ import annotations

from typing import Mapping, Optional, Protocol, runtime_checkable


@runtime_checkable
class ToolSubmissionRuntimePort(Protocol):
    """Typed runtime port for ToolExecutor observation condensation."""

    async def condense_tool_observation(
        self,
        *,
        tool_name: str,
        tool_output: object,
        tx: object,
        symbol: Optional[str],
        settings: Mapping[str, object],
    ) -> object:
        """Condense a bulky tool output with optional persistence-backed spilling."""
        ...


__all__ = ["ToolSubmissionRuntimePort"]
