# ==============================================================================
# File: infrastructure/database/repositories/service_telegram_query_repository.py
# ==============================================================================

"""SQLAlchemy & infrastructure implementation of `ServiceTelegramQueryStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

from datetime import datetime
import json
import logging
from typing import Any, Optional

from sqlalchemy import func, select

from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    BondYieldData,
    CentralBankRateExpectation,
    COTReport,
    CyclePerformance,
    FedWatchProbability,
    FundamentalBrief,
    PaperTradeRecord,
    Position,
    RiskState,
    SystemConfig,
    TokenUsageLog,
    TreasuryYield,
    VIXData,
)
from monika.infrastructure.database.repositories import PositionRepository

logger = logging.getLogger("Monika.Infrastructure.ServiceTelegramQueryRepository")


class SqlAlchemyServiceTelegramQueryRepository:
    """Infrastructure adapter backing `ServiceTelegramQueryStorePort`."""

    async def get_status_db_snapshot(self, *, tx: object, today: datetime) -> dict[str, object]:
        session: Any = tx
        pos_count = await PositionRepository(session).count_open_positions()
        risk = (
            await session.execute(
                select(RiskState).where(RiskState.date >= today).order_by(RiskState.date.desc()).limit(1)
            )
        ).scalar_one_or_none()
        last_analysis = (
            await session.execute(select(AssetAnalysis).order_by(AssetAnalysis.generated_at.desc()).limit(1))
        ).scalar_one_or_none()
        return {
            "pos_count": pos_count,
            "risk": risk,
            "last_analysis": last_analysis,
        }

    async def list_open_positions(self) -> list[object]:
        async with db_mod.get_session() as session:
            return list(await PositionRepository(session).get_open_positions())

    async def get_latest_brief(self) -> Optional[object]:
        async with db_mod.get_session() as session:
            return (
                await session.execute(select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(1))
            ).scalar_one_or_none()

    async def get_latest_analysis(self, symbol: str) -> Optional[object]:
        async with db_mod.get_session() as session:
            return (
                await session.execute(
                    select(AssetAnalysis)
                    .where(AssetAnalysis.symbol == symbol)
                    .order_by(AssetAnalysis.generated_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

    async def list_recent_activity(self, *, limit: int = 10) -> list[object]:
        async with db_mod.get_session() as session:
            return list(
                (await session.execute(select(ActivityLog).order_by(ActivityLog.timestamp.desc()).limit(limit)))
                .scalars()
                .all()
            )

    async def get_today_risk_state(self, *, tx: object, today: datetime) -> Optional[object]:
        session: Any = tx
        return (
            await session.execute(
                select(RiskState).where(RiskState.date >= today).order_by(RiskState.date.desc()).limit(1)
            )
        ).scalar_one_or_none()

    async def get_latest_analysis_time(self) -> Optional[datetime]:
        async with db_mod.get_session() as session:
            res = (
                await session.execute(select(AssetAnalysis).order_by(AssetAnalysis.generated_at.desc()).limit(1))
            ).scalar_one_or_none()
            return res.generated_at if res else None

    async def list_open_trailing_positions(self) -> list[dict[str, object]]:
        async with db_mod.get_session() as session:
            stmt = select(Position).where(Position.closed_at.is_(None)).order_by(Position.opened_at.desc())
            positions = (await session.execute(stmt)).scalars().all()
            return [
                {
                    "ticket": getattr(p, "mt5_ticket", getattr(p, "ticket", p.id)),
                    "symbol": p.symbol,
                    "direction": p.direction,
                    "entry_price": p.entry_price,
                    "current_sl": p.sl or "-",
                    "be_triggered": p.sl is not None
                    and (
                        (p.direction == "buy" and p.sl >= p.entry_price)
                        or (p.direction == "sell" and p.sl <= p.entry_price)
                    ),
                    "atr_distance": getattr(p, "atr_trailing_distance", "-"),
                }
                for p in positions
            ]

    async def get_fedwatch_data(self) -> dict[str, object]:
        async with db_mod.get_session() as session:
            fw_rows = (
                (
                    await session.execute(
                        select(FedWatchProbability).order_by(FedWatchProbability.fetched_at.desc()).limit(5)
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
                        .limit(5)
                    )
                )
                .scalars()
                .all()
            )
            fw_data = []
            for p in fw_rows:
                probs: Any = p.probabilities_json
                if isinstance(probs, str):
                    try:
                        probs = json.loads(probs)
                    except Exception:
                        probs = {}
                fw_data.append({"meeting_date": p.meeting_date, "probabilities": probs})
            cb_data = [{"bank": cb.bank, "current_rate": cb.current_rate, "prob_cut": cb.prob_cut} for cb in cb_rows]
            return {"fedwatch": fw_data, "central_banks": cb_data}

    async def get_yields_data(self) -> dict[str, object]:
        async with db_mod.get_session() as session:
            y_rows = (
                (await session.execute(select(TreasuryYield).order_by(TreasuryYield.date.desc()).limit(30)))
                .scalars()
                .all()
            )
            b_rows = (
                (await session.execute(select(BondYieldData).order_by(BondYieldData.date.desc()).limit(10)))
                .scalars()
                .all()
            )
            latest: dict[str, Any] = {}
            for y in y_rows:
                if y.tenor not in latest:
                    latest[y.tenor] = y
            y2, y10 = latest.get("2Y"), latest.get("10Y")
            spread = round(y10.yield_percent - y2.yield_percent, 3) if (y2 and y10) else None
            return {
                "treasury_yields": [{"tenor": y.tenor, "yield_percent": y.yield_percent} for y in latest.values()],
                "spread_2s10s": spread,
                "is_inverted": (spread < 0.0) if spread is not None else False,
                "global_bonds": [{"country_tenor": b.country_tenor, "yield_percent": b.yield_percent} for b in b_rows],
            }

    async def get_fear_greed_data(self) -> dict[str, object]:
        async with db_mod.get_session() as session:
            cfg = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == "fear_greed_latest").limit(1))
            ).scalar_one_or_none()
            if cfg and cfg.value:
                return dict(json.loads(cfg.value))
            return {"current_value": 50, "classification": "Neutral", "wow_change": 0}

    async def list_cot_data(self, market_code: Optional[str] = None) -> list[dict[str, object]]:
        async with db_mod.get_session() as session:
            q = select(COTReport)
            if market_code:
                q = q.where(COTReport.market_code == market_code.upper())
            records = (await session.execute(q.order_by(COTReport.report_date.desc()).limit(10))).scalars().all()
            return [
                {
                    "market_code": r.market_code,
                    "asset_mgr_long": r.asset_mgr_long,
                    "asset_mgr_short": r.asset_mgr_short,
                    "leveraged_long": r.leveraged_long,
                    "leveraged_short": r.leveraged_short,
                    "net_position": (r.asset_mgr_long + r.leveraged_long) - (r.asset_mgr_short + r.leveraged_short),
                }
                for r in records
            ]

    async def list_vix_recent(self, *, limit: int = 5) -> list[object]:
        async with db_mod.get_session() as session:
            return list(
                (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(limit))).scalars().all()
            )

    async def get_credit_report(self) -> dict[str, object]:
        from monika.infrastructure.llm.rate_limiting.credit_balance_tracker import CreditBalanceTracker

        return dict(await CreditBalanceTracker.get_full_credit_report())

    async def get_weekly_report_db_bundle(self, *, week_ago: datetime) -> dict[str, object]:
        async with db_mod.get_session() as session:
            closed = list(
                (
                    await session.execute(
                        select(Position).where(Position.status == "closed").where(Position.closed_at >= week_ago)
                    )
                )
                .scalars()
                .all()
            )
            paper_closed = list(
                (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.status == "closed")
                        .where(PaperTradeRecord.closed_at >= week_ago)
                    )
                )
                .scalars()
                .all()
            )
            tok_result = (
                await session.execute(
                    select(TokenUsageLog.provider, func.sum(TokenUsageLog.total_tokens).label("total"))
                    .where(TokenUsageLog.timestamp >= week_ago)
                    .group_by(TokenUsageLog.provider)
                )
            ).all()
            cycles = (
                await session.execute(
                    select(func.count(CyclePerformance.id)).where(CyclePerformance.cycle_at >= week_ago)
                )
            ).scalar_one_or_none() or 0
            avg_cost_q = (
                await session.execute(
                    select(func.avg(CyclePerformance.api_cost_usd))
                    .where(CyclePerformance.cycle_at >= week_ago)
                    .where(CyclePerformance.api_cost_usd.is_not(None))
                )
            ).scalar_one_or_none()
            return {
                "closed": closed,
                "paper_closed": paper_closed,
                "tok_result": list(tok_result),
                "cycles": cycles,
                "avg_cost_q": avg_cost_q,
            }


__all__ = ["SqlAlchemyServiceTelegramQueryRepository"]
