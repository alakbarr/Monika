# ==============================================================================
# File: infrastructure/database/repositories/analytics_query_repository.py
# ==============================================================================

"""SQLAlchemy implementation of AnalyticsQueryStorePort."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import json
import math
from typing import Any, Optional, Sequence

from sqlalchemy import delete, func, select

from monika.domain.ports.analytics_store_port import (
    AnalysisDirectionSample,
    AnalyticsQueryStorePort,
    AutopsyContext,
    BriefSample,
    CandidateLessonRecord,
    ClosedTradeSummary,
    ClosedTradeWithAnalysis,
    NewsOutcomeRecord,
)
from monika.infrastructure.database.models import (
    AssetAnalysis,
    CandidateLesson,
    FundamentalBrief,
    NewsClassificationOutcome,
    NewsItem,
    PaperTradeRecord,
    PriceOHLCV,
    SystemConfig,
    TechnicalIndicator,
    VIXData,
)


def _opt_float(val: object) -> Optional[float]:
    return float(val) if isinstance(val, (int, float, Decimal)) and not isinstance(val, bool) else None


def _opt_int(val: object) -> Optional[int]:
    return int(val) if isinstance(val, (int, float, Decimal)) and not isinstance(val, bool) else None


def _opt_str(val: object) -> Optional[str]:
    return val if isinstance(val, str) and val else None


def _to_closed_summary(trade: Any) -> ClosedTradeSummary:
    raw_id = _opt_int(getattr(trade, "id", None))
    raw_symbol = _opt_str(getattr(trade, "symbol", None))
    raw_dir = _opt_str(getattr(trade, "direction", None))
    raw_entry = _opt_float(getattr(trade, "entry_price", None))
    raw_status = _opt_str(getattr(trade, "accounting_status", None))
    return ClosedTradeSummary(
        trade_id=raw_id if raw_id is not None else 0,
        symbol=raw_symbol if raw_symbol is not None else "",
        direction=raw_dir if raw_dir is not None else "",
        entry_price=raw_entry if raw_entry is not None else 0.0,
        stop_loss=_opt_float(getattr(trade, "stop_loss", None)),
        take_profit=_opt_float(getattr(trade, "take_profit", None)),
        pnl_pct=_opt_float(getattr(trade, "pnl_pct", None)),
        exit_reason=_opt_str(getattr(trade, "exit_reason", None)),
        opened_at=getattr(trade, "opened_at", None),
        closed_at=getattr(trade, "closed_at", None),
        holding_hours=_opt_float(getattr(trade, "holding_hours", None)),
        source_strategy_id=_opt_str(getattr(trade, "source_strategy_id", None)),
        accounting_status=raw_status if raw_status is not None else "ok",
        analysis_id=_opt_int(getattr(trade, "analysis_id", None)),
        detection_method=_opt_str(getattr(trade, "detection_method", None)),
        decision_source=_opt_str(getattr(trade, "decision_source", None)),
        confluence_factors_json=_opt_str(getattr(trade, "confluence_factors_json", None)),
    )


class SqlAlchemyAnalyticsQueryRepository(AnalyticsQueryStorePort):
    """Concrete SQLAlchemy store for analytics trackers, performance review, and autopsy."""

    async def get_config_value(self, key: str, *, tx: Optional[object] = None) -> Optional[str]:
        session: Any = tx
        if session is None:
            return None
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        return str(cfg.value) if cfg is not None and cfg.value is not None else None

    async def upsert_config_value(
        self,
        key: str,
        value: str,
        *,
        description: Optional[str] = None,
        commit: bool = True,
        known_absent: bool = False,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        cfg = (
            None
            if known_absent
            else (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        )
        if cfg is not None:
            cfg.value = value
            if description is not None:
                cfg.description = description
        else:
            row = SystemConfig(key=key, value=value)
            if description is not None:
                row.description = description
            session.add(row)
        if commit:
            await session.commit()
        else:
            await session.flush()

    async def list_configs_by_prefix(
        self,
        prefix: str,
        *,
        order_by_updated: bool = False,
        limit: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> list[tuple[str, str]]:
        session: Any = tx
        if session is None:
            return []
        stmt = select(SystemConfig).where(SystemConfig.key.like(f"{prefix}%"))
        if order_by_updated:
            stmt = stmt.order_by(SystemConfig.updated_at.desc())
        else:
            stmt = stmt.order_by(SystemConfig.key.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
        return [(str(r.key), str(r.value)) for r in rows if r.value is not None]

    async def prune_configs_by_prefix(
        self,
        prefix: str,
        *,
        keep_latest: int = 200,
        tx: Optional[object] = None,
    ) -> int:
        session: Any = tx
        if session is None:
            return 0
        stale_keys = (
            (
                await session.execute(
                    select(SystemConfig.key)
                    .where(SystemConfig.key.like(f"{prefix}%"))
                    .order_by(SystemConfig.updated_at.desc(), SystemConfig.key.desc())
                    .offset(keep_latest)
                )
            )
            .scalars()
            .all()
        )
        valid_keys = [k for k in stale_keys if isinstance(k, str) and k.startswith(prefix)]
        if valid_keys:
            await session.execute(delete(SystemConfig).where(SystemConfig.key.in_(valid_keys)))
        return len(valid_keys)

    async def list_closed_trades(
        self,
        *,
        symbol: Optional[str] = None,
        symbol_candidates: Optional[Sequence[str]] = None,
        strategy_id: Optional[str] = None,
        exit_reasons: Optional[Sequence[str]] = None,
        closed_after: Optional[datetime] = None,
        closed_before: Optional[datetime] = None,
        closed_gte: Optional[datetime] = None,
        closed_lt: Optional[datetime] = None,
        order_asc: bool = False,
        limit: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> list[ClosedTradeSummary]:
        session: Any = tx
        if session is None:
            return []
        stmt = select(PaperTradeRecord).where(PaperTradeRecord.status == "closed")
        if symbol is not None:
            stmt = stmt.where(PaperTradeRecord.symbol == symbol)
        if symbol_candidates:
            stmt = stmt.where(PaperTradeRecord.symbol.in_(list(symbol_candidates)))
        if strategy_id is not None:
            stmt = stmt.where(func.lower(func.trim(PaperTradeRecord.source_strategy_id)) == strategy_id)
        if exit_reasons:
            stmt = stmt.where(PaperTradeRecord.exit_reason.in_(list(exit_reasons)))
        if closed_after is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at > closed_after)
        if closed_before is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at <= closed_before)
        if closed_gte is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at >= closed_gte)
        if closed_lt is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at < closed_lt)
        stmt = stmt.order_by(PaperTradeRecord.closed_at.asc() if order_asc else PaperTradeRecord.closed_at.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await session.execute(stmt)).scalars().all()
        return [_to_closed_summary(r) for r in rows]

    async def get_closed_trade_by_analysis_id(
        self,
        analysis_id: int,
        *,
        closed_since: datetime,
        tx: Optional[object] = None,
    ) -> Optional[ClosedTradeSummary]:
        session: Any = tx
        if session is None:
            return None
        row = (
            await session.execute(
                select(PaperTradeRecord)
                .where(PaperTradeRecord.analysis_id == analysis_id)
                .where(PaperTradeRecord.status == "closed")
                .where(PaperTradeRecord.closed_at >= closed_since)
                .limit(1)
            )
        ).scalar_one_or_none()
        return _to_closed_summary(row) if row is not None else None

    async def list_closed_trades_with_analysis(
        self,
        *,
        closed_since: Optional[datetime] = None,
        closed_until: Optional[datetime] = None,
        exit_reasons: Optional[Sequence[str]] = None,
        decision_source: Optional[str] = None,
        require_cds: bool = False,
        require_specialist_biases: bool = False,
        require_confluence_score: bool = False,
        inner_join: bool = False,
        order_asc: bool = False,
        order_desc: bool = False,
        limit: Optional[int] = None,
        tx: Optional[object] = None,
    ) -> list[ClosedTradeWithAnalysis]:
        session: Any = tx
        if session is None:
            return []
        stmt = select(PaperTradeRecord, AssetAnalysis)
        if inner_join:
            stmt = stmt.join(AssetAnalysis, PaperTradeRecord.analysis_id == AssetAnalysis.id)
        else:
            stmt = stmt.outerjoin(AssetAnalysis, PaperTradeRecord.analysis_id == AssetAnalysis.id)
        stmt = stmt.where(PaperTradeRecord.status == "closed")
        if closed_since is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at >= closed_since)
        if closed_until is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at <= closed_until)
        if exit_reasons:
            stmt = stmt.where(PaperTradeRecord.exit_reason.in_(list(exit_reasons)))
        if decision_source is not None:
            stmt = stmt.where(AssetAnalysis.decision_source == decision_source)
        if require_cds:
            stmt = stmt.where(AssetAnalysis.ssvp_cds_score_at_analysis.isnot(None))
        if require_specialist_biases:
            stmt = stmt.where(AssetAnalysis.specialist_biases_json.isnot(None))
        if require_confluence_score:
            stmt = stmt.where(AssetAnalysis.confluence_score.is_not(None))
        if order_asc:
            stmt = stmt.order_by(PaperTradeRecord.closed_at.asc(), PaperTradeRecord.id.asc())
        elif order_desc:
            stmt = stmt.order_by(PaperTradeRecord.closed_at.desc(), PaperTradeRecord.id.desc())
        if limit is not None and int(limit) > 0:
            stmt = stmt.limit(int(limit))
        rows = (await session.execute(stmt)).all()
        out: list[ClosedTradeWithAnalysis] = []
        for trade, analysis in rows:
            out.append(
                ClosedTradeWithAnalysis(
                    trade=_to_closed_summary(trade),
                    decision=_opt_str(getattr(analysis, "decision", None)) if analysis is not None else None,
                    decision_source=_opt_str(getattr(analysis, "decision_source", None))
                    if analysis is not None
                    else None,
                    was_debate_modified=bool(getattr(analysis, "was_debate_modified", False))
                    if analysis is not None and isinstance(getattr(analysis, "was_debate_modified", False), bool)
                    else False,
                    confluence_score=_opt_int(getattr(analysis, "confluence_score", None))
                    if analysis is not None
                    else None,
                    confluence_factors_json=_opt_str(getattr(analysis, "confluence_factors_json", None))
                    if analysis is not None
                    else None,
                    priced_in_score=_opt_int(getattr(analysis, "priced_in_score", None))
                    if analysis is not None
                    else None,
                    ssvp_cds_score_at_analysis=_opt_float(getattr(analysis, "ssvp_cds_score_at_analysis", None))
                    if analysis is not None
                    else None,
                    specialist_biases_json=_opt_str(getattr(analysis, "specialist_biases_json", None))
                    if analysis is not None
                    else None,
                    analysis_source_strategy_id=_opt_str(getattr(analysis, "source_strategy_id", None))
                    if analysis is not None
                    else None,
                    analysis_symbol=_opt_str(getattr(analysis, "symbol", None)) if analysis is not None else None,
                    rationale=_opt_str(getattr(analysis, "rationale", None)) if analysis is not None else None,
                    confidence=_opt_float(getattr(analysis, "confidence", None)) if analysis is not None else None,
                )
            )
        return out

    async def list_direction_samples(
        self, *, since: datetime, tx: Optional[object] = None
    ) -> list[AnalysisDirectionSample]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            (
                await session.execute(
                    select(AssetAnalysis)
                    .where(AssetAnalysis.generated_at >= since)
                    .where(AssetAnalysis.decision.in_(["buy", "sell"]))
                    .where(AssetAnalysis.direction_correct_4h.is_not(None))
                )
            )
            .scalars()
            .all()
        )
        return [
            AnalysisDirectionSample(
                symbol=str(a.symbol),
                decision=str(a.decision),
                confidence=float(a.confidence) if a.confidence is not None else None,
                direction_correct_4h=bool(a.direction_correct_4h) if a.direction_correct_4h is not None else None,
                direction_correct_24h=bool(a.direction_correct_24h) if a.direction_correct_24h is not None else None,
                generated_at=a.generated_at,
                confluence_score=int(a.confluence_score) if a.confluence_score is not None else None,
            )
            for a in rows
        ]

    async def list_confluence_score_samples(
        self, *, since: datetime, tx: Optional[object] = None
    ) -> list[tuple[datetime, int]]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            await session.execute(
                select(AssetAnalysis.generated_at, AssetAnalysis.confluence_score)
                .where(AssetAnalysis.generated_at >= since)
                .where(AssetAnalysis.confluence_score.is_not(None))
                .where(AssetAnalysis.decision.in_(["buy", "sell"]))
                .order_by(AssetAnalysis.generated_at.asc())
            )
        ).all()
        return [(r[0], int(r[1])) for r in rows if r[0] is not None and r[1] is not None]

    async def list_recent_briefs(
        self, *, since: datetime, limit: int = 100, tx: Optional[object] = None
    ) -> list[BriefSample]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            (
                await session.execute(
                    select(FundamentalBrief)
                    .where(FundamentalBrief.generated_at >= since)
                    .order_by(FundamentalBrief.generated_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [
            BriefSample(brief_id=int(b.id), generated_at=b.generated_at, structured_json=b.structured_json)
            for b in rows
        ]

    async def list_h4_closes(
        self,
        symbols: Sequence[str],
        *,
        since: datetime,
        tx: Optional[object] = None,
    ) -> list[tuple[str, datetime, float]]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            await session.execute(
                select(PriceOHLCV.symbol, PriceOHLCV.timestamp, PriceOHLCV.close)
                .where(PriceOHLCV.symbol.in_(list(symbols)))
                .where(PriceOHLCV.timeframe == "H4")
                .where(PriceOHLCV.timestamp >= since)
                .order_by(PriceOHLCV.timestamp.asc())
            )
        ).all()
        return [(str(s), ts, float(c)) for s, ts, c in rows if ts is not None and c is not None]

    async def get_latest_vix_close(
        self, *, on_or_before: Optional[datetime] = None, tx: Optional[object] = None
    ) -> Optional[float]:
        session: Any = tx
        if session is None:
            return None
        stmt = select(VIXData)
        if on_or_before is not None:
            stmt = stmt.where(VIXData.date <= on_or_before)
        row = (await session.execute(stmt.order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()
        return float(row.close) if row is not None and row.close is not None else None

    async def get_autopsy_context(
        self,
        analysis_id: int,
        *,
        opened_at: datetime,
        tx: Optional[object] = None,
    ) -> Optional[AutopsyContext]:
        session: Any = tx
        if session is None:
            return None
        analysis = (
            await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == analysis_id))
        ).scalar_one_or_none()
        if analysis is None:
            return None
        vix_close = await self.get_latest_vix_close(on_or_before=opened_at, tx=session)
        brief_gen_at: Optional[datetime] = None
        if analysis.brief_id:
            brief = await session.get(FundamentalBrief, analysis.brief_id)
            if brief is not None:
                brief_gen_at = brief.generated_at
        return AutopsyContext(
            analysis_id=int(analysis.id),
            brief_id=int(analysis.brief_id) if analysis.brief_id is not None else None,
            brief_generated_at=brief_gen_at,
            confluence_factors_json=analysis.confluence_factors_json,
            vix_close_at_entry=vix_close,
        )

    async def get_latest_symbol_close(
        self,
        symbol: str,
        *,
        timeframe: Optional[str] = None,
        tx: Optional[object] = None,
    ) -> Optional[float]:
        session: Any = tx
        if session is None:
            return None
        stmt = select(PriceOHLCV).where(PriceOHLCV.symbol == symbol)
        if timeframe is not None:
            stmt = stmt.where(PriceOHLCV.timeframe == timeframe)
        bar = (await session.execute(stmt.order_by(PriceOHLCV.timestamp.desc()).limit(1))).scalar_one_or_none()
        return float(bar.close) if bar is not None and bar.close is not None else None

    async def get_latest_h4_atr_json(self, symbol: str, *, tx: Optional[object] = None) -> Optional[str]:
        return await self.get_latest_atr_json(symbol, timeframe="H4", tx=tx)

    async def get_latest_atr_json(
        self, symbol: str, *, timeframe: str = "H1", tx: Optional[object] = None
    ) -> Optional[str]:
        session: Any = tx
        if session is None:
            return None
        val = (
            await session.execute(
                select(TechnicalIndicator.value_json)
                .where(
                    TechnicalIndicator.symbol == symbol,
                    TechnicalIndicator.timeframe == timeframe,
                    TechnicalIndicator.indicator_name == "ATR_14",
                )
                .order_by(TechnicalIndicator.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return str(val) if val is not None else None

    async def record_news_classification_outcome(
        self,
        *,
        news_item_id: int,
        symbol_checked: str,
        classified_impact: str,
        classified_at: datetime,
        price_at_classification: float,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        session.add(
            NewsClassificationOutcome(
                news_item_id=news_item_id,
                symbol_checked=symbol_checked,
                classified_impact=classified_impact,
                classified_at=classified_at,
                price_at_classification=price_at_classification,
            )
        )
        await session.commit()

    async def list_pending_news_outcomes(
        self, *, classified_before: datetime, limit: int = 200, tx: Optional[object] = None
    ) -> list[NewsOutcomeRecord]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            await session.execute(
                select(NewsClassificationOutcome, NewsItem.metadata_json)
                .outerjoin(NewsItem, NewsClassificationOutcome.news_item_id == NewsItem.id)
                .where(NewsClassificationOutcome.price_2h_after.is_(None))
                .where(NewsClassificationOutcome.checked_at.is_(None))
                .where(NewsClassificationOutcome.classified_at <= classified_before)
                .order_by(NewsClassificationOutcome.classified_at.desc())
                .limit(limit)
            )
        ).all()
        out: list[NewsOutcomeRecord] = []
        for row_item in rows:
            if isinstance(row_item, tuple) and len(row_item) == 2:
                r, raw_meta = row_item
            else:
                r, raw_meta = row_item[0], row_item[1] if len(row_item) > 1 else None
            conf_val: Optional[float] = None
            model_val: Optional[str] = None
            if isinstance(raw_meta, str) and raw_meta.strip():
                try:
                    parsed_meta = json.loads(raw_meta)
                except ValueError, TypeError:
                    parsed_meta = None
                if isinstance(parsed_meta, dict):
                    raw_c = parsed_meta.get("decision_confidence")
                    if isinstance(raw_c, (int, float)) and not isinstance(raw_c, bool) and math.isfinite(float(raw_c)):
                        conf_val = max(0.0, min(1.0, float(raw_c)))
                    raw_m = parsed_meta.get("decision_model")
                    if isinstance(raw_m, str) and raw_m.strip():
                        model_val = raw_m.strip()
            out.append(
                NewsOutcomeRecord(
                    outcome_id=int(r.id),
                    symbol_checked=str(r.symbol_checked),
                    classified_impact=str(r.classified_impact),
                    classified_at=r.classified_at,
                    price_at_classification=float(r.price_at_classification)
                    if r.price_at_classification is not None
                    else None,
                    price_2h_after=None,
                    move_pct_2h=None,
                    outcome_matched_classification=None,
                    checked_at=r.checked_at,
                    confidence=conf_val,
                    model_name=model_val,
                )
            )
        return out

    async def get_news_window_bar_close(
        self,
        symbol: str,
        *,
        start_time: datetime,
        end_time: datetime,
        tx: Optional[object] = None,
    ) -> Optional[float]:
        session: Any = tx
        if session is None:
            return None
        bar = (
            await session.execute(
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe.in_(["H1", "H4"]))
                .where(PriceOHLCV.timestamp >= start_time)
                .where(PriceOHLCV.timestamp <= end_time)
                .order_by(PriceOHLCV.timestamp.asc())
                .limit(1)
            )
        ).scalar_one_or_none()
        return float(bar.close) if bar is not None and bar.close is not None else None

    async def get_news_window_price_extrema(
        self,
        symbol: str,
        *,
        start_time: datetime,
        end_time: datetime,
        tx: Optional[object] = None,
    ) -> Optional[tuple[float, float, float]]:
        session: Any = tx
        if session is None:
            return None
        for tf in ("M15", "H1"):
            bars = (
                (
                    await session.execute(
                        select(PriceOHLCV)
                        .where(PriceOHLCV.symbol == symbol)
                        .where(PriceOHLCV.timeframe == tf)
                        .where(PriceOHLCV.timestamp >= start_time)
                        .where(PriceOHLCV.timestamp <= end_time)
                        .order_by(PriceOHLCV.timestamp.asc())
                    )
                )
                .scalars()
                .all()
            )
            valid = [b for b in bars if b.high is not None and b.low is not None and b.close is not None]
            if valid:
                max_high = max(float(b.high) for b in valid)
                min_low = min(float(b.low) for b in valid)
                last_close = float(valid[-1].close)
                return (max_high, min_low, last_close)
        return None

    async def mark_news_outcome_unresolvable(
        self,
        outcome_id: int,
        *,
        checked_at: datetime,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        rec = await session.get(NewsClassificationOutcome, outcome_id)
        if rec is None:
            return
        rec.checked_at = checked_at

    async def resolve_news_outcome(
        self,
        outcome_id: int,
        *,
        price_2h_after: float,
        move_pct_2h: float,
        outcome_matched: bool,
        checked_at: datetime,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        rec = await session.get(NewsClassificationOutcome, outcome_id)
        if rec is None:
            return
        rec.price_2h_after = price_2h_after
        rec.move_pct_2h = move_pct_2h
        rec.outcome_matched_classification = outcome_matched
        rec.checked_at = checked_at

    async def list_resolved_news_outcomes(
        self, *, classified_since: datetime, tx: Optional[object] = None
    ) -> list[NewsOutcomeRecord]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            (
                await session.execute(
                    select(NewsClassificationOutcome)
                    .where(NewsClassificationOutcome.checked_at.is_not(None))
                    .where(NewsClassificationOutcome.outcome_matched_classification.is_not(None))
                    .where(NewsClassificationOutcome.classified_at >= classified_since)
                )
            )
            .scalars()
            .all()
        )
        return [
            NewsOutcomeRecord(
                outcome_id=int(r.id),
                symbol_checked=str(r.symbol_checked),
                classified_impact=str(r.classified_impact),
                classified_at=r.classified_at,
                price_at_classification=float(r.price_at_classification)
                if r.price_at_classification is not None
                else None,
                price_2h_after=float(r.price_2h_after) if r.price_2h_after is not None else None,
                move_pct_2h=float(r.move_pct_2h) if r.move_pct_2h is not None else None,
                outcome_matched_classification=bool(r.outcome_matched_classification)
                if r.outcome_matched_classification is not None
                else None,
                checked_at=r.checked_at,
            )
            for r in rows
        ]

    async def list_shadow_candidate_lessons(self, *, tx: Optional[object] = None) -> list[CandidateLessonRecord]:
        session: Any = tx
        if session is None:
            return []
        rows = (
            (await session.execute(select(CandidateLesson).where(CandidateLesson.status == "shadow"))).scalars().all()
        )
        return [
            CandidateLessonRecord(
                lesson_id=_opt_int(getattr(c, "id", None)) or 0,
                symbol=_opt_str(getattr(c, "symbol", None)) or "",
                lesson_text=_opt_str(getattr(c, "lesson_text", None)) or "",
                proposed_at=c.proposed_at,
                condition_tags=_opt_str(getattr(c, "condition_tags", None)),
                trigger_condition=_opt_str(getattr(c, "trigger_condition", None)),
                status=_opt_str(getattr(c, "status", None)) or "",
            )
            for c in rows
        ]

    async def update_candidate_lesson(
        self,
        lesson_id: int,
        *,
        evaluated_trades_count: int,
        win_rate_delta: Optional[float] = None,
        status: Optional[str] = None,
        promoted_at: Optional[datetime] = None,
        rejection_reason: Optional[str] = None,
        tx: Optional[object] = None,
    ) -> None:
        session: Any = tx
        if session is None:
            return
        cand = await session.get(CandidateLesson, lesson_id)
        if cand is None:
            return
        cand.evaluated_trades_count = evaluated_trades_count
        if win_rate_delta is not None:
            cand.win_rate_delta = win_rate_delta
        if status is not None:
            cand.status = status
        if promoted_at is not None:
            cand.promoted_at = promoted_at
        if rejection_reason is not None:
            cand.rejection_reason = rejection_reason

    async def commit_tx(self, tx: Optional[object] = None) -> None:
        session: Any = tx
        if session is not None and hasattr(session, "commit"):
            await session.commit()


__all__ = ["SqlAlchemyAnalyticsQueryRepository"]
