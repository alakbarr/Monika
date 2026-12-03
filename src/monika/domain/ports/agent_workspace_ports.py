# ==============================================================================
# File: domain/ports/agent_workspace_ports.py
# ==============================================================================

"""
Domain Persistence Ports for Workspace 1 Sub-Agent Rooms, Per-Agent Memories,
and Skill Consumer Bindings (Fase 2).
"""

from __future__ import annotations

from typing import Optional, Protocol, Sequence, runtime_checkable


@runtime_checkable
class AgentRoomStorePort(Protocol):
    """Typed persistence port for agent group messages and scheduled task reports."""

    async def append_group_message(
        self,
        *,
        group_id: str,
        sender_role: str,
        sender_type: str,
        content: str,
        target_role: Optional[str] = None,
        message_type: str = "chat",
        metadata_json: Optional[str] = None,
        cycle_id: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def list_group_messages(
        self,
        *,
        group_id: str,
        limit: int = 100,
        before_id: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def create_task_report(
        self,
        *,
        group_id: str,
        agent_role: str,
        title: str,
        summary: str,
        payload_json: Optional[str] = None,
        status: str = "completed",
        symbol: Optional[str] = None,
        cycle_id: Optional[str] = None,
        duration_ms: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def list_task_reports(
        self,
        *,
        group_id: Optional[str] = None,
        agent_role: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...


@runtime_checkable
class AgentMemoryStorePort(Protocol):
    """Typed persistence port for isolated per-agent memory entries."""

    async def list_agent_memories(
        self,
        *,
        agent_id: str,
        include_inactive: bool = False,
        category: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_all_active_memories(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def upsert_agent_memory(
        self,
        *,
        agent_id: str,
        category: str,
        key: str,
        value: str,
        source: str = "user",
        confidence: float = 1.0,
        is_active: bool = True,
        tx_opener: Optional[object] = None,
    ) -> dict[str, object]: ...

    async def update_agent_memory(
        self,
        *,
        memory_id: int,
        agent_id: str,
        value: Optional[str] = None,
        category: Optional[str] = None,
        key: Optional[str] = None,
        confidence: Optional[float] = None,
        is_active: Optional[bool] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]: ...

    async def delete_agent_memory(
        self,
        *,
        memory_id: int,
        agent_id: str,
        tx_opener: Optional[object] = None,
    ) -> bool: ...

    async def list_market_chronicles(
        self,
        *,
        limit: int = 30,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...


@runtime_checkable
class SkillBindingStorePort(Protocol):
    """Typed persistence port for per-skill agent consumer bindings."""

    async def list_skill_consumers(
        self,
        *,
        skill_slug: str,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def list_all_skill_bindings(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def replace_skill_consumers(
        self,
        *,
        skill_slug: str,
        agent_roles: Sequence[str],
        updated_by: str = "admin",
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]: ...

    async def delete_skill_bindings(
        self,
        *,
        skill_slug: str,
        tx_opener: Optional[object] = None,
    ) -> int: ...


__all__ = [
    "AgentMemoryStorePort",
    "AgentRoomStorePort",
    "SkillBindingStorePort",
]
