# ==============================================================================
# File: infrastructure/database/repositories/calibration_validation_repository.py
# ==============================================================================

"""SQLAlchemy repository implementing `CalibrationValidationStorePort`."""

from __future__ import annotations

import contextlib
import json
import logging
from datetime import date, datetime, timedelta
from typing import Any, Optional, Sequence

from sqlalchemy import func, select

from monika.domain.ports.calibration_validation_store_port import (
    CalibrationValidationStorePort,
    CdsTradeOutcomeRecord,
    ConfidenceOutcomeRecord,
    FreshnessChainTimestamps,
    MacroFreshnessTimestamps,
    ResolvedPrescreenSkipRecord,
)
from monika.infrastructure.database.models import (
    AssetAnalysis,
    COTReport,
    DXYData,
    EconomicCalendar,
    FedWatchProbability,
    FundamentalBrief,
    NewsItem,
    PaperTradeRecord,
    PrescreenLog,
    PriceOHLCV,
    SystemConfig,
    TechnicalIndicator,
    TreasuryYield,
    VIXData,
)

logger = logging.getLogger("TradingAgent.CalibrationValidationRepository")


def _savepoint(tx: Any) -> Any:
    """Use nested SAVEPOINT when supported so read failures never abort caller transactions."""
    from monika.infrastructure.database.safe_ops import isolated_savepoint

    return isolated_savepoint(tx)


def _first_nonempty_str(*values: object) -> str:
    for val in values:
        if isinstance(val, str) and val:
            return val
    return ""


