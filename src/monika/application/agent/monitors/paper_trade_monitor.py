"""
File: src/monika/application/agent/monitors/paper_trade_monitor.py
Paper trading resolution and outcome monitoring loop.
"""

import asyncio
import logging
from typing import Any

logger = logging.getLogger("TradingAgent.PaperTradeMonitor")


def _as_count(value: object) -> int:
    """Safely extract an integer count from a generic store result dict."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


async def _precheck_pending_symbols_with_risk_gate(
    session: Any,
    pending: list[dict[str, Any]],
    symbols: list[str],
    settings: dict[str, Any] | None = None,
) -> tuple[set[str], int]:
    """Lightweight fail-closed RiskGate precheck before filling paper pending orders."""
    from monika.domain.risk.risk_gate import RiskGate

    eff_settings = settings if isinstance(settings, dict) else {"paper_trading": True}
    gate = RiskGate(eff_settings)
    try:
        ok_paused, reason_paused = await gate._check_not_paused(session)
    except Exception as exc:
        logger.warning("[PaperMonitor] RiskGate pause check failed closed for pending orders: %s", exc)
        return set(), len(pending)
    if not ok_paused:
        logger.warning("[PaperMonitor] Pending fill blocked globally by RiskGate pause check: %s", reason_paused)
        return set(), len(pending)

    blocked_symbols: set[str] = set()
    blocked_count = 0
    for item in pending:
        sym = str(item.get("symbol") or "").strip().upper()
        if not sym or sym in blocked_symbols:
            continue
        order_id = str(item.get("id") or item.get("client_order_id") or "") or None
        strat = item.get("source_strategy_id")
        dec = item.get("decision_source")
        direction = str(item.get("direction") or "").lower().strip() or None
        try:
            checks = [
                await gate._check_restricted_asset(sym),
                await gate._check_max_positions(
                    session,
                    is_paper=True,
                    symbol=sym,
                    source_strategy_id=str(strat) if strat else None,
                    decision_source=str(dec) if dec else None,
                    exclude_order_id=order_id,
                ),
                await gate._check_no_duplicate(
                    session,
                    sym,
                    is_paper=True,
                    direction=direction,
                    source_strategy_id=str(strat) if strat else None,
                    decision_source=str(dec) if dec else None,
                    exclude_order_id=order_id,
                ),
            ]
        except Exception as exc:
            logger.warning("[PaperMonitor] Pending fill RiskGate check failed closed for %s: %s", sym, exc)
            blocked_symbols.add(sym)
            blocked_count += 1
            continue
        failed = [reason for ok, reason in checks if not ok]
        if failed:
            logger.warning("[PaperMonitor] Pending fill blocked for %s (id=%s): %s", sym, order_id, "; ".join(failed))
            blocked_symbols.add(sym)
            blocked_count += 1
    return {s for s in symbols if s not in blocked_symbols}, blocked_count


async def evaluate_manual_paper_pending_orders(
    session: Any, *, settings: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Evaluate active manual paper pending orders against latest cached M15 bars."""
    if not hasattr(session, "execute"):
        return {"evaluated": 0, "filled_count": 0, "expired_count": 0, "blocked_count": 0}
    from datetime import datetime, timedelta, timezone

    from monika.core.container import resolve_port
    from monika.domain.market.instrument_identity import symbol_query_aliases
    from monika.domain.ports.analytics_store_port import PaperTrackerStorePort
    from monika.domain.ports.terminal_store_port import TerminalStorePort

    term_store = resolve_port("terminal_store", TerminalStorePort)
    pending = await term_store.list_active_pending_orders(is_paper=True, tx=session)
    if not pending:
        return {"evaluated": 0, "filled_count": 0, "expired_count": 0, "blocked_count": 0}
    pt_store = resolve_port("paper_tracker_store", PaperTrackerStorePort)

    now_utc = datetime.now(timezone.utc)
    earliest_created = now_utc - timedelta(hours=2)
    for item in pending:
        raw_c = item.get("created_at")
        c_dt: datetime | None = None
        if isinstance(raw_c, datetime):
            c_dt = raw_c.replace(tzinfo=timezone.utc) if raw_c.tzinfo is None else raw_c.astimezone(timezone.utc)
        elif isinstance(raw_c, str) and raw_c.strip():
            try:
                parsed = datetime.fromisoformat(raw_c.replace("Z", "+00:00"))
                c_dt = parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
            except ValueError:
                c_dt = None
        if c_dt is not None and c_dt < earliest_created:
            earliest_created = c_dt

    m15_cutoff = now_utc - timedelta(days=7)
    replay_start = max(earliest_created, m15_cutoff)
    total_filled = 0
    total_expired = 0
    symbols = sorted({str(item.get("symbol") or "").strip().upper() for item in pending if item.get("symbol")})
    allowed_symbols, blocked_count = await _precheck_pending_symbols_with_risk_gate(
        session, pending, symbols, settings=settings
    )

    # If any pending order is older than the 7d M15 retention window, walk H1 bars first
    if earliest_created < m15_cutoff:
        h1_timeline: dict[datetime, dict[str, dict[str, object]]] = {}
        for sym in allowed_symbols:
            h1_bars = await pt_store.list_bars_since(
                list(symbol_query_aliases(sym)),
                "H1",
                start_time=earliest_created,
                strict_after=False,
                end_time=m15_cutoff,
                limit=750,
                tx=session,
            )
            for b in h1_bars:
                b_ts = b.timestamp if b.timestamp.tzinfo is not None else b.timestamp.replace(tzinfo=timezone.utc)
                h1_timeline.setdefault(b_ts, {})[sym] = {
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                }
        for ts in sorted(h1_timeline):
            r = await term_store.evaluate_paper_pending_orders(h1_timeline[ts], now_utc=ts, tx=session)
            total_filled += _as_count(r.get("filled_count"))
            total_expired += _as_count(r.get("expired_count"))

    timeline: dict[datetime, dict[str, dict[str, object]]] = {}
    for sym in allowed_symbols:
        bars = await pt_store.list_bars_since(
            list(symbol_query_aliases(sym)),
            "M15",
            start_time=replay_start,
            strict_after=False,
            end_time=now_utc,
            limit=700,
            tx=session,
        )
        for b in bars:
            b_ts = b.timestamp if b.timestamp.tzinfo is not None else b.timestamp.replace(tzinfo=timezone.utc)
            timeline.setdefault(b_ts, {})[sym] = {
                "open": b.open,
                "high": b.high,
                "low": b.low,
                "close": b.close,
            }

    last_res: dict[str, Any] = {"evaluated": len(pending), "filled_count": 0, "expired_count": 0}
    if timeline:
        for ts in sorted(timeline):
            r = await term_store.evaluate_paper_pending_orders(timeline[ts], now_utc=ts, tx=session)
            total_filled += _as_count(r.get("filled_count"))
            total_expired += _as_count(r.get("expired_count"))
            last_res = dict(r)
        # Final pass at now_utc to expire any orders whose GTD passed after the latest bar
        r_now = await term_store.evaluate_paper_pending_orders({}, now_utc=now_utc, tx=session)
        total_filled += _as_count(r_now.get("filled_count"))
        total_expired += _as_count(r_now.get("expired_count"))
    else:
        r_now = await term_store.evaluate_paper_pending_orders({}, now_utc=now_utc, tx=session)
        total_filled += _as_count(r_now.get("filled_count"))
        total_expired += _as_count(r_now.get("expired_count"))
        last_res = dict(r_now)

    last_res["filled_count"] = total_filled
    last_res["expired_count"] = total_expired
    last_res["blocked_count"] = blocked_count
    if total_filled or total_expired:
        await pt_store.commit_tx(tx=session)
    return last_res


