"""
Harness Experience Repository.

Encapsulates PostgreSQL/SQLAlchemy database persistence for DomainExperienceLibrary
lessons and adopted HarnessTree snapshots.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import HarnessExperienceRecord


def _extract_composite_score(evidence: Mapping[str, Any]) -> float:
    raw = evidence.get("composite_score", 0.0)
    try:
        return float(raw) if raw is not None else 0.0
    except TypeError, ValueError:
        return 0.0


class HarnessExperienceRepository:
    """Repository managing HarnessExperienceRecord persistence and lookup."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def upsert_record(
        self,
        *,
        domain_slug: str,
        run_id: str,
        cue: str,
        lesson: str,
        evidence: Mapping[str, Any],
        tree_snapshot: Mapping[str, str],
        composite_score: Optional[float] = None,
        created_at: Optional[datetime] = None,
    ) -> HarnessExperienceRecord:
        """Insert or update a harness experience record keyed by (domain_slug, run_id)."""
        stmt = select(HarnessExperienceRecord).where(
            HarnessExperienceRecord.domain_slug == domain_slug,
            HarnessExperienceRecord.run_id == run_id,
        )
        res = await self.session.execute(stmt)
        existing = res.scalar_one_or_none()

        resolved_score = _extract_composite_score(evidence) if composite_score is None else float(composite_score)
        evidence_payload = dict(evidence)
        snapshot_payload = {str(k): str(v) for k, v in tree_snapshot.items()}

        if existing is not None:
            existing.cue = cue
            existing.lesson = lesson
            existing.evidence_json = evidence_payload
            existing.tree_snapshot = snapshot_payload
            existing.composite_score = resolved_score
            if created_at is not None:
                existing.created_at = created_at
            await self.session.flush()
            return existing

        record = HarnessExperienceRecord(
            domain_slug=domain_slug,
            run_id=run_id,
            cue=cue,
            lesson=lesson,
            evidence_json=evidence_payload,
            tree_snapshot=snapshot_payload,
            composite_score=resolved_score,
            created_at=created_at or datetime.now(UTC),
        )
        self.session.add(record)
        await self.session.flush()
        return record

    async def list_domains(self) -> list[str]:
        """List all distinct domain slugs stored in the database, sorted ascending."""
        stmt = select(HarnessExperienceRecord.domain_slug).distinct().order_by(HarnessExperienceRecord.domain_slug)
        res = await self.session.execute(stmt)
        return [str(row) for row in res.scalars().all()]

    async def list_entries(self, domain_slug: str) -> list[HarnessExperienceRecord]:
        """List all experience records for a domain ordered chronologically."""
        stmt = (
            select(HarnessExperienceRecord)
            .where(HarnessExperienceRecord.domain_slug == domain_slug)
            .order_by(HarnessExperienceRecord.created_at.asc(), HarnessExperienceRecord.id.asc())
        )
        res = await self.session.execute(stmt)
        return list(res.scalars().all())

    async def get_latest_entry(self, domain_slug: str) -> Optional[HarnessExperienceRecord]:
        """Return the most recently persisted experience record for a domain."""
        stmt = (
            select(HarnessExperienceRecord)
            .where(HarnessExperienceRecord.domain_slug == domain_slug)
            .order_by(HarnessExperienceRecord.created_at.desc(), HarnessExperienceRecord.id.desc())
            .limit(1)
        )
        res = await self.session.execute(stmt)
        return res.scalar_one_or_none()

    async def get_recent_lessons(
        self,
        domain_slug: str,
        max_lessons: int = 4,
    ) -> list[HarnessExperienceRecord]:
        """Return the latest N lessons for a domain ordered oldest-to-newest."""
        if max_lessons <= 0:
            return []
        stmt = (
            select(HarnessExperienceRecord)
            .where(HarnessExperienceRecord.domain_slug == domain_slug)
            .order_by(HarnessExperienceRecord.created_at.desc(), HarnessExperienceRecord.id.desc())
            .limit(max_lessons)
        )
        res = await self.session.execute(stmt)
        newest_first = list(res.scalars().all())
        newest_first.reverse()
        return newest_first
