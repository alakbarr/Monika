# ==============================================================================
# File: logging_observability/dashboard/routes/intelligence.py
# Description: Market Intelligence, Calendar, COT, Skills, Plugins & Tearsheet API
# ==============================================================================

import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import desc, select

from monika.application.plugins.manifest import load_manifest_file
from monika.application.skills.loader import get_skill_metadata, list_skills
from monika.core.serialization import fast_json
from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator
from monika.infrastructure.database.db import AsyncSessionLocal
from monika.infrastructure.database.models import (
    BondYieldData,
    CentralBankRateExpectation,
    COTReport,
    EconomicCalendar,
    FedWatchProbability,
    NewsItem,
    PaperTradeRecord,
    SystemConfig,
    TradeOutcome,
    TreasuryYield,
)
from monika.interfaces.dashboard.rbac import Role, require_role, require_role_dep
from monika.interfaces.dashboard.routes.common import (
    CrystallizeSkillRequest,
    DeprecateSkillRequest,
    HarnessCycleRequest,
    broadcast_live_event,
)

logger = logging.getLogger("TradingAgent.DashboardAPI.Intelligence")

_VALID_SKILL_NAME_RE = re.compile(r"^[a-zA-Z0-9_-]{1,80}$")

intelligence_router = APIRouter(
    prefix="/api/v1",
    tags=["Intelligence & Market Data"],
    dependencies=[Depends(require_role_dep(Role.VIEWER))],
)


@intelligence_router.get("/calendar/events", tags=["Calendar"])
@require_role(Role.VIEWER)
async def get_calendar_events(
    currency: Optional[str] = Query(default=None, description="Currency filter, e.g. USD, EUR, XAU"),
    impact: Optional[str] = Query(default=None, description="Impact filter: high, medium, low"),
    days_ahead: int = Query(default=7, ge=1, le=30, description="Window in days ahead"),
    limit: int = Query(default=50, ge=1, le=200, description="Max items to return"),
):
    """Retrieve scheduled macroeconomic calendar events."""
    async with AsyncSessionLocal() as session:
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


@intelligence_router.get("/calendar/upcoming", tags=["Calendar"])
@require_role(Role.VIEWER)
async def get_upcoming_high_impact_events():
    """Retrieve high impact macroeconomic events scheduled within next 24 hours."""
    async with AsyncSessionLocal() as session:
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


@intelligence_router.get("/market/cot", tags=["Market Data"])
@require_role(Role.VIEWER)
async def get_cot_reports(
    market_code: Optional[str] = Query(default=None, description="CFTC market code, e.g. 099741 (EUR)"),
    limit: int = Query(default=20, ge=1, le=100),
):
    """Retrieve historical CFTC Commitments of Traders (COT) institutional positioning."""
    async with AsyncSessionLocal() as session:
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


@intelligence_router.get("/news/classified", tags=["News"])
@require_role(Role.VIEWER)
async def get_classified_news(
    symbol: Optional[str] = Query(default=None, description="Currency or asset tag, e.g. USD, EUR, XAU"),
    sentiment: Optional[str] = Query(default=None, description="Sentiment filter, e.g. bullish, bearish, neutral"),
    impact: Optional[str] = Query(default=None, description="Impact filter: BREAKING, HIGH, MEDIUM, LOW"),
    hours: int = Query(default=24, ge=1, le=168, description="Time window in hours"),
    limit: int = Query(default=50, ge=1, le=200),
):
    """Retrieve intelligence-classified news items with sentiment and impact tags."""
    async with AsyncSessionLocal() as session:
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


@intelligence_router.get("/news/sentiment", tags=["News"])
@require_role(Role.VIEWER)
async def get_aggregated_sentiment():
    """Aggregate 24-hour sentiment scores across tracked currencies."""
    async with AsyncSessionLocal() as session:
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


