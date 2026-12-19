"""Extracted kill-switch DB synchronization helpers (keeps EmergencyManager modular <=800 LOC)."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
import contextvars
import json
import logging
from typing import Any, Callable, Iterator

import monika.core.primitives.clock as clock
from monika.core.security.kill_switch import KillSwitchCoordinator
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
                            from monika.core.config.trading_mode import resolve_trading_mode

                            eff_eq = float(resolve_trading_mode(settings).initial_balance)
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


async def verify_kill_switch_residual_positions(
    *,
    adapter: Any,
    mt5_client: Any,
    settings: Any,
    result: dict[str, Any],
    max_retries: int,
    notifier_cls: Callable[[], Any],
    resolve_magic_fn: Callable[[Any], Any],
    logger: logging.Logger,
) -> None:
    """Verify broker has zero remaining agent positions after liquidation retries, failing closed on error."""
    if not (result.get("total", 0) > 0 or result.get("failed", 0) > 0):
        return
    try:
        if adapter and hasattr(adapter, "get_open_positions"):
            remaining_positions = await adapter.get_open_positions()
        elif mt5_client is not None and hasattr(mt5_client, "get_open_positions"):
            remaining_positions = await mt5_client.get_open_positions()
        else:
            remaining_positions = []
    except Exception as verify_err:
        logger.critical(f"Kill switch liquidation verification failed (broker query error): {verify_err}")
        result["liquidation_verified"] = False
        result["verification_error"] = str(verify_err)
        try:
            await notifier_cls().send_critical(
                f"[DARURAT] KILL SWITCH VERIFICATION FAILED\n"
                f"Broker query gagal saat verifikasi posisi terbuka: {verify_err}\n"
                f"Harap periksa terminal MT5 secara manual!"
            )
        except Exception as notif_err:
            logger.error(f"Failed to send kill switch verification alert: {notif_err}")
        return

    configured_magic = int(resolve_magic_fn(settings) or 20250101)
    agent_positions = [p for p in remaining_positions if p.get("magic") == configured_magic]
    if agent_positions:
        result["liquidation_verified"] = False
        logger.critical(f"Kill switch: {len(agent_positions)} positions STILL OPEN after {max_retries} retries!")
        try:
            await notifier_cls().send_critical(
                f"[DARURAT] KILL SWITCH INCOMPLETE\n"
                f"{len(agent_positions)} posisi masih terbuka!\n"
                f"Tutup manual segera: {[p['ticket'] for p in agent_positions]}"
            )
        except Exception as notif_err:
            logger.error(f"Failed to send kill switch incomplete alert: {notif_err}")
    else:
        result["liquidation_verified"] = True


async def notify_kill_switch_complete(
    *,
    notifier_cls: Callable[[], Any],
    total_closed: int,
    total_cnt: int,
    live_closed_count: int,
    paper_closed_count: int,
    reason: str,
    logger: logging.Logger,
) -> None:
    """Send final critical alert summarizing kill-switch close counts."""
    try:
        notifier = notifier_cls()
        await notifier.send_critical(
            f"[STOP] <b>KILL SWITCH COMPLETE</b>\n"
            f"Closed: {total_closed}/{total_cnt} (live={live_closed_count}, paper={paper_closed_count})\n"
            f"Reason: {reason}"
        )
    except Exception as exc:
        logger.error(f"Failed to notify kill switch completion: {exc}")


async def disarm_sentinels_and_rearm_db_on_failure(
    *,
    session: object | None,
    order_store: Any,
    requested_by: str,
    get_session_fn: Callable[[], Any],
    safe_commit_fn: Callable[..., Any],
    logger: logging.Logger,
) -> dict[str, Any]:
    """Disarm local kill sentinels post-commit; fail closed by re-arming DB kill_switch on failure."""
    disarm_res = KillSwitchCoordinator.disarm_local_sentinels()
    if not disarm_res.success:
        err_msg = disarm_res.error or "Failed removing local kill-switch sentinel(s)"
        logger.critical(f"[ExecutionService] Local kill sentinel disarm failed after DB resume: {err_msg}")
        try:
            if session is not None:
                await order_store.upsert_config_value("kill_switch", "true", tx=session)
                await safe_commit_fn(session, label="rearm_kill_switch_on_disarm_failure")
            else:
                async with get_session_fn() as rearm_sess:
                    await order_store.upsert_config_value("kill_switch", "true", tx=rearm_sess)
                    await safe_commit_fn(rearm_sess, label="rearm_kill_switch_on_disarm_failure")
        except Exception as rearm_err:
            logger.error(f"[ExecutionService] Could not re-arm DB kill_switch after disarm failure: {rearm_err}")
        return {"success": False, "message": f"Cannot resume trading: {err_msg}"}

    logger.info(f"[ExecutionService] Trading successfully resumed by {requested_by}.")
    return {"success": True, "message": f"Trading resumed by {requested_by}."}


async def cancel_pending_orders_before_flatten(
    *,
    adapter: Any,
    mt5_client: Any,
    logger: logging.Logger,
) -> None:
    """Quiesce orderbook before liquidation by canceling resting pending orders."""
    logger.info("Executing Cancel-Before-Flatten: canceling all resting pending orders...")
    if adapter and hasattr(adapter, "get_orders") and hasattr(adapter, "cancel_order"):
        try:
            pending = await adapter.get_orders()
            for p_ord in pending or []:
                cid = p_ord.get("client_order_id") or p_ord.get("ticket")
                if cid is not None:
                    await adapter.cancel_order(str(cid))
        except Exception as ace:
            logger.error(f"Error canceling pending orders via broker_adapter during kill switch: {ace}")
    if mt5_client is not None and hasattr(mt5_client, "cancel_all_pending_orders"):
        try:
            cancel_res = await mt5_client.cancel_all_pending_orders()
            logger.info(f"Cancel-Before-Flatten result: {cancel_res}")
        except Exception as ce:
            logger.error(f"Error canceling pending orders during kill switch: {ce}")


async def persist_circuit_breaker_transition(
    *,
    sync_store: Any,
    order_store: Any,
    get_session_fn: Any,
    component: str,
    scope: str = "global",
    symbol: Any = None,
    is_active: bool,
    reason: str,
    cooldown_seconds: int,
    now_utc: Any,
    notifier_factory: Any = None,
    logger: logging.Logger,
) -> dict[str, Any]:
    """Persist circuit breaker activation or per-component recovery atomically."""
    if scope == "symbol" and symbol:
        if is_active:
            logger.warning(f"[SymbolQuarantine] {symbol} quarantined ({reason}; cooldown={cooldown_seconds}s)")
            return {"success": True, "action": "symbol_quarantined", "symbol": symbol, "cooldown": cooldown_seconds}
        return {"success": True, "action": "symbol_recovered", "symbol": symbol}

    comp_key = str(component or "global").strip() or "global"
    eff_cd = int(cooldown_seconds) if is_active else 0
    desc = (
        f"CIRCUIT BREAKER: {reason} (cooldown: {eff_cd}s)"
        if is_active
        else f"CIRCUIT BREAKER RECOVERED ({comp_key}): {reason}"
    )
    if is_active:
        logger.critical(f"CIRCUIT BREAKER TRIGGERED: {reason} (cooldown: {eff_cd}s)")
    else:
        logger.info(f"CIRCUIT BREAKER RECOVERED: {comp_key} ({reason})")
    async with get_session_fn() as session:
        await sync_store.update_circuit_breaker_component(
            component=comp_key,
            is_active=is_active,
            reason=reason,
            cooldown_seconds=eff_cd,
            now_utc=now_utc,
            tx=session,
        )
        sync_store.add_activity_log(
            category="trading",
            description=desc,
            actor="execution_service",
            tx=session,
        )
        await order_store.commit_tx(tx=session)
    if not is_active:
        return {"success": True, "action": "recovered", "component": comp_key}
    if callable(notifier_factory):
        try:
            notifier_inst: Any = notifier_factory()
            await notifier_inst.send_critical(
                f" <b>CIRCUIT BREAKER ACTIVATED</b>\n"
                f"<b>Reason:</b> {reason}\n"
                f"<b>Cooldown:</b> {cooldown_seconds}s\n"
                f"Trading proposals paused."
            )
        except Exception as notif_err:
            logger.debug(f"Circuit breaker notification failed: {notif_err}")
    return {"success": True, "action": "paused", "reason": reason, "cooldown": cooldown_seconds}


async def claim_position_closed_safe(
    *,
    sync_store: Any,
    db_pos: Any,
    is_partial: bool,
    was_open: bool,
    session: Any,
) -> bool:
    """Atomically claim open->closed transition before mutating RiskState PnL/drawdown (RC-32)."""
    import inspect as _inspect

    raw_pos_id = getattr(db_pos, "id", None)
    if is_partial and was_open:
        return True
    if is_partial or not was_open or raw_pos_id is None:
        return False
    claim_fn = getattr(sync_store, "claim_position_closed", None)
    if not callable(claim_fn):
        return True
    claim_res = claim_fn(
        int(raw_pos_id),
        closed_at=db_pos.closed_at or clock.now(),
        exit_price=getattr(db_pos, "exit_price", None),
        exit_reason=getattr(db_pos, "exit_reason", None),
        pnl=getattr(db_pos, "pnl", None),
        accounting_status=getattr(db_pos, "accounting_status", None),
        tx=session,
    )
    return bool(await claim_res if _inspect.isawaitable(claim_res) else claim_res)
