"""Domain/Application interface ports for presentation boundary inversion."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class TelegramBotPort(Protocol):
    """Port contract for Telegram bot interface injected into the orchestrator."""

    _activity_log: Any
    task_registry: Any

    async def start(self) -> None: ...

    async def stop(self) -> None: ...


@runtime_checkable
class DashboardServerPort(Protocol):
    """Port contract for Dashboard server runner injected into the orchestrator."""

    async def __call__(self, agent: Any) -> None: ...
