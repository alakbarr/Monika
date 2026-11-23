# ==============================================================================
# File: application/analytics/edge_tracker.py
# ==============================================================================

"""
Edge Tracker — Statistical significance testing untuk memantau apakah sistem
memiliki positive edge atau sedang berjalan secara random/negative.
"""

from __future__ import annotations

import logging
import math
from datetime import UTC, datetime
from typing import Any, Optional

from monika.core.analytics.trade_metrics import binomial_confidence_interval, is_trade_win
from monika.core.container import get_container
from monika.core.primitives.constants import MARKET_OUTCOME_EXIT_REASONS
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort
from monika.domain.ports.notification_port import NotificationPort

logger = logging.getLogger("TradingAgent.EdgeTracker")

__all__ = ["binomial_confidence_interval", "is_trade_win", "compute_edge_status"]


def _resolve_store(store: Optional[AnalyticsQueryStorePort] = None) -> AnalyticsQueryStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("analytics_query_store", AnalyticsQueryStorePort, store)


async def compute_edge_status(
    session: object,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
    notification_port: Optional[NotificationPort] = None,
) -> dict[str, Any]:
    """Compute statistical edge status ('positive_edge', 'uncertain', 'no_edge', 'insufficient_data')."""
    repo = _resolve_store(store)
    records = await repo.list_closed_trades(exit_reasons=MARKET_OUTCOME_EXIT_REASONS, tx=session)

    min_trades_for_sig = 30
    if len(records) < min_trades_for_sig:
        return {
            "status": "insufficient_data",
            "trades": len(records),
            "min_required": min_trades_for_sig,
            "message": f"Need {min_trades_for_sig - len(records)} more trades for statistical significance",
        }

    wins = sum(1 for r in records if is_trade_win(r))
    total = len(records)
    win_rate = wins / total
    ci_lower, ci_upper = binomial_confidence_interval(wins, total)

    fallback_breakeven = 0.43
    try:
        rr_values: list[float] = []
        for r in records:
            if (
                r.entry_price
                and r.stop_loss
                and r.take_profit
                and r.entry_price > 0
                and r.stop_loss > 0
                and r.take_profit > 0
            ):
                sl_dist = abs(r.entry_price - r.stop_loss)
                tp_dist = abs(r.entry_price - r.take_profit)
                if sl_dist > 0 and tp_dist > 0:
                    rr_values.append(tp_dist / sl_dist)
        if len(rr_values) >= 10:
            avg_rr = max(0.5, min(5.0, sum(rr_values) / len(rr_values)))
            breakeven_wr = 1.0 / (1.0 + avg_rr)
        else:
            breakeven_wr = fallback_breakeven
    except Exception as rr_err:
        breakeven_wr = fallback_breakeven
        logger.debug(f"[EdgeTracker] R:R calculation failed, using fallback: {rr_err}")

    expected_wins_null = total * breakeven_wr
    z_score = (wins - expected_wins_null) / math.sqrt(total * breakeven_wr * (1 - breakeven_wr))

    recent_20 = records[:20]
    recent_wins = sum(1 for r in recent_20 if is_trade_win(r))
    recent_wr = recent_wins / len(recent_20) if recent_20 else 0.0

    if z_score > 1.645 and win_rate > breakeven_wr:
        status = "positive_edge"
        action = "System has statistical edge. Continue current approach."
    elif z_score < 0 or win_rate < breakeven_wr - 0.05:
        status = "no_edge"
        action = (
            "System shows NO statistical edge. "
            "Review: (1) confluence threshold too low? "
            "(2) SL placement systematically wrong? "
            "(3) Entry timing off (chasing)? "
            "Consider pausing live trading until reviewed."
        )
    else:
        status = "uncertain"
        action = "Edge uncertain. Maintain conservative position sizing."

    result: dict[str, Any] = {
        "status": status,
        "total_trades": total,
        "win_rate": round(win_rate * 100, 1),
        "ci_lower": round(ci_lower * 100, 1),
        "ci_upper": round(ci_upper * 100, 1),
        "z_score": round(z_score, 2),
        "recent_20_win_rate": round(recent_wr * 100, 1),
        "breakeven_win_rate_pct": round(breakeven_wr * 100, 1),
        "action": action,
        "computed_at": datetime.now(UTC).isoformat(),
    }

    auto_pause_z_threshold = -1.0
    if status == "no_edge" and z_score < auto_pause_z_threshold:
        try:
            existing_pause = await repo.get_config_value("trading_paused", tx=session)
            pause_reason = (
                f"Auto-paused by EdgeTracker: z={z_score:.2f}, "
                f"WR={win_rate * 100:.1f}% < {breakeven_wr * 100:.1f}% breakeven "
                f"over {total} trades. Resume after strategy review."
            )
            is_already_paused = bool(existing_pause and existing_pause.split(":", 1)[0].strip().lower() == "true")
            if is_already_paused:
                logger.info("[EdgeTracker] Trading already paused. No_edge condition persists.")
            else:
                pause_val = f"true:{pause_reason[:200]}"
                await repo.upsert_config_value(
                    "trading_paused",
                    pause_val,
                    description=pause_reason,
                    commit=True,
                    tx=session,
                )
                logger.critical(
                    f"[EdgeTracker] AUTO-PAUSE ACTIVATED: z={z_score:.2f}, "
                    f"WR={win_rate * 100:.1f}%. System has no statistical edge."
                )
                try:
                    from monika.application.bootstrap import resolve_port

                    notif = resolve_port("notification_port", NotificationPort, notification_port)
                    if notif is not None:
                        await notif.send_critical(
                            f"[DARURAT] <b>EDGE TRACKER — AUTO PAUSE AKTIF</b>\n\n"
                            f"Win Rate: <b>{win_rate * 100:.1f}%</b> "
                            f"(breakeven: {breakeven_wr * 100:.1f}%)\n"
                            f"Z-Score: <b>{z_score:.2f}</b> (threshold: {auto_pause_z_threshold})\n"
                            f"Jumlah Trade: {total}\n\n"
                            f"[PERINGATAN] Trading dihentikan otomatis. "
                            f"Review strategi lalu gunakan /resume untuk melanjutkan."
                        )
                except Exception as notify_err:
                    logger.error(f"EdgeTracker: Failed to send Telegram alert: {notify_err}")

                result["auto_paused"] = True
                result["action"] = pause_reason
        except Exception as pause_err:
            logger.error(f"EdgeTracker: Failed to auto-pause trading: {pause_err}")

    return result
