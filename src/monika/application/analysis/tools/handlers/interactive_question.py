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
- Bounded 24/7 memory queues (max 64 in-flight questions).
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import logging
import uuid
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, Field

from monika.application.analysis.tools.unified_registry import ToolCapability, unified_tool_registry
from monika.core.container import (
    ContainerSingletonMeta,
    clear_container_singleton,
    resolve_container_singleton,
)

logger = logging.getLogger("Monika.Application.Analysis.InteractiveQuestion")


class SingleQuestionSpec(BaseModel):
    question: str = Field(..., description="The disambiguation question to present.")
    options: List[str] = Field(..., description="List of options without numbering.")
    is_multi_select: bool = Field(False, description="Whether multiple options can be chosen.")


class AskQuestionInput(BaseModel):
    questions: List[SingleQuestionSpec] = Field(
        ..., description="List of structured multiple-choice questions to ask the operator."
    )


class TimedQuestionWait:
    """Bounded async waiter unifying CLI, Telegram, and Dashboard answers for ask_question."""

    def __init__(self, max_queue_size: int = 64) -> None:
        self.max_queue_size = max_queue_size
        self._events: OrderedDict[str, asyncio.Event] = OrderedDict()
        self._answers: OrderedDict[str, Any] = OrderedDict()

    def register(self, question_id: str) -> asyncio.Event:
        # Enforce bounded capacity: prune oldest unresolved events
        while len(self._events) >= self.max_queue_size:
            oldest_id, old_ev = self._events.popitem(last=False)
            self._answers.pop(oldest_id, None)
            if not old_ev.is_set():
                old_ev.set()  # release any hanging awaiters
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


class InteractiveQuestionHub(metaclass=ContainerSingletonMeta):
    """Singleton coordinator managing human-in-the-loop disambiguation interactions."""

    _singleton_key = "singleton:interactive_question_hub"

    def __init__(self, waiter: Optional[TimedQuestionWait] = None) -> None:
        self.waiter = waiter or get_timed_question_wait()

    @classmethod
    def get_instance(cls) -> InteractiveQuestionHub:
        return resolve_container_singleton(cls._singleton_key, cls)

    @classmethod
    def reset(cls) -> None:
        clear_container_singleton(cls._singleton_key)
        clear_container_singleton("singleton:timed_question_wait")

    def submit_answer(self, question_id: str, answer: Any) -> bool:
        return self.waiter.resolve_answer(question_id, answer)


def get_timed_question_wait() -> TimedQuestionWait:
    """Return the shared TimedQuestionWait coordinator."""
    return resolve_container_singleton("singleton:timed_question_wait", TimedQuestionWait)


@unified_tool_registry.register(
    name="ask_question",
    aliases=["ask_clarification", "interactive_question"],
    category="INTERACTIVE",
    input_model=AskQuestionInput,
    capability=ToolCapability.READ,
    parallel_safe=False,
)
async def handle_ask_question(
    params: Optional[Any] = None,
    context: Optional[Any] = None,
    **kwargs: Any,
) -> Dict[str, Any]:
    """
    Handle structured multi-choice question emission.
    """
    raw_questions: List[Any] = []
    if isinstance(params, AskQuestionInput):
        raw_questions = params.questions
    elif isinstance(params, list):
        raw_questions = params
    elif isinstance(params, dict):
        raw_questions = params.get("questions") or [params]
    elif kwargs.get("questions"):
        raw_questions = kwargs["questions"]
    elif kwargs.get("questions_list"):
        raw_questions = kwargs["questions_list"]
    elif "question" in kwargs:
        raw_questions = [
            {
                "question": kwargs["question"],
                "options": kwargs.get("options", []),
                "is_multi_select": kwargs.get("is_multi_select", False),
            }
        ]

    if not raw_questions:
        return {"status": "error", "message": "At least one question is required."}

    formatted_questions = []
    for q in raw_questions[:4]:  # Bounded to maximum 4 questions
        if isinstance(q, BaseModel):
            q_dict = q.model_dump()
        elif isinstance(q, dict):
            q_dict = q
        else:
            continue
        q_text = str(q_dict.get("question", "")).strip()
        opts = [str(o).strip() for o in q_dict.get("options", [])][:6]  # Bounded to 6 options
        is_multi = bool(q_dict.get("is_multi_select", False))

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
        waiter: TimedQuestionWait = kwargs.get("waiter") or get_timed_question_wait()
        default_ans = formatted_questions[0]["recommended"] if formatted_questions else None
        answered, selected = await waiter.await_answer(
            question_id, timeout_seconds=float(wait_timeout), fallback=default_ans
        )
        payload["answered"] = answered
        payload["selected_answer"] = selected
        payload["status"] = "answered" if answered else "timed_out_default"
    return payload
