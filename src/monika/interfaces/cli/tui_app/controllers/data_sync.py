# ==============================================================================
# File: interfaces/cli/tui_app/controllers/data_sync.py
# Description: Data synchronization controller (API + standalone DB fallback)
# ==============================================================================

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import time
from typing import Any, Dict

import aiohttp
from textual.widgets import DataTable, RichLog

from monika.core.config.settings import load_settings
from monika.interfaces.cli.formatters import rich_escape_brackets
from monika.interfaces.cli.theme import get_theme
from monika.interfaces.cli.tui_app.controllers.table_updaters import (
    update_performance_table,
    update_positions_table,
    update_risk_table,
    update_signals_table,
)
from monika.interfaces.cli.tui_app.market_formatters import build_calendar_rows, build_market_rates_rows
from monika.interfaces.cli.tui_app.widgets import LiveTickerBanner, StatusBar

logger = logging.getLogger("TradingAgent.TUI")


class TuiDataSyncController:
    """Fetches telemetry from Dashboard REST or direct DB and updates TUI widgets."""

    def __init__(self, app: Any) -> None:
        self.app = app

    def schedule_refresh(self) -> None:
        if not self.app.is_running:
            return
        try:
            loop = asyncio.get_running_loop()
            if not loop.is_closed():
                self.app._track_task(asyncio.create_task(self.refresh_data()))
        except RuntimeError as exc:
            logger.debug("TUI initial refresh skipped outside running event loop: %s", exc)

    async def refresh_data(self) -> None:
        if self.app._refresh_lock.locked():
            return
        async with self.app._refresh_lock:
            try:
                data = await self.app._fetch_overview_data()
                self.update_ui_state(data)
            except Exception as e:
                logger.debug("[TUI] Error refreshing data: %s", e)

    async def fetch_overview_data(self) -> Dict[str, Any]:
        """Try Dashboard REST when connected; skip HTTP completely in standalone mode."""
        if not self.app.standalone:
            headers = {"X-API-Key": self.app.api_key} if self.app.api_key else {}
            try:
                timeout = aiohttp.ClientTimeout(total=3.0)
                async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:

                    async def _fetch_json(path: str, default: Any) -> tuple[int, Any]:
                        async with session.get(f"{self.app.api_url}{path}") as r:
                            return (r.status, await r.json()) if r.status == 200 else (r.status, default)

                    results = await asyncio.gather(
                        _fetch_json("/api/v1/overview", {}),
                        _fetch_json("/api/v1/positions?status=open", []),
                        _fetch_json("/api/v1/activity?limit=30", []),
                        _fetch_json("/api/v1/tokens/summary", {}),
                        _fetch_json("/api/v1/paper-trading", {}),
                        _fetch_json("/api/v1/signals/mt5?limit=20", []),
                        _fetch_json("/api/v1/risk/scorecard", []),
                        _fetch_json("/api/v1/market/yields", {}),
                        _fetch_json("/api/v1/market/fear-greed", {}),
                        _fetch_json("/api/v1/calendar/events?days_ahead=3&limit=25", []),
                        return_exceptions=True,
                    )
                    ov_r, pos_r = results[0], results[1]
                    if isinstance(ov_r, tuple) and ov_r[0] == 200 and isinstance(pos_r, tuple) and pos_r[0] == 200:

                        def _val(idx: int, fallback: Any) -> Any:
                            item = results[idx]
                            return item[1] if isinstance(item, tuple) else fallback

                        return {
                            "source": "api",
                            "overview": ov_r[1],
                            "positions": pos_r[1],
                            "activity": _val(2, []),
                            "tokens": _val(3, {}),
                            "performance": _val(4, {}),
                            "signals": _val(5, []),
                            "scorecard": _val(6, []),
                            "yields": _val(7, {}),
                            "fear_greed": _val(8, {}),
                            "calendar": _val(9, []),
                        }
            except Exception as exc:
                logger.debug("[TUI] Overview API fetch fallback to DB: %s", exc)

        return await self.app._fetch_data_from_db()

    async def fetch_data_from_db(self) -> Dict[str, Any]:
        from monika.application.services.cli_runtime_service import CliRuntimeService

        try:
            settings = await asyncio.to_thread(load_settings)
            return await CliRuntimeService.get_tui_db_snapshot(settings)
        except Exception as e:
            logger.debug("[TUI] DB fetch error: %s", e)
            return {"source": "db", "overview": {}, "positions": [], "activity": [], "tokens": {}, "signals": []}

    def update_ui_state(self, data: Dict[str, Any]) -> None:
        from monika.core import paths as core_paths

        ov = data.get("overview", {})
        positions = data.get("positions", [])
        activities = data.get("activity", [])
        tokens = data.get("tokens", {})
        if not hasattr(self.app, "_last_table_snapshots"):
            self.app._last_table_snapshots = {}

        disk_ks = (core_paths.get_data_dir() / "kill_switch.flag").exists()
        self.app.kill_switch = bool(ov.get("kill_switch", False)) or disk_ks
        self.app.system_paused = bool(ov.get("system_paused", False) or ov.get("trading_paused", False))
        self.app.auto_execute = bool(ov.get("auto_execute", False))
        self.app.daily_pnl = float(ov.get("daily_pnl", 0.0))
        self.app.daily_pnl_pct = ov.get("daily_pnl_pct")
        self.app.vix = ov.get("vix")
        eq_raw = next(
            (ov.get(k) for k in ("equity", "account_equity", "balance", "account_balance") if ov.get(k) is not None),
            None,
        )
        self.app.equity = float(eq_raw) if eq_raw is not None else None
        self.app._pnl_history = (self.app._pnl_history + [self.app.daily_pnl])[-40:]
        if self.app.vix is not None:
            self.app._vix_history = (self.app._vix_history + [float(self.app.vix)])[-40:]

        paper_count = sum(
            1 for p in positions if p.get("type") == "PAPER" or (p.get("type") != "REAL" and bool(p.get("is_paper")))
        )
        self.app.paper_count = paper_count
        self.app.real_count = len(positions) - paper_count

        self.app.query_one("#ticker", LiveTickerBanner).update_status(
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

        t = getattr(self.app, "theme_pack", None) or get_theme()
        update_positions_table(self.app, positions, t)
        self._update_activity_log(activities, t)
        self._update_tokens(tokens)
        update_performance_table(self.app, data, ov, t)
        update_signals_table(self.app, data.get("signals", []), t)
        update_risk_table(self.app, data, t)
        self._update_market_tables(data, t)
        self.refresh_status_bar()

    def _update_activity_log(self, activities: list[Dict[str, Any]], t: Any) -> None:
        activity_log = self.app.query_one("#activity_log", RichLog)
        for act in activities:
            act_id = act.get("id") or act.get("timestamp") or str(act)
            if not self.app.state_store.record_activity_id(act_id):
                continue
            ts_str = act.get("timestamp", "")
            ts_fmt = (
                ts_str.split("T")[1][:8]
                if (ts_str and "T" in ts_str)
                else datetime.now(timezone.utc).strftime("%H:%M:%S")
            )
            cat = str(act.get("category", "system")).lower()
            desc = rich_escape_brackets(str(act.get("description") or act.get("message") or ""))
            actor = rich_escape_brackets(str(act.get("actor", "agent")))
            prefix_map = {
                ("error", "critical"): f"[bold {t.loss}]\\[ FAILED ][/]",
                ("warn", "warning", "risk"): f"[bold {t.warning}]\\[ RISK ][/]",
                ("trade", "trading", "order"): f"[bold {t.profit}]\\[ EXECUTE ][/]",
                ("analysis", "debate"): f"[bold {t.accent}]\\[ ANALYSIS ][/]",
            }
            prefix = next((p for cats, p in prefix_map.items() if cat in cats), f"[dim {t.muted}]\\[ SYSTEM ][/]")
            activity_log.write(f"[dim {t.muted}]{ts_fmt}[/] {prefix} [bold {t.text}]{actor}:[/] {desc}")

    def _update_tokens(self, tokens: Dict[str, Any]) -> None:
        self.app._cached_tokens = int(tokens.get("total_cached_tokens", 0) or 0)
        self.app._input_tokens = int(tokens.get("total_input_tokens", 0) or 0)
        self.app._output_tokens = int(tokens.get("total_output_tokens", 0) or 0)
        self.app._cost_usd = float(tokens.get("total_cost_usd", 0.0) or 0.0)
        self.app._cache_hit_rate = (
            min(100.0, max(0.0, self.app._cached_tokens / float(self.app._input_tokens) * 100.0))
            if self.app._input_tokens > 0
            else 0.0
        )
        self.app._context_used = self.app._input_tokens + self.app._output_tokens
        try:
            from monika.application.services.cli_runtime_service import CliRuntimeService

            ctx_summary = tokens.get("context_tracker") or CliRuntimeService.get_context_tracker_summary()
            if ctx_summary and ctx_summary.get("used_tokens", 0) > 0:
                self.app._context_used = int(ctx_summary["used_tokens"])
                self.app._context_max = int(ctx_summary["max_context_window"])
                self.app._cache_hit_rate = float(ctx_summary["cache_hit_rate"])
        except Exception as exc:
            logger.debug("TUI context summary probe skipped: %s", exc)
        self.app._budget_tier = (
            "T3 (CRIT 20%)"
            if self.app._cost_usd > 5.0
            else ("T2 (WARN 50%)" if self.app._cost_usd > 3.0 else "T1 (FULL 100%)")
        )

    def _update_market_tables(self, data: Dict[str, Any], t: Any) -> None:
        try:
            m_rates = self.app.query_one("#market_rates_table", DataTable)
            yields_info = data.get("yields", {})
            fg_info = data.get("fear_greed", {})
            rates_snap = (
                yields_info.get("spread_2s10s"),
                yields_info.get("is_inverted"),
                fg_info.get("current_value"),
                tuple((y.get("tenor"), y.get("yield_percent")) for y in yields_info.get("treasury_yields", [])[:3]),
            )
            snaps = self.app._last_table_snapshots
            if (yields_info or fg_info) and not (
                snaps.get("market_rates_table") == rates_snap and m_rates.row_count > 0
            ):
                snaps["market_rates_table"] = rates_snap
                m_rates.clear()
                m_rates.add_rows(build_market_rates_rows(data, yields_info, fg_info, t))
        except Exception as m_err:
            logger.debug("[TUI] Market rates update error: %s", m_err)

        try:
            m_cal = self.app.query_one("#market_table", DataTable)
            cal_events = data.get("calendar", [])
            cal_snap = tuple((ev.get("event_time"), ev.get("currency"), ev.get("actual")) for ev in cal_events)
            snaps = self.app._last_table_snapshots
            if cal_events and not (snaps.get("market_table") == cal_snap and m_cal.row_count > 0):
                snaps["market_table"] = cal_snap
                m_cal.clear()
                m_cal.add_rows(build_calendar_rows(cal_events, t))
        except Exception as cal_err:
            logger.debug("[TUI] Calendar table update error: %s", cal_err)

    def refresh_status_bar(self) -> None:
        try:
            uptime_secs = int(time.time() - self.app._start_time)
            self.app.query_one("#status_bar", StatusBar).update_metrics(
                cached_tokens=self.app._cached_tokens,
                input_tokens=self.app._input_tokens,
                output_tokens=self.app._output_tokens,
                cost_usd=self.app._cost_usd,
                uptime_seconds=uptime_secs,
                ws_status=self.app._ws_status,
                context_used=self.app._context_used,
                context_max=self.app._context_max,
                cache_hit_rate=self.app._cache_hit_rate,
                busy_status=self.app.busy_buffer.status_text,
                budget_tier=getattr(self.app, "_budget_tier", "T1 (100%)"),
                terminal_width=getattr(self.app, "terminal_width", 100),
            )
        except Exception as exc:
            logger.debug("TUI status bar render skipped: %s", exc)
