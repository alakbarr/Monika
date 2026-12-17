# ==============================================================================
# File: application/services/memory_query_service.py
# ==============================================================================

"""Application facade for Memory Browsing (Reflections, Lessons, Playbooks, Search)."""

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

import logging

from monika.application.bootstrap import resolve_port
from monika.domain.ports.service_dashboard_store_port import ServiceDashboardQueryStorePort
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort


def _query_store() -> ServiceDashboardQueryStorePort:
    return resolve_port("service_dashboard_query_store", ServiceDashboardQueryStorePort)


def _op_store() -> ServiceOperatorStorePort:
    return resolve_port("service_operator_store", ServiceOperatorStorePort)


logger = logging.getLogger("TradingAgent.Application.MemoryQueryService")


class MemoryQueryService:
    """Consolidates memory queries and PlaybookLedger operations via typed domain ports."""

    @staticmethod
    async def get_reflections(
        *,
        symbol: Optional[str] = None,
        limit: int = 50,
        profitable_only: Optional[bool] = None,
        whatif_only: Optional[bool] = None,
        search: Optional[str] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        rows = await _query_store().list_memory_reflections(
            symbol=symbol,
            limit=limit,
            profitable_only=profitable_only,
            whatif_only=whatif_only,
            search=search,
            tx_opener=session_factory,
        )
        return [dict(r) for r in rows]

    @staticmethod
    async def get_lessons(
        *,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        rows = await _query_store().list_memory_lessons(
            symbol=symbol,
            status=status,
            limit=limit,
            tx_opener=session_factory,
        )
        return [dict(r) for r in rows]

    @staticmethod
    async def get_playbooks(
        *,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        rows = await _query_store().list_memory_playbooks(
            limit=limit,
            tx_opener=session_factory,
        )
        return [dict(r) for r in rows]

    @staticmethod
    async def search_memory(
        *,
        query: str,
        limit: int = 50,
        symbol: Optional[str] = None,
        search_engine: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        term = f"%{query.strip()}%"
        reflections_out: List[Dict[str, Any]] = []
        lessons_out: List[Dict[str, Any]] = []

        async with _op_store().open_tx(tx_opener=session_factory) as session:
            if search_engine and hasattr(search_engine, "hybrid_search"):
                try:
                    hybrid_results = await search_engine.hybrid_search(
                        query=query,
                        symbol=symbol,
                        limit=limit,
                        session=session,
                    )
                    if hybrid_results:
                        reflections_out.extend(hybrid_results)
                except Exception as exc:
                    logger.debug("Memory hybrid search enrichment skipped: %s", exc)

            db_reflections, db_lessons = await _query_store().search_memory_db_records(
                term=term,
                limit=limit,
                symbol=symbol,
                include_reflections=not bool(reflections_out),
                tx=session,
            )
            if not reflections_out:
                reflections_out.extend(dict(r) for r in db_reflections)
            lessons_out.extend(dict(item) for item in db_lessons)

        return {
            "query": query,
            "total_matches": len(reflections_out) + len(lessons_out),
            "reflections": reflections_out,
            "lessons": lessons_out,
        }

    @staticmethod
    def get_playbook_history(name: str) -> List[Dict[str, Any]]:
        from monika.application.analysis.memory.playbook_ledger import PlaybookLedger

        return PlaybookLedger().list_history(playbook_name=name)

    @staticmethod
    def rollback_playbook(name: str, target_hash: Optional[str] = None) -> bool:
        from monika.application.analysis.memory.playbook_ledger import PlaybookLedger

        return PlaybookLedger().rollback(playbook_name=name, target_hash=target_hash)
