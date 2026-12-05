"""Extracted kill-switch DB synchronization helpers (keeps EmergencyManager modular <=800 LOC)."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import contextvars
import json
import logging
from typing import Any, Callable, Iterator

import monika.core.primitives.clock as clock
from monika.domain.risk.position_sizing import get_instrument_spec

_KILL_SWITCH_DB_LOCKED_HINT: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_KILL_SWITCH_DB_LOCKED_HINT",
    default=False,
)


def is_kill_switch_db_locked_hint() -> bool:
    """Return True if an upstream emergency step already detected a DB lock/timeout."""
    return bool(_KILL_SWITCH_DB_LOCKED_HINT.get())


@contextmanager
def kill_switch_db_locked_scope(locked: bool = True) -> Iterator[None]:
    """Propagate upstream DB write-lock detection into nested kill-switch execution."""
    token = _KILL_SWITCH_DB_LOCKED_HINT.set(bool(locked))
    try:
        yield
    finally:
        _KILL_SWITCH_DB_LOCKED_HINT.reset(token)


def is_db_lock_or_timeout(exc: BaseException) -> bool:
    """Return True when DB persistence failed due to lock contention or timeout."""
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return True
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in ("database is locked", "database table is locked", "database schema is locked", "lock timeout")
    )


async def cleanup_orphaned_paper_trades_on_kill(
    *,
    get_session_fn: Callable[[], Any],
    lock_ctx_fn: Callable[[], Any],
    sync_store: Any,
    order_store: Any,
    settings: dict[str, Any],
    closed_paper_record_ids: set[int],
    closed_paper_analysis_ids: set[int],
    paper_closed_count: int,
    compute_holding_hours_fn: Callable[[Any, Any], float],
    logger: logging.Logger,
) -> tuple[int, bool]:
    """Close any remaining orphaned PaperTradeRecord rows best-effort during kill switch."""
    db_locked = False
    try:
        with lock_ctx_fn():
            async with get_session_fn() as paper_session:
                open_papers = await sync_store.list_open_paper_trades(tx=paper_session)
                now = clock.now()
                for paper_rec in open_papers:
                    if paper_rec.id in closed_paper_record_ids or (
                        paper_rec.analysis_id is not None and paper_rec.analysis_id in closed_paper_analysis_ids
                    ):
                        continue
                    last_close = await sync_store.get_latest_price_close(paper_rec.symbol, tx=paper_session)
                    exit_price = last_close if last_close is not None else paper_rec.entry_price
                    if paper_rec.entry_price and exit_price and paper_rec.entry_price > 0:
                        move = exit_price - paper_rec.entry_price
                        if paper_rec.direction == "sell":
                            move = -move
                        if (
                            paper_rec.stop_loss
                            and paper_rec.stop_loss > 0
                            and paper_rec.stop_loss != paper_rec.entry_price
                        ):
                            sl_dist = abs(paper_rec.entry_price - paper_rec.stop_loss)
                            pnl_pct = (move / sl_dist) * (paper_rec.risk_pct or 0.75) if sl_dist > 0 else 0.0
                        else:
                            vol = float(
                                getattr(paper_rec, "lot_size", None) or getattr(paper_rec, "volume", None) or 0.01
                            )
                            spec = get_instrument_spec(paper_rec.symbol)
                            c_size = spec.contract_size if spec else 100_000
                            pnl_usd = move * vol * c_size
                            eff_eq = float(settings.get("paper_trading", {}).get("initial_balance", 10000.0))
                            pnl_pct = (pnl_usd / eff_eq) * 100.0 if eff_eq > 0 else 0.0
                    else:
                        pnl_pct = 0.0
                        exit_price = paper_rec.entry_price

                    paper_rec.status = "closed"
                    paper_rec.closed_at = now
                    paper_rec.exit_price = exit_price
                    paper_rec.exit_reason = "kill_switch"
                    paper_rec.pnl_pct = round(pnl_pct, 4)
                    paper_rec.holding_hours = compute_holding_hours_fn(now, paper_rec.opened_at)
                    paper_closed_count += 1

                await order_store.commit_tx(tx=paper_session)
                logger.info(f"Kill switch: closed {paper_closed_count} paper trades")
    except Exception as e:
        if is_db_lock_or_timeout(e):
            db_locked = True
        logger.error(f"Failed to close paper trades during kill switch (non-fatal): {e}")
    return paper_closed_count, db_locked


async def sync_kill_switch_db_audit(
    *,
    get_session_fn: Callable[[], Any],
    safe_commit_fn: Callable[..., Any],
    lock_ctx_fn: Callable[[], Any],
    sync_store: Any,
    order_store: Any,
    reason: str,
    result: dict[str, Any],
    total_closed: int,
    live_closed_count: int,
    paper_closed_count: int,
    failed_cnt: int,
    total_cnt: int,
    logger: logging.Logger,
) -> None:
    """Persist kill switch completion audit log and lockout SystemConfig flags."""
    try:
        with lock_ctx_fn():
            async with get_session_fn() as session:
                sync_store.add_activity_log(
                    category="trading",
                    description=(
                        f"Kill switch complete: closed={total_closed} (live={live_closed_count}, "
                        f"paper={paper_closed_count}), failed={failed_cnt}, total={total_cnt}"
                    ),
                    actor="execution_service",
                    tx=session,
                )
                sync_store.add_order_log(
                    action="kill_switch",
                    symbol="ALL",
                    params_json=json.dumps({"reason": reason}),
                    requested_by="system_or_user",
                    approved_by="execution_service",
                    result_json=json.dumps(result),
                    tx=session,
                )
                await order_store.upsert_config_value("kill_switch", "false", tx=session)
                pause_val = f"true:KILL SWITCH: {reason}"
                await order_store.upsert_config_value("manual_trading_paused", pause_val, tx=session)
                await safe_commit_fn(session, label="kill_switch")
    except Exception as audit_err:
        if not is_db_lock_or_timeout(audit_err):
            raise
        logger.error("Kill switch final DB audit skipped due to write lock/timeout: %s", audit_err)
