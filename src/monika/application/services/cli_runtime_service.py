# ==============================================================================
# File: application/services/cli_runtime_service.py
# ==============================================================================

"""Application runtime facade for CLI commands, TUI dashboard data sync, and setup wizard."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any, Dict, List, Optional

from sqlalchemy import desc, func, select

logger = logging.getLogger("TradingAgent.Application.CliRuntimeService")


class CliRuntimeService:
    """Encapsulates DB, benchmark, auth, and runtime queries for CLI & TUI interfaces."""

    @staticmethod
    async def create_db_backup(settings: Dict[str, Any], *, force: bool = True) -> Dict[str, Any]:
        from monika.infrastructure.database.backup import create_backup

        return dict(await create_backup(settings, force=force))

    @staticmethod
    async def log_activity(category: str, description: str, actor: str = "cli_operator") -> None:
        from monika.infrastructure.database.db import get_session, init_db
        from monika.infrastructure.database.models import ActivityLog

        await init_db()
        async with get_session() as session:
            session.add(ActivityLog(category=category, description=description, actor=actor))
            await session.commit()

    @staticmethod
    async def inject_tui_steer(message: str, mode: str) -> None:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import ActivityLog, UserMarketIntel, _utcnow

        async with get_session() as session:
            session.add(
                UserMarketIntel(
                    telegram_user_id="tui_operator",
                    intel_type="tactical_directive",
                    title="TUI Operator Steer",
                    summary=message,
                    directive="neutral",
                    target_cycle="next_cycle_only" if mode == "follow_up" else "continuous",
                    affected_symbols="ALL",
                    is_active=True,
                    created_at=_utcnow(),
                )
            )
            session.add(
                ActivityLog(
                    category="analysis",
                    description=f"TUI Steer injected ({mode}): {message[:100]}",
                    actor="operator_tui",
                )
            )
            await session.commit()

    @staticmethod
    async def get_cli_sessions(*, source: str = "all", limit: int = 20) -> List[Dict[str, Any]]:
        from monika.application.services.session_history_service import SessionHistoryService
        from monika.infrastructure.database.db import init_db

        await init_db()
        src_filter = None if source in ("", "all") else source
        return await SessionHistoryService.list_sessions(source=src_filter, limit=limit)

    @staticmethod
    async def get_cli_logs(
        *,
        lines: int = 50,
        category: Optional[str] = None,
        severity: Optional[str] = None,
        after_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.db import get_session, init_db
        from monika.infrastructure.database.models import ActivityLog

        await init_db()
        async with get_session() as session:
            if after_id is not None:
                q = select(ActivityLog).where(ActivityLog.id > after_id).order_by(ActivityLog.timestamp.asc())
            else:
                q = select(ActivityLog).order_by(ActivityLog.timestamp.desc()).limit(lines)
            if category:
                q = q.where(ActivityLog.category == category)
            if severity:
                sev_lower = severity.lower()
                q = q.where(
                    ActivityLog.category.ilike(f"%{sev_lower}%") | ActivityLog.description.ilike(f"%{sev_lower}%")
                )
            items = (await session.execute(q)).scalars().all()
            ordered = list(items) if after_id is not None else list(reversed(items))
            return [
                {
                    "id": item.id,
                    "timestamp": item.timestamp.isoformat() if item.timestamp else "",
                    "category": item.category,
                    "actor": item.actor,
                    "description": item.description,
                }
                for item in ordered
            ]

    @staticmethod
    async def get_tui_active_sessions_summary(limit: int = 5) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import TelegramConversation

        async with get_session() as session:
            rows = (
                await session.execute(
                    select(
                        TelegramConversation.telegram_user_id,
                        func.count(TelegramConversation.id).label("cnt"),
                    )
                    .group_by(TelegramConversation.telegram_user_id)
                    .order_by(desc("cnt"))
                    .limit(limit)
                )
            ).all()
            return [{"session_id": str(r.telegram_user_id), "count": int(r.cnt)} for r in rows]

    @staticmethod
    async def get_daemon_status_snapshot() -> Dict[str, Any]:
        from monika.application.services.portfolio_service import PortfolioService
        from monika.infrastructure.database.db import get_session, init_db
        from monika.infrastructure.database.models import RiskState
        from monika.infrastructure.database.repositories.system_config_repository import SystemConfigRepository

        await init_db()
        async with get_session() as session:
            cfgs = await SystemConfigRepository(session).get_all()
            cfg_map = {c.key: c.value for c in cfgs}
            open_real = list(await PortfolioService.get_open_positions(session, is_paper=False))
            open_paper = list(await PortfolioService.get_open_positions(session, is_paper=True))
            risk_state = (
                await session.execute(select(RiskState).order_by(RiskState.id.desc()).limit(1))
            ).scalar_one_or_none()
            raw_eq = getattr(risk_state, "current_equity", None) if risk_state else None
            return {
                "cfg_map": cfg_map,
                "open_real": open_real,
                "open_paper": open_paper,
                "current_equity": float(raw_eq) if raw_eq is not None else None,
                "daily_pnl": float(getattr(risk_state, "daily_pnl", 0.0) or 0.0) if risk_state else None,
            }

    @staticmethod
    async def get_tui_db_snapshot(settings: Dict[str, Any]) -> Dict[str, Any]:
        from monika.application.bootstrap import resolve_shared_risk_gate
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import (
            ActivityLog,
            AssetAnalysis,
            EconomicCalendar,
            PaperTradeRecord,
            Position,
            RiskState,
            SystemConfig,
            TokenUsageLog,
            VIXData,
        )

        res_data: Dict[str, Any] = {
            "source": "db",
            "overview": {},
            "positions": [],
            "activity": [],
            "tokens": {},
            "signals": [],
        }

        async with get_session() as session:
            cfgs = (await session.execute(select(SystemConfig))).scalars().all()
            cfg_map = {c.key: c.value for c in cfgs}

            real_pos = (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()
            paper_pos = (
                (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open")))
                .scalars()
                .all()
            )
            res_data["positions"] = [
                {
                    "id": p.id,
                    "type": "REAL",
                    "symbol": p.symbol,
                    "direction": p.direction,
                    "volume": p.volume,
                    "entry_price": p.entry_price,
                    "sl": p.sl,
                    "tp": p.tp,
                    "pnl": round(p.pnl, 2) if p.pnl is not None else 0.0,
                }
                for p in real_pos
            ] + [
                {
                    "id": p.id,
                    "type": "PAPER",
                    "symbol": p.symbol,
                    "direction": p.direction,
                    "volume": getattr(p, "lots", 0.01),
                    "entry_price": p.entry_price,
                    "sl": p.stop_loss,
                    "tp": p.take_profit,
                    "pnl": round(getattr(p, "pnl", 0.0), 2),
                }
                for p in paper_pos
            ]

            today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            risk = (
                await session.execute(
                    select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
                )
            ).scalar_one_or_none()
            daily_pnl = round(risk.daily_pnl, 2) if risk else 0.0

            vix_row = (
                await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(1))
            ).scalar_one_or_none()
            vix_val = vix_row.close if vix_row else None

            logs = (
                (await session.execute(select(ActivityLog).order_by(ActivityLog.timestamp.desc()).limit(30)))
                .scalars()
                .all()
            )
            res_data["activity"] = [
                {
                    "id": row.id,
                    "timestamp": row.timestamp.isoformat() if row.timestamp else None,
                    "category": row.category,
                    "description": row.description,
                    "actor": row.actor,
                }
                for row in reversed(logs)
            ]

            tok_row = (
                await session.execute(
                    select(
                        func.sum(TokenUsageLog.cached_tokens).label("cached"),
                        func.sum(TokenUsageLog.input_tokens).label("inp"),
                        func.sum(TokenUsageLog.output_tokens).label("out"),
                        func.sum(TokenUsageLog.cost_estimate).label("cost"),
                    )
                )
            ).first()

            res_data["overview"] = {
                "kill_switch": str(cfg_map.get("kill_switch", "false")).lower() == "true",
                "system_paused": str(cfg_map.get("system_paused", "false")).lower() == "true",
                "auto_execute": str(cfg_map.get("auto_execute", "false")).lower() == "true",
                "open_real_positions": len(real_pos),
                "open_paper_positions": len(paper_pos),
                "daily_pnl": daily_pnl,
                "daily_pnl_pct": 0.0,
                "vix": vix_val,
            }
            res_data["tokens"] = {
                "total_cached_tokens": (tok_row.cached or 0) if tok_row else 0,
                "total_input_tokens": (tok_row.inp or 0) if tok_row else 0,
                "total_output_tokens": (tok_row.out or 0) if tok_row else 0,
                "total_cost_usd": float((tok_row.cost or 0.0)) if tok_row else 0.0,
            }

            closed_trades = (
                (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "closed")))
                .scalars()
                .all()
            )
            total_trades = len(closed_trades)
            wins = sum(1 for t in closed_trades if (t.pnl_pct or 0.0) > 0 or t.exit_reason == "tp_hit")
            win_rate = (wins / total_trades * 100.0) if total_trades > 0 else 0.0
            gross_profit = sum((t.pnl_pct or 0.0) for t in closed_trades if (t.pnl_pct or 0.0) > 0)
            gross_loss = abs(sum((t.pnl_pct or 0.0) for t in closed_trades if (t.pnl_pct or 0.0) < 0))
            profit_factor = (
                (gross_profit / gross_loss) if gross_loss > 0 else (gross_profit if gross_profit > 0 else 0.0)
            )

            recent_closed_desc = sorted(
                closed_trades,
                key=lambda x: x.closed_at or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True,
            )
            consec_losses = 0
            for t in recent_closed_desc:
                if (t.pnl_pct or 0.0) < 0 or t.exit_reason == "sl_hit":
                    consec_losses += 1
                else:
                    break

            res_data["performance"] = {
                "total_trades": total_trades,
                "win_rate": round(win_rate, 1),
                "profit_factor": round(profit_factor, 2),
                "consecutive_losses": consec_losses,
            }

            analyses = (
                (await session.execute(select(AssetAnalysis).order_by(AssetAnalysis.generated_at.desc()).limit(20)))
                .scalars()
                .all()
            )
            res_data["signals"] = [
                {
                    "id": a.id,
                    "symbol": a.symbol,
                    "direction": getattr(a, "direction", "HOLD") or "HOLD",
                    "confidence": getattr(a, "confidence", 0.0) or 0.0,
                    "entry": getattr(a, "entry_price", None),
                    "sl": getattr(a, "stop_loss", None),
                    "tp": getattr(a, "take_profit", None),
                    "status": getattr(a, "status", "analyzed") or "analyzed",
                    "timestamp": a.generated_at.strftime("%H:%M:%S") if getattr(a, "generated_at", None) else "—",
                }
                for a in analyses
            ]

            try:
                gate = resolve_shared_risk_gate(settings)
                res_data["scorecard"] = await gate.get_current_scorecard(session)
            except Exception as sc_err:
                logger.debug(f"[CliRuntimeService] Scorecard DB fetch note: {sc_err}")
                res_data["scorecard"] = []

            try:
                now_utc = datetime.now(timezone.utc)
                cal_q = (
                    select(EconomicCalendar)
                    .where(
                        EconomicCalendar.event_time >= now_utc - timedelta(hours=6),
                        EconomicCalendar.event_time <= now_utc + timedelta(days=3),
                    )
                    .order_by(EconomicCalendar.event_time.asc())
                    .limit(25)
                )
                cal_rows = (await session.execute(cal_q)).scalars().all()
                res_data["calendar"] = [
                    {
                        "event_time": c.event_time.isoformat() if c.event_time else "",
                        "currency": c.currency or "USD",
                        "event_name": c.event_name or "",
                        "impact": (c.impact or "MEDIUM").upper(),
                        "forecast": c.forecast or "—",
                        "actual": c.actual or "—",
                    }
                    for c in cal_rows
                ]
            except Exception as cal_err:
                logger.debug(f"[CliRuntimeService] Calendar DB fetch note: {cal_err}")
                res_data["calendar"] = []

        return res_data

    @staticmethod
    def get_context_tracker_summary() -> Optional[Dict[str, Any]]:
        try:
            from monika.infrastructure.llm.context_tracker import get_context_tracker

            summary = get_context_tracker().get_summary()
            return dict(summary) if isinstance(summary, dict) else None
        except Exception:
            return None

    @staticmethod
    async def get_latest_benchmark_results(run_id: Optional[int] = None) -> Dict[str, Any]:
        from monika.infrastructure.database.db import get_session, init_db
        from monika.infrastructure.database.domain_models.benchmark import BenchmarkResult, BenchmarkRun

        await init_db()
        async with get_session() as session:
            target_run_id = run_id
            if not target_run_id:
                latest = (
                    await session.execute(select(BenchmarkRun).order_by(desc(BenchmarkRun.started_at)).limit(1))
                ).scalar_one_or_none()
                if not latest:
                    return {"run_id": None, "results": []}
                target_run_id = latest.id

            rows = (
                (await session.execute(select(BenchmarkResult).where(BenchmarkResult.run_id == target_run_id)))
                .scalars()
                .all()
            )
            return {
                "run_id": target_run_id,
                "results": [
                    {
                        "model_name": r.model_name,
                        "cost_usd": r.cost_usd or 0.0,
                        "latency_s": r.latency_s or 0.0,
                        "error": r.error,
                        "overall_score": r.overall_score,
                    }
                    for r in rows
                ],
            }

    @staticmethod
    async def get_benchmark_runs(limit: int = 15) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.db import get_session, init_db
        from monika.infrastructure.database.domain_models.benchmark import BenchmarkRun

        await init_db()
        async with get_session() as session:
            runs = (
                (await session.execute(select(BenchmarkRun).order_by(desc(BenchmarkRun.started_at)).limit(limit)))
                .scalars()
                .all()
            )
            out: List[Dict[str, Any]] = []
            for r in runs:
                try:
                    tasks = json.loads(r.tasks_json) if r.tasks_json else []
                except Exception:
                    tasks = []
                try:
                    models = json.loads(r.models_json) if r.models_json else []
                except Exception:
                    models = []
                out.append(
                    {
                        "id": r.id,
                        "started_at": r.started_at.isoformat() if r.started_at else None,
                        "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                        "tasks_count": len(tasks) if isinstance(tasks, list) else 0,
                        "models_count": len(models) if isinstance(models, list) else 0,
                        "judge_model": r.judge_model or "default",
                    }
                )
            return out

    @staticmethod
    def get_auth_module() -> Any:
        import monika.infrastructure.auth as auth_mod

        return auth_mod

    @staticmethod
    def get_telegram_notifier_class() -> Any:
        from monika.infrastructure.notifications.telegram_notifier import AgentNotifier

        return AgentNotifier

    @staticmethod
    async def check_paper_graduation(settings_updates: Dict[str, Any]) -> tuple[bool, str]:
        from monika.application.services.config_management_service import ConfigManagementService
        from monika.infrastructure.database.db import AsyncSessionLocal, init_db

        await init_db()
        async with AsyncSessionLocal() as session:
            status_obj = await ConfigManagementService.check_paper_graduation(session, settings_updates)
            return bool(status_obj.passed), str(status_obj.reason)

    @staticmethod
    async def pause_trading(*, reason: str, actor: str = "tui_operator") -> None:
        from monika.application.services.trading_service import TradingService
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            await TradingService.pause_trading(session, reason=reason, actor=actor)

    @staticmethod
    async def emergency_kill(*, reason: str, actor: str = "tui_operator") -> None:
        from monika.application.services.trading_service import TradingService
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            await TradingService.emergency_kill(session, reason=reason, actor=actor)

    @staticmethod
    async def resume_trading(*, actor: str = "tui_operator") -> None:
        from monika.application.services.trading_service import TradingService
        from monika.infrastructure.database.db import get_session, init_db

        await init_db()
        async with get_session() as session:
            await TradingService.resume_trading(session, actor=actor)
