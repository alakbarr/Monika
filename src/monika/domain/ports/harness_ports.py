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
