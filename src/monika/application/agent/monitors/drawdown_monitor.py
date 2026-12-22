"""
File: src/monika/application/agent/monitors/drawdown_monitor.py
Floating + realized daily drawdown monitoring with hysteresis, DST rollover, and paper/live isolation.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import inspect
import logging
import math
import time
from typing import Any, Optional

from monika.core.config.trading_mode import resolve_trading_mode
from monika.domain.market.session_info import get_trading_day_start

logger = logging.getLogger("TradingAgent.DrawdownMonitor")

BREACH_THRESHOLD = 2


def _parse_finite_decimal(raw: Any) -> Optional[Decimal]:
    """Parse ``raw`` into a finite ``Decimal``, or return ``None`` on invalid/NaN/Inf input."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = Decimal(str(raw))
    except InvalidOperation, ValueError, TypeError:
        return None
    if not val.is_finite():
        return None
    return val


def _is_paper_account_breach(agent: Any, account_info: dict[str, Any]) -> bool:
    """Return True when the breached account belongs to paper trading (never fire live kill-switch)."""
    if account_info.get("is_paper") is True:
        return True
    exec_svc = getattr(agent, "execution_service", None)
    if bool(getattr(exec_svc, "dry_run", False)):
        return True
    settings = getattr(agent, "settings", None)
    return resolve_trading_mode(settings if isinstance(settings, dict) else None).is_paper


def _reconstruct_day_start_balance(balance_dec: Decimal, account_info: dict[str, Any]) -> Decimal:
    """Reconstruct mid-day boot starting balance when today's SSOT key is missing."""
    raw_realized = account_info.get("realized_daily_pnl")
    if raw_realized is None:
        raw_realized = account_info.get("daily_realized_pnl")
    realized_dec = _parse_finite_decimal(raw_realized)
    if realized_dec is not None:
        reconstructed = balance_dec - realized_dec
        if reconstructed > Decimal("0"):
            return reconstructed
    return balance_dec


def _compute_combined_drawdown_pct(
    balance_dec: Decimal,
    equity_dec: Decimal,
    effective_day_start_dec: Decimal,
) -> Decimal:
    """Compute max of pure floating MTM drawdown and cumulative realized+floating daily drawdown (%)."""
    floating_dd_dec = (
        ((balance_dec - equity_dec) / balance_dec) * Decimal("100")
        if balance_dec > Decimal("0") and equity_dec < balance_dec
        else Decimal("0")
    )
    total_daily_dd_dec = (
        ((effective_day_start_dec - equity_dec) / effective_day_start_dec) * Decimal("100")
        if effective_day_start_dec > Decimal("0") and equity_dec < effective_day_start_dec
        else Decimal("0")
    )
    return max(floating_dd_dec, total_daily_dd_dec)


async def _emit_integrity_breaker(agent: Any, reason: str, *, component: str = "MT5_Account_Integrity") -> None:
    bus = getattr(agent, "event_bus", None)
    if bus is None:
        return
    try:
        from monika.core.primitives.event_bus import CircuitBreakerEvent

        await bus.publish(
            CircuitBreakerEvent(
                component=component,
                reason=reason,
                is_active=True,
                cooldown_seconds=300,
            )
        )
    except Exception as cb_err:
        logger.debug("DrawdownMonitor CB emit skipped: %s", cb_err)


async def _fetch_account_info(agent: Any) -> Optional[dict[str, Any]]:
    exec_svc = agent.execution_service
    account_info = None
    if getattr(exec_svc, "broker_adapter", None):
        try:
            account_info = await exec_svc.broker_adapter.get_account_info()
        except Exception as exc:
            logger.debug("DrawdownMonitor broker_adapter equity probe skipped: %s", exc)
    if not account_info and getattr(exec_svc, "mt5", None):
        if await exec_svc.mt5.is_connected():
            account_info = await exec_svc.mt5.get_account_info()
    return account_info if isinstance(account_info, dict) else None


async def _trigger_breach_halt(
    agent: Any,
    account_info: dict[str, Any],
    reason: str,
    runtime_store: Any,
) -> None:
    """Route paper breaches strictly to paper-only halt; fire live kill-switch only for live accounts."""
    if _is_paper_account_breach(agent, account_info):
        logger.critical(
            "[DrawdownMonitor] PAPER breach — halting paper trading only (live kill-switch NOT fired): %s", reason
        )
        exec_svc = agent.execution_service
        halt_paper_fn = getattr(exec_svc, "halt_paper_trading", None)
        if callable(halt_paper_fn):
            halt_res = halt_paper_fn(reason=reason)
            if inspect.isawaitable(halt_res):
                await halt_res
        if runtime_store is not None:
            try:
                from monika.core.serialization import fast_json

                await runtime_store.upsert_system_config(
                    key="paper_trading_halted",
                    value=fast_json.dumps(
                        {"halted": True, "reason": reason, "updated_at": datetime.now(timezone.utc).isoformat()}
                    ),
                    commit_label="drawdown_monitor_paper_halt",
                )
            except Exception as exc:
                logger.warning("[DrawdownMonitor] Failed to persist paper_trading_halted flag: %s", exc)
        try:
            agent.paper_trading_halted = True
        except AttributeError as exc:
            logger.debug("[DrawdownMonitor] Could not set paper_trading_halted on agent: %s", exc)
        await _emit_integrity_breaker(agent, reason, component="Paper_Account_Drawdown")
        return
    await agent.execution_service.kill_switch(reason=reason)


