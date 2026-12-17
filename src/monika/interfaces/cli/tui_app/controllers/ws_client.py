# ==============================================================================
# File: interfaces/cli/tui_app/controllers/ws_client.py
# Description: WebSocket client controller with shared session & modal buffering
# ==============================================================================

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Dict, Optional

import aiohttp
from textual.widgets import RichLog

from monika.interfaces.cli.analysis_tree import AnalysisCycleTree
from monika.interfaces.cli.tui_app.widgets import LiveTickerBanner

logger = logging.getLogger("TradingAgent.TUI")


class TuiWsClient:
    """Manages /ws/live-feed lifecycle using a single reused ClientSession and exponential backoff."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._session: Optional[aiohttp.ClientSession] = None

    def safe_write_log(self, message: str, selector: str = "#activity_log") -> None:
        """Write to root-screen RichLog safely; buffer #activity_log lines while modal screens are open."""
        try:
            screen_stack = getattr(self.app, "screen_stack", None)
            target_screen = screen_stack[0] if screen_stack else self.app
            if screen_stack and len(screen_stack) > 1 and selector == "#activity_log":
                self.app.state_store.pending_log_buffer.append(message)
                return
            log_widget = target_screen.query_one(selector, RichLog)
            log_widget.write(message)
        except Exception:
            if selector == "#activity_log":
                self.app.state_store.pending_log_buffer.append(message)

    def flush_buffered_logs(self) -> None:
        """Flush buffered WS log events back into #activity_log once modals close."""
        buf = self.app.state_store.pending_log_buffer
        if not buf:
            return
        try:
            screen_stack = getattr(self.app, "screen_stack", None)
            if screen_stack and len(screen_stack) > 1:
                return
            target_screen = screen_stack[0] if screen_stack else self.app
            log_widget = target_screen.query_one("#activity_log", RichLog)
            while buf:
                log_widget.write(buf.popleft())
        except Exception as exc:
            logger.debug("TUI early activity buffer drain skipped: %s", exc)

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def run(self) -> None:
        """Connect to /ws/live-feed with exponential backoff and single session reuse."""
        if getattr(self.app, "standalone", False):
            self.app._ws_status = "[STANDALONE] Direct DB"
            self.app._refresh_status_bar()
            return

        from monika.interfaces.cli.context import resolve_api_headers

        ws_url = self.app.api_url.replace("http://", "ws://").replace("https://", "wss://") + "/ws/live-feed"
        ws_headers = resolve_api_headers(token=getattr(self.app, "api_key", None), api_url=self.app.api_url)
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(headers=ws_headers)

        backoff_s = 1.0
        auth_failures = 0
        try:
            while True:
                connected_confirmed = False
                close_code: Optional[int] = None
                try:
                    self.app._ws_status = "[WARNING] Connecting..."
                    self.app._refresh_status_bar()
                    async with self._session.ws_connect(ws_url, heartbeat=25.0) as ws:
                        async for msg in ws:
                            if msg.type == aiohttp.WSMsgType.TEXT:
                                if not connected_confirmed:
                                    connected_confirmed = True
                                    backoff_s = 1.0
                                    auth_failures = 0
                                    self.app._ws_status = "[ACTIVE] Live (WS)"
                                    self.app._refresh_status_bar()
                                    self.safe_write_log(
                                        f"[bold {self.app.theme_pack.profit}]\\[OK] WebSocket connected to live market stream.[/]"
                                    )
                                try:
                                    event = json.loads(msg.data)
                                    await self.handle_event(event)
                                except Exception as exc:
                                    logger.debug("TUI websocket frame handling skipped: %s", exc)
                            elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                                break
                        close_code = getattr(ws, "close_code", None)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.debug("[TUI WS] Connection error: %s", e)

                if close_code == 1008:
                    auth_failures += 1
                    self.app._ws_status = "[ERROR] Unauthorized (Polling)"
                    self.app._refresh_status_bar()
                    if auth_failures >= 5:
                        logger.warning(
                            "[TUI WS] Stopping WebSocket reconnect after %d auth rejections (1008).",
                            auth_failures,
                        )
                        return
                    await asyncio.sleep(max(backoff_s, 15.0))
                    backoff_s = min(30.0, backoff_s * 2.0)
                    continue

                self.app._ws_status = "[ERROR] Offline (Polling)"
                self.app._refresh_status_bar()
                await asyncio.sleep(backoff_s)
                backoff_s = min(30.0, backoff_s * 2.0)
        finally:
            await self.close()

    async def handle_event(self, event: Dict[str, Any]) -> None:
        """Dispatch inbound WebSocket event without crashing when modals are active."""
        etype = event.get("type", "")
        payload = event.get("payload", {})
        self.flush_buffered_logs()

        if etype == "tick":
            sym = payload.get("symbol")
            bid = payload.get("bid")
            if sym and bid is not None:
                self.app._quotes[sym] = float(bid)
                try:
                    ticker = self.app.query_one("#ticker", LiveTickerBanner)
                    ticker.update_status(
                        real_count=self.app.real_count,
                        paper_count=self.app.paper_count,
                        daily_pnl=self.app.daily_pnl,
                        pnl_pct=self.app.daily_pnl_pct,
                        vix=self.app.vix,
                        kill_switch=self.app.kill_switch,
                        system_paused=self.app.system_paused,
                        auto_execute=self.app.auto_execute,
                        quotes=self.app._quotes,
                        pnl_history=self.app._pnl_history,
                        vix_history=self.app._vix_history,
                        equity=self.app.equity,
                    )
                except Exception as exc:
                    logger.debug("TUI telemetry ticker widget update skipped: %s", exc)
        elif etype in (
            "order_state_change",
            "position_closed",
            "cycle_triggered",
            "risk_override_updated",
            "config_updated",
            "model_catalog_updated",
            "model_discovery_synced",
        ):
            await self.app.refresh_data()
        elif etype == "trade_approved":
            sym = payload.get("symbol", "ASSET")
            vol = payload.get("volume", 0.0)
            self.app.state_store.record_activity_id(f"ws_trade_{time.time()}")
            self.safe_write_log(f"[bold {self.app.theme_pack.profit}] Trade Approved:[/] {sym} {vol} lots.")
            await self.app.refresh_data()
        elif etype == "analysis_cycle_start":
            cycle_id = str(payload.get("cycle_id", "active"))
            sym = str(payload.get("symbol", "PORTFOLIO"))
            try:
                self.app.query_one("#cycle_tree", AnalysisCycleTree).start_cycle(cycle_id, sym)
                self.safe_write_log(
                    f"[bold {self.app.theme_pack.accent}]◉ ANALYSIS CYCLE #{cycle_id} INITIATED[/] — Symbol: {sym}",
                    selector="#analysis_detail_log",
                )
            except Exception as exc:
                logger.debug("TUI analysis cycle start log skipped: %s", exc)
        elif etype == "analysis_step_start":
            step = str(payload.get("step", ""))
            try:
                self.app.query_one("#cycle_tree", AnalysisCycleTree).update_step(step, status="running")
                self.safe_write_log(f"[cyan]▶ Executing Stage:[/] {step}...", selector="#analysis_detail_log")
            except Exception as exc:
                logger.debug("TUI analysis step start widget update skipped: %s", exc)
            if self.app.busy_buffer.steer_queue:
                next_steer = self.app.busy_buffer.pop_steer()
                if next_steer:
                    await self.app._dispatch_steer(next_steer, mode="steer")
                    self.app._refresh_status_bar()
        elif etype == "analysis_step_complete":
            step = str(payload.get("step", ""))
            dur_s = float(payload.get("duration_s", 0.0))
            if not dur_s and payload.get("duration_ms"):
                dur_s = float(payload.get("duration_ms")) / 1000.0
            inp = int(payload.get("input_tokens", 0) or 0)
            out = int(payload.get("output_tokens", 0) or 0)
            try:
                self.app.query_one("#cycle_tree", AnalysisCycleTree).update_step(
                    step,
                    status="completed",
                    duration_s=dur_s,
                    input_tokens=inp,
                    output_tokens=out,
                    token_history=payload.get("token_history"),
                )
                self.safe_write_log(
                    f"[green]\\[OK] Stage Completed:[/] {step} ({dur_s:.1f}s, ↑{inp} ↓{out} tokens)",
                    selector="#analysis_detail_log",
                )
            except Exception as exc:
                logger.debug("TUI analysis step finish log skipped: %s", exc)
            if self.app.busy_buffer.steer_queue:
                next_steer = self.app.busy_buffer.pop_steer()
                if next_steer:
                    await self.app._dispatch_steer(next_steer, mode="steer")
                    self.app._refresh_status_bar()
        elif etype == "analysis_cycle_complete":
            decision = str(payload.get("decision", "DONE"))
            details = str(payload.get("outcome_details", ""))
            try:
                self.app.query_one("#cycle_tree", AnalysisCycleTree).complete_cycle(
                    decision=decision, outcome_details=details
                )
                self.safe_write_log(
                    f"[bold green] CYCLE COMPLETED:[/] Decision = [bold]{decision}[/] ({details})",
                    selector="#analysis_detail_log",
                )
            except Exception as exc:
                logger.debug("TUI analysis completion log skipped: %s", exc)
            while self.app.busy_buffer.followup_queue:
                followup = self.app.busy_buffer.pop_followup()
                if followup:
                    await self.app._dispatch_steer(followup, mode="follow_up")
                self.app._refresh_status_bar()
