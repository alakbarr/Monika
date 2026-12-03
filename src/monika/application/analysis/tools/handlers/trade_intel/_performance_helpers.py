"""Formatting and deal-aggregation helpers shared by trade_intel performance handlers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional, Protocol, Sequence, runtime_checkable


@runtime_checkable
class HasDealHistoryClient(Protocol):
    async def get_deal_history(
        self,
        *,
        symbol: Optional[str] = None,
        date_from: Optional[datetime] = None,
        date_to: Optional[datetime] = None,
        as_dicts: bool = False,
    ) -> Sequence[Any]: ...


@runtime_checkable
class HasRawMt5Deals(Protocol):
    def history_deals_get(self, date_from: datetime, date_to: datetime, /) -> Sequence[Any]: ...


def format_paper_history_row(row: Any, paper_pos_by_aid: dict[int, Any]) -> dict[str, Any]:
    """Serialize a PaperTradeRecord row enriched with linked paper Position dollar PnL."""
    vol = getattr(row, "lot_size", getattr(row, "requested_lot", getattr(row, "volume", 0.01)))
    pnl_u = getattr(row, "pnl_usd", None)
    if pnl_u is None and getattr(row, "analysis_id", None) is not None:
        linked_pp = paper_pos_by_aid.get(int(row.analysis_id))
        if linked_pp is not None:
            pnl_u = getattr(linked_pp, "pnl", None)
    return {
        "id": row.id,
        "ticket": getattr(row, "mt5_ticket", f"PAPER-{row.id}"),
        "mt5_ticket": getattr(row, "mt5_ticket", None),
        "type": "paper",
        "mode": "paper",
        "symbol": row.symbol,
        "direction": row.direction,
        "entry_price": row.entry_price,
        "exit_price": getattr(row, "exit_price", None),
        "stop_loss": row.stop_loss,
        "take_profit": row.take_profit,
        "volume": vol,
        "lot_size": vol,
        "status": row.status,
        "exit_reason": getattr(row, "exit_reason", None),
        "accounting_status": getattr(row, "accounting_status", None),
        "pnl": pnl_u,
        "pnl_usd": pnl_u,
        "pnl_pct": row.pnl_pct,
        "holding_hours": getattr(row, "holding_hours", None),
        "opened_at": row.opened_at.isoformat() if row.opened_at else None,
        "closed_at": row.closed_at.isoformat() if row.closed_at else None,
    }


def format_live_history_row(pos: Any, outcomes_by_pid: dict[int, Any]) -> dict[str, Any]:
    """Serialize a live Position row enriched with linked TradeOutcome exit metrics."""
    vol = getattr(pos, "volume", 0.01)
    out_row = outcomes_by_pid.get(int(pos.id)) if getattr(pos, "id", None) is not None else None
    pnl_u = getattr(pos, "pnl", None)
    if pnl_u is None and out_row is not None:
        pnl_u = getattr(out_row, "pnl_usd", None)
    if pnl_u is None:
        pnl_u = getattr(pos, "unrealized_pnl", None)
    exit_px = getattr(pos, "exit_price", None)
    if exit_px is None and out_row is not None:
        exit_px = getattr(out_row, "exit_price", None)
    exit_rsn = getattr(pos, "close_reason", None) or getattr(pos, "exit_reason", None)
    if (not exit_rsn or exit_rsn == "closed") and out_row is not None:
        exit_rsn = getattr(out_row, "exit_reason", None) or exit_rsn
    hold_hrs = getattr(pos, "holding_hours", None)
    if hold_hrs is None and out_row is not None:
        hold_hrs = getattr(out_row, "holding_hours", None)
    elif hold_hrs is None and getattr(pos, "opened_at", None) and getattr(pos, "closed_at", None):
        o_ts = pos.opened_at if pos.opened_at.tzinfo is not None else pos.opened_at.replace(tzinfo=timezone.utc)
        c_ts = pos.closed_at if pos.closed_at.tzinfo is not None else pos.closed_at.replace(tzinfo=timezone.utc)
        hold_hrs = round(max(0.0, (c_ts - o_ts).total_seconds() / 3600.0), 2)
    return {
        "id": pos.id,
        "ticket": getattr(pos, "mt5_ticket", pos.id),
        "mt5_ticket": getattr(pos, "mt5_ticket", pos.id),
        "type": "live",
        "mode": "live",
        "symbol": pos.symbol,
        "direction": pos.direction,
        "entry_price": pos.entry_price,
        "exit_price": exit_px,
        "stop_loss": getattr(pos, "sl", getattr(pos, "stop_loss", None)),
        "take_profit": getattr(pos, "tp", getattr(pos, "take_profit", None)),
        "volume": vol,
        "lot_size": vol,
        "status": pos.status,
        "exit_reason": exit_rsn,
        "accounting_status": getattr(pos, "accounting_status", None)
        or ("unreconciled" if pos.status == "closed" and pnl_u is None else "ok"),
        "holding_hours": hold_hrs,
        "pnl": pnl_u,
        "pnl_usd": pnl_u,
        "pnl_pct": getattr(pos, "pnl_pct", None),
        "opened_at": pos.opened_at.isoformat() if pos.opened_at else None,
        "closed_at": pos.closed_at.isoformat() if pos.closed_at else None,
    }


def aggregate_broker_expenses_deals(
    deals: Sequence[Any],
    symbol_filter: str,
) -> tuple[float, float, float, float, int, dict[str, dict[str, Any]]]:
    """Aggregate deal commission, swap, fee, and profit per symbol."""
    total_commission = 0.0
    total_swap = 0.0
    total_fee = 0.0
    total_profit = 0.0
    deal_count = 0
    by_symbol: dict[str, dict[str, Any]] = {}
    for d in deals:
        sym = (d.get("symbol", "") if isinstance(d, dict) else getattr(d, "symbol", "")) or "UNKNOWN"
        if symbol_filter and symbol_filter not in str(sym).upper():
            continue
        raw_comm = d.get("commission", 0.0) if isinstance(d, dict) else getattr(d, "commission", 0.0)
        raw_swp = d.get("swap", 0.0) if isinstance(d, dict) else getattr(d, "swap", 0.0)
        raw_fee = d.get("fee", 0.0) if isinstance(d, dict) else getattr(d, "fee", 0.0)
        raw_prof = d.get("profit", 0.0) if isinstance(d, dict) else getattr(d, "profit", 0.0)
        comm = float(raw_comm or 0.0)
        swp = float(raw_swp or 0.0)
        fee = float(raw_fee or 0.0)
        prof = float(raw_prof or 0.0)

        total_commission += comm
        total_swap += swp
        total_fee += fee
        total_profit += prof
        deal_count += 1

        if sym not in by_symbol:
            by_symbol[sym] = {"commission": 0.0, "swap": 0.0, "fee": 0.0, "deals": 0}
        by_symbol[sym]["commission"] = round(by_symbol[sym]["commission"] + comm, 2)
        by_symbol[sym]["swap"] = round(by_symbol[sym]["swap"] + swp, 2)
        by_symbol[sym]["fee"] = round(by_symbol[sym]["fee"] + fee, 2)
        by_symbol[sym]["deals"] += 1
    return total_commission, total_swap, total_fee, total_profit, deal_count, by_symbol


def format_trade_details_dict(
    *,
    record: Any,
    is_live: bool,
    direction: Any,
    entry_price: Any,
    stop_loss: Any,
    take_profit: Any,
    exit_price: Any,
    exit_reason: Any,
    holding_hours: Any,
    pnl_usd: Any,
    reflection_data: Any,
    debate_data: Any,
) -> dict[str, Any]:
    """Build normalized JSON response payload for `get_trade_details`."""
    opened_at = getattr(record, "opened_at", None)
    closed_at = getattr(record, "closed_at", None)
    return {
        "id": getattr(record, "ticket", None) or record.id,
        "mode": "live" if is_live else "paper",
        "symbol": record.symbol,
        "direction": direction,
        "entry_price": entry_price,
        "stop_loss": stop_loss,
        "take_profit": take_profit,
        "exit_price": exit_price,
        "exit_reason": exit_reason,
        "accounting_status": getattr(record, "accounting_status", None),
        "holding_hours": holding_hours,
        "status": getattr(record, "status", None),
        "pnl_usd": pnl_usd,
        "pnl_pct": getattr(record, "pnl_pct", None),
        "opened_at": opened_at.isoformat() if opened_at is not None and hasattr(opened_at, "isoformat") else None,
        "closed_at": closed_at.isoformat() if closed_at is not None and hasattr(closed_at, "isoformat") else None,
        "reflection": reflection_data,
        "debate_analysis": debate_data,
    }


def format_pnl_period_entry(
    *,
    real_pnl: Any,
    real_total: Any,
    real_wins: Any,
    real_unrec: Any,
    paper_pnl: Any,
    paper_total: Any,
    paper_wins: Any,
    paper_unrec: Any,
) -> dict[str, dict[str, Any]]:
    """Build verified/unreconciled summary stats for one reporting period."""
    real_verified = max(0, int(real_total or 0) - int(real_unrec or 0))
    paper_verified = max(0, int(paper_total or 0) - int(paper_unrec or 0))
    return {
        "real": {
            "total_pnl_usd": round(float(real_pnl or 0.0), 2),
            "total_trades": int(real_total or 0),
            "verified_trades": real_verified,
            "unreconciled_trades": int(real_unrec or 0),
            "win_trades": int(real_wins or 0),
            "win_rate_pct": round((float(real_wins or 0) / float(real_verified) * 100), 1) if real_verified else 0.0,
        },
        "paper": {
            "total_pnl_usd": round(float(paper_pnl or 0.0), 2),
            "total_trades": int(paper_total or 0),
            "verified_trades": paper_verified,
            "unreconciled_trades": int(paper_unrec or 0),
            "win_trades": int(paper_wins or 0),
            "win_rate_pct": round((float(paper_wins or 0) / float(paper_verified) * 100), 1) if paper_verified else 0.0,
        },
    }


def build_broker_unavailable_expenses_payload(days: int, symbol_filter: str) -> dict[str, Any]:
    """Build deterministic fail-closed expenses summary when broker terminal is offline."""
    return {
        "status": "broker_unavailable",
        "period_days": days,
        "symbol_filter": symbol_filter or "ALL",
        "deals_analyzed": 0,
        "total_commission_usd": 0.0,
        "total_swap_usd": 0.0,
        "total_fee_usd": 0.0,
        "total_expenses_usd": 0.0,
        "total_realized_profit_usd": 0.0,
        "net_profit_after_expenses_usd": 0.0,
        "by_symbol": {},
        "note": "MT5 broker client is unavailable or offline.",
    }


def build_paper_isolated_expenses_payload(days: int, symbol_filter: str) -> dict[str, Any]:
    """Build deterministic paper-mode expenses payload isolating live broker commissions."""
    return {
        "status": "success",
        "mode": "paper_trading",
        "period_days": days,
        "symbol_filter": symbol_filter or "ALL",
        "deals_analyzed": 0,
        "total_commission": 0.0,
        "total_swap": 0.0,
        "total_fee": 0.0,
        "gross_profit": 0.0,
        "total_expenses": 0.0,
        "by_symbol": {},
        "note": "Paper trading mode active; live MT5 broker commissions and swaps are isolated.",
    }


def build_expenses_success_payload(
    *,
    days: int,
    total_commission: float,
    total_swap: float,
    total_fee: float,
    total_profit: float,
    deal_count: int,
    by_symbol: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Build aggregated broker expenses summary response payload."""
    total_expenses = abs(total_commission) + abs(total_swap) + abs(total_fee)
    return {
        "status": "success",
        "period_days": days,
        "deals_analyzed": deal_count,
        "total_commission_usd": round(total_commission, 2),
        "total_swap_usd": round(total_swap, 2),
        "total_fee_usd": round(total_fee, 2),
        "total_expenses_usd": round(total_expenses, 2),
        "total_realized_profit_usd": round(total_profit, 2),
        "net_profit_after_expenses_usd": round(total_profit + total_commission + total_swap + total_fee, 2),
        "by_symbol": by_symbol,
        "note": f"Aggregated {deal_count} deals from MT5 history over the last {days} days.",
    }
