"""
File: src/monika/application/agent/monitors/margin_monitor.py
Margin level watcher and threshold alerting monitor (MarginGuardian).
"""

from __future__ import annotations

import asyncio
import logging
import math
from typing import Any, Optional

from monika.core.container import resolve_port
from monika.domain.ports.notification_port import NotificationPort
from monika.domain.ports.notifier import NotifierPort


def AgentNotifier() -> NotifierPort:
    """Resolve a fresh notifier via canonical NotificationPort (preserves test patch seam)."""
    return resolve_port("notification_port", NotificationPort).create_notifier()


logger = logging.getLogger("TradingAgent.MarginMonitor")


async def run_margin_monitor(agent: Any, alert_threshold_pct: float = 200.0, poll_interval: float = 30.0) -> None:
    """
    Monitors account margin level periodically.
    Emits warning notifications via AgentNotifier when margin level falls below alert threshold.
    """
    notifier = AgentNotifier()
    last_alert_time: Optional[float] = None
    ALERT_COOLDOWN_SECONDS: float = 300.0  # Alert max once every 5 minutes

    if hasattr(agent, "_recovery_complete") and agent._recovery_complete:
        try:
            await asyncio.wait_for(agent._recovery_complete.wait(), timeout=180.0)
        except asyncio.TimeoutError:
            logger.debug("MarginMonitor waited 180s for recovery_complete; proceeding.")

    logger.info(f"[MarginGuardian] Started monitoring margin level (Threshold: {alert_threshold_pct}%).")

    while not agent.shutdown_event.is_set():
        try:
            try:
                from monika.application.scheduler.position_state_cache import get_position_state_cache

                cache = get_position_state_cache()
                if cache.is_fresh() and not cache.has_any_open_positions:
                    continue

                account_info: Optional[dict] = None
                if getattr(agent, "execution_service", None):
                    if getattr(agent.execution_service, "broker_adapter", None):
                        try:
                            account_info = await agent.execution_service.broker_adapter.get_account_info()
                        except Exception as exc:
                            logger.debug("MarginMonitor broker_adapter equity probe skipped: %s", exc)
                    if not account_info and getattr(agent.execution_service, "mt5", None):
                        try:
                            if await agent.execution_service.mt5.is_connected():
                                account_info = await agent.execution_service.mt5.get_account_info()
                        except Exception as exc:
                            logger.debug("MarginMonitor MT5 equity probe skipped: %s", exc)

                if account_info:
                    if account_info.get("terminal_connected") is False or account_info.get("account_mismatch"):
                        logger.debug("[MarginGuardian] Skipping margin check while MT5 terminal degraded/mismatched.")
                        continue
                    margin_level = account_info.get("margin_level")
                    margin = account_info.get("margin", 0.0)
                    equity = account_info.get("equity", 0.0)

                    try:
                        margin_f = float(margin or 0.0)
                        equity_f = float(equity or 0.0)
                    except ValueError, TypeError:
                        margin_f = 0.0
                        equity_f = 0.0

                    if margin_level is not None and math.isfinite(margin_f) and margin_f > 0:
                        try:
                            ml_val = float(margin_level)
                        except ValueError, TypeError:
                            ml_val = float("nan")
                        is_invalid_or_zero = (
                            (not math.isfinite(ml_val)) or ml_val <= 0 or (not math.isfinite(equity_f)) or equity_f <= 0
                        )
                        if is_invalid_or_zero or ml_val < alert_threshold_pct:
                            now_ts = asyncio.get_event_loop().time()
                            if last_alert_time is None or now_ts - last_alert_time >= ALERT_COOLDOWN_SECONDS:
                                last_alert_time = now_ts
                                msg = (
                                    "<b>● CRITICAL · MARGIN LEVEL ALERT (MarginGuardian)</b>\n\n"
                                    f"Account margin level is critical: <code>{ml_val:.1f}%</code> "
                                    f"(below <code>{alert_threshold_pct:.0f}%</code> threshold).\n"
                                    f"• <b>Equity:</b> <code>${equity_f:,.2f}</code>\n"
                                    f"• <b>Used Margin:</b> <code>${margin_f:,.2f}</code>\n\n"
                                    "<i>Action: Reduce open exposure or deposit margin immediately to prevent stop-out.</i>"
                                )
                                logger.warning(
                                    f"[MarginGuardian] Critical margin level: {ml_val:.1f}% (< {alert_threshold_pct}%)"
                                )
                                try:
                                    await notifier.send_warning(msg)
                                except Exception as notif_err:
                                    logger.debug(f"[MarginGuardian] Failed sending notifier warning: {notif_err}")

            except Exception as e:
                logger.debug(f"[MarginGuardian] Error checking margin level: {e}")
        finally:
            try:
                await asyncio.wait_for(agent.shutdown_event.wait(), timeout=poll_interval)
            except asyncio.TimeoutError:
                logger.debug("MarginMonitor poll interval elapsed.")
