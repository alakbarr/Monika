"""SQLAlchemy 2.0 adapter implementing domain.ports.memory_store_port.MemoryStorePort."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import DecisionReflection, MarketChronicle, PlaybookRuleAttribution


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
        from monika.infrastructure.database.models import CandidateLesson

        row = CandidateLesson(**payload)
        self._session.add(row)
        await self._session.commit()
        return getattr(row, "id", None)

    async def create_decision_reflection(self, payload: Dict[str, Any]) -> Optional[int]:
        from monika.infrastructure.database.safe_ops import safe_commit

        row = DecisionReflection(**payload)
        self._session.add(row)
        await safe_commit(self._session, label="create_decision_reflection")
        return getattr(row, "id", None)

    async def get_aged_activity_logs(self, cutoff: datetime) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import ActivityLog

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
        from sqlalchemy import delete, update

        from monika.infrastructure.database.models import ActivityLog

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
        from monika.infrastructure.database.models import CandidateLesson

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
        from datetime import timedelta

        from sqlalchemy import update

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
        from monika.infrastructure.database.models import ActivityLog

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
        from sqlalchemy import delete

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
        from sqlalchemy import or_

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
        from sqlalchemy import update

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
        from sqlalchemy import func

        res = await self._session.execute(select(func.count(MarketChronicle.id)))
        return int(res.scalar_one() or 0)

    async def update_candidate_lesson(self, cand_id: int, updates: Dict[str, Any]) -> None:
        from monika.infrastructure.database.models import CandidateLesson
        from monika.infrastructure.database.safe_ops import safe_commit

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
        from monika.infrastructure.database.safe_ops import safe_commit

        stmt = select(PlaybookRuleAttribution).where(
            PlaybookRuleAttribution.rule_hash == rule_hash,
            PlaybookRuleAttribution.symbol == symbol,
        )
        attr = (await self._session.execute(stmt)).scalars().first()
        if not attr:
            attr = PlaybookRuleAttribution(
                rule_hash=rule_hash,
                symbol=symbol,
                rule_text=rule_text,
                status="active",
                times_triggered=0,
                wins_count=0,
                losses_count=0,
                total_pnl=0.0,
                win_rate=0.0,
                promoted_at=now,
            )
            self._session.add(attr)

        attr.times_triggered += 1
        if was_profitable:
            attr.wins_count += 1
        else:
            attr.losses_count += 1
        attr.total_pnl += float(pnl)
        attr.win_rate = float(attr.wins_count) / float(attr.times_triggered)
        attr.last_triggered_at = now

        if attr.times_triggered >= min_eval_deprecate:
            if attr.win_rate < deprecation_win_rate and attr.status != "deprecated":
                attr.status = "deprecated"
                attr.deprecated_at = now
                attr.deprecation_reason = f"low_win_rate_{attr.win_rate:.2f}_after_{attr.times_triggered}_trades"
            elif attr.win_rate >= golden_win_rate and attr.status == "active":
                attr.status = "golden"

        await safe_commit(self._session, label="record_playbook_rule_outcome")
        return {
            "rule_hash": attr.rule_hash,
            "symbol": attr.symbol,
            "status": attr.status,
            "times_triggered": attr.times_triggered,
            "wins_count": attr.wins_count,
            "losses_count": attr.losses_count,
            "total_pnl": attr.total_pnl,
            "win_rate": attr.win_rate,
            "deprecated_at": getattr(attr, "deprecated_at", None),
            "deprecation_reason": getattr(attr, "deprecation_reason", None),
        }

    async def get_reflection_by_id(self, reflection_id: int) -> Optional[Dict[str, Any]]:
        r = await self._session.get(DecisionReflection, reflection_id)
        if r is None:
            return None
        return {
            "id": r.id,
            "analysis_id": getattr(r, "analysis_id", None),
            "position_id": getattr(r, "position_id", None),
            "symbol": r.symbol,
            "decision": r.decision,
            "status": r.status,
            "confidence": getattr(r, "confidence", None),
            "confluence_score": getattr(r, "confluence_score", None),
            "rationale_summary": getattr(r, "rationale_summary", None),
            "outcome_pnl_usd": r.outcome_pnl_usd,
            "pnl_r": getattr(r, "pnl_r", None),
            "pnl_pct": getattr(r, "pnl_pct", None),
            "was_profitable": r.was_profitable,
            "holding_hours": getattr(r, "holding_hours", None),
            "exit_reason": getattr(r, "exit_reason", None),
            "benchmark_name": getattr(r, "benchmark_name", None),
            "alpha_return": getattr(r, "alpha_return", None),
            "process_was_sound": getattr(r, "process_was_sound", None),
            "outcome_process_classification": getattr(r, "outcome_process_classification", None),
            "reflection_text": getattr(r, "reflection_text", None),
            "lesson_tags": getattr(r, "lesson_tags", None),
            "next_trade_adjustment": getattr(r, "next_trade_adjustment", None),
            "specific_lesson": getattr(r, "specific_lesson", None),
            "alpha_lesson": getattr(r, "alpha_lesson", None),
            "is_paper_whatif": getattr(r, "is_paper_whatif", False),
            "whatif_hypothetical_pnl_pips": getattr(r, "whatif_hypothetical_pnl_pips", None),
            "whatif_sl_would_hit": getattr(r, "whatif_sl_would_hit", None),
            "whatif_tp_would_hit": getattr(r, "whatif_tp_would_hit", None),
            "whatif_direction_correct": getattr(r, "whatif_direction_correct", None),
            "created_at": getattr(r, "created_at", None),
            "resolved_at": getattr(r, "resolved_at", None),
        }

    async def update_reflection(
        self, reflection_id: int, updates: Dict[str, Any], label: str = "update_reflection"
    ) -> None:
        from monika.infrastructure.database.safe_ops import safe_commit

        r = await self._session.get(DecisionReflection, reflection_id)
        if r is None:
            return
        for k, v in updates.items():
            if hasattr(r, k):
                setattr(r, k, v)
        await safe_commit(self._session, label=label)

    async def get_pending_reflection_by_analysis(self, analysis_id: int) -> Optional[Dict[str, Any]]:
        stmt = select(DecisionReflection).where(
            DecisionReflection.analysis_id == analysis_id,
            DecisionReflection.status == "pending",
            DecisionReflection.is_paper_whatif == False,
        )
        r = (await self._session.execute(stmt)).scalar_one_or_none()
        if r is None:
            return None
        return await self.get_reflection_by_id(r.id)

    async def get_pending_whatifs(self, cutoff: datetime) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import AssetAnalysis

        stmt = (
            select(DecisionReflection, AssetAnalysis)
            .join(AssetAnalysis, DecisionReflection.analysis_id == AssetAnalysis.id)
            .where(
                DecisionReflection.status == "pending_whatif",
                AssetAnalysis.generated_at <= cutoff,
            )
        )
        rows = (await self._session.execute(stmt)).all()
        out: List[Dict[str, Any]] = []
        for r, a in rows:
            out.append(
                {
                    "reflection": {
                        "id": r.id,
                        "analysis_id": getattr(r, "analysis_id", None),
                        "symbol": r.symbol,
                        "decision": r.decision,
                        "whatif_entry_price": getattr(r, "whatif_entry_price", None),
                        "status": r.status,
                    },
                    "analysis": {
                        "id": a.id,
                        "generated_at": getattr(a, "generated_at", None),
                        "price_24h_after": getattr(a, "price_24h_after", None),
                        "stop_loss": getattr(a, "stop_loss", None),
                        "take_profit": getattr(a, "take_profit", None),
                    },
                }
            )
        return out

    async def get_resolved_reflections_with_regime(
        self, symbol: Optional[str] = None, limit: int = 50
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import AssetAnalysis

        stmt = (
            select(DecisionReflection, AssetAnalysis.market_regime_at_analysis)
            .outerjoin(AssetAnalysis, DecisionReflection.analysis_id == AssetAnalysis.id)
            .where(DecisionReflection.status == "resolved")
            .where(DecisionReflection.outcome_pnl_usd.is_not(None))
            .order_by(desc(DecisionReflection.resolved_at))
            .limit(limit)
        )
        if symbol:
            stmt = stmt.where(DecisionReflection.symbol == symbol)
        rows = (await self._session.execute(stmt)).all()
        out: List[Dict[str, Any]] = []
        for r, regime_raw in rows:
            d = self._reflection_full_dict(r)
            d["market_regime_at_analysis"] = regime_raw
            out.append(d)
        return out

    @staticmethod
    def _reflection_full_dict(r: Any) -> Dict[str, Any]:
        return {
            "id": getattr(r, "id", None),
            "analysis_id": getattr(r, "analysis_id", None),
            "position_id": getattr(r, "position_id", None),
            "symbol": getattr(r, "symbol", None),
            "decision": getattr(r, "decision", None),
            "status": getattr(r, "status", None),
            "confidence": getattr(r, "confidence", None),
            "confluence_score": getattr(r, "confluence_score", None),
            "rationale_summary": getattr(r, "rationale_summary", None),
            "outcome_pnl_usd": getattr(r, "outcome_pnl_usd", None),
            "pnl_r": getattr(r, "pnl_r", None),
            "pnl_pct": getattr(r, "pnl_pct", None),
            "was_profitable": getattr(r, "was_profitable", None),
            "holding_hours": getattr(r, "holding_hours", None),
            "exit_reason": getattr(r, "exit_reason", None),
            "benchmark_name": getattr(r, "benchmark_name", None),
            "alpha_return": getattr(r, "alpha_return", None),
            "process_was_sound": getattr(r, "process_was_sound", None),
            "outcome_process_classification": getattr(r, "outcome_process_classification", None),
            "reflection_text": getattr(r, "reflection_text", None),
            "lesson_tags": getattr(r, "lesson_tags", None),
            "next_trade_adjustment": getattr(r, "next_trade_adjustment", None),
            "specific_lesson": getattr(r, "specific_lesson", None),
            "alpha_lesson": getattr(r, "alpha_lesson", None),
            "is_paper_whatif": getattr(r, "is_paper_whatif", False),
            "whatif_hypothetical_pnl_pips": getattr(r, "whatif_hypothetical_pnl_pips", None),
            "whatif_sl_would_hit": getattr(r, "whatif_sl_would_hit", None),
            "whatif_tp_would_hit": getattr(r, "whatif_tp_would_hit", None),
            "whatif_direction_correct": getattr(r, "whatif_direction_correct", None),
            "created_at": getattr(r, "created_at", None),
            "resolved_at": getattr(r, "resolved_at", None),
            "embedding": getattr(r, "embedding", None),
            "market_regime": getattr(r, "market_regime", None),
            "whatif_reason": getattr(r, "whatif_reason", None),
            "whatif_direction_correct": getattr(r, "whatif_direction_correct", None),
            "whatif_hypothetical_pnl_pips": getattr(r, "whatif_hypothetical_pnl_pips", None),
        }

    def is_postgres_session(self) -> bool:
        try:
            bind = (
                self._session.get_bind() if hasattr(self._session, "get_bind") else getattr(self._session, "bind", None)
            )
            dialect_name = getattr(getattr(bind, "dialect", None), "name", "")
            return bool(dialect_name and "postgres" in dialect_name)
        except Exception:
            return False

    async def detect_pgvector(self) -> bool:
        if not isinstance(self._session, AsyncSession):
            return False
        try:
            if not self.is_postgres_session():
                return False
            from sqlalchemy import text

            res = await self._session.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
            return res.scalar() is not None
        except Exception:
            return False

    async def query_symbol_precedents(
        self,
        clean_sym: str,
        limit: int,
        regime: Optional[str] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        import re

        from sqlalchemy import or_

        base_stmt = (
            select(DecisionReflection)
            .where(DecisionReflection.symbol == clean_sym)
            .where(DecisionReflection.decision.in_(["buy", "sell", "BUY", "SELL"]))
        )
        if as_of is not None:
            base_stmt = base_stmt.where(DecisionReflection.created_at <= as_of)

        rows: List[Any] = []
        if regime and str(regime).strip():
            raw_reg = str(regime).strip()
            if self.is_postgres_session():
                from sqlalchemy import func

                clean_terms = " & ".join(re.findall(r"\w+", raw_reg))
                ts_filter = (
                    func.to_tsquery("english", clean_terms) if clean_terms else func.plainto_tsquery("english", raw_reg)
                )
                reg_stmt = (
                    base_stmt.where(
                        or_(
                            DecisionReflection.search_vector.op("@@")(ts_filter),
                            DecisionReflection.reflection_text.ilike(f"%{raw_reg.lower()}%"),
                        )
                    )
                    .order_by(desc(DecisionReflection.created_at))
                    .limit(limit)
                )
                try:
                    rows.extend((await self._session.execute(reg_stmt)).scalars().all())
                except Exception:
                    import logging as _logging

                    _logging.getLogger("monika.suppressed").debug("suppressed")
            if not rows:
                tokens = [
                    t.strip().lower()
                    for t in raw_reg.replace("|", ",").replace(";", ",").split(",")
                    if len(t.strip()) >= 3
                ]
                conditions = [
                    DecisionReflection.reflection_text.ilike(f"%{raw_reg.lower()}%"),
                    DecisionReflection.rationale_summary.ilike(f"%{raw_reg.lower()}%"),
                ]
                for tok in tokens:
                    conditions.append(DecisionReflection.reflection_text.ilike(f"%{tok}%"))
                    conditions.append(DecisionReflection.rationale_summary.ilike(f"%{tok}%"))
                reg_stmt = base_stmt.where(or_(*conditions)).order_by(desc(DecisionReflection.created_at)).limit(limit)
                rows.extend((await self._session.execute(reg_stmt)).scalars().all())

        if len(rows) < limit:
            seen_ids = {r.id for r in rows}
            general_stmt = base_stmt.order_by(desc(DecisionReflection.created_at)).limit(limit * 2)
            for gr in (await self._session.execute(general_stmt)).scalars().all():
                if gr.id not in seen_ids:
                    rows.append(gr)
                    seen_ids.add(gr.id)
                    if len(rows) >= limit:
                        break
        return [self._reflection_full_dict(r) for r in rows]

    async def query_search_sparse_and_dense(
        self,
        query: str,
        limit: int,
        query_vector: Optional[List[float]] = None,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        import math
        import re

        from sqlalchemy import bindparam, or_, text

        if self.is_postgres_session():
            from sqlalchemy import func

            clean_terms = " & ".join(re.findall(r"\w+", query))
            ts_filter = (
                func.to_tsquery("english", clean_terms) if clean_terms else func.plainto_tsquery("english", query)
            )
            stmt = select(DecisionReflection).where(
                or_(
                    DecisionReflection.search_vector.op("@@")(ts_filter),
                    DecisionReflection.symbol == query.strip().upper(),
                )
            )
        else:
            search_pattern = f"%{query}%"
            stmt = select(DecisionReflection).where(
                or_(
                    DecisionReflection.symbol.ilike(search_pattern),
                    DecisionReflection.rationale_summary.ilike(search_pattern),
                    DecisionReflection.reflection_text.ilike(search_pattern),
                    DecisionReflection.alpha_lesson.ilike(search_pattern),
                )
            )
        if as_of is not None:
            stmt = stmt.where(DecisionReflection.created_at <= as_of)
        stmt = stmt.order_by(desc(DecisionReflection.created_at)).limit(limit * 2)
        sparse_rows = (await self._session.execute(stmt)).scalars().all()

        dense_rows: List[Any] = []
        if query_vector:
            if await self.detect_pgvector():
                try:
                    if not all(math.isfinite(float(x)) for x in query_vector):
                        raise ValueError("Non-finite query_vector element")
                    vec_literal = "[" + ",".join(str(float(x)) for x in query_vector) + "]"
                    pgv_stmt = select(DecisionReflection).where(DecisionReflection.embedding.isnot(None))
                    if as_of is not None:
                        pgv_stmt = pgv_stmt.where(DecisionReflection.created_at <= as_of)
                    pgv_stmt = pgv_stmt.order_by(
                        text("cast(embedding as text)::vector <=> cast(:vec as vector)").bindparams(
                            bindparam("vec", value=vec_literal)
                        )
                    ).limit(limit * 2)
                    dense_rows = list((await self._session.execute(pgv_stmt)).scalars().all())
                except Exception:
                    dense_rows = []
            if not dense_rows:
                dense_stmt = select(DecisionReflection).where(DecisionReflection.embedding.isnot(None))
                if as_of is not None:
                    dense_stmt = dense_stmt.where(DecisionReflection.created_at <= as_of)
                dense_stmt = dense_stmt.order_by(DecisionReflection.created_at.desc()).limit(1000)
                dense_rows = list((await self._session.execute(dense_stmt)).scalars().all())

        return {
            "sparse": [self._reflection_full_dict(r) for r in sparse_rows],
            "dense": [self._reflection_full_dict(r) for r in dense_rows],
        }

    async def query_symbol_precedents_candidates(
        self,
        clean_sym: str,
        query_vector: Optional[List[float]] = None,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        import math

        from sqlalchemy import bindparam, text

        stmt = (
            select(DecisionReflection)
            .where(DecisionReflection.symbol == clean_sym)
            .where(DecisionReflection.decision.in_(["buy", "sell", "BUY", "SELL"]))
        )
        if as_of is not None:
            stmt = stmt.where(DecisionReflection.created_at <= as_of)
        stmt = stmt.order_by(desc(DecisionReflection.created_at)).limit(30)
        candidates = list((await self._session.execute(stmt)).scalars().all())

        pgv_rows: List[Any] = []
        if query_vector and await self.detect_pgvector():
            try:
                if not all(math.isfinite(float(x)) for x in query_vector):
                    raise ValueError("Non-finite query_vector element")
                vec_str = "[" + ",".join(str(float(x)) for x in query_vector) + "]"
                pgv_cand_stmt = (
                    select(DecisionReflection)
                    .where(DecisionReflection.symbol == clean_sym)
                    .where(DecisionReflection.embedding.isnot(None))
                    .order_by(
                        text("cast(embedding as text)::vector <=> cast(:vec as vector)").bindparams(
                            bindparam("vec", value=vec_str)
                        )
                    )
                    .limit(30)
                )
                pgv_rows = list((await self._session.execute(pgv_cand_stmt)).scalars().all())
            except Exception:
                pgv_rows = []

        return {
            "candidates": [self._reflection_full_dict(r) for r in candidates],
            "pgv_dense": [self._reflection_full_dict(r) for r in pgv_rows],
        }

    async def index_reflection_fts(self, reflection_id: int, custom_text: Optional[str] = None) -> bool:
        from monika.infrastructure.database.safe_ops import safe_commit

        try:
            r = await self._session.get(DecisionReflection, reflection_id)
            if not r:
                return False
            parts = [
                r.symbol or "",
                r.decision or "",
                r.rationale_summary or "",
                r.exit_reason or "",
                r.reflection_text or "",
                r.alpha_lesson or "",
                r.specific_lesson or "",
                custom_text or "",
            ]
            combined_text = " ".join(filter(None, parts)).strip()
            if self.is_postgres_session():
                from sqlalchemy import func

                r.search_vector = func.to_tsvector("english", combined_text)
            else:
                r.search_vector = combined_text
            await safe_commit(self._session, label="index_reflection")
            return True
        except Exception:
            await self._session.rollback()
            return False

    async def update_reflection_outcome_db(self, reflection_id: int, outcome_data: Dict[str, Any]) -> bool:
        from datetime import timezone

        from monika.infrastructure.database.safe_ops import safe_commit

        try:
            r = await self._session.get(DecisionReflection, reflection_id)
            if not r:
                return False
            if "outcome_pnl_usd" in outcome_data:
                r.outcome_pnl_usd = float(outcome_data["outcome_pnl_usd"])
            if "exit_reason" in outcome_data:
                r.exit_reason = str(outcome_data["exit_reason"])
            if "was_profitable" in outcome_data:
                r.was_profitable = bool(outcome_data["was_profitable"])
            if "reflection_text" in outcome_data:
                r.reflection_text = str(outcome_data["reflection_text"])
            if "alpha_lesson" in outcome_data:
                r.alpha_lesson = str(outcome_data["alpha_lesson"])
            if "status" in outcome_data:
                r.status = str(outcome_data["status"])
            r.resolved_at = outcome_data.get("resolved_at") or datetime.now(timezone.utc)
            await safe_commit(self._session, label="update_reflection_outcome")
            return await self.index_reflection_fts(reflection_id)
        except Exception:
            await self._session.rollback()
            return False

    async def get_activity_logs_by_category(self, category: str, limit: int = 3) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import ActivityLog

        rows = (
            (
                await self._session.execute(
                    select(ActivityLog)
                    .where(ActivityLog.category == category)
                    .order_by(desc(ActivityLog.timestamp))
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [
            {
                "id": getattr(r, "id", None),
                "category": getattr(r, "category", ""),
                "description": getattr(r, "description", ""),
                "timestamp": getattr(r, "timestamp", None),
            }
            for r in rows
        ]
