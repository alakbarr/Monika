# ==============================================================================
# File: infrastructure/database/repositories/service_trading_store_repository.py
# ==============================================================================

"""SQLAlchemy & infrastructure implementation of `ServiceTradingStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import logging
from typing import Any, Mapping, Optional, Sequence

from sqlalchemy import delete as sql_delete
from sqlalchemy import desc, or_, select
from sqlalchemy import update as sql_update

from monika.domain.ports.repository import (
    ActivityLogRepositoryPort,
    PositionRepositoryPort,
    SystemConfigRepositoryPort,
)
from monika.infrastructure.database import db as db_mod
from monika.infrastructure.database.cost_tracker import CostTracker
from monika.infrastructure.database.models import (
    ActivityLog,
    AgentSessionMessage,
    AssetAnalysis,
    DecisionReflection,
    EconomicCalendar,
    FundamentalBrief,
    FVGZone,
    OrderBlock,
    OrderLog,
    PaperTradeRecord,
    PlaybookRuleAttribution,
    Position,
    PriceOHLCV,
    StructureBreak,
    SwingPoint,
    TelegramConversation,
    UserMarketIntel,
    VIXData,
)
from monika.infrastructure.database.repositories import _agent_chat_session_repo as _session_repo
from monika.infrastructure.database.repositories.activity_log_repository import ActivityLogRepository
from monika.infrastructure.database.repositories.position_repository import PositionRepository
from monika.infrastructure.database.repositories.system_config_repository import SystemConfigRepository

logger = logging.getLogger("Monika.Infrastructure.ServiceTradingStoreRepository")


class SqlAlchemyServiceTradingStoreRepository:
    """Infrastructure adapter backing `ServiceTradingStorePort`."""

    def resolve_position_store(self, tx: object) -> PositionRepositoryPort:
        session: Any = tx
        return PositionRepository(session)

    def resolve_activity_store(self, tx: object) -> ActivityLogRepositoryPort:
        session: Any = tx
        return ActivityLogRepository(session)

    def resolve_config_store(self, tx: object) -> SystemConfigRepositoryPort:
        session: Any = tx
        return SystemConfigRepository(session)

    async def get_latest_analysis_for_symbol(
        self,
        symbol: str,
        *,
        tx: object,
    ) -> Optional[object]:
        session: Any = tx
        if session is None or not hasattr(session, "execute"):
            return None
        try:
            from monika.infrastructure.database.safe_ops import isolated_savepoint

            async with isolated_savepoint(session):
                res = await session.execute(
                    select(AssetAnalysis)
                    .where(AssetAnalysis.symbol == symbol)
                    .order_by(AssetAnalysis.generated_at.desc())
                    .limit(1)
                )
                row = res.scalar_one_or_none()
            return row if isinstance(row, AssetAnalysis) else None
        except Exception:
            return None

    def record_breakeven_order_logs(
        self,
        *,
        tx: object,
        entries: Sequence[Mapping[str, object]],
        actor: str,
    ) -> None:
        session: Any = tx
        if not hasattr(session, "add"):
            return
        for entry in entries:
            session.add(
                OrderLog(
                    action="breakeven",
                    symbol=str(entry.get("symbol") or "ALL"),
                    params_json=json.dumps(
                        {
                            "ticket": entry.get("ticket"),
                            "sl": entry.get("sl"),
                            "tp": entry.get("tp"),
                        }
                    ),
                    requested_by=actor,
                    approved_by="execution_service",
                    result=json.dumps(
                        {
                            "success": True,
                            "ticket": entry.get("ticket"),
                            "new_sl": entry.get("sl"),
                        }
                    ),
                )
            )

    async def get_cost_report(
        self,
        settings: Mapping[str, object],
    ) -> tuple[dict[str, object], dict[str, object]]:
        async with db_mod.get_session() as session:
            b_stat = dict(await CostTracker.check_and_update_budget_status(session, dict(settings), notify=False))
            rolling = dict(await CostTracker.get_rolling_7day_cost(session))
        return b_stat, rolling

    async def clear_budget_pause(self, *, tx: object) -> None:
        session: Any = tx
        await CostTracker.clear_budget_pause(session)

    async def get_audit_trail(self, ticket: Optional[int] = None) -> dict[str, object]:
        async with db_mod.get_session() as session:
            pos_repo = PositionRepository(session)
            if ticket is not None:
                pos = await pos_repo.get_by_ticket(ticket)
                if not pos:
                    return {"found": False, "pos": None, "analysis": None}
                analysis = await session.get(AssetAnalysis, pos.analysis_id) if pos.analysis_id else None
                return {"found": True, "pos": pos, "analysis": analysis}
            positions = list(await pos_repo.get_recent_positions(limit=5))
            return {"found": bool(positions), "positions": positions}

    async def list_tearsheet_trades_since(self, since: datetime) -> list[object]:
        async with db_mod.get_session() as session:
            trades: list[object] = list(
                (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.status == "closed")
                        .where(PaperTradeRecord.closed_at >= since)
                    )
                )
                .scalars()
                .all()
            )
            if not trades:
                trades = list(
                    (
                        await session.execute(
                            select(Position).where(Position.status == "closed").where(Position.closed_at >= since)
                        )
                    )
                    .scalars()
                    .all()
                )
        return trades

    def get_broker_pending_orders(self) -> list[dict[str, object]]:
        from monika.infrastructure.brokers.mt5.client import _get_orders

        return [dict(o) for o in _get_orders()]

    async def find_position_for_partial_close(self, ticket: int) -> Optional[dict[str, object]]:
        async with db_mod.get_session() as session:
            pos = (
                await session.execute(
                    select(Position).where(or_(Position.mt5_ticket == ticket, Position.id == ticket)).limit(1)
                )
            ).scalar_one_or_none()
            if not pos or not pos.volume:
                return None
            return {"symbol": pos.symbol, "volume": float(pos.volume)}

    async def reject_trade_proposal(self, analysis_id_str: str, *, description: str) -> None:
        async with db_mod.get_session() as session:
            session.add(ActivityLog(category="trading", description=description, actor="telegram_admin"))
            try:
                from monika.infrastructure.database.safe_ops import isolated_savepoint

                analysis_id = int(analysis_id_str)
                async with isolated_savepoint(session):
                    await session.execute(
                        sql_update(AssetAnalysis)
                        .where(AssetAnalysis.id == analysis_id)
                        .values(execution_status="rejected", execution_notes=description)
                    )
                    await session.execute(
                        sql_update(PaperTradeRecord)
                        .where(PaperTradeRecord.analysis_id == analysis_id)
                        .where(PaperTradeRecord.status == "open")
                        .values(
                            status="closed",
                            closed_at=datetime.now(timezone.utc),
                            exit_reason="rejected_by_admin",
                            pnl_pct=0.0,
                            pnl_pct_num=Decimal("0.0000"),
                        )
                    )
            except (ValueError, Exception) as exc:
                logger.debug("Paper trade cleanup on reject (non-fatal): %s", exc)
            await session.commit()

    async def record_system_activity(
        self,
        *,
        category: str,
        description: str,
        actor: str,
    ) -> None:
        async with db_mod.get_session() as session:
            session.add(ActivityLog(category=category, description=description, actor=actor))
            await session.commit()

    def get_runtime_model_registry(self) -> object:
        from monika.infrastructure.providers.runtime_model_registry import RuntimeModelRegistry

        return RuntimeModelRegistry.get_instance()

    async def create_voice_analysis_record(
        self,
        *,
        symbol: str,
        direction: str,
        sl: float,
        tp: Optional[float],
        entry_zone_json: str,
        transcript: str,
        tx: object,
    ) -> object:
        session: Any = tx
        analysis = AssetAnalysis(
            symbol=symbol,
            generated_at=datetime.now(timezone.utc),
            decision=direction,
            confidence=0.85,
            entry_zone=entry_zone_json,
            stop_loss=sl,
            take_profit=tp,
            rationale=f"Voice Note Approval Execution: {transcript}",
        )
        session.add(analysis)
        await session.flush()
        return analysis

    async def export_user_chat(self, user_id: str, limit: int) -> list[dict[str, str]]:
        sid = str(user_id or "default")[:64]
        async with db_mod.get_session() as session:
            ledger_rows = (
                (
                    await session.execute(
                        select(AgentSessionMessage)
                        .where(
                            AgentSessionMessage.session_id == sid,
                            AgentSessionMessage.active == 1,
                            AgentSessionMessage.role != "tool",
                        )
                        .order_by(AgentSessionMessage.id.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            if ledger_rows:
                return [{"role": str(r.role), "content": str(r.content)} for r in reversed(ledger_rows)]

            legacy_keys = _session_repo.legacy_telegram_keys(user_id)
            rows = (
                (
                    await session.execute(
                        select(TelegramConversation)
                        .where(TelegramConversation.telegram_user_id.in_(legacy_keys))
                        .order_by(TelegramConversation.timestamp.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
        return [{"role": str(r.role), "content": str(r.message)} for r in reversed(rows)]

    async def delete_recent_user_chat_messages(self, user_id: str, *, limit: int = 2) -> int:
        sid = str(user_id or "default")[:64]
        async with db_mod.get_session() as session:
            ledger_recent = (
                (
                    await session.execute(
                        select(AgentSessionMessage)
                        .where(
                            AgentSessionMessage.session_id == sid,
                            AgentSessionMessage.active == 1,
                            AgentSessionMessage.role != "tool",
                        )
                        .order_by(AgentSessionMessage.id.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            if ledger_recent:
                ids_to_del = [r.id for r in ledger_recent]
                await session.execute(sql_delete(AgentSessionMessage).where(AgentSessionMessage.id.in_(ids_to_del)))
                await session.commit()
                return len(ids_to_del)

            legacy_keys = _session_repo.legacy_telegram_keys(user_id)
            recent = (
                (
                    await session.execute(
                        select(TelegramConversation)
                        .where(TelegramConversation.telegram_user_id.in_(legacy_keys))
                        .order_by(TelegramConversation.timestamp.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            if not recent:
                return 0
            ids_to_del = [r.id for r in recent]
            await session.execute(sql_delete(TelegramConversation).where(TelegramConversation.id.in_(ids_to_del)))
            await session.commit()
            return len(ids_to_del)

    def get_session_wal_if_exists(self) -> Optional[object]:
        from monika.infrastructure.database.session_db_wal import DEFAULT_SESSION_DB_PATH, get_session_db_wal

        if DEFAULT_SESSION_DB_PATH.exists():
            return get_session_db_wal()
        return None

    async def create_db_backup(self, settings: Mapping[str, object], *, force: bool = True) -> dict[str, object]:
        from monika.infrastructure.database.backup import create_backup

        return dict(await create_backup(dict(settings), force=force))

    async def search_memory_reflections(self, query: str) -> list[object]:
        async with db_mod.AsyncSessionLocal() as session:
            if query:
                q = (
                    select(DecisionReflection)
                    .where(
                        or_(
                            DecisionReflection.symbol.ilike(f"%{query}%"),
                            DecisionReflection.reflection_text.ilike(f"%{query}%"),
                            DecisionReflection.specific_lesson.ilike(f"%{query}%"),
                        )
                    )
                    .order_by(DecisionReflection.id.desc())
                    .limit(5)
                )
            else:
                q = select(DecisionReflection).order_by(DecisionReflection.id.desc()).limit(5)
            return list((await session.execute(q)).scalars().all())

    async def list_playbook_attributions(self, *, limit: int = 10) -> list[object]:
        async with db_mod.AsyncSessionLocal() as session:
            return list(
                (
                    await session.execute(
                        select(PlaybookRuleAttribution)
                        .order_by(PlaybookRuleAttribution.times_triggered.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )

    async def get_ohlcv_and_smc_data(
        self,
        sym: str,
        tf: str,
        *,
        include_smc: bool = False,
        limit: int = 80,
    ) -> dict[str, object]:
        rows: list[object] = []
        warmup_rows: list[object] = []
        fvg_list: list[dict[str, object]] = []
        ob_list: list[dict[str, object]] = []
        swing_points: list[dict[str, object]] = []
        structure_breaks: list[dict[str, object]] = []
        eff_limit = max(2, int(limit or 80))
        warmup_limit = max(eff_limit, 280)
        async with db_mod.get_session() as session:
            db_rows = (
                (
                    await session.execute(
                        select(PriceOHLCV)
                        .where(PriceOHLCV.symbol == sym, PriceOHLCV.timeframe == tf)
                        .order_by(PriceOHLCV.timestamp.desc())
                        .limit(warmup_limit)
                    )
                )
                .scalars()
                .all()
            )
            if db_rows:
                warmup_rows = list(reversed(db_rows))
                rows = warmup_rows[-eff_limit:]
            if include_smc:
                fvg_rows = (
                    (
                        await session.execute(
                            select(FVGZone)
                            .where(
                                FVGZone.symbol == sym,
                                FVGZone.timeframe == tf,
                                FVGZone.filled_at.is_(None),
                            )
                            .order_by(FVGZone.formed_at.desc())
                            .limit(10)
                        )
                    )
                    .scalars()
                    .all()
                )
                fvg_list = [
                    {
                        "top": float(f.gap_high),
                        "bottom": float(f.gap_low),
                        "direction": f.direction,
                        "type": f.direction,
                        "formed_at": f.formed_at,
                    }
                    for f in fvg_rows
                ]
                ob_rows = (
                    (
                        await session.execute(
                            select(OrderBlock)
                            .where(
                                OrderBlock.symbol == sym,
                                OrderBlock.timeframe == tf,
                                OrderBlock.mitigated_at.is_(None),
                            )
                            .order_by(OrderBlock.formed_at.desc())
                            .limit(10)
                        )
                    )
                    .scalars()
                    .all()
                )
                ob_list = [
                    {
                        "high": float(o.price_high),
                        "low": float(o.price_low),
                        "direction": o.direction,
                        "type": o.direction,
                        "formed_at": o.formed_at,
                    }
                    for o in ob_rows
                ]
                swing_rows = (
                    (
                        await session.execute(
                            select(SwingPoint)
                            .where(SwingPoint.symbol == sym, SwingPoint.timeframe == tf)
                            .order_by(SwingPoint.timestamp.desc())
                            .limit(20)
                        )
                    )
                    .scalars()
                    .all()
                )
                swing_points = [
                    {"timestamp": s.timestamp, "time": s.timestamp, "type": s.type, "price": float(s.price)}
                    for s in swing_rows
                ]
                sb_rows = (
                    (
                        await session.execute(
                            select(StructureBreak)
                            .where(StructureBreak.symbol == sym, StructureBreak.timeframe == tf)
                            .order_by(StructureBreak.formed_at.desc())
                            .limit(6)
                        )
                    )
                    .scalars()
                    .all()
                )
                structure_breaks = [
                    {
                        "type": sb.type,
                        "direction": sb.direction,
                        "price": float(sb.price),
                        "formed_at": sb.formed_at,
                    }
                    for sb in sb_rows
                ]
        return {
            "rows": rows,
            "warmup_rows": warmup_rows,
            "fvg_list": fvg_list,
            "ob_list": ob_list,
            "swing_points": swing_points,
            "structure_breaks": structure_breaks,
        }

    async def list_active_market_intel(self, *, now: datetime) -> list[object]:
        async with db_mod.get_session() as session:
            stmt = (
                select(UserMarketIntel)
                .where(
                    UserMarketIntel.is_active.is_(True),
                    or_(UserMarketIntel.expires_at.is_(None), UserMarketIntel.expires_at > now),
                )
                .order_by(UserMarketIntel.created_at.desc())
            )
            return list((await session.execute(stmt)).scalars().all())

    async def archive_market_intel(self, intel_id: int, user_id_str: str) -> str:
        async with db_mod.get_session() as session:
            intel = (
                await session.execute(select(UserMarketIntel).where(UserMarketIntel.id == intel_id))
            ).scalar_one_or_none()
            if not intel:
                return "not_found"
            if not intel.is_active:
                return "already_inactive"
            intel.is_active = False
            session.add(
                ActivityLog(
                    category="intel",
                    description=f"Market Intelligence #{intel_id} deactivated via /archive_intel by user {user_id_str}",
                    actor="telegram_bot",
                )
            )
            await session.commit()
        return "archived"

    async def get_vix_and_brief_snapshot(self, *, tx: object) -> tuple[Optional[float], str]:
        session: Any = tx
        vix_row = (await session.execute(select(VIXData).order_by(desc(VIXData.date)).limit(1))).scalar_one_or_none()
        brief_row = (
            await session.execute(select(FundamentalBrief).order_by(desc(FundamentalBrief.generated_at)).limit(1))
        ).scalar_one_or_none()
        return (
            float(vix_row.close) if vix_row and vix_row.close is not None else None,
            str(brief_row.risk_sentiment or "neutral") if brief_row else "neutral",
        )

    async def list_upcoming_calendar_36h(self, currency: Optional[str]) -> list[object]:
        now = datetime.now(timezone.utc)
        until = now + timedelta(hours=36)
        async with db_mod.AsyncSessionLocal() as session:
            q = select(EconomicCalendar).where(
                EconomicCalendar.event_time >= now - timedelta(hours=2),
                EconomicCalendar.event_time <= until,
            )
            if currency:
                q = q.where(EconomicCalendar.currency.contains(currency))
            return list(
                (await session.execute(q.order_by(EconomicCalendar.event_time.asc()).limit(15))).scalars().all()
            )


__all__ = ["SqlAlchemyServiceTradingStoreRepository"]
