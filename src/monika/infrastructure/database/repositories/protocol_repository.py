# ==============================================================================
# File: infrastructure/database/repositories/protocol_repository.py
# ==============================================================================

"""SQLAlchemy implementation of `ProtocolStorePort` with batched GROUP BY queries (`F6-CRIT-30`)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Optional, Sequence

from sqlalchemy import func, select

from monika.domain.ports.protocol_store_port import (
    BatchedTemporalTimestamps,
    ProtocolAnalysisDecision,
    ProtocolBarSample,
    ProtocolBriefRecord,
)
from monika.infrastructure.database.models import (
    AssetAnalysis,
    DXYData,
    FundamentalBrief,
    PaperTradeRecord,
    PriceOHLCV,
    SystemConfig,
    TechnicalIndicator,
    VIXData,
)


class SqlAlchemyProtocolRepository:
    """SQLAlchemy adapter backing `ProtocolStorePort`."""

    async def list_recent_h4_bars(
        self,
        symbol: str,
        *,
        limit: int = 20,
        tx: object,
    ) -> list[ProtocolBarSample]:
        session: Any = tx
        bars = (
            (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == symbol)
                    .where(PriceOHLCV.timeframe == "H4")
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [
            ProtocolBarSample(timestamp=b.timestamp, close=float(b.close))
            for b in reversed(bars)
            if getattr(b, "close", None) is not None
        ]

    async def list_h4_bars_around_time(
        self,
        symbol: str,
        *,
        center_time: datetime,
        window_hours: int = 4,
        tx: object,
    ) -> list[ProtocolBarSample]:
        session: Any = tx
        bars = (
            (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == symbol)
                    .where(PriceOHLCV.timeframe == "H4")
                    .where(PriceOHLCV.timestamp <= center_time + timedelta(hours=window_hours))
                    .where(PriceOHLCV.timestamp >= center_time - timedelta(hours=window_hours))
                )
            )
            .scalars()
            .all()
        )
        return [
            ProtocolBarSample(timestamp=b.timestamp, close=float(b.close))
            for b in bars
            if getattr(b, "close", None) is not None and getattr(b, "timestamp", None) is not None
        ]

    async def get_latest_h4_bar(
        self,
        symbol: str,
        *,
        tx: object,
    ) -> Optional[ProtocolBarSample]:
        session: Any = tx
        bar = (
            await session.execute(
                select(PriceOHLCV)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe == "H4")
                .order_by(PriceOHLCV.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if bar is None or getattr(bar, "close", None) is None:
            return None
        return ProtocolBarSample(timestamp=bar.timestamp, close=float(bar.close))

    async def get_batched_temporal_timestamps(
        self,
        symbols: Sequence[str],
        *,
        now: datetime,
        eod_cutoff: Optional[datetime] = None,
        include_vix: bool = True,
        tx: object,
    ) -> BatchedTemporalTimestamps:
        session: Any = tx
        sym_list = list(dict.fromkeys(symbols))
        h4_by_sym: dict[str, datetime] = {}
        ind_by_sym: dict[str, datetime] = {}

        if len(sym_list) == 1:
            sym = sym_list[0]
            h4_ts = (
                await session.execute(
                    select(PriceOHLCV.timestamp)
                    .where(PriceOHLCV.symbol == sym)
                    .where(PriceOHLCV.timeframe == "H4")
                    .where(PriceOHLCV.timestamp <= now)
                    .order_by(PriceOHLCV.timestamp.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if h4_ts is not None:
                h4_by_sym[sym] = h4_ts

            ind_ts = (
                await session.execute(
                    select(TechnicalIndicator.timestamp)
                    .where(TechnicalIndicator.symbol == sym)
                    .where(TechnicalIndicator.timeframe == "H4")
                    .where(TechnicalIndicator.timestamp <= now)
                    .order_by(TechnicalIndicator.timestamp.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if ind_ts is not None:
                ind_by_sym[sym] = ind_ts
        elif len(sym_list) > 1:
            h4_rows = (
                await session.execute(
                    select(PriceOHLCV.symbol, func.max(PriceOHLCV.timestamp).label("max_ts"))
                    .where(PriceOHLCV.symbol.in_(sym_list))
                    .where(PriceOHLCV.timeframe == "H4")
                    .where(PriceOHLCV.timestamp <= now)
                    .group_by(PriceOHLCV.symbol)
                )
            ).all()
            for row in h4_rows:
                if row[0] and row[1] is not None:
                    h4_by_sym[str(row[0])] = row[1]

            ind_rows = (
                await session.execute(
                    select(TechnicalIndicator.symbol, func.max(TechnicalIndicator.timestamp).label("max_ts"))
                    .where(TechnicalIndicator.symbol.in_(sym_list))
                    .where(TechnicalIndicator.timeframe == "H4")
                    .where(TechnicalIndicator.timestamp <= now)
                    .group_by(TechnicalIndicator.symbol)
                )
            ).all()
            for row in ind_rows:
                if row[0] and row[1] is not None:
                    ind_by_sym[str(row[0])] = row[1]

        brief_ts = (
            await session.execute(
                select(FundamentalBrief.generated_at)
                .where(FundamentalBrief.generated_at <= now)
                .order_by(FundamentalBrief.generated_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        vix_ts: Optional[object] = None
        if include_vix:
            cutoff = eod_cutoff or now
            vix_ts = (
                await session.execute(
                    select(VIXData.date).where(VIXData.date <= cutoff).order_by(VIXData.date.desc()).limit(1)
                )
            ).scalar_one_or_none()

        return BatchedTemporalTimestamps(
            brief_ts=brief_ts,
            vix_ts=vix_ts,
            h4_ohlcv_by_symbol=h4_by_sym,
            indicators_by_symbol=ind_by_sym,
        )

    async def list_recent_analysis_decisions(
        self,
        symbol: str,
        *,
        limit: int = 5,
        tx: object,
    ) -> list[ProtocolAnalysisDecision]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(AssetAnalysis)
                    .where(AssetAnalysis.symbol == symbol)
                    .where(AssetAnalysis.decision.in_(["buy", "sell", "wait", "avoid"]))
                    .order_by(AssetAnalysis.generated_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [
            ProtocolAnalysisDecision(
                decision=str(a.decision),
                generated_at=getattr(a, "generated_at", None),
            )
            for a in rows
        ]

    async def list_recent_briefs_since(
        self,
        *,
        cutoff: datetime,
        limit: int = 20,
        tx: object,
    ) -> list[ProtocolBriefRecord]:
        session: Any = tx
        rows = (
            (
                await session.execute(
                    select(FundamentalBrief)
                    .where(FundamentalBrief.generated_at >= cutoff)
                    .order_by(FundamentalBrief.generated_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [
            ProtocolBriefRecord(
                brief_id=getattr(b, "id", None),
                generated_at=getattr(b, "generated_at", None),
                structured_json=getattr(b, "structured_json", None),
                currency_bias=getattr(b, "currency_bias", None)
                if isinstance(getattr(b, "currency_bias", None), dict)
                else None,
            )
            for b in rows
        ]

    async def get_latest_brief(
        self,
        *,
        tx: object,
    ) -> Optional[ProtocolBriefRecord]:
        session: Any = tx
        brief = (
            await session.execute(select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(1))
        ).scalar_one_or_none()
        if brief is None:
            return None
        return ProtocolBriefRecord(
            brief_id=getattr(brief, "id", None),
            generated_at=getattr(brief, "generated_at", None),
            structured_json=getattr(brief, "structured_json", None),
            currency_bias=getattr(brief, "currency_bias", None)
            if isinstance(getattr(brief, "currency_bias", None), dict)
            else None,
        )

    async def list_recent_dxy_closes(
        self,
        *,
        eod_cutoff: Optional[datetime] = None,
        limit: int = 5,
        tx: object,
    ) -> list[float]:
        session: Any = tx
        stmt = select(DXYData)
        if eod_cutoff is not None:
            stmt = stmt.where(DXYData.date <= eod_cutoff)
        rows = (await session.execute(stmt.order_by(DXYData.date.desc()).limit(limit))).scalars().all()
        return [float(r.close) for r in rows if getattr(r, "close", None) is not None]

    async def get_latest_vix_sample(
        self,
        *,
        eod_cutoff: Optional[datetime] = None,
        tx: object,
    ) -> Optional[tuple[float, Optional[object]]]:
        session: Any = tx
        stmt = select(VIXData)
        if eod_cutoff is not None:
            stmt = stmt.where(VIXData.date <= eod_cutoff)
        vix = (await session.execute(stmt.order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()
        if vix is None or getattr(vix, "close", None) is None:
            return None
        return float(vix.close), getattr(vix, "date", None)

    async def list_analysis_snapshot_ids_since(
        self,
        *,
        cycle_start: datetime,
        tx: object,
    ) -> list[str]:
        session: Any = tx
        analyses = (
            (
                await session.execute(
                    select(AssetAnalysis)
                    .where(AssetAnalysis.generated_at >= cycle_start)
                    .where(AssetAnalysis.context_snapshot_id.is_not(None))
                )
            )
            .scalars()
            .all()
        )
        return [str(a.context_snapshot_id) for a in analyses if getattr(a, "context_snapshot_id", None)]

    async def get_system_config_value(
        self,
        key: str,
        *,
        tx: object,
    ) -> Optional[str]:
        session: Any = tx
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        return str(cfg.value) if cfg is not None and getattr(cfg, "value", None) is not None else None

    async def list_coherence_override_trades(
        self,
        *,
        since: datetime,
        exit_reasons: Sequence[str],
        tx: object,
    ) -> list[tuple[Optional[float], str]]:
        session: Any = tx
        records = (
            await session.execute(
                select(PaperTradeRecord, AssetAnalysis)
                .outerjoin(AssetAnalysis, PaperTradeRecord.analysis_id == AssetAnalysis.id)
                .where(PaperTradeRecord.closed_at >= since)
                .where(PaperTradeRecord.status == "closed")
                .where(PaperTradeRecord.exit_reason.in_(list(exit_reasons)))
            )
        ).all()
        return [
            (
                float(record.pnl_pct) if getattr(record, "pnl_pct", None) is not None else None,
                str(analysis.rationale or "") if analysis is not None else "",
            )
            for record, analysis in records
        ]


__all__ = ["SqlAlchemyProtocolRepository"]
