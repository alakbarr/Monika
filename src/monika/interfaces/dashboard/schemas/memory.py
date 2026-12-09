# ==============================================================================
# File: interfaces/dashboard/schemas/memory.py
# Description: Memory Vault, Reflections, Lessons & Playbooks Schemas
# ==============================================================================

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import Field

from monika.interfaces.dashboard.schemas.system import BaseSchema, ResponseSchema


class DecisionReflectionItem(ResponseSchema):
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


class CandidateLessonItem(ResponseSchema):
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


class PlaybookRuleItem(ResponseSchema):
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


class MemorySearchResponse(ResponseSchema):
    query: str
    total_matches: int = 0
    reflections: List[Dict[str, Any]] = Field(default_factory=list)
    lessons: List[Dict[str, Any]] = Field(default_factory=list)


class PlaybookHistoryEntry(ResponseSchema):
    timestamp: str
    action: str
    playbook_name: str
    sha256_hash: str
    reason: str
    author: str


class PlaybookRollbackResponse(ResponseSchema):
    status: str
    message: str
    target_hash: Optional[str] = None


class AgentMemoryItem(ResponseSchema):
    id: int
    agent_id: str
    category: str = "general"
    key: str
    value: str
    source: str = "user"
    confidence: float = 1.0
    is_active: bool = True
    created_at: Optional[str] = None
    updated_at: Optional[str] = None


class AgentMemoriesResponse(ResponseSchema):
    agent_id: str
    count: int = 0
    memories: List[AgentMemoryItem] = Field(default_factory=list)


class AgentMemoryUpsertRequest(BaseSchema):
    category: str = Field(default="general", min_length=1, max_length=64)
    key: str = Field(..., min_length=1, max_length=128)
    value: str = Field(..., min_length=1, max_length=4000)
    source: str = Field(default="user", max_length=32)
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    is_active: bool = True


class AgentMemoryUpdateRequest(BaseSchema):
    category: Optional[str] = Field(default=None, min_length=1, max_length=64)
    key: Optional[str] = Field(default=None, min_length=1, max_length=128)
    value: Optional[str] = Field(default=None, min_length=1, max_length=4000)
    confidence: Optional[float] = Field(default=None, ge=0.0, le=1.0)
    is_active: Optional[bool] = None


class AgentMemoryMutationResponse(ResponseSchema):
    status: str = "success"
    agent_id: str
    memory_id: Optional[int] = None
    memory: Optional[AgentMemoryItem] = None
    message: str = ""


class CoreMemoryDocument(ResponseSchema):
    filename: str
    read_only: bool = True
    exists: bool = False
    content: str = ""


class MarketChronicleLayerItem(ResponseSchema):
    id: int
    category: str = "macro"
    title: str
    summary: str = ""
    currencies_affected: Optional[str] = None
    severity: str = "medium"
    is_ongoing: bool = True
    created_at: Optional[str] = None


class CoreMemoryLayersResponse(ResponseSchema):
    trading_soul: CoreMemoryDocument
    macro_reality: CoreMemoryDocument
    market_chronicle: List[MarketChronicleLayerItem] = Field(default_factory=list)
