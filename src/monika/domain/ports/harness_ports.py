"""Domain-level Protocol ports for cross-layer dependency inversion."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class RiskStateQueryPort(Protocol):
    """Port for querying latest persisted portfolio risk state without importing ORM/DB layers."""

    async def get_latest_risk_state(self, account_id: str | None = None) -> dict[str, Any] | None: ...


@runtime_checkable
class ApprovalHubPort(Protocol):
    """Port for requesting and awaiting human-in-the-loop approval."""

    def request_approval(
        self,
        action_type: str,
        level: int,
        description: str,
        details: dict[str, Any] | None = None,
        ttl_seconds: float | None = None,
    ) -> Any: ...

    async def await_decision(self, token: str, timeout_seconds: float | None = None) -> tuple[bool, str]: ...


@runtime_checkable
class ToolDispatchPort(Protocol):
    """Port for dispatching tool calls from orchestrators or adapters."""

    async def dispatch_tool(
        self,
        tool_name: str,
        arguments: dict[str, Any],
        context: dict[str, Any] | None = None,
    ) -> Any: ...


@runtime_checkable
class TelemetryMetricsPort(Protocol):
    """Port for recording P50/P90/P99 latency, token usage, cost, and execution metrics."""

    def record_turn_latency(self, turn_id: str, duration_ms: float, stage_name: str = "") -> None: ...

    def record_token_usage(self, model: str, input_tokens: int, output_tokens: int, cost_usd: float = 0.0) -> None: ...

    def get_latency_percentiles(self, stage_name: str = "") -> dict[str, float]: ...


@runtime_checkable
class ConversationRepositoryPort(Protocol):
    """Port for session surface events and journal persistence."""

    async def append_event(self, session_id: str, event_data: dict[str, Any]) -> int: ...

    async def get_events_since(self, session_id: str, since_seq: int = 0) -> list[dict[str, Any]]: ...

    async def get_session_history(self, session_id: str, limit: int = 100) -> list[dict[str, Any]]: ...


@runtime_checkable
class TradingStateRepositoryPort(Protocol):
    """Port for LangGraph TradingState persistence across workflow turns."""

    async def save_state(self, session_id: str, state: dict[str, Any]) -> None: ...

    async def load_state(self, session_id: str) -> dict[str, Any] | None: ...
