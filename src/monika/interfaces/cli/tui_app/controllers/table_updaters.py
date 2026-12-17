# ==============================================================================
# File: interfaces/cli/tui_app/controllers/table_updaters.py
# Description: Pure DataTable updaters with fail-closed risk rendering
# ==============================================================================

from __future__ import annotations

import logging
from typing import Any, Dict, List

from rich.text import Text
from textual.widgets import DataTable, Static

from monika.core.config.risk_defaults import DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT
from monika.interfaces.cli.formatters import fmt_lots, fmt_price, fmt_side, fmt_usd, glyph, rich_escape_brackets
from monika.interfaces.cli.sparklines import braille_sparkline

logger = logging.getLogger("TradingAgent.TUI")


def update_positions_table(app: Any, positions: List[Dict[str, Any]], t: Any) -> None:
    """Update #positions_table in-place via update_cell with responsive width budgeting."""
    table = app.query_one("#positions_table", DataTable)
    term_w = getattr(app, "terminal_width", 100)
    positions_narrow = term_w < 130
    if getattr(app, "_positions_narrow_mode", None) != positions_narrow:
        app._positions_narrow_mode = positions_narrow
        table.clear(columns=True)
        if positions_narrow:
            table.add_columns("Symbol", "Side", "Lots", "Entry", "PnL")
        else:
            table.add_columns("ID", "Type", "Symbol", "Side", "Lots", "Entry", "SL", "TP", "PnL")

    current_row_map = {(k.value if hasattr(k, "value") else str(k)): k for k in table.rows.keys()}

    def _pos_row_key(item: Dict[str, Any]) -> str:
        p_type = item.get("type", "REAL" if "mt5_ticket" in item else "PAPER")
        return f"{p_type}:{item.get('id', 'N/A')}"

    new_keys = {_pos_row_key(p) for p in positions}
    for old_id, row_key in list(current_row_map.items()):
        if old_id not in new_keys:
            try:
                table.remove_row(row_key)
            except Exception as exc:
                logger.debug("TUI table row removal skipped (%s): %s", row_key, exc)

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

        row_vals = (
            [sym, dir_styled, vol_cell, entry_cell, pnl_styled]
            if positions_narrow
            else [pos_id, pos_type, sym, dir_styled, vol_cell, entry_cell, sl_cell, tp_cell, pnl_styled]
        )
        row_key_str = f"{pos_type}:{pos_id}"
        if row_key_str in current_row_map:
            r_key = current_row_map[row_key_str]
            for c_idx, val in enumerate(row_vals):
                if c_idx < len(col_keys):
                    try:
                        table.update_cell(r_key, col_keys[c_idx], val)
                    except Exception as exc:
                        logger.debug("TUI table cell update skipped (%s, col=%s): %s", r_key, c_idx, exc)
        else:
            current_row_map[row_key_str] = table.add_row(*row_vals, key=row_key_str)


def update_performance_table(app: Any, data: Dict[str, Any], ov: Dict[str, Any], t: Any) -> None:
    """Update #perf_table and #perf_sparkline cleanly with snapshot diffing."""
    try:
        perf_data = data.get("performance", {})
        total_trades = perf_data.get("total_trades", ov.get("total_trades"))
        win_rate_raw = perf_data.get("win_rate_pct", perf_data.get("win_rate", ov.get("win_rate")))
        pf_raw = perf_data.get("profit_factor", ov.get("profit_factor"))
        consec_losses = perf_data.get("consecutive_losses")
        dd_pct_raw = app.daily_pnl_pct

        perf_snap = (total_trades, win_rate_raw, pf_raw, consec_losses, dd_pct_raw)
        perf_table = app.query_one("#perf_table", DataTable)
        snaps = app._last_table_snapshots
        if snaps.get("perf_table") != perf_snap or perf_table.row_count == 0:
            snaps["perf_table"] = perf_snap
            rows_data = [
                ("Total Trades", Text(str(total_trades) if total_trades is not None else "—", justify="right"), "≥ 50"),
                (
                    "Win Rate",
                    Text(f"{float(win_rate_raw):.1f}%" if win_rate_raw is not None else "—", justify="right"),
                    "≥ 55.0%",
                ),
                (
                    "Profit Factor",
                    Text(f"{float(pf_raw):.2f}" if pf_raw is not None else "—", justify="right"),
                    "≥ 1.50",
                ),
                (
                    "Max Daily Drawdown",
                    Text(f"{abs(float(dd_pct_raw)):.1f}%" if dd_pct_raw is not None else "—", justify="right"),
                    f"≤ {DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT:.1f}%",
                ),
                (
                    "Max Consecutive Losses",
                    Text(f"{int(consec_losses)} / 3" if consec_losses is not None else "—", justify="right"),
                    "≤ 3",
                ),
            ]
            perf_table.clear()
            for r_vals in rows_data:
                perf_table.add_row(*r_vals)

        pnl_chart = braille_sparkline(app._pnl_history, width=30) if app._pnl_history else "No PnL history recorded yet"
        app.query_one("#perf_sparkline", Static).update(
            f"[bold {t.accent}]Intraday PnL Trajectory:[/]\n{pnl_chart}\n\n"
            f"[bold {t.text}]Daily Realized PnL:[/] {fmt_usd(app.daily_pnl, signed=True)}"
        )
    except Exception as perf_err:
        logger.debug("[TUI] Performance update error: %s", perf_err)


def update_signals_table(app: Any, signals: List[Dict[str, Any]], t: Any) -> None:
    """Update #signals_table with snapshot diffing."""
    try:
        sig_table = app.query_one("#signals_table", DataTable)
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
        snaps = app._last_table_snapshots
        if snaps.get("signals_table") != sig_snap or sig_table.row_count == 0:
            snaps["signals_table"] = sig_snap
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
                side_styled = f"[bold {side_color}]{side_formatted}[/]" if side_color else f"[dim]{side_formatted}[/]"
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
        logger.debug("[TUI] Signals update error: %s", sig_err)


