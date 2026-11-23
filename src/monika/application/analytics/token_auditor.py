"""
Token Auditor Service — Layanan audit analitik konsumsi token AI multi-dimensi.
Delegates all SQLAlchemy aggregations to the injected `TokenAuditStorePort` (PR R3.2).
"""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

from monika.core.container import get_container
from monika.domain.ports.analytics_store_port import TokenAuditStorePort

logger = logging.getLogger("TradingAgent.TokenAuditor")

# Optional test-seam hook: None in production (repository manages its own DB session internally).
get_session: Optional[Callable[[], Any]] = None


def _resolve_store(store: Optional[TokenAuditStorePort] = None) -> TokenAuditStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("token_audit_store", TokenAuditStorePort, store)


class TokenAuditor:
    """Layanan audit komprehensif untuk melacak dan menganalisis konsumsi token AI."""

    @staticmethod
    async def get_summary(
        hours: int = 24,
        *,
        store: Optional[TokenAuditStorePort] = None,
    ) -> dict[str, Any]:
        repo = _resolve_store(store)
        if get_session is not None:
            async with get_session() as tx:
                return dict(await repo.get_summary(hours=hours, tx=tx))
        return dict(await repo.get_summary(hours=hours))

    @staticmethod
    async def get_role_breakdown(
        hours: int = 24,
        *,
        store: Optional[TokenAuditStorePort] = None,
    ) -> list[dict[str, Any]]:
        repo = _resolve_store(store)
        if get_session is not None:
            async with get_session() as tx:
                return [dict(r) for r in await repo.get_role_breakdown(hours=hours, tx=tx)]
        return [dict(r) for r in await repo.get_role_breakdown(hours=hours)]

    @staticmethod
    async def get_subsystem_breakdown(
        hours: int = 24,
        *,
        store: Optional[TokenAuditStorePort] = None,
    ) -> list[dict[str, Any]]:
        repo = _resolve_store(store)
        if get_session is not None:
            async with get_session() as tx:
                return [dict(r) for r in await repo.get_subsystem_breakdown(hours=hours, tx=tx)]
        return [dict(r) for r in await repo.get_subsystem_breakdown(hours=hours)]

    @staticmethod
    async def get_symbol_breakdown(
        hours: int = 24,
        *,
        store: Optional[TokenAuditStorePort] = None,
    ) -> list[dict[str, Any]]:
        repo = _resolve_store(store)
        if get_session is not None:
            async with get_session() as tx:
                return [dict(r) for r in await repo.get_symbol_breakdown(hours=hours, tx=tx)]
        return [dict(r) for r in await repo.get_symbol_breakdown(hours=hours)]

    @staticmethod
    async def get_provider_breakdown(
        hours: int = 24,
        *,
        store: Optional[TokenAuditStorePort] = None,
    ) -> list[dict[str, Any]]:
        repo = _resolve_store(store)
        if get_session is not None:
            async with get_session() as tx:
                return [dict(r) for r in await repo.get_provider_breakdown(hours=hours, tx=tx)]
        return [dict(r) for r in await repo.get_provider_breakdown(hours=hours)]

    @staticmethod
    async def get_recent_logs(
        limit: int = 50,
        *,
        store: Optional[TokenAuditStorePort] = None,
    ) -> list[dict[str, Any]]:
        repo = _resolve_store(store)
        if get_session is not None:
            async with get_session() as tx:
                return [dict(r) for r in await repo.get_recent_logs(limit=limit, tx=tx)]
        return [dict(r) for r in await repo.get_recent_logs(limit=limit)]

    @staticmethod
    async def get_stage_and_slot_breakdown(
        hours: int = 24,
        *,
        store: Optional[TokenAuditStorePort] = None,
    ) -> list[dict[str, Any]]:
        repo = _resolve_store(store)
        if get_session is not None:
            async with get_session() as tx:
                return [dict(r) for r in await repo.get_stage_and_slot_breakdown(hours=hours, tx=tx)]
        return [dict(r) for r in await repo.get_stage_and_slot_breakdown(hours=hours)]

    @staticmethod
    async def get_cache_performance_audit(
        hours: int = 24,
        *,
        store: Optional[TokenAuditStorePort] = None,
    ) -> dict[str, Any]:
        repo = _resolve_store(store)
        if get_session is not None:
            async with get_session() as tx:
                return dict(await repo.get_cache_performance_audit(hours=hours, tx=tx))
        return dict(await repo.get_cache_performance_audit(hours=hours))

    @staticmethod
    async def get_cycle_cost_breakdown(
        cycle_id: Optional[str] = None,
        hours: int = 24,
        *,
        store: Optional[TokenAuditStorePort] = None,
    ) -> dict[str, Any]:
        repo = _resolve_store(store)
        if get_session is not None:
            async with get_session() as tx:
                return dict(await repo.get_cycle_cost_breakdown(cycle_id=cycle_id, hours=hours, tx=tx))
        return dict(await repo.get_cycle_cost_breakdown(cycle_id=cycle_id, hours=hours))
