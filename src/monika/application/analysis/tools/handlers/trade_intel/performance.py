# ==============================================================================
# File: analysis/tools/handlers/trade_intel/performance.py
# ==============================================================================

"""
Trade history, PnL summary, and portfolio exposure tool handlers.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from typing import Any, Dict, Optional

import monika.core.primitives.clock as clock
from monika.application.analysis.tools.base_handler import ToolHandler
from monika.application.analysis.tools.handlers.trade_intel._performance_helpers import (
    HasDealHistoryClient as _HasDealHistoryClient,
    HasRawMt5Deals as _HasRawMt5Deals,
    aggregate_broker_expenses_deals,
    build_broker_unavailable_expenses_payload,
    build_expenses_success_payload,
    build_paper_isolated_expenses_payload,
    format_live_history_row,
    format_paper_history_row,
    format_pnl_period_entry,
    format_trade_details_dict,
)
from monika.application.analysis.tools.handlers.trade_intel.base import logger
from monika.application.analysis.tools.registry import register_tool
from monika.domain.ports.tool_trade_intel_runtime_port import ToolTradeIntelRuntimePort
from monika.domain.ports.tool_trade_intel_store_port import ToolTradeIntelStorePort


def _store() -> ToolTradeIntelStorePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_trade_intel_store", ToolTradeIntelStorePort)


def _runtime() -> ToolTradeIntelRuntimePort:
    from monika.application.bootstrap import resolve_port

    return resolve_port("tool_trade_intel_runtime_port", ToolTradeIntelRuntimePort)


async def handle_get_trade_history(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    effective_session = session or getattr(executor, "session", None)
    try:
        limit = max(1, min(int(args.get("limit", 10)), 200))
    except ValueError, TypeError:
        limit = 10

    status_filter = args.get("status")
    symbol = args.get("symbol")
    days_back = args.get("days_back")

    if not effective_session:
        return {"trades": [], "count": 0, "total_count": 0, "truncated": False, "status": "no_session"}

    clean_sym = symbol.strip().upper().replace("/", "") if symbol else None
    opened_since: Optional[datetime] = None
    if days_back is not None:
        try:
            opened_since = datetime.now(timezone.utc) - timedelta(days=float(days_back))
        except (ValueError, TypeError) as exc:
            logger.debug("Ignoring invalid days_back filter %r: %s", days_back, exc)

    store = _store()
    fetch_limit = limit + 1
    mode = str(args.get("mode") or "").lower()
    trades: list[dict[str, Any]] = []
    if mode != "live":
        rows: list[Any] = await store.list_paper_trade_history(
            tx=effective_session,
            status=str(status_filter) if status_filter else None,
            symbol=clean_sym,
            opened_since=opened_since,
            limit=fetch_limit,
        )
        paper_pos_by_aid: dict[int, Any] = {}
        if callable(getattr(store, "list_paper_positions_by_analysis_ids", None)) and rows:
            aids = [int(r.analysis_id) for r in rows if getattr(r, "analysis_id", None) is not None]
            if aids:
                try:
                    for pp in await store.list_paper_positions_by_analysis_ids(tx=effective_session, analysis_ids=aids):
                        aid = getattr(pp, "analysis_id", None)
                        if aid is not None:
                            paper_pos_by_aid[int(aid)] = pp
                except Exception as err:
                    logger.debug(f"Paper position lookup skipped in trade history: {err}")
        for r in rows:
            trades.append(format_paper_history_row(r, paper_pos_by_aid))

    # Query non-paper Position records for live, all, or default ("") mode
    if (mode in ("live", "all") or (not mode and callable(getattr(store, "list_position_history", None)))) and callable(
        getattr(store, "list_position_history", None)
    ):
        pos_rows: list[Any] = await store.list_position_history(
            tx=effective_session,
            status=str(status_filter) if status_filter else None,
            is_paper=False,
            symbol=clean_sym,
            opened_since=opened_since,
            limit=fetch_limit,
        )
        outcomes_by_pid: dict[int, Any] = {}
        if callable(getattr(store, "list_trade_outcomes_by_position_ids", None)) and pos_rows:
            pids = [int(p.id) for p in pos_rows if getattr(p, "id", None) is not None]
            if pids:
                try:
                    for out_row in await store.list_trade_outcomes_by_position_ids(
                        tx=effective_session, position_ids=pids
                    ):
                        pid = getattr(out_row, "position_id", None)
                        if pid is not None:
                            outcomes_by_pid[int(pid)] = out_row
                except Exception as err:
                    logger.debug(f"TradeOutcome enrichment skipped in trade history: {err}")
        for p in pos_rows:
            trades.append(format_live_history_row(p, outcomes_by_pid))

    trades.sort(key=lambda x: str(x.get("opened_at") or ""), reverse=True)
    truncated = len(trades) > limit
    total_count = len(trades)
    if truncated:
        trades = trades[:limit]

    return {"count": len(trades), "total_count": total_count, "truncated": truncated, "trades": trades}


@register_tool("get_trade_history", aliases=["trade_history"], category="POSITION", parallel_safe=True)
class GetTradeHistoryHandler(ToolHandler):
    name = "get_trade_history"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_trade_history(args, session=session, executor=executor, **kwargs)


async def handle_get_trade_details(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    effective_session = session or getattr(executor, "session", None)
    trade_id = args.get("trade_id") or args.get("id") or args.get("ticket") or args.get("analysis_id")
    store = _store()
    if not trade_id:
        recent: Any = await store.get_latest_paper_trade(tx=effective_session) if effective_session else None
        if recent:
            trade_id = recent.id
        else:
            return {"error": "Missing trade_id and no recorded trades available."}
    if not effective_session:
        return {"status": "no_session"}

    try:
        tid = int(trade_id)
    except ValueError, TypeError:
        return {"error": f"Invalid trade_id: {trade_id}"}

    record: Any = await store.get_paper_trade_by_id(tx=effective_session, trade_id=tid)

    is_live = False
    if not record:
        record = await store.get_position_by_id_or_ticket(tx=effective_session, trade_id=tid)
        if record:
            is_live = not bool(getattr(record, "is_paper", False))

    if not record:
        return {"status": "not_found", "trade_id": tid}

    reflection_data = None
    analysis_id = getattr(record, "analysis_id", None)
    symbol = getattr(record, "symbol", "")
    try:
        parsed_analysis_id = int(analysis_id) if analysis_id is not None and str(analysis_id).isdigit() else None
        ref_row: Any = await store.get_latest_decision_reflection(
            tx=effective_session,
            symbol=symbol,
            analysis_id=parsed_analysis_id,
        )
        if ref_row:
            reflection_data = {
                "specific_lesson": ref_row.specific_lesson,
                "next_trade_adjustment": ref_row.next_trade_adjustment,
                "lesson_tags": ref_row.lesson_tags,
                "alpha_lesson": ref_row.alpha_lesson,
                "reflection_text": ref_row.reflection_text,
            }
    except Exception as exc:
        logger.debug("Linked trade reflection fetch skipped: %s", exc)

    debate_data = None
    try:
        if analysis_id:
            ana_row: Any = await store.get_asset_analysis_by_id(tx=effective_session, analysis_id=analysis_id)
            if ana_row:
                debate_data = {
                    "debate_verdict": ana_row.debate_verdict,
                    "debate_reason": ana_row.debate_reason,
                    "debate_bull_thesis": ana_row.debate_bull_thesis,
                    "debate_bear_dissent": ana_row.debate_bear_dissent,
                    "confluence_score": ana_row.confluence_score,
                    "confidence": ana_row.confidence,
                    "rationale": ana_row.rationale,
                }
    except Exception as exc:
        logger.debug("Linked analysis fetch skipped: %s", exc)

    entry_price = getattr(record, "entry_price", None) or getattr(record, "open_price", None)
    stop_loss = getattr(record, "stop_loss", None) or getattr(record, "sl", None)
    take_profit = getattr(record, "take_profit", None) or getattr(record, "tp", None)
    direction = getattr(record, "direction", None) or getattr(record, "order_type", None)
    exit_price = getattr(record, "exit_price", None) or getattr(record, "close_price", None)
    exit_reason = getattr(record, "exit_reason", None)
    pnl_usd = getattr(record, "pnl_usd", None)
    if pnl_usd is None:
        pnl_usd = getattr(record, "pnl", None)
    holding_hours = getattr(record, "holding_hours", None)

    if is_live and getattr(record, "id", None) is not None and (exit_price is None or exit_reason in (None, "closed")):
        if callable(getattr(store, "list_trade_outcomes_by_position_ids", None)):
            try:
                outs = await store.list_trade_outcomes_by_position_ids(
                    tx=effective_session, position_ids=[int(record.id)]
                )
                if outs:
                    out0 = outs[0]
                    if exit_price is None:
                        exit_price = getattr(out0, "exit_price", None)
                    if not exit_reason or exit_reason == "closed":
                        exit_reason = getattr(out0, "exit_reason", None) or exit_reason
                    if pnl_usd is None:
                        pnl_usd = getattr(out0, "pnl_usd", None)
                    if holding_hours is None:
                        holding_hours = getattr(out0, "holding_hours", None)
            except Exception as err:
                logger.debug(f"TradeOutcome detail lookup skipped: {err}")
    elif not is_live and pnl_usd is None and analysis_id is not None:
        if callable(getattr(store, "list_paper_positions_by_analysis_ids", None)):
            try:
                pps = await store.list_paper_positions_by_analysis_ids(
                    tx=effective_session, analysis_ids=[int(analysis_id)]
                )
                if pps:
                    pnl_usd = getattr(pps[0], "pnl", None)
            except Exception as err:
                logger.debug(f"Paper position detail lookup skipped: {err}")

    return format_trade_details_dict(
        record=record,
        is_live=is_live,
        direction=direction,
        entry_price=entry_price,
        stop_loss=stop_loss,
        take_profit=take_profit,
        exit_price=exit_price,
        exit_reason=exit_reason,
        holding_hours=holding_hours,
        pnl_usd=pnl_usd,
        reflection_data=reflection_data,
        debate_data=debate_data,
    )


@register_tool("get_trade_details", aliases=["trade_details"], category="POSITION", parallel_safe=True)
class GetTradeDetailsHandler(ToolHandler):
    name = "get_trade_details"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_trade_details(args, session=session, executor=executor, **kwargs)


async def handle_get_paper_trading_performance(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    effective_session = session or getattr(executor, "session", None)
    settings = getattr(executor, "settings", {}) or {}
    if not effective_session:
        return {"status": "no_session"}

    days_back = args.get("days_back") or args.get("days")
    if days_back is not None:
        try:
            days_back = int(days_back)
        except ValueError, TypeError:
            days_back = None
    symbol = args.get("symbol")
    mode = str(args.get("mode", "paper")).lower()

    if mode == "live":
        since = clock.now() - timedelta(days=days_back) if days_back else None
        clean_sym = symbol.strip().upper().replace("/", "") if symbol else None
        pos_records: list[Any] = await _store().list_position_history(
            tx=effective_session,
            status="closed",
            is_paper=False,
            symbol=clean_sym,
            closed_since=since,
        )
        wins = [p for p in pos_records if Decimal(str(p.pnl or 0)) > Decimal("0")]
        losses = [p for p in pos_records if Decimal(str(p.pnl or 0)) <= Decimal("0")]
        total_trades = len(pos_records)
        win_rate = (len(wins) / total_trades * 100) if total_trades > 0 else 0.0
        total_pnl_dec = sum((Decimal(str(p.pnl or 0)) for p in pos_records), Decimal("0"))
        gross_win_dec = sum((Decimal(str(p.pnl or 0)) for p in wins), Decimal("0"))
        gross_loss_dec = abs(sum((Decimal(str(p.pnl or 0)) for p in losses), Decimal("0")))
        avg_win_dec = (gross_win_dec / Decimal(str(len(wins)))) if wins else Decimal("0")
        avg_loss_dec = (gross_loss_dec / Decimal(str(len(losses)))) if losses else Decimal("0")
        profit_factor_dec = (
            (gross_win_dec / gross_loss_dec)
            if gross_loss_dec > Decimal("0")
            else (Decimal("99.0") if gross_win_dec > Decimal("0") else Decimal("0.0"))
        )

        return {
            "mode": mode,
            "total_trades": total_trades,
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": round(win_rate, 2),
            "total_pnl": float(round(total_pnl_dec, 2)),
            "avg_win": float(round(avg_win_dec, 2)),
            "avg_loss": float(round(avg_loss_dec, 2)),
            "profit_factor": float(round(profit_factor_dec, 2)),
            "recent_trades": [
                {
                    "ticket": p.mt5_ticket,
                    "symbol": p.symbol,
                    "direction": p.direction,
                    "volume": p.volume,
                    "entry_price": p.entry_price,
                    "pnl": p.pnl,
                    "opened_at": p.opened_at.isoformat() if p.opened_at else None,
                    "closed_at": p.closed_at.isoformat() if p.closed_at else None,
                }
                for p in pos_records[-10:]
            ],
        }

    from monika.application.analytics.paper_tracker import PaperTracker

    tracker = PaperTracker(settings)
    stats = await tracker.get_statistics(effective_session, days_back=days_back, symbol=symbol)
    stats["mode"] = "paper"
    return stats


@register_tool(
    "get_paper_trading_performance",
    aliases=["paper_trading_performance", "paper_stats"],
    category="POSITION",
    parallel_safe=True,
)
class GetPaperTradingPerformanceHandler(ToolHandler):
    name = "get_paper_trading_performance"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_paper_trading_performance(args, session=session, executor=executor, **kwargs)


async def handle_get_portfolio_exposure(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    mode = str(args.get("mode", "all")).lower()
    is_paper = None
    if mode == "paper":
        is_paper = True
    elif mode == "live":
        is_paper = False
    elif "is_paper" in args:
        is_paper = bool(args["is_paper"])

    effective_session = session or getattr(executor, "session", None)

    async def _run(s: Any) -> dict:
        from monika.application.services.portfolio_service import PortfolioService

        return await PortfolioService.get_portfolio_exposure(s, is_paper=is_paper)

    if effective_session:
        return await _run(effective_session)
    else:
        async with _store().open_tx() as sess:
            return await _run(sess)


@register_tool(
    "get_portfolio_exposure",
    aliases=["portfolio_exposure", "portfolio_risk_exposure"],
    category="POSITION",
    parallel_safe=True,
)
class GetPortfolioExposureHandler(ToolHandler):
    name = "get_portfolio_exposure"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_portfolio_exposure(args, session=session, executor=executor, **kwargs)


async def handle_query_signal_performance(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Query trade signals joined with execution outcomes with flexible filters (confidence, outcome, days)."""
    effective_session = session or getattr(executor, "session", None)
    if not effective_session:
        return {"error": "Database session required for query_signal_performance"}

    min_confidence = float(args.get("min_confidence", 0.0))
    max_confidence = float(args.get("max_confidence", 1.0))
    outcome = str(args.get("outcome", "all")).lower().strip()
    symbol = (args.get("symbol") or "").upper().strip().replace("/", "")
    days_back = int(args.get("days_back", 30))
    limit = min(200, max(1, int(args.get("limit", 20))))

    cutoff = clock.now() - timedelta(days=days_back)
    raw_rows: list[Any] = list(
        await _store().list_signal_performance_pairs(
            tx=effective_session,
            cutoff=cutoff,
            min_confidence=min_confidence,
            max_confidence=max_confidence,
            outcome=outcome,
            symbol=symbol or None,
            limit=limit + 1,
        )
    )
    truncated = len(raw_rows) > limit
    rows = raw_rows[:limit]

    results = []
    for ana, trade in rows:
        results.append(
            {
                "analysis_id": ana.id,
                "symbol": ana.symbol,
                "decision": ana.decision,
                "confidence": ana.confidence,
                "confluence_score": ana.confluence_score,
                "generated_at": ana.generated_at.isoformat() if ana.generated_at else None,
                "rationale": (ana.rationale or "")[:200],
                "trade_id": trade.id if trade else None,
                "trade_status": trade.status if trade else None,
                "entry_price": trade.entry_price if trade else None,
                "exit_price": getattr(trade, "exit_price", None) if trade else None,
                "pnl_pct": trade.pnl_pct if trade else None,
                "exit_reason": getattr(trade, "exit_reason", None) if trade else None,
                "outcome": "win"
                if (trade and trade.pnl_pct is not None and trade.pnl_pct > 0)
                else ("loss" if trade and trade.pnl_pct is not None else "no_trade/open"),
            }
        )

    return {
        "query_filters": {
            "min_confidence": min_confidence,
            "max_confidence": max_confidence,
            "outcome": outcome,
            "symbol": symbol or "ALL",
            "days_back": days_back,
        },
        "count": len(results),
        "limit": limit,
        "truncated": truncated,
        "total_count": len(results) if not truncated else len(raw_rows),
        "signals": results,
    }


