"""
Report & Telemetry Text Builders for Telegram Bot (Split from text_builders.py).
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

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
        except Exception:
            logging.getLogger("monika.suppressed").debug("suppressed")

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
        return f"[ FAILED ] Error: {e}"


async def build_playbooks_text() -> str:
    from monika.interfaces.telegram.message_formatter import format_playbooks_slip

    try:
        from monika.application.analysis.memory.playbook_lifecycle import PlaybookLifecycleManager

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
        return format_playbooks_slip(items)
    except Exception as e:
        return f"[ GAGAL ] Error: {e}"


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
        return f"[ GAGAL ] Error: {e}"


async def build_crystallized_text() -> str:
    from monika.interfaces.telegram.message_formatter import format_crystallized_slip

    try:
        from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

        items = await asyncio.to_thread(_read_crystallized_skills_sync, SkillCrystallizer().SKILLS_DIR)
        return format_crystallized_slip(items)
    except Exception as e:
        return f"[ GAGAL ] Error: {e}"


async def build_tokens_text() -> str:
    try:
        from monika.application.analytics.token_auditor import TokenAuditor

        summary = await TokenAuditor.get_summary(hours=24)
        if not summary or summary["total_calls"] == 0:
            return "[LAPORAN] *Belum ada konsumsi token tercatat hari ini (24 jam terakhir).*"

        lines = [
            "*[LAPORAN] Laporan Konsumsi Token (24 Jam Terakhir)*\n",
            f"• *Total Panggilan*: {summary['total_calls']:,} calls",
            f"• *Total Input*: {summary['input_tokens']:,} tokens",
            f"• *Total Output*: {summary['output_tokens']:,} tokens",
            f"• *Total Akumulasi*: {summary['total_tokens']:,} tokens",
        ]
        if summary["cached_tokens"] > 0:
            lines.append(
                f"• *Prompt Caching*: {summary['cached_tokens']:,} tokens ({summary['cache_hit_rate_pct']:.1f}% hemat)"
            )
        lines.append(f"• *Estimasi Biaya*: `${summary['total_cost_usd']:.4f} USD`\n")

        subsystems = await TokenAuditor.get_subsystem_breakdown(hours=24)
        if subsystems:
            lines.append("*• Berdasarkan Subsystem:*")
            for s in subsystems[:6]:
                lines.append(
                    f"  • *{s['subsystem']}*: {s['sum_total']:,} tokens (${s['sum_cost_usd']:.4f} | {s['pct_cost']:.1f}%)"
                )
            lines.append("")

        roles = await TokenAuditor.get_role_breakdown(hours=24)
        if roles:
            lines.append("*[ASISTEN AI] Top Task Roles Terbesar:*")
            for r in roles[:5]:
                lines.append(
                    f"  • `{r['task_role']}`: {r['calls']} calls, avg {r['avg_total']:,.0f} tok (${r['sum_cost_usd']:.4f})"
                )

        return "\n".join(lines)
    except Exception as e:
        return f"[GAGAL] Error: {e}"


async def build_credits_text() -> str:
    try:
        from monika.application.services.telegram_query_service import TelegramQueryService

        rep = await TelegramQueryService.get_credit_report()
        lines = ["*[KUOTA] LAPORAN SISA KREDIT & KUOTA API*\n", "*• Saldo Live Provider (Tier Berbayar):*"]

        or_data = rep.get("openrouter", {})
        paid_status = or_data.get("paid_key", {})
        if paid_status.get("status") == "ok":
            lines.append(
                f"• *OpenRouter (Paid Key)*: `${paid_status.get('remaining_usd', 0.0):.2f} USD` tersisa "
                f"(Total: `${paid_status.get('total_credits_usd', 0.0):.2f}` | Terpakai: `${paid_status.get('total_usage_usd', 0.0):.2f}`)"
            )
        elif paid_status.get("status") == "insufficient_credits":
            lines.append("• *OpenRouter (Paid Key)*: [PERINGATAN] `$0.00 USD` (Saldo top-up habis)")
        elif not paid_status.get("configured"):
            lines.append("• *OpenRouter (Paid Key)*: _OPENROUTER_PAID_API_KEY belum disetel_")
        else:
            lines.append(f"• *OpenRouter (Paid Key)*: [PERINGATAN] Status: {paid_status.get('message', 'Error')}")

        ds_data = rep.get("deepseek", {})
        if ds_data.get("status") == "ok":
            lines.append(
                f"• *DeepSeek*: `${ds_data.get('total_balance_usd', 0.0):.2f} USD` tersisa "
                f"(Top-up: `${ds_data.get('topped_up_balance_usd', 0.0):.2f}` | Bonus: `${ds_data.get('granted_balance_usd', 0.0):.2f}`)"
            )
        elif ds_data.get("status") == "unconfigured":
            lines.append("• *DeepSeek*: _API Key tidak aktif / opsional_")
        else:
            lines.append(f"• *DeepSeek*: [PERINGATAN] Status: {ds_data.get('message', 'Error')}")

        lines.append("")
        free_keys = or_data.get("free_keys", {})
        if free_keys.get("configured_count", 0) > 0:
            act = free_keys.get("active_count", 0)
            cfg = free_keys.get("configured_count", 0)
            icon = "[AKTIF]" if act == cfg else ("[WASPADA]" if act > 0 else "[KRITIS]")
            lines.append("*• Pool Kunci Gratisan OpenRouter (Free Tier Models):*")
            lines.append(f"{icon} *OpenRouter Free Keys*: `{act} / {cfg}` Kunci Aktif & Siap (`is_free_tier: true`)")
            lines.append("")

        quotas = rep.get("quotas", {})
        if quotas:
            lines.append("*• Sisa Kuota Harian Free Tier (Hari Ini):*")
            for km, q in quotas.items():
                icon = "[AKTIF]" if q["pct_used"] < 70 else ("[WASPADA]" if q["pct_used"] < 90 else "[KRITIS]")
                lines.append(
                    f"{icon} `{km}`: *{q['remaining_calls']}* / {q['rpd_limit']} RPD tersisa ({q['used_calls']} calls)"
                )
            lines.append("")

        expenses = rep.get("expenses", {})
        if expenses:
            m_str = expenses.get("month_str", "Bulan Ini")
            lines.append(
                f"*• Akumulasi Pengeluaran ({m_str}):* `${expenses.get('total_month_usd', 0.0):.4f} USD` ({expenses.get('total_month_calls', 0):,} calls)"
            )
            for prov, pdata in sorted(
                expenses.get("by_provider", {}).items(), key=lambda x: x[1].get("cost_usd", 0), reverse=True
            ):
                lines.append(
                    f"  • *{prov.title()}*: `${pdata['cost_usd']:.4f}` ({pdata['calls']} calls, {pdata['tokens']:,} tok)"
                )

        return "\n".join(lines)
    except Exception as e:
        return f"[GAGAL] Error Credit Balance Tracker: {e}"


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
        win_rate = len(wins) / len(closed) * 100 if closed else 0

        lines = [
            f"*[LAPORAN] Weekly Report — {week_ago.strftime('%d %b')} to {now.strftime('%d %b %Y')}*\n",
            "*Trading Performance:*",
            f"  Closed trades: {len(closed)}",
            f"  Win rate: {win_rate:.1f}%",
            f"  Total P&L: `{'${:+.2f}'.format(total_pnl)}`",
            f"  Winners: {len(wins)} | Losers: {len(losses)}",
            "",
        ]

        exp = stats.get("expectancy_per_trade_R") if stats else None
        if exp is not None:
            lines.append("*Edge Status:*")
            if exp > 0:
                lines.append(f"  [AKTIF] EDGE POSITIVE: Expectancy = +{exp:.2f}R per trade")
            elif exp > -0.1:
                lines.append(f"  [WASPADA] EDGE UNCERTAIN: Expectancy = {exp:.2f}R per trade")
            else:
                lines.append(f"  [KRITIS] EDGE NEGATIVE: Expectancy = {exp:.2f}R per trade — AUTO-SUSPEND RISK")
        if suspended:
            lines.append(f"  [DIJEDA] Suspended Symbols: {', '.join(suspended)}")
        if stats or dir_acc:
            lines.append("")

        if dir_acc and "error" not in dir_acc and not dir_acc.get("insufficient_data"):
            lines.append("*Analysis Quality:*")
            lines.append(
                f"  [TARGET] Direction Accuracy (4h): {dir_acc.get('direction_accuracy_4h', dir_acc.get('overall_accuracy_4h_pct'))}%"
            )
            brier = dir_acc.get("brier_score", dir_acc.get("mean_brier_score"))
            if brier is not None:
                lines.append(f"  [KEYAKINAN] Confidence Brier Score: {brier:.3f} (closer to 0 is better)")
            lines.append("")

        try:
            from monika.core.telemetry.reporting.tearsheet_generator import QuantTearsheetGenerator

            report_trades = closed if closed else paper_closed
            if report_trades:
                ts = QuantTearsheetGenerator.generate_from_trades(report_trades)
                lines.append("*Quant Tearsheet Highlights:*")
                lines.append(
                    f"  Sharpe: `{ts.annualized_sharpe:.2f}` | Sortino: `{ts.annualized_sortino:.2f}` | Calmar: `{ts.calmar_ratio:.2f}`"
                )
                lines.append(
                    f"  Max DD: `{ts.max_drawdown_pct:.2f}%` | Profit Factor: `{ts.profit_factor:.2f}` | Payoff: `{ts.payoff_ratio:.2f}`"
                )
                lines.append(f"  Expectancy: `{ts.expectancy_r:+.2f}R` (`${ts.expectancy_usd:+,.2f}`)")
                lines.append("")
        except Exception as e:
            logger.debug(f"Tearsheet in weekly report failed: {e}")

        lines.extend(
            [
                "*System Performance:*",
                f"  Cycles completed: {cycles}",
                f"  Avg cost per cycle: `${avg_cost_q:.4f}`" if avg_cost_q else "  Avg cost: N/A",
            ]
        )
        if tok_result:
            lines.append("\n*Token Usage:*")
            for row in tok_result:
                lines.append(f"  {row.provider.upper()}: {row.total:,} tokens")

        if closed:
            lines.append("\n*Trade Breakdown by Asset:*")
            by_symbol: Dict[str, Dict[str, Any]] = {}
            for p in closed:
                if p.symbol not in by_symbol:
                    by_symbol[p.symbol] = {"pnl": 0, "count": 0}
                by_symbol[p.symbol]["pnl"] += p.pnl or 0
                by_symbol[p.symbol]["count"] += 1
            for sym, d in sorted(by_symbol.items(), key=lambda x: x[1]["pnl"], reverse=True):
                lines.append(f"  {sym}: {d['count']} trades, `{'${:+.2f}'.format(d['pnl'])}`")

        if source_perf.get("by_decision_source"):
            lines.append("\n*Performance by Decision Source (Model):*")
            for source, d in sorted(
                source_perf["by_decision_source"].items(), key=lambda x: x[1]["win_rate"], reverse=True
            ):
                lines.append(f"  {source}: {d['win_rate']}% WR ({d['trades']} trades, avg {d['avg_pnl_pct']:+.3f}%)")

        return "\n".join(lines)
    except Exception as e:
        return f"[GAGAL] Error generating report: {e}"
