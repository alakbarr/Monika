"""
CDS-Outcome Correlation Tracker
Validates whether our CDS metric is actually predictive of hallucination/poor outcomes.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Optional

import monika.core.primitives.clock as clock
from monika.core.container import get_container
from monika.core.primitives.constants import MARKET_OUTCOME_EXIT_REASONS
from monika.domain.ports.analytics_store_port import AnalyticsQueryStorePort

logger = logging.getLogger("TradingAgent.CDSOutcomeTracker")


def _resolve_store(store: Optional[AnalyticsQueryStorePort] = None) -> AnalyticsQueryStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("analytics_query_store", AnalyticsQueryStorePort, store)


def is_cds_trade_win(trade: object) -> bool:
    """Canonical win definition shared between CDS tracker and calibrator."""
    raw_pnl = getattr(trade, "pnl_pct", None)
    if raw_pnl is not None:
        return float(raw_pnl) > 0.0
    return str(getattr(trade, "exit_reason", "") or "").lower() in ("tp_hit", "take_profit")


async def compute_cds_outcome_correlation(
    session: object,
    days_back: int = 60,
    as_of: Optional[datetime] = None,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> dict[str, Any]:
    """Analyze whether high CDS at analysis time correlates with poor trade outcomes."""
    repo = _resolve_store(store)
    eff_now = clock.ensure_utc(as_of) or clock.now()
    since = eff_now - timedelta(days=days_back)

    records = await repo.list_closed_trades_with_analysis(
        closed_since=since,
        closed_until=eff_now,
        exit_reasons=MARKET_OUTCOME_EXIT_REASONS,
        require_cds=True,
        inner_join=True,
        tx=session,
    )

    if len(records) < 10:
        return {"status": "insufficient_data", "count": len(records), "min_required": 10}

    high_cds: list[dict[str, Any]] = []
    low_cds: list[dict[str, Any]] = []

    for row in records:
        cds = row.ssvp_cds_score_at_analysis
        win = is_cds_trade_win(row.trade)
        pnl = row.trade.pnl_pct or 0.0
        entry = {"cds": cds, "is_win": win, "pnl": pnl, "symbol": row.analysis_symbol or row.trade.symbol}
        if cds is not None and cds >= 0.30:
            high_cds.append(entry)
        else:
            low_cds.append(entry)

    high_cds_wr = sum(1 for r in high_cds if r["is_win"]) / len(high_cds) if high_cds else None
    low_cds_wr = sum(1 for r in low_cds if r["is_win"]) / len(low_cds) if low_cds else None
    is_predictive = high_cds_wr is not None and low_cds_wr is not None and low_cds_wr > high_cds_wr + 0.05

    result: dict[str, Any] = {
        "status": "analyzed",
        "days_back": days_back,
        "total_records": len(records),
        "high_cds": {
            "count": len(high_cds),
            "win_rate": round(high_cds_wr * 100, 1) if high_cds_wr is not None else None,
            "avg_pnl": round(sum(r["pnl"] for r in high_cds) / len(high_cds), 3) if high_cds else None,
        },
        "low_cds": {
            "count": len(low_cds),
            "win_rate": round(low_cds_wr * 100, 1) if low_cds_wr is not None else None,
            "avg_pnl": round(sum(r["pnl"] for r in low_cds) / len(low_cds), 3) if low_cds else None,
        },
        "cds_is_predictive": is_predictive,
        "recommendation": (
            "CDS is PREDICTIVE — keep current thresholds"
            if is_predictive
            else "CDS not yet predictive — needs more data or threshold calibration"
        ),
        "generated_at": eff_now.isoformat(),
    }

    logger.info(
        f"[CDSOutcomeTracker] high_cds_wr={result['high_cds']['win_rate']}% "
        f"low_cds_wr={result['low_cds']['win_rate']}% "
        f"predictive={is_predictive}"
    )
    return result


async def auto_calibrate_cds_threshold(
    session: object,
    current_threshold: float = 0.30,
    min_trades: int = 30,
    as_of: Optional[datetime] = None,
    *,
    store: Optional[AnalyticsQueryStorePort] = None,
) -> tuple[float, str]:
    """Auto-calibrate CDS threshold based on empirical outcome correlation."""
    correlation = await compute_cds_outcome_correlation(session, as_of=as_of, store=store)
    if correlation.get("status") == "insufficient_data":
        return current_threshold, f"Insufficient data ({correlation.get('count', 0)}/{min_trades} trades)"
    if not correlation["cds_is_predictive"]:
        return current_threshold, "CDS not yet predictive — maintaining current threshold"

    high_wr = correlation["high_cds"]["win_rate"]
    low_wr = correlation["low_cds"]["win_rate"]
    if high_wr is not None and low_wr is not None:
        wr_gap = low_wr - high_wr
        if wr_gap < 3:
            return max(current_threshold - 0.05, 0.15), f"WR gap only {wr_gap:.1f}% — consider lowering threshold"
        if wr_gap > 20:
            return min(
                current_threshold + 0.05, 0.50
            ), f"WR gap {wr_gap:.1f}% is very large — consider raising threshold"
        return current_threshold, f"CDS predictive with WR gap {wr_gap:.1f}% — threshold optimal"
    return current_threshold, "Insufficient data for CDS threshold calibration"
