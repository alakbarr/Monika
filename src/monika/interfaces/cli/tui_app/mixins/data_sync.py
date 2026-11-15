# ==============================================================================
# File: interfaces/cli/tui_app/mixins/data_sync.py
# Description: Data ingestion, DB query fallback, and UI state sync mixin
# ==============================================================================

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any, Dict

import aiohttp
from rich.text import Text
from textual.coordinate import Coordinate
from textual.widgets import DataTable, RichLog, Static

from monika.core.config.risk_defaults import DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT
from monika.core.config.settings import load_settings
from monika.interfaces.cli.formatters import (
    fmt_lots,
    fmt_price,
    fmt_side,
    fmt_usd,
    glyph,
    rich_escape_brackets,
)
from monika.interfaces.cli.sparklines import braille_sparkline
from monika.interfaces.cli.theme import get_theme
from monika.interfaces.cli.tui_app.base import _TuiMixinBase
from monika.interfaces.cli.tui_app.constants import DETERMINISTIC_RISK_CHECKS
from monika.interfaces.cli.tui_app.widgets import LiveTickerBanner, StatusBar

logger = logging.getLogger("TradingAgent.TUI")


class DataSyncMixin(_TuiMixinBase):
    """Mixin handling background polling, DB fallback queries, and UI widgets state sync."""

    def _scheduled_refresh(self) -> None:
        if self.is_running:
            try:
                loop = asyncio.get_running_loop()
                if not loop.is_closed():
                    task = asyncio.create_task(self.refresh_data())
                    if hasattr(self, "_background_tasks"):
                        self._background_tasks.add(task)
                        task.add_done_callback(self._background_tasks.discard)
            except RuntimeError:
                pass

    async def refresh_data(self) -> None:
        """Fetch system data, positions, activity, and update all dashboard panels."""
        if self._refresh_lock.locked():
            return
        async with self._refresh_lock:
            try:
                data = await self._fetch_overview_data()
                self._update_ui_state(data)
            except Exception as e:
                logger.debug(f"[TUI] Error refreshing data: {e}")

    async def _fetch_overview_data(self) -> Dict[str, Any]:
        """Try fetching data via Dashboard API; fallback to direct DB if API unavailable."""
        headers = {}
        if self.api_key:
            headers["X-API-Key"] = self.api_key

        # Try API first
        if not self.standalone:
            try:
                timeout = aiohttp.ClientTimeout(total=2.0)
                async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
                    overview_res = await session.get(f"{self.api_url}/api/v1/overview")
                    positions_res = await session.get(f"{self.api_url}/api/v1/positions?status=open")
                    activity_res = await session.get(f"{self.api_url}/api/v1/activity?limit=30")
                    tokens_res = await session.get(f"{self.api_url}/api/v1/tokens/summary")
                    perf_res = await session.get(f"{self.api_url}/api/v1/paper-trading")
                    signals_res = await session.get(f"{self.api_url}/api/v1/signals/mt5?limit=20")
                    scorecard_res = await session.get(f"{self.api_url}/api/v1/risk/scorecard")
                    yields_res = await session.get(f"{self.api_url}/api/v1/market/yields")
                    fg_res = await session.get(f"{self.api_url}/api/v1/market/fear-greed")
                    calendar_res = await session.get(f"{self.api_url}/api/v1/calendar/events?days_ahead=3&limit=25")

                    if overview_res.status == 200 and positions_res.status == 200:
                        ov = await overview_res.json()
                        pos = await positions_res.json()
                        act = await activity_res.json() if activity_res.status == 200 else []
                        tok = await tokens_res.json() if tokens_res.status == 200 else {}
                        perf = await perf_res.json() if perf_res.status == 200 else {}
                        sig = await signals_res.json() if signals_res.status == 200 else []
                        sc = await scorecard_res.json() if scorecard_res.status == 200 else []
                        yd = await yields_res.json() if yields_res.status == 200 else {}
                        fg = await fg_res.json() if fg_res.status == 200 else {}
                        cal = await calendar_res.json() if calendar_res.status == 200 else []
                        return {
                            "source": "api",
                            "overview": ov,
                            "positions": pos,
                            "activity": act,
                            "tokens": tok,
                            "performance": perf,
                            "signals": sig,
                            "scorecard": sc,
                            "yields": yd,
                            "fear_greed": fg,
                            "calendar": cal,
                        }
            except Exception:
                pass

        # Fallback to direct DB query
        return await self._fetch_data_from_db()

    async def _fetch_data_from_db(self) -> Dict[str, Any]:
        """Query PostgreSQL directly for positions, configs, activity logs, and tokens."""
        from sqlalchemy import desc, func, select

        from monika.infrastructure.database.db import get_session
        from monika.infrastructure.database.models import (
            ActivityLog,
            AssetAnalysis,
            PaperTradeRecord,
            Position,
            RiskState,
            SystemConfig,
            TokenUsageLog,
            VIXData,
        )

        res_data: Dict[str, Any] = {
            "source": "db",
            "overview": {},
            "positions": [],
            "activity": [],
            "tokens": {},
            "signals": [],
        }

        try:
            async with get_session() as session:
                # 1. Configs
                cfgs = (await session.execute(select(SystemConfig))).scalars().all()
                cfg_map = {c.key: c.value for c in cfgs}

                # 2. Positions
                real_pos = (await session.execute(select(Position).where(Position.status == "open"))).scalars().all()
                paper_pos = (
                    (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "open")))
                    .scalars()
                    .all()
                )

                all_positions = [
                    {
                        "id": p.id,
                        "type": "REAL",
                        "symbol": p.symbol,
                        "direction": p.direction,
                        "volume": p.volume,
                        "entry_price": p.entry_price,
                        "sl": p.sl,
                        "tp": p.tp,
                        "pnl": round(p.pnl, 2) if p.pnl is not None else 0.0,
                    }
                    for p in real_pos
                ] + [
                    {
                        "id": p.id,
                        "type": "PAPER",
                        "symbol": p.symbol,
                        "direction": p.direction,
                        "volume": getattr(p, "lots", 0.01),
                        "entry_price": p.entry_price,
                        "sl": p.stop_loss,
                        "tp": p.take_profit,
                        "pnl": round(getattr(p, "pnl", 0.0), 2),
                    }
                    for p in paper_pos
                ]
                res_data["positions"] = all_positions

                # 3. Risk & PnL
                today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
                risk = (
                    await session.execute(
                        select(RiskState).where(RiskState.date >= today_start).order_by(RiskState.date.desc()).limit(1)
                    )
                ).scalar_one_or_none()
                daily_pnl = round(risk.daily_pnl, 2) if risk else 0.0

                # 4. VIX
                vix_row = (
                    await session.execute(select(VIXData).order_by(VIXData.date.desc()).limit(1))
                ).scalar_one_or_none()
                vix_val = vix_row.close if vix_row else None

                # 5. Activity logs
                logs = (
                    (await session.execute(select(ActivityLog).order_by(ActivityLog.timestamp.desc()).limit(30)))
                    .scalars()
                    .all()
                )
                res_data["activity"] = [
                    {
                        "id": l.id,
                        "timestamp": l.timestamp.isoformat() if l.timestamp else None,
                        "category": l.category,
                        "description": l.description,
                        "actor": l.actor,
                    }
                    for l in reversed(logs)
                ]

                # 6. Tokens
                tok_row = (
                    await session.execute(
                        select(
                            func.sum(TokenUsageLog.cached_tokens).label("cached"),
                            func.sum(TokenUsageLog.input_tokens).label("inp"),
                            func.sum(TokenUsageLog.output_tokens).label("out"),
                            func.sum(TokenUsageLog.cost_estimate).label("cost"),
                        )
                    )
                ).first()

                res_data["overview"] = {
                    "kill_switch": str(cfg_map.get("kill_switch", "false")).lower() == "true",
                    "system_paused": str(cfg_map.get("system_paused", "false")).lower() == "true",
                    "auto_execute": str(cfg_map.get("auto_execute", "false")).lower() == "true",
                    "open_real_positions": len(real_pos),
                    "open_paper_positions": len(paper_pos),
                    "daily_pnl": daily_pnl,
                    "daily_pnl_pct": 0.0,
                    "vix": vix_val,
                }
                res_data["tokens"] = {
                    "total_cached_tokens": (tok_row.cached or 0) if tok_row else 0,
                    "total_input_tokens": (tok_row.inp or 0) if tok_row else 0,
                    "total_output_tokens": (tok_row.out or 0) if tok_row else 0,
                    "total_cost_usd": float((tok_row.cost or 0.0)) if tok_row else 0.0,
                }

                # 7. Performance metrics from closed trades
                closed_trades = (
                    (await session.execute(select(PaperTradeRecord).where(PaperTradeRecord.status == "closed")))
                    .scalars()
                    .all()
                )
                total_trades = len(closed_trades)
                wins = sum(1 for t in closed_trades if (t.pnl_pct or 0.0) > 0 or t.exit_reason == "tp_hit")
                win_rate = (wins / total_trades * 100.0) if total_trades > 0 else 0.0
                gross_profit = sum((t.pnl_pct or 0.0) for t in closed_trades if (t.pnl_pct or 0.0) > 0)
                gross_loss = abs(sum((t.pnl_pct or 0.0) for t in closed_trades if (t.pnl_pct or 0.0) < 0))
                profit_factor = (
                    (gross_profit / gross_loss) if gross_loss > 0 else (gross_profit if gross_profit > 0 else 0.0)
                )

                recent_closed_desc = sorted(
                    closed_trades,
                    key=lambda x: x.closed_at or datetime.min.replace(tzinfo=timezone.utc),
                    reverse=True,
                )
                consec_losses = 0
                for t in recent_closed_desc:
                    if (t.pnl_pct or 0.0) < 0 or t.exit_reason == "sl_hit":
                        consec_losses += 1
                    else:
                        break

                res_data["performance"] = {
                    "total_trades": total_trades,
                    "win_rate": round(win_rate, 1),
                    "profit_factor": round(profit_factor, 2),
                    "consecutive_losses": consec_losses,
                }

                # 8. Signals from recent analyses
                analyses = (
                    (await session.execute(select(AssetAnalysis).order_by(AssetAnalysis.generated_at.desc()).limit(20)))
                    .scalars()
                    .all()
                )
                res_data["signals"] = [
                    {
                        "id": a.id,
                        "symbol": a.symbol,
                        "direction": getattr(a, "direction", "HOLD") or "HOLD",
                        "confidence": getattr(a, "confidence", 0.0) or 0.0,
                        "entry": getattr(a, "entry_price", None),
                        "sl": getattr(a, "stop_loss", None),
                        "tp": getattr(a, "take_profit", None),
                        "status": getattr(a, "status", "analyzed") or "analyzed",
                        "timestamp": a.generated_at.strftime("%H:%M:%S") if getattr(a, "generated_at", None) else "—",
                    }
                    for a in analyses
                ]

                # 9. Deterministic Risk Gate Scorecard
                try:
                    from monika.domain.risk.risk_gate import RiskGate

                    cfg = load_settings()
                    gate = RiskGate(cfg)
                    res_data["scorecard"] = await gate.get_current_scorecard(session)
                except Exception as sc_err:
                    logger.debug(f"[TUI] Scorecard DB fetch note: {sc_err}")
                    res_data["scorecard"] = []

                # 10. Economic Calendar
                try:
                    from datetime import timedelta

                    from monika.infrastructure.database.models import EconomicCalendar

                    now_utc = datetime.now(timezone.utc)
                    cal_q = (
                        select(EconomicCalendar)
                        .where(
                            EconomicCalendar.event_time >= now_utc - timedelta(hours=6),
                            EconomicCalendar.event_time <= now_utc + timedelta(days=3),
                        )
                        .order_by(EconomicCalendar.event_time.asc())
                        .limit(25)
                    )
                    cal_rows = (await session.execute(cal_q)).scalars().all()
                    res_data["calendar"] = [
                        {
                            "event_time": c.event_time.isoformat() if c.event_time else "",
                            "currency": c.currency or "USD",
                            "event_name": c.event_name or "",
                            "impact": (c.impact or "MEDIUM").upper(),
                            "forecast": c.forecast or "—",
                            "actual": c.actual or "—",
                        }
                        for c in cal_rows
                    ]
                except Exception as cal_err:
                    logger.debug(f"[TUI] Calendar DB fetch note: {cal_err}")
                    res_data["calendar"] = []
        except Exception as e:
            logger.debug(f"[TUI] DB fetch error: {e}")

        return res_data

    def _update_ui_state(self, data: Dict[str, Any]) -> None:
        """Distribute fetched data to DataTable, ActivityFeed, Banner, and Footer."""
        ov = data.get("overview", {})
        positions = data.get("positions", [])
        activities = data.get("activity", [])
        tokens = data.get("tokens", {})

        # Snapshot cache initialization (UX-074)
        if not hasattr(self, "_last_table_snapshots"):
            self._last_table_snapshots: dict[str, Any] = {}

        # 1. State properties
        self.kill_switch = bool(ov.get("kill_switch", False))
        self.system_paused = bool(ov.get("system_paused", False))
        self.auto_execute = bool(ov.get("auto_execute", False))
        self.daily_pnl = float(ov.get("daily_pnl", 0.0))
        self.daily_pnl_pct = ov.get("daily_pnl_pct")
        self.vix = ov.get("vix")
        eq_raw = ov.get("equity") if ov.get("equity") is not None else ov.get("balance")
        self.equity = float(eq_raw) if eq_raw is not None else None

        # Track history for sparklines
        self._pnl_history = (self._pnl_history + [self.daily_pnl])[-40:]
        if self.vix is not None:
            self._vix_history = (self._vix_history + [float(self.vix)])[-40:]

        real_count = sum(1 for p in positions if p.get("type") == "REAL" or "mt5_ticket" in p)
        paper_count = sum(1 for p in positions if p.get("type") == "PAPER")
        self.real_count = real_count
        self.paper_count = paper_count

        # 2. Update Ticker Banner (UX-031)
        ticker = self.query_one("#ticker", LiveTickerBanner)
        ticker.update_status(
            real_count=real_count,
            paper_count=paper_count,
            daily_pnl=self.daily_pnl,
            pnl_pct=self.daily_pnl_pct,
            vix=self.vix,
            kill_switch=self.kill_switch,
            system_paused=self.system_paused,
            auto_execute=self.auto_execute,
            quotes=self._quotes,
            pnl_history=self._pnl_history,
            vix_history=self._vix_history,
            equity=self.equity,
        )

        # 3. Update Positions DataTable (TUI-04: threshold < 130, UX-076: fmt_side, UX-083: fmt_usd)
        table = self.query_one("#positions_table", DataTable)
        term_w = getattr(self, "terminal_width", 100)
        positions_narrow = term_w < 130
        if getattr(self, "_positions_narrow_mode", None) != positions_narrow:
            self._positions_narrow_mode = positions_narrow
            table.clear(columns=True)
            if positions_narrow:
                table.add_columns("Symbol", "Side", "Lots", "Entry", "PnL")
            else:
                table.add_columns("ID", "Type", "Symbol", "Side", "Lots", "Entry", "SL", "TP", "PnL")

        current_row_map = {(k.value if hasattr(k, "value") else str(k)): k for k in table.rows.keys()}
        new_keys = set(str(p.get("id", "N/A")) for p in positions)

        # Remove positions that have closed
        for old_id, row_key in list(current_row_map.items()):
            if old_id not in new_keys:
                try:
                    table.remove_row(row_key)
                except Exception:
                    pass

        t = getattr(self, "theme_pack", None) or get_theme()
        col_keys = list(table.columns.keys())
        for p in positions:
            pos_id = str(p.get("id", "N/A"))
            pos_type = p.get("type", "REAL" if "mt5_ticket" in p else "PAPER")
            sym = str(p.get("symbol", "N/A"))
            dir_raw = str(p.get("direction") or p.get("side") or "BUY")
            dir_text = fmt_side(dir_raw)
            dir_color = t.profit if ("BUY" in dir_text or "LONG" in dir_text) else t.loss
            dir_styled = Text(dir_text, style=f"bold {dir_color}")

            vol_cell = Text(fmt_lots(p.get("volume") or p.get("lots") or 0.01), justify="right")
            entry_cell = Text(fmt_price(p.get("entry_price") or 0.0, sym), justify="right")
            sl_val = p.get("sl") or p.get("stop_loss")
            sl_cell = Text(fmt_price(sl_val, sym) if sl_val else "-", justify="right")
            tp_val = p.get("tp") or p.get("take_profit")
            tp_cell = Text(fmt_price(tp_val, sym) if tp_val else "-", justify="right")
            pnl_val = float(p.get("pnl") or 0.0)
            pnl_styled = Text(
                fmt_usd(pnl_val, signed=True),
                style=f"bold {t.profit if pnl_val >= 0 else t.loss}",
                justify="right",
            )

            if positions_narrow:
                row_vals = [sym, dir_styled, vol_cell, entry_cell, pnl_styled]
            else:
                row_vals = [pos_id, pos_type, sym, dir_styled, vol_cell, entry_cell, sl_cell, tp_cell, pnl_styled]
            if pos_id in current_row_map:
                r_key = current_row_map[pos_id]
                for c_idx, val in enumerate(row_vals):
                    if c_idx < len(col_keys):
                        try:
                            table.update_cell(r_key, col_keys[c_idx], val)
                        except Exception:
                            pass
            else:
                table.add_row(*row_vals, key=pos_id)

        # 4. Update Activity Feed (append only unseen)
        activity_log = self.query_one("#activity_log", RichLog)
        for act in activities:
            act_id = act.get("id") or act.get("timestamp") or str(act)
            if act_id not in self._seen_activity_ids:
                if len(self._seen_activity_ids) >= 2000:
                    self._seen_activity_ids = set(list(self._seen_activity_ids)[-1000:])
                self._seen_activity_ids.add(act_id)
                ts_str = act.get("timestamp", "")
                ts_fmt = ts_str.split("T")[1][:8] if (ts_str and "T" in ts_str) else datetime.now().strftime("%H:%M:%S")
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

        # 5. Update Status Bar
        self._cached_tokens = int(tokens.get("total_cached_tokens", 0) or 0)
        self._input_tokens = int(tokens.get("total_input_tokens", 0) or 0)
        self._output_tokens = int(tokens.get("total_output_tokens", 0) or 0)
        self._cost_usd = float(tokens.get("total_cost_usd", 0.0) or 0.0)

        # Cache efficiency
        self._cache_hit_rate = (
            min(100.0, max(0.0, self._cached_tokens / float(self._input_tokens) * 100.0))
            if self._input_tokens > 0
            else 0.0
        )
        self._context_used = self._input_tokens + self._output_tokens

        # Dynamic context window gauge (from ContextTracker)
        try:
            from monika.infrastructure.llm.context_tracker import get_context_tracker

            ctx_summary = tokens.get("context_tracker") or get_context_tracker().get_summary()
            if ctx_summary and ctx_summary.get("used_tokens", 0) > 0:
                self._context_used = int(ctx_summary["used_tokens"])
                self._context_max = int(ctx_summary["max_context_window"])
                self._cache_hit_rate = float(ctx_summary["cache_hit_rate"])
        except Exception:
            pass

        # 6. Update Performance Tab (UX-074: Snapshot diffing, UX-083: right-alignment)
        try:
            perf_data = data.get("performance", {})
            total_trades = perf_data.get("total_trades", ov.get("total_trades", 0))
            win_rate = float(perf_data.get("win_rate", ov.get("win_rate", 0.0)) or 0.0)
            pf = float(perf_data.get("profit_factor", ov.get("profit_factor", 0.0)) or 0.0)
            consec_losses = int(perf_data.get("consecutive_losses", 0) or 0)
            dd_pct = abs(float(self.daily_pnl_pct or 0.0))

            perf_snap = (total_trades, win_rate, pf, consec_losses, dd_pct)
            perf_table = self.query_one("#perf_table", DataTable)
            if self._last_table_snapshots.get("perf_table") != perf_snap or perf_table.row_count == 0:
                self._last_table_snapshots["perf_table"] = perf_snap
                rows_data = [
                    ("Total Trades", Text(str(total_trades), justify="right"), "≥ 50 (Protocol Minimum)"),
                    ("Win Rate", Text(f"{win_rate:.1f}%", justify="right"), "≥ 55.0%"),
                    ("Profit Factor", Text(f"{pf:.2f}", justify="right"), "≥ 1.50"),
                    (
                        "Max Daily Drawdown",
                        Text(f"{dd_pct:.1f}%", justify="right"),
                        f"≤ {DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT:.1f}%",
                    ),
                    ("Max Consecutive Losses", Text(f"{consec_losses} / 3", justify="right"), "≤ 3 (Circuit Breaker)"),
                ]
                perf_table.clear()
                for r_vals in rows_data:
                    perf_table.add_row(*r_vals)

            pnl_chart = (
                braille_sparkline(self._pnl_history, width=30) if self._pnl_history else "No PnL history recorded yet"
            )
            self.query_one("#perf_sparkline", Static).update(
                f"[bold {t.accent}]Intraday PnL Trajectory:[/]\n{pnl_chart}\n\n"
                f"[bold {t.text}]Daily Realized PnL:[/] {fmt_usd(self.daily_pnl, signed=True)}"
            )
        except Exception as perf_err:
            logger.debug(f"[TUI] Performance update error: {perf_err}")

        # 7. Update Signals DataTable (UX-074: Snapshot diffing, UX-076: fmt_side)
        try:
            sig_table = self.query_one("#signals_table", DataTable)
            signals = data.get("signals", [])
            sig_snap = tuple(
                (
                    s.get("id"),
                    s.get("symbol"),
                    s.get("direction"),
                    s.get("confidence"),
                    s.get("price") or s.get("entry"),
                    s.get("sl"),
                    s.get("tp"),
                    s.get("status"),
                )
                for s in signals
            )
            if self._last_table_snapshots.get("signals_table") != sig_snap or sig_table.row_count == 0:
                self._last_table_snapshots["signals_table"] = sig_snap
                sig_table.clear()
                for s in signals:
                    sym_sig = str(s.get("symbol", ""))
                    side_raw = str(s.get("direction") or s.get("side") or "HOLD")
                    side_formatted = fmt_side(side_raw)
                    side_color = (
                        t.profit
                        if ("BUY" in side_formatted or "LONG" in side_formatted)
                        else (t.loss if ("SELL" in side_formatted or "SHORT" in side_formatted) else None)
                    )
                    side_styled = (
                        f"[bold {side_color}]{side_formatted}[/]" if side_color else f"[dim]{side_formatted}[/]"
                    )
                    conf_val = float(s.get("confidence") or 0.0)
                    conf_str = f"{(conf_val * 100):.0f}%" if conf_val <= 1.0 else f"{conf_val:.0f}%"
                    entry_val = s.get("entry") or s.get("price")
                    sig_table.add_row(
                        str(s.get("id", "")),
                        sym_sig,
                        side_styled,
                        Text(conf_str, justify="right"),
                        Text(fmt_price(entry_val, sym_sig) if entry_val else "—", justify="right"),
                        Text(fmt_price(s.get("sl"), sym_sig) if s.get("sl") else "—", justify="right"),
                        Text(fmt_price(s.get("tp"), sym_sig) if s.get("tp") else "—", justify="right"),
                        str(s.get("status", "")).upper(),
                        str(s.get("timestamp", "")),
                    )
        except Exception as sig_err:
            logger.debug(f"[TUI] Signals update error: {sig_err}")

        # 8. Update Risk DataTable (UX-033: Compact columns < 100 cols, UX-074: Snapshot diffing)
        try:
            r_table = self.query_one("#risk_table", DataTable)
            term_w = getattr(self, "terminal_width", 100)
            risk_narrow = term_w < 100
            col_layout_changed = False
            if getattr(self, "_risk_narrow_mode", None) != risk_narrow or len(r_table.columns) != 4:
                self._risk_narrow_mode = risk_narrow
                r_table.clear(columns=True)
                if risk_narrow:
                    r_table.add_columns("Metric", "Value", "Limit", "Stat")
                else:
                    r_table.add_columns("Risk Metric", "Current Value", "Safety Threshold", "Status")
                col_layout_changed = True

            scorecard_raw = data.get("scorecard", [])
            items = []
            if isinstance(scorecard_raw, dict):
                items = [
                    {
                        "name": k,
                        "passed": v.get("passed", False) if isinstance(v, dict) else bool(v),
                        "current_value": (
                            v.get("current_value", "OK" if v.get("passed") else "BREACH")
                            if isinstance(v, dict)
                            else ("OK" if v else "FAIL")
                        ),
                        "limit_value": v.get("limit_value", v.get("reason", "-")) if isinstance(v, dict) else "-",
                    }
                    for k, v in scorecard_raw.get("checks", {}).items()
                ]
            elif isinstance(scorecard_raw, (list, tuple)):
                items = list(scorecard_raw)

            max_limit_len = max(14, min(28, term_w - 48)) if risk_narrow else max(22, min(52, term_w - 46))
            g_pass, g_fail = glyph("pass"), glyph("fail")
            formatted_rows: list[tuple[Any, Any, Any, Any]] = []
            raw_snapshot_items: list[Any] = []

            if items:
                for item in items:
                    pass_val = bool(item.get("passed", False))
                    status_styled = (
                        f"[bold {t.profit}]{g_pass} PASS[/]" if pass_val else f"[bold {t.loss}]{g_fail} FAIL[/]"
                    )
                    name = str(item.get("name", "Check")).replace("_", " ").title()
                    if risk_narrow and len(name) > 20:
                        name = name[:19] + "…"
                    curr_raw = str(item.get("current_value", "-"))
                    if curr_raw.upper() in ("OK", "PASS", "ACTIVE", "DISARMED"):
                        curr_cell = f"[{t.profit}]{g_pass} {curr_raw}[/]"
                    elif curr_raw.upper() in ("BREACH", "FAIL", "HALTED", "PAUSED"):
                        curr_cell = f"[{t.loss}]{g_fail} {curr_raw}[/]"
                    else:
                        esc = rich_escape_brackets(curr_raw)
                        curr_cell = Text(esc, justify="right") if any(ch.isdigit() for ch in curr_raw) else esc
                    lim_raw = str(item.get("limit_value", "-"))
                    if len(lim_raw) > max_limit_len:
                        lim_raw = lim_raw[: max_limit_len - 1] + "…"
                    lim_esc = rich_escape_brackets(lim_raw)
                    lim_cell = Text(lim_esc, justify="right") if any(ch.isdigit() for ch in lim_raw) else lim_esc
                    formatted_rows.append((name, curr_cell, lim_cell, status_styled))
                    raw_snapshot_items.append((name, curr_raw, lim_raw, pass_val))
            else:
                pnl_pct = abs(float(self.daily_pnl_pct or 0.0))
                dd_pass, cb_pass, ks_pass = pnl_pct < 3.0, not self.system_paused, not self.kill_switch
                for name, curr, limit, _ in DETERMINISTIC_RISK_CHECKS:
                    metric_name = (name[:19] + "…") if (risk_narrow and len(name) > 20) else name
                    if "Daily Drawdown" in name:
                        curr_str, pass_b = f"{pnl_pct:.2f}%", dd_pass
                    elif "Trading Not Paused" in name:
                        curr_str, pass_b = ("Active" if cb_pass else "Paused"), cb_pass
                    elif "Kill Switch" in name:
                        curr_str, pass_b = ("Disarmed" if ks_pass else "HALTED"), ks_pass
                    else:
                        curr_str, pass_b = curr, True
                    st_styled = f"[bold {t.profit}]{g_pass} PASS[/]" if pass_b else f"[bold {t.loss}]{g_fail} FAIL[/]"
                    curr_cell = Text(curr_str, justify="right") if any(ch.isdigit() for ch in curr_str) else curr_str
                    limit_cell = Text(limit, justify="right") if any(ch.isdigit() for ch in limit) else limit
                    formatted_rows.append((metric_name, curr_cell, limit_cell, st_styled))
                    raw_snapshot_items.append((metric_name, curr_str, limit, pass_b))

            risk_snapshot = (risk_narrow, tuple(raw_snapshot_items))
            if (
                not col_layout_changed
                and self._last_table_snapshots.get("risk_table") == risk_snapshot
                and r_table.row_count > 0
            ):
                pass
            else:
                self._last_table_snapshots["risk_table"] = risk_snapshot
                r_table.clear()
                for row_vals in formatted_rows:
                    r_table.add_row(*row_vals)
        except Exception as r_err:
            logger.debug(f"[TUI] Risk update error: {r_err}")

        # 9. Update Market Rates Table
        try:
            m_rates = self.query_one("#market_rates_table", DataTable)
            yields_info = data.get("yields", {})
            fg_info = data.get("fear_greed", {})
            rates_snap = (
                yields_info.get("spread_2s10s"),
                yields_info.get("is_inverted"),
                fg_info.get("current_value"),
                tuple((y.get("tenor"), y.get("yield_percent")) for y in yields_info.get("treasury_yields", [])[:3]),
            )
            if self._last_table_snapshots.get("market_rates_table") == rates_snap and m_rates.row_count > 0:
                pass
            elif yields_info or fg_info:
                self._last_table_snapshots["market_rates_table"] = rates_snap
                m_rates.clear()
                spread = yields_info.get("spread_2s10s")
                is_inv = yields_info.get("is_inverted")
                spread_txt = f"{spread:+.2f}%" if spread is not None else "N/A"
                if is_inv is True:
                    curve_bias = f"[bold {t.loss}]INVERTED (RECESSION)[/]"
                elif is_inv is False and spread is not None:
                    curve_bias = f"[bold {t.profit}]NORMAL CURVE[/]"
                else:
                    curve_bias = "[dim]UNAVAILABLE[/]"

                fg_raw = fg_info.get("current_value")
                fg_cls = str(fg_info.get("classification") or "UNAVAILABLE").upper()
                if isinstance(fg_raw, (int, float)):
                    fg_val = int(fg_raw)
                    fg_txt = f"{fg_val} / 100"
                    fg_style = (
                        f"[bold {t.loss}]{fg_cls}[/]"
                        if fg_val <= 30
                        else (f"[bold {t.profit}]{fg_cls}[/]" if fg_val >= 70 else f"[dim]{fg_cls}[/]")
                    )
                else:
                    fg_txt = "N/A"
                    fg_style = "[dim]UNAVAILABLE[/]"

                fomc_rate = yields_info.get("fed_funds_rate") or data.get("fed_funds_rate")
                fomc_txt = str(fomc_rate) if fomc_rate else "N/A"
                fomc_bias = "[dim]POLICY BENCHMARK[/]" if fomc_rate else "[dim]UNAVAILABLE[/]"

                m_rates.add_rows(
                    [
                        ("FOMC Target Rate", fomc_txt, "Policy Stance", fomc_bias),
                        ("US 2s10s Spread", spread_txt, "Recession Gauge", curve_bias),
                        ("Fear & Greed Index", fg_txt, "Market Sentiment", fg_style),
                    ]
                )
                for y in yields_info.get("treasury_yields", [])[:3]:
                    m_rates.add_row(
                        f"US Treasury {y.get('tenor')}",
                        Text(f"{float(y.get('yield_percent', 0.0)):.2f}%", justify="right"),
                        "Yield Benchmark",
                        "[dim]BENCHMARK[/]",
                    )
        except Exception as m_err:
            logger.debug(f"[TUI] Market rates update error: {m_err}")

        # 10. Update Macro Calendar Table (#market_table)
        try:
            m_cal = self.query_one("#market_table", DataTable)
            cal_events = data.get("calendar", [])
            cal_snap = tuple((ev.get("event_time"), ev.get("currency"), ev.get("actual")) for ev in cal_events)
            if self._last_table_snapshots.get("market_table") == cal_snap and m_cal.row_count > 0:
                pass
            elif cal_events:
                self._last_table_snapshots["market_table"] = cal_snap
                m_cal.clear()
                for ev in cal_events:
                    raw_time = str(ev.get("event_time", ""))
                    time_display = (
                        (raw_time.split("T")[1][:5] + " UTC")
                        if "T" in raw_time
                        else (raw_time[:10] if raw_time else "—")
                    )
                    curr = str(ev.get("currency", "USD")).upper()
                    event_name = str(ev.get("event_name", "Macro Event"))
                    imp = str(ev.get("impact", "LOW")).upper()
                    imp_styled = (
                        f"[bold {t.loss}]HIGH[/]"
                        if imp in ("HIGH", "RED")
                        else (f"[bold {t.warning}]MED[/]" if imp in ("MED", "MEDIUM", "ORANGE") else "[dim]LOW[/]")
                    )
                    m_cal.add_row(
                        time_display,
                        curr,
                        event_name,
                        imp_styled,
                        str(ev.get("forecast") or "—"),
                        str(ev.get("actual") or "—"),
                    )
        except Exception as cal_err:
            logger.debug(f"[TUI] Calendar table update error: {cal_err}")

        # Determine token budget degradation tier
        tier = (
            "T3 (CRIT 20%)" if self._cost_usd > 5.0 else ("T2 (WARN 50%)" if self._cost_usd > 3.0 else "T1 (FULL 100%)")
        )
        self._budget_tier = tier

        self._refresh_status_bar()

    def _refresh_status_bar(self) -> None:
        try:
            uptime_secs = int(time.time() - self._start_time)
            status_bar = self.query_one("#status_bar", StatusBar)
            status_bar.update_metrics(
                cached_tokens=self._cached_tokens,
                input_tokens=self._input_tokens,
                output_tokens=self._output_tokens,
                cost_usd=self._cost_usd,
                uptime_seconds=uptime_secs,
                ws_status=self._ws_status,
                context_used=self._context_used,
                context_max=self._context_max,
                cache_hit_rate=self._cache_hit_rate,
                busy_status=self.busy_buffer.status_text,
                budget_tier=getattr(self, "_budget_tier", "T1 (100%)"),
                terminal_width=getattr(self, "terminal_width", 100),
            )
        except Exception:
            pass
