"""Domain port for episodic memory, decision reflections, and chronicle persistence."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class MemoryStorePort(Protocol):
    """Pure domain port for DecisionReflection, MarketChronicle, and learned rule persistence."""

    async def get_recent_reflections(
        self,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_market_chronicles(
        self,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def get_playbook_rule_attributions(
        self,
        symbol: Optional[str] = None,
        limit: int = 50,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]: ...

    async def upsert_playbook_rule_attribution(self, payload: Dict[str, Any]) -> None: ...


_MEMORY_STORE_PORT_FACTORY: Any = None


def register_memory_store_port_factory(factory: Any) -> None:
    global _MEMORY_STORE_PORT_FACTORY
    _MEMORY_STORE_PORT_FACTORY = factory


def get_memory_store_port(session: Any = None) -> Optional[MemoryStorePort]:
    if _MEMORY_STORE_PORT_FACTORY is None:
        return None
    return _MEMORY_STORE_PORT_FACTORY(session)
