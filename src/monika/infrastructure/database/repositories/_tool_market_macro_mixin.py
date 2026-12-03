# ==============================================================================
# File: infrastructure/database/repositories/_tool_market_macro_mixin.py
# ==============================================================================

"""
Macro, News, SystemConfig, Telemetry, and Trade-History Query Mixin for
SqlAlchemyToolMarketRepository (PR R3.4 Slice D).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from typing import Any, Optional, Sequence

from sqlalchemy import and_, func, or_, select

from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    BondYieldData,
    CentralBankRateExpectation,
    COTReport,
    DXYData,
    EconomicCalendar,
    FedWatchProbability,
    FundamentalBrief,
    InterestRate,
    NewsDigest,
    NewsDigestSlice,
    NewsItem,
    PaperTradeRecord,
    Position,
    RiskState,
    SystemConfig,
    TokenUsageLog,
    TreasuryYield,
    VIXData,
)

logger = logging.getLogger("TradingAgent.ToolMarketRepository")


async def _safe_execute(session: Any, stmt: Any, max_retries: int = 2) -> Any:
    """Execute a statement with session-lock synchronization and transient concurrency retry."""
    if not session:
        return None
    lock = getattr(session, "_session_lock", None)
    cur_task = asyncio.current_task()

    attempt = 0
    while True:
        try:
            if lock and getattr(lock, "_owner_task", None) is not cur_task:
                async with lock:
                    setattr(lock, "_owner_task", cur_task)
                    try:
                        return await session.execute(stmt)
                    finally:
                        setattr(lock, "_owner_task", None)
            return await session.execute(stmt)
        except Exception as exc:
            err_str = str(exc).lower()
            is_concurrency = (
                "another operation is in progress" in err_str
                or "cannot perform operation" in err_str
                or "concurrent operations are not permitted" in err_str
                or "provisioning a new connection" in err_str
                or "operation already in progress" in err_str
                or "recursive use of cursors not allowed" in err_str
                or "database is locked" in err_str
            )
            if is_concurrency and attempt < max_retries - 1:
                attempt += 1
                try:
                    await session.rollback()
                except Exception:
                    logger.debug("suppressed rollback error during concurrency retry")
                await asyncio.sleep(0.05)
                continue
            if "has no attribute 'execute'" in err_str or "not bound" in err_str or "nonetype" in err_str:
                logger.debug(f"_safe_execute session error (non-fatal, returning None): {exc}")
                return None
            raise


class _ToolMarketMacroComponent:
    """Mixin implementing macro, news, config, telemetry, and trade-history reads."""

    async def list_economic_calendar_events(
        self,
        *,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        event_name_like: Optional[str] = None,
        impact_filter: Optional[str] = None,
        currencies: Optional[Sequence[str]] = None,
        require_surprise_score: bool = False,
        ascending: bool = True,
        limit: Optional[int] = 100,
        synchronized: bool = False,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(EconomicCalendar)
        if since is not None:
            stmt = stmt.where(EconomicCalendar.event_time >= since)
        if until is not None:
            stmt = stmt.where(EconomicCalendar.event_time <= until)
        if event_name_like:
            stmt = stmt.where(EconomicCalendar.event_name.ilike(f"%{event_name_like}%"))
        if impact_filter == "high":
            stmt = stmt.where(EconomicCalendar.impact == "high")
        elif impact_filter == "medium":
            stmt = stmt.where(EconomicCalendar.impact == "medium")
        elif impact_filter == "high_and_medium":
            stmt = stmt.where(EconomicCalendar.impact.in_(["high", "medium"]))
        if currencies:
            stmt = stmt.where(EconomicCalendar.currency.in_(list(currencies)))
        if require_surprise_score:
            stmt = stmt.where(EconomicCalendar.surprise_score.is_not(None))
        stmt = stmt.order_by(EconomicCalendar.event_time.asc() if ascending else EconomicCalendar.event_time.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        res = await (_safe_execute(session, stmt) if synchronized else session.execute(stmt))
        return list(res.scalars().all()) if res is not None else []

    async def list_treasury_yields(
        self,
        *,
        since: datetime,
        until: datetime,
        tenor: Optional[str] = None,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        if tenor is not None:
            stmt = (
                select(TreasuryYield)
                .where(and_(TreasuryYield.tenor == tenor, TreasuryYield.date >= since, TreasuryYield.date <= until))
                .order_by(TreasuryYield.date.desc())
            )
        else:
            stmt = (
                select(TreasuryYield)
                .where(and_(TreasuryYield.date >= since, TreasuryYield.date <= until))
                .order_by(TreasuryYield.tenor, TreasuryYield.date.desc())
            )
        res = await _safe_execute(session, stmt)
        return list(res.scalars().all()) if res is not None else []

    async def list_bond_yields(
        self,
        *,
        until: datetime,
        since: Optional[datetime] = None,
        country_tenor: Optional[str] = None,
        limit: Optional[int] = None,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(BondYieldData)
        if country_tenor is not None:
            stmt = stmt.where(BondYieldData.country_tenor == country_tenor)
        if since is not None:
            stmt = stmt.where(and_(BondYieldData.date >= since, BondYieldData.date <= until))
        else:
            stmt = stmt.where(BondYieldData.date <= until)
        if country_tenor is None:
            stmt = stmt.order_by(BondYieldData.country_tenor, BondYieldData.date.desc())
        else:
            stmt = stmt.order_by(BondYieldData.date.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        res = await _safe_execute(session, stmt)
        return list(res.scalars().all()) if res is not None else []

    async def list_interest_rates(self, *, until: datetime, tx: object) -> list[object]:
        session: Any = tx
        stmt = (
            select(InterestRate)
            .where(InterestRate.effective_date <= until)
            .order_by(InterestRate.bank, InterestRate.effective_date.desc())
        )
        res = await _safe_execute(session, stmt)
        return list(res.scalars().all()) if res is not None else []

    async def list_central_bank_expectations(
        self,
        *,
        bank: Optional[str] = None,
        order_by_bank: bool = True,
        limit: Optional[int] = None,
        synchronized: bool = True,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        if order_by_bank:
            stmt = select(CentralBankRateExpectation).order_by(
                CentralBankRateExpectation.bank,
                CentralBankRateExpectation.fetched_at.desc(),
                CentralBankRateExpectation.id.desc(),
            )
        else:
            stmt = select(CentralBankRateExpectation).order_by(
                CentralBankRateExpectation.fetched_at.desc(),
                CentralBankRateExpectation.id.desc(),
            )
        if bank:
            stmt = stmt.where(CentralBankRateExpectation.bank == bank)
        if limit is not None:
            stmt = stmt.limit(limit)
        res = await (_safe_execute(session, stmt) if synchronized else session.execute(stmt))
        return list(res.scalars().all()) if res is not None else []

    async def list_fedwatch_probabilities(
        self,
        *,
        until: datetime,
        meeting_filter: Optional[str] = None,
        limit: int = 200,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(FedWatchProbability).where(FedWatchProbability.fetched_at <= until)
        if meeting_filter:
            stmt = stmt.where(FedWatchProbability.meeting_date.ilike(f"%{meeting_filter}%"))
        stmt = stmt.order_by(FedWatchProbability.fetched_at.desc(), FedWatchProbability.id.desc()).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def list_cot_reports(
        self,
        *,
        until: datetime,
        market_codes: Optional[Sequence[str]] = None,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = (
            select(COTReport)
            .where(COTReport.report_date <= until)
            .order_by(COTReport.market_code, COTReport.report_date.desc())
        )
        if market_codes:
            stmt = stmt.where(COTReport.market_code.in_(list(market_codes)))
        res = await _safe_execute(session, stmt)
        return list(res.scalars().all()) if res is not None else []

    async def list_vix_data(self, *, since: datetime, until: datetime, tx: object) -> list[object]:
        session: Any = tx
        stmt = select(VIXData).where(and_(VIXData.date >= since, VIXData.date <= until)).order_by(VIXData.date.desc())
        return list((await session.execute(stmt)).scalars().all())

    async def list_dxy_data(
        self,
        *,
        since: Optional[datetime] = None,
        until: Optional[datetime] = None,
        limit: Optional[int] = None,
        synchronized: bool = False,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(DXYData)
        if since is not None and until is not None:
            stmt = stmt.where(and_(DXYData.date >= since, DXYData.date <= until))
        elif since is not None:
            stmt = stmt.where(DXYData.date >= since)
        elif until is not None:
            stmt = stmt.where(DXYData.date <= until)
        stmt = stmt.order_by(DXYData.date.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        res = await (_safe_execute(session, stmt) if synchronized else session.execute(stmt))
        return list(res.scalars().all()) if res is not None else []

    async def list_news_items(
        self,
        *,
        cutoff: datetime,
        until: datetime,
        query_text: Optional[str] = None,
        currency: Optional[str] = None,
        allowed_impacts: Optional[Sequence[str]] = None,
        source_filter: Optional[str] = None,
        limit: int = 20,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = (
            select(NewsItem)
            .where(
                or_(
                    NewsItem.fetched_at >= cutoff,
                    and_(NewsItem.published_at.isnot(None), NewsItem.published_at >= cutoff),
                )
            )
            .where(
                or_(
                    NewsItem.fetched_at <= until,
                    and_(NewsItem.published_at.isnot(None), NewsItem.published_at <= until),
                )
            )
        )
        if query_text:
            stmt = stmt.where(
                or_(
                    NewsItem.title.ilike(f"%{query_text}%"),
                    NewsItem.summary.ilike(f"%{query_text}%"),
                    NewsItem.currency_tags.ilike(f"%{query_text}%"),
                )
            )
        if currency:
            currencies = [c.strip().upper() for c in currency.split(",") if c.strip()]
            if len(currencies) == 1:
                stmt = stmt.where(NewsItem.currency_tags.like(f"%{currencies[0]}%"))
            elif currencies:
                stmt = stmt.where(or_(*(NewsItem.currency_tags.like(f"%{c}%") for c in currencies)))
        if source_filter:
            stmt = stmt.where(NewsItem.source.ilike(f"%{source_filter.strip()}%"))
        if allowed_impacts:
            stmt = stmt.where(NewsItem.impact.in_(list(allowed_impacts)))
        stmt = stmt.order_by(func.coalesce(NewsItem.published_at, NewsItem.fetched_at).desc()).limit(limit)
        return list((await session.execute(stmt)).scalars().all())

    async def list_recent_news_items_for_symbol(
        self,
        *,
        since: datetime,
        symbol: Optional[str] = None,
        limit: int = 10,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(NewsItem).where(NewsItem.fetched_at >= since).order_by(NewsItem.fetched_at.desc()).limit(limit)
        if symbol:
            stmt = stmt.where(or_(NewsItem.currency_tags.contains(symbol), NewsItem.title.contains(symbol)))
        return list((await session.execute(stmt)).scalars().all())

    async def get_latest_news_digest(
        self,
        *,
        until: datetime,
        since: Optional[datetime] = None,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        stmt = select(NewsDigest).where(NewsDigest.generated_at <= until)
        if since is not None:
            stmt = stmt.where(NewsDigest.generated_at >= since)
        stmt = stmt.order_by(NewsDigest.generated_at.desc()).limit(1)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def get_latest_news_digest_slice(self, *, tx: object) -> Optional[object]:
        session: Any = tx
        stmt = select(NewsDigestSlice).order_by(NewsDigestSlice.generated_at.desc()).limit(1)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def get_system_config_value(self, *, key: str, tx: object) -> Optional[str]:
        session: Any = tx
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == key))).scalar_one_or_none()
        raw_val = getattr(cfg, "value", None) if cfg is not None else None
        return raw_val if isinstance(raw_val, str) else None

    async def get_first_system_config_value(self, *, keys: Sequence[str], tx: object) -> Optional[str]:
        session: Any = tx
        stmt = select(SystemConfig).where(SystemConfig.key.in_(list(keys)))
        cfg = (await session.execute(stmt)).scalars().first()
        raw_val = getattr(cfg, "value", None) if cfg is not None else None
        return raw_val if isinstance(raw_val, str) else None

    async def list_system_config_values(
        self,
        *,
        keys: Sequence[str],
        synchronized: bool = True,
        tx: object,
    ) -> list[str]:
        session: Any = tx
        stmt = select(SystemConfig).where(SystemConfig.key.in_(list(keys)))
        res = await (_safe_execute(session, stmt) if synchronized else session.execute(stmt))
        rows = list(res.scalars().all()) if res is not None else []
        out: list[str] = []
        for cfg in rows:
            raw_val = getattr(cfg, "value", None)
            if isinstance(raw_val, str) and raw_val:
                out.append(raw_val)
        return out

    async def get_latest_risk_state(self, *, since: datetime, tx: object) -> Optional[object]:
        session: Any = tx
        stmt = select(RiskState).where(RiskState.date >= since).order_by(RiskState.date.desc()).limit(1)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def get_latest_fundamental_brief(self, *, tx: object) -> Optional[object]:
        session: Any = tx
        stmt = select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(1)
        return (await session.execute(stmt)).scalar_one_or_none()

    async def list_recent_error_logs(
        self,
        *,
        since: datetime,
        categories: Sequence[str],
        limit: int = 5,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = (
            select(ActivityLog)
            .where(ActivityLog.timestamp >= since, ActivityLog.category.in_(list(categories)))
            .order_by(ActivityLog.timestamp.desc())
            .limit(limit)
        )
        return list((await session.execute(stmt)).scalars().all())

    async def list_token_usage_by_model(self, *, since: datetime, tx: object) -> list[object]:
        session: Any = tx
        stmt = (
            select(
                TokenUsageLog.model_name,
                func.sum(TokenUsageLog.input_tokens).label("in_tokens"),
                func.sum(TokenUsageLog.output_tokens).label("out_tokens"),
                func.sum(TokenUsageLog.cost_estimate).label("total_cost"),
                func.count(TokenUsageLog.id).label("calls_count"),
            )
            .where(TokenUsageLog.timestamp >= since)
            .group_by(TokenUsageLog.model_name)
        )
        return list((await session.execute(stmt)).all())

    async def list_token_usage_by_task(self, *, since: datetime, tx: object) -> list[object]:
        session: Any = tx
        task_col = getattr(TokenUsageLog, "task_name", TokenUsageLog.model_name)
        stmt = (
            select(
                task_col.label("task"),
                func.sum(TokenUsageLog.input_tokens).label("task_in"),
                func.sum(TokenUsageLog.output_tokens).label("task_out"),
                func.sum(TokenUsageLog.cost_estimate).label("task_cost"),
                func.count(TokenUsageLog.id).label("task_calls"),
            )
            .where(TokenUsageLog.timestamp >= since)
            .group_by(task_col)
        )
        return list((await session.execute(stmt)).all())

    async def list_paper_trades(
        self,
        *,
        status: Optional[str] = None,
        symbol: Optional[str] = None,
        closed_since: Optional[datetime] = None,
        ascending_closed: bool = False,
        tx: object,
    ) -> list[object]:
        session: Any = tx
        stmt = select(PaperTradeRecord)
        if status is not None:
            stmt = stmt.where(PaperTradeRecord.status == status)
        if symbol is not None:
            stmt = stmt.where(PaperTradeRecord.symbol == symbol)
        if closed_since is not None:
            stmt = stmt.where(PaperTradeRecord.closed_at >= closed_since)
        if ascending_closed:
            stmt = stmt.order_by(PaperTradeRecord.closed_at.asc())
        return list((await session.execute(stmt)).scalars().all())

    async def list_closed_positions_since(self, *, closed_since: datetime, tx: object) -> list[object]:
        session: Any = tx
        stmt = (
            select(Position)
            .where(
                Position.status == "closed",
                Position.is_paper.is_(False),
                Position.closed_at.is_not(None),
                Position.closed_at >= closed_since,
            )
            .order_by(Position.closed_at.asc())
        )
        return list((await session.execute(stmt)).scalars().all())

    async def list_asset_analyses_since(self, *, generated_since: datetime, tx: object) -> list[object]:
        session: Any = tx
        stmt = select(AssetAnalysis).where(AssetAnalysis.generated_at >= generated_since)
        return list((await session.execute(stmt)).scalars().all())


__all__ = ["_ToolMarketMacroComponent", "_ToolMarketMacroMixin"]

_ToolMarketMacroMixin = _ToolMarketMacroComponent
