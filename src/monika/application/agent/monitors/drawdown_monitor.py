"""
File: src/monika/application/agent/monitors/drawdown_monitor.py
Floating drawdown monitoring with hysteresis and auto-kill-switch.
"""

import asyncio
from decimal import Decimal
import logging
import time
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger("TradingAgent.DrawdownMonitor")


async def run_floating_drawdown_monitor(agent: Any) -> None:
    """
    Monitor floating drawdown. Uses hysteresis (2 consecutive breaches)
    before triggering kill switch to avoid false positives from price spikes.
    """
    consecutive_breach_count = 0
    BREACH_THRESHOLD = 2
    cached_start_balance_date: Optional[str] = None
    cached_start_balance_val: Optional[float] = None
    last_saved_balance: float = 0.0
    last_saved_equity: float = 0.0
    last_saved_date: Optional[str] = None
    last_saved_mono: float = 0.0
    last_degraded_warn_mono: float = 0.0

    async def _emit_integrity_breaker(reason: str) -> None:
        bus = getattr(agent, "event_bus", None)
        if bus is None:
            return
        try:
            from monika.core.primitives.event_bus import CircuitBreakerEvent

            await bus.publish(
                CircuitBreakerEvent(
                    component="MT5_Account_Integrity",
                    reason=reason,
                    is_active=True,
                    cooldown_seconds=300,
                )
            )
        except Exception as cb_err:
            logger.debug("DrawdownMonitor CB emit skipped: %s", cb_err)

    if hasattr(agent, "_recovery_complete") and agent._recovery_complete:
        try:
            await asyncio.wait_for(agent._recovery_complete.wait(), timeout=180.0)
        except asyncio.TimeoutError:
            logger.debug("DrawdownMonitor waited 180s for recovery_complete; proceeding.")

    while not agent.shutdown_event.is_set():
        try:
            try:
                if agent.execution_service:
                    account_info = None
                    if getattr(agent.execution_service, "broker_adapter", None):
                        try:
                            account_info = await agent.execution_service.broker_adapter.get_account_info()
                        except Exception as exc:
                            logger.debug("DrawdownMonitor broker_adapter equity probe skipped: %s", exc)
                    if not account_info and getattr(agent.execution_service, "mt5", None):
                        if await agent.execution_service.mt5.is_connected():
                            account_info = await agent.execution_service.mt5.get_account_info()
                    if account_info:
                        if account_info.get("terminal_connected") is False or account_info.get("account_mismatch"):
                            consecutive_breach_count = 0
                            now_deg = time.monotonic()
                            reason = "MT5 terminal offline or account mismatch during balance probe"
                            if last_degraded_warn_mono == 0.0 or (now_deg - last_degraded_warn_mono) >= 300.0:
                                last_degraded_warn_mono = now_deg
                                logger.warning("[DrawdownMonitor] %s; holding failsafe without liquidation.", reason)
                            await _emit_integrity_breaker(reason)
                            continue
                        raw_balance = account_info.get("balance")
                        raw_equity = account_info.get("equity")
                        if raw_balance is None or raw_equity is None:
                            logger.error(
                                f"[DrawdownMonitor] Account balance or equity missing (balance={raw_balance}, equity={raw_equity}). Skipping cycle (fail-closed)."
                            )
                            continue
                        try:
                            balance_dec = Decimal(str(raw_balance))
                            equity_dec = Decimal(str(raw_equity))
                            balance = float(balance_dec)
                            equity = float(equity_dec)
                        except (ValueError, TypeError, ArithmeticError) as conv_err:
                            logger.error(f"[DrawdownMonitor] Unparseable account numbers: {conv_err}. Skipping cycle.")
                            continue
                        if balance_dec <= Decimal("0"):
                            consecutive_breach_count = 0
                            now_deg = time.monotonic()
                            if last_degraded_warn_mono == 0.0 or (now_deg - last_degraded_warn_mono) >= 300.0:
                                last_degraded_warn_mono = now_deg
                                logger.error(
                                    f"[DrawdownMonitor] Non-positive account balance ({balance_dec}). Skipping cycle (degraded telemetry)."
                                )
                            await _emit_integrity_breaker(f"Non-positive balance={balance_dec}")
                            continue
                        try:
                            from monika.core.container import resolve_port
                            from monika.domain.ports.agent_runtime_store_port import AgentRuntimeStorePort

                            runtime_store = resolve_port("agent_runtime_store", AgentRuntimeStorePort)
                            now_utc = datetime.now(timezone.utc)
                            today_str = now_utc.strftime("%Y-%m-%d")
                            balance_key = f"mt5_balance_start_{today_str}"

                            if cached_start_balance_date == today_str and cached_start_balance_val is not None:
                                starting_balance = cached_start_balance_val
                                starting_balance_dec = Decimal(str(starting_balance))
                            else:
                                start_val = await runtime_store.get_or_init_system_config(
                                    key=balance_key,
                                    default_value=str(balance_dec),
                                    commit_label="drawdown_monitor_start_balance",
                                )
                                starting_balance_dec = Decimal(str(start_val))
                                starting_balance = float(starting_balance_dec)
                                cached_start_balance_date = today_str
                                cached_start_balance_val = starting_balance

                            daily_pnl_dec = equity_dec - starting_balance_dec
                            daily_pnl_pct_dec = (
                                round((daily_pnl_dec / starting_balance_dec) * Decimal("100"), 4)
                                if starting_balance_dec > Decimal("0")
                                else Decimal("0")
                            )
                            daily_pnl = float(daily_pnl_dec)
                            daily_pnl_pct = float(daily_pnl_pct_dec)
                            real_state = {
                                "balance": balance,
                                "equity": equity,
                                "floating_pnl": equity - balance,
                                "floating_pnl_pct": round((equity - balance) / balance * 100, 4) if balance > 0 else 0,
                                "date": today_str,
                                "updated_at": now_utc.isoformat(),
                                "starting_balance": starting_balance,
                                "daily_pnl": daily_pnl,
                                "daily_pnl_pct": daily_pnl_pct,
                            }

                            now_mono = time.monotonic()
                            needs_save = False
                            if last_saved_date != today_str:
                                needs_save = True
                            elif abs(balance - last_saved_balance) > 0.01:
                                needs_save = True
                            elif abs(equity - last_saved_equity) / (last_saved_equity or 1.0) >= 0.0005:
                                needs_save = True
                            elif (now_mono - last_saved_mono) >= 900.0:
                                needs_save = True

                            if needs_save:
                                from monika.core.serialization import fast_json

                                state_key = "mt5_real_risk_state"
                                state_json = fast_json.dumps(real_state)
                                await runtime_store.upsert_system_config(
                                    key=state_key,
                                    value=state_json,
                                    commit_label="drawdown_monitor_risk_state",
                                )
                                last_saved_balance = balance
                                last_saved_equity = equity
                                last_saved_date = today_str
                                last_saved_mono = now_mono
                        except Exception as e:
                            logger.debug(f"Real risk state write failed (non-fatal): {e}")

                        # Drawdown check with hysteresis
                        if balance <= 0 or equity <= 0:
                            consecutive_breach_count += 1
                            logger.critical(
                                f"Account liquidation detected (balance: {balance}, equity: {equity})! "
                                f"Breach count: {consecutive_breach_count}/{BREACH_THRESHOLD}"
                            )
                            if consecutive_breach_count >= BREACH_THRESHOLD:
                                await agent.execution_service.kill_switch(
                                    reason=f"Account balance/equity liquidated: balance={balance}, equity={equity}"
                                )
                                consecutive_breach_count = 0
                        elif equity < balance and balance > 0:
                            drawdown_pct = (balance - equity) / balance * 100
                            risk_cfg = agent.settings.get("trading", {}).get("risk", {})
                            max_dd = risk_cfg.get("max_daily_drawdown_percent", 4.0)
                            if drawdown_pct >= max_dd:
                                consecutive_breach_count += 1
                                logger.warning(
                                    f"Floating drawdown {drawdown_pct:.2f}% >= limit {max_dd}%. "
                                    f"Breach count: {consecutive_breach_count}/{BREACH_THRESHOLD}"
                                )
                                if consecutive_breach_count >= BREACH_THRESHOLD:
                                    logger.critical(
                                        f"Floating drawdown {drawdown_pct:.2f}% confirmed over "
                                        f"{BREACH_THRESHOLD} consecutive checks. Triggering KILL SWITCH!"
                                    )
                                    await agent.execution_service.kill_switch(
                                        reason=f"Sustained floating drawdown exceeded limit: {drawdown_pct:.2f}% for {BREACH_THRESHOLD} consecutive minutes"
                                    )
                                    consecutive_breach_count = 0
                            else:
                                if consecutive_breach_count > 0:
                                    logger.info(
                                        f"Floating drawdown recovered to {drawdown_pct:.2f}%. Resetting breach counter."
                                    )
                                consecutive_breach_count = 0
                        else:
                            consecutive_breach_count = 0
                    else:
                        consecutive_breach_count = 0
            except Exception as e:
                logger.error(f"Floating drawdown monitor error: {e}")
                consecutive_breach_count = 0
        finally:
            try:
                await asyncio.wait_for(agent.shutdown_event.wait(), timeout=30)
            except asyncio.TimeoutError:
                logger.debug("DrawdownMonitor 30s sleep interval elapsed.")
