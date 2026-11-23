# ==============================================================================
# File: infrastructure/adapters/tool_submission_runtime_adapter.py
# ==============================================================================

"""
Concrete Infrastructure Adapter for ToolSubmissionRuntimePort (PR R3.4 Slice B).
"""

from __future__ import annotations

from typing import Any, Mapping, Optional

from monika.domain.ports.tool_submission_runtime_port import ToolSubmissionRuntimePort
from monika.infrastructure.llm import tool_condenser as tool_condenser_mod


class InfrastructureToolSubmissionRuntimeAdapter(ToolSubmissionRuntimePort):
    """Concrete runtime adapter delegating tool observation condensation to ToolObservationCondenser."""

    async def condense_tool_observation(
        self,
        *,
        tool_name: str,
        tool_output: object,
        tx: object,
        symbol: Optional[str],
        settings: Mapping[str, object],
    ) -> object:
        if not isinstance(tool_output, (str, dict, list)):
            return tool_output
        cfg = settings if isinstance(settings, dict) else dict(settings)
        session: Any = tx
        condenser = tool_condenser_mod.ToolObservationCondenser(cfg)
        return await condenser.condense_observation(
            tool_name=tool_name,
            tool_output=tool_output,
            session=session,
            symbol=symbol,
        )


__all__ = ["InfrastructureToolSubmissionRuntimeAdapter"]
