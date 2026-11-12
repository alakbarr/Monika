# ==============================================================================
# Package: monika.application.analysis.tools.handlers
# File: interactive_question.py
# ==============================================================================

"""
Structured Disambiguation and Clarification Tool Handler (ask_question).
Provides:
- Multiple-choice question presentation with recommended answers.
- Format standardization for CLI, Telegram, and Dashboard.
- Structured response capturing user selection or fallback default.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List

logger = logging.getLogger("Monika.Application.Analysis.InteractiveQuestion")


async def handle_ask_question(
    questions: List[Dict[str, Any]],
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Handle structured multi-choice question emission.
    """
    if not questions:
        return {"status": "error", "message": "At least one question is required."}

    formatted_questions = []
    for q in questions[:4]:  # Bounded to maximum 4 questions
        q_text = str(q.get("question", "")).strip()
        opts = [str(o).strip() for o in q.get("options", [])][:6]  # Bounded to 6 options
        is_multi = bool(q.get("is_multi_select", False))

        recommended = None
        for o in opts:
            if "(recommended)" in o.lower():
                recommended = o
                break
        if not recommended and opts:
            recommended = opts[0]

        formatted_questions.append(
            {
                "question": q_text,
                "options": opts,
                "recommended": recommended,
                "is_multi_select": is_multi,
            }
        )

    logger.info(f"[InteractiveQuestion] Emitted {len(formatted_questions)} structured question(s).")
    return {
        "status": "awaiting_user_selection",
        "question_count": len(formatted_questions),
        "questions": formatted_questions,
        "summary": "\n".join(f"- {q['question']}" for q in formatted_questions),
    }
