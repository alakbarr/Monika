"""Extracted FundamentalBrief query and serialization helpers for ServiceDashboardQueryRepository."""

from __future__ import annotations

import logging
from typing import Any, Optional

from sqlalchemy import select

from monika.core.serialization import fast_json
from monika.infrastructure.database.models import FundamentalBrief

logger = logging.getLogger("Monika.Infrastructure.DashboardBriefQueries")


def serialize_fundamental_brief(brief: FundamentalBrief) -> dict[str, object]:
    """Serialize a FundamentalBrief ORM entity including macro debate metadata."""
    structured: Any = None
    if brief.structured_json:
        try:
            structured = fast_json.loads(brief.structured_json)
        except Exception:
            logger.debug("Brief structured_json parse skipped for brief id=%s", getattr(brief, "id", None))
    return {
        "id": brief.id,
        "generated_at": brief.generated_at.isoformat() if brief.generated_at else None,
        "valid_until": brief.valid_until.isoformat() if brief.valid_until else None,
        "content_markdown": brief.content_markdown or "",
        "structured": structured,
        "confidence": brief.confidence,
        "risk_sentiment": brief.risk_sentiment,
        "debate_bull_thesis": brief.debate_bull_thesis,
        "debate_bear_thesis": brief.debate_bear_thesis,
        "debate_winner": brief.debate_winner,
    }


async def fetch_latest_brief(session: Any) -> Optional[dict[str, object]]:
    """Fetch the most recent FundamentalBrief row serialized for the dashboard."""
    brief = (
        await session.execute(select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(1))
    ).scalar_one_or_none()
    if brief is None:
        return None
    return serialize_fundamental_brief(brief)


async def fetch_brief_history(session: Any, *, limit: int = 20) -> list[dict[str, object]]:
    """Fetch recent FundamentalBrief rows ordered newest-first."""
    bounded_limit = max(1, min(int(limit), 50))
    rows = (
        (
            await session.execute(
                select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(bounded_limit)
            )
        )
        .scalars()
        .all()
    )
    return [serialize_fundamental_brief(row) for row in rows]


__all__ = [
    "fetch_brief_history",
    "fetch_latest_brief",
    "serialize_fundamental_brief",
]