@register_tool(
    "query_signal_performance", aliases=["query_signals", "signal_performance"], category="INTEL", parallel_safe=True
)
class QuerySignalPerformanceHandler(ToolHandler):
    name = "query_signal_performance"
    category = "INTEL"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_query_signal_performance(args, session=session, executor=executor, **kwargs)


async def handle_get_pnl_summary(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Aggregate total profit/loss (real and paper) across today, this week, this month, and all-time."""
    effective_session = session or getattr(executor, "session", None)
    if not effective_session:
        return {"error": "Database session required for get_pnl_summary"}

    now = clock.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = today_start - timedelta(days=now.weekday())  # Monday 00:00
    month_start = today_start.replace(day=1)

    periods = {
        "today": today_start,
        "this_week": week_start,
        "this_month": month_start,
        "all_time": datetime(2000, 1, 1, tzinfo=timezone.utc),
    }

    results = {}
    store = _store()
    try:
        has_unrec_counter = callable(getattr(store, "count_unreconciled_closed_positions", None))
        for p_name, p_start in periods.items():
            # Real positions (closed)
            real_pnl, real_total, real_wins = await store.aggregate_closed_position_pnl(
                tx=effective_session,
                is_paper=False,
                closed_since=p_start,
            )
            real_unrec = (
                await store.count_unreconciled_closed_positions(
                    tx=effective_session, is_paper=False, closed_since=p_start
                )
                if has_unrec_counter
                else 0
            )
            paper_pnl, paper_total, paper_wins = await store.aggregate_closed_position_pnl(
                tx=effective_session,
                is_paper=True,
                closed_since=p_start,
            )
            paper_unrec = (
                await store.count_unreconciled_closed_positions(
                    tx=effective_session, is_paper=True, closed_since=p_start
                )
                if has_unrec_counter
                else 0
            )
            results[p_name] = format_pnl_period_entry(
                real_pnl=real_pnl,
                real_total=real_total,
                real_wins=real_wins,
                real_unrec=real_unrec,
                paper_pnl=paper_pnl,
                paper_total=paper_total,
                paper_wins=paper_wins,
                paper_unrec=paper_unrec,
            )

        return {
            "status": "success",
            "as_of": now.isoformat(),
            "summary": results,
        }
    except Exception as exc:
        logger.error(f"Error computing PnL summary: {exc}", exc_info=True)
        return {"status": "error", "error": str(exc)}


@register_tool("get_pnl_summary", aliases=["pnl_summary", "get_total_pnl"], category="INTEL", parallel_safe=True)
class GetPnlSummaryHandler(ToolHandler):
    name = "get_pnl_summary"
    category = "INTEL"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_pnl_summary(args, session=session, executor=executor, **kwargs)


async def handle_get_broker_expenses_summary(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Aggregates broker expenses (commissions, swap charges, and financing fees) over a specified period (default 30 days)."""
    days = int(args.get("days", 30))
    symbol_filter = str(args.get("symbol") or "").upper().strip()

    now = clock.now()
    since = now - timedelta(days=days)

    total_commission = 0.0
    total_swap = 0.0
    total_fee = 0.0
    total_profit = 0.0
    deal_count = 0
    by_symbol: dict = {}

    settings = getattr(executor, "settings", {}) or {}
    from monika.core.config.settings import is_explicit_paper_mode

    if is_explicit_paper_mode(settings) and str(args.get("mode") or "").lower() != "live":
        return build_paper_isolated_expenses_payload(days, symbol_filter)

    try:
        mt5_client: Any = _runtime().get_broker_client(settings)
        if mt5_client is None:
            return build_broker_unavailable_expenses_payload(days, symbol_filter)

        deals: list[Any] = []
        if isinstance(mt5_client, _HasDealHistoryClient):
            try:
                raw_deals = await mt5_client.get_deal_history(
                    symbol=symbol_filter or None,
                    date_from=since,
                    date_to=now,
                    as_dicts=True,
                )
            except TypeError:
                raw_deals = await mt5_client.get_deal_history(date_from=since, date_to=now)
            deals = list(raw_deals or [])
        else:
            from monika.application.bootstrap import resolve_port
            from monika.domain.ports.broker_gateway_port import BrokerGatewayPort

            gateway = resolve_port("broker_gateway_port", BrokerGatewayPort)
            if callable(getattr(gateway, "fetch_terminal_deal_history", None)):
                gw_deals = await gateway.fetch_terminal_deal_history(
                    mt5_client,
                    symbol=symbol_filter or None,
                    date_from=since,
                    date_to=now,
                    as_dicts=True,
                )
                deals = list(gw_deals or [])
            else:
                mt5_raw = getattr(mt5_client, "mt5", None)
                if isinstance(mt5_raw, _HasRawMt5Deals):
                    legacy_deals = await asyncio.to_thread(mt5_raw.history_deals_get, since, now)
                    deals = list(legacy_deals or [])

        (
            total_commission,
            total_swap,
            total_fee,
            total_profit,
            deal_count,
            by_symbol,
        ) = aggregate_broker_expenses_deals(deals, symbol_filter)

    except Exception as e:
        logger.warning(f"MT5 deal history fetch failed in expenses summary: {e}")
        return {
            "status": "error",
            "period_days": days,
            "symbol_filter": symbol_filter or "ALL",
            "deals_analyzed": 0,
            "error": str(e),
        }

    return build_expenses_success_payload(
        days=days,
        total_commission=total_commission,
        total_swap=total_swap,
        total_fee=total_fee,
        total_profit=total_profit,
        deal_count=deal_count,
        by_symbol=by_symbol,
    )


@register_tool(
    "get_broker_expenses_summary",
    aliases=["get_commissions_and_swap", "broker_fees_summary"],
    category="POSITION",
    parallel_safe=True,
)
class GetBrokerExpensesSummaryHandler(ToolHandler):
    name = "get_broker_expenses_summary"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_broker_expenses_summary(args, session=session, executor=executor, **kwargs)


async def handle_get_decision_quality_report(
    args: dict, session: Optional[Any] = None, executor: Optional[Any] = None, **kwargs
) -> dict:
    """Evaluate recent AssetAnalysis decisions (WAIT-regret, capital preservation, Brier score)."""
    effective_session = session or getattr(executor, "session", None)
    if not effective_session:
        return {"status": "no_session", "metrics": {}}

    from monika.application.analysis.evaluation.decision_quality import DecisionQualityEvaluator
    import pandas as pd

    days_back = int(args.get("days_back", 30) or 30)
    symbol_filter = str(args.get("symbol", "") or "").strip().upper()
    since = clock.now() - timedelta(days=days_back)

    store = _store()
    analyses: list[Any] = await store.list_asset_analyses(
        tx=effective_session,
        symbol=symbol_filter or None,
        since_dt=since,
        limit=100,
    )

    evaluator = DecisionQualityEvaluator()
    outcomes = []
    for ana in analyses:
        gen_at = getattr(ana, "generated_at", None)
        if gen_at is None:
            continue
        bars: list[Any] = await store.list_forward_ohlcv_bars(
            tx=effective_session,
            symbol=ana.symbol,
            timeframe="H1",
            after_ts=gen_at,
            limit=24,
        )
        if not bars:
            continue
        df = pd.DataFrame(
            [{"open": float(b.open), "high": float(b.high), "low": float(b.low), "close": float(b.close)} for b in bars]
        )
        atr_val = getattr(ana, "atr", None) or getattr(ana, "atr_value", None)
        if atr_val is None or float(atr_val) <= 0:
            continue
        out = evaluator.evaluate_decision(
            symbol=ana.symbol,
            decision=str(ana.decision or "wait"),
            decision_time=gen_at,
            confidence=float(ana.confidence or 0.5),
            forward_bars=df,
            entry_price=getattr(ana, "entry_price", None),
            stop_loss=getattr(ana, "stop_loss", None),
            take_profit=getattr(ana, "take_profit", None),
            atr=float(atr_val),
        )
        outcomes.append(out)

    metrics = evaluator.calculate_aggregate_metrics(outcomes)
    return {
        "status": "success",
        "evaluated_count": metrics.total_decisions,
        "actionable_count": metrics.actionable_count,
        "wait_count": metrics.wait_count,
        "win_rate": metrics.win_rate,
        "profit_factor": metrics.profit_factor,
        "mean_brier_score": metrics.mean_brier_score,
        "wait_preservation_rate": metrics.wait_preservation_rate,
        "wait_regret_rate": metrics.wait_regret_rate,
        "mean_r_multiple": metrics.mean_r_multiple,
    }


@register_tool(
    "get_decision_quality_report",
    aliases=["decision_quality_report", "wait_regret_report"],
    category="POSITION",
    parallel_safe=True,
)
class GetDecisionQualityReportHandler(ToolHandler):
    name = "get_decision_quality_report"
    category = "POSITION"
    parallel_safe = True

    async def execute(self, args: Dict[str, Any], session: Any, executor: Optional[Any] = None, **kwargs) -> Any:
        return await handle_get_decision_quality_report(args, session=session, executor=executor, **kwargs)


__all__ = [
    "handle_get_trade_history",
    "GetTradeHistoryHandler",
    "handle_get_trade_details",
    "GetTradeDetailsHandler",
    "handle_get_paper_trading_performance",
    "GetPaperTradingPerformanceHandler",
    "handle_get_portfolio_exposure",
    "GetPortfolioExposureHandler",
    "handle_query_signal_performance",
    "QuerySignalPerformanceHandler",
    "handle_get_pnl_summary",
    "GetPnlSummaryHandler",
    "handle_get_broker_expenses_summary",
    "GetBrokerExpensesSummaryHandler",
    "handle_get_decision_quality_report",
    "GetDecisionQualityReportHandler",
]