def update_risk_table(app: Any, data: Dict[str, Any], t: Any) -> None:
    """Update #risk_table using live RiskGate scorecard; fails closed to UNVERIFIED when offline."""
    try:
        r_table = app.query_one("#risk_table", DataTable)
        term_w = getattr(app, "terminal_width", 100)
        risk_narrow = term_w < 100
        col_layout_changed = False
        if getattr(app, "_risk_narrow_mode", None) != risk_narrow or len(r_table.columns) != 4:
            app._risk_narrow_mode = risk_narrow
            r_table.clear(columns=True)
            if risk_narrow:
                r_table.add_columns("Metric", "Value", "Limit", "Stat")
            else:
                r_table.add_columns("Risk Metric", "Current Value", "Safety Threshold", "Status")
            col_layout_changed = True

        scorecard_raw = data.get("scorecard", [])
        items: List[Dict[str, Any]] = []
        if isinstance(scorecard_raw, dict):
            checks = scorecard_raw.get("checks") or scorecard_raw.get("items")
            if isinstance(checks, dict):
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
                    for k, v in checks.items()
                ]
            elif isinstance(checks, list):
                items = list(checks)
        elif isinstance(scorecard_raw, (list, tuple)):
            items = list(scorecard_raw)

        max_limit_len = max(14, min(28, term_w - 48)) if risk_narrow else max(22, min(52, term_w - 46))
        g_pass, g_fail = glyph("pass"), glyph("fail")
        formatted_rows: List[tuple[Any, Any, Any, Any]] = []
        raw_snapshot_items: List[Any] = []

        if items:
            for item in items:
                pass_val = bool(item.get("passed", False))
                status_styled = f"[bold {t.profit}]{g_pass} PASS[/]" if pass_val else f"[bold {t.loss}]{g_fail} FAIL[/]"
                name = str(item.get("name", "Check")).replace("_", " ").title()
                if risk_narrow and len(name) > 20:
                    name = name[:19] + "…"
                curr_raw = str(item.get("current_value", "—"))
                if curr_raw.upper() in ("OK", "PASS", "ACTIVE", "DISARMED"):
                    curr_cell: Any = f"[{t.profit}]{g_pass} {curr_raw}[/]"
                elif curr_raw.upper() in ("BREACH", "FAIL", "HALTED", "PAUSED"):
                    curr_cell = f"[{t.loss}]{g_fail} {curr_raw}[/]"
                else:
                    esc = rich_escape_brackets(curr_raw)
                    curr_cell = Text(esc, justify="right") if any(ch.isdigit() for ch in curr_raw) else esc
                lim_raw = str(item.get("limit_value", "—"))
                if len(lim_raw) > max_limit_len:
                    lim_raw = lim_raw[: max_limit_len - 1] + "…"
                lim_esc = rich_escape_brackets(lim_raw)
                lim_cell: Any = Text(lim_esc, justify="right") if any(ch.isdigit() for ch in lim_raw) else lim_esc
                formatted_rows.append((name, curr_cell, lim_cell, status_styled))
                raw_snapshot_items.append((name, curr_raw, lim_raw, pass_val))
        else:
            ks_pass = not app.kill_switch
            cb_pass = not app.system_paused
            formatted_rows.append(
                (
                    "Kill Switch",
                    "Disarmed" if ks_pass else "HALTED",
                    "Disarmed",
                    f"[bold {t.profit}]{g_pass} PASS[/]" if ks_pass else f"[bold {t.loss}]{g_fail} FAIL[/]",
                )
            )
            formatted_rows.append(
                (
                    "Trading Gate",
                    "Active" if cb_pass else "Paused",
                    "Emergency Pause = False",
                    f"[bold {t.profit}]{g_pass} PASS[/]" if cb_pass else f"[bold {t.loss}]{g_fail} FAIL[/]",
                )
            )
            if app.daily_pnl_pct is not None:
                pnl_pct = abs(float(app.daily_pnl_pct))
                dd_pass = pnl_pct < DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT
                formatted_rows.append(
                    (
                        "Daily Drawdown",
                        Text(f"{pnl_pct:.2f}%", justify="right"),
                        Text(f"≤ {DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT:.1f}%", justify="right"),
                        f"[bold {t.profit}]{g_pass} PASS[/]" if dd_pass else f"[bold {t.loss}]{g_fail} FAIL[/]",
                    )
                )
            else:
                formatted_rows.append(
                    (
                        "Daily Drawdown",
                        "UNVERIFIED",
                        f"≤ {DEFAULT_MAX_DAILY_DRAWDOWN_PERCENT:.1f}%",
                        f"[bold {t.warn}]? UNVERIFIED[/]",
                    )
                )
            formatted_rows.append(
                ("22-Point Risk Scorecard", "OFFLINE", "Live /api/v1/risk/scorecard", f"[bold {t.warn}]? UNVERIFIED[/]")
            )
            raw_snapshot_items = [(r[0], str(r[1]), str(r[2]), str(r[3])) for r in formatted_rows]

        risk_snapshot = (risk_narrow, tuple(raw_snapshot_items))
        snaps = app._last_table_snapshots
        if col_layout_changed or snaps.get("risk_table") != risk_snapshot or r_table.row_count == 0:
            snaps["risk_table"] = risk_snapshot
            r_table.clear()
            for row_vals in formatted_rows:
                r_table.add_row(*row_vals)
    except Exception as r_err:
        logger.debug("[TUI] Risk update error: %s", r_err)
