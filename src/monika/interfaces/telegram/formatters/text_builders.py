# ==============================================================================
# File: interfaces/telegram/formatters/text_builders.py
# ==============================================================================

"""
Text builders and message formatters mixin for Telegram bot.
Handles compiling reports, status slips, summaries, and safe markdown/HTML chunking.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from monika.interfaces.telegram.base import _TelegramBotMixinBase

logger = logging.getLogger(__name__)


class TelegramFormatterMixin(_TelegramBotMixinBase):
    """Mixin providing text generation and chunking capabilities for TelegramBot."""

    async def _build_stats_text(self) -> str:
        try:
            from monika.application.services.telegram_query_service import TelegramQueryService
            from monika.interfaces.telegram.message_formatter import format_stats_slip

            stats, equity_curve = await TelegramQueryService.get_stats_data()
            return format_stats_slip(stats, equity_curve=equity_curve)
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    def _build_plugins_text(self, plugins: list[dict]) -> str:
        active_count = sum(1 for p in plugins if p.get("enabled", False))
        lines = [
            f"[PLUGIN] <b>MONIKA PLUG-IN HARNESS ({active_count}/{len(plugins)} AKTIF)</b>",
            "<i>Ketuk tombol di bawah untuk toggle ON/OFF secara instan:</i>\n",
        ]
        for p in plugins:
            icon = "[AKTIF]" if p.get("enabled") else "[NONAKTIF]"
            status = (
                "ACTIVE"
                if p.get("enabled")
                else ("DEGRADED" if str(p.get("status", "")).startswith("DEGRADED") else "DISABLED")
            )
            cat = p.get("category", "custom")
            lines.append(f"{icon} <b>{p.get('name', p['id'])}</b> <code>v{p.get('version', '1.0')}</code> [{cat}]")
            lines.append(f"   <i>Status: {status}</i> • <code>{p['id']}</code>")
        return "\n".join(lines)

    def _build_plugins_keyboard(self, plugins: list[dict]) -> InlineKeyboardMarkup:
        keyboard = []
        row = []
        for p in plugins:
            btn_icon = "[AKTIF]" if p.get("enabled") else "[NONAKTIF]"
            btn_label = f"{btn_icon} {p.get('name', p['id'])[:15]}"
            cb_data = f"plg:t:{p['id'][:32]}"
            row.append(InlineKeyboardButton(btn_label, callback_data=cb_data))
            if len(row) == 2:
                keyboard.append(row)
                row = []
        if row:
            keyboard.append(row)

        keyboard.append(
            [
                InlineKeyboardButton("[MODUL] Marketplace Catalog", callback_data="plg:cat"),
                InlineKeyboardButton("[SINKRONISASI] Refresh", callback_data="plg:ref"),
            ]
        )
        return InlineKeyboardMarkup(keyboard)

    async def _build_status_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_status_slip

        try:
            data = await TelegramQueryService.get_status_data(getattr(self, "execution_service", None))
            return format_status_slip(**data)
        except Exception as e:
            return f"[ GAGAL ] Error mengambil status: {e}"

    async def _build_positions_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_positions_slip

        try:
            positions = await TelegramQueryService.get_open_positions()
            return format_positions_slip(positions)
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_brief_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService

        try:
            brief = await TelegramQueryService.get_latest_brief()
            if not brief:
                return "```\n[ NIHIL ] Belum ada fundamental brief yang dihasilkan.\n```"
            ts = brief.generated_at.strftime("%d %b %Y %H:%M UTC") if brief.generated_at else "?"
            content = brief.content_markdown or "(tidak ada konten)"
            return f"```\nMONIKA DISPATCH // FUNDAMENTAL BRIEF\nWAKTU: {ts}\n" + "=" * 46 + f"\n{content}\n```"
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_analysis_text(self, symbol: str) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService

        try:
            analysis = await TelegramQueryService.get_latest_analysis(symbol)
            if not analysis:
                return f"```\n[ NIHIL ] Belum ada analisis untuk {symbol}.\n```"
            ts = analysis.generated_at.strftime("%d %b %Y %H:%M UTC") if analysis.generated_at else "?"
            decision = analysis.decision.upper() if analysis.decision else "N/A"
            confidence = f"{analysis.confidence:.0%}" if analysis.confidence is not None else "N/A"
            content = getattr(analysis, "content_markdown", None) or getattr(
                analysis, "rationale", "(tidak ada detail)"
            )
            return (
                f"```\nMONIKA DISPATCH // ANALISIS: {symbol}\nWAKTU: {ts}\nKEPUTUSAN: [ {decision} ] (Conf: {confidence})\n"
                + "=" * 46
                + f"\n{content}\n```"
            )
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_history_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService

        try:
            logs = await TelegramQueryService.get_recent_activity(limit=10)
            if not logs:
                return "```\n[ NIHIL ] Belum ada aktivitas yang tercatat.\n```"
            lines = ["```", "=" * 46, "MONIKA DISPATCH // AKTIVITAS TERAKHIR (10)", "=" * 46]
            for log in logs:
                ts = log.timestamp.strftime("%d/%m %H:%M") if log.timestamp else "?"
                desc = log.description[:60] if log.description else ""
                cat = log.category or "system"
                lines.append(f"[{cat.upper()[:6].ljust(6)}] {ts} : {desc}")
            lines.append("=" * 46)
            lines.append("```")
            return "\n".join(lines)
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_risk_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_risk_slip

        try:
            data = await TelegramQueryService.get_risk_slip_data(self.settings)
            return format_risk_slip(**data)
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_risk_deep_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_risk_deep_slip

        try:
            data = await TelegramQueryService.get_risk_deep_data(
                self.settings, execution_service=getattr(self, "execution_service", None)
            )
            return format_risk_deep_slip(
                data["scorecard"], edge_summary=data["edge_summary"], token_budget=data["token_budget"]
            )
        except Exception as e:
            return f"[ FAILED ] Error: {e}"

    async def _build_pipeline_text(self) -> str:
        from monika.interfaces.telegram.message_formatter import format_pipeline_slip

        try:
            status = "IDLE"
            stage = "AWAITING TRIGGER"
            last_run = "N/A"
            dur = "N/A"
            active_nodes = "N/A"
            health = "UNKNOWN"

            if self.cycle_scheduler:
                is_running = getattr(self.cycle_scheduler, "_is_running", False)
                cycle_lock = getattr(self.cycle_scheduler, "_cycle_lock", None)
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
                last_time = getattr(self.cycle_scheduler, "_last_cycle_time", None)
                if last_time:
                    last_run = last_time.strftime("%Y-%m-%d %H:%M UTC")
                telemetry = getattr(self.cycle_scheduler, "_last_cycle_telemetry", None)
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
                pass

            data = {
                "status": status,
                "current_stage": stage,
                "last_cycle": last_run,
                "duration": dur,
                "active_nodes": active_nodes,
                "health": health,
            }
            return format_pipeline_slip(data)
        except Exception as e:
            return f"[ FAILED ] Error: {e}"

    async def _build_approvals_text(self) -> str:
        from monika.domain.risk.approval_hub import ApprovalHub
        from monika.interfaces.telegram.message_formatter import format_approvals_slip

        try:
            hub = ApprovalHub.get_instance()
            open_reqs = hub.get_open_requests()
            return format_approvals_slip(open_reqs)
        except Exception as e:
            return f"[ FAILED ] Error: {e}"

    async def _build_trailing_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_trailing_slip

        try:
            pos_list = await TelegramQueryService.get_trailing_positions()
            return format_trailing_slip(pos_list)
        except Exception as e:
            return f"[ FAILED ] Error: {e}"

    async def _build_reconcile_text(self) -> str:
        from monika.application.scheduler.order_reconciler import OrderReconciler
        from monika.interfaces.telegram.message_formatter import format_reconcile_slip

        try:
            reconciler = OrderReconciler(settings=self.settings, execution_service=self.execution_service)
            stats = await reconciler.reconcile_once()
            return format_reconcile_slip(stats)
        except Exception as e:
            return f"[ FAILED ] Error: {e}"

    async def _build_fedwatch_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_fedwatch_slip

        try:
            return format_fedwatch_slip(await TelegramQueryService.get_fedwatch_data())
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_yields_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_yields_slip

        try:
            return format_yields_slip(await TelegramQueryService.get_yields_data())
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_fear_greed_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_fear_greed_slip

        try:
            return format_fear_greed_slip(await TelegramQueryService.get_fear_greed_data())
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_cot_text(self, market_code: Optional[str] = None) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_cot_slip

        try:
            return format_cot_slip(await TelegramQueryService.get_cot_data(market_code=market_code))
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_playbooks_text(self) -> str:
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
                            datetime.fromtimestamp(stale_ts, tz=timezone.utc).isoformat()
                            if stale_ts is not None
                            else None
                        ),
                    }
                )
            return format_playbooks_slip(items)
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_rollback_text(self, name: str) -> str:
        from monika.interfaces.telegram.message_formatter import format_rollback_slip

        try:
            from monika.application.analysis.memory.playbook_ledger import PlaybookLedger

            ledger = PlaybookLedger()
            success = ledger.rollback(name)
            res = {
                "name": name,
                "status": "SUCCESS" if success else "FAILED",
                "message": f"Rolled back playbook '{name}' to prior ledger checkpoint."
                if success
                else f"No previous history snapshot found for '{name}'.",
            }
            return format_rollback_slip(res)
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_crystallized_text(self) -> str:
        from monika.interfaces.telegram.message_formatter import format_crystallized_slip

        try:
            import yaml

            from monika.application.analysis.memory.skill_crystallizer import SkillCrystallizer

            crystallizer = SkillCrystallizer()
            skills_dir = crystallizer.SKILLS_DIR
            items = []
            if skills_dir.exists():
                for f in sorted(skills_dir.glob("*.md")):
                    try:
                        content = f.read_text(encoding="utf-8")
                        meta = {}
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
                        elif (
                            isinstance(raw_wins, (int, float)) and isinstance(raw_total, (int, float)) and raw_total > 0
                        ):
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
                    except Exception:
                        pass
            return format_crystallized_slip(items)
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_vix_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService

        try:
            vix_rows = await TelegramQueryService.get_vix_recent(limit=5)
            if not vix_rows:
                return "[GRAFIK] *Data VIX belum tersedia.*"

            lines = ["*[GRAFIK] VIX (5 Data Terakhir)*\n"]
            for v in vix_rows:
                date_str = v.date.strftime("%d %b") if v.date else "?"
                close = f"{v.close:.2f}" if v.close is not None else "?"
                if v.close and v.close > 30:
                    icon = "[KRITIS]"
                elif v.close and v.close > 20:
                    icon = "[WASPADA]"
                else:
                    icon = "[AKTIF]"
                lines.append(f"{icon} `{date_str}`: VIX = *{close}*")
            return "\n".join(lines)
        except Exception as e:
            return f"[GAGAL] Error: {e}"

    async def _build_tokens_text(self) -> str:
        try:
            from monika.application.analytics.token_auditor import TokenAuditor

            summary = await TokenAuditor.get_summary(hours=24)
            if not summary or summary["total_calls"] == 0:
                return "[LAPORAN] *Belum ada konsumsi token tercatat hari ini (24 jam terakhir).*"

            lines = ["*[LAPORAN] Laporan Konsumsi Token (24 Jam Terakhir)*\n"]
            lines.append(f"• *Total Panggilan*: {summary['total_calls']:,} calls")
            lines.append(f"• *Total Input*: {summary['input_tokens']:,} tokens")
            lines.append(f"• *Total Output*: {summary['output_tokens']:,} tokens")
            lines.append(f"• *Total Akumulasi*: {summary['total_tokens']:,} tokens")
            if summary["cached_tokens"] > 0:
                lines.append(
                    f"• *Prompt Caching*: {summary['cached_tokens']:,} tokens ({summary['cache_hit_rate_pct']:.1f}% hemat)"
                )
            lines.append(f"• *Estimasi Biaya*: `${summary['total_cost_usd']:.4f} USD`\n")

            # Subsystem Breakdown
            subsystems = await TokenAuditor.get_subsystem_breakdown(hours=24)
            if subsystems:
                lines.append("*• Berdasarkan Subsystem:*")
                for s in subsystems[:6]:
                    lines.append(
                        f"  • *{s['subsystem']}*: {s['sum_total']:,} tokens (${s['sum_cost_usd']:.4f} | {s['pct_cost']:.1f}%)"
                    )
                lines.append("")

            # Top Roles Breakdown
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

    async def _build_credits_text(self) -> str:
        try:
            from monika.application.services.telegram_query_service import TelegramQueryService

            rep = await TelegramQueryService.get_credit_report()

            lines = ["*[KUOTA] LAPORAN SISA KREDIT & KUOTA API*\n"]

            # 1. Live Provider Balances (Tier Berbayar)
            lines.append("*• Saldo Live Provider (Tier Berbayar):*")

            # OpenRouter Paid Key
            or_data = rep.get("openrouter", {})
            paid_status = or_data.get("paid_key", {})
            if paid_status.get("status") == "ok":
                rem = paid_status.get("remaining_usd", 0.0)
                tot = paid_status.get("total_credits_usd", 0.0)
                usg = paid_status.get("total_usage_usd", 0.0)
                lines.append(
                    f"• *OpenRouter (Paid Key)*: `${rem:.2f} USD` tersisa (Total: `${tot:.2f}` | Terpakai: `${usg:.2f}`)"
                )
            elif paid_status.get("status") == "insufficient_credits":
                lines.append("• *OpenRouter (Paid Key)*: [PERINGATAN] `$0.00 USD` (Saldo top-up habis)")
            elif not paid_status.get("configured"):
                lines.append("• *OpenRouter (Paid Key)*: _OPENROUTER_PAID_API_KEY belum disetel_")
            else:
                lines.append(f"• *OpenRouter (Paid Key)*: [PERINGATAN] Status: {paid_status.get('message', 'Error')}")

            # DeepSeek
            ds_data = rep.get("deepseek", {})
            if ds_data.get("status") == "ok":
                tot_bal = ds_data.get("total_balance_usd", 0.0)
                top_bal = ds_data.get("topped_up_balance_usd", 0.0)
                grant_bal = ds_data.get("granted_balance_usd", 0.0)
                lines.append(
                    f"• *DeepSeek*: `${tot_bal:.2f} USD` tersisa (Top-up: `${top_bal:.2f}` | Bonus: `${grant_bal:.2f}`)"
                )
            elif ds_data.get("status") == "unconfigured":
                lines.append("• *DeepSeek*: _API Key tidak aktif / opsional_")
            else:
                lines.append(f"• *DeepSeek*: [PERINGATAN] Status: {ds_data.get('message', 'Error')}")

            lines.append("")

            # 2. Pool Kunci Gratisan OpenRouter (Free Tier Models)
            free_keys = or_data.get("free_keys", {})
            if free_keys.get("configured_count", 0) > 0:
                act = free_keys.get("active_count", 0)
                cfg = free_keys.get("configured_count", 0)
                icon = "[AKTIF]" if act == cfg else ("[WASPADA]" if act > 0 else "[KRITIS]")
                lines.append("*• Pool Kunci Gratisan OpenRouter (Free Tier Models):*")
                lines.append(
                    f"{icon} *OpenRouter Free Keys*: `{act} / {cfg}` Kunci Aktif & Siap (`is_free_tier: true`)"
                )
                lines.append("")

            # 3. Sisa Kuota Harian Free Tier (Hari ini)
            quotas = rep.get("quotas", {})
            if quotas:
                lines.append("*• Sisa Kuota Harian Free Tier (Hari Ini):*")
                key_models = list(quotas.keys())
                for km in key_models:
                    if km in quotas:
                        q = quotas[km]
                        icon = "[AKTIF]" if q["pct_used"] < 70 else ("[WASPADA]" if q["pct_used"] < 90 else "[KRITIS]")
                        lines.append(
                            f"{icon} `{km}`: *{q['remaining_calls']}* / {q['rpd_limit']} RPD tersisa ({q['used_calls']} calls)"
                        )
                lines.append("")

            # 3. Akumulasi Pengeluaran Bulan Ini
            expenses = rep.get("expenses", {})
            if expenses:
                m_str = expenses.get("month_str", "Bulan Ini")
                tot_cost = expenses.get("total_month_usd", 0.0)
                tot_calls = expenses.get("total_month_calls", 0)
                lines.append(f"*• Akumulasi Pengeluaran ({m_str}):* `${tot_cost:.4f} USD` ({tot_calls:,} calls)")
                by_prov = expenses.get("by_provider", {})
                for prov, pdata in sorted(by_prov.items(), key=lambda x: x[1].get("cost_usd", 0), reverse=True):
                    lines.append(
                        f"  • *{prov.title()}*: `${pdata['cost_usd']:.4f}` ({pdata['calls']} calls, {pdata['tokens']:,} tok)"
                    )

            return "\n".join(lines)
        except Exception as e:
            return f"[GAGAL] Error Credit Balance Tracker: {e}"

    @staticmethod
    def _balance_markdown_chunk(chunk: str) -> str:
        """Ensure any unclosed markdown tags within a single chunk are closed safely."""
        if not chunk:
            return ""

        # 1. Balance code blocks (```)
        cb_matches = re.findall(r"```(\w*)", chunk)
        if len(cb_matches) % 2 == 1:
            chunk += "\n```"

        # 2. Balance inline code (`)
        no_cb = re.sub(r"```.*?```", "", chunk, flags=re.DOTALL)
        if no_cb.count("`") % 2 == 1:
            chunk += "`"

        # 3. Balance bold (*) outside code blocks and inline code
        no_cb = re.sub(r"```.*?```", "", chunk, flags=re.DOTALL)
        no_inline = re.sub(r"`.*?`", "", no_cb, flags=re.DOTALL)
        if no_inline.count("*") % 2 == 1:
            chunk += "*"

        # 4. Balance italic (_) outside code blocks and inline code
        no_cb = re.sub(r"```.*?```", "", chunk, flags=re.DOTALL)
        no_inline = re.sub(r"`.*?`", "", no_cb, flags=re.DOTALL)
        if no_inline.count("_") % 2 == 1:
            chunk += "_"

        return chunk

    @staticmethod
    def _balance_html_chunk(chunk: str) -> tuple[str, str]:
        """Balances unclosed HTML tags for a split chunk, returning (balanced_chunk, resume_prefix)."""
        tag_pattern = re.compile(r"<\s*(/?)\s*([a-zA-Z0-9]+)(?:\s+[^>]*)?>")
        stack: list[str] = []
        VOID_TAGS = {"br", "hr", "img"}

        for m in tag_pattern.finditer(chunk):
            is_close = bool(m.group(1))
            tag_name = m.group(2).lower()
            if tag_name in VOID_TAGS:
                continue

            if not is_close:
                stack.append(tag_name)
            else:
                if tag_name in stack:
                    for idx in range(len(stack) - 1, -1, -1):
                        if stack[idx] == tag_name:
                            stack.pop(idx)
                            break

        if not stack:
            return chunk, ""

        closers = "".join(f"</{t}>" for t in reversed(stack))
        openers = "".join(f"<{t}>" for t in stack)
        return chunk + closers, openers

    @staticmethod
    def _chunk_text(
        text: str,
        max_len: int = 4000,
        sanitize_format: bool = False,
        is_html: bool = False,
    ) -> list[str]:
        """Split text into Telegram-safe chunks while preserving formatting boundaries."""
        if not text:
            return []
        if sanitize_format:
            from monika.interfaces.telegram.chat_agent import _sanitize_telegram_format

            text = _sanitize_telegram_format(text)

        balance_fn = (lambda s: s) if is_html else TelegramFormatterMixin._balance_markdown_chunk
        if len(text) <= max_len:
            return [balance_fn(text)]

        chunks = []
        remaining = text

        while remaining:
            if len(remaining) <= max_len:
                chunks.append(balance_fn(remaining))
                break

            # Find best split point (prefer double newline, then single newline, then space)
            split_at = remaining.rfind("\n\n", 0, max_len)
            if split_at != -1 and split_at >= max_len // 2:
                split_len = split_at + 2
            else:
                split_at = remaining.rfind("\n", 0, max_len)
                if split_at != -1 and split_at >= max_len // 3:
                    split_len = split_at + 1
                else:
                    split_at = remaining.rfind(" ", 0, max_len)
                    if split_at != -1 and split_at >= max_len // 3:
                        split_len = split_at + 1
                    else:
                        split_len = max_len

            chunk = remaining[:split_len].rstrip()
            next_remaining = remaining[split_len:].lstrip()

            if is_html:
                chunk, reopen_prefix = TelegramFormatterMixin._balance_html_chunk(chunk)
                if reopen_prefix:
                    next_remaining = reopen_prefix + next_remaining
            else:
                # Balance code blocks (```)
                cb_matches = re.findall(r"```(\w*)", chunk)
                if len(cb_matches) % 2 == 1:
                    last_cb = list(re.finditer(r"```(\w*)", chunk))[-1]
                    lang = last_cb.group(1) or ""
                    chunk += "\n```"
                    next_remaining = f"```{lang}\n" + next_remaining

                # Balance inline code (`)
                no_cb = re.sub(r"```.*?```", "", chunk, flags=re.DOTALL)
                no_cb = re.sub(r"```.*$", "", no_cb, flags=re.DOTALL)
                if no_cb.count("`") % 2 == 1:
                    chunk += "`"
                    next_remaining = "`" + next_remaining

                # Balance bold (*)
                no_inline = re.sub(r"`.*?`", "", no_cb)
                if no_inline.count("*") % 2 == 1:
                    chunk += "*"
                    next_remaining = "*" + next_remaining

                # Balance italic (_)
                if no_inline.count("_") % 2 == 1:
                    chunk += "_"
                    next_remaining = "_" + next_remaining

            chunks.append(chunk)
            remaining = next_remaining

        return chunks

    async def _build_weekly_report(self) -> str:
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
                    lines.append(
                        f"  {source}: {d['win_rate']}% WR ({d['trades']} trades, avg {d['avg_pnl_pct']:+.3f}%)"
                    )

            return "\n".join(lines)
        except Exception as e:
            return f"[GAGAL] Error generating report: {e}"


__all__ = ["TelegramFormatterMixin"]