async def _load_or_init_start_balance(
    runtime_store: Any,
    balance_key: str,
    balance_dec: Decimal,
    account_info: dict[str, Any],
) -> Decimal:
    """Read existing SSOT day-start balance or initialize it (reconstructing mid-day boot baseline if absent)."""
    existing_val: Optional[str] = None
    get_val_fn = getattr(runtime_store, "get_system_config_value", None)
    if callable(get_val_fn):
        raw_existing = get_val_fn(balance_key)
        resolved = await raw_existing if inspect.isawaitable(raw_existing) else raw_existing
        existing_val = str(resolved) if resolved is not None else None
    if existing_val is not None:
        parsed_existing = _parse_finite_decimal(existing_val)
        if parsed_existing is not None and parsed_existing > Decimal("0"):
            return parsed_existing
    default_start_dec = _reconstruct_day_start_balance(balance_dec, account_info)
    start_val = await runtime_store.get_or_init_system_config(
        key=balance_key,
        default_value=str(default_start_dec),
        commit_label="drawdown_monitor_start_balance",
    )
    parsed = _parse_finite_decimal(start_val)
    return parsed if parsed is not None else Decimal("0")


async def run_floating_drawdown_monitor(agent: Any) -> None:
    """
    Monitor combined realized + floating daily drawdown. Uses hysteresis (2 consecutive breaches)
    before halting paper trading (or triggering live kill switch for live accounts).
    """
    consecutive_breach_count = 0
    cached_start_balance_date: Optional[str] = None
    cached_start_balance_val: Optional[float] = None
    last_saved_balance: float = 0.0
    last_saved_equity: float = 0.0
    last_saved_date: Optional[str] = None
    last_saved_mono: float = 0.0
    last_degraded_warn_mono: float = 0.0

    if hasattr(agent, "_recovery_complete") and agent._recovery_complete:
        try:
            await asyncio.wait_for(agent._recovery_complete.wait(), timeout=180.0)
        except asyncio.TimeoutError:
            logger.debug("DrawdownMonitor waited 180s for recovery_complete; proceeding.")

    while not agent.shutdown_event.is_set():
        try:
            try:
                if agent.execution_service:
                    account_info = await _fetch_account_info(agent)
                    if account_info is None:
                        logger.debug(
                            "[DrawdownMonitor] Account info unavailable; preserving breach counter (%d).",
                            consecutive_breach_count,
                        )
                        continue
                    if account_info.get("terminal_connected") is False or account_info.get("account_mismatch"):
                        now_deg = time.monotonic()
                        reason = "MT5 terminal offline or account mismatch during balance probe"
                        if last_degraded_warn_mono == 0.0 or (now_deg - last_degraded_warn_mono) >= 300.0:
                            last_degraded_warn_mono = now_deg
                            logger.warning("[DrawdownMonitor] %s; holding failsafe without liquidation.", reason)
                        await _emit_integrity_breaker(agent, reason)
                        continue

                    balance_dec = _parse_finite_decimal(account_info.get("balance"))
                    equity_dec = _parse_finite_decimal(account_info.get("equity"))
                    if balance_dec is None or equity_dec is None:
                        logger.error(
                            "[DrawdownMonitor] Account balance or equity missing/invalid (balance=%s, equity=%s). Skipping cycle (fail-closed).",
                            account_info.get("balance"),
                            account_info.get("equity"),
                        )
                        continue
                    balance = float(balance_dec)
                    equity = float(equity_dec)
                    if balance_dec <= Decimal("0"):
                        now_deg = time.monotonic()
                        if last_degraded_warn_mono == 0.0 or (now_deg - last_degraded_warn_mono) >= 300.0:
                            last_degraded_warn_mono = now_deg
                            logger.error(
                                "[DrawdownMonitor] Non-positive account balance (%s). Skipping cycle (degraded telemetry).",
                                balance_dec,
                            )
                        await _emit_integrity_breaker(agent, f"Non-positive balance={balance_dec}")
                        continue

                    runtime_store: Any = None
                    starting_balance_dec = Decimal("0")
                    try:
                        from monika.core.container import resolve_port
                        from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

                        runtime_store = resolve_port("agent_runtime_store", AgentRuntimeStorePort)
                        now_utc = datetime.now(timezone.utc)
                        settings = getattr(agent, "settings", None)
                        trading_day_start = get_trading_day_start(
                            settings if isinstance(settings, dict) else None, now_utc
                        )
                        today_str = trading_day_start.strftime("%Y-%m-%d")
                        balance_key = f"mt5_balance_start_{today_str}"

                        if cached_start_balance_date == today_str and cached_start_balance_val is not None:
                            starting_balance = cached_start_balance_val
                            starting_balance_dec = Decimal(str(starting_balance))
                        else:
                            starting_balance_dec = await _load_or_init_start_balance(
                                runtime_store, balance_key, balance_dec, account_info
                            )
                            starting_balance = float(starting_balance_dec)
                            cached_start_balance_date = today_str
                            cached_start_balance_val = starting_balance

                        daily_pnl_dec = equity_dec - starting_balance_dec
                        daily_pnl_pct_dec = (
                            round((daily_pnl_dec / starting_balance_dec) * Decimal("100"), 4)
                            if starting_balance_dec > Decimal("0")
                            else Decimal("0")
                        )
                        real_state = {
                            "balance": balance,
                            "equity": equity,
                            "floating_pnl": equity - balance,
                            "floating_pnl_pct": round((equity - balance) / balance * 100, 4) if balance > 0 else 0,
                            "date": today_str,
                            "updated_at": now_utc.isoformat(),
                            "starting_balance": starting_balance,
                            "daily_pnl": float(daily_pnl_dec),
                            "daily_pnl_pct": float(daily_pnl_pct_dec),
                        }

                        now_mono = time.monotonic()
                        needs_save = (
                            last_saved_date != today_str
                            or abs(balance - last_saved_balance) > 0.01
                            or abs(equity - last_saved_equity) / (last_saved_equity or 1.0) >= 0.0005
                            or (now_mono - last_saved_mono) >= 900.0
                        )
                        if needs_save:
                            from monika.core.serialization import fast_json

                            await runtime_store.upsert_system_config(
                                key="mt5_real_risk_state",
                                value=fast_json.dumps(real_state),
                                commit_label="drawdown_monitor_risk_state",
                            )
                            last_saved_balance = balance
                            last_saved_equity = equity
                            last_saved_date = today_str
                            last_saved_mono = now_mono
                    except Exception as e:
                        logger.debug("Real risk state write failed (non-fatal): %s", e)

                    effective_day_start_dec = (
                        starting_balance_dec if starting_balance_dec > Decimal("0") else balance_dec
                    )

                    if equity_dec <= Decimal("0"):
                        consecutive_breach_count += 1
                        logger.critical(
                            "Account liquidation detected (balance: %s, equity: %s)! Breach count: %d/%d",
                            balance,
                            equity,
                            consecutive_breach_count,
                            BREACH_THRESHOLD,
                        )
                        if consecutive_breach_count >= BREACH_THRESHOLD:
                            await _trigger_breach_halt(
                                agent,
                                account_info,
                                f"Account balance/equity liquidated: balance={balance}, equity={equity}",
                                runtime_store,
                            )
                            consecutive_breach_count = 0
                    elif equity_dec < balance_dec or equity_dec < effective_day_start_dec:
                        drawdown_dec = _compute_combined_drawdown_pct(balance_dec, equity_dec, effective_day_start_dec)
                        drawdown_pct = float(drawdown_dec)
                        risk_cfg = (getattr(agent, "settings", None) or {}).get("trading", {}).get("risk", {})
                        raw_max_dd = risk_cfg.get("max_daily_drawdown_percent", 4.0)
                        max_dd = (
                            float(raw_max_dd) if math.isfinite(float(raw_max_dd)) and float(raw_max_dd) > 0 else 4.0
                        )
                        if drawdown_pct >= max_dd:
                            consecutive_breach_count += 1
                            logger.warning(
                                "Daily drawdown %.2f%% (realized+floating MTM) >= limit %.2f%%. Breach count: %d/%d",
                                drawdown_pct,
                                max_dd,
                                consecutive_breach_count,
                                BREACH_THRESHOLD,
                            )
                            if consecutive_breach_count >= BREACH_THRESHOLD:
                                logger.critical(
                                    "Daily drawdown %.2f%% confirmed over %d consecutive checks. Halting!",
                                    drawdown_pct,
                                    BREACH_THRESHOLD,
                                )
                                await _trigger_breach_halt(
                                    agent,
                                    account_info,
                                    f"Sustained daily drawdown exceeded limit: {drawdown_pct:.2f}% for {BREACH_THRESHOLD} consecutive checks",
                                    runtime_store,
                                )
                                consecutive_breach_count = 0
                        else:
                            if consecutive_breach_count > 0:
                                logger.info(
                                    "Daily drawdown recovered to %.2f%%. Resetting breach counter.",
                                    drawdown_pct,
                                )
                            consecutive_breach_count = 0
                    else:
                        consecutive_breach_count = 0
            except Exception as e:
                logger.error(
                    "Floating drawdown monitor error (preserving breach counter %d): %s", consecutive_breach_count, e
                )
        finally:
            try:
                await asyncio.wait_for(agent.shutdown_event.wait(), timeout=30)
            except asyncio.TimeoutError:
                logger.debug("DrawdownMonitor 30s sleep interval elapsed.")
