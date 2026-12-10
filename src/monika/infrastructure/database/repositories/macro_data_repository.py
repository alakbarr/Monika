"""SQLAlchemy 2.0 adapter implementing domain.ports.macro_data_port.MacroDataPort."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy import desc, func, select, update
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
from monika.infrastructure.database.repositories._macro_equity_calendar_helpers import (
    normalize_utc_ts,
    persist_ticker_news_items,
    query_active_earnings_blackout,
    upsert_equity_earnings,
)


def _normalize_as_of_utc(as_of: Any) -> datetime:
    """Normalize date/datetime cutoffs so SQLite DateTime comparisons stay inclusive."""
    return normalize_utc_ts(as_of)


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
        self,
        cot_code: str,
        limit: int = 10,
        as_of: Optional[datetime] = None,
        publication_lag_days: int = 0,
    ) -> List[Dict[str, Any]]:
        from datetime import timedelta

        stmt = select(COTReport).where(COTReport.market_code == cot_code)
        if as_of is not None:
            cutoff = as_of - timedelta(days=max(0, int(publication_lag_days)))
            stmt = stmt.where(COTReport.report_date <= cutoff)
        rows = (await self._session.execute(stmt.order_by(desc(COTReport.report_date)).limit(limit))).scalars().all()
        return [
            {
                "market_code": getattr(r, "market_code", None),
                "report_date": r.report_date,
                "dealer_long": getattr(r, "dealer_long", None),
                "dealer_short": getattr(r, "dealer_short", None),
                "asset_mgr_long": getattr(r, "asset_mgr_long", None),
                "asset_mgr_short": getattr(r, "asset_mgr_short", None),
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
        currencies: Optional[List[str]] = None,
        impacts: Optional[List[str]] = None,
        has_surprise: Optional[bool] = None,
        limit: Optional[int] = None,
        desc_order: bool = False,
    ) -> List[Dict[str, Any]]:
        stmt = select(EconomicCalendar)
        if start_time is not None:
            stmt = stmt.where(EconomicCalendar.event_time >= start_time)
        if end_time is not None:
            stmt = stmt.where(EconomicCalendar.event_time <= end_time)
        elif as_of is not None:
            stmt = stmt.where(EconomicCalendar.event_time <= as_of)
        if currencies:
            stmt = stmt.where(EconomicCalendar.currency.in_(currencies))
        if impacts:
            stmt = stmt.where(EconomicCalendar.impact.in_(impacts))
        if has_surprise is True:
            stmt = stmt.where(EconomicCalendar.surprise_score.is_not(None))
        stmt = stmt.order_by(desc(EconomicCalendar.event_time) if desc_order else EconomicCalendar.event_time)
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "id": r.id,
                "event_name": r.event_name,
                "currency": r.currency,
                "impact": r.impact,
                "event_time": r.event_time,
                "actual": getattr(r, "actual", None),
                "forecast": getattr(r, "forecast", None),
                "previous": getattr(r, "previous", None),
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
            update(EconomicCalendar)
            .where(EconomicCalendar.id == event_id)
            .values(surprise_score=surprise_score, fetched_at=datetime.now(timezone.utc))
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
            "risk_sentiment": getattr(row, "risk_sentiment", None),
            "currency_bias": getattr(row, "currency_bias", None),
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

    async def get_news_items_window(
        self,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        limit: Optional[int] = None,
        impacts: Optional[List[str]] = None,
        currencies: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import NewsItem

        stmt = select(NewsItem)
        if start_time is not None:
            stmt = stmt.where(NewsItem.fetched_at >= start_time)
        if end_time is not None:
            stmt = stmt.where(NewsItem.fetched_at <= end_time)
        if impacts:
            stmt = stmt.where(NewsItem.impact.in_(impacts))
        stmt = stmt.order_by(NewsItem.fetched_at.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "id": getattr(r, "id", None),
                "title": getattr(r, "title", ""),
                "summary": getattr(r, "summary", ""),
                "source": getattr(r, "source", ""),
                "url": getattr(r, "url", ""),
                "impact": getattr(r, "impact", "LOW"),
                "currency_tags": getattr(r, "currency_tags", ""),
                "fetched_at": getattr(r, "fetched_at", None),
                "published_at": getattr(r, "published_at", None),
                "sentiment": getattr(r, "sentiment", None),
                "category": getattr(r, "category", None),
            }
            for r in rows
        ]

    async def save_news_digest_slice(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        from monika.infrastructure.database.models import NewsDigestSlice

        row = NewsDigestSlice(**payload)
        self._session.add(row)
        await self._session.commit()
        return {
            "id": getattr(row, "id", None),
            "period_start": getattr(row, "period_start", None),
            "period_end": getattr(row, "period_end", None),
            "generated_at": getattr(row, "generated_at", None),
            "trigger": getattr(row, "trigger", None),
            "period_hours": getattr(row, "period_hours", None),
            "items_processed": getattr(row, "items_processed", 0),
            "breaking_count": getattr(row, "breaking_count", 0),
            "high_count": getattr(row, "high_count", 0),
            "currency_sections": getattr(row, "currency_sections", "{}"),
            "metadata_json": getattr(row, "metadata_json", "{}"),
        }

    async def get_news_digest_slices(self, since: datetime, end_time: datetime) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import NewsDigestSlice

        stmt = (
            select(NewsDigestSlice)
            .where(NewsDigestSlice.period_end >= since)
            .where(NewsDigestSlice.period_end <= end_time)
            .order_by(NewsDigestSlice.period_start.asc())
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "id": getattr(r, "id", None),
                "period_start": getattr(r, "period_start", None),
                "period_end": getattr(r, "period_end", None),
                "generated_at": getattr(r, "generated_at", None),
                "trigger": getattr(r, "trigger", None),
                "period_hours": getattr(r, "period_hours", None),
                "items_processed": getattr(r, "items_processed", 0),
                "breaking_count": getattr(r, "breaking_count", 0),
                "high_count": getattr(r, "high_count", 0),
                "currency_sections": getattr(r, "currency_sections", "{}"),
                "metadata_json": getattr(r, "metadata_json", "{}"),
            }
            for r in rows
        ]

    async def save_news_digest(self, payload: Dict[str, Any]) -> None:
        from monika.infrastructure.database.models import NewsDigest

        self._session.add(NewsDigest(**payload))
        await self._session.commit()

    async def count_high_impact_news_since(self, since: datetime, end_time: datetime, currency: str) -> int:
        from sqlalchemy import func

        from monika.infrastructure.database.models import NewsItem

        cnt = (
            await self._session.execute(
                select(func.count(NewsItem.id))
                .where(NewsItem.fetched_at >= since)
                .where(NewsItem.fetched_at <= end_time)
                .where(
                    NewsItem.impact.in_(
                        ["BREAKING", "HIGH", "MEDIUM", "breaking", "high", "medium", "Breaking", "High", "Medium"]
                    )
                )
                .where(NewsItem.currency_tags.contains(currency))
            )
        ).scalar_one_or_none() or 0
        return int(cnt)

    async def get_all_cot_reports_until(self, as_of: Any) -> List[Dict[str, Any]]:
        cutoff = _normalize_as_of_utc(as_of)
        stmt = (
            select(COTReport)
            .where(COTReport.report_date <= cutoff)
            .order_by(COTReport.market_code, desc(COTReport.report_date))
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "market_code": getattr(r, "market_code", None),
                "market_name": getattr(r, "market_name", None),
                "report_date": getattr(r, "report_date", None),
                "asset_mgr_long": getattr(r, "asset_mgr_long", 0),
                "asset_mgr_short": getattr(r, "asset_mgr_short", 0),
                "leveraged_long": getattr(r, "leveraged_long", 0),
                "leveraged_short": getattr(r, "leveraged_short", 0),
                "noncommercial_long": getattr(r, "noncommercial_long", 0),
                "noncommercial_short": getattr(r, "noncommercial_short", 0),
                "open_interest": getattr(r, "open_interest", 0),
            }
            for r in rows
        ]

    async def get_max_cot_report_date(self, as_of: Any) -> Optional[Any]:
        cutoff = _normalize_as_of_utc(as_of)
        stmt = select(func.max(COTReport.report_date)).where(COTReport.report_date <= cutoff)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def get_latest_cot_fingerprint(self, as_of: Any) -> Dict[str, List[Any]]:
        cutoff = _normalize_as_of_utc(as_of)
        stmt = (
            select(
                COTReport.market_code,
                COTReport.report_date,
                COTReport.leveraged_long,
                COTReport.leveraged_short,
            )
            .where(COTReport.report_date <= cutoff)
            .order_by(COTReport.market_code, desc(COTReport.report_date), desc(COTReport.id))
        )
        rows = (await self._session.execute(stmt)).all()
        fingerprint: Dict[str, List[Any]] = {}
        for m_code, rep_dt, lev_long, lev_short in rows:
            if not m_code or m_code in fingerprint:
                continue
            rep_iso = rep_dt.date().isoformat() if isinstance(rep_dt, datetime) else str(rep_dt)
            fingerprint[str(m_code)] = [rep_iso, int(lev_long or 0), int(lev_short or 0)]
        return fingerprint

    async def get_surprise_fingerprint(self, as_of: datetime) -> List[Any]:
        cutoff = _normalize_as_of_utc(as_of)
        window_start = cutoff - timedelta(days=14)
        stmt = (
            select(
                func.count(EconomicCalendar.id),
                func.max(EconomicCalendar.event_time),
                func.coalesce(func.sum(EconomicCalendar.surprise_score), 0.0),
            )
            .where(EconomicCalendar.event_time >= window_start)
            .where(EconomicCalendar.event_time <= cutoff)
            .where(EconomicCalendar.surprise_score.is_not(None))
        )
        cnt, max_ev, score_sum = (await self._session.execute(stmt)).one()
        max_ev_str = (
            max_ev.isoformat() if isinstance(max_ev, datetime) else (str(max_ev) if max_ev is not None else None)
        )
        return [int(cnt or 0), max_ev_str, round(float(score_sum or 0.0), 4)]

    async def count_new_surprise_events_since(self, last_time: datetime, end_time: datetime) -> int:
        stmt = (
            select(func.count(EconomicCalendar.id))
            .where(EconomicCalendar.fetched_at > last_time)
            .where(EconomicCalendar.event_time <= end_time)
            .where(EconomicCalendar.surprise_score.is_not(None))
        )
        cnt = (await self._session.execute(stmt)).scalar_one_or_none() or 0
        return int(cnt)

    async def get_unclassified_news_items(self, since: datetime, end_time: datetime, limit: int = 400) -> List[Any]:
        from monika.infrastructure.database.models import NewsItem

        stmt = (
            select(NewsItem)
            .where(NewsItem.fetched_at >= since)
            .where(NewsItem.fetched_at <= end_time)
            .where(NewsItem.impact.is_(None))
            .order_by(NewsItem.fetched_at.desc())
            .limit(limit)
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def count_news_items_by_impact(
        self,
        since: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        impact: Optional[str] = None,
        classified_only: bool = False,
        after_time: Optional[datetime] = None,
        currency: Optional[str] = None,
    ) -> int:
        from sqlalchemy import func

        from monika.infrastructure.database.models import NewsItem

        stmt = select(func.count(NewsItem.id))
        if since is not None:
            stmt = stmt.where(NewsItem.fetched_at >= since)
        if after_time is not None:
            stmt = stmt.where(NewsItem.fetched_at > after_time)
        if end_time is not None:
            stmt = stmt.where(NewsItem.fetched_at <= end_time)
        if impact is not None:
            stmt = stmt.where(NewsItem.impact == impact)
        if classified_only:
            stmt = stmt.where(NewsItem.impact.is_not(None))
        if currency is not None:
            stmt = stmt.where(NewsItem.currency_tags.contains(currency))
        return int((await self._session.execute(stmt)).scalar_one_or_none() or 0)

    async def count_high_breaking_news_by_currency(
        self, since: datetime, end_time: datetime, currencies: Sequence[str]
    ) -> Dict[str, int]:
        """Count BREAKING and HIGH impact news items per currency tag in one query."""
        counts: Dict[str, int] = dict.fromkeys(currencies, 0)
        if not counts:
            return counts

        from monika.infrastructure.database.models import NewsItem

        stmt = select(NewsItem.currency_tags).where(
            NewsItem.fetched_at >= since,
            NewsItem.fetched_at <= end_time,
            NewsItem.impact.in_(["BREAKING", "HIGH"]),
            NewsItem.currency_tags.is_not(None),
        )
        rows = (await self._session.execute(stmt)).scalars().all()
        for raw_tags in rows:
            tags = raw_tags or ""
            for cur in counts:
                if cur in tags:
                    counts[cur] += 1
        return counts

    async def get_recent_breaking_news_items(
        self, since: datetime, exclude_id: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import NewsItem

        stmt = select(NewsItem).where(NewsItem.fetched_at >= since, NewsItem.impact == "BREAKING")
        if exclude_id is not None:
            stmt = stmt.where(NewsItem.id != exclude_id)
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "id": getattr(r, "id", None),
                "title": getattr(r, "title", ""),
                "fetched_at": getattr(r, "fetched_at", None),
            }
            for r in rows
        ]

    async def get_latest_breaking_news_item(self) -> Optional[Dict[str, Any]]:
        from monika.infrastructure.database.models import NewsItem

        row = (
            await self._session.execute(
                select(NewsItem).where(NewsItem.impact == "BREAKING").order_by(NewsItem.fetched_at.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return {
            "id": getattr(row, "id", None),
            "title": getattr(row, "title", ""),
            "fetched_at": getattr(row, "fetched_at", None),
        }

    async def get_latest_news_digest_row(
        self, since: Optional[datetime] = None, end_time: Optional[datetime] = None
    ) -> Optional[Dict[str, Any]]:
        from monika.infrastructure.database.models import NewsDigest

        stmt = select(NewsDigest)
        if since is not None:
            stmt = stmt.where(NewsDigest.generated_at >= since)
        if end_time is not None:
            stmt = stmt.where(NewsDigest.generated_at <= end_time)
        row = (await self._session.execute(stmt.order_by(NewsDigest.generated_at.desc()).limit(1))).scalar_one_or_none()
        if row is None:
            return None
        return {
            "id": getattr(row, "id", None),
            "generated_at": getattr(row, "generated_at", None),
            "period_hours": getattr(row, "period_hours", None),
            "digest_text": getattr(row, "digest_text", ""),
            "items_processed": getattr(row, "items_processed", 0),
        }

    async def delete_old_news_digests(self, cutoff: datetime) -> None:
        from sqlalchemy import delete

        from monika.infrastructure.database.models import NewsDigest

        await self._session.execute(delete(NewsDigest).where(NewsDigest.generated_at < cutoff))
        await self._session.commit()

    async def get_treasury_yield_values(self, tenors: List[str], limit: int = 30) -> List[float]:
        stmt = (
            select(TreasuryYield.yield_percent)
            .where(TreasuryYield.tenor.in_(tenors))
            .order_by(TreasuryYield.date.desc())
            .limit(limit)
        )
        return [float(v) for v in (await self._session.execute(stmt)).scalars().all() if v is not None]

    async def get_recent_classified_news_titles(self, since: datetime, end_time: datetime) -> List[str]:
        from monika.infrastructure.database.models import NewsItem

        res = await self._session.execute(
            select(NewsItem.title)
            .where(NewsItem.fetched_at >= since)
            .where(NewsItem.fetched_at <= end_time)
            .where(NewsItem.impact.in_(["BREAKING", "HIGH"]))
        )
        return [r for r in res.scalars() if r]

    async def get_macro_metrics_by_type(
        self,
        metric_types: Sequence[str],
        per_type_limit: int = 80,
        as_of: Optional[datetime] = None,
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Return per-metric_type time series ordered newest-first without cross-series limit starvation."""
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        lim = max(1, int(per_type_limit))
        for mtype in metric_types:
            stmt = select(MacroLiquidityCreditMetric).where(MacroLiquidityCreditMetric.metric_type == mtype)
            if as_of is not None:
                stmt = stmt.where(MacroLiquidityCreditMetric.record_date <= as_of)
            stmt = stmt.order_by(desc(MacroLiquidityCreditMetric.record_date)).limit(lim)
            rows = (await self._session.execute(stmt)).scalars().all()
            grouped[mtype] = [
                {
                    "metric_type": r.metric_type,
                    "value": float(r.value),
                    "change_value": getattr(r, "change_value", None),
                    "regime": getattr(r, "regime", None),
                    "unit": getattr(r, "unit", None),
                    "record_date": getattr(r, "record_date", None),
                }
                for r in rows
            ]
        return grouped

    async def get_vix_series(
        self,
        limit: int = 30,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """Return newest-first VIX close series up to ``as_of``."""
        stmt = select(VIXData)
        if as_of is not None:
            stmt = stmt.where(VIXData.date <= as_of)
        stmt = stmt.order_by(desc(VIXData.date)).limit(max(1, int(limit)))
        rows = (await self._session.execute(stmt)).scalars().all()
        return [{"date": getattr(r, "date", None), "close": float(getattr(r, "close", 0.0) or 0.0)} for r in rows]

    async def get_fear_greed_series(
        self,
        limit: int = 15,
        as_of: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """Return newest-first daily Crypto Fear & Greed series from MacroLiquidityCreditMetric."""
        stmt = select(MacroLiquidityCreditMetric).where(MacroLiquidityCreditMetric.metric_type == "CRYPTO_FEAR_GREED")
        if as_of is not None:
            stmt = stmt.where(MacroLiquidityCreditMetric.record_date <= as_of)
        stmt = stmt.order_by(desc(MacroLiquidityCreditMetric.record_date)).limit(max(1, int(limit)))
        rows = (await self._session.execute(stmt)).scalars().all()
        return [
            {
                "record_date": getattr(r, "record_date", None),
                "value": float(r.value),
                "classification": getattr(r, "regime", None),
            }
            for r in rows
        ]

    async def has_upcoming_high_impact_event(
        self,
        currencies: Sequence[str],
        now_utc: datetime,
        horizon_hours: float = 4.0,
    ) -> bool:
        """Case-insensitive high-impact calendar check within ``[now_utc, now_utc + horizon_hours]``."""
        clean_curs = [str(c).strip().upper() for c in currencies if str(c).strip()]
        if not clean_curs or horizon_hours <= 0.0:
            return False
        end_dt = now_utc + timedelta(hours=float(horizon_hours))
        stmt = (
            select(EconomicCalendar.id)
            .where(func.upper(EconomicCalendar.currency).in_(clean_curs))
            .where(func.lower(EconomicCalendar.impact) == "high")
            .where(EconomicCalendar.event_time >= now_utc)
            .where(EconomicCalendar.event_time <= end_dt)
            .limit(1)
        )
        return (await self._session.execute(stmt)).scalar_one_or_none() is not None

    async def has_active_earnings_blackout(
        self,
        symbol: str,
        now_utc: datetime,
        window_hours: float = 24.0,
    ) -> bool:
        """Delegate EQ_EARN window blackout query to ``_macro_equity_calendar_helpers``."""
        return await query_active_earnings_blackout(self._session, symbol, now_utc, window_hours=window_hours)

    async def upsert_equity_earnings_events(
        self,
        events: Sequence[Dict[str, Any]],
        now_utc: Optional[datetime] = None,
    ) -> int:
        """Delegate EQ_EARN upsert and shifted-date cleanup to ``_macro_equity_calendar_helpers``."""
        return await upsert_equity_earnings(self._session, events, now_utc=now_utc)

    async def save_ticker_news_items(self, items: Sequence[Dict[str, Any]]) -> int:
        """Delegate per-ticker Yahoo RSS news persistence to ``_macro_equity_calendar_helpers``."""
        return await persist_ticker_news_items(self._session, items)
