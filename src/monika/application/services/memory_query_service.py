# ==============================================================================
# File: application/services/memory_query_service.py
# ==============================================================================

"""Application facade for Memory Browsing (Reflections, Lessons, Playbooks, Search)."""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import desc, or_, select


def _default_session_factory() -> Any:
    from monika.infrastructure.database.db import AsyncSessionLocal

    return AsyncSessionLocal


class MemoryQueryService:
    """Consolidates SQLAlchemy memory queries and PlaybookLedger operations."""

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
        from monika.infrastructure.database.models import DecisionReflection

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            stmt = select(DecisionReflection).order_by(desc(DecisionReflection.id))
            if symbol:
                stmt = stmt.where(DecisionReflection.symbol.ilike(f"%{symbol.strip()}%"))
            if profitable_only is True:
                stmt = stmt.where(DecisionReflection.was_profitable.is_(True))
            elif profitable_only is False:
                stmt = stmt.where(DecisionReflection.was_profitable.is_(False))
            if whatif_only is True:
                stmt = stmt.where(DecisionReflection.is_paper_whatif.is_(True))
            elif whatif_only is False:
                stmt = stmt.where(DecisionReflection.is_paper_whatif.is_(False))
            if search and search.strip():
                term = f"%{search.strip()}%"
                stmt = stmt.where(
                    or_(
                        DecisionReflection.reflection_text.ilike(term),
                        DecisionReflection.specific_lesson.ilike(term),
                        DecisionReflection.rationale_summary.ilike(term),
                        DecisionReflection.next_trade_adjustment.ilike(term),
                    )
                )

            stmt = stmt.limit(limit)
            reflections = (await session.execute(stmt)).scalars().all()
            return [
                {
                    "id": r.id,
                    "symbol": r.symbol,
                    "decision": r.decision,
                    "confidence": r.confidence,
                    "confluence_score": r.confluence_score,
                    "rationale_summary": r.rationale_summary,
                    "outcome_pnl_usd": r.outcome_pnl_usd,
                    "holding_hours": r.holding_hours,
                    "exit_reason": r.exit_reason,
                    "was_profitable": r.was_profitable,
                    "reflection_text": r.reflection_text,
                    "next_trade_adjustment": r.next_trade_adjustment,
                    "specific_lesson": r.specific_lesson,
                    "lesson_tags": r.lesson_tags,
                    "alpha_return": r.alpha_return,
                    "process_was_sound": r.process_was_sound,
                    "outcome_process_classification": r.outcome_process_classification,
                    "macro_thesis_correct": r.macro_thesis_correct,
                    "debate_verdict": r.debate_verdict,
                    "debate_summary": r.debate_summary,
                    "is_paper_whatif": r.is_paper_whatif,
                    "whatif_reason": r.whatif_reason,
                }
                for r in reflections
            ]

    @staticmethod
    async def get_lessons(
        *,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import CandidateLesson

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            stmt = select(CandidateLesson).order_by(desc(CandidateLesson.id))
            if symbol:
                stmt = stmt.where(CandidateLesson.symbol.ilike(f"%{symbol.strip()}%"))
            if status:
                stmt = stmt.where(CandidateLesson.status == status.strip().lower())
            lessons = (await session.execute(stmt.limit(limit))).scalars().all()
            return [
                {
                    "id": item.id,
                    "symbol": item.symbol,
                    "lesson_text": item.lesson_text,
                    "status": item.status,
                    "proposed_at": item.proposed_at.isoformat() if item.proposed_at else None,
                    "evaluated_trades_count": item.evaluated_trades_count,
                    "win_rate_delta": item.win_rate_delta,
                    "sharpe_delta": item.sharpe_delta,
                    "promoted_at": item.promoted_at.isoformat() if item.promoted_at else None,
                    "rejection_reason": item.rejection_reason,
                    "condition_tags": item.condition_tags,
                }
                for item in lessons
            ]

    @staticmethod
    async def get_playbooks(
        *,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import PlaybookRuleAttribution

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            stmt = select(PlaybookRuleAttribution).order_by(desc(PlaybookRuleAttribution.id)).limit(limit)
            records = (await session.execute(stmt)).scalars().all()
            return [
                {
                    "id": p.id,
                    "rule_hash": p.rule_hash,
                    "symbol": p.symbol,
                    "rule_text": p.rule_text,
                    "status": p.status,
                    "times_triggered": p.times_triggered,
                    "wins_count": p.wins_count,
                    "losses_count": p.losses_count,
                    "total_pnl": p.total_pnl,
                    "win_rate": p.win_rate,
                    "last_triggered_at": p.last_triggered_at.isoformat() if p.last_triggered_at else None,
                    "promoted_at": p.promoted_at.isoformat() if p.promoted_at else None,
                    "deprecated_at": p.deprecated_at.isoformat() if p.deprecated_at else None,
                    "deprecation_reason": p.deprecation_reason,
                }
                for p in records
            ]

    @staticmethod
    async def search_memory(
        *,
        query: str,
        limit: int = 50,
        symbol: Optional[str] = None,
        search_engine: Any = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.models import CandidateLesson, DecisionReflection

        term = f"%{query.strip()}%"
        reflections_out: List[Dict[str, Any]] = []
        lessons_out: List[Dict[str, Any]] = []

        factory = session_factory or _default_session_factory()
        async with factory() as session:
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
                except Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")

            if not reflections_out:
                r_stmt = (
                    select(DecisionReflection)
                    .where(
                        or_(
                            DecisionReflection.reflection_text.ilike(term),
                            DecisionReflection.specific_lesson.ilike(term),
                            DecisionReflection.rationale_summary.ilike(term),
                            DecisionReflection.next_trade_adjustment.ilike(term),
                        )
                    )
                    .order_by(desc(DecisionReflection.id))
                    .limit(limit)
                )
                if symbol:
                    r_stmt = r_stmt.where(DecisionReflection.symbol.ilike(f"%{symbol.strip()}%"))

                r_res = await session.execute(r_stmt)
                for r in r_res.scalars().all():
                    reflections_out.append(
                        {
                            "id": r.id,
                            "symbol": r.symbol,
                            "decision": r.decision,
                            "outcome_pnl_usd": r.outcome_pnl_usd,
                            "reflection_text": r.reflection_text,
                            "specific_lesson": r.specific_lesson,
                            "next_trade_adjustment": r.next_trade_adjustment,
                            "was_profitable": r.was_profitable,
                        }
                    )

            l_stmt = (
                select(CandidateLesson)
                .where(
                    or_(
                        CandidateLesson.lesson_text.ilike(term),
                        CandidateLesson.condition_tags.ilike(term),
                    )
                )
                .order_by(desc(CandidateLesson.id))
                .limit(limit)
            )
            if symbol:
                l_stmt = l_stmt.where(CandidateLesson.symbol.ilike(f"%{symbol.strip()}%"))

            l_res = await session.execute(l_stmt)
            for lesson in l_res.scalars().all():
                lessons_out.append(
                    {
                        "id": lesson.id,
                        "symbol": lesson.symbol,
                        "lesson_text": lesson.lesson_text,
                        "status": lesson.status,
                        "win_rate_delta": lesson.win_rate_delta,
                    }
                )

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
