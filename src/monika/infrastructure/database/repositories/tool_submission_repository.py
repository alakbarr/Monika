# ==============================================================================
# File: infrastructure/database/repositories/tool_submission_repository.py
# ==============================================================================

"""
SQLAlchemy Concrete Repository for ToolSubmissionStorePort (PR R3.4 Slice B).
"""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, AsyncContextManager, AsyncIterator, Optional

from sqlalchemy import select, update

from monika.domain.ports.tool_submission_store_port import (
    ToolAssetAnalysisPayload,
    ToolCreatedBrief,
    ToolSavedAnalysis,
    ToolSubmissionStorePort,
)
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import (
    AssetAnalysis,
    FundamentalBrief,
    SystemConfig,
    TradeTrigger,
)
from monika.infrastructure.database.repositories._tool_submission_market_queries import (
    _ToolSubmissionMarketQueryComponent,
)
from monika.infrastructure.database.repositories._tool_submission_queries import _ToolSubmissionMacroTradeQueryComponent

logger = logging.getLogger(__name__)


class SqlAlchemyToolSubmissionRepository(
    _ToolSubmissionMarketQueryComponent,
    _ToolSubmissionMacroTradeQueryComponent,
    ToolSubmissionStorePort,
):
    """Concrete SQLAlchemy store backing ToolExecutor and submission/validation/system mixins."""

    def open_tx(self) -> AsyncContextManager[object]:
        @asynccontextmanager
        async def _scope() -> AsyncIterator[object]:
            async with db_mod.get_session() as session:
                yield session

        return _scope()

    async def commit_tx(self, *, tx: object) -> None:
        session: Any = tx
        if session is not None:
            await session.commit()

    async def rollback_tx(self, *, tx: object) -> None:
        session: Any = tx
        if session is not None:
            await session.rollback()

    async def upsert_system_config(
        self,
        key: str,
        value: str,
        *,
        tx: object,
        commit: bool = True,
    ) -> None:
        session: Any = tx
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if cfg is not None:
            cfg.value = value
        else:
            session.add(SystemConfig(key=key, value=value))
        if commit:
            await session.commit()

    async def increment_system_config_counter(self, key: str, *, tx: object) -> int:
        session: Any = tx
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        if cfg is not None and cfg.value is not None:
            attempts = int(cfg.value) + 1
            cfg.value = str(attempts)
        else:
            attempts = 1
            session.add(SystemConfig(key=key, value="1"))
        await session.commit()
        return attempts

    async def cleanup_stale_tool_caches(
        self,
        *,
        now: datetime,
        max_age_seconds: int = 86400,
        tx: object,
    ) -> int:
        session: Any = tx
        cache_rows = (
            (await session.execute(select(SystemConfig).where(SystemConfig.key.like("cache_tool_%")))).scalars().all()
        )
        deleted = 0
        for row in cache_rows:
            try:
                if not row.value:
                    await session.delete(row)
                    deleted += 1
                    continue
                data = json.loads(row.value)
                cached_time = datetime.fromisoformat(data["timestamp"])
                if (now - cached_time).total_seconds() > max_age_seconds:
                    await session.delete(row)
                    deleted += 1
            except Exception:
                await session.delete(row)
                deleted += 1

        if deleted:
            await session.commit()
        return deleted

    async def create_fundamental_brief(
        self,
        *,
        generated_at: datetime,
        valid_until: datetime,
        content_markdown: str,
        structured_json: str,
        confidence: float,
        risk_sentiment: str,
        tx: object,
    ) -> ToolCreatedBrief:
        session: Any = tx
        brief = FundamentalBrief(
            generated_at=generated_at,
            valid_until=valid_until,
            content_markdown=content_markdown,
            structured_json=structured_json,
            confidence=confidence,
            risk_sentiment=risk_sentiment,
        )
        session.add(brief)
        await session.commit()
        await session.refresh(brief)
        return ToolCreatedBrief(brief_id=brief.id, record=brief)

    async def update_existing_asset_analysis(
        self,
        *,
        analysis_id: int,
        payload: ToolAssetAnalysisPayload,
        tx: object,
    ) -> Optional[ToolSavedAnalysis]:
        session: Any = tx
        existing = await session.get(AssetAnalysis, analysis_id)
        if existing is None:
            return None
        existing.generated_at = payload.generated_at
        existing.brief_id = payload.brief_id
        existing.decision = payload.decision
        existing.confidence = payload.confidence
        existing.entry_zone = payload.entry_zone
        existing.stop_loss = payload.stop_loss
        existing.take_profit = payload.take_profit
        existing.invalidation = payload.invalidation
        existing.invalidation_price = payload.invalidation_price
        existing.invalidation_direction = payload.invalidation_direction
        existing.reevaluation_trigger = payload.reevaluation_trigger
        existing.rationale = payload.rationale
        existing.priced_in_score = payload.priced_in_score
        existing.priced_in_override_justification = payload.priced_in_override_justification
        existing.confluence_score = payload.confluence_score
        existing.confluence_factors_json = payload.confluence_factors_json
        if payload.specialist_biases_json:
            existing.specialist_biases_json = payload.specialist_biases_json
        existing.context_snapshot_id = payload.context_snapshot_id
        existing.ssvp_cds_score_at_analysis = payload.ssvp_cds_score_at_analysis
        existing.decision_source = payload.decision_source
        if payload.source_strategy_id is not None:
            existing.source_strategy_id = payload.source_strategy_id
        elif not payload.has_playbook_id:
            existing.source_strategy_id = None
        await session.commit()
        return ToolSavedAnalysis(analysis_id=existing.id, decision=str(existing.decision))

    async def create_asset_analysis_and_flush(
        self,
        *,
        payload: ToolAssetAnalysisPayload,
        tx: object,
    ) -> Optional[int]:
        session: Any = tx
        analysis = AssetAnalysis(
            symbol=payload.symbol,
            generated_at=payload.generated_at,
            brief_id=payload.brief_id,
            decision=payload.decision,
            confidence=payload.confidence,
            entry_zone=payload.entry_zone,
            stop_loss=payload.stop_loss,
            take_profit=payload.take_profit,
            invalidation=payload.invalidation,
            invalidation_price=payload.invalidation_price,
            invalidation_direction=payload.invalidation_direction,
            reevaluation_trigger=payload.reevaluation_trigger,
            rationale=payload.rationale,
            priced_in_score=payload.priced_in_score,
            priced_in_override_justification=payload.priced_in_override_justification,
            confluence_score=payload.confluence_score,
            confluence_factors_json=payload.confluence_factors_json,
            specialist_biases_json=payload.specialist_biases_json,
            context_snapshot_id=payload.context_snapshot_id,
            ssvp_cds_score_at_analysis=payload.ssvp_cds_score_at_analysis,
            decision_source=payload.decision_source,
            source_strategy_id=payload.source_strategy_id,
        )
        if payload.price_at_analysis is not None:
            analysis.price_at_analysis = payload.price_at_analysis
        session.add(analysis)
        await session.flush()
        return analysis.id

    async def cancel_superseded_pending_triggers(
        self,
        *,
        symbol: str,
        exclude_analysis_id: Optional[int],
        tx: object,
    ) -> int:
        session: Any = tx
        prev_pending_stmt = (
            select(TradeTrigger.id)
            .join(AssetAnalysis, TradeTrigger.asset_analysis_id == AssetAnalysis.id)
            .where(AssetAnalysis.symbol == symbol)
            .where(TradeTrigger.status == "pending")
            .where(TradeTrigger.asset_analysis_id != exclude_analysis_id)
        )
        prev_trigger_ids = (await session.execute(prev_pending_stmt)).scalars().all()
        if prev_trigger_ids:
            await session.execute(
                update(TradeTrigger).where(TradeTrigger.id.in_(prev_trigger_ids)).values(status="cancelled")
            )
        return len(prev_trigger_ids)

    async def add_trade_trigger(
        self,
        *,
        asset_analysis_id: Optional[int],
        trigger_type: str,
        condition_json: str,
        status: str = "pending",
        tx: object,
    ) -> None:
        session: Any = tx
        trigger = TradeTrigger(
            asset_analysis_id=asset_analysis_id,
            trigger_type=trigger_type,
            condition_json=condition_json,
            status=status,
        )
        session.add(trigger)


__all__ = ["SqlAlchemyToolSubmissionRepository"]

_ToolSubmissionMacroTradeQueryMixin = _ToolSubmissionMacroTradeQueryComponent
