"""
File: src/monika/application/agent/monitors/paper_trade_monitor.py
Paper trading resolution and outcome monitoring loop.
"""

import asyncio
import logging
from typing import Any

logger = logging.getLogger("TradingAgent.PaperTradeMonitor")


async def evaluate_manual_paper_pending_orders(session: Any) -> dict[str, Any]:
    """Evaluate active manual paper pending orders against latest cached M15 bars."""
    if not hasattr(session, "execute"):
        return {"evaluated": 0, "filled_count": 0, "expired_count": 0}
    from datetime import datetime, timedelta, timezone

    from monika.core.container import resolve_port
    from monika.domain.market.instrument_identity import symbol_query_aliases
    from monika.domain.ports.analytics_store_port import PaperTrackerStorePort
    from monika.domain.ports.terminal_store_port import TerminalStorePort

    term_store = resolve_port("terminal_store", TerminalStorePort)
    pending = await term_store.list_active_pending_orders(is_paper=True, tx=session)
    if not pending:
        return {"evaluated": 0, "filled_count": 0, "expired_count": 0}
    pt_store = resolve_port("paper_tracker_store", PaperTrackerStorePort)

    now_utc = datetime.now(timezone.utc)
    bars_by_symbol: dict[str, dict[str, object]] = {}
    symbols = sorted({str(item.get("symbol") or "").strip().upper() for item in pending if item.get("symbol")})
    for sym in symbols:
        bars = await pt_store.list_bars_since(
            list(symbol_query_aliases(sym)),
            "M15",
            start_time=now_utc - timedelta(hours=2),
            strict_after=False,
            end_time=now_utc,
            limit=5,
            tx=session,
        )
        if bars:
            latest = bars[-1]
            bars_by_symbol[sym] = {
                "open": latest.open,
                "high": latest.high,
                "low": latest.low,
                "close": latest.close,
            }

    res = await term_store.evaluate_paper_pending_orders(bars_by_symbol, now_utc=now_utc, tx=session)
    if (res.get("filled_count") or 0) or (res.get("expired_count") or 0):
        await pt_store.commit_tx(tx=session)
    return dict(res)


async def run_paper_trade_monitor(agent: Any) -> None:
    """Dedicated loop to monitor and close paper trades based on price action."""
    check_interval_seconds = 300
    logger.info("Paper trade monitor started (interval: 5min)")

    while not agent.shutdown_event.is_set():
        try:
            from monika.application.analytics.news_classification_tracker import resolve_pending_news_outcomes
            from monika.application.analytics.paper_tracker import PaperTracker
            from monika.core.container import resolve_port
            from monika.application.calibration.prescreen_calibrator import resolve_pending_prescreen_logs
            from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

            tracker = PaperTracker(agent.settings)
            async with resolve_port("agent_runtime_store", AgentRuntimeStorePort).open_tx() as raw_session:
                session: Any = raw_session
                await resolve_pending_prescreen_logs(session)
                await resolve_pending_news_outcomes(session)
                closed = await tracker.check_and_close_trades(session)
                if closed:
                    logger.info(
                        f"[PaperMonitor] Closed {len(closed)} paper trades: "
                        + ", ".join([f"{t.get('symbol')} {t.get('exit_reason')}" for t in closed[:5]])
                    )

                    sched = getattr(agent, "cycle_scheduler", None)
                    if sched and hasattr(sched, "_update_adaptive_thresholds_realtime"):
                        await sched._update_adaptive_thresholds_realtime(session, closed)
                    try:
                        from monika.application.calibration.decision_calibrator import get_decision_calibrator
                        from monika.core.primitives.decision_ensemble import get_rolling_brier_tracker

                        cal = get_decision_calibrator()
                        brier_tr = get_rolling_brier_tracker()
                        for tr in closed:
                            if not isinstance(tr, dict):
                                continue
                            pnl_val = tr.get("pnl_usd", tr.get("pnl_pct"))
                            if isinstance(pnl_val, (int, float)) and not isinstance(pnl_val, bool):
                                y_win = 1 if float(pnl_val) > 0.0 else 0
                                mod_name = str(tr.get("decision_model") or "gemini-decision-2")
                                dec_probs = tr.get("decision_probs")
                                if isinstance(dec_probs, dict):
                                    for qk, pv in dec_probs.items():
                                        if isinstance(pv, (int, float)) and not isinstance(pv, bool):
                                            cal.record_observation(
                                                mod_name, "stage2_prescreen", str(qk), float(pv), y_win
                                            )
                                            brier_tr.record(mod_name, "stage2_prescreen", float(pv), y_win)
                    except Exception as cal_err:
                        logger.debug("PaperMonitor Decision calibrator observation skipped: %s", cal_err)
                await evaluate_manual_paper_pending_orders(session)
        except Exception as e:
            logger.error(f"Paper trade monitor error (non-fatal): {e}")

        try:
            await asyncio.wait_for(agent.shutdown_event.wait(), timeout=check_interval_seconds)
        except asyncio.TimeoutError:
            logger.debug("PaperTradeMonitor %ss sleep interval elapsed.", check_interval_seconds)
