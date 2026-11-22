# ==============================================================================
# File: application/services/telegram_command_service.py
# ==============================================================================

"""Application facade for Telegram bot commands, callbacks, admin tools, and market charts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import logging
import math
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import desc, or_, select
from sqlalchemy import update as sql_update

logger = logging.getLogger("TradingAgent.Application.TelegramCommandService")


class TelegramCommandService:
    """Encapsulates DB, RiskGate, Broker, and Memory operations for Telegram command handlers."""

    @staticmethod
    async def get_cost_report(settings: Dict[str, Any]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
        from monika.infrastructure.database.cost_tracker import CostTracker
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            b_stat = await CostTracker.check_and_update_budget_status(session, settings)
            rolling = await CostTracker.get_rolling_7day_cost(session)
        return b_stat, rolling

    @staticmethod
    async def get_calibration_lines(settings: Dict[str, Any]) -> List[str]:
        from monika.application.analytics.agent_performance_monitor import get_currency_confidence_ceiling
        from monika.application.analytics.specialist_tracker import compute_specialist_reliability
        from monika.application.calibration.confidence_calibrator import compute_confidence_calibration
        from monika.application.protocol.enhanced_cds import get_cds_thresholds_async
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import SystemConfig

        lines = ["[KONFIGURASI] *System Calibration States*"]
        async with get_session() as session:
            cal_cfg = (
                await session.execute(
                    select(SystemConfig).where(SystemConfig.key == "news_tier_calibration_directives")
                )
            ).scalar_one_or_none()
            if cal_cfg and cal_cfg.value:
                cal_data = json.loads(cal_cfg.value)
                if cal_data:
                    lines.append("\n[BERITA] *News Directives:*")
                    for k, v in cal_data.items():
                        lines.append(f"• `{k}`: {v}")

            ceilings = await get_currency_confidence_ceiling(session, days_back=30)
            if ceilings:
                lines.append("\n[TARGET] *Confidence Ceilings:*")
                for cur, cap in ceilings.items():
                    lines.append(f"• `{cur}`: Max {cap}")

            cds_thr = await get_cds_thresholds_async(session, settings)
            lines.append("\n[ANALISIS] *SSVP CDS Thresholds:*")
            for k, v in cds_thr.items():
                lines.append(f"• `{k}`: {v}")

            spec_rel = await compute_specialist_reliability(session)
            if spec_rel.get("specialists"):
                lines.append("\n[OPERATOR]‍[PORTOFOLIO] *Specialist Trust Weights:*")
                for name, d in spec_rel["specialists"].items():
                    flag = " [PERINGATAN] CHRONIC" if d.get("chronically_unreliable") else ""
                    lines.append(f"• `{name}`: {d['trust_weight']} (acc={d['accuracy_pct']}%, n={d['total']}){flag}")

            infl_cfg = (
                await session.execute(
                    select(SystemConfig).where(SystemConfig.key == "score_inflation_correction_threshold")
                )
            ).scalar_one_or_none()
            if infl_cfg and infl_cfg.value:
                infl_data = json.loads(infl_cfg.value)
                lines.append(
                    f"\n[LAPORAN] *Score Inflation Correction:* threshold={infl_data.get('threshold')} (set {infl_data.get('set_at', '')[:10]})"
                )

            try:
                cal_rep = await compute_confidence_calibration(session)
                brier = cal_rep.get("brier_score")
                ece = cal_rep.get("ece")
                if brier is not None:
                    ece_str = f", ECE={ece:.4f}" if ece is not None else ""
                    lines.append(f"\n[TARGET] *Confidence Calibration:* Brier={brier:.4f}{ece_str}")
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")
        return lines

    @staticmethod
    async def get_edge_assessment() -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        from monika.application.analytics.analysis_tracker import (
            compute_factor_effectiveness,
            get_direction_accuracy_report,
        )
        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            dir_acc = await get_direction_accuracy_report(session, 14)
            factors = await compute_factor_effectiveness(session, 30)
            stats = await PaperTracker().get_statistics(session)
        return stats, dir_acc, factors

    @staticmethod
    async def get_open_positions() -> List[Any]:
        from monika.application.services.portfolio_service import PortfolioService
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            return list(await PortfolioService.get_open_positions(session))

    @staticmethod
    async def run_debate(symbol: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        from monika.application.analysis.prefetch.pipeline import prefetch_pipeline
        from monika.application.graph.nodes.debate.subgraph import DebateOrchestrator
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            market_data = await prefetch_pipeline.get_market_context(symbol, session=session)
            return dict(
                await DebateOrchestrator(settings).run_symbol_debate(symbol, market_data=market_data, session=session)
            )

    @staticmethod
    async def get_audit_trail(ticket: Optional[int] = None) -> Dict[str, Any]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import AssetAnalysis
        from monika.infrastructure.database.repositories import PositionRepository

        async with get_session() as session:
            pos_repo = PositionRepository(session)
            if ticket is not None:
                pos = await pos_repo.get_by_ticket(ticket)
                if not pos:
                    return {"found": False, "pos": None, "analysis": None}
                analysis = await session.get(AssetAnalysis, pos.analysis_id) if pos.analysis_id else None
                return {"found": True, "pos": pos, "analysis": analysis}
            positions = list(await pos_repo.get_recent_positions(limit=5))
            return {"found": bool(positions), "positions": positions}

    @staticmethod
    async def get_tearsheet_trades(days: int) -> List[Any]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import PaperTradeRecord, Position

        since = datetime.now(timezone.utc) - timedelta(days=days)
        async with get_session() as session:
            trades = (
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
                trades = (
                    (
                        await session.execute(
                            select(Position).where(Position.status == "closed").where(Position.closed_at >= since)
                        )
                    )
                    .scalars()
                    .all()
                )
        return list(trades)

    @staticmethod
    async def set_trailing_override(
        *,
        ticket_num: int,
        params: Optional[Dict[str, Any]] = None,
        reset_to_default: bool = False,
        actor: str = "telegram_admin",
    ) -> Dict[str, Any]:
        from monika.application.services.risk_control_service import RiskControlService
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            return await RiskControlService.set_trailing_override(
                session, ticket_num, params, reset_to_default=reset_to_default, actor=actor
            )

    @staticmethod
    def get_broker_pending_orders() -> List[Dict[str, Any]]:
        from monika.infrastructure.brokers.mt5_client import _get_orders

        return list(_get_orders())

    @staticmethod
    async def pause_trading(
        *,
        settings: Dict[str, Any],
        execution_service: Any,
        reason: str,
        duration_hours: Optional[float] = None,
    ) -> None:
        from monika.application.bootstrap import resolve_shared_risk_gate
        from monika.infrastructure.database.db import get_session

        gate = getattr(execution_service, "risk_gate", None) or resolve_shared_risk_gate(settings)
        async with get_session() as session:
            await gate.pause_trading(session, reason, duration_hours=duration_hours)

    @staticmethod
    async def resume_trading(*, settings: Dict[str, Any], execution_service: Any) -> None:
        from monika.application.agent.estop import disarm_estop
        from monika.application.bootstrap import resolve_shared_risk_gate
        from monika.core.paths import get_data_dir
        from monika.infrastructure.database.cost_tracker import CostTracker
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            if execution_service and hasattr(execution_service, "resume_trading"):
                await execution_service.resume_trading(session, requested_by="telegram_admin")
            else:
                gate = getattr(execution_service, "risk_gate", None) or resolve_shared_risk_gate(settings)
                await gate.resume_trading(session, allow_clear_emergency=True, clear_disk_flag=True)
                (get_data_dir() / "kill_switch.flag").unlink(missing_ok=True)
                disarm_estop()
            await CostTracker.clear_budget_pause(session)

    @staticmethod
    async def get_suspended_symbols(settings: Dict[str, Any]) -> List[str]:
        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            return list(await PaperTracker(settings).get_suspended_symbols(session))

    @staticmethod
    async def suspend_symbol(
        *, settings: Dict[str, Any], symbol: str, duration_hours: float, reason: str
    ) -> Dict[str, Any]:
        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            return dict(
                await PaperTracker(settings).suspend_symbol(
                    session=session, symbol=symbol, duration_hours=duration_hours, reason=reason
                )
            )

    @staticmethod
    async def unsuspend_symbol(*, settings: Dict[str, Any], symbol: str) -> bool:
        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            return bool(await PaperTracker(settings).unsuspend_symbol(session, symbol))

    @staticmethod
    async def unsuspend_all(*, settings: Dict[str, Any]) -> List[str]:
        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            return list(await PaperTracker(settings).unsuspend_all(session))

    @staticmethod
    async def compute_partial_close_volume(*, ticket: int, pct: float) -> Tuple[bool, Any]:
        from monika.domain.risk.position_math import quantize_volume_down
        from monika.domain.risk.position_sizing import get_instrument_spec
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import Position

        async with get_session() as session:
            pos = (
                await session.execute(
                    select(Position).where(or_(Position.mt5_ticket == ticket, Position.id == ticket)).limit(1)
                )
            ).scalar_one_or_none()
            if not pos or not pos.volume:
                return False, f"[GAGAL] Posisi #{ticket} tidak ditemukan untuk kalkulasi partial close (Fail-Closed)."
            raw_vol = float(pos.volume) * pct
            spec = get_instrument_spec(pos.symbol) if pos.symbol else None
            vol_step = spec.lot_step if (spec and spec.lot_step > 0) else 0.01
            vol_min = spec.min_lot if (spec and spec.min_lot > 0) else 0.01
            vol_max = spec.max_lot if (spec and spec.max_lot > 0) else 100.0
            try:
                volume = quantize_volume_down(raw_vol, step=vol_step, min_vol=vol_min, max_vol=vol_max)
            except ValueError:
                return (
                    False,
                    f"[DITOLAK] Volume partial close ({raw_vol:.4f}) berada di bawah minimum {vol_min} untuk {pos.symbol}.",
                )
        return True, volume

    @staticmethod
    async def apply_risk_override(
        *,
        payload_dict: Dict[str, Any],
        reason: str,
        settings: Optional[Dict[str, Any]],
        reset: bool,
    ) -> Dict[str, Any]:
        from monika.application.services.config_management_service import ConfigManagementService
        from monika.application.services.risk_control_service import RiskControlService
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            return await RiskControlService.apply_risk_override(
                session=session,
                payload_dict=payload_dict,
                actor="telegram_admin",
                reason=reason,
                settings=settings,
                reset=reset,
                reload_fn=ConfigManagementService.reload_runtime_components,
            )

    @staticmethod
    async def reject_trade_proposal(analysis_id_str: str, *, description: str) -> None:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import ActivityLog, AssetAnalysis, PaperTradeRecord

        async with get_session() as session:
            session.add(ActivityLog(category="trading", description=description, actor="telegram_admin"))
            try:
                analysis_id = int(analysis_id_str)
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

    @staticmethod
    async def trigger_emergency_kill_callback(execution_service: Any) -> Any:
        from monika.application.services.trading_service import TradingService
        from monika.infrastructure.database.db import get_session

        try:
            async with get_session() as session:
                await TradingService.emergency_kill(session, reason="Telegram kill switch", actor="telegram_admin")
        except Exception as exc:
            logger.warning("[TelegramBot] TradingService kill switch record: %s", exc)

        if execution_service:
            return await execution_service.kill_switch("Telegram kill switch")
        return None

    @staticmethod
    async def record_system_activity(category: str, description: str, actor: str = "telegram_admin") -> None:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import ActivityLog

        async with get_session() as session:
            session.add(ActivityLog(category=category, description=description, actor=actor))
            await session.commit()

    @staticmethod
    def get_runtime_model_registry() -> Any:
        from monika.infrastructure.providers.runtime_model_registry import RuntimeModelRegistry

        return RuntimeModelRegistry.get_instance()

    @staticmethod
    async def execute_voice_approved_analysis(
        *,
        symbol: str,
        direction: str,
        sl: float,
        tp: Optional[float],
        effective_lots: float,
        transcript: str,
        execution_service: Any,
    ) -> Any:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import AssetAnalysis

        async with get_session() as session:
            entry_zone_dict: Dict[str, Any] = {"type": "market"}
            if effective_lots > 0:
                entry_zone_dict["lots"] = effective_lots
                entry_zone_dict["lot_size"] = effective_lots
            analysis = AssetAnalysis(
                symbol=symbol,
                generated_at=datetime.now(timezone.utc),
                decision=direction,
                confidence=0.85,
                entry_zone=json.dumps(entry_zone_dict),
                stop_loss=sl,
                take_profit=tp,
                rationale=f"Voice Note Approval Execution: {transcript}",
            )
            session.add(analysis)
            await session.flush()
            exec_kwargs: Dict[str, Any] = {}
            if effective_lots > 0:
                exec_kwargs["lots"] = effective_lots
                exec_kwargs["lot_size"] = effective_lots
            return await execution_service.execute_analysis(session, analysis, **exec_kwargs)

    @staticmethod
    async def simulate_counterfactual(trade_id: int, sl_delta: float, tp_delta: float) -> Dict[str, Any]:
        from monika.application.analysis.memory.counterfactual_simulator import CounterfactualSimulator
        from monika.infrastructure.database.db import get_session

        async with get_session() as sess:
            return dict(
                await CounterfactualSimulator().simulate_single_trade_counterfactual(sess, trade_id, sl_delta, tp_delta)
            )

    @staticmethod
    async def export_user_chat(user_id: str, limit: int) -> List[Dict[str, str]]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import TelegramConversation

        async with get_session() as session:
            rows = (
                (
                    await session.execute(
                        select(TelegramConversation)
                        .where(TelegramConversation.telegram_user_id == user_id)
                        .order_by(TelegramConversation.timestamp.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
        return [{"role": r.role, "content": r.message} for r in reversed(rows)]

    @staticmethod
    async def undo_user_chat(user_id: str) -> int:
        from sqlalchemy import delete as sql_delete

        from monika.application.agent.state_rewind import StateRewindManager
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import TelegramConversation
        from monika.infrastructure.database.session_db_wal import DEFAULT_SESSION_DB_PATH, get_session_db_wal

        async with get_session() as session:
            recent = (
                (
                    await session.execute(
                        select(TelegramConversation)
                        .where(TelegramConversation.telegram_user_id == user_id)
                        .order_by(TelegramConversation.timestamp.desc())
                        .limit(2)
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

        try:
            if DEFAULT_SESSION_DB_PATH.exists():
                import asyncio

                await asyncio.to_thread(StateRewindManager(get_session_db_wal()).rewind_session, user_id)
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")
        return len(ids_to_del)

    @staticmethod
    async def create_db_backup(settings: Dict[str, Any]) -> Dict[str, Any]:
        from monika.infrastructure.database.backup import create_backup

        return dict(await create_backup(settings, force=True))

    @staticmethod
    async def search_memory_reflections(query: str) -> List[Any]:
        from monika.infrastructure.database.db import AsyncSessionLocal
        from monika.infrastructure.database.models import DecisionReflection

        async with AsyncSessionLocal() as session:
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

    @staticmethod
    async def get_playbook_attributions(limit: int = 10) -> List[Any]:
        from monika.infrastructure.database.db import AsyncSessionLocal
        from monika.infrastructure.database.models import PlaybookRuleAttribution

        async with AsyncSessionLocal() as session:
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

    @staticmethod
    async def get_weekly_macro_summary(days: int, curr: Optional[str], settings: Dict[str, Any]) -> Dict[str, Any]:
        from monika.application.analysis.tools.handlers.macro_tools import handle_get_weekly_macro_summary
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            return dict(
                await handle_get_weekly_macro_summary(
                    {"days_ahead": days, "currencies": curr}, session=session, settings=settings
                )
            )

    @staticmethod
    async def get_ohlcv_and_smc_data(
        sym: str, tf: str, *, include_smc: bool = False, limit: int = 80
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import FVGZone, OrderBlock, PriceOHLCV

        rows: List[Any] = []
        fvg_list: List[Dict[str, Any]] = []
        ob_list: List[Dict[str, Any]] = []
        async with get_session() as session:
            db_rows = (
                (
                    await session.execute(
                        select(PriceOHLCV)
                        .where(PriceOHLCV.symbol == sym, PriceOHLCV.timeframe == tf)
                        .order_by(PriceOHLCV.timestamp.desc())
                        .limit(limit)
                    )
                )
                .scalars()
                .all()
            )
            if db_rows:
                rows = list(reversed(db_rows))
            if include_smc:
                fvg_rows = (
                    (
                        await session.execute(
                            select(FVGZone)
                            .where(FVGZone.symbol == sym, FVGZone.timeframe == tf)
                            .order_by(FVGZone.formed_at.desc())
                            .limit(10)
                        )
                    )
                    .scalars()
                    .all()
                )
                fvg_list = [
                    {"top": float(f.gap_high), "bottom": float(f.gap_low), "type": f.direction} for f in fvg_rows
                ]
                ob_rows = (
                    (
                        await session.execute(
                            select(OrderBlock)
                            .where(OrderBlock.symbol == sym, OrderBlock.timeframe == tf)
                            .order_by(OrderBlock.formed_at.desc())
                            .limit(10)
                        )
                    )
                    .scalars()
                    .all()
                )
                ob_list = [
                    {"high": float(o.price_high), "low": float(o.price_low), "type": o.direction} for o in ob_rows
                ]
        return {"rows": rows, "fvg_list": fvg_list, "ob_list": ob_list}

    @staticmethod
    async def get_active_market_intel() -> List[Any]:
        import monika.core.primitives.clock as clock
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import UserMarketIntel

        now = clock.now()
        async with get_session() as session:
            stmt = (
                select(UserMarketIntel)
                .where(
                    UserMarketIntel.is_active.is_(True),
                    or_(UserMarketIntel.expires_at.is_(None), UserMarketIntel.expires_at > now),
                )
                .order_by(UserMarketIntel.created_at.desc())
            )
            return list((await session.execute(stmt)).scalars().all())

    @staticmethod
    async def archive_market_intel(intel_id: int, user_id_str: str) -> str:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import ActivityLog, UserMarketIntel

        async with get_session() as session:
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

    @staticmethod
    async def get_regime_snapshot(symbol: str, settings: Dict[str, Any]) -> Dict[str, Any]:
        from monika.application.analysis.calculators.technical_regime_calculator import classify_market_regime
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import FundamentalBrief, VIXData

        async with get_session() as session:
            try:
                regime_data = await classify_market_regime(session, symbol, settings=settings)
                final_regime = regime_data.get("regime", "UNKNOWN")
                quality = regime_data.get("composite_quality", 0.0)
                adx = regime_data.get("adx")
                vol_ratio = regime_data.get("vol_ratio")
            except Exception as exc:
                final_regime, quality, adx, vol_ratio = f"Calculated ({exc})", 0.0, None, None

            vix_row = (
                await session.execute(select(VIXData).order_by(desc(VIXData.date)).limit(1))
            ).scalar_one_or_none()
            brief_row = (
                await session.execute(select(FundamentalBrief).order_by(desc(FundamentalBrief.generated_at)).limit(1))
            ).scalar_one_or_none()
        return {
            "regime": final_regime,
            "quality": quality,
            "adx": adx,
            "vol_ratio": vol_ratio,
            "vix_val": vix_row.close if vix_row else None,
            "macro_sentiment": (brief_row.risk_sentiment or "neutral") if brief_row else "neutral",
        }

    @staticmethod
    async def get_upcoming_calendar_36h(currency: Optional[str]) -> List[Any]:
        from monika.infrastructure.database.db import AsyncSessionLocal
        from monika.infrastructure.database.models import EconomicCalendar

        now = datetime.now(timezone.utc)
        until = now + timedelta(hours=36)
        async with AsyncSessionLocal() as session:
            q = select(EconomicCalendar).where(
                EconomicCalendar.event_time >= now - timedelta(hours=2),
                EconomicCalendar.event_time <= until,
            )
            if currency:
                q = q.where(EconomicCalendar.currency.contains(currency))
            return list(
                (await session.execute(q.order_by(EconomicCalendar.event_time.asc()).limit(15))).scalars().all()
            )
