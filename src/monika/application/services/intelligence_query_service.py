# ==============================================================================
# File: application/services/intelligence_query_service.py
# ==============================================================================

"""Application facade for Market Intelligence, Calendar, COT, News, Skills & Tearsheet."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import select

from monika.core.serialization import fast_json
from monika.core.streaming.live_event_hub import broadcast_live_event

logger = logging.getLogger("TradingAgent.Application.IntelligenceQueryService")


def _default_session_factory() -> Any:
    from monika.infrastructure.database.db import AsyncSessionLocal

    return AsyncSessionLocal


class IntelligenceQueryService:
    """Encapsulates all SQLAlchemy & infrastructure queries for /calendar, /news, /market, /skills, /tearsheet."""

    @staticmethod
    async def get_calendar_events(
        *,
        currency: Optional[str] = None,
        impact: Optional[str] = None,
        days_ahead: int = 7,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import EconomicCalendar

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            now = datetime.now(timezone.utc)
            until = now + timedelta(days=days_ahead)
            q = select(EconomicCalendar).where(
                EconomicCalendar.event_time >= now - timedelta(hours=12),
                EconomicCalendar.event_time <= until,
            )
            if currency:
                q = q.where(EconomicCalendar.currency == currency.upper())
            if impact:
                q = q.where(EconomicCalendar.impact.ilike(impact))
            q = q.order_by(EconomicCalendar.event_time.asc()).limit(limit)

            events = (await session.execute(q)).scalars().all()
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

    @staticmethod
    async def get_upcoming_events(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import EconomicCalendar

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            now = datetime.now(timezone.utc)
            next_24h = now + timedelta(hours=24)
            q = (
                select(EconomicCalendar)
                .where(
                    EconomicCalendar.event_time >= now,
                    EconomicCalendar.event_time <= next_24h,
                    EconomicCalendar.impact.ilike("high"),
                )
                .order_by(EconomicCalendar.event_time.asc())
                .limit(20)
            )
            events = (await session.execute(q)).scalars().all()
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

    @staticmethod
    async def get_cot_reports(
        *,
        market_code: Optional[str] = None,
        limit: int = 20,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import COTReport

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            q = select(COTReport)
            if market_code:
                q = q.where(COTReport.market_code == market_code.upper())
            q = q.order_by(COTReport.report_date.desc()).limit(limit)

            records = (await session.execute(q)).scalars().all()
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

    @staticmethod
    async def get_classified_news(
        *,
        symbol: Optional[str] = None,
        sentiment: Optional[str] = None,
        impact: Optional[str] = None,
        hours: int = 24,
        limit: int = 50,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import NewsItem

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            since = datetime.now(timezone.utc) - timedelta(hours=hours)
            q = select(NewsItem).where(NewsItem.fetched_at >= since)
            if symbol:
                q = q.where(NewsItem.currency_tags.contains(symbol.upper()))
            if sentiment:
                q = q.where(NewsItem.sentiment.ilike(f"%{sentiment}%"))
            if impact:
                q = q.where(NewsItem.impact.ilike(impact))
            q = q.order_by(NewsItem.fetched_at.desc()).limit(limit)

            items = (await session.execute(q)).scalars().all()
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

    @staticmethod
    async def get_aggregated_sentiment(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.models import NewsItem

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            since = datetime.now(timezone.utc) - timedelta(hours=24)
            items = (
                (
                    await session.execute(
                        select(NewsItem).where(
                            NewsItem.fetched_at >= since,
                            NewsItem.sentiment.isnot(None),
                        )
                    )
                )
                .scalars()
                .all()
            )

            summary: Dict[str, Dict[str, int]] = {}
            for item in items:
                tags = [t.strip().upper() for t in (item.currency_tags or "").split(",") if t.strip()]
                sent = (item.sentiment or "").lower()
                for tag in tags:
                    if tag not in summary:
                        summary[tag] = {"bullish": 0, "bearish": 0, "neutral": 0, "total": 0}
                    summary[tag]["total"] += 1
                    if "bull" in sent or "positive" in sent:
                        summary[tag]["bullish"] += 1
                    elif "bear" in sent or "negative" in sent:
                        summary[tag]["bearish"] += 1
                    else:
                        summary[tag]["neutral"] += 1

            return {
                "period_hours": 24,
                "total_articles": len(items),
                "currencies": summary,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

    @staticmethod
    async def get_latest_tearsheet(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator
        from monika.infrastructure.database.models import PaperTradeRecord, TradeOutcome

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            paper_trades = (
                (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.status == "closed")
                        .order_by(PaperTradeRecord.closed_at.desc())
                        .limit(200)
                    )
                )
                .scalars()
                .all()
            )

            if paper_trades:
                trade_objs: List[Any] = list(paper_trades)
            else:
                trade_objs = list(
                    (await session.execute(select(TradeOutcome).order_by(TradeOutcome.closed_at.desc()).limit(200)))
                    .scalars()
                    .all()
                )

            result = QuantTearsheetGenerator.generate_from_trades(trade_objs, initial_equity=10000.0)
            return {
                "initial_equity": result.initial_equity,
                "final_equity": result.final_equity,
                "total_net_pnl": result.total_net_pnl,
                "total_return_pct": result.total_return_pct,
                "annualized_return_pct": result.annualized_return_pct,
                "annualized_sharpe": result.annualized_sharpe,
                "annualized_sortino": result.annualized_sortino,
                "calmar_ratio": result.calmar_ratio,
                "gain_to_pain_ratio": result.gain_to_pain_ratio,
                "max_drawdown_pct": result.max_drawdown_pct,
                "current_drawdown_pct": result.current_drawdown_pct,
                "total_trades": result.total_trades,
                "winning_trades": result.winning_trades,
                "losing_trades": result.losing_trades,
                "win_rate_pct": result.win_rate_pct,
                "profit_factor": result.profit_factor,
                "payoff_ratio": result.payoff_ratio,
                "expectancy_r": result.expectancy_r,
                "expectancy_usd": result.expectancy_usd,
                "generated_at": result.generated_at,
            }

    @staticmethod
    async def get_market_fedwatch(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.models import CentralBankRateExpectation, FedWatchProbability

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            fedwatch_rows = (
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
            fed_cb_rate = next(
                (cb.current_rate for cb in cb_rows if cb.bank and cb.bank.upper() == "FED" and cb.current_rate),
                4.0,
            )

            fedwatch_data = []
            for p in fedwatch_rows:
                probs = p.probabilities_json
                if isinstance(probs, str):
                    try:
                        probs = fast_json.loads(probs)
                    except Exception:
                        probs = {}
                if isinstance(probs, dict):
                    ref_rate = probs.get("current_rate_ref")
                    if ref_rate is None or ref_rate <= 0.0:
                        probs["current_rate_ref"] = fed_cb_rate
                    elif ref_rate < 1.0:
                        probs["current_rate_ref"] = round(ref_rate * 100.0, 2)
                fedwatch_data.append(
                    {
                        "id": p.id,
                        "meeting_date": p.meeting_date,
                        "probabilities": probs,
                        "fetched_at": p.fetched_at.isoformat() if p.fetched_at else None,
                    }
                )

            cb_data = [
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
            ]
            return {
                "fedwatch": fedwatch_data,
                "central_banks": cb_data,
                "total_fedwatch": len(fedwatch_data),
                "total_central_banks": len(cb_data),
            }

    @staticmethod
    async def get_market_yields(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.models import BondYieldData, TreasuryYield

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            yield_rows = (
                (await session.execute(select(TreasuryYield).order_by(TreasuryYield.date.desc()).limit(50)))
                .scalars()
                .all()
            )
            bond_rows = (
                (await session.execute(select(BondYieldData).order_by(BondYieldData.date.desc()).limit(30)))
                .scalars()
                .all()
            )
            latest_tenors: Dict[str, Any] = {}
            for y in yield_rows:
                if y.tenor not in latest_tenors:
                    latest_tenors[y.tenor] = y

            tenor_order = {
                "1M": 1,
                "2M": 2,
                "3M": 3,
                "4M": 4,
                "6M": 6,
                "1Y": 12,
                "2Y": 24,
                "3Y": 36,
                "5Y": 60,
                "7Y": 84,
                "10Y": 120,
                "20Y": 240,
                "30Y": 360,
                "10Y_REAL": 1000,
                "10Y_INFLATION": 1001,
                "10Y_TERM_PREMIUM": 1002,
            }

            def _tenor_sort_key(tenor: str) -> tuple[int, str]:
                t_upper = tenor.upper()
                return (tenor_order.get(t_upper, 500), t_upper)

            tenor_list = [
                {
                    "tenor": y.tenor,
                    "yield_percent": y.yield_percent,
                    "date": y.date.isoformat() if y.date else None,
                }
                for y in sorted(latest_tenors.values(), key=lambda x: _tenor_sort_key(x.tenor))
            ]

            y2 = latest_tenors.get("2Y")
            y10 = latest_tenors.get("10Y")
            spread_2s10s = None
            is_inverted = False
            if y2 and y10:
                spread_2s10s = round(y10.yield_percent - y2.yield_percent, 3)
                is_inverted = spread_2s10s < 0.0

            global_bonds = [
                {
                    "country_tenor": b.country_tenor,
                    "yield_percent": b.yield_percent,
                    "date": b.date.isoformat() if b.date else None,
                }
                for b in bond_rows
            ]
            return {
                "treasury_yields": tenor_list,
                "spread_2s10s": spread_2s10s,
                "is_inverted": is_inverted,
                "global_bonds": global_bonds,
            }

    @staticmethod
    async def get_market_fear_greed(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.models import SystemConfig

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            cfg = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == "fear_greed_latest").limit(1))
            ).scalar_one_or_none()
            if cfg and cfg.value:
                try:
                    loaded = fast_json.loads(cfg.value)
                    if isinstance(loaded, dict):
                        return loaded
                except Exception as e:
                    logger.warning("Error parsing fear_greed_latest: %s", e)

            return {
                "current_value": 50,
                "classification": "Neutral",
                "wow_change": 0,
                "history_7d": [],
                "interpretation": "Neutral — market sentiment balanced",
                "fetched_at": datetime.now(timezone.utc).isoformat(),
            }

    @staticmethod
    async def get_market_sentiment_composite(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.models import COTReport, SystemConfig

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            cfgs = (
                (
                    await session.execute(
                        select(SystemConfig).where(
                            SystemConfig.key.in_(
                                [
                                    "binance_sentiment_latest",
                                    "myfxbook_sentiment_latest",
                                    "fxssi_sentiment_latest",
                                ]
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
            cfg_map = {c.key: c.value for c in cfgs if c.value}

            def _safe_json(val: Optional[str]) -> Any:
                if not val:
                    return None
                try:
                    return fast_json.loads(val)
                except Exception:
                    return None

            def _normalize_sentiment(payload: Any) -> Any:
                if not isinstance(payload, dict):
                    return payload
                ratios = payload.get("ratios")
                if isinstance(ratios, dict):
                    for _sym, r in ratios.items():
                        if isinstance(r, dict):
                            if "long_percent" in r and "long_pct" not in r:
                                r["long_pct"] = r["long_percent"]
                            elif "long_pct" in r and "long_percent" not in r:
                                r["long_percent"] = r["long_pct"]
                            if "short_percent" in r and "short_pct" not in r:
                                r["short_pct"] = r["short_percent"]
                            elif "short_pct" in r and "short_percent" not in r:
                                r["short_percent"] = r["short_pct"]
                return payload

            cot_rows = (
                (await session.execute(select(COTReport).order_by(COTReport.report_date.desc()).limit(15)))
                .scalars()
                .all()
            )
            cot_summary = [
                {
                    "market_code": r.market_code,
                    "report_date": (
                        r.report_date.date()
                        if hasattr(r.report_date, "date") and callable(getattr(r.report_date, "date"))
                        else r.report_date
                    ).isoformat()
                    if r.report_date
                    else None,
                    "dealer_long": r.dealer_long,
                    "dealer_short": r.dealer_short,
                    "asset_mgr_long": r.asset_mgr_long,
                    "asset_mgr_short": r.asset_mgr_short,
                    "leveraged_long": r.leveraged_long,
                    "leveraged_short": r.leveraged_short,
                    "net_position": (r.asset_mgr_long + r.leveraged_long) - (r.asset_mgr_short + r.leveraged_short),
                }
                for r in cot_rows
            ]
            return {
                "crypto": _normalize_sentiment(_safe_json(cfg_map.get("binance_sentiment_latest"))),
                "forex_myfxbook": _normalize_sentiment(_safe_json(cfg_map.get("myfxbook_sentiment_latest"))),
                "forex_fxssi": _normalize_sentiment(_safe_json(cfg_map.get("fxssi_sentiment_latest"))),
                "institutional_cot": cot_summary,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

    @staticmethod
    async def get_crystallized_skills(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        import yaml

        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer
        from monika.infrastructure.database.models import SystemConfig

        crystallizer = SkillCrystallizer()
        skills_dir = crystallizer.SKILLS_DIR
        skills: List[Dict[str, Any]] = []
        factory = session_factory or _default_session_factory()
        async with factory() as session:
            cfgs = (
                (await session.execute(select(SystemConfig).where(SystemConfig.key.like("skill_attribution_%"))))
                .scalars()
                .all()
            )
            attr_map = {}
            for c in cfgs:
                if c.value:
                    try:
                        attr_map[c.key.replace("skill_attribution_", "")] = fast_json.loads(c.value)
                    except Exception:
                        logging.getLogger("monika.suppressed").debug("suppressed")
            if skills_dir.exists():
                for f in skills_dir.glob("*.md"):
                    try:
                        content = f.read_text(encoding="utf-8")
                        meta: Dict[str, Any] = {}
                        if content.startswith("---"):
                            parts = content.split("---", 2)
                            if len(parts) >= 3:
                                meta = yaml.safe_load(parts[1]) or {}
                        clean_name = f.stem.lower()
                        attr = attr_map.get(clean_name, {})
                        is_dep = (
                            meta.get("is_deprecated", False)
                            or meta.get("status") == "deprecated"
                            or attr.get("status") == "deprecated"
                        )
                        skills.append(
                            {
                                "name": meta.get("name", clean_name),
                                "file": f.name,
                                "symbol": meta.get("symbol")
                                or clean_name.replace("crystallized_", "").split("_")[0].upper(),
                                "description": meta.get("description", ""),
                                "status": "deprecated" if is_dep else "active",
                                "is_deprecated": is_dep,
                                "deprecation_reason": meta.get("deprecation_reason") or attr.get("deprecation_reason"),
                                "win_count": meta.get("win_count", attr.get("wins_count", 0)),
                                "total_trades": attr.get("times_triggered", meta.get("win_count", 0)),
                                "win_rate": attr.get("win_rate", 1.0 if meta.get("win_count") else 0.0),
                                "recent_win_rate": attr.get("recent_win_rate"),
                                "total_pnl_usd": meta.get("total_pnl_usd", attr.get("total_pnl", 0.0)),
                                "avg_confidence": meta.get("avg_confidence"),
                                "last_crystallized_at": meta.get("last_crystallized_at"),
                            }
                        )
                    except Exception as e:
                        logger.debug("Failed parsing skill file %s: %s", f.name, e)
        return {"skills": skills, "total": len(skills)}

    @staticmethod
    async def get_skill_stats(
        clean_name: str,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.models import SystemConfig

        reg_key = f"skill_attribution_{clean_name}"
        factory = session_factory or _default_session_factory()
        async with factory() as session:
            cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == reg_key))).scalar_one_or_none()
            if cfg and cfg.value:
                try:
                    loaded = fast_json.loads(cfg.value)
                    if isinstance(loaded, dict):
                        return loaded
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            return {
                "skill_name": clean_name,
                "times_triggered": 0,
                "wins_count": 0,
                "losses_count": 0,
                "total_pnl": 0.0,
                "win_rate": 0.0,
                "recent_outcomes": [],
                "status": "active",
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }

    @staticmethod
    async def curate_crystallized_skills(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

        crystallizer = SkillCrystallizer()
        factory = session_factory or _default_session_factory()
        async with factory() as session:
            pruned = await crystallizer.curate_and_prune_skills(session)
        await broadcast_live_event(
            "skills_curated",
            {"pruned_count": len(pruned), "timestamp": datetime.now(timezone.utc).isoformat()},
        )
        return {"status": "curated", "pruned_skills": pruned, "pruned_count": len(pruned)}

    @staticmethod
    async def deprecate_crystallized_skill(
        clean_name: str,
        reason: str,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer
        from monika.infrastructure.database.models import SystemConfig

        crystallizer = SkillCrystallizer()
        success = crystallizer.deprecate_skill(clean_name, reason=reason or "Operator manual deprecation")
        factory = session_factory or _default_session_factory()
        async with factory() as session:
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
        await broadcast_live_event(
            "skill_deprecated",
            {"skill_name": clean_name, "reason": reason, "timestamp": datetime.now(timezone.utc).isoformat()},
        )
        return {"status": "deprecated" if success else "failed", "skill_name": clean_name, "success": success}

    @staticmethod
    async def crystallize_skills_now(
        symbol: Optional[str] = None,
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

        crystallizer = SkillCrystallizer()
        factory = session_factory or _default_session_factory()
        async with factory() as session:
            new_skills = await crystallizer.evaluate_and_crystallize(session, symbol=symbol)
        await broadcast_live_event(
            "skills_crystallized",
            {"symbol": symbol, "new_count": len(new_skills), "timestamp": datetime.now(timezone.utc).isoformat()},
        )
        return {"status": "crystallized", "new_skills": new_skills, "count": len(new_skills)}
