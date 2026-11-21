# ==============================================================================
# File: interfaces/dashboard/schemas/memory.py
# Description: Memory Vault, Reflections, Lessons & Playbooks Schemas
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import BaseSchema


class DecisionReflectionItem(BaseSchema):
    id: int
    symbol: str
    decision: str
    confidence: float = 0.0
    confluence_score: Optional[float] = None
    rationale_summary: Optional[str] = None
    outcome_pnl_usd: Optional[float] = None
    holding_hours: Optional[float] = None
    exit_reason: Optional[str] = None
    was_profitable: Optional[bool] = None
    reflection_text: Optional[str] = None
    next_trade_adjustment: Optional[str] = None
    specific_lesson: Optional[str] = None
    lesson_tags: Optional[str] = None
    alpha_return: Optional[float] = None
    process_was_sound: Optional[bool] = None
    outcome_process_classification: Optional[str] = None
    macro_thesis_correct: Optional[bool] = None
    debate_verdict: Optional[str] = None
    debate_summary: Optional[str] = None
    is_paper_whatif: bool = False
    whatif_reason: Optional[str] = None


class CandidateLessonItem(BaseSchema):
    id: int
    symbol: str
    lesson_text: str
    status: str
    proposed_at: Optional[str] = None
    evaluated_trades_count: int = 0
    win_rate_delta: float = 0.0
    sharpe_delta: float = 0.0
    promoted_at: Optional[str] = None
    rejection_reason: Optional[str] = None
    condition_tags: Optional[str] = None


class PlaybookRuleItem(BaseSchema):
    id: int
    rule_hash: str
    symbol: str
    rule_text: str
    status: str
    times_triggered: int = 0
    wins_count: int = 0
    losses_count: int = 0
    total_pnl: float = 0.0
    win_rate: float = 0.0
    last_triggered_at: Optional[str] = None
    promoted_at: Optional[str] = None
    deprecated_at: Optional[str] = None
    deprecation_reason: Optional[str] = None


class MemorySearchResponse(BaseSchema):
    query: str
    total_matches: int = 0
    reflections: List[Dict[str, Any]] = Field(default_factory=list)
    lessons: List[Dict[str, Any]] = Field(default_factory=list)


class PlaybookHistoryEntry(BaseSchema):
    timestamp: str
    action: str
    playbook_name: str
    sha256_hash: str
    reason: str
    author: str


class PlaybookRollbackResponse(BaseSchema):
    status: str
    message: str
    target_hash: Optional[str] = None