@intelligence_router.get("/skills", tags=["Skills"])
@require_role(Role.VIEWER)
async def get_skills_catalog():
    """List all registered autonomous skills and playbooks with frontmatter metadata."""
    skills_names = list_skills()
    skills_list = []
    for s in skills_names:
        meta = get_skill_metadata(s)
        skills_list.append(
            {
                "name": s,
                "description": meta.get("description", ""),
                "markets": meta.get("markets", []),
                "requires_tools": meta.get("requires_tools", []),
                "fallback_for_tools": meta.get("fallback_for_tools", []),
                "is_playbook": "playbook" in s.lower(),
            }
        )
    return {"skills": skills_list, "total": len(skills_list)}


@intelligence_router.get("/reports/tearsheet/latest", tags=["Observability"])
@require_role(Role.VIEWER)
async def get_latest_tearsheet():
    """Generate institutional quant tearsheet metrics from closed trading performance."""
    async with AsyncSessionLocal() as session:
        # Prioritize closed PaperTradeRecords, fallback to TradeOutcome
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


@intelligence_router.get("/market/fedwatch", tags=["Market Data"])
@require_role(Role.VIEWER)
async def get_market_fedwatch():
    """Retrieve CME FedWatch probabilities and central bank rate expectations."""
    async with AsyncSessionLocal() as session:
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
                    select(CentralBankRateExpectation).order_by(CentralBankRateExpectation.fetched_at.desc()).limit(15)
                )
            )
            .scalars()
            .all()
        )

        fed_cb_rate = next(
            (cb.current_rate for cb in cb_rows if cb.bank and cb.bank.upper() == "FED" and cb.current_rate), 4.0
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
                    # e.g. 0.04 -> 4.0%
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


@intelligence_router.get("/market/yields", tags=["Market Data"])
@require_role(Role.VIEWER)
async def get_market_yields():
    """Retrieve US Treasury yields, 2s10s yield curve spread, and international sovereign bond yields."""
    async with AsyncSessionLocal() as session:
        yield_rows = (
            (await session.execute(select(TreasuryYield).order_by(TreasuryYield.date.desc()).limit(50))).scalars().all()
        )

        bond_rows = (
            (await session.execute(select(BondYieldData).order_by(BondYieldData.date.desc()).limit(30))).scalars().all()
        )

        # Group latest per tenor for US Treasury
        latest_tenors: Dict[str, TreasuryYield] = {}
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

        # 2s10s spread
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


@intelligence_router.get("/market/fear-greed", tags=["Market Data"])
@require_role(Role.VIEWER)
async def get_market_fear_greed():
    """Retrieve market Fear & Greed index."""
    async with AsyncSessionLocal() as session:
        cfg = (
            await session.execute(select(SystemConfig).where(SystemConfig.key == "fear_greed_latest").limit(1))
        ).scalar_one_or_none()

        if cfg and cfg.value:
            try:
                return fast_json.loads(cfg.value)
            except Exception as e:
                logger.warning(f"Error parsing fear_greed_latest: {e}")

        # Graceful fallback default
        return {
            "current_value": 50,
            "classification": "Neutral",
            "wow_change": 0,
            "history_7d": [],
            "interpretation": "Neutral — market sentiment balanced",
            "fetched_at": datetime.now(timezone.utc).isoformat(),
        }


@intelligence_router.get("/market/sentiment-composite", tags=["Market Data"])
@require_role(Role.VIEWER)
async def get_market_sentiment_composite():
    """Retrieve multi-asset sentiment composite (Crypto, Forex, and Institutional COT)."""
    async with AsyncSessionLocal() as session:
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

        crypto_sentiment = _normalize_sentiment(_safe_json(cfg_map.get("binance_sentiment_latest")))
        forex_sentiment = _normalize_sentiment(_safe_json(cfg_map.get("myfxbook_sentiment_latest")))
        fxssi_sentiment = _normalize_sentiment(_safe_json(cfg_map.get("fxssi_sentiment_latest")))

        cot_rows = (
            (await session.execute(select(COTReport).order_by(COTReport.report_date.desc()).limit(15))).scalars().all()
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
            "crypto": crypto_sentiment,
            "forex_myfxbook": forex_sentiment,
            "forex_fxssi": fxssi_sentiment,
            "institutional_cot": cot_summary,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }


# ---------------------------------------------------------------------------
# Skill Crystallizer & Lifecycle Endpoints
# ---------------------------------------------------------------------------


@intelligence_router.get("/skills/crystallized", tags=["Skills"])
@require_role(Role.VIEWER)
async def get_crystallized_skills():
    """Retrieve all autonomously crystallized skills with attribution & win-rate metrics."""
    import yaml

    from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

    crystallizer = SkillCrystallizer()
    skills_dir = crystallizer.SKILLS_DIR
    skills = []

    async with AsyncSessionLocal() as session:
        # Load all DB attributions first
        cfgs = (
            (await session.execute(select(SystemConfig).where(SystemConfig.key.like("skill_attribution_%"))))
            .scalars()
            .all()
        )
        attr_map = {}
        for c in cfgs:
            if c.value:
                try:
                    data = fast_json.loads(c.value)
                    attr_map[c.key.replace("skill_attribution_", "")] = data
                except Exception:
                    pass

        if skills_dir.exists():
            for f in skills_dir.glob("*.md"):
                try:
                    content = f.read_text(encoding="utf-8")
                    meta = {}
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
                    logger.debug(f"Failed parsing skill file {f.name}: {e}")

    return {"skills": skills, "total": len(skills)}


@intelligence_router.get("/skills/{name}/stats", tags=["Skills"])
@require_role(Role.VIEWER)
async def get_skill_stats(name: str, request: Request):
    """Retrieve live empirical attribution statistics for a crystallized skill."""
    raw_clean = re.sub(r"\.md$", "", name.strip())
    if not _VALID_SKILL_NAME_RE.match(raw_clean):
        raise HTTPException(status_code=400, detail="Invalid skill name")
    clean_name = raw_clean.lower()
    reg_key = f"skill_attribution_{clean_name}"

    async with AsyncSessionLocal() as session:
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == reg_key))).scalar_one_or_none()

        if cfg and cfg.value:
            try:
                return fast_json.loads(cfg.value)
            except Exception:
                pass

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


