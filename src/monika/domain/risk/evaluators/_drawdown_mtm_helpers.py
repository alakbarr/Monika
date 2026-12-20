"""Shared paper & live unrealized mark-to-market PnL helpers for daily & weekly drawdown checks."""

from __future__ import annotations

import asyncio
import logging
import math
from typing import Any

from monika.domain.risk.position_math import validated_stop_distance

logger = logging.getLogger(__name__)


async def compute_paper_unrealized_mtm_pnl(
    *,
    open_papers: list[dict[str, Any]],
    eff_equity: float,
    mt5_client: Any,
    label: str,
) -> tuple[bool, float, str]:
    """Compute mark-to-market unrealized PnL (USD) across open paper positions (fail-closed)."""
    unrealized_pnl = 0.0
    for paper in open_papers:
        last_bar = paper.get("last_db_price")
        if last_bar is None and mt5_client is not None and hasattr(mt5_client, "get_current_price"):
            try:
                async with asyncio.timeout(5.0):
                    q_px = await mt5_client.get_current_price(paper["symbol"])
                if isinstance(q_px, dict):
                    px_val = float(q_px.get("bid") or q_px.get("last") or q_px.get("ask") or 0.0)
                    if px_val > 0:
                        last_bar = px_val
            except Exception as exc:
                logger.debug(
                    "Live quote lookup failed for paper mark-to-market (%s): %s",
                    paper.get("symbol"),
                    exc,
                )
        if last_bar is None:
            return (
                False,
                0.0,
                f"{label} drawdown unverifiable: no price for open paper trade {paper.get('symbol')} id={paper.get('id')}",
            )
        anchor = paper.get("initial_stop_loss")
        sl_dist = validated_stop_distance(str(paper.get("direction") or ""), paper.get("entry_price"), anchor)
        if sl_dist is None:
            return (
                False,
                0.0,
                f"{label} drawdown unverifiable: invalid entry stop for open paper trade "
                f"{paper.get('symbol')} id={paper.get('id')} (entry={paper.get('entry_price')}, anchor={anchor})",
            )
        risk_pct = paper.get("initial_risk_pct") if paper.get("initial_risk_pct") is not None else paper.get("risk_pct")
        if risk_pct is None or float(risk_pct) <= 0.0:
            return (
                False,
                0.0,
                f"{label} drawdown unverifiable: missing risk_pct for open paper trade "
                f"{paper.get('symbol')} id={paper.get('id')}",
            )
        entry_px = float(paper["entry_price"])
        diff = (
            (float(last_bar) - entry_px)
            if str(paper.get("direction")).lower() == "buy"
            else (entry_px - float(last_bar))
        )
        trade_pnl_pct = float(risk_pct) * (diff / sl_dist)
        unrealized_pnl += eff_equity * (trade_pnl_pct / 100.0)
    if not math.isfinite(unrealized_pnl):
        return False, 0.0, f"{label} drawdown unverifiable: non-finite unrealized paper PnL (fail-closed)"
    return True, unrealized_pnl, "ok"


async def compute_live_unrealized_mtm_pnl(
    *,
    mt5_client: Any,
    explicit_is_paper: bool | None,
    label: str,
    allow_zero_when_no_open_db_positions: bool = False,
    open_live_positions_count: int = 1,
) -> tuple[bool, float, str]:
    """Compute mark-to-market unrealized PnL (USD) across open live MT5 positions (fail-closed)."""
    if mt5_client is not None:
        try:
            async with asyncio.timeout(5.0):
                positions = await mt5_client.get_open_positions()
            if positions is None:
                return False, 0.0, f"{label} drawdown unverifiable: MT5 returned None for open positions (fail-closed)"
            unrealized_pnl = sum(float(p.get("profit", 0.0)) for p in positions)
            if not math.isfinite(unrealized_pnl):
                return (
                    False,
                    0.0,
                    f"{label} drawdown unverifiable: MT5 open position profit is non-finite (fail-closed)",
                )
            return True, unrealized_pnl, "ok"
        except Exception as e:
            logger.error(f"Failed to fetch MT5 positions for unrealized PnL: {e}")
            return False, 0.0, f"{label} drawdown unverifiable: MT5 open positions query failed: {e} (fail-closed)"
    if explicit_is_paper is False:
        if allow_zero_when_no_open_db_positions and open_live_positions_count == 0:
            return True, 0.0, "ok"
        return False, 0.0, f"{label} drawdown unverifiable: MT5 client unavailable for live trading (fail-closed)"
    return True, 0.0, "ok"


__all__ = [
    "compute_live_unrealized_mtm_pnl",
    "compute_paper_unrealized_mtm_pnl",
]
