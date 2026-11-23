# ==============================================================================
# File: infrastructure/database/repositories/service_cli_store_repository.py
# ==============================================================================

"""SQLAlchemy & infrastructure implementation of `ServiceCliStorePort` (PR R3.2 Wave A)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any, Mapping, Optional

from sqlalchemy import desc, func, select

from monika.infrastructure.database.db import get_session, init_db
from monika.infrastructure.database.domain_models.benchmark import BenchmarkResult, BenchmarkRun
from monika.infrastructure.database.models import (
    ActivityLog,
    AssetAnalysis,
    EconomicCalendar,
    PaperTradeRecord,
    Position,
    RiskState,
    SystemConfig,
    TelegramConversation,
    TokenUsageLog,
    UserMarketIntel,
    VIXData,
    _utcnow,
)
from monika.infrastructure.database.repositories.system_config_repository import SystemConfigRepository

logger = logging.getLogger("Monika.Infrastructure.ServiceCliStoreRepository")


class SqlAlchemyServiceCliStoreRepository:
    """Infrastructure adapter backing `ServiceCliStorePort`."""

    async def create_db_backup(self, settings: Mapping[str, object], *, force: bool = True) -> dict[str, object]:
        from monika.infrastructure.database.backup import create_backup

        return dict(await create_backup(dict(settings), force=force))

    async def inject_tui_steer(self, *, message: str, mode: str) -> None:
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

    async def list_cli_activity_logs(
        self,
        *,
        lines: int = 50,
        category: Optional[str] = None,
        severity: Optional[str] = None,
        after_id: Optional[int] = None,
    ) -> list[dict[str, object]]:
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

    async def list_tui_active_sessions_summary(self, *, limit: int = 5) -> list[dict[str, object]]:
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

    async def get_daemon_status_raw(self, *, tx: object) -> dict[str, object]:
        session: Any = tx
        cfgs = await SystemConfigRepository(session).get_all()
        cfg_map = {c.key: c.value for c in cfgs}
        risk_state = (
            await session.execute(select(RiskState).order_by(RiskState.id.desc()).limit(1))
        ).scalar_one_or_none()
        raw_eq = getattr(risk_state, "current_equity", None) if risk_state else None
        return {
            "cfg_map": cfg_map,
            "current_equity": float(raw_eq) if raw_eq is not None else None,
            "daily_pnl": float(getattr(risk_state, "daily_pnl", 0.0) or 0.0) if risk_state else None,
        }

    async def fetch_tui_db_snapshot_data(self, *, tx: object) -> dict[str, object]:
        session: Any = tx
        res_data: dict[str, object] = {
            "source": "db",
            "overview": {},
            "positions": [],
            "activity": [],
            "tokens": {},
            "signals": [],
        }

        cfgs = (await session.execute(select(SystemConfig))).scalars().all()
        cfg_map = {c.key: c.value for c in cfgs}

        real_pos = (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()
        paper_pos = (
            (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open"))).scalars().all()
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

        vix_row = (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()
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
            (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "closed"))).scalars().all()
        )
        total_trades = len(closed_trades)
        wins = sum(1 for t in closed_trades if (t.pnl_pct or 0.0) > 0 or t.exit_reason == "tp_hit")
        win_rate = (wins / total_trades * 100.0) if total_trades > 0 else 0.0
        gross_profit = sum((t.pnl_pct or 0.0) for t in closed_trades if (t.pnl_pct or 0.0) > 0)
        gross_loss = abs(sum((t.pnl_pct or 0.0) for t in closed_trades if (t.pnl_pct or 0.0) < 0))
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (gross_profit if gross_profit > 0 else 0.0)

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
            logger.debug("[ServiceCliStore] Calendar DB fetch note: %s", cal_err)
            res_data["calendar"] = []

        return res_data

    def get_context_tracker_summary(self) -> Optional[dict[str, object]]:
        try:
            from monika.infrastructure.llm.context_tracker import get_context_tracker

            summary = get_context_tracker().get_summary()
            return dict(summary) if isinstance(summary, dict) else None
        except Exception:
            return None

    async def get_latest_benchmark_results(self, *, run_id: Optional[int] = None) -> dict[str, object]:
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

    async def list_benchmark_runs(self, *, limit: int = 15) -> list[dict[str, object]]:
        await init_db()
        async with get_session() as session:
            runs = (
                (await session.execute(select(BenchmarkRun).order_by(desc(BenchmarkRun.started_at)).limit(limit)))
                .scalars()
                .all()
            )
            out: list[dict[str, object]] = []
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

    def get_auth_provider(self) -> object:
        import monika.infrastructure.auth as auth_mod

        return auth_mod


__all__ = ["SqlAlchemyServiceCliStoreRepository"]
