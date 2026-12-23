"""
Report & Telemetry Text Builders for Telegram Bot (Split from text_builders.py).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import html
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

from monika.core.streaming.markup_sanitizer import format_signed_usd, render_unicode_table

logger = logging.getLogger(__name__)


def _read_crystallized_skills_sync(skills_dir: Path) -> List[Dict[str, Any]]:
    import yaml

    items: List[Dict[str, Any]] = []
    if not skills_dir.exists():
        return items
    for f in sorted(skills_dir.glob("*.md")):
        try:
            content = f.read_text(encoding="utf-8")
            meta: Dict[str, Any] = {}
            if content.startswith("---"):
                parts = content.split("---", 2)
                if len(parts) >= 3:
                    meta = yaml.safe_load(parts[1]) or {}
            clean_name = f.stem.lower()
            raw_wr = meta.get("win_rate")
            raw_wins = meta.get("win_count", meta.get("wins"))
            raw_total = meta.get("total_trades") or meta.get("times_triggered")
            if isinstance(raw_wr, (int, float)):
                computed_wr: Optional[float] = float(raw_wr)
            elif isinstance(raw_wins, (int, float)) and isinstance(raw_total, (int, float)) and raw_total > 0:
                computed_wr = float(raw_wins) / float(raw_total)
            else:
                computed_wr = None
            items.append(
                {
                    "name": meta.get("name", clean_name),
                    "symbol": meta.get("symbol", "-"),
                    "status": meta.get("status", "active"),
                    "is_deprecated": meta.get("is_deprecated", False),
                    "win_rate": computed_wr,
                    "total_pnl_usd": float(meta.get("total_pnl_usd", 0.0)),
                }
            )
        except Exception as err:
            logger.debug("Skipping malformed crystallized skill %s: %s", f.name, err)
    return items


async def build_pipeline_text(bot: Any) -> str:
    from monika.interfaces.telegram.message_formatter import format_pipeline_slip

    try:
        status = "IDLE"
        stage = "AWAITING TRIGGER"
        last_run = "N/A"
        dur = "N/A"
        active_nodes = "N/A"
        health = "UNKNOWN"

        if getattr(bot, "cycle_scheduler", None):
            is_running = getattr(bot.cycle_scheduler, "_is_running", False)
            cycle_lock = getattr(bot.cycle_scheduler, "_cycle_lock", None)
            if cycle_lock and cycle_lock.locked():
                status = "RUNNING"
                stage = "STAGE 2 (PER-ASSET DEBATE)"
                health = "ACTIVE"
            elif is_running:
                status = "ACTIVE (SCHEDULED)"
                stage = "READY FOR NEXT CYCLE"
                health = "HEALTHY"
            else:
                health = "PAUSED"
            last_time = getattr(bot.cycle_scheduler, "_last_cycle_time", None)
            if last_time:
                last_run = last_time.strftime("%Y-%m-%d %H:%M UTC")
            telemetry = getattr(bot.cycle_scheduler, "_last_cycle_telemetry", None)
            if isinstance(telemetry, dict):
                raw_dur = telemetry.get("duration_sec") or telemetry.get("duration_s")
                if isinstance(raw_dur, (int, float)) and raw_dur >= 0:
                    dur = f"{float(raw_dur):.1f}s"
                raw_nodes = telemetry.get("active_nodes")
                if raw_nodes is not None:
                    active_nodes = str(raw_nodes)

        try:
            from monika.application.services.telegram_query_service import TelegramQueryService

            gen_at = await TelegramQueryService.get_latest_analysis_time()
            if gen_at:
                last_run = gen_at.strftime("%Y-%m-%d %H:%M UTC")
        except Exception as exc:
            logger.debug("Latest analysis timestamp lookup skipped: %s", exc)

        return format_pipeline_slip(
            {
                "status": status,
                "current_stage": stage,
                "last_cycle": last_run,
                "duration": dur,
                "active_nodes": active_nodes,
                "health": health,
            }
        )
    except Exception as e:
        return f"Error loading pipeline status: {e}"


async def build_playbooks_text() -> str:
    from monika.interfaces.telegram.message_formatter import format_playbooks_slip

    try:
        from monika.application.analysis.memory.playbook_lifecycle import PlaybookLifecycleManager
        from monika.application.analysis.strategies.registry import StrategyRegistry

        mgr = PlaybookLifecycleManager()
        all_pb = mgr.list_all_playbooks()
        items = []
        for name, meta in all_pb.items():
            stale_ts = getattr(meta, "stale_until_ts", None)
            items.append(
                {
                    "name": name,
                    "status": meta.status.value if hasattr(meta.status, "value") else str(meta.status),
                    "win_rate": getattr(meta, "win_rate", 0.0),
                    "total_trades": getattr(meta, "trades_count", getattr(meta, "total_trades", 0)),
                    "cooldown_until": (
                        datetime.fromtimestamp(stale_ts, tz=timezone.utc).isoformat() if stale_ts is not None else None
                    ),
                }
            )
        existing_names = {str(it["name"]) for it in items}
        for sid in StrategyRegistry.list_strategies():
            if sid in existing_names:
                continue
            items.append(
                {
                    "name": f"v5:{sid}",
                    "status": "ACTIVE",
                    "win_rate": 0.0,
                    "total_trades": 0,
                    "cooldown_until": None,
                }
            )
        return format_playbooks_slip(items)
    except Exception as e:
        return f"Error loading playbooks: {e}"


async def build_rollback_text(name: str) -> str:
    from monika.interfaces.telegram.message_formatter import format_rollback_slip

    try:
        from monika.application.analysis.memory.playbook_ledger import PlaybookLedger

        success = PlaybookLedger().rollback(name)
        return format_rollback_slip(
            {
                "name": name,
                "status": "SUCCESS" if success else "FAILED",
                "message": f"Rolled back playbook '{name}' to prior ledger checkpoint."
                if success
                else f"No previous history snapshot found for '{name}'.",
            }
        )
    except Exception as e:
        return f"Error rolling back playbook: {e}"


async def build_crystallized_text() -> str:
    from monika.interfaces.telegram.message_formatter import format_crystallized_slip

    try:
        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

        items = await asyncio.to_thread(_read_crystallized_skills_sync, SkillCrystallizer().SKILLS_DIR)
        return format_crystallized_slip(items)
    except Exception as e:
        return f"Error loading crystallized skills: {e}"


async def build_tokens_text() -> str:
    try:
        from monika.application.analytics.token_auditor import TokenAuditor

        summary = await TokenAuditor.get_summary(hours=24)
        if not summary or summary["total_calls"] == 0:
            return "<b>No token usage recorded in the last 24 hours.</b>"

        summary_rows = [
            ["Total Calls", f"{summary['total_calls']:,}"],
            ["Input Tokens", f"{summary['input_tokens']:,}"],
            ["Output Tokens", f"{summary['output_tokens']:,}"],
            ["Total Tokens", f"{summary['total_tokens']:,}"],
        ]
        if summary["cached_tokens"] > 0:
            summary_rows.append(
                ["Prompt Caching", f"{summary['cached_tokens']:,} ({summary['cache_hit_rate_pct']:.1f}% saved)"]
            )
        summary_rows.append(["Estimated Cost", f"${summary['total_cost_usd']:.4f} USD"])

        lines = [
            "<b>● TOKEN CONSUMPTION REPORT (24H)</b>",
            f"<pre>{html.escape(render_unicode_table(['Metric', 'Value'], summary_rows, align=['l', 'r']))}</pre>",
        ]

        subsystems = await TokenAuditor.get_subsystem_breakdown(hours=24)
        if subsystems:
            sub_rows = [
                [str(s["subsystem"]), f"{s['sum_total']:,}", f"${s['sum_cost_usd']:.4f} ({s['pct_cost']:.1f}%)"]
                for s in subsystems[:6]
            ]
            lines.append(
                "\n<b>By Subsystem</b>\n"
                f"<pre>{html.escape(render_unicode_table(['Subsystem', 'Tokens', 'Cost'], sub_rows, align=['l', 'r', 'r']))}</pre>"
            )

        roles = await TokenAuditor.get_role_breakdown(hours=24)
        if roles:
            role_rows = [
                [str(r["task_role"]), str(r["calls"]), f"{r['avg_total']:,.0f}", f"${r['sum_cost_usd']:.4f}"]
                for r in roles[:5]
            ]
            lines.append(
                "\n<b>Top Task Roles</b>\n"
                f"<pre>{html.escape(render_unicode_table(['Role', 'Calls', 'Avg Tok', 'Cost'], role_rows, align=['l', 'r', 'r', 'r']))}</pre>"
            )

        return "\n".join(lines)
    except Exception as e:
        return f"Error loading token report: {e}"


async def build_credits_text() -> str:
    try:
        from monika.application.services.telegram_query_service import TelegramQueryService

        rep = await TelegramQueryService.get_credit_report()
        lines = ["<b>● API CREDITS &amp; QUOTA REPORT</b>\n", "<b>Paid Provider Balances</b>"]

        or_data = rep.get("openrouter", {})
        paid_status = or_data.get("paid_key", {})
        if paid_status.get("status") == "ok":
            lines.append(
                f"• <b>OpenRouter (Paid Key):</b> <code>${paid_status.get('remaining_usd', 0.0):.2f} USD</code> remaining "
                f"(Total: <code>${paid_status.get('total_credits_usd', 0.0):.2f}</code> · Used: <code>${paid_status.get('total_usage_usd', 0.0):.2f}</code>)"
            )
        elif paid_status.get("status") == "insufficient_credits":
            lines.append("• <b>OpenRouter (Paid Key):</b> ▲ <code>$0.00 USD</code> (Top-up credits depleted)")
        elif not paid_status.get("configured"):
            lines.append("• <b>OpenRouter (Paid Key):</b> <i>OPENROUTER_PAID_API_KEY not configured</i>")
        else:
            lines.append(
                f"• <b>OpenRouter (Paid Key):</b> ▲ Status: {html.escape(str(paid_status.get('message', 'Error')))}"
            )

        ds_data = rep.get("deepseek", {})
        if ds_data.get("status") == "ok":
            lines.append(
                f"• <b>DeepSeek:</b> <code>${ds_data.get('total_balance_usd', 0.0):.2f} USD</code> remaining "
                f"(Top-up: <code>${ds_data.get('topped_up_balance_usd', 0.0):.2f}</code> · Granted: <code>${ds_data.get('granted_balance_usd', 0.0):.2f}</code>)"
            )
        elif ds_data.get("status") == "unconfigured":
            lines.append("• <b>DeepSeek:</b> <i>API key not configured / optional</i>")
        else:
            lines.append(f"• <b>DeepSeek:</b> ▲ Status: {html.escape(str(ds_data.get('message', 'Error')))}")

        free_keys = or_data.get("free_keys", {})
        if free_keys.get("configured_count", 0) > 0:
            act = free_keys.get("active_count", 0)
            cfg = free_keys.get("configured_count", 0)
            marker = "●" if act == cfg else ("▲" if act > 0 else "▼")
            lines.append("\n<b>OpenRouter Free-Tier Key Pool</b>")
            lines.append(
                f"{marker} <b>Active Keys:</b> <code>{act} / {cfg}</code> ready (<code>is_free_tier: true</code>)"
            )

        quotas = rep.get("quotas", {})
        if quotas:
            quota_rows = []
            for km, q in quotas.items():
                marker = "●" if q["pct_used"] < 70 else ("▲" if q["pct_used"] < 90 else "▼")
                quota_rows.append([f"{marker} {km}", f"{q['remaining_calls']}/{q['rpd_limit']}", f"{q['used_calls']}"])
            lines.append(
                "\n<b>Daily Free-Tier Quota Remaining</b>\n"
                f"<pre>{html.escape(render_unicode_table(['Pool', 'Remaining', 'Used'], quota_rows, align=['l', 'r', 'r']))}</pre>"
            )

        expenses = rep.get("expenses", {})
        if expenses:
            m_str = html.escape(str(expenses.get("month_str", "This Month")))
            lines.append(
                f"\n<b>Accumulated Spend ({m_str}):</b> <code>${expenses.get('total_month_usd', 0.0):.4f} USD</code> "
                f"({expenses.get('total_month_calls', 0):,} calls)"
            )
            for prov, pdata in sorted(
                expenses.get("by_provider", {}).items(), key=lambda x: x[1].get("cost_usd", 0), reverse=True
            ):
                lines.append(
                    f"• <b>{html.escape(str(prov).title())}:</b> <code>${pdata['cost_usd']:.4f}</code> "
                    f"({pdata['calls']} calls · {pdata['tokens']:,} tok)"
                )

        return "\n".join(lines)
    except Exception as e:
        return f"Error loading Credit Balance Tracker: {e}"


async def build_weekly_report() -> str:
    from monika.application.services.telegram_query_service import TelegramQueryService

    try:
        data = await TelegramQueryService.get_weekly_report_data()
        now = data["now"]
        week_ago = data["week_ago"]
        closed = data["closed"]
        paper_closed = data["paper_closed"]
        tok_result = data["tok_result"]
        cycles = data["cycles"]
        avg_cost_q = data["avg_cost_q"]
        stats = data["stats"]
        suspended = data["suspended"]
        dir_acc = data["dir_acc"]
        source_perf = data["source_perf"]

        total_pnl = sum(p.pnl or 0 for p in closed)
        wins = [p for p in closed if (p.pnl or 0) > 0]
        losses = [p for p in closed if (p.pnl or 0) <= 0]
        wr_display = (
            f"{len(wins) / len(closed) * 100:.1f}% ({len(wins)}W/{len(losses)}L)" if closed else "N/A (0 closed)"
        )

        perf_rows = [
            ["Closed Trades", str(len(closed))],
            ["Win Rate", wr_display],
            ["Total Realized P&L", format_signed_usd(total_pnl)],
            ["Cycles Completed", str(cycles)],
            ["Avg Cost / Cycle", f"${avg_cost_q:.4f}" if avg_cost_q else "N/A"],
        ]
        lines = [
            f"<b>● Weekly Report · {week_ago.strftime('%d %b')} to {now.strftime('%d %b %Y')}</b>",
            f"<pre>{html.escape(render_unicode_table(['Weekly Metric', 'Value'], perf_rows, align=['l', 'r']))}</pre>",
        ]

        exp = stats.get("expectancy_per_trade_R") if stats else None
        if exp is not None:
            lines.append("\n<b>Edge Status</b>")
            if exp > 0:
                lines.append(f"• ● EDGE POSITIVE: Expectancy = <code>+{exp:.2f}R</code> per trade")
            elif exp > -0.1:
                lines.append(f"• ▲ EDGE UNCERTAIN: Expectancy = <code>{exp:.2f}R</code> per trade")
            else:
                lines.append(f"• ▼ EDGE NEGATIVE: Expectancy = <code>{exp:.2f}R</code> per trade — auto-suspend risk")
        if suspended:
            lines.append(f"• Suspended Symbols: <code>{html.escape(', '.join(suspended))}</code>")

        if dir_acc and "error" not in dir_acc and not dir_acc.get("insufficient_data"):
            lines.append("\n<b>Analysis Quality</b>")
            lines.append(
                f"• 4H Direction Accuracy: <code>{dir_acc.get('direction_accuracy_4h', dir_acc.get('overall_accuracy_4h_pct'))}%</code>"
            )
            brier = dir_acc.get("brier_score", dir_acc.get("mean_brier_score"))
            if brier is not None:
                lines.append(f"• Confidence Brier Score: <code>{brier:.3f}</code> (lower is better)")

        try:
            from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator

            report_trades = closed if closed else paper_closed
            if report_trades:
                ts = QuantTearsheetGenerator.generate_from_trades(report_trades)
                lines.append("\n<b>Quant Tearsheet Highlights</b>")
                lines.append(
                    f"• Sharpe: <code>{ts.annualized_sharpe:.2f}</code> · Sortino: <code>{ts.annualized_sortino:.2f}</code> · Calmar: <code>{ts.calmar_ratio:.2f}</code>"
                )
                lines.append(
                    f"• Max DD: <code>{ts.max_drawdown_pct:.2f}%</code> · Profit Factor: <code>{ts.profit_factor:.2f}</code> · Payoff: <code>{ts.payoff_ratio:.2f}</code>"
                )
                lines.append(
                    f"• Expectancy: <code>{ts.expectancy_r:+.2f}R</code> ({format_signed_usd(ts.expectancy_usd)})"
                )
        except Exception as e:
            logger.debug(f"Tearsheet in weekly report failed: {e}")

        if tok_result:
            lines.append("\n<b>Token Usage</b>")
            for row in tok_result:
                lines.append(f"• {html.escape(str(row.provider).upper())}: <code>{row.total:,}</code> tokens")

        if closed:
            by_symbol: Dict[str, Dict[str, Any]] = {}
            for p in closed:
                if p.symbol not in by_symbol:
                    by_symbol[p.symbol] = {"pnl": 0, "count": 0}
                by_symbol[p.symbol]["pnl"] += p.pnl or 0
                by_symbol[p.symbol]["count"] += 1
            asset_rows = [
                [str(sym), str(d["count"]), format_signed_usd(d["pnl"])]
                for sym, d in sorted(by_symbol.items(), key=lambda x: x[1]["pnl"], reverse=True)
            ]
            lines.append(
                "\n<b>Trade Breakdown by Asset</b>\n"
                f"<pre>{html.escape(render_unicode_table(['Asset', 'Trades', 'Net P&L'], asset_rows, align=['l', 'r', 'r']))}</pre>"
            )

        if source_perf.get("by_decision_source"):
            lines.append("\n<b>Performance by Decision Source</b>")
            for source, d in sorted(
                source_perf["by_decision_source"].items(), key=lambda x: x[1]["win_rate"], reverse=True
            ):
                lines.append(
                    f"• <code>{html.escape(str(source))}</code>: {d['win_rate']}% WR "
                    f"({d['trades']} trades · avg {d['avg_pnl_pct']:+.3f}%)"
                )

        return "\n".join(lines)
    except Exception as e:
        return f"Error generating weekly report: {e}"
