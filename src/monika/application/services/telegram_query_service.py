# ==============================================================================
# File: application/services/telegram_query_service.py
# ==============================================================================

"""Application query facade for Telegram bot formatters, telemetry slips, and voice providers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from typing import Any, Dict, List, Optional, Tuple

from monika.core.container import (
    resolve_port,
    resolve_shared_risk_gate,
)
from monika.domain.ports.service_operator_store_port import ServiceOperatorStorePort
from monika.domain.ports.service_trading_store_port import ServiceTelegramQueryStorePort

logger = logging.getLogger("TradingAgent.Application.TelegramQueryService")


def _tg_store() -> ServiceTelegramQueryStorePort:
    return resolve_port("service_telegram_query_store", ServiceTelegramQueryStorePort)


def _op_store() -> ServiceOperatorStorePort:
    return resolve_port("service_operator_store", ServiceOperatorStorePort)


class TelegramQueryService:
    """Encapsulates read-only DB and runtime queries for Telegram formatters and voice."""

    @staticmethod
    def resolve_voice_client_and_keys(settings: Dict[str, Any]) -> Dict[str, Any]:
        from monika.domain.ports.model_provider_port import ModelProviderGatewayPort

        return dict(
            resolve_port("model_provider_port", ModelProviderGatewayPort).resolve_voice_client_and_keys(settings)
        )

    @staticmethod
    async def get_stats_data() -> Tuple[Dict[str, Any], Any]:
        from monika.application.analytics.paper_tracker import PaperTracker

        async with _op_store().open_tx() as session:
            tracker = PaperTracker()
            stats = await tracker.get_statistics(session)
            equity_curve = await tracker.simulate_equity_curve(session)
        return stats, equity_curve

    @staticmethod
    async def get_status_data(
        execution_service: Any = None,
        settings: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        from collections.abc import Mapping

        from monika.core.config._profile_mode_preserve import (
            extract_dual_track_budgets,
            format_dual_track_budget_line,
        )

        now = datetime.now(timezone.utc)
        today = now.replace(hour=0, minute=0, second=0, microsecond=0)
        cfg: Mapping[str, Any] = {}
        if isinstance(settings, Mapping):
            cfg = settings
        elif isinstance(getattr(execution_service, "settings", None), Mapping):
            cfg = execution_service.settings
        else:
            try:
                from monika.core.config.settings import load_settings

                loaded = load_settings()
                if isinstance(loaded, Mapping):
                    cfg = loaded
            except Exception as exc:
                logger.debug("Telegram status settings lookup skipped: %s", exc)
        budgets = extract_dual_track_budgets(cfg)

        async with _op_store().open_tx() as session:
            snap = await _tg_store().get_status_db_snapshot(tx=session, today=today)
            pos_count = snap.get("pos_count", 0)
            risk: Any = snap.get("risk")
            last_analysis: Any = snap.get("last_analysis")

            balance_str = equity_str = margin_level_str = None
            if execution_service and hasattr(execution_service, "mt5"):
                try:
                    acc = await execution_service.mt5.get_account_info()
                    if acc:
                        balance_str = f"${acc.get('balance', 0.0):,.2f}"
                        equity_str = f"${acc.get('equity', 0.0):,.2f}"
                        ml = acc.get("margin_level", 0.0)
                        margin_level_str = f"{ml:.1f}%" if ml else "N/A"
                except Exception as exc:
                    logger.debug("Telegram status MT5 account probe skipped: %s", exc)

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
                "strategy_profile": budgets["strategy_profile"],
                "decision_mode": budgets["decision_mode"],
                "dual_track_summary": format_dual_track_budget_line(cfg),
            }

    @staticmethod
    async def get_open_positions() -> List[Any]:
        return list(await _tg_store().list_open_positions())

    @staticmethod
    async def get_latest_brief() -> Any:
        return await _tg_store().get_latest_brief()

    @staticmethod
    async def get_latest_analysis(symbol: str) -> Any:
        return await _tg_store().get_latest_analysis(symbol)

    @staticmethod
    async def get_recent_activity(limit: int = 10) -> List[Any]:
        return list(await _tg_store().list_recent_activity(limit=limit))

    @staticmethod
    async def get_risk_slip_data(settings: Dict[str, Any]) -> Dict[str, Any]:
        from monika.application.analytics.paper_tracker import PaperTracker

        today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        async with _op_store().open_tx() as session:
            risk: Any = await _tg_store().get_today_risk_state(tx=session, today=today)
            suspended = await PaperTracker(settings).get_suspended_symbols(session)

        from monika.core.config.trading_mode import resolve_trading_mode

        streak_policy = resolve_trading_mode(settings).streak_loss_policy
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
        from monika.core.telemetry.token_budgeter import TokenBudgetManager

        op_store = _op_store()
        gate = getattr(execution_service, "risk_gate", None) or resolve_shared_risk_gate(settings)
        async with op_store.open_tx() as session:
            scorecard = await gate.get_current_scorecard(session)

        edge_summary = None
        try:
            async with op_store.open_tx() as session:
                stats = await PaperTracker(settings).get_statistics(session)
                edge_summary = {
                    "expectancy": f"{stats.get('expectancy_per_trade_R', 0):+.2f}R",
                    "win_rate": f"{stats.get('win_rate_pct', 0):.1f}%",
                }
        except Exception as exc:
            logger.debug("Telegram edge stats summary lookup skipped: %s", exc)

        token_budget = None
        try:
            summary = TokenBudgetManager.get_instance().get_budget_summary()
            used_pct = summary.get("total_pct_used", 0)
            token_budget = {
                "tier": "NORMAL" if used_pct < 70 else ("COMPRESSED" if used_pct < 90 else "DEGRADED"),
                "capacity_pct": max(0, 100 - used_pct),
            }
        except Exception as exc:
            logger.debug("Telegram context status summary lookup skipped: %s", exc)

        return {"scorecard": scorecard, "edge_summary": edge_summary, "token_budget": token_budget}

    @staticmethod
    async def get_latest_analysis_time() -> Optional[datetime]:
        return await _tg_store().get_latest_analysis_time()

    @staticmethod
    async def get_trailing_positions() -> List[Dict[str, Any]]:
        return [dict(item) for item in await _tg_store().list_open_trailing_positions()]

    @staticmethod
    async def get_fedwatch_data() -> Dict[str, Any]:
        return dict(await _tg_store().get_fedwatch_data())

    @staticmethod
    async def get_yields_data() -> Dict[str, Any]:
        return dict(await _tg_store().get_yields_data())

    @staticmethod
    async def get_fear_greed_data() -> Dict[str, Any]:
        return dict(await _tg_store().get_fear_greed_data())

    @staticmethod
    async def get_cot_data(market_code: Optional[str] = None) -> List[Dict[str, Any]]:
        return [dict(item) for item in await _tg_store().list_cot_data(market_code=market_code)]

    @staticmethod
    async def get_vix_recent(limit: int = 5) -> List[Any]:
        return list(await _tg_store().list_vix_recent(limit=limit))

    @staticmethod
    async def get_credit_report() -> Dict[str, Any]:
        return dict(await _tg_store().get_credit_report())

    @staticmethod
    async def get_weekly_report_data() -> Dict[str, Any]:
        from monika.application.analytics.analysis_tracker import (
            compute_model_source_performance,
            get_direction_accuracy_report,
        )
        from monika.application.analytics.paper_tracker import PaperTracker

        now = datetime.now(timezone.utc)
        week_ago = now - timedelta(days=7)
        bundle = await _tg_store().get_weekly_report_db_bundle(week_ago=week_ago)

        op_store = _op_store()
        stats: Dict[str, Any] = {}
        suspended: List[str] = []
        dir_acc: Dict[str, Any] = {}
        try:
            tracker = PaperTracker()
            async with op_store.open_tx() as tracker_session:
                stats = await tracker.get_statistics(tracker_session)
                suspended = await tracker.get_suspended_symbols(tracker_session)
                dir_acc = await get_direction_accuracy_report(tracker_session, 7)
        except Exception as e:
            logger.debug("Failed to fetch tracker stats for report: %s", e)

        source_perf: Dict[str, Any] = {}
        try:
            async with op_store.open_tx() as src_session:
                source_perf = await compute_model_source_performance(src_session, days_back=7)
        except Exception as e:
            logger.debug("Decision-source performance section failed: %s", e)

        return {
            "now": now,
            "week_ago": week_ago,
            "closed": bundle.get("closed") or [],
            "paper_closed": bundle.get("paper_closed") or [],
            "tok_result": bundle.get("tok_result") or [],
            "cycles": bundle.get("cycles") or 0,
            "avg_cost_q": bundle.get("avg_cost_q"),
            "stats": stats,
            "suspended": suspended,
            "dir_acc": dir_acc,
            "source_perf": source_perf,
        }