async def run_paper_trade_monitor(agent: Any) -> None:
    """Dedicated loop to monitor and close paper trades based on price action."""
    check_interval_seconds = 300
    logger.info("Paper trade monitor started (interval: 5min)")
    warmup_evt = getattr(agent, "_warmup_complete", None)
    if isinstance(warmup_evt, asyncio.Event) and not warmup_evt.is_set():
        from monika.application.orchestrator.startup_choreography import wait_cancellable_event

        if not await wait_cancellable_event(warmup_evt, timeout=180.0, stop_events=(agent.shutdown_event,)):
            return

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
                        + ", ".join(
                            [f"{t.get('symbol')} {t.get('exit_reason')}" for t in closed[:5] if isinstance(t, dict)]
                        )
                    )

                    sched = getattr(agent, "cycle_scheduler", None)
                    if sched and hasattr(sched, "_update_adaptive_thresholds_realtime"):
                        await sched._update_adaptive_thresholds_realtime(session, closed)
                    try:
                        from monika.application.calibration.decision_calibrator import (
                            get_decision_calibrator,
                            record_closed_trade_decision_outcomes,
                        )
                        from monika.core.primitives.decision_ensemble import get_rolling_brier_tracker

                        cal = get_decision_calibrator()
                        brier_tr = get_rolling_brier_tracker()
                        cal_recorded = False
                        for tr in closed:
                            if not isinstance(tr, dict):
                                continue
                            pnl_val = tr.get("pnl_usd", tr.get("pnl_pct"))
                            if isinstance(pnl_val, (int, float)) and not isinstance(pnl_val, bool):
                                y_win = 1 if float(pnl_val) > 0.0 else 0
                                if record_closed_trade_decision_outcomes(cal, brier_tr, tr, y_win=y_win):
                                    cal_recorded = True
                        if cal_recorded:
                            cal.refit_all_from_observations()
                            await cal.save_to_store(session)
                    except Exception as cal_err:
                        logger.debug("PaperMonitor Decision calibrator observation skipped: %s", cal_err)
                agent_settings = getattr(agent, "settings", None)
                if agent_settings:
                    await evaluate_manual_paper_pending_orders(session, settings=agent_settings)
                else:
                    await evaluate_manual_paper_pending_orders(session)
        except Exception as e:
            logger.error(f"Paper trade monitor error (non-fatal): {e}")

        try:
            await asyncio.wait_for(agent.shutdown_event.wait(), timeout=check_interval_seconds)
        except asyncio.TimeoutError:
            logger.debug("PaperTradeMonitor %ss sleep interval elapsed.", check_interval_seconds)
