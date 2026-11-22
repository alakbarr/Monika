# ==============================================================================
# File: application/services/telegram_query_service.py
# ==============================================================================

"""Application query facade for Telegram bot formatters, telemetry slips, and voice providers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import os
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select

logger = logging.getLogger("TradingAgent.Application.TelegramQueryService")


class TelegramQueryService:
    """Encapsulates read-only DB and infrastructure queries for Telegram formatters and voice."""

    @staticmethod
    def resolve_voice_client_and_keys(settings: Dict[str, Any]) -> Dict[str, Any]:
        client: Any = None
        try:
            from monika.infrastructure.providers.llm_factory import get_client_for_task

            task_roles = (settings or {}).get("llm", {}).get("task_roles", {})
            if "voice_transcription" in task_roles:
                client = get_client_for_task("voice_transcription", settings)
            else:
                client = get_client_for_task("chat_telegram", settings)
        except Exception:
            client = None

        openrouter_key = (settings or {}).get("api_keys", {}).get("openrouter") or os.getenv("OPENROUTER_API_KEY")
        if not openrouter_key:
            try:
                from monika.infrastructure.llm.rate_limiting.openrouter_rate_limiter import get_free_keys, get_paid_key

                openrouter_key = get_paid_key() or (get_free_keys()[0] if get_free_keys() else None)
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        groq_key = (settings or {}).get("api_keys", {}).get("groq") or os.getenv("GROQ_API_KEY")
        if not groq_key:
            try:
                from monika.infrastructure.llm.rate_limiting.groq_rate_limiter import get_api_keys

                g_keys = get_api_keys()
                if g_keys:
                    groq_key = g_keys[0]
            except Exception:
                logging.getLogger("monika.suppressed").debug("suppressed")

        return {"client": client, "openrouter_key": openrouter_key, "groq_key": groq_key}

    @staticmethod
    async def get_stats_data() -> Tuple[Dict[str, Any], Any]:
        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.infrastructure.database.db import get_session

        async with get_session() as session:
            tracker = PaperTracker()
            stats = await tracker.get_statistics(session)
            equity_curve = await tracker.simulate_equity_curve(session)
        return stats, equity_curve

    @staticmethod
    async def get_status_data(execution_service: Any = None) -> Dict[str, Any]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import AssetAnalysis, RiskState
        from monika.infrastructure.database.repositories import PositionRepository

        async with get_session() as session:
            now = datetime.now(timezone.utc)
            pos_count = await PositionRepository(session).count_open_positions()
            today = now.replace(hour=0, minute=0, second=0, microsecond=0)
            risk = (
                await session.execute(
                    select(RiskState).where(RiskState.date >= today).order_by(RiskState.date.desc()).limit(1)
                )
            ).scalar_one_or_none()
            last_analysis = (
                await session.execute(select(AssetAnalysis).order_by(AssetAnalysis.generated_at.desc()).limit(1))
            ).scalar_one_or_none()

            balance_str = equity_str = margin_level_str = None
            if execution_service and hasattr(execution_service, "mt5"):
                try:
                    acc = await execution_service.mt5.get_account_info()
                    if acc:
                        balance_str = f"${acc.get('balance', 0.0):,.2f}"
                        equity_str = f"${acc.get('equity', 0.0):,.2f}"
                        ml = acc.get("margin_level", 0.0)
                        margin_level_str = f"{ml:.1f}%" if ml else "N/A"
                except Exception:
                    logging.getLogger("monika.suppressed").debug("suppressed")

            return {
                "status_text": "DIJEDA" if (risk and risk.trading_paused) else "AKTIF",
                "pos_count": pos_count,
                "daily_pnl": f"${risk.daily_pnl:+.2f}" if risk else "$0.00",
                "drawdown": f"${risk.current_drawdown:.2f}" if risk else "$0.00",
                "last_analysis": last_analysis.generated_at.strftime("%d %b %Y %H:%M UTC")
                if last_analysis
                else "Belum ada",
                "now_str": now.strftime("%Y-%m-%d %H:%M UTC"),
                "balance": balance_str,
                "equity": equity_str,
                "margin_level": margin_level_str,
            }

    @staticmethod
    async def get_open_positions() -> List[Any]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.repositories import PositionRepository

        async with get_session() as session:
            return list(await PositionRepository(session).get_open_positions())

    @staticmethod
    async def get_latest_brief() -> Any:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import FundamentalBrief

        async with get_session() as session:
            return (
                await session.execute(select(FundamentalBrief).order_by(FundamentalBrief.generated_at.desc()).limit(1))
            ).scalar_one_or_none()

    @staticmethod
    async def get_latest_analysis(symbol: str) -> Any:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import AssetAnalysis

        async with get_session() as session:
            return (
                await session.execute(
                    select(AssetAnalysis)
                    .where(AssetAnalysis.symbol == symbol)
                    .order_by(AssetAnalysis.generated_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

    @staticmethod
    async def get_recent_activity(limit: int = 10) -> List[Any]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import ActivityLog

        async with get_session() as session:
            return list(
                (await session.execute(select(ActivityLog).order_by(ActivityLog.timestamp.desc()).limit(limit)))
                .scalars()
                .all()
            )

    @staticmethod
    async def get_risk_slip_data(settings: Dict[str, Any]) -> Dict[str, Any]:
        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import RiskState

        async with get_session() as session:
            today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            risk = (
                await session.execute(
                    select(RiskState).where(RiskState.date >= today).order_by(RiskState.date.desc()).limit(1)
                )
            ).scalar_one_or_none()
            suspended = await PaperTracker(settings).get_suspended_symbols(session)

        paper_cfg = settings.get("trading", {}).get("paper_trading", {})
        streak_policy = paper_cfg.get("streak_loss_policy", "warn_and_scale")
        auto_exec = settings.get("trading", {}).get("auto_execute", False)
        reason = risk.reason if (risk and risk.reason) else None
        cb_status = "NORMAL (OFF)"
        if risk and risk.trading_paused:
            cb_status = f"TRIGGERED ({reason or 'PAUSED'})"
        elif (
            risk
            and getattr(risk, "current_drawdown", 0)
            and risk.current_drawdown
            >= float(settings.get("trading", {}).get("risk", {}).get("max_daily_drawdown_percent", 4.0))
        ):
            cb_status = "MAX DD TRIGGERED"
        return {
            "status_text": "DIJEDA" if (risk and risk.trading_paused) else "AKTIF",
            "mode": "LIVE" if auto_exec else "PAPER",
            "streak_policy": streak_policy,
            "suspended_symbols": suspended,
            "daily_pnl": f"${risk.daily_pnl:+.2f}" if risk else None,
            "drawdown": f"${risk.current_drawdown:.2f}" if risk else None,
            "reason": reason,
            "circuit_breaker": cb_status,
        }

    @staticmethod
    async def get_risk_deep_data(settings: Dict[str, Any], execution_service: Any = None) -> Dict[str, Any]:
        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.application.bootstrap import resolve_shared_risk_gate
        from monika.core.telemetry.token_budgeter import TokenBudgetManager
        from monika.infrastructure.database.db import get_session

        gate = getattr(execution_service, "risk_gate", None) or resolve_shared_risk_gate(settings)
        async with get_session() as session:
            scorecard = await gate.get_current_scorecard(session)

        edge_summary = None
        try:
            async with get_session() as session:
                stats = await PaperTracker(settings).get_statistics(session)
                edge_summary = {
                    "expectancy": f"{stats.get('expectancy_per_trade_R', 0):+.2f}R",
                    "win_rate": f"{stats.get('win_rate_pct', 0):.1f}%",
                }
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        token_budget = None
        try:
            summary = TokenBudgetManager.get_instance().get_budget_summary()
            used_pct = summary.get("total_pct_used", 0)
            token_budget = {
                "tier": "NORMAL" if used_pct < 70 else ("COMPRESSED" if used_pct < 90 else "DEGRADED"),
                "capacity_pct": max(0, 100 - used_pct),
            }
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

        return {"scorecard": scorecard, "edge_summary": edge_summary, "token_budget": token_budget}

    @staticmethod
    async def get_latest_analysis_time() -> Optional[datetime]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import AssetAnalysis

        async with get_session() as session:
            res = (
                await session.execute(select(AssetAnalysis).order_by(AssetAnalysis.generated_at.desc()).limit(1))
            ).scalar_one_or_none()
            return res.generated_at if res else None

    @staticmethod
    async def get_trailing_positions() -> List[Dict[str, Any]]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import Position

        async with get_session() as session:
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

    @staticmethod
    async def get_fedwatch_data() -> Dict[str, Any]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import CentralBankRateExpectation, FedWatchProbability

        async with get_session() as session:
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
                probs = p.probabilities_json
                if isinstance(probs, str):
                    try:
                        probs = json.loads(probs)
                    except Exception:
                        probs = {}
                fw_data.append({"meeting_date": p.meeting_date, "probabilities": probs})
            cb_data = [{"bank": cb.bank, "current_rate": cb.current_rate, "prob_cut": cb.prob_cut} for cb in cb_rows]
            return {"fedwatch": fw_data, "central_banks": cb_data}

    @staticmethod
    async def get_yields_data() -> Dict[str, Any]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import BondYieldData, TreasuryYield

        async with get_session() as session:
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
            latest: dict = {}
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

    @staticmethod
    async def get_fear_greed_data() -> Dict[str, Any]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import SystemConfig

        async with get_session() as session:
            cfg = (
                await session.execute(select(SystemConfig).where(SystemConfig.key == "fear_greed_latest").limit(1))
            ).scalar_one_or_none()
            if cfg and cfg.value:
                return dict(json.loads(cfg.value))
            return {"current_value": 50, "classification": "Neutral", "wow_change": 0}

    @staticmethod
    async def get_cot_data(market_code: Optional[str] = None) -> List[Dict[str, Any]]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import COTReport

        async with get_session() as session:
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

    @staticmethod
    async def get_vix_recent(limit: int = 5) -> List[Any]:
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import VIXData

        async with get_session() as session:
            return list(
                (await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(limit))).scalars().all()
            )

    @staticmethod
    async def get_credit_report() -> Dict[str, Any]:
        from monika.infrastructure.llm.rate_limiting.credit_balance_tracker import CreditBalanceTracker

        return dict(await CreditBalanceTracker.get_full_credit_report())

    @staticmethod
    async def get_weekly_report_data() -> Dict[str, Any]:
        from monika.application.analytics.analysis_tracker import (
            compute_model_source_performance,
            get_direction_accuracy_report,
        )
        from monika.application.analytics.paper_tracker import PaperTracker
        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import CyclePerformance, PaperTradeRecord, Position, TokenUsageLog

        now = datetime.now(timezone.utc)
        week_ago = now - timedelta(days=7)

        async with get_session() as session:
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

        stats: Dict[str, Any] = {}
        suspended: List[str] = []
        dir_acc: Dict[str, Any] = {}
        try:
            tracker = PaperTracker()
            async with get_session() as tracker_session:
                stats = await tracker.get_statistics(tracker_session)
                suspended = await tracker.get_suspended_symbols(tracker_session)
                dir_acc = await get_direction_accuracy_report(tracker_session, 7)
        except Exception as e:
            logger.debug("Failed to fetch tracker stats for report: %s", e)

        source_perf: Dict[str, Any] = {}
        try:
            async with get_session() as src_session:
                source_perf = await compute_model_source_performance(src_session, days_back=7)
        except Exception as e:
            logger.debug("Decision-source performance section failed: %s", e)

        return {
            "now": now,
            "week_ago": week_ago,
            "closed": closed,
            "paper_closed": paper_closed,
            "tok_result": tok_result,
            "cycles": cycles,
            "avg_cost_q": avg_cost_q,
            "stats": stats,
            "suspended": suspended,
            "dir_acc": dir_acc,
            "source_perf": source_perf,
        }
