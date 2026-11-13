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

import asyncio
import logging
import uuid
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("Monika.Application.Analysis.InteractiveQuestion")


class TimedQuestionWait:
    """Bounded async waiter unifying CLI, Telegram, and Dashboard answers for ask_question."""

    def __init__(self) -> None:
        self._events: Dict[str, asyncio.Event] = {}
        self._answers: Dict[str, Any] = {}

    def register(self, question_id: str) -> asyncio.Event:
        ev = asyncio.Event()
        self._events[question_id] = ev
        return ev

    def resolve_answer(self, question_id: str, answer: Any) -> bool:
        ev = self._events.get(question_id)
        if ev is None:
            return False
        self._answers[question_id] = answer
        ev.set()
        return True

    async def await_answer(
        self,
        question_id: str,
        timeout_seconds: float = 60.0,
        fallback: Any = None,
    ) -> Tuple[bool, Any]:
        ev = self._events.get(question_id) or self.register(question_id)
        try:
            await asyncio.wait_for(ev.wait(), timeout=max(0.01, float(timeout_seconds)))
            return True, self._answers.pop(question_id, fallback)
        except asyncio.TimeoutError:
            self._answers.pop(question_id, None)
            return False, fallback
        finally:
            self._events.pop(question_id, None)


_GLOBAL_QUESTION_WAIT = TimedQuestionWait()


def get_timed_question_wait() -> TimedQuestionWait:
    """Return the shared TimedQuestionWait coordinator."""
    return _GLOBAL_QUESTION_WAIT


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

    question_id = str(kwargs.get("question_id") or f"q_{uuid.uuid4().hex[:10]}")
    logger.info(f"[InteractiveQuestion] Emitted {len(formatted_questions)} structured question(s) [{question_id}].")
    payload: Dict[str, Any] = {
        "question_id": question_id,
        "status": "awaiting_user_selection",
        "question_count": len(formatted_questions),
        "questions": formatted_questions,
        "summary": "\n".join(f"- {q['question']}" for q in formatted_questions),
    }
    wait_timeout = kwargs.get("wait_timeout_seconds")
    if wait_timeout is not None:
        waiter: TimedQuestionWait = kwargs.get("waiter") or _GLOBAL_QUESTION_WAIT
        default_ans = formatted_questions[0]["recommended"] if formatted_questions else None
        answered, selected = await waiter.await_answer(
            question_id, timeout_seconds=float(wait_timeout), fallback=default_ans
        )
        payload["answered"] = answered
        payload["selected_answer"] = selected
        payload["status"] = "answered" if answered else "timed_out_default"
    return payload
