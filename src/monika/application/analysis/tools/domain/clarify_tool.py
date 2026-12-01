# ==============================================================================
# File: analysis/tools/domain/clarify_tool.py
# ==============================================================================

"""
Interactive Clarification Tool.
Institutional-grade engine turn protection architecture.

Enables Monika to ask structured, multi-choice clarification questions to the user
whenever high ambiguity or significant trading risks are encountered.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import unified_tool_registry

logger = logging.getLogger("TradingAgent.Tools.Clarify")


class ClarifyInput(BaseModel):
    """Schema for asking the user clarifying questions."""

    question: str = Field(..., description="The primary question or ambiguity that requires user confirmation.")
    options: List[str] = Field(
        default_factory=list, description="List of suggested options or choices for the user to pick from."
    )
    default_choice: Optional[str] = Field(
        None, description="Recommended or default choice if the user confirms without specifying."
    )
    urgency: str = Field("medium", description="Urgency level: 'low', 'medium', 'high', or 'critical'.")


@unified_tool_registry.register(
    name="clarify_with_user",
    category="INTERACTIVE",
    input_model=ClarifyInput,
)
async def handle_clarify_with_user(
    params: ClarifyInput,
    context: Optional[Any] = None,
) -> str:
    """
    Format and emit clarification request to user interface (Telegram/CLI) using interactive question hub.
    """
    from monika.application.analysis.tools.handlers.interactive_question import handle_ask_question

    options = [str(o).strip() for o in (params.options or []) if str(o).strip()]
    if params.default_choice:
        default_clean = str(params.default_choice).strip()
        recommended_opt = (
            default_clean if "(recommended)" in default_clean.lower() else f"(Recommended) {default_clean}"
        )
        options = [o for o in options if o.lower() != default_clean.lower() and o.lower() != recommended_opt.lower()]
        options.insert(0, recommended_opt)
    elif options and not any("(recommended)" in o.lower() for o in options):
        options[0] = f"(Recommended) {options[0]}"
    elif not options:
        options = ["(Recommended) Yes", "No"]

    res = await handle_ask_question(
        questions=[
            {
                "question": params.question,
                "options": options,
                "is_multi_select": False,
            }
        ],
        context=context,
    )
    output = {
        "type": "clarification_request",
        "question": params.question,
        "options": options,
        "default_choice": options[0],
        "urgency": params.urgency,
        "status": "awaiting_user_response",
        "turn_action": "present_to_user_and_stop",
        "hub_response": res,
    }
    logger.info(f"[ClarifyTool] Emitted clarification request: {params.question}")
    return json.dumps(output, indent=2)
