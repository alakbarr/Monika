# ==============================================================================
# File: telegram_bot/message_formatter.py
# Description: Message and Dispatch Slip Formatter for Telegram
# ==============================================================================

"""
Message and Dispatch Slip Formatters for Telegram Bot.

Converts trading agent outputs into clean monospace banking ledgers / dispatch slips.
Re-exports specialized telemetry/macro slips from `message_slips.py`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence

from monika.interfaces.telegram.message_slips import (
    DEFAULT_SLIP_WIDTH,
    format_approvals_slip,
    format_cot_slip,
    format_crystallized_slip,
    format_fear_greed_slip,
    format_fedwatch_slip,
    format_pipeline_slip,
    format_playbooks_slip,
    format_reconcile_slip,
    format_risk_deep_slip,
    format_rollback_slip,
    format_trailing_slip,
    format_yields_slip,
    make_footer,
    make_header,
)


def get_fintech_badge(text: str) -> str:
    """Format market state or direction with recognizable smart fintech badges."""
    t = text.strip().upper()
    if t in ("BUY", "LONG"):
        return "🟢 LONG"
    elif t in ("SELL", "SHORT"):
        return "🔴 SHORT"
    elif t in ("PROFIT", "WIN", "UP"):
        return "📈 PROFIT"
    elif t in ("LOSS", "DOWN"):
        return "📉 LOSS"
    elif t in ("WARNING", "WARN"):
        return "⚠️ WARN"
    elif t in ("KILL", "EMERGENCY", "HALT"):
        return "🚨 KILL"
    return f"[ {t} ]"


def convert_usd_to_idr(usd_amount: float, exchange_rate: Optional[float] = None) -> Optional[float]:
    """Convert USD amount to Indonesian Rupiah (IDR) when a valid live exchange rate is provided."""
    if exchange_rate is None or exchange_rate <= 0:
        return None
    try:
        return float(usd_amount) * float(exchange_rate)
    except Exception:
        return None


def format_idr_currency(idr_amount: float) -> str:
    """Format numeric IDR value with Indonesian thousand separators (e.g. 'Rp 2.450.000')."""
    try:
        sign = "-" if idr_amount < 0 else ""
        abs_val = abs(idr_amount)
        return f"{sign}Rp {abs_val:,.0f}".replace(",", ".")
    except Exception:
        return f"Rp {idr_amount}"


def format_currency_dual(usd_amount: float, exchange_rate: Optional[float] = None) -> str:
    """Format USD amount with dual IDR representation when a live exchange rate is provided."""
    try:
        usd_val = float(usd_amount)
        sign = "-" if usd_val < 0 else ""
        abs_usd = abs(usd_val)
        idr_val = convert_usd_to_idr(usd_val, exchange_rate)
        if idr_val is None:
            return f"{sign}${abs_usd:,.2f} (IDR unavailable)"
        idr_str = format_idr_currency(idr_val)
        return f"{sign}${abs_usd:,.2f} (~{idr_str})"
    except Exception:
        return f"${usd_amount}"


def format_status_slip(
    status_text: str,
    pos_count: int,
    daily_pnl: str,
    drawdown: str,
    last_analysis: str,
    now_str: Optional[str] = None,
    balance: Optional[str] = None,
    equity: Optional[str] = None,
    margin_level: Optional[str] = None,
    strategy_profile: Optional[str] = None,
    decision_mode: Optional[str] = None,
    dual_track_summary: Optional[str] = None,
    width: int = DEFAULT_SLIP_WIDTH,
) -> str:
    """Format agent status as teletype slip."""
    if not now_str:
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    stamp = f"[ {status_text.upper()} ]"
    lines = [
        "```",
        make_header("SYSTEM STATUS", width),
        f"STATUS         : {stamp}",
        f"TIME           : {now_str}",
        "-" * width,
    ]
    if strategy_profile is not None or decision_mode is not None:
        prof = strategy_profile or "penta_multi_asset"
        dm = decision_mode or "hybrid"
        lines.append(f"Profile / Mode : {prof} ({dm})")
    if dual_track_summary and (decision_mode is None or decision_mode == "hybrid"):
        lines.append(f"Dual-Track     : {dual_track_summary}")
    if balance is not None:
        lines.append(f"Balance        : {balance}")
    if equity is not None:
        lines.append(f"Equity         : {equity}")
    if margin_level is not None:
        lines.append(f"Margin Level   : {margin_level}")
    lines.extend(
        [
            f"Open Positions : {pos_count} LOT",
            f"Daily P&L      : {daily_pnl}",
            f"Drawdown       : {drawdown}",
            "-" * width,
            f"Last Analysis  : {last_analysis}",
            make_footer(width),
            "```",
        ]
    )
    return "\n".join(lines)


def format_positions_slip(positions: Sequence[Any], width: int = DEFAULT_SLIP_WIDTH) -> str:
    """Format open positions as fixed-width ledger."""
    if not positions:
        return (
            "```\n"
            + make_header("OPEN POSITIONS", width)
            + "\n[ NONE ] No open positions at this time.\n"
            + make_footer(width)
            + "\n```"
        )

    lines = ["```", make_header(f"OPEN POSITIONS ({len(positions)})", width)]
    for p in positions:
        side = p.direction.upper()
        opened = p.opened_at.strftime("%d/%m %H:%M") if p.opened_at else "-"
        pnl = f"{p.pnl:+.2f}" if p.pnl is not None else "-"
        ticket = getattr(p, "mt5_ticket", getattr(p, "ticket", "N/A"))
        lines.extend(
            [
                f"[{side}] #{ticket} {p.symbol} | {p.volume} LOT",
                f"  Open : {p.entry_price} | SL: {p.sl or '-'}",
                f"  Time : {opened} | PnL: {pnl}",
                "-" * width,
            ]
        )
    lines.append(make_footer(width))
    lines.append("```")
    return "\n".join(lines)


def format_risk_slip(
    status_text: str,
    mode: str,
    streak_policy: str,
    suspended_symbols: List[str],
    daily_pnl: Optional[str] = None,
    drawdown: Optional[str] = None,
    reason: Optional[str] = None,
    circuit_breaker: Optional[str] = None,
    width: int = DEFAULT_SLIP_WIDTH,
) -> str:
    """Format risk state as teletype slip."""
    susp_str = ", ".join(suspended_symbols) if suspended_symbols else "NONE"
    lines = [
        "```",
        make_header("RISK STATE LEDGER", width),
        f"STATUS       : [ {status_text.upper()} ]",
        f"MODE         : [ {mode.upper()} ]",
        f"STREAK POL.  : {streak_policy.upper()}",
        f"SUSPENDED    : {susp_str}",
    ]
    if circuit_breaker is not None:
        lines.append(f"CIRCUIT BRK. : {circuit_breaker}")
    if reason:
        lines.append(f"REASON       : {reason}")
    lines.append("-" * width)
    if daily_pnl is not None:
        lines.append(f"DAILY P&L    : {daily_pnl}")
    if drawdown is not None:
        lines.append(f"DRAWDOWN     : {drawdown}")
    lines.extend([make_footer(width), "```"])
    return "\n".join(lines)


def format_stats_slip(
    stats: Dict[str, Any], equity_curve: Optional[Dict[str, Any]] = None, width: int = DEFAULT_SLIP_WIDTH
) -> str:
    """Format paper trading performance as telegraph slip."""
    if not stats or stats.get("total_trades", 0) == 0:
        return (
            "```\n"
            + make_header("PERFORMANCE STATS", width)
            + "\n[ NONE ] No trading records found.\n"
            + make_footer(width)
            + "\n```"
        )

    lines = [
        "```",
        make_header("PERFORMANCE LEDGER", width),
        f"TOTAL TRADES : {stats.get('total_trades', 0)}",
        f"WIN RATE     : {stats.get('win_rate_pct', 0.0):.1f}%",
        f"AVG P&L/TRD  : {stats.get('avg_pnl_pct', 0.0):.3f}%",
        f"TOTAL P&L    : {stats.get('total_pnl_pct', 0.0):.3f}%",
        "-" * width,
    ]
    exp = stats.get("expectancy_per_trade_R")
    if exp is not None:
        exp_badge = "POSITIVE" if exp > 0 else ("UNCERTAIN" if exp > -0.1 else "NEGATIVE")
        lines.append(f"EDGE EXPECT. : [{exp_badge}] {exp:+.2f}R")

    if equity_curve:
        lines.extend(
            [
                "-" * width,
                "SIMULATED EQUITY (RISK 1.5%):",
                f"  Start  : ${equity_curve.get('starting_equity', 0):.2f}",
                f"  Final  : ${equity_curve.get('final_equity', 0):.2f}",
                f"  Return : {equity_curve.get('total_return_pct', 0):.2f}%",
                f"  Max DD : {equity_curve.get('max_drawdown_pct', 0):.2f}%",
            ]
        )

    lines.extend([make_footer(width), "```"])
    return "\n".join(lines)


def format_alert_slip(title: str, detail: str, severity: str = "WARNING", width: int = DEFAULT_SLIP_WIDTH) -> str:
    """Format system dispatch alert."""
    return "\n".join(
        [
            "```",
            make_header(f"ALERT // {severity.upper()}", width),
            f"SUBJECT : {title.upper()}",
            "-" * width,
            detail,
            make_footer(width),
            "```",
        ]
    )


def format_help_slip(commands: Dict[str, str], width: int = DEFAULT_SLIP_WIDTH) -> str:
    """Format bot command index with logical section grouping."""
    lines = ["```", make_header("COMMAND INDEX", width)]
    categories = [
        (
            "TRADING & OPS",
            [
                "status",
                "positions",
                "orders",
                "close",
                "closeall",
                "trailing",
                "reconcile",
                "approvals",
                "approve",
                "reject",
            ],
        ),
        (
            "INTEL & MACRO",
            [
                "pipeline",
                "brief",
                "analysis",
                "chart",
                "smc",
                "factors",
                "alpha",
                "steer",
                "intel",
                "research",
                "archive_intel",
                "calendar",
                "fedwatch",
                "yields",
                "fear_greed",
                "cot",
            ],
        ),
        (
            "RISK & SAFETY",
            [
                "risk",
                "risk_deep",
                "override",
                "vix",
                "edge",
                "unsuspend",
                "emergency",
                "pause",
                "resume",
                "kill",
                "interrupt",
                "resume_proposals",
            ],
        ),
        (
            "PLUGINS & HARNESS",
            [
                "plugins",
                "plugin_catalog",
                "plugin_install",
                "plugin_uninstall",
                "plugin_toggle",
                "skills",
                "playbooks",
                "rollback",
                "crystallized",
                "strategies",
                "memory",
            ],
        ),
        (
            "METRICS & REPORTS",
            [
                "report",
                "tearsheet",
                "stats",
                "cost",
                "tokens",
                "credits",
                "calibration",
                "history",
                "audit",
                "run",
                "backtest",
            ],
        ),
    ]

    def _format_item(cmd: str, desc: str) -> str:
        prefix = f"/{cmd}".ljust(14) if not cmd.startswith("(") else f"{cmd}".ljust(14)
        clean_desc = desc
        if clean_desc.startswith("[") and "]" in clean_desc:
            clean_desc = clean_desc.split("]", 1)[1].strip()
        return f"{prefix}: {clean_desc}"

    has_categorized = any(cmd in commands for _, group in categories for cmd in group)
    if len(commands) > 5 and has_categorized:
        seen = set()
        for cat_name, cmd_list in categories:
            cat_cmds = [c for c in cmd_list if c in commands]
            if cat_cmds:
                lines.append(f"-- {cat_name} --")
                for c in cat_cmds:
                    lines.append(_format_item(c, commands[c]))
                    seen.add(c)
        remaining = [c for c in commands if c not in seen]
        if remaining:
            lines.append("-- GENERAL & CHAT --")
            for c in remaining:
                lines.append(_format_item(c, commands[c]))
    else:
        for cmd, desc in commands.items():
            lines.append(_format_item(cmd, desc))

    lines.extend(["-" * width, "Monika AI Trading Agent // Terminal Dispatch", make_footer(width), "```"])
    return "\n".join(lines)


__all__ = [
    "DEFAULT_SLIP_WIDTH",
    "convert_usd_to_idr",
    "format_alert_slip",
    "format_approvals_slip",
    "format_cot_slip",
    "format_crystallized_slip",
    "format_currency_dual",
    "format_fear_greed_slip",
    "format_fedwatch_slip",
    "format_help_slip",
    "format_idr_currency",
    "format_pipeline_slip",
    "format_playbooks_slip",
    "format_positions_slip",
    "format_reconcile_slip",
    "format_risk_deep_slip",
    "format_risk_slip",
    "format_rollback_slip",
    "format_stats_slip",
    "format_status_slip",
    "format_trailing_slip",
    "format_yields_slip",
    "get_fintech_badge",
    "make_footer",
    "make_header",
]
