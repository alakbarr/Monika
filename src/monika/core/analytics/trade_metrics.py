# ==============================================================================
# File: core/analytics/trade_metrics.py
# ==============================================================================

"""
Pure domain-agnostic trade outcome classification and closed-trade aggregation helpers.
Zero database, ORM, or IO dependencies.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
import math
from typing import Any


def is_trade_win(record: Any) -> bool:
    """
    Evaluate whether a trade record is a WIN based on positive PnL or favorable exit reason.
    Supports ORM objects, dataclasses, and plain dictionaries.
    """
    if record is None:
        return False

    if isinstance(record, dict):
        pnl = record.get("pnl_pct")
        pnl_usd = record.get("realized_pnl")
        exit_reason = record.get("exit_reason", "")
    else:
        pnl = getattr(record, "pnl_pct", None)
        pnl_usd = getattr(record, "realized_pnl", None)
        exit_reason = getattr(record, "exit_reason", "")

    if isinstance(pnl, (int, float, Decimal)):
        try:
            val = float(pnl)
            if not math.isnan(val) and val != 0:
                return val > 0
        except (ValueError, TypeError) as exc:
            import logging as _logging

            _logging.getLogger(__name__).debug("Skipping non-numeric pnl_pct %r: %s", pnl, exc)

    if isinstance(pnl_usd, (int, float, Decimal)):
        try:
            val_usd = float(pnl_usd)
            if not math.isnan(val_usd) and val_usd != 0:
                return val_usd > 0
        except (ValueError, TypeError) as exc:
            import logging as _logging

            _logging.getLogger(__name__).debug("Skipping non-numeric pnl_usd %r: %s", pnl_usd, exc)

    if isinstance(exit_reason, str):
        return exit_reason in ("tp_hit", "partial_tp")

    return False


def compute_closed_trade_metrics(records: Sequence[Any]) -> dict[str, float | int]:
    """
    Compute standardized closed-trade win rate, gross profit/loss, capped profit factor,
    average win/loss percentages, payoff ratio, and expectancy.
    """
    total = len(records)
    if total == 0:
        return {
            "total": 0,
            "wins": 0,
            "losses": 0,
            "win_rate_pct": 0.0,
            "gross_profit": 0.0,
            "gross_loss": 0.0,
            "profit_factor": 0.0,
            "avg_win_pct": 0.0,
            "avg_loss_pct": 0.0,
            "payoff_ratio": 1.0,
            "expectancy_pct": 0.0,
            "expectancy_r": 0.0,
        }

    wins = 0
    losses = 0
    win_pnls: list[float] = []
    loss_pnls: list[float] = []

    for rec in records:
        if isinstance(rec, dict):
            raw_pnl = rec.get("pnl_pct")
            exit_reason = rec.get("exit_reason", "")
        else:
            raw_pnl = getattr(rec, "pnl_pct", None)
            exit_reason = getattr(rec, "exit_reason", "")

        try:
            pnl = float(raw_pnl) if raw_pnl is not None else 0.0
            if not math.isfinite(pnl):
                pnl = 0.0
        except ValueError, TypeError:
            pnl = 0.0

        won = is_trade_win(rec)
        if won:
            wins += 1
            win_pnls.append(max(pnl, 0.0))
        elif pnl < 0 or exit_reason == "sl_hit":
            losses += 1
            loss_pnls.append(abs(min(pnl, 0.0)))

    gross_profit = sum(win_pnls)
    gross_loss = sum(loss_pnls)
    win_rate = wins / total
    loss_rate = 1.0 - win_rate
    avg_win = (gross_profit / wins) if wins > 0 else 0.0
    avg_loss = (gross_loss / losses) if losses > 0 else 0.0

    if gross_loss > 0:
        profit_factor = min(round(gross_profit / gross_loss, 2), 99.99)
    elif gross_profit > 0:
        profit_factor = 99.99
    else:
        profit_factor = 0.0

    payoff_ratio = round(avg_win / avg_loss, 2) if avg_loss > 0 else (round(avg_win, 2) if avg_win > 0 else 1.0)
    expectancy_pct = (win_rate * avg_win) - (loss_rate * avg_loss)
    avg_rr = (avg_win / avg_loss) if avg_loss > 0 else 0.0
    expectancy_r = (win_rate * avg_rr) - loss_rate

    return {
        "total": total,
        "wins": wins,
        "losses": losses,
        "win_rate_pct": round(win_rate * 100.0, 1),
        "gross_profit": round(gross_profit, 4),
        "gross_loss": round(gross_loss, 4),
        "profit_factor": profit_factor,
        "avg_win_pct": round(avg_win, 4),
        "avg_loss_pct": round(avg_loss, 4),
        "payoff_ratio": payoff_ratio,
        "expectancy_pct": round(expectancy_pct, 4),
        "expectancy_r": round(expectancy_r, 4),
    }


def binomial_confidence_interval(wins: int, total: int, confidence: float = 0.95) -> tuple[float, float]:
    """Wilson score interval for win rate confidence interval."""
    if total == 0:
        return (0.0, 1.0)

    z = 1.96 if confidence == 0.95 else 1.645
    p_hat = wins / total

    denominator = 1 + z**2 / total
    center = (p_hat + z**2 / (2 * total)) / denominator
    margin = (z * math.sqrt(p_hat * (1 - p_hat) / total + z**2 / (4 * total**2))) / denominator
    return (max(0.0, center - margin), min(1.0, center + margin))


__all__ = ["is_trade_win", "compute_closed_trade_metrics", "binomial_confidence_interval"]