@intelligence_router.post("/skills/curate", tags=["Skills"])
@require_role(Role.OPERATOR)
async def curate_crystallized_skills(request: Request):
    """Evaluate and prune degraded crystallized skills whose win rate dropped below threshold."""
    from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

    crystallizer = SkillCrystallizer()
    async with AsyncSessionLocal() as session:
        pruned = await crystallizer.curate_and_prune_skills(session)
        await broadcast_live_event(
            "skills_curated",
            {
                "pruned_count": len(pruned),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )
        return {"status": "curated", "pruned_skills": pruned, "pruned_count": len(pruned)}


@intelligence_router.post("/skills/{name}/deprecate", tags=["Skills"])
@require_role(Role.OPERATOR)
async def deprecate_crystallized_skill(name: str, payload: DeprecateSkillRequest, request: Request):
    """Manually deprecate an underperforming or stale crystallized skill."""
    from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

    raw_clean = re.sub(r"\.md$", "", name.strip())
    if not _VALID_SKILL_NAME_RE.match(raw_clean):
        raise HTTPException(status_code=400, detail="Invalid skill name")
    clean_name = raw_clean.lower()
    crystallizer = SkillCrystallizer()
    success = crystallizer.deprecate_skill(clean_name, reason=payload.reason or "Operator manual deprecation")

    async with AsyncSessionLocal() as session:
        reg_key = f"skill_attribution_{clean_name}"
        cfg = (await session.execute(select(SystemConfig).where(SystemConfig.key == reg_key))).scalar_one_or_none()
        if cfg and cfg.value:
            try:
                data = fast_json.loads(cfg.value)
                data["status"] = "deprecated"
                data["deprecation_reason"] = payload.reason
                cfg.value = fast_json.dumps(data)
                await session.commit()
            except Exception:
                pass

    await broadcast_live_event(
        "skill_deprecated",
        {
            "skill_name": clean_name,
            "reason": payload.reason,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )

    return {"status": "deprecated" if success else "failed", "skill_name": clean_name, "success": success}


@intelligence_router.post("/skills/crystallize", tags=["Skills"])
@require_role(Role.OPERATOR)
async def crystallize_skills_now(request: Request, payload: Optional[CrystallizeSkillRequest] = None):
    """Trigger on-demand skill crystallization for a symbol or all resolved profitable setups."""
    from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

    crystallizer = SkillCrystallizer()
    sym = payload.symbol if payload else None
    async with AsyncSessionLocal() as session:
        new_skills = await crystallizer.evaluate_and_crystallize(session, symbol=sym)
        await broadcast_live_event(
            "skills_crystallized",
            {
                "symbol": sym,
                "new_count": len(new_skills),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            },
        )
        return {"status": "crystallized", "new_skills": new_skills, "count": len(new_skills)}


@intelligence_router.get("/harness/tree", tags=["Harness"])
@require_role(Role.VIEWER)
async def get_harness_tree():
    """Retrieve the current 8-component Monika agent harness tree and invariant telemetry."""
    from monika.application.analysis.recursive_harness.surface import MONIKA_SURFACE
    from monika.application.analysis.recursive_harness.tree import HarnessTree

    tree = HarnessTree.build_baseline_tree()
    tree_dict = tree.to_dict()
    always_on_chars = sum(len(tree_dict.get(k, "")) for k in MONIKA_SURFACE.always_on)

    return {
        "status": "healthy",
        "surface_name": MONIKA_SURFACE.name,
        "total_components": len(tree.components),
        "always_on_chars": always_on_chars,
        "always_on_max_chars": MONIKA_SURFACE.always_on_max_chars,
        "components": [
            {
                "rel_path": c.rel_path,
                "type": c.component_type.value,
                "checksum": c.checksum,
                "length": len(c.content),
            }
            for c in tree.components.values()
        ],
    }


@intelligence_router.get("/harness/library", tags=["Harness"])
@require_role(Role.VIEWER)
async def get_harness_library():
    """Retrieve all registered domain experience catalogs from the Domain Experience Library."""
    from monika.application.analysis.recursive_harness.service import get_harness_service

    lib = get_harness_service().library
    domains = await lib.list_domains_async()
    summary = []
    for d in domains:
        entries = await lib.list_entries_async(d)
        summary.append(
            {
                "domain": d,
                "total_runs": len(entries),
                "recent_runs": entries[-5:],
            }
        )

    return {
        "total_domains": len(domains),
        "domains": summary,
    }


@intelligence_router.post("/harness/cycle", tags=["Harness"])
@require_role(Role.OPERATOR)
async def trigger_harness_cycle(request: Request, payload: Optional[HarnessCycleRequest] = None):
    """Trigger an autonomous recursive harnessing cycle (Propose -> Probe -> Contrastive Select -> Compose)."""
    from monika.application.analysis.recursive_harness.service import get_harness_service

    svc = get_harness_service()
    dom = payload.domain if payload and payload.domain else "METALS__VOLATILITY_EXPANSION"
    k = payload.k_candidates if payload else 2

    res = await svc.run_recursion_cycle_async(domain=dom, k_candidates=k)
    await broadcast_live_event(
        "harness_cycle_completed",
        {
            "run_id": res.run_id,
            "domain": res.domain,
            "chosen_candidate": res.selection.chosen_candidate_id,
            "was_modified": res.composition.was_modified,
            "composite_score": res.selection.composite_score,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    )

    return {
        "run_id": res.run_id,
        "domain": res.domain,
        "chosen_candidate": res.selection.chosen_candidate_id,
        "chosen_is_base": res.selection.chosen_is_base,
        "composite_score": res.selection.composite_score,
        "why": res.selection.why,
        "was_modified": res.composition.was_modified,
        "experience_recorded": res.experience_recorded,
        "summary": res.summary,
    }
