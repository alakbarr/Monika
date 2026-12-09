# ==============================================================================
# File: domain/ports/node_lease_port.py
# ==============================================================================

"""Pure Domain Port and DTO for Shared Account Execution Lease Coordination."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class AccountLeaseDTO:
    """Domain DTO representing an exclusive broker account execution lease."""

    account_key: str
    holder_node_id: str
    holder_node_tag: str
    holder_label: str
    holder_mode: str
    acquired_at: datetime
    heartbeat_at: datetime
    expires_at: datetime


@runtime_checkable
class AccountLeasePort(Protocol):
    """Typed port managing shared DB execution leases for anti-double-order safety."""

    async def acquire_lease(
        self,
        *,
        account_key: str,
        holder_node_id: str,
        holder_node_tag: str,
        holder_label: str,
        holder_mode: str,
        ttl_seconds: int = 90,
    ) -> tuple[bool, Optional[AccountLeaseDTO]]: ...

    async def renew_lease(
        self,
        *,
        account_key: str,
        holder_node_id: str,
        ttl_seconds: int = 90,
    ) -> tuple[bool, Optional[AccountLeaseDTO]]: ...

    async def release_lease(self, *, account_key: str, holder_node_id: str) -> bool: ...

    async def inspect_lease(self, *, account_key: Optional[str] = None) -> Optional[AccountLeaseDTO]: ...


__all__ = [
    "AccountLeaseDTO",
    "AccountLeasePort",
]
