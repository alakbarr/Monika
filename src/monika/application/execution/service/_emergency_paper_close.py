"""Pure paper-position closure accounting and UTC holding-hours helpers for EmergencyManager."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from monika.domain.risk.position_math import compute_paper_position_pnl_usd, quantize_volume_down


def apply_paper_close_accounting(
    *,
    db_pos: Any,
    exit_price: Optional[float],
    requested_by: str,
    closed_at: datetime,
    volume: Optional[float],
    spec: Any,
) -> tuple[bool, Optional[float]]:
    """Compute partial vs full close state transitions on a paper Position and return `(is_partial, partial_pnl_usd)`."""
    if volume is not None and db_pos.volume and db_pos.volume > (float(volume) + 1e-4):
        rem_raw = float(Decimal(str(db_pos.volume)) - Decimal(str(volume)))
        step = spec.lot_step if spec and spec.lot_step > 0 else 0.01
        min_v = spec.min_lot if spec and spec.min_lot > 0 else step
        max_v = max(min_v, float(db_pos.volume))
        partial_pnl = compute_paper_position_pnl_usd(
            direction=db_pos.direction or "buy",
            entry_price=db_pos.entry_price,
            exit_price=exit_price,
            volume=float(volume),
            pip_size=spec.pip_size if spec else None,
            pip_value_per_lot=spec.pip_value_per_lot if spec else None,
        )
        if partial_pnl is not None:
            db_pos.pnl = (db_pos.pnl or 0.0) + partial_pnl
        db_pos.volume = (
            quantize_volume_down(rem_raw, step=step, min_vol=min_v, max_vol=max_v) if rem_raw >= min_v else 0.0
        )
        return True, partial_pnl

    db_pos.status = "closed"
    db_pos.closed_at = closed_at
    if exit_price is not None and float(exit_price) > 0:
        db_pos.exit_price = float(exit_price)
    db_pos.exit_reason = f"manual_{requested_by}"[:50]
    return False, None


def compute_paper_record_close_metrics(
    *,
    paper: Any,
    db_pos: Any,
    exit_price: Optional[float],
    requested_by: str,
    closed_at: datetime,
    holding_hours: float,
    spec: Any,
    initial_balance: float,
) -> Optional[float]:
    """Populate exit fields and risk-anchored PnL on a PaperTradeRecord and return computed USD PnL."""
    move = (exit_price - paper.entry_price) if (exit_price and paper.entry_price) else 0
    if paper.direction == "sell":
        move = -move
    init_sl = paper.initial_stop_loss or paper.stop_loss
    eff_risk_pct = paper.initial_risk_pct or paper.risk_pct or 0.75
    sl_dist = abs(paper.entry_price - init_sl) if (paper.entry_price and init_sl) else None
    paper.pnl_pct = round(move / sl_dist * eff_risk_pct, 4) if sl_dist else 0.0
    paper.status = "closed"
    paper.closed_at = closed_at
    paper.exit_price = exit_price
    paper.accounting_status = "ok" if sl_dist else "invalid_initial_stop"
    paper.exit_reason = f"manual_{requested_by}"[:100]
    paper.holding_hours = holding_hours
    return compute_paper_position_pnl_usd(
        direction=paper.direction or db_pos.direction or "buy",
        entry_price=paper.entry_price,
        exit_price=exit_price,
        volume=db_pos.volume,
        pip_size=spec.pip_size if spec else None,
        pip_value_per_lot=spec.pip_value_per_lot if spec else None,
        pnl_pct=paper.pnl_pct if sl_dist else None,
        initial_balance=initial_balance,
    )


def utc_hours_between(later: Optional[datetime], earlier: Optional[datetime]) -> float:
    """Compute non-negative elapsed hours between two optional datetimes safely."""
    if not later or not earlier:
        return 0.0
    t_later = later if later.tzinfo is not None else later.replace(tzinfo=timezone.utc)
    t_earlier = earlier if earlier.tzinfo is not None else earlier.replace(tzinfo=timezone.utc)
    return max(0.0, (t_later - t_earlier).total_seconds() / 3600.0)


async def apply_live_ticket_close_accounting(
    *,
    db_pos: Any,
    ticket: int,
    result: dict[str, Any],
    close_lots: Optional[float],
    reason: str,
    mt5_client: Any,
    spec: Any,
    summarize_deals_fn: Any,
    logger: Any,
) -> bool:
    """Update partial or full live Position fields with deal-history PnL/exit fallback; return True if partial."""
    if close_lots is not None and db_pos.volume and db_pos.volume > (float(close_lots) + 1e-4):
        rem_raw = float(Decimal(str(db_pos.volume)) - Decimal(str(close_lots)))
        step = spec.lot_step if spec and spec.lot_step > 0 else 0.01
        min_v = spec.min_lot if spec and spec.min_lot > 0 else step
        max_v = max(min_v, float(db_pos.volume))
        db_pos.volume = (
            quantize_volume_down(rem_raw, step=step, min_vol=min_v, max_vol=max_v) if rem_raw >= min_v else 0.0
        )
        db_pos.pnl = (db_pos.pnl or 0.0) + (result.get("profit") or 0.0)
        return True

    db_pos.status = "closed"
    db_pos.closed_at = datetime.now(timezone.utc)
    raw_profit = result.get("profit")
    exit_px = result.get("price")
    if raw_profit is None and mt5_client is not None and hasattr(mt5_client, "get_deal_history"):
        try:
            deals = await mt5_client.get_deal_history(ticket=ticket)
            deal_profit, deal_px, _ = summarize_deals_fn(deals)
            if deal_profit is not None:
                raw_profit = deal_profit
            if exit_px is None and deal_px is not None:
                exit_px = deal_px
        except Exception as d_err:
            logger.debug(f"Deal fallback lookup skipped for {ticket}: {d_err}")
    if raw_profit is not None:
        db_pos.pnl = (db_pos.pnl or 0.0) + float(raw_profit)
        if hasattr(db_pos, "accounting_status"):
            db_pos.accounting_status = "ok"
    elif db_pos.pnl is None and hasattr(db_pos, "accounting_status"):
        db_pos.accounting_status = "unreconciled_missing_deal"
    if exit_px is not None and float(exit_px) > 0:
        db_pos.exit_price = float(exit_px)
    db_pos.exit_reason = (reason or "manual_close")[:50]
    return False
