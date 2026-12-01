# ==============================================================================
# File: domain/ports/agent_chat_store_port.py
# ==============================================================================

"""
Typed Domain Persistence Port for Conversational Chat Agent (PR R3.5 Slice D3).

Defines strictly typed Protocols and immutable Domain DTOs isolating
`monika.application.agent.chat.*` from SQLAlchemy, ORM models, and WAL session
storage infrastructure.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import AsyncContextManager, Mapping, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class ChatConversationMessage:
    """Detached persisted chat conversation turn returned for chat history loading."""

    role: str
    message: str
    timestamp: Optional[datetime]


@dataclass(frozen=True)
class ChatOpenPositionSnapshot:
    """Detached open broker position snapshot for system prompt context injection."""

    symbol: str
    direction: str
    volume: float
    entry_price: float
    sl: Optional[float]
    tp: Optional[float]
    broker_ticket: Optional[int]


@dataclass(frozen=True)
class ChatOpenPaperTradeSnapshot:
    """Detached open paper trade snapshot for system prompt context injection."""

    trade_id: int
    symbol: str
    direction: str
    entry_price: float
    stop_loss: float
    take_profit: float


@dataclass(frozen=True)
class ChatRiskStateSnapshot:
    """Detached daily risk state snapshot for system prompt context injection."""

    trading_paused: bool
    daily_pnl: float
    current_drawdown: float


@dataclass(frozen=True)
class ChatUserPreferenceSnapshot:
    """Detached active operator preference record for prompt context injection."""

    category: str
    key: str
    value_json: str
    user_id: str = ""


@dataclass(frozen=True)
class SessionMessageRecord:
    """Detached durable session message stored in the canonical agent_session_messages ledger."""

    id: int
    session_id: str
    role: str
    content: str
    tool_name: Optional[str]
    created_at: Optional[datetime]


@dataclass(frozen=True)
class SessionToolDigest:
    """Detached compact factual digest of a verified tool call for cross-turn provenance."""

    tool_name: str
    summary_text: str
    is_error: bool
    created_at: float


@dataclass(frozen=True)
class SessionSearchHit:
    """Detached ranked cross-session search hit portable across PostgreSQL and SQLite."""

    session_id: str
    platform: str
    title: str
    message_id: int
    role: str
    snippet: str
    score: float
    created_at: Optional[datetime]


@dataclass(frozen=True)
class UserMemoryEntry:
    """Detached isolated user or agent curated memory note."""

    user_id: str
    category: str
    key: str
    value_json: str
    updated_at: Optional[datetime]


@dataclass(frozen=True)
class ChatClosedPaperTradeResult:
    """Outcome of closing an open paper trade, retaining opaque record handle for linked position sync."""

    trade_id: int
    symbol: str
    direction: str
    entry_price: float
    exit_price: float
    pnl_pct: float
    lots: float
    record: object


@dataclass(frozen=True)
class ChatModifiedPaperTradeResult:
    """Outcome of modifying stop-loss / take-profit levels on an open paper trade."""

    trade_id: int
    symbol: str
    stop_loss: float
    take_profit: float


@dataclass(frozen=True)
class ChatDbMutationOutcome:
    """Outcome of an admin-approved database mutation action."""

    ok: bool
    message: str


@runtime_checkable
class AgentChatStorePort(Protocol):
    """Typed persistence boundary backing `monika.application.agent.chat`."""

    def open_tx(self) -> AsyncContextManager[object]:
        """Open a managed persistence transaction scope."""
        ...

    async def commit_tx(self, *, tx: object) -> None:
        """Commit an open persistence transaction."""
        ...

    async def rollback_tx(self, *, tx: object) -> None:
        """Roll back an open persistence transaction."""
        ...

    async def save_conversation_message(
        self,
        *,
        tx: object,
        user_id: str,
        role: str,
        message: str,
    ) -> None:
        """Persist a single conversational turn for `user_id`."""
        ...

    async def list_recent_conversation_messages(
        self,
        *,
        tx: object,
        user_id: str,
        limit: int,
    ) -> list[ChatConversationMessage]:
        """Return newest-first conversation messages for `user_id` bounded by `limit`."""
        ...

    async def purge_conversation_messages(
        self,
        *,
        tx: object,
        user_id: str,
    ) -> int:
        """Delete all persisted conversation messages for `user_id` and return deleted row count."""
        ...

    async def mark_session_wal_closed(
        self,
        *,
        user_id: str,
        reason: str = "user_reset",
    ) -> None:
        """Mark the WAL lifecycle session closed for `user_id` when WAL storage is active."""
        ...

    async def upsert_pending_action(
        self,
        *,
        tx: object,
        action_id: str,
        payload_json: str,
        description: str,
    ) -> None:
        """Persist or update a pending operator confirmation action."""
        ...

    async def delete_pending_action(
        self,
        *,
        tx: object,
        action_id: str,
    ) -> int:
        """Atomically delete a persisted pending action and return deleted row count."""
        ...

    async def get_pending_action_payload(
        self,
        *,
        tx: object,
        action_id: str,
    ) -> Optional[str]:
        """Fetch serialized JSON payload for a persisted pending action, if present."""
        ...

    async def log_activity(
        self,
        *,
        tx: object,
        category: str,
        description: str,
        actor: str,
        commit: bool = True,
    ) -> None:
        """Persist an operator/agent activity audit entry."""
        ...

    async def create_manual_order_analysis(
        self,
        *,
        tx: object,
        symbol: str,
        direction: str,
        generated_at: datetime,
        confidence: float,
        entry_zone_json: str,
        stop_loss: Optional[float],
        take_profit: Optional[float],
        rationale: str,
        reevaluation_trigger_json: str,
    ) -> object:
        """Create and flush a manual order analysis record linked to the latest brief, returning opaque record handle."""
        ...

    async def close_open_paper_trade(
        self,
        *,
        tx: object,
        trade_id: Optional[int],
        symbol: Optional[str],
        closed_at: datetime,
        exit_reason: str = "manual_chat_close",
    ) -> Optional[ChatClosedPaperTradeResult]:
        """Locate and mark an open paper trade closed (uncommitted so caller may sync linked positions)."""
        ...

    async def modify_open_paper_trade_sl_tp(
        self,
        *,
        tx: object,
        trade_id: Optional[int],
        symbol: Optional[str],
        stop_loss: Optional[float],
        take_profit: Optional[float],
    ) -> Optional[ChatModifiedPaperTradeResult]:
        """Locate and update SL/TP on an open paper trade and commit."""
        ...

    async def cancel_trade_trigger(
        self,
        *,
        tx: object,
        trigger_id: int,
    ) -> Optional[int]:
        """Mark a trade trigger cancelled and return its ID, or None if not found."""
        ...

    async def upsert_system_config_value(
        self,
        *,
        tx: object,
        key: str,
        value: str,
    ) -> None:
        """Insert or update a runtime system configuration value and commit."""
        ...

    async def upsert_user_preference(
        self,
        *,
        tx: object,
        user_id: str,
        category: str,
        key: str,
        value_json: str,
    ) -> None:
        """Insert or update an active operator preference record and commit."""
        ...

    async def get_position_entry_price_by_ticket(
        self,
        *,
        tx: object,
        broker_ticket: int,
    ) -> Optional[float]:
        """Look up the entry price of a persisted position by broker ticket number."""
        ...

    async def execute_admin_table_mutation(
        self,
        *,
        tx: object,
        table_name: str,
        operation: str,
        target_id: object,
        data: Mapping[str, object],
        admin_user_id: str,
        model_cls: object,
    ) -> ChatDbMutationOutcome:
        """Execute an audited insert/update/delete against a validated table model."""
        ...

    async def list_open_positions(self, *, tx: object) -> list[ChatOpenPositionSnapshot]:
        """Return all open broker positions for prompt context injection."""
        ...

    async def list_open_paper_trades(self, *, tx: object) -> list[ChatOpenPaperTradeSnapshot]:
        """Return all open paper trades for prompt context injection."""
        ...

    async def count_pending_triggers(self, *, tx: object) -> int:
        """Count currently pending market triggers."""
        ...

    async def get_latest_risk_state_since(
        self,
        *,
        tx: object,
        since: datetime,
    ) -> Optional[ChatRiskStateSnapshot]:
        """Return the most recent risk state record at or after `since`."""
        ...

    async def list_active_user_preferences(
        self,
        *,
        tx: object,
        user_id: Optional[str] = None,
        categories: Optional[tuple[str, ...]] = None,
    ) -> list[ChatUserPreferenceSnapshot]:
        """Return active operator preferences scoped by user_id and categories, excluding chart_workspace."""
        ...

    async def delete_user_preference(
        self,
        *,
        tx: object,
        user_id: str,
        category: str,
        key: str,
    ) -> bool:
        """Delete or deactivate a user preference record and return True if removed."""
        ...

    async def ensure_agent_session(
        self,
        *,
        tx: object,
        session_id: str,
        user_id: str,
        platform: str = "telegram",
        title: Optional[str] = None,
    ) -> None:
        """Ensure parent agent_sessions record exists before child writes."""
        ...

    async def append_session_message(
        self,
        *,
        tx: object,
        session_id: str,
        user_id: str,
        role: str,
        content: str,
        platform: str = "telegram",
        tool_name: Optional[str] = None,
        metadata_json: Optional[str] = None,
    ) -> int:
        """Append a redacted turn message into agent_session_messages and return its ID."""
        ...

    async def record_session_tool_digest(
        self,
        *,
        tx: object,
        session_id: str,
        turn_ordinal: int,
        tool_name: str,
        arguments_json: Optional[str],
        output_text: str,
        is_error: bool = False,
        has_side_effects: bool = False,
    ) -> None:
        """Record a compact factual tool digest into session_tool_records."""
        ...

    async def list_session_messages(
        self,
        *,
        tx: object,
        session_id: str,
        limit: int,
        include_tool_digests: bool = True,
    ) -> list[SessionMessageRecord]:
        """Return newest-first active messages from agent_session_messages."""
        ...

    async def list_session_tool_digests(
        self,
        *,
        tx: object,
        session_id: str,
        limit: int = 8,
    ) -> list[SessionToolDigest]:
        """Return newest-first tool digests for a session."""
        ...

    async def search_sessions(
        self,
        *,
        tx: object,
        user_id: Optional[str] = None,
        query: Optional[str] = None,
        session_id: Optional[str] = None,
        around_message_id: Optional[int] = None,
        after: Optional[datetime] = None,
        before: Optional[datetime] = None,
        limit: int = 10,
    ) -> list[SessionSearchHit]:
        """Portable search across agent_session_messages and legacy telegram_conversations."""
        ...

    async def save_deep_research_intel(
        self,
        *,
        tx: object,
        user_id: str,
        title: str,
        summary: str,
        full_content: str,
        expires_at: datetime,
    ) -> Optional[int]:
        """Persist synthesized deep-research intelligence and return its record ID."""
        ...


__all__ = [
    "AgentChatStorePort",
    "ChatClosedPaperTradeResult",
    "ChatConversationMessage",
    "ChatDbMutationOutcome",
    "ChatModifiedPaperTradeResult",
    "ChatOpenPaperTradeSnapshot",
    "ChatOpenPositionSnapshot",
    "ChatRiskStateSnapshot",
    "ChatUserPreferenceSnapshot",
    "SessionMessageRecord",
    "SessionSearchHit",
    "SessionToolDigest",
    "UserMemoryEntry",
]
