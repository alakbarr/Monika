"""SQLAlchemy 2.0 adapter implementing domain.ports.macro_data_port.MacroDataPort."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from monika.infrastructure.database.models import (
    CentralBankDocument,
    COTReport,
    DXYData,
    EconomicCalendar,
    EconomicReportDecomposition,
    FedWatchProbability,
    FundamentalBrief,
    InterestRate,
    MacroLiquidityCreditMetric,
    NewsDigest,
    TreasuryYield,
    VIXData,
)


class SqlAlchemyMacroDataRepository:
    """Concrete SQLAlchemy 2.0 implementation of MacroDataPort."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_interest_rates(
        self,
        currencies: Optional[List[str]] = None,
        as_of: Optional[datetime] = None,
        bank: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(InterestRate)
        if bank:
            stmt = stmt.where(InterestRate.bank == bank)
        if as_of is not None:
            stmt = stmt.where(InterestRate.effective_date <= as_of)
        rows = (await self._session.execute(stmt.order_by(desc(InterestRate.effective_date)))).scalars().all()
        return [
            {
                "bank": getattr(r, "bank", None),
                "rate_percent": float(getattr(r, "rate_percent", 0.0) or 0.0),
                "effective_date": getattr(r, "effective_date", None),
            }
            for r in rows
        ]

    async def get_treasury_yields(
        self,
        limit: int = 10,
        as_of: Optional[datetime] = None,
        tenor: Optional[str] = None,
        since: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(TreasuryYield)
        if tenor:
            stmt = stmt.where(TreasuryYield.tenor == tenor)
        if since is not None:
            stmt = stmt.where(TreasuryYield.date >= since)
        if as_of is not None:
            ref_d = as_of.date() if isinstance(as_of, datetime) else as_of
            stmt = stmt.where(TreasuryYield.date <= ref_d)
        rows = (await self._session.execute(stmt.order_by(desc(TreasuryYield.date)).limit(limit))).scalars().all()
        return [
            {
                "date": r.date,
                "tenor": getattr(r, "tenor", None),
                "yield_percent": getattr(r, "yield_percent", None),
            }
            for r in rows
        ]

    async def get_latest_vix(self, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        stmt = select(VIXData)
        if as_of is not None:
            stmt = stmt.where(VIXData.date <= as_of)
        row = (await self._session.execute(stmt.order_by(desc(VIXData.date)).limit(1))).scalar_one_or_none()
        if row is None:
            return None
        return {"date": getattr(row, "date", None), "close": float(getattr(row, "close", 0.0) or 0.0)}

    async def get_latest_dxy(self, limit: int = 5, as_of: Optional[datetime] = None) -> List[Dict[str, Any]]:
        stmt = select(DXYData)
        if as_of is not None:
            stmt = stmt.where(DXYData.date <= as_of)
        rows = (await self._session.execute(stmt.order_by(desc(DXYData.date)).limit(limit))).scalars().all()
        return [{"date": getattr(r, "date", None), "close": float(getattr(r, "close", 0.0) or 0.0)} for r in rows]

    async def get_cot_reports(
        self, cot_code: str, limit: int = 10, as_of: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        stmt = select(COTReport).where(COTReport.market_code == cot_code)
        if as_of is not None:
            ref_d = as_of.date() if isinstance(as_of, datetime) else as_of
            stmt = stmt.where(COTReport.report_date <= ref_d)
        rows = (await self._session.execute(stmt.order_by(desc(COTReport.report_date)).limit(limit))).scalars().all()
        return [
            {
                "market_code": getattr(r, "market_code", None),
                "report_date": r.report_date,
                "leveraged_long": getattr(r, "leveraged_long", None),
                "leveraged_short": getattr(r, "leveraged_short", None),
                "noncommercial_net": getattr(r, "noncommercial_net", None),
            }
            for r in rows
        ]

    async def get_fedwatch_probabilities(
        self, limit: int = 5, as_of: Optional[datetime] = None
    ) -> List[Dict[str, Any]]:
        stmt = select(FedWatchProbability)
        if as_of is not None:
            stmt = stmt.where(FedWatchProbability.fetched_at <= as_of)
        rows = (
            (await self._session.execute(stmt.order_by(desc(FedWatchProbability.fetched_at)).limit(limit)))
            .scalars()
            .all()
        )
        return [
            {
                "probabilities_json": getattr(r, "probabilities_json", None),
                "fetched_at": getattr(r, "fetched_at", None),
            }
            for r in rows
        ]

    async def get_news_digests(self, limit: int = 10, as_of: Optional[datetime] = None) -> List[Dict[str, Any]]:
        stmt = select(NewsDigest)
        if as_of is not None:
            stmt = stmt.where(NewsDigest.generated_at <= as_of)
        rows = (await self._session.execute(stmt.order_by(desc(NewsDigest.generated_at)).limit(limit))).scalars().all()
        return [
            {
                "id": r.id,
                "digest_text": getattr(r, "digest_text", ""),
                "generated_at": r.generated_at,
            }
            for r in rows
        ]

    async def get_economic_calendar(
        self,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(EconomicCalendar)
        if start_time is not None:
            stmt = stmt.where(EconomicCalendar.event_time >= start_time)
        if end_time is not None:
            stmt = stmt.where(EconomicCalendar.event_time <= end_time)
        elif as_of is not None:
            stmt = stmt.where(EconomicCalendar.event_time <= as_of)
        rows = (await self._session.execute(stmt.order_by(EconomicCalendar.event_time))).scalars().all()
        return [
            {
                "id": r.id,
                "event_name": r.event_name,
                "currency": r.currency,
                "impact": r.impact,
                "event_time": r.event_time,
                "actual": getattr(r, "actual", None),
                "forecast": getattr(r, "forecast", None),
                "surprise_score": getattr(r, "surprise_score", None),
            }
            for r in rows
        ]

    async def get_unscored_economic_events(self) -> List[Dict[str, Any]]:
        stmt = (
            select(EconomicCalendar)
            .where(EconomicCalendar.actual.is_not(None))
            .where(EconomicCalendar.forecast.is_not(None))
            .where(EconomicCalendar.surprise_score.is_(None))
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "id": r.id,
                "event_name": r.event_name,
                "currency": r.currency,
                "impact": r.impact,
                "event_time": r.event_time,
                "actual": r.actual,
                "forecast": r.forecast,
            }
            for r in rows
        ]

    async def update_economic_surprise_score(self, event_id: int, surprise_score: float) -> None:
        await self._session.execute(
            update(EconomicCalendar).where(EconomicCalendar.id == event_id).values(surprise_score=surprise_score)
        )
        await self._session.flush()

    async def get_central_bank_documents(
        self,
        bank: str = "FED",
        doc_type: Optional[str] = None,
        limit: int = 10,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(CentralBankDocument).where(CentralBankDocument.bank == bank)
        if doc_type:
            stmt = stmt.where(CentralBankDocument.doc_type == doc_type)
        if as_of is not None:
            stmt = stmt.where(CentralBankDocument.meeting_date <= as_of)
        rows = (
            (await self._session.execute(stmt.order_by(desc(CentralBankDocument.meeting_date)).limit(limit)))
            .scalars()
            .all()
        )
        return [
            {
                "bank": r.bank,
                "doc_type": r.doc_type,
                "meeting_date": r.meeting_date,
                "title": getattr(r, "title", ""),
                "raw_text": getattr(r, "raw_text", ""),
                "full_text": getattr(r, "full_text", ""),
                "paragraphs_json": getattr(r, "paragraphs_json", None),
                "summary": getattr(r, "summary", ""),
                "hawkish_dovish_score": getattr(r, "hawkish_dovish_score", None),
            }
            for r in rows
        ]

    async def get_macro_liquidity_metrics(
        self,
        metric_types: List[str],
        limit: int = 15,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(MacroLiquidityCreditMetric).where(MacroLiquidityCreditMetric.metric_type.in_(metric_types))
        if as_of is not None:
            stmt = stmt.where(MacroLiquidityCreditMetric.record_date <= as_of)
        rows = (
            (await self._session.execute(stmt.order_by(desc(MacroLiquidityCreditMetric.record_date)).limit(limit)))
            .scalars()
            .all()
        )
        return [
            {
                "metric_type": r.metric_type,
                "value": r.value,
                "change_value": getattr(r, "change_value", None),
                "regime": getattr(r, "regime", None),
                "unit": getattr(r, "unit", None),
                "metadata_json": getattr(r, "metadata_json", None),
                "record_date": getattr(r, "record_date", None),
            }
            for r in rows
        ]

    async def get_macro_indicators(
        self,
        country: Optional[str] = None,
        indicator_names: Optional[List[str]] = None,
        limit: int = 20,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        return []

    async def get_latest_fundamental_brief(self, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
        stmt = select(FundamentalBrief)
        if as_of is not None:
            stmt = stmt.where(FundamentalBrief.generated_at <= as_of)
        row = (
            await self._session.execute(stmt.order_by(desc(FundamentalBrief.generated_at)).limit(1))
        ).scalar_one_or_none()
        if row is None:
            return None
        return {
            "id": getattr(row, "id", None),
            "macro_regime": getattr(row, "macro_regime", None),
            "market_sentiment": getattr(row, "market_sentiment", None),
            "structured_json": getattr(row, "structured_json", None),
            "generated_at": getattr(row, "generated_at", None),
        }

    async def get_economic_report_decompositions(
        self,
        report_type: str,
        period: str,
        country: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        stmt = select(EconomicReportDecomposition).where(
            EconomicReportDecomposition.report_type == report_type,
            EconomicReportDecomposition.period == period,
        )
        if country is not None:
            stmt = stmt.where(EconomicReportDecomposition.country == country)
        rows = (await self._session.execute(stmt.order_by(EconomicReportDecomposition.id.asc()))).scalars().all()
        return [
            {
                "component_name": r.component_name,
                "category": r.category,
                "value_actual": getattr(r, "value_actual", None),
                "value_forecast": getattr(r, "value_forecast", None),
                "value_previous": getattr(r, "value_previous", None),
                "mom_change": getattr(r, "mom_change", None),
                "yoy_change": getattr(r, "yoy_change", None),
                "contribution_bps": getattr(r, "contribution_bps", None),
                "is_noise": getattr(r, "is_noise", False),
            }
            for r in rows
        ]