class SqlAlchemyCalibrationValidationRepository(CalibrationValidationStorePort):
    """Concrete SQLAlchemy store for calibration and temporal/freshness validation workflows."""

    async def get_system_config_value(self, key: str, *, tx: object) -> Optional[str]:
        session: Any = tx
        res = await session.execute(select(SystemConfig).where(SystemConfig.key == key))
        cfg = res.scalar_one_or_none() if hasattr(res, "scalar_one_or_none") else None
        if cfg is not None and hasattr(cfg, "value") and isinstance(cfg.value, str):
            return cfg.value
        return None

    async def upsert_system_config_value(
        self,
        key: str,
        value: str,
        *,
        tx: object,
        commit: bool = False,
    ) -> None:
        session: Any = tx
        res = await session.execute(select(SystemConfig).where(SystemConfig.key == key))
        cfg = res.scalar_one_or_none() if hasattr(res, "scalar_one_or_none") else None
        if cfg is not None:
            cfg.value = value
        else:
            session.add(SystemConfig(key=key, value=value))
        if commit:
            await session.commit()

    async def bump_float_system_config(
        self,
        key: str,
        *,
        default_value: float,
        delta: float,
        max_value: float,
        tx: object,
    ) -> tuple[float, float]:
        session: Any = tx
        res = await session.execute(select(SystemConfig).where(SystemConfig.key == key))
        cfg = res.scalar_one_or_none() if hasattr(res, "scalar_one_or_none") else None
        current = float(cfg.value) if (cfg is not None and getattr(cfg, "value", None)) else float(default_value)
        new_val = min(float(max_value), current + float(delta))
        if cfg is not None:
            cfg.value = str(new_val)
        else:
            session.add(SystemConfig(key=key, value=str(new_val)))
        await session.commit()
        return current, new_val

    async def commit_tx(self, tx: object) -> None:
        session: Any = tx
        await session.commit()

    async def list_cds_calibration_outcomes(
        self,
        *,
        since: datetime,
        as_of: datetime,
        exit_reasons: Sequence[str],
        tx: object,
    ) -> list[CdsTradeOutcomeRecord]:
        session: Any = tx
        rows = (
            await session.execute(
                select(AssetAnalysis, PaperTradeRecord)
                .outerjoin(PaperTradeRecord, AssetAnalysis.id == PaperTradeRecord.analysis_id)
                .where(PaperTradeRecord.status == "closed")
                .where(PaperTradeRecord.closed_at >= since)
                .where(PaperTradeRecord.closed_at <= as_of)
                .where(PaperTradeRecord.exit_reason.in_(list(exit_reasons)))
                .where(AssetAnalysis.ssvp_cds_score_at_analysis.isnot(None))
            )
        ).all()
        outcomes: list[CdsTradeOutcomeRecord] = []
        for analysis, trade in rows:
            cds = getattr(analysis, "ssvp_cds_score_at_analysis", None)
            if cds is None:
                continue
            raw_pnl = getattr(trade, "pnl_pct", None)
            outcomes.append(
                CdsTradeOutcomeRecord(
                    cds_score=float(cds),
                    pnl_pct=float(raw_pnl) if raw_pnl is not None else None,
                    exit_reason=str(trade.exit_reason) if getattr(trade, "exit_reason", None) is not None else None,
                )
            )
        return outcomes

    async def list_confidence_calibration_outcomes(
        self,
        *,
        exit_reasons: Sequence[str],
        tx: object,
    ) -> list[ConfidenceOutcomeRecord]:
        session: Any = tx
        rows = (
            await session.execute(
                select(PaperTradeRecord, AssetAnalysis)
                .outerjoin(AssetAnalysis, PaperTradeRecord.analysis_id == AssetAnalysis.id)
                .where(PaperTradeRecord.status == "closed")
                .where(PaperTradeRecord.exit_reason.in_(list(exit_reasons)))
                .where(AssetAnalysis.confidence.isnot(None))
                .order_by(PaperTradeRecord.closed_at.asc(), PaperTradeRecord.id.asc())
            )
        ).all()
        outcomes: list[ConfidenceOutcomeRecord] = []
        for record, analysis in rows:
            if not analysis or getattr(analysis, "confidence", None) is None:
                continue
            raw_pnl = getattr(record, "pnl_pct", None)
            pnl_pct = float(raw_pnl) if isinstance(raw_pnl, (int, float)) and not isinstance(raw_pnl, bool) else None
            market_regime = _first_nonempty_str(
                getattr(record, "market_regime", None),
                getattr(analysis, "market_regime_at_analysis", None),
                getattr(analysis, "market_regime", None),
            )
            outcomes.append(
                ConfidenceOutcomeRecord(
                    confidence=float(analysis.confidence),
                    exit_reason=str(getattr(record, "exit_reason", "") or ""),
                    market_regime=market_regime,
                    pnl_pct=pnl_pct,
                )
            )
        return outcomes

    async def resolve_pending_prescreen_logs(
        self,
        *,
        cutoff: datetime,
        limit: int = 200,
        tx: object,
    ) -> int:
        session: Any = tx
        pending = (
            (
                await session.execute(
                    select(PrescreenLog)
                    .where(PrescreenLog.resolved.is_(False))
                    .where(PrescreenLog.checked_at <= cutoff)
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        resolved = 0
        for log in pending:
            target_time = log.checked_at + timedelta(hours=4)
            bar = (
                await session.execute(
                    select(PriceOHLCV)
                    .where(PriceOHLCV.symbol == log.symbol)
                    .where(PriceOHLCV.timeframe == "H4")
                    .where(PriceOHLCV.timestamp >= target_time - timedelta(hours=2))
                    .where(PriceOHLCV.timestamp <= target_time + timedelta(hours=2))
                    .order_by(PriceOHLCV.timestamp.asc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if bar is not None:
                log.price_4h_after = bar.close
            log.resolved = True
            resolved += 1
        if resolved:
            await session.commit()
        return resolved

    async def list_resolved_prescreen_skips(
        self,
        *,
        limit: int = 300,
        tx: object,
    ) -> list[ResolvedPrescreenSkipRecord]:
        session: Any = tx
        skips = (
            (
                await session.execute(
                    select(PrescreenLog)
                    .where(PrescreenLog.decision == "skip")
                    .where(PrescreenLog.resolved.is_(True))
                    .where(PrescreenLog.price_4h_after.isnot(None))
                    .order_by(PrescreenLog.checked_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )
        return [
            ResolvedPrescreenSkipRecord(
                symbol=str(log.symbol),
                reason=str(log.reason or ""),
                price_at_check=float(log.price_at_check) if log.price_at_check is not None else None,
                price_4h_after=float(log.price_4h_after),
            )
            for log in skips
            if log.price_4h_after is not None
        ]

    async def get_symbol_atr_pct(self, symbol: str, *, tx: object) -> float:
        session: Any = tx
        try:
            async with _savepoint(session):
                atr_row = (
                    await session.execute(
                        select(TechnicalIndicator)
                        .where(TechnicalIndicator.symbol == symbol)
                        .where(TechnicalIndicator.timeframe == "H4")
                        .where(TechnicalIndicator.indicator_name == "ATR_14")
                        .order_by(TechnicalIndicator.timestamp.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                if atr_row and atr_row.value_json:
                    data = json.loads(atr_row.value_json)
                    atr_val = float(data.get("atr", data.get("value", 0)) if isinstance(data, dict) else float(data))
                    price_row = (
                        await session.execute(
                            select(PriceOHLCV.close)
                            .where(PriceOHLCV.symbol == symbol)
                            .order_by(PriceOHLCV.timestamp.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if price_row and float(price_row) > 0:
                        return (atr_val / float(price_row)) * 100.0
        except Exception as exc:
            logger.debug("ATR calibration baseline query fallback: %s", exc)

        try:
            async with _savepoint(session):
                recent_bars = (
                    (
                        await session.execute(
                            select(PriceOHLCV)
                            .where(PriceOHLCV.symbol == symbol)
                            .where(PriceOHLCV.timeframe == "H4")
                            .order_by(PriceOHLCV.timestamp.desc())
                            .limit(14)
                        )
                    )
                    .scalars()
                    .all()
                )
            if recent_bars and len(recent_bars) >= 5:
                avg_range = sum(abs(float(b.high) - float(b.low)) for b in recent_bars) / len(recent_bars)
                ref_close = float(recent_bars[0].close)
                if ref_close > 0:
                    return (avg_range / ref_close) * 100.0
        except Exception as exc:
            logger.debug("OHLCV range calibration fallback query skipped: %s", exc)

        return 0.5

    async def get_temporal_freshness_chain_timestamps(
        self,
        symbol: str,
        *,
        as_of: datetime,
        tx: object,
    ) -> FreshnessChainTimestamps:
        session: Any = tx
        h4_ts: Optional[datetime] = None
        cot_ts: Optional[date | datetime] = None
        brief_ts: Optional[datetime] = None
        vix_ts: Optional[date | datetime] = None

        try:
            async with _savepoint(session):
                ts_col = func.coalesce(PriceOHLCV.canonical_timestamp, PriceOHLCV.timestamp)
                h4_ts = (
                    await session.execute(
                        select(ts_col)
                        .where(PriceOHLCV.symbol == symbol)
                        .where(PriceOHLCV.timeframe == "H4")
                        .where(ts_col <= as_of)
                        .order_by(ts_col.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
        except Exception as e:
            logger.debug(f"H4 OHLCV timestamp fetch failed: {e}")

        try:
            async with _savepoint(session):
                cot_ts = (
                    await session.execute(
                        select(COTReport.report_date)
                        .where(COTReport.report_date <= as_of.date())
                        .order_by(COTReport.report_date.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
        except Exception as e:
            logger.debug(f"COT timestamp fetch failed: {e}")

        try:
            async with _savepoint(session):
                brief_ts = (
                    await session.execute(
                        select(FundamentalBrief.generated_at)
                        .where(FundamentalBrief.generated_at <= as_of)
                        .order_by(FundamentalBrief.generated_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
        except Exception as e:
            logger.debug(f"FundamentalBrief timestamp fetch failed: {e}")

        try:
            async with _savepoint(session):
                vix_ts = (
                    await session.execute(
                        select(VIXData.date).where(VIXData.date <= as_of.date()).order_by(VIXData.date.desc()).limit(1)
                    )
                ).scalar_one_or_none()
        except Exception as e:
            logger.debug(f"VIX timestamp fetch failed: {e}")

        return FreshnessChainTimestamps(
            h4_ohlcv=h4_ts,
            cot=cot_ts,
            fundamental_brief=brief_ts,
            vix=vix_ts,
        )

    async def get_latest_ohlcv_timestamp(
        self,
        symbol: str,
        timeframe: str,
        *,
        as_of: datetime,
        use_canonical: bool = True,
        tx: object,
    ) -> Optional[datetime]:
        session: Any = tx
        ts_col = (
            func.coalesce(PriceOHLCV.canonical_timestamp, PriceOHLCV.timestamp)
            if use_canonical
            else PriceOHLCV.timestamp
        )
        return (
            await session.execute(
                select(ts_col)
                .where(PriceOHLCV.symbol == symbol)
                .where(PriceOHLCV.timeframe == timeframe)
                .where(PriceOHLCV.timestamp <= as_of)
                .order_by(ts_col.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def get_latest_indicator_timestamp(
        self,
        symbol: str,
        timeframe: str,
        *,
        as_of: datetime,
        tx: object,
    ) -> Optional[datetime]:
        session: Any = tx
        return (
            await session.execute(
                select(TechnicalIndicator.timestamp)
                .where(TechnicalIndicator.symbol == symbol)
                .where(TechnicalIndicator.timeframe == timeframe)
                .where(TechnicalIndicator.timestamp <= as_of)
                .order_by(TechnicalIndicator.timestamp.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

    async def get_macro_freshness_timestamps(
        self,
        *,
        as_of: datetime,
        eod_cutoff: date,
        tx: object,
    ) -> MacroFreshnessTimestamps:
        session: Any = tx
        latest_news = (
            await session.execute(select(func.max(NewsItem.fetched_at)).where(NewsItem.fetched_at <= as_of))
        ).scalar_one_or_none()
        latest_cal = (
            await session.execute(
                select(func.max(EconomicCalendar.event_time)).where(EconomicCalendar.event_time <= as_of)
            )
        ).scalar_one_or_none()
        latest_vix = (
            await session.execute(select(func.max(VIXData.date)).where(VIXData.date <= eod_cutoff))
        ).scalar_one_or_none()
        latest_yield = (
            await session.execute(select(func.max(TreasuryYield.date)).where(TreasuryYield.date <= eod_cutoff))
        ).scalar_one_or_none()
        latest_dxy = (
            await session.execute(select(func.max(DXYData.date)).where(DXYData.date <= eod_cutoff))
        ).scalar_one_or_none()
        latest_cot = (
            await session.execute(select(func.max(COTReport.report_date)).where(COTReport.report_date <= as_of.date()))
        ).scalar_one_or_none()
        latest_fedwatch = (
            await session.execute(
                select(func.max(FedWatchProbability.fetched_at)).where(FedWatchProbability.fetched_at <= as_of)
            )
        ).scalar_one_or_none()
        return MacroFreshnessTimestamps(
            latest_news=latest_news,
            latest_calendar=latest_cal,
            latest_vix=latest_vix,
            latest_yield=latest_yield,
            latest_dxy=latest_dxy,
            latest_cot=latest_cot,
            latest_fedwatch=latest_fedwatch,
        )


__all__ = ["SqlAlchemyCalibrationValidationRepository"]
