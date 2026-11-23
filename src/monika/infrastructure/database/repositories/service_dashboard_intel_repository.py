# ==============================================================================
# File: infrastructure/database/repositories/service_dashboard_intel_repository.py
# ==============================================================================

"""SQLAlchemy implementation of `ServiceDashboardIntelStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime
import json
import logging
from typing import Any, AsyncIterator, Optional, Sequence

from sqlalchemy import func, or_, select

from monika.core.serialization import fast_json
from monika.infrastructure.database.db import AsyncSessionLocal
from monika.infrastructure.database.models import (
    AssetAnalysis,
    BondYieldData,
    CentralBankRateExpectation,
    COTReport,
    EconomicCalendar,
    FedWatchProbability,
    FundamentalBrief,
    MT5Signal,
    NewsItem,
    PaperTradeRecord,
    Position,
    SystemConfig,
    TradeOutcome,
    TradeTrigger,
    TreasuryYield,
)
from monika.infrastructure.database.repositories import TradeProposalRepository

logger = logging.getLogger("Monika.Infrastructure.ServiceDashboardIntelRepository")


@asynccontextmanager
async def _open_tx(*, tx: Optional[object] = None, tx_opener: Optional[object] = None) -> AsyncIterator[Any]:
    if tx is not None:
        yield tx
        return
    if callable(tx_opener):
        opener: Any = tx_opener
        async with opener() as session:
            yield session
        return
    async with AsyncSessionLocal() as session:
        yield session


def _safe_json(val: Optional[str]) -> Any:
    if not val:
        return None
    try:
        return json.loads(val)
    except Exception:
        return val


class SqlAlchemyServiceDashboardIntelRepository:
    """SQLAlchemy adapter backing `ServiceDashboardIntelStorePort`."""

    async def list_analyses(
        self,
        *,
        limit: int = 20,
        symbol: Optional[str] = None,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            q = select(AssetAnalysis).order_by(AssetAnalysis.generated_at.desc()).limit(limit)
            if symbol:
                q = q.where(AssetAnalysis.symbol == symbol.upper())
            analyses = (await session.execute(q)).scalars().all()
            results: list[dict[str, object]] = []
            for a in analyses:
                reeval = None
                if a.reevaluation_trigger:
                    try:
                        rt = json.loads(a.reevaluation_trigger)
                        reeval = rt.get("detail") or str(rt)
                    except Exception:
                        reeval = str(a.reevaluation_trigger)[:100]
                results.append(
                    {
                        "id": a.id,
                        "symbol": a.symbol,
                        "decision": a.decision,
                        "confidence": round(a.confidence * 100, 1) if a.confidence else None,
                        "generated_at": a.generated_at.isoformat() if a.generated_at else None,
                        "stop_loss": a.stop_loss,
                        "take_profit": a.take_profit,
                        "rationale": a.rationale or "",
                        "reevaluation_trigger": reeval,
                        "invalidation": (a.invalidation or "")[:200],
                    }
                )
            return results

    async def fetch_decision_dossier_bundle(
        self,
        *,
        analysis_id: str,
        ticket: Optional[int] = None,
        tx_opener: Optional[object] = None,
    ) -> Optional[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            analysis = None
            if analysis_id.isdigit():
                analysis = (
                    await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == int(analysis_id)))
                ).scalar_one_or_none()
            if not analysis:
                analysis = (
                    await session.execute(
                        select(AssetAnalysis)
                        .where(AssetAnalysis.symbol == analysis_id.upper())
                        .order_by(AssetAnalysis.generated_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
            if not analysis and ticket:
                pos = (
                    await session.execute(select(Position).where(Position.mt5_ticket == ticket))
                ).scalar_one_or_none()
                if pos and pos.analysis_id:
                    analysis = (
                        await session.execute(select(AssetAnalysis).where(AssetAnalysis.id == pos.analysis_id))
                    ).scalar_one_or_none()
                elif pos:
                    analysis = (
                        await session.execute(
                            select(AssetAnalysis)
                            .where(AssetAnalysis.symbol == pos.symbol)
                            .order_by(AssetAnalysis.generated_at.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
            if not analysis:
                return None

            brief = None
            if analysis.brief_id:
                brief = (
                    await session.execute(select(FundamentalBrief).where(FundamentalBrief.id == analysis.brief_id))
                ).scalar_one_or_none()
            if not brief and analysis.generated_at:
                brief = (
                    await session.execute(
                        select(FundamentalBrief)
                        .where(FundamentalBrief.generated_at <= analysis.generated_at)
                        .order_by(FundamentalBrief.generated_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()

            triggers_res = (
                (
                    await session.execute(
                        select(TradeTrigger)
                        .where(TradeTrigger.asset_analysis_id == analysis.id)
                        .order_by(TradeTrigger.created_at.desc())
                    )
                )
                .scalars()
                .all()
            )
            signals_res = (
                (
                    await session.execute(
                        select(MT5Signal)
                        .where(or_(MT5Signal.asset_analysis_id == analysis.id, MT5Signal.symbol == analysis.symbol))
                        .order_by(MT5Signal.created_at.desc())
                        .limit(5)
                    )
                )
                .scalars()
                .all()
            )

            position_res = None
            if ticket:
                position_res = (
                    await session.execute(select(Position).where(Position.mt5_ticket == ticket))
                ).scalar_one_or_none()
            if not position_res:
                position_res = (
                    await session.execute(
                        select(Position)
                        .where(or_(Position.analysis_id == analysis.id, Position.symbol == analysis.symbol))
                        .order_by(Position.opened_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()

            paper_res = (
                await session.execute(
                    select(PaperTradeRecord)
                    .where(or_(PaperTradeRecord.analysis_id == analysis.id, PaperTradeRecord.symbol == analysis.symbol))
                    .order_by(PaperTradeRecord.opened_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

            return {
                "analysis": analysis,
                "brief": brief,
                "triggers": list(triggers_res),
                "signals": list(signals_res),
                "position": position_res,
                "paper": paper_res,
            }

    async def get_decision_distribution_rows(
        self,
        *,
        since: datetime,
        tx_opener: Optional[object] = None,
    ) -> list[tuple[str, str, int]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            result = (
                await session.execute(
                    select(AssetAnalysis.symbol, AssetAnalysis.decision, func.count(AssetAnalysis.id).label("count"))
                    .where(AssetAnalysis.generated_at >= since)
                    .group_by(AssetAnalysis.symbol, AssetAnalysis.decision)
                )
            ).all()
            return [(str(row.symbol), str(row.decision), int(row.count)) for row in result]

    async def list_debate_outcomes(
        self,
        *,
        limit: int = 20,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            rows = (
                (
                    await session.execute(
                        select(AssetAnalysis)
                        .where(AssetAnalysis.decision.in_(["buy", "sell"]))
                        .order_by(AssetAnalysis.generated_at.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            results: list[dict[str, object]] = []
            for r in rows:
                adj = None
                raw_adj = getattr(r, "specialist_biases_json", None) or getattr(r, "specialist_adjudication", None)
                if raw_adj:
                    try:
                        adj = json.loads(raw_adj)
                    except Exception:
                        adj = raw_adj
                bull_raw = getattr(r, "debate_bull_thesis", None)
                bear_raw = getattr(r, "debate_bear_dissent", None)
                bull_thesis = _safe_json(bull_raw) if bull_raw else None
                bear_dissent = _safe_json(bear_raw) if bear_raw else None
                conf_val = r.confidence
                norm_conf = (
                    (round(conf_val * 100, 1) if conf_val <= 1.0 else round(conf_val, 1))
                    if conf_val is not None
                    else None
                )
                results.append(
                    {
                        "id": r.id,
                        "symbol": r.symbol,
                        "decision": r.decision,
                        "confidence": norm_conf,
                        "confluence_score": r.confluence_score,
                        "risk_multiplier": r.risk_multiplier,
                        "rationale": r.rationale,
                        "specialist_adjudication": adj,
                        "debate_bull_thesis": bull_thesis,
                        "debate_bear_dissent": bear_dissent,
                        "debate_verdict": getattr(r, "debate_verdict", None),
                        "debate_reason": getattr(r, "debate_reason", None),
                        "generated_at": r.generated_at.isoformat() if r.generated_at else None,
                        "execution_status": r.execution_status,
                    }
                )
            return results

    async def list_broker_signals(
        self,
        *,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            stmt = (
                select(MT5Signal, AssetAnalysis)
                .outerjoin(AssetAnalysis, MT5Signal.asset_analysis_id == AssetAnalysis.id)
                .order_by(MT5Signal.created_at.desc())
                .limit(limit)
            )
            raw_exec = await session.execute(stmt)
            try:
                s_res = raw_exec.scalars().all() if hasattr(raw_exec, "scalars") else []
                raw_rows = s_res if s_res else raw_exec.all()
            except Exception:
                raw_rows = raw_exec.all()

            items: list[dict[str, object]] = []
            for row in raw_rows:
                if isinstance(row, (tuple, list)):
                    if len(row) >= 2:
                        s, a = row[0], row[1]
                    elif len(row) == 1:
                        s, a = row[0], None
                    else:
                        continue
                else:
                    s, a = row, None
                if not hasattr(s, "id"):
                    continue
                conf_val = a.confidence if a else None
                norm_conf = (
                    (round(conf_val * 100, 1) if conf_val <= 1.0 else round(conf_val, 1))
                    if conf_val is not None
                    else None
                )
                items.append(
                    {
                        "id": s.id,
                        "asset_analysis_id": s.asset_analysis_id,
                        "symbol": s.symbol,
                        "action": s.action,
                        "status": s.status,
                        "mt5_ticket": s.mt5_ticket,
                        "created_at": s.created_at.isoformat() if s.created_at else None,
                        "executed_at": s.executed_at.isoformat() if s.executed_at else None,
                        "error_message": s.error_message,
                        "decision": a.decision if a else s.action,
                        "confidence": norm_conf,
                        "confluence_score": a.confluence_score if a else None,
                        "sl": a.stop_loss if a else None,
                        "tp": a.take_profit if a else None,
                        "rationale": (a.rationale or "")[:200] if a else None,
                    }
                )
            return items

    async def list_trade_triggers(
        self,
        *,
        status: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            rows = await TradeProposalRepository(session).get_recent_triggers(limit=limit, status=status)
            return [
                {
                    "id": t.id,
                    "asset_analysis_id": t.asset_analysis_id,
                    "trigger_type": t.trigger_type,
                    "status": t.status,
                    "condition": _safe_json(t.condition_json) if t.condition_json else None,
                    "created_at": t.created_at.isoformat() if t.created_at else None,
                    "fired_at": t.fired_at.isoformat() if t.fired_at else None,
                }
                for t in rows
            ]

    async def list_calendar_events(
        self,
        *,
        start_time: datetime,
        end_time: datetime,
        currency: Optional[str] = None,
        impact: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            q = select(EconomicCalendar).where(
                EconomicCalendar.event_time >= start_time,
                EconomicCalendar.event_time <= end_time,
            )
            if currency:
                q = q.where(EconomicCalendar.currency == currency.upper())
            if impact:
                q = q.where(EconomicCalendar.impact.ilike(impact))
            events = (await session.execute(q.order_by(EconomicCalendar.event_time.asc()).limit(limit))).scalars().all()
            return [
                {
                    "id": e.id,
                    "event_name": e.event_name,
                    "country": e.country,
                    "currency": e.currency,
                    "impact": e.impact,
                    "actual": e.actual,
                    "forecast": e.forecast,
                    "previous": e.previous,
                    "event_time": e.event_time.isoformat() if e.event_time else None,
                    "surprise_score": e.surprise_score,
                }
                for e in events
            ]

    async def list_cot_reports(
        self,
        *,
        market_code: Optional[str] = None,
        limit: int = 20,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            q = select(COTReport)
            if market_code:
                q = q.where(COTReport.market_code == market_code.upper())
            records = (await session.execute(q.order_by(COTReport.report_date.desc()).limit(limit))).scalars().all()
            return [
                {
                    "id": r.id,
                    "report_date": (
                        r.report_date.date()
                        if hasattr(r.report_date, "date") and callable(getattr(r.report_date, "date"))
                        else r.report_date
                    ).isoformat()
                    if r.report_date
                    else None,
                    "market_code": r.market_code,
                    "dealer_long": r.dealer_long,
                    "dealer_short": r.dealer_short,
                    "asset_mgr_long": r.asset_mgr_long,
                    "asset_mgr_short": r.asset_mgr_short,
                    "leveraged_long": r.leveraged_long,
                    "leveraged_short": r.leveraged_short,
                    "net_position": (r.asset_mgr_long + r.leveraged_long) - (r.asset_mgr_short + r.leveraged_short),
                }
                for r in records
            ]

    async def list_classified_news(
        self,
        *,
        since: datetime,
        symbol: Optional[str] = None,
        sentiment: Optional[str] = None,
        impact: Optional[str] = None,
        limit: int = 50,
        tx_opener: Optional[object] = None,
    ) -> list[dict[str, object]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            q = select(NewsItem).where(NewsItem.fetched_at >= since)
            if symbol:
                q = q.where(NewsItem.currency_tags.contains(symbol.upper()))
            if sentiment:
                q = q.where(NewsItem.sentiment.ilike(f"%{sentiment}%"))
            if impact:
                q = q.where(NewsItem.impact.ilike(impact))
            items = (await session.execute(q.order_by(NewsItem.fetched_at.desc()).limit(limit))).scalars().all()
            return [
                {
                    "id": n.id,
                    "source": n.source,
                    "title": n.title,
                    "summary": n.summary,
                    "url": n.url,
                    "published_at": n.published_at.isoformat() if n.published_at else None,
                    "currency_tags": n.currency_tags,
                    "fetched_at": n.fetched_at.isoformat() if n.fetched_at else None,
                    "impact": n.impact,
                    "sentiment": n.sentiment,
                    "key_data_point": n.key_data_point,
                }
                for n in items
            ]

    async def list_recent_sentiment_news(
        self,
        *,
        since: datetime,
        tx_opener: Optional[object] = None,
    ) -> list[tuple[Optional[str], Optional[str]]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            items = (
                (
                    await session.execute(
                        select(NewsItem).where(NewsItem.fetched_at >= since, NewsItem.sentiment.isnot(None))
                    )
                )
                .scalars()
                .all()
            )
            return [(item.currency_tags, item.sentiment) for item in items]

    async def list_tearsheet_trade_models(
        self,
        *,
        limit: int = 200,
        tx_opener: Optional[object] = None,
    ) -> list[object]:
        async with _open_tx(tx_opener=tx_opener) as session:
            paper_trades = (
                (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.status == "closed")
                        .order_by(PaperTradeRecord.closed_at.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            if paper_trades:
                return list(paper_trades)
            return list(
                (await session.execute(select(TradeOutcome).order_by(TradeOutcome.closed_at.desc()).limit(limit)))
                .scalars()
                .all()
            )

    async def fetch_fedwatch_and_cb_rows(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            fw_rows = (
                (
                    await session.execute(
                        select(FedWatchProbability).order_by(FedWatchProbability.fetched_at.desc()).limit(10)
                    )
                )
                .scalars()
                .all()
            )
            cb_rows = (
                (
                    await session.execute(
                        select(CentralBankRateExpectation)
                        .order_by(CentralBankRateExpectation.fetched_at.desc())
                        .limit(15)
                    )
                )
                .scalars()
                .all()
            )
            return (
                [
                    {
                        "id": p.id,
                        "meeting_date": p.meeting_date,
                        "probabilities_json": p.probabilities_json,
                        "fetched_at": p.fetched_at.isoformat() if p.fetched_at else None,
                    }
                    for p in fw_rows
                ],
                [
                    {
                        "id": cb.id,
                        "bank": cb.bank,
                        "meeting_date": cb.meeting_date,
                        "current_rate": cb.current_rate,
                        "prob_hike": cb.prob_hike,
                        "prob_hold": cb.prob_hold,
                        "prob_cut": cb.prob_cut,
                        "source": cb.source,
                        "fetched_at": cb.fetched_at.isoformat() if cb.fetched_at else None,
                    }
                    for cb in cb_rows
                ],
            )

    async def fetch_yields_and_bonds_rows(
        self,
        *,
        tx_opener: Optional[object] = None,
    ) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
        async with _open_tx(tx_opener=tx_opener) as session:
            y_rows = (
                (await session.execute(select(TreasuryYield).order_by(TreasuryYield.date.desc()).limit(50)))
                .scalars()
                .all()
            )
            b_rows = (
                (await session.execute(select(BondYieldData).order_by(BondYieldData.date.desc()).limit(30)))
                .scalars()
                .all()
            )
            return (
                [
                    {
                        "tenor": y.tenor,
                        "yield_percent": y.yield_percent,
                        "date": y.date.isoformat() if y.date else None,
                    }
                    for y in y_rows
                ],
                [
                    {
                        "country_tenor": b.country_tenor,
                        "yield_percent": b.yield_percent,
                        "date": b.date.isoformat() if b.date else None,
                    }
                    for b in b_rows
                ],
            )

    async def get_config_value_by_key(
        self,
        key: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> Optional[str]:
        async with _open_tx(tx_opener=tx_opener) as session:
            cfg = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == key).limit(1))
            ).scalar_one_or_none()
            return cfg.value if cfg and cfg.value else None

    async def get_config_map_by_keys(
        self,
        keys: Sequence[str],
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, str]:
        async with _open_tx(tx_opener=tx_opener) as session:
            cfgs = (await session.execute(select(SystemConfig).where(SystemConfig.key.in_(list(keys))))).scalars().all()
            return {c.key: c.value for c in cfgs if c.value}

    async def get_config_map_by_prefix(
        self,
        prefix: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> dict[str, str]:
        async with _open_tx(tx_opener=tx_opener) as session:
            cfgs = (
                (await session.execute(select(SystemConfig).where(SystemConfig.key.like(f"{prefix}%")))).scalars().all()
            )
            return {c.key: c.value for c in cfgs if c.value}

    async def mark_skill_attribution_deprecated(
        self,
        clean_name: str,
        reason: str,
        *,
        tx_opener: Optional[object] = None,
    ) -> None:
        async with _open_tx(tx_opener=tx_opener) as session:
            reg_key = f"skill_attribution_{clean_name}"
            cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == reg_key))).scalar_one_or_none()
            if cfg and cfg.value:
                try:
                    data = fast_json.loads(cfg.value)
                    data["status"] = "deprecated"
                    data["deprecation_reason"] = reason
                    cfg.value = fast_json.dumps(data)
                    await session.commit()
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")


__all__ = ["SqlAlchemyServiceDashboardIntelRepository"]
