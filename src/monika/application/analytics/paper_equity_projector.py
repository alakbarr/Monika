# ==============================================================================
# File: application/analytics/paper_equity_projector.py
# ==============================================================================

"""
Paper Equity Projector — Statistical aggregation, winrate alerting, notes triggers, and equity curve simulation.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, UTC
from typing import Any, Optional, Protocol

import monika.core.primitives.clock as clock
from monika.core.analytics.paper_analytics import (
    aggregate_trade_statistics,
    calculate_equity_curve,
)
from monika.core.container import get_container
from monika.domain.ports.analytics_store_port import (
    AnalyticsQueryStorePort,
    PaperTrackerStorePort,
)
from monika.domain.ports.notification_port import NotificationPort

logger = logging.getLogger("TradingAgent.PaperTracker")


class PaperEquityHost(Protocol):
    """Coordinator interface used by PaperEquityProjector when hosted inside PaperTracker."""

    settings: dict[str, Any]

    def _get_store(self) -> PaperTrackerStorePort: ...

    def _get_analytics_store(self) -> AnalyticsQueryStorePort: ...

    def _get_notifier(self) -> NotificationPort: ...

    async def get_statistics(
        self,
        session: object,
        days_back: int | None = None,
        symbol: str | None = None,
        strategy_ids: list[str] | set[str] | tuple[str, ...] | None = None,
    ) -> dict: ...


class PaperEquityProjector:
    """Computes paper trading statistics, equity curve projections, winrate alerts, and review triggers."""

    def __init__(
        self,
        host: PaperEquityHost | None = None,
        *,
        settings: dict[str, Any] | None = None,
        store: Optional[PaperTrackerStorePort] = None,
        analytics_store: Optional[AnalyticsQueryStorePort] = None,
        notification_port: Optional[NotificationPort] = None,
    ) -> None:
        self._host = host
        self._settings_override = settings or {}
        self._store = store
        self._analytics_store = analytics_store
        self._notification_port = notification_port

    def _get_store(self) -> PaperTrackerStorePort:
        if self._host is not None:
            return self._host._get_store()
        if self._store is not None:
            return self._store
        container = get_container()
        if not container.has("paper_tracker_store"):
            from monika.application.bootstrap import ensure_infra_ports_registered

            ensure_infra_ports_registered()
        resolved = container.get("paper_tracker_store")
        if not isinstance(resolved, PaperTrackerStorePort):
            raise RuntimeError("PaperTrackerStorePort is not registered in ServiceContainer")
        return resolved

    def _get_analytics_store(self) -> AnalyticsQueryStorePort:
        if self._host is not None:
            return self._host._get_analytics_store()
        if self._analytics_store is not None:
            return self._analytics_store
        container = get_container()
        if not container.has("analytics_query_store"):
            from monika.application.bootstrap import ensure_infra_ports_registered

            ensure_infra_ports_registered()
        resolved = container.get("analytics_query_store")
        if not isinstance(resolved, AnalyticsQueryStorePort):
            raise RuntimeError("AnalyticsQueryStorePort is not registered in ServiceContainer")
        return resolved

    def _get_notifier(self) -> NotificationPort:
        if self._host is not None:
            return self._host._get_notifier()
        if self._notification_port is not None:
            return self._notification_port
        container = get_container()
        if not container.has("notification_port"):
            from monika.application.bootstrap import ensure_infra_ports_registered

            ensure_infra_ports_registered()
        resolved = container.get("notification_port")
        if not isinstance(resolved, NotificationPort):
            raise RuntimeError("NotificationPort is not registered in ServiceContainer")
        return resolved

    async def get_statistics(
        self,
        session: object,
        days_back: int | None = None,
        symbol: str | None = None,
        strategy_ids: list[str] | set[str] | tuple[str, ...] | None = None,
    ) -> dict:
        """Hitung win rate dan statistik performa komprehensif."""
        now = clock.now()
        sid_list = [str(s) for s in strategy_ids if s] if strategy_ids else None
        results = await self._get_store().list_statistics_pairs(
            now=now,
            days_back=days_back,
            symbol=symbol,
            strategy_ids=sid_list,
            tx=session,
        )
        return aggregate_trade_statistics(results)

    async def _stats(self, session: object) -> dict:
        if self._host is not None:
            return await self._host.get_statistics(session)
        return await self.get_statistics(session)

    async def check_and_alert_winrate(self, session: object, settings: dict, min_trades: int = 10) -> None:
        """Kirim alert jika win rate jatuh di bawah batas minimum (breakeven + buffer)."""
        stats = await self._stats(session)
        total = stats.get("total_trades", 0)
        if total < min_trades:
            return

        win_rate = stats.get("win_rate_pct", 0)
        risk_cfg = settings.get("trading", {}).get("risk", {})
        min_rr = risk_cfg.get("min_rr_ratio", 1.5)
        breakeven_wr = 100 / (1 + min_rr)
        alert_threshold = breakeven_wr + 5

        if win_rate < alert_threshold:
            by_symbol = stats.get("by_symbol", {})
            worst_symbol = ""
            worst_pnl = 0
            for sym, s_stats in by_symbol.items():
                sym_pnl = s_stats.get("total_pnl_pct", s_stats.get("pnl_pct", 0))
                if sym_pnl < worst_pnl:
                    worst_pnl = sym_pnl
                    worst_symbol = sym

            msg = (
                f"[DARURAT] <b>Win Rate Alert</b>\n"
                f"Paper trading win rate: {win_rate:.1f}% ({total} trades)\n"
                f"Below minimum threshold: {alert_threshold:.1f}% (Breakeven: {breakeven_wr:.1f}%)\n\n"
                f"System may NOT have statistical edge.\n"
            )
            if worst_symbol:
                msg += f"[PERINGATAN] Worst performing asset: {worst_symbol} ({worst_pnl:.2f}% PnL)\n"

            msg += (
                f"\nAction needed:\n"
                f"• Wait for next Performance Notes generation\n"
                f"• Increase confluence threshold\n"
                f"• Disable {worst_symbol} if bleeding continues"
            )

            logger.warning(f"Win rate alert: {win_rate:.1f}% < {alert_threshold:.1f}%")
            try:
                await self._get_notifier().send_critical(msg)
            except Exception as exc:
                logger.debug("Paper win-rate alert notification failed: %s", exc)

    async def should_regenerate_performance_notes(self, session: object) -> tuple[bool, str]:
        """Return (should_regenerate, reason) based on win rate, autopsy patterns, new trades, or streak."""
        stats = await self._stats(session)
        total = stats.get("total_trades", 0)
        win_rate = stats.get("win_rate_pct", 50)

        MIN_TRADES_FOR_INITIAL = 15
        if total < MIN_TRADES_FOR_INITIAL:
            return False, f"insufficient_data ({total}/{MIN_TRADES_FOR_INITIAL} trades)"

        high_sev_count = await self._get_store().count_high_severity_autopsies(tx=session)
        if high_sev_count >= 3:
            return (True, f"high_severity_autopsy_patterns_detected ({high_sev_count} patterns)")

        last_gen_key = "performance_notes_last_gen"
        last_gen_val = await self._get_analytics_store().get_config_value(last_gen_key, tx=session)
        if not last_gen_val:
            return True, "first_generation"

        try:
            last_gen_data = json.loads(last_gen_val)
        except Exception:
            return True, "corrupted_state"

        last_gen_total = last_gen_data.get("total_trades", 0)
        last_gen_time_str = last_gen_data.get("timestamp", "2020-01-01")
        try:
            last_gen_time = datetime.fromisoformat(last_gen_time_str)
            if last_gen_time.tzinfo is None:
                last_gen_time = last_gen_time.replace(tzinfo=UTC)
        except ValueError:
            last_gen_time = clock.now() - timedelta(days=8)

        hours_since = (clock.now() - last_gen_time).total_seconds() / 3600

        MIN_TRADES_FOR_CRITICAL = 20
        MIN_TRADES_FOR_POOR = 15
        if win_rate < 35 and hours_since >= 6 and total >= MIN_TRADES_FOR_CRITICAL:
            return True, f"critical_win_rate_{win_rate:.0f}pct_over_{total}_trades"
        if win_rate < 40 and hours_since >= 12 and total >= MIN_TRADES_FOR_POOR:
            return True, f"poor_win_rate_{win_rate:.0f}pct_over_{total}_trades"
        if total - last_gen_total >= 5:
            return True, "5_new_trades_since_last_gen"

        recent_reasons = await self._get_store().list_recent_sl_tp_exit_reasons(limit=4, tx=session)
        if len(recent_reasons) >= 4 and all(reason == "sl_hit" for reason in recent_reasons):
            return True, "4_consecutive_losses_detected"
        if hours_since >= 24 * 7:
            return True, "weekly_scheduled"
        return False, "no_trigger"

    async def simulate_equity_curve(
        self,
        session: object,
        starting_equity: float = 10000.0,
        as_of: datetime | None = None,
    ) -> dict:
        """Simulasikan kurva ekuitas (equity curve) untuk hitung max drawdown & growth."""
        records = await self._get_store().list_ok_closed_trades(as_of=as_of, tx=session)
        return calculate_equity_curve(records, starting_equity)


__all__ = ["PaperEquityHost", "PaperEquityProjector"]
