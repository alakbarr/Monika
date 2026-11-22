# ==============================================================================
# File: application/services/dashboard_query_service.py
# ==============================================================================

"""Application facade for System Health, Diagnostics, Overview, Activity, and Edge Metrics."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import time
from typing import Any, Callable, Dict, List, Optional

from sqlalchemy import select, text

from monika.core.serialization import fast_json

logger = logging.getLogger("TradingAgent.Application.DashboardQueryService")


def _default_session_factory() -> Any:
    from monika.infrastructure.database.db import AsyncSessionLocal

    return AsyncSessionLocal


def parse_iso_datetime(val: Any) -> Optional[datetime]:
    """Parse raw string, date, or datetime from DB into a UTC-aware datetime object."""
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    if isinstance(val, date):
        return datetime.combine(val, datetime.min.time(), tzinfo=timezone.utc)
    if isinstance(val, str):
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
            return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        except Exception:
            return None
    return None


class DashboardQueryService:
    """Encapsulates DB, telemetry, and MT5 health queries for Dashboard system & overview routes."""

    @staticmethod
    async def record_activity(
        *,
        category: str,
        description: str,
        actor: str,
        related_id: Optional[int] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> None:
        from monika.infrastructure.database.models import ActivityLog

        factory = session_factory or _default_session_factory()
        try:
            async with factory() as session:
                session.add(
                    ActivityLog(
                        category=category,
                        description=description,
                        actor=actor,
                        related_id=related_id,
                    )
                )
                await session.commit()
        except Exception as exc:
            logger.debug("Failed writing activity log: %s", exc)

    @staticmethod
    async def get_health(*, start_time: float) -> Dict[str, Any]:
        from monika.infrastructure.database.db import get_engine

        engine = get_engine()
        db_ok = False
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            db_ok = True
        except Exception as exc:
            logger.warning("DB health check failed: %s", exc)

        mt5_common = os.getenv("MT5_COMMON_FILES_PATH")
        if not mt5_common:
            if os.name == "nt":
                mt5_common = os.path.expandvars(r"%APPDATA%\MetaQuotes\Terminal\Common\Files")
            else:
                mt5_common = "/root/.wine/drive_c/users/root/AppData/Roaming/MetaQuotes/Terminal/Common/Files"
        ea_hb_file = Path(mt5_common) / "ea_heartbeat.txt"
        mt5_connected = False
        try:
            if ea_hb_file.exists():
                ts = int(ea_hb_file.read_text().strip())
                mt5_connected = (int(time.time()) - ts) < 120
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        return {
            "status": "ok" if db_ok else "degraded",
            "uptime_seconds": int(time.time() - start_time),
            "db_connected": db_ok,
            "mt5_connected": mt5_connected,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def get_health_diagnostics(
        *,
        start_time: float,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.db import get_engine
        from monika.infrastructure.database.repositories.delivery_ledger_repo import (
            SqlAlchemyDeliveryLedgerRepository,
        )
        from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter

        engine = get_engine()
        db_ok = False
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            db_ok = True
        except Exception as exc:
            logger.warning("DB health check failed: %s", exc)

        mt5_common = os.path.expandvars(r"%APPDATA%\MetaQuotes\Terminal\Common\Files")
        ea_hb_file = Path(mt5_common) / "ea_heartbeat.txt"
        heartbeat_age: Optional[int] = None
        mt5_connected = False
        try:
            if ea_hb_file.exists():
                ts = int(ea_hb_file.read_text().strip())
                heartbeat_age = int(time.time()) - ts
                mt5_connected = heartbeat_age < 120
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        last_scraper = None
        last_cycle = None
        try:
            async with engine.connect() as conn:
                scraper_res = await conn.execute(
                    text("SELECT MAX(timestamp) FROM activity_log WHERE category = 'scraping'")
                )
                last_scraper = parse_iso_datetime(scraper_res.scalar_one_or_none())
                cycle_res = await conn.execute(
                    text("SELECT MAX(timestamp) FROM activity_log WHERE category = 'analysis'")
                )
                last_cycle = parse_iso_datetime(cycle_res.scalar_one_or_none())
        except Exception as exc:
            logger.warning("ActivityLog query failed: %s", exc)

        api_cost = 0.0
        try:
            async with engine.connect() as conn:
                cost_res = await conn.execute(text("SELECT value FROM system_config WHERE key = 'api_costs'"))
                cost_val = cost_res.scalar_one_or_none()
                if cost_val:
                    api_cost = json.loads(cost_val).get("total_usd_ytd", 0.0)
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        data_freshness: Dict[str, Any] = {}
        try:
            async with engine.connect() as conn:
                now_dt = datetime.now(timezone.utc)
                now_ts = now_dt.timestamp()

                res = await conn.execute(text("SELECT MAX(fetched_at) FROM news_items"))
                n_dt = parse_iso_datetime(res.scalar_one_or_none())
                data_freshness["news_hours_old"] = round((now_ts - n_dt.timestamp()) / 3600, 1) if n_dt else None

                res = await conn.execute(text("SELECT MAX(fetched_at) FROM economic_calendar"))
                c_dt = parse_iso_datetime(res.scalar_one_or_none())
                data_freshness["calendar_hours_old"] = round((now_ts - c_dt.timestamp()) / 3600, 1) if c_dt else None

                res = await conn.execute(text("SELECT MAX(date) FROM vix_data"))
                v_dt = parse_iso_datetime(res.scalar_one_or_none())
                data_freshness["vix_days_old"] = (now_dt.date() - v_dt.date()).days if v_dt else None

                res = await conn.execute(text("SELECT MAX(report_date) FROM cot_report"))
                cot_dt = parse_iso_datetime(res.scalar_one_or_none())
                data_freshness["cot_days_old"] = (now_dt.date() - cot_dt.date()).days if cot_dt else None
        except Exception as exc:
            logger.warning("Data freshness check failed: %s", exc)

        gemini_quota: Dict[str, Any] = {}
        try:
            factory = session_factory or _default_session_factory()
            async with factory() as session:
                limiter = GeminiRateLimiter(session)
                gemini_quota["flash"] = await limiter.get_usage("flash")
                gemini_quota["flash_lite"] = await limiter.get_usage("flash_lite")
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        dead_letter_count = 0
        try:
            dead_letter_count = await SqlAlchemyDeliveryLedgerRepository().count_dead_letters()
        except Exception:
            dead_letter_count = 0

        return {
            "status": "ok" if db_ok else "degraded",
            "uptime_seconds": int(time.time() - start_time),
            "db_connected": db_ok,
            "mt5_connected": mt5_connected,
            "heartbeat_age_seconds": heartbeat_age,
            "last_scraper_run": last_scraper.isoformat() if last_scraper else None,
            "last_analysis_cycle": last_cycle.isoformat() if last_cycle else None,
            "gemini_api_available": bool(os.getenv("GEMINI_API_KEY")),
            "gemini_quota": gemini_quota,
            "data_freshness": data_freshness,
            "api_cost_ytd_usd": round(api_cost, 4),
            "dead_letter_count": dead_letter_count,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def get_gemini_quota_summary(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.llm.rate_limiting.gemini_rate_limiter import GeminiRateLimiter

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            limiter = GeminiRateLimiter(session)
            flash_usage = await limiter.get_usage("flash")
            lite_usage = await limiter.get_usage("flash_lite")
            return {
                "flash": {
                    **flash_usage,
                    "pct_used": round(flash_usage["used"] / max(flash_usage["max_rpd"], 1) * 100, 1),
                },
                "flash_lite": {
                    **lite_usage,
                    "pct_used": round(lite_usage["used"] / max(lite_usage["max_rpd"], 1) * 100, 1),
                },
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

    @staticmethod
    async def get_vix_history(
        *,
        limit: int = 30,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.models import VIXData

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            rows = (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(limit))).scalars().all()
            return [
                {
                    "date": (
                        r.date.date() if hasattr(r.date, "date") and callable(getattr(r.date, "date")) else r.date
                    ).isoformat()
                    if r.date
                    else None,
                    "close": round(r.close, 2) if r.close else None,
                }
                for r in reversed(rows)
            ]

    @staticmethod
    async def get_latest_brief(
        *,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.infrastructure.database.models import FundamentalBrief

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            brief = (
                await session.execute(select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(1))
            ).scalar_one_or_none()
            if not brief:
                return {"brief": None}
            structured = None
            if brief.structured_json:
                try:
                    structured = json.loads(brief.structured_json)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            return {
                "brief": {
                    "id": brief.id,
                    "generated_at": brief.generated_at.isoformat() if brief.generated_at else None,
                    "valid_until": brief.valid_until.isoformat() if brief.valid_until else None,
                    "content_markdown": brief.content_markdown or "",
                    "structured": structured,
                }
            }

    @staticmethod
    async def get_overview(
        *,
        mt5_client: Any = None,
        settings: Optional[Dict[str, Any]] = None,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> Dict[str, Any]:
        from monika.core import paths as core_paths
        from monika.infrastructure.database.models import AssetAnalysis, RiskState, VIXData
        from monika.infrastructure.database.repositories import PositionRepository, SystemConfigRepository

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            pos_repo = PositionRepository(session)
            cfg_repo = SystemConfigRepository(session)

            pos_count = await pos_repo.count_open_positions()
            today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            risk = (
                await session.execute(
                    select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
                )
            ).scalar_one_or_none()

            balance_cfg = await cfg_repo.get("account_balance") or await cfg_repo.get("initial_balance")
            balance: Optional[float] = None
            if balance_cfg:
                try:
                    balance = float(balance_cfg)
                except ValueError, TypeError:
                    balance = None
            if (balance is None or balance <= 0) and risk and getattr(risk, "starting_balance", None):
                try:
                    sb = float(getattr(risk, "starting_balance"))
                    if sb > 0:
                        balance = sb
                except ValueError, TypeError:
                    logging.getLogger("monika.suppressed").debug("suppressed")

            live_equity: Optional[float] = None
            if mt5_client and hasattr(mt5_client, "get_account_info"):
                try:
                    acct = await mt5_client.get_account_info()
                    if isinstance(acct, dict):
                        eq_val = float(acct.get("equity") or 0.0)
                        bal_val = float(acct.get("balance") or 0.0)
                        if eq_val > 0:
                            live_equity = round(eq_val, 2)
                        if bal_val > 0 and (balance is None or balance <= 0):
                            balance = round(bal_val, 2)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

            daily_pnl = round(risk.daily_pnl, 2) if risk else 0.0
            current_drawdown = round(risk.current_drawdown, 2) if risk else 0.0
            daily_pnl_pct = round((daily_pnl / balance) * 100, 2) if (balance and balance > 0) else None
            drawdown_pct = round((current_drawdown / balance) * 100, 2) if (balance and balance > 0) else None
            account_equity = (
                live_equity
                if live_equity is not None
                else (round(balance + daily_pnl, 2) if (balance and balance > 0) else None)
            )

            vix = (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(1))).scalar_one_or_none()
            last_analysis = (
                await session.execute(select(AssetAnalysis).order_by(AssetAnalysis.generated_at.desc()).limit(1))
            ).scalar_one_or_none()

            eff_settings = settings
            if not eff_settings:
                try:
                    from monika.core.config.settings import load_settings

                    eff_settings = load_settings()
                except Exception:
                    eff_settings = {}

            pt_config = (
                eff_settings.get("paper_trading", {}) if isinstance(eff_settings.get("paper_trading"), dict) else {}
            )
            if not pt_config and isinstance(eff_settings.get("trading"), dict):
                pt_config = eff_settings.get("trading", {}).get("paper_trading", {})
            is_paper = bool(pt_config.get("enabled", True)) if isinstance(pt_config, dict) else True
            trading_cfg = eff_settings.get("trading", {}) if isinstance(eff_settings.get("trading"), dict) else {}

            ks_cfg = str(await cfg_repo.get("kill_switch") or "").strip().lower() == "true"
            disk_ks = (core_paths.DATA_DIR / "kill_switch.flag").exists()
            kill_switch_active = ks_cfg or disk_ks
            sys_paused_cfg = str(await cfg_repo.get("system_paused") or "").strip().lower() == "true"
            system_paused_active = sys_paused_cfg or bool(risk and risk.trading_paused)

            return {
                "agent_status": "halted" if kill_switch_active else ("paused" if system_paused_active else "active"),
                "is_live": not is_paper,
                "is_paper": is_paper,
                "kill_switch": kill_switch_active,
                "system_paused": system_paused_active,
                "auto_execute": bool(trading_cfg.get("auto_execute", False)),
                "strategy_profile": trading_cfg.get("strategy_profile", "ai_only"),
                "decision_mode": trading_cfg.get("decision_mode", "ai_only"),
                "account_balance": round(balance, 2) if (balance and balance > 0) else None,
                "account_equity": account_equity,
                "open_positions_count": pos_count,
                "daily_pnl": daily_pnl,
                "daily_pnl_pct": daily_pnl_pct,
                "current_drawdown": current_drawdown,
                "drawdown_pct": drawdown_pct,
                "trading_paused": risk.trading_paused if risk else False,
                "pause_reason": risk.reason if risk else None,
                "vix": round(vix.close, 2) if vix else None,
                "vix_date": vix.date.isoformat() if vix else None,
                "last_analysis_at": last_analysis.generated_at.isoformat() if last_analysis else None,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }

    @staticmethod
    async def get_paper_trading_stats(*, session_factory: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        from monika.application.analytics.paper_tracker import PaperTracker

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            return dict(await PaperTracker().get_statistics(session))

    @staticmethod
    async def get_activity(
        *,
        limit: int = 50,
        category: Optional[str] = None,
        offset: int = 0,
        session_factory: Optional[Callable[[], Any]] = None,
    ) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.repositories import ActivityLogRepository

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            logs = await ActivityLogRepository(session).get_recent(limit=limit, offset=offset, category=category)
            return [
                {
                    "id": log.id,
                    "timestamp": log.timestamp.isoformat() if log.timestamp else None,
                    "category": log.category,
                    "description": log.description,
                    "related_id": log.related_id,
                    "actor": log.actor,
                }
                for log in logs
            ]

    @staticmethod
    async def get_factor_analysis(*, session_factory: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        from monika.application.analytics.analysis_tracker import compute_factor_effectiveness

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            return dict(await compute_factor_effectiveness(session, days_back=60))

    @staticmethod
    async def get_edge_metrics(*, session_factory: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        from monika.infrastructure.database.models import AssetAnalysis, PaperTradeRecord

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            now = datetime.now(timezone.utc)
            results: Dict[str, Any] = {}
            for days in (7, 14, 30):
                since = now - timedelta(days=days)
                records = (
                    await session.execute(
                        select(PaperTradeRecord, AssetAnalysis)
                        .outerjoin(AssetAnalysis, PaperTradeRecord.analysis_id == AssetAnalysis.id)
                        .where(PaperTradeRecord.closed_at >= since)
                        .where(PaperTradeRecord.status == "closed")
                        .where(PaperTradeRecord.exit_reason.in_(["sl_hit", "tp_hit"]))
                    )
                ).all()
                if not records:
                    results[f"{days}d"] = {"insufficient_data": True}
                    continue
                wins = [r for r, _a in records if r.exit_reason == "tp_hit"]
                rr_values = []
                for r, _a in records:
                    if r.entry_price and r.stop_loss and r.exit_price and r.exit_reason == "tp_hit":
                        sl_dist = abs(r.entry_price - r.stop_loss)
                        tp_dist = (
                            abs(r.exit_price - r.entry_price)
                            if r.direction == "buy"
                            else abs(r.entry_price - r.exit_price)
                        )
                        if sl_dist > 0:
                            rr_values.append(tp_dist / sl_dist)
                win_rate = len(wins) / len(records)
                loss_rate = 1 - win_rate
                avg_rr = sum(rr_values) / len(rr_values) if rr_values else 0.0
                expectancy = (win_rate * avg_rr) - loss_rate
                hold_times = [r.holding_hours for r, _a in records if r.holding_hours]
                results[f"{days}d"] = {
                    "total_trades": len(records),
                    "win_rate_pct": round(win_rate * 100, 1),
                    "avg_rr_achieved": round(avg_rr, 2) if rr_values else 0.0,
                    "expectancy_per_trade_R": round(expectancy, 3),
                    "is_profitable": expectancy > 0,
                    "avg_holding_hours": round(sum(hold_times) / len(hold_times), 1) if hold_times else None,
                    "by_symbol": {},
                }
            return {
                "edge_metrics": results,
                "alert": any(
                    r.get("expectancy_per_trade_R", 0.0) < -0.1
                    for r in results.values()
                    if isinstance(r, dict) and "expectancy_per_trade_R" in r
                ),
                "timestamp": now.isoformat(),
            }

    @staticmethod
    async def get_analysis_quality_realtime(*, session_factory: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        from sqlalchemy import or_

        from monika.infrastructure.database.models import AssetAnalysis, PaperTradeRecord

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            now = datetime.now(timezone.utc)
            last_7d = now - timedelta(days=7)
            recent_analyses = (
                (
                    await session.execute(
                        select(AssetAnalysis)
                        .where(AssetAnalysis.generated_at >= last_7d)
                        .where(AssetAnalysis.decision.in_(["buy", "sell"]))
                        .where(
                            or_(
                                AssetAnalysis.decision_source.is_(None),
                                AssetAnalysis.decision_source != "edge_registry",
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
            total = len(recent_analyses)
            missing_confluence = sum(1 for a in recent_analyses if a.confluence_score is None)
            missing_priced_in = sum(1 for a in recent_analyses if a.priced_in_score is None)
            valid_confluence = [a.confluence_score for a in recent_analyses if a.confluence_score is not None]
            valid_priced_in = [a.priced_in_score for a in recent_analyses if a.priced_in_score is not None]
            score_dist = {"high": 0, "medium": 0, "low": 0}
            for s in valid_confluence:
                if s >= 10:
                    score_dist["high"] += 1
                elif s >= 7:
                    score_dist["medium"] += 1
                else:
                    score_dist["low"] += 1
            closed_trades = (
                (
                    await session.execute(
                        select(PaperTradeRecord)
                        .where(PaperTradeRecord.closed_at >= last_7d)
                        .where(PaperTradeRecord.status == "closed")
                    )
                )
                .scalars()
                .all()
            )
            tp_hits = sum(1 for t in closed_trades if t.exit_reason == "tp_hit")
            sl_hits = sum(1 for t in closed_trades if t.exit_reason == "sl_hit")
            win_rate = round(tp_hits / (tp_hits + sl_hits) * 100, 1) if (tp_hits + sl_hits) > 0 else None
            return {
                "period": "7d",
                "total_actionable_analyses": total,
                "missing_confluence_score_pct": round(missing_confluence / max(total, 1) * 100, 1),
                "missing_priced_in_score_pct": round(missing_priced_in / max(total, 1) * 100, 1),
                "avg_confluence_score": round(sum(valid_confluence) / len(valid_confluence), 2)
                if valid_confluence
                else None,
                "avg_priced_in_score": round(sum(valid_priced_in) / len(valid_priced_in), 2)
                if valid_priced_in
                else None,
                "compliance_rate_pct": round((1 - missing_confluence / max(total, 1)) * 100, 1),
                "confluence_score_distribution": score_dist,
                "closed_trades_7d": len(closed_trades),
                "win_rate_pct": win_rate,
                "alert": missing_confluence / max(total, 1) > 0.1,
            }

    @staticmethod
    async def get_ssvp_health(*, session_factory: Optional[Callable[[], Any]] = None) -> Dict[str, Any]:
        from monika.infrastructure.database.models import SystemConfig

        factory = session_factory or _default_session_factory()
        async with factory() as session:
            cfg_calib = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == "cds_threshold_calibration"))
            ).scalar_one_or_none()
            calib_data: Dict[str, Any] = {}
            if cfg_calib and cfg_calib.value:
                try:
                    calib_data = fast_json.loads(cfg_calib.value)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            cfg_infl = (
                (
                    await session.execute(
                        select(SystemConfig).where(
                            SystemConfig.key.in_(["score_inflation_correction_threshold", "score_inflation_report"])
                        )
                    )
                )
                .scalars()
                .first()
            )
            infl_data: Dict[str, Any] = {}
            if cfg_infl and cfg_infl.value:
                try:
                    infl_data = fast_json.loads(cfg_infl.value)
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")
            return {
                "calibration": calib_data,
                "inflation": infl_data,
                "status": "healthy" if calib_data.get("result", {}).get("is_cds_predictive", True) else "warning",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
