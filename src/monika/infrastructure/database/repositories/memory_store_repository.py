"""SQLAlchemy 2.0 adapter implementing domain.ports.memory_store_port.MemoryStorePort."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import delete, desc, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import (
    ActivityLog,
    CandidateLesson,
    DecisionReflection,
    MarketChronicle,
    PlaybookRuleAttribution,
)
from monika.infrastructure.database.repositories import _memory_reflection_queries
from monika.infrastructure.database.safe_ops import safe_commit


class SqlAlchemyMemoryStoreRepository:
    """Concrete SQLAlchemy 2.0 implementation of MemoryStorePort."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_recent_reflections(
        self,
        symbol: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(DecisionReflection)
        if symbol:
            stmt = stmt.where(DecisionReflection.symbol == symbol)
        if status:
            stmt = stmt.where(DecisionReflection.status == status)
        if as_of is not None:
            stmt = stmt.where(DecisionReflection.created_at <= as_of)
        rows = (await self._session.execute(stmt.order_by(desc(DecisionReflection.id)).limit(limit))).scalars().all()
        return [
            {
                "id": r.id,
                "symbol": r.symbol,
                "decision": r.decision,
                "status": r.status,
                "confidence": getattr(r, "confidence", None),
                "outcome_pnl_usd": r.outcome_pnl_usd,
                "was_profitable": r.was_profitable,
                "process_was_sound": getattr(r, "process_was_sound", None),
                "outcome_process_classification": getattr(r, "outcome_process_classification", None),
                "reflection_text": getattr(r, "reflection_text", None),
                "lesson_tags": getattr(r, "lesson_tags", None),
                "next_trade_adjustment": getattr(r, "next_trade_adjustment", None),
                "is_paper_whatif": getattr(r, "is_paper_whatif", False),
                "whatif_reason": getattr(r, "whatif_reason", None),
                "whatif_direction_correct": getattr(r, "whatif_direction_correct", None),
                "specific_lesson": getattr(r, "specific_lesson", None),
                "alpha_lesson": getattr(r, "alpha_lesson", None),
                "exit_reason": getattr(r, "exit_reason", None),
                "market_regime": getattr(r, "market_regime", None),
                "created_at": getattr(r, "created_at", None),
                "resolved_at": getattr(r, "resolved_at", None),
                "lesson": getattr(r, "lesson", None),
            }
            for r in rows
        ]

    async def get_market_chronicles(
        self,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(MarketChronicle)
        if as_of is not None:
            stmt = stmt.where(MarketChronicle.event_date <= as_of)
        rows = (
            (await self._session.execute(stmt.order_by(desc(MarketChronicle.event_date)).limit(limit))).scalars().all()
        )
        return [
            {
                "id": r.id,
                "event_date": r.event_date,
                "headline": r.headline,
                "category": getattr(r, "category", ""),
            }
            for r in rows
        ]

    async def get_playbook_rule_attributions(
        self,
        symbol: Optional[str] = None,
        limit: int = 50,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(PlaybookRuleAttribution)
        if symbol:
            stmt = stmt.where(PlaybookRuleAttribution.symbol == symbol)
        if as_of is not None:
            stmt = stmt.where(PlaybookRuleAttribution.promoted_at <= as_of)
        rows = (
            (await self._session.execute(stmt.order_by(desc(PlaybookRuleAttribution.id)).limit(limit))).scalars().all()
        )
        return [
            {
                "id": r.id,
                "symbol": r.symbol,
                "rule_text": r.rule_text,
                "win_count": r.wins_count,
                "loss_count": r.losses_count,
                "status": r.status,
            }
            for r in rows
        ]

    async def upsert_playbook_rule_attribution(self, payload: Dict[str, Any]) -> None:
        rule_hash = str(payload.get("rule_hash", ""))
        row = (
            await self._session.execute(
                select(PlaybookRuleAttribution).where(PlaybookRuleAttribution.rule_hash == rule_hash)
            )
        ).scalar_one_or_none()
        if row is not None:
            for k, v in payload.items():
                if hasattr(row, k):
                    setattr(row, k, v)
        else:
            self._session.add(PlaybookRuleAttribution(**payload))
        await self._session.flush()

    async def save_candidate_lesson(self, payload: Dict[str, Any]) -> Optional[int]:
        row = CandidateLesson(**payload)
        self._session.add(row)
        await self._session.commit()
        return getattr(row, "id", None)

    async def create_decision_reflection(self, payload: Dict[str, Any]) -> Optional[int]:
        row = DecisionReflection(**payload)
        self._session.add(row)
        await safe_commit(self._session, label="create_decision_reflection")
        return getattr(row, "id", None)

    async def get_aged_activity_logs(self, cutoff: datetime) -> List[Dict[str, Any]]:
        query = (
            select(ActivityLog)
            .where(
                ActivityLog.timestamp < cutoff,
                ActivityLog.category != "compressed_memory",
                ActivityLog.category != "archived_activity_log",
            )
            .order_by(ActivityLog.category, ActivityLog.timestamp)
        )
        rows = (await self._session.execute(query)).scalars().all()
        return [
            {
                "id": getattr(r, "id", None),
                "category": getattr(r, "category", "general"),
                "description": getattr(r, "description", ""),
            }
            for r in rows
        ]

    async def finalize_compressed_activity_logs(
        self,
        *,
        cutoff: datetime,
        compressed_entries: List[Dict[str, Any]],
        succeeded_categories: List[str],
        succeeded_ids: List[int],
        delete_raw: bool,
    ) -> None:
        for entry in compressed_entries:
            self._session.add(ActivityLog(**entry))

        base_filter = [
            ActivityLog.timestamp < cutoff,
            ActivityLog.category != "compressed_memory",
            ActivityLog.category != "archived_activity_log",
        ]
        if succeeded_ids:
            base_filter.append(ActivityLog.id.in_(succeeded_ids))
        else:
            base_filter.append(ActivityLog.category.in_(succeeded_categories))

        if delete_raw:
            await self._session.execute(delete(ActivityLog).where(*base_filter))
        else:
            await self._session.execute(
                update(ActivityLog).where(*base_filter).values(category="archived_activity_log")
            )
        await self._session.commit()

    async def get_candidate_lessons(
        self, statuses: Optional[List[str]] = None, limit: int = 200
    ) -> List[Dict[str, Any]]:
        stmt = select(CandidateLesson)
        if statuses:
            stmt = stmt.where(CandidateLesson.status.in_(statuses))
        rows = (
            (await self._session.execute(stmt.order_by(desc(CandidateLesson.proposed_at)).limit(limit))).scalars().all()
        )
        return [
            {
                "id": getattr(r, "id", None),
                "symbol": getattr(r, "symbol", None),
                "lesson_text": getattr(r, "lesson_text", ""),
                "status": getattr(r, "status", None),
                "proposed_at": getattr(r, "proposed_at", None),
                "promoted_at": getattr(r, "promoted_at", None),
                "win_rate_delta": getattr(r, "win_rate_delta", None),
                "sharpe_delta": getattr(r, "sharpe_delta", None),
                "evaluated_trades_count": getattr(r, "evaluated_trades_count", 0),
            }
            for r in rows
        ]

    async def curate_playbook_rules(self, now: datetime, similarity_fn: Any) -> Dict[str, int]:
        stale_threshold = now - timedelta(days=30)
        archive_threshold = now - timedelta(days=90)

        stale_stmt = (
            update(PlaybookRuleAttribution)
            .where(PlaybookRuleAttribution.status == "active")
            .where(
                (PlaybookRuleAttribution.last_triggered_at < stale_threshold)
                | (
                    (PlaybookRuleAttribution.last_triggered_at.is_(None))
                    & (PlaybookRuleAttribution.promoted_at < stale_threshold)
                )
            )
            .values(status="stale")
        )
        stale_res = await self._session.execute(stale_stmt)
        stale_count = int(getattr(stale_res, "rowcount", 0) or 0)

        archive_stmt = (
            update(PlaybookRuleAttribution)
            .where(PlaybookRuleAttribution.status.in_(["stale", "active"]))
            .where(
                (PlaybookRuleAttribution.last_triggered_at < archive_threshold)
                | (
                    (PlaybookRuleAttribution.last_triggered_at.is_(None))
                    & (PlaybookRuleAttribution.promoted_at < archive_threshold)
                )
            )
            .values(status="archived", deprecated_at=now, deprecation_reason="Inactive for >90 days")
        )
        archive_res = await self._session.execute(archive_stmt)
        archive_count = int(getattr(archive_res, "rowcount", 0) or 0)

        rules_stmt = (
            select(PlaybookRuleAttribution)
            .where(PlaybookRuleAttribution.status.in_(["active", "stale"]))
            .order_by(PlaybookRuleAttribution.times_triggered.desc())
        )
        active_rules = (await self._session.execute(rules_stmt)).scalars().all()

        dedup_count = 0
        seen_indices = set()
        for i in range(len(active_rules)):
            if i in seen_indices:
                continue
            r1 = active_rules[i]
            for j in range(i + 1, len(active_rules)):
                if j in seen_indices:
                    continue
                r2 = active_rules[j]
                if r1.symbol == r2.symbol:
                    sim = similarity_fn(r1.rule_text, r2.rule_text)
                    if sim >= 0.85:
                        r1.times_triggered += r2.times_triggered
                        r1.wins_count += r2.wins_count
                        r1.losses_count += r2.losses_count
                        r1.total_pnl += r2.total_pnl
                        r2.status = "archived"
                        r2.deprecated_at = now
                        r2.deprecation_reason = f"Deduplicated into rule {r1.rule_hash[:8]} (similarity={sim:.2f})"
                        seen_indices.add(j)
                        dedup_count += 1

        await self._session.commit()
        return {
            "stale_count": stale_count,
            "archive_count": archive_count,
            "dedup_count": dedup_count,
        }

    async def log_activity(self, payload: Dict[str, Any]) -> None:
        self._session.add(ActivityLog(**payload))
        await self._session.commit()

    async def get_chronicle_curation_inputs(self, cutoff_date: datetime) -> Dict[str, List[Dict[str, Any]]]:
        tactical_stmt = (
            select(MarketChronicle)
            .where(
                MarketChronicle.source_news_id.isnot(None),
                MarketChronicle.event_date <= cutoff_date,
            )
            .order_by(MarketChronicle.event_date.asc())
        )
        tactical_rows = (await self._session.execute(tactical_stmt)).scalars().all()
        permanent_stmt = (
            select(MarketChronicle)
            .where(MarketChronicle.source_news_id.is_(None))
            .order_by(MarketChronicle.is_ongoing.desc(), MarketChronicle.event_date.desc())
        )
        permanent_rows = (await self._session.execute(permanent_stmt)).scalars().all()

        def _to_dict(r: Any) -> Dict[str, Any]:
            return {
                "id": getattr(r, "id", None),
                "event_date": getattr(r, "event_date", None),
                "category": getattr(r, "category", ""),
                "headline": getattr(r, "headline", ""),
                "narrative": getattr(r, "narrative", ""),
                "currencies_affected": getattr(r, "currencies_affected", "MACRO"),
                "severity": getattr(r, "severity", None),
                "is_ongoing": getattr(r, "is_ongoing", False),
                "source_news_id": getattr(r, "source_news_id", None),
            }

        return {
            "tactical": [_to_dict(r) for r in tactical_rows],
            "permanent": [_to_dict(r) for r in permanent_rows],
        }

    async def apply_chronicle_curation(
        self,
        *,
        merges: List[Dict[str, Any]],
        creates: List[Dict[str, Any]],
        retire_ids: List[int],
        now: datetime,
    ) -> Dict[str, int]:
        merged_count = 0
        for m in merges:
            regime = await self._session.get(MarketChronicle, m["id"])
            if regime is not None:
                if m.get("headline") and len(m["headline"]) > 10:
                    regime.headline = m["headline"][:300]
                regime.narrative = m["narrative"]
                regime.is_ongoing = m["is_ongoing"]
                if not m["is_ongoing"] and not regime.resolved_at:
                    regime.resolved_at = now
                merged_count += 1

        created_count = 0
        for c in creates:
            self._session.add(MarketChronicle(**c))
            created_count += 1

        retired_count = 0
        if retire_ids:
            del_stmt = (
                delete(MarketChronicle)
                .where(MarketChronicle.id.in_(retire_ids))
                .where(MarketChronicle.source_news_id.isnot(None))
            )
            await self._session.execute(del_stmt)
            retired_count = len(retire_ids)

        await self._session.commit()
        return {"merged": merged_count, "created": created_count, "retired": retired_count}

    @staticmethod
    def _chronicle_dict(r: Any) -> Dict[str, Any]:
        return {
            "id": getattr(r, "id", None),
            "event_date": getattr(r, "event_date", None),
            "category": getattr(r, "category", ""),
            "headline": getattr(r, "headline", ""),
            "narrative": getattr(r, "narrative", ""),
            "currencies_affected": getattr(r, "currencies_affected", "MACRO"),
            "severity": getattr(r, "severity", "medium"),
            "is_ongoing": getattr(r, "is_ongoing", False),
            "source_news_id": getattr(r, "source_news_id", None),
            "source_brief_id": getattr(r, "source_brief_id", None),
        }

    async def list_chronicles(
        self,
        *,
        since: Optional[datetime] = None,
        category: Optional[str] = None,
        ongoing_only: bool = False,
        include_ongoing: bool = True,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(MarketChronicle)
        if category is not None:
            stmt = stmt.where(MarketChronicle.category == category)
        if ongoing_only:
            stmt = stmt.where(MarketChronicle.is_ongoing == True)
        elif since is not None:
            if include_ongoing:
                stmt = stmt.where(or_(MarketChronicle.is_ongoing == True, MarketChronicle.event_date >= since))
            else:
                stmt = stmt.where(MarketChronicle.event_date >= since)
        stmt = stmt.order_by(
            MarketChronicle.is_ongoing.desc(), MarketChronicle.event_date.desc(), MarketChronicle.id.asc()
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [self._chronicle_dict(r) for r in rows]

    async def create_chronicle_entry(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        entry = MarketChronicle(**payload)
        self._session.add(entry)
        await self._session.commit()
        return self._chronicle_dict(entry)

    async def auto_resolve_tactical_chronicles(
        self,
        *,
        now: datetime,
        tactical_cutoff: datetime,
        policy_cutoff: Optional[datetime] = None,
    ) -> None:
        if policy_cutoff is not None:
            await self._session.execute(
                update(MarketChronicle)
                .where(
                    MarketChronicle.is_ongoing == True,
                    MarketChronicle.source_news_id.isnot(None),
                    MarketChronicle.event_date < tactical_cutoff,
                    MarketChronicle.category == "data_shock",
                )
                .values(is_ongoing=False, resolved_at=now)
            )
            await self._session.execute(
                update(MarketChronicle)
                .where(
                    MarketChronicle.is_ongoing == True,
                    MarketChronicle.source_news_id.isnot(None),
                    MarketChronicle.event_date < policy_cutoff,
                    MarketChronicle.category == "policy_change",
                )
                .values(is_ongoing=False, resolved_at=now)
            )
        else:
            await self._session.execute(
                update(MarketChronicle)
                .where(
                    MarketChronicle.is_ongoing == True,
                    MarketChronicle.source_news_id.isnot(None),
                    MarketChronicle.event_date < tactical_cutoff,
                )
                .values(is_ongoing=False, resolved_at=now)
            )

    async def get_recent_regime_shift_headline(self, since: datetime) -> Optional[str]:
        res = await self._session.execute(
            select(MarketChronicle)
            .where(MarketChronicle.category == "regime_shift")
            .where(MarketChronicle.event_date >= since)
            .order_by(MarketChronicle.event_date.desc())
            .limit(1)
        )
        row = res.scalar_one_or_none()
        return getattr(row, "headline", None) if row is not None else None

    async def upsert_verified_regimes(self, regimes: List[Dict[str, Any]], now: datetime) -> int:
        synced_count = 0
        for reg in regimes:
            stmt = select(MarketChronicle).where(MarketChronicle.headline.ilike(f"%{reg['key_phrase']}%")).limit(1)
            existing = (await self._session.execute(stmt)).scalar_one_or_none()
            if existing is not None:
                existing.headline = reg["headline"]
                existing.narrative = reg["narrative"]
                existing.currencies_affected = reg["currencies_affected"]
                existing.severity = reg["severity"]
                existing.is_ongoing = reg["is_ongoing"]
                existing.category = reg["category"]
                synced_count += 1
            else:
                self._session.add(
                    MarketChronicle(
                        event_date=reg["event_date"],
                        category=reg["category"],
                        headline=reg["headline"],
                        narrative=reg["narrative"],
                        currencies_affected=reg["currencies_affected"],
                        severity=reg["severity"],
                        is_ongoing=reg["is_ongoing"],
                        created_at=now,
                    )
                )
                synced_count += 1
        await self._session.commit()
        return synced_count

    async def seed_historical_chronicles(self, items: List[Dict[str, Any]], now: datetime) -> int:
        inserted = 0
        for item in items:
            dt_str = item["event_date"]
            if dt_str.endswith("Z"):
                dt_str = dt_str[:-1] + "+00:00"
            dt = datetime.fromisoformat(dt_str)
            exists_stmt = (
                select(MarketChronicle)
                .where(MarketChronicle.event_date == dt, MarketChronicle.headline == item["headline"])
                .limit(1)
            )
            existing = (await self._session.execute(exists_stmt)).scalar_one_or_none()
            if existing is None:
                self._session.add(
                    MarketChronicle(
                        event_date=dt,
                        category=item["category"],
                        headline=item["headline"],
                        narrative=item["narrative"],
                        currencies_affected=item.get("currencies_affected", "MACRO"),
                        severity=item.get("severity", "high"),
                        is_ongoing=item.get("is_ongoing", False),
                        created_at=now,
                    )
                )
                inserted += 1
        if inserted > 0:
            await self._session.commit()
        return inserted

    async def count_chronicles(self) -> int:
        res = await self._session.execute(select(func.count(MarketChronicle.id)))
        return int(res.scalar_one() or 0)

    async def update_candidate_lesson(self, cand_id: int, updates: Dict[str, Any]) -> None:
        row = await self._session.get(CandidateLesson, cand_id)
        if row is None:
            return
        for k, v in updates.items():
            if hasattr(row, k):
                setattr(row, k, v)
        await safe_commit(self._session, label="update_candidate_lesson")

    async def record_playbook_rule_outcome_db(
        self,
        *,
        rule_hash: str,
        symbol: str,
        rule_text: str,
        was_profitable: bool,
        pnl: float,
        now: datetime,
        min_eval_deprecate: int,
        deprecation_win_rate: float,
        golden_win_rate: float,
    ) -> Dict[str, Any]:
        return await _memory_reflection_queries.record_playbook_rule_outcome_db(
            self,
            rule_hash=rule_hash,
            symbol=symbol,
            rule_text=rule_text,
            was_profitable=was_profitable,
            pnl=pnl,
            now=now,
            min_eval_deprecate=min_eval_deprecate,
            deprecation_win_rate=deprecation_win_rate,
            golden_win_rate=golden_win_rate,
        )

    async def get_reflection_by_id(self, reflection_id: int) -> Optional[Dict[str, Any]]:
        return await _memory_reflection_queries.get_reflection_by_id(self, reflection_id)

    async def update_reflection(
        self, reflection_id: int, updates: Dict[str, Any], label: str = "update_reflection"
    ) -> None:
        return await _memory_reflection_queries.update_reflection(self, reflection_id, updates, label)

    async def get_pending_reflection_by_analysis(self, analysis_id: int) -> Optional[Dict[str, Any]]:
        return await _memory_reflection_queries.get_pending_reflection_by_analysis(self, analysis_id)

    async def get_pending_whatifs(self, cutoff: datetime) -> List[Dict[str, Any]]:
        return await _memory_reflection_queries.get_pending_whatifs(self, cutoff)

    async def get_resolved_reflections_with_regime(
        self, symbol: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        return await _memory_reflection_queries.get_resolved_reflections_with_regime(self, symbol, limit)

    @staticmethod
    def _reflection_full_dict(r: Any) -> Dict[str, Any]:
        return _memory_reflection_queries._reflection_full_dict(r)

    def is_postgres_session(self) -> bool:
        return _memory_reflection_queries.is_postgres_session(self)

    async def detect_pgvector(self) -> bool:
        return await _memory_reflection_queries.detect_pgvector(self)

    async def query_symbol_precedents(
        self,
        clean_sym: str,
        limit: int,
        regime: Optional[str] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        return await _memory_reflection_queries.query_symbol_precedents(self, clean_sym, limit, regime, as_of)

    async def query_search_sparse_and_dense(
        self,
        query: str,
        limit: int,
        query_vector: Optional[List[float]] = None,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        return await _memory_reflection_queries.query_search_sparse_and_dense(self, query, limit, query_vector, as_of)

    async def query_symbol_precedents_candidates(
        self,
        clean_sym: str,
        query_vector: Optional[List[float]] = None,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        return await _memory_reflection_queries.query_symbol_precedents_candidates(self, clean_sym, query_vector, as_of)

    async def index_reflection_fts(self, reflection_id: int, custom_text: Optional[str] = None) -> bool:
        return await _memory_reflection_queries.index_reflection_fts(self, reflection_id, custom_text)

    async def update_reflection_outcome_db(self, reflection_id: int, outcome_data: Dict[str, Any]) -> bool:
        return await _memory_reflection_queries.update_reflection_outcome_db(self, reflection_id, outcome_data)

    async def get_activity_logs_by_category(self, category: str, limit: int = 3) -> List[Dict[str, Any]]:
        return await _memory_reflection_queries.get_activity_logs_by_category(self, category, limit)

    async def list_settled_council_precedents(
        self,
        asset_class: str,
        archetype: str,
        closed_before_utc: datetime,
        limit: int = 60,
    ) -> List[Dict[str, Any]]:
        return await _memory_reflection_queries.list_settled_council_precedents(
            self,
            asset_class=asset_class,
            archetype=archetype,
            closed_before_utc=closed_before_utc,
            limit=limit,
        )
