# ==============================================================================
# File: interfaces/telegram/formatters/text_builders.py
# ==============================================================================

"""
Text builders and message chunking helpers for Telegram bot.
Delegates heavy telemetry/macro report construction to `report_builders.py`.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from monika.interfaces.telegram.base import _TelegramBotBase
from monika.interfaces.telegram.formatters import report_builders

logger = logging.getLogger(__name__)


class TelegramFormatter(_TelegramBotBase):
    """Formatter helpers and backward-compatible mixin adapter for TelegramBot."""

    def __init__(self, bot: Any = None) -> None:
        self._bot = bot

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
            f"<b>● MONIKA PLUG-IN HARNESS ({active_count}/{len(plugins)} ACTIVE)</b>",
            "<i>Tap any button below to toggle ON/OFF immediately:</i>\n",
        ]
        for p in plugins:
            icon = "●" if p.get("enabled") else "○"
            status = (
                "ACTIVE"
                if p.get("enabled")
                else ("DEGRADED" if str(p.get("status", "")).startswith("DEGRADED") else "DISABLED")
            )
            cat = p.get("category", "custom")
            lines.append(f"{icon} <b>{p.get('name', p['id'])}</b> <code>v{p.get('version', '1.0')}</code> [{cat}]")
            lines.append(f"   <i>Status: {status}</i> · <code>{p['id']}</code>")
        return "\n".join(lines)

    def _build_plugins_keyboard(self, plugins: list[dict]) -> InlineKeyboardMarkup:
        keyboard = []
        row = []
        for p in plugins:
            btn_icon = "●" if p.get("enabled") else "○"
            btn_label = f"{btn_icon} {p.get('name', p['id'])[:15]}"
            row.append(InlineKeyboardButton(btn_label, callback_data=f"plg:t:{p['id'][:32]}"))
            if len(row) == 2:
                keyboard.append(row)
                row = []
        if row:
            keyboard.append(row)
        keyboard.append(
            [
                InlineKeyboardButton("Marketplace Catalog", callback_data="plg:cat"),
                InlineKeyboardButton("Refresh", callback_data="plg:ref"),
            ]
        )
        return InlineKeyboardMarkup(keyboard)

    async def _build_status_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_status_slip

        target = self._bot if getattr(self, "_bot", None) is not None else self
        try:
            data = await TelegramQueryService.get_status_data(getattr(target, "execution_service", None))
            return format_status_slip(**data)
        except Exception as e:
            return f"Error loading status: {e}"

    async def _build_positions_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_positions_slip

        try:
            return format_positions_slip(await TelegramQueryService.get_open_positions())
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_brief_text(self) -> str:
        import json

        from monika.application.services.telegram_query_service import TelegramQueryService

        try:
            brief = await TelegramQueryService.get_latest_brief()
            if not brief:
                return "```\n[ NIHIL ] Belum ada fundamental brief yang dihasilkan.\n```"
            ts = brief.generated_at.strftime("%d %b %Y %H:%M UTC") if brief.generated_at else "?"
            content = brief.content_markdown or "(tidak ada konten)"
            conf = getattr(brief, "confidence", None)
            sentiment = getattr(brief, "risk_sentiment", None)
            raw_json = getattr(brief, "structured_json", None)
            structured: dict[str, Any] = {}
            if isinstance(raw_json, str) and raw_json.strip():
                try:
                    parsed = json.loads(raw_json)
                    if isinstance(parsed, dict):
                        structured = parsed
                except Exception:
                    structured = {}

            meta_parts: list[str] = []
            if sentiment:
                meta_parts.append(f"SENTIMENT: {str(sentiment).upper()}")
            if isinstance(conf, (int, float)):
                pct = conf * 100 if conf <= 1.0 else conf
                meta_parts.append(f"CONF: {pct:.0f}%")
            pillars = structured.get("council_macro_pillars")
            pillar_line = ""
            if isinstance(pillars, dict) and pillars:
                summary_bits = [
                    f"{k}={v.get('macro_regime', 'NEUTRAL')}(TW={v.get('macro_tailwind_score', 0)}/RK={v.get('macro_risk_score', 0)})"
                    for k, v in pillars.items()
                    if isinstance(v, dict)
                ]
                if summary_bits:
                    pillar_line = f"\nPILLARS: {' | '.join(summary_bits)}"
            biases = structured.get("currency_bias")
            bias_line = ""
            if isinstance(biases, dict) and biases:
                bias_bits = [f"{cur}:{str(val).upper()}" for cur, val in list(biases.items())[:8]]
                bias_line = f"\nFX BIAS: {' | '.join(bias_bits)}"
            meta_line = f"\n{' | '.join(meta_parts)}" if meta_parts else ""
            return (
                f"```\nMONIKA DISPATCH // FUNDAMENTAL BRIEF\nWAKTU: {ts}"
                f"{meta_line}{pillar_line}{bias_line}\n" + "=" * 46 + f"\n{content}\n```"
            )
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
            lines.extend(["=" * 46, "```"])
            return "\n".join(lines)
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_risk_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_risk_slip

        target = self._bot if getattr(self, "_bot", None) is not None else self
        try:
            return format_risk_slip(**await TelegramQueryService.get_risk_slip_data(target.settings))
        except Exception as e:
            return f"[ GAGAL ] Error: {e}"

    async def _build_risk_deep_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_risk_deep_slip

        target = self._bot if getattr(self, "_bot", None) is not None else self
        try:
            data = await TelegramQueryService.get_risk_deep_data(
                target.settings, execution_service=getattr(target, "execution_service", None)
            )
            return format_risk_deep_slip(
                data["scorecard"], edge_summary=data["edge_summary"], token_budget=data["token_budget"]
            )
        except Exception as e:
            return f"[ FAILED ] Error: {e}"

    async def _build_pipeline_text(self) -> str:
        target = self._bot if getattr(self, "_bot", None) is not None else self
        return await report_builders.build_pipeline_text(target)

    async def _build_approvals_text(self) -> str:
        from monika.domain.risk.approval_hub import ApprovalHub
        from monika.interfaces.telegram.message_formatter import format_approvals_slip

        try:
            return format_approvals_slip(ApprovalHub.get_instance().get_open_requests())
        except Exception as e:
            return f"[ FAILED ] Error: {e}"

    async def _build_trailing_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService
        from monika.interfaces.telegram.message_formatter import format_trailing_slip

        try:
            return format_trailing_slip(await TelegramQueryService.get_trailing_positions())
        except Exception as e:
            return f"[ FAILED ] Error: {e}"

    async def _build_reconcile_text(self) -> str:
        from monika.application.scheduler.order_reconciler import OrderReconciler
        from monika.interfaces.telegram.message_formatter import format_reconcile_slip

        target = self._bot if getattr(self, "_bot", None) is not None else self
        try:
            stats = await OrderReconciler(
                settings=target.settings, execution_service=getattr(target, "execution_service", None)
            ).reconcile_once()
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
        return await report_builders.build_playbooks_text()

    async def _build_rollback_text(self, name: str) -> str:
        return await report_builders.build_rollback_text(name)

    async def _build_crystallized_text(self) -> str:
        return await report_builders.build_crystallized_text()

    async def _build_vix_text(self) -> str:
        from monika.application.services.telegram_query_service import TelegramQueryService

        try:
            vix_rows = await TelegramQueryService.get_vix_recent(limit=5)
            if not vix_rows:
                return "<b>VIX data is not yet available.</b>"
            lines = ["<b>● VIX INDEX (LAST 5 READINGS)</b>\n"]
            for v in vix_rows:
                date_str = v.date.strftime("%d %b") if v.date else "?"
                close = f"{v.close:.2f}" if v.close is not None else "?"
                marker = "▼" if (v.close and v.close > 30) else ("▲" if (v.close and v.close > 20) else "●")
                lines.append(f"{marker} <code>{date_str}</code>: VIX = <b>{close}</b>")
            return "\n".join(lines)
        except Exception as e:
            return f"Error loading VIX readings: {e}"

    async def _build_tokens_text(self) -> str:
        return await report_builders.build_tokens_text()

    async def _build_credits_text(self) -> str:
        return await report_builders.build_credits_text()

    async def _build_weekly_report(self) -> str:
        return await report_builders.build_weekly_report()

    @staticmethod
    def _balance_markdown_chunk(chunk: str) -> str:
        """Ensure any unclosed markdown tags within a single chunk are closed safely."""
        if not chunk:
            return ""
        if len(re.findall(r"```(\w*)", chunk)) % 2 == 1:
            chunk += "\n```"
        no_cb = re.sub(r"```.*?```", "", chunk, flags=re.DOTALL)
        if no_cb.count("`") % 2 == 1:
            chunk += "`"
        no_cb = re.sub(r"```.*?```", "", chunk, flags=re.DOTALL)
        no_inline = re.sub(r"`.*?`", "", no_cb, flags=re.DOTALL)
        if no_inline.count("*") % 2 == 1:
            chunk += "*"
        if no_inline.count("_") % 2 == 1:
            chunk += "_"
        return chunk

    @staticmethod
    def _balance_html_chunk(chunk: str) -> tuple[str, str]:
        """Balances unclosed HTML tags for a split chunk, preserving opening tag attributes."""
        from monika.core.streaming.sanitizer import balance_telegram_html_chunk

        return balance_telegram_html_chunk(chunk)

    @staticmethod
    def _chunk_text(text: str, max_len: int = 4000, sanitize_format: bool = False, is_html: bool = False) -> list[str]:
        """Split text into Telegram-safe chunks while preserving formatting boundaries and max_len headroom."""
        if not text:
            return []
        if sanitize_format:
            from monika.interfaces.telegram.chat_agent import _sanitize_telegram_format

            text = _sanitize_telegram_format(text)

        from monika.core.streaming.sanitizer import balance_telegram_html

        balance_fn = balance_telegram_html if is_html else TelegramFormatter._balance_markdown_chunk
        if len(text) <= max_len:
            balanced = balance_fn(text)
            if len(balanced) <= max_len:
                return [balanced]

        # Reserve headroom so closing/reopening HTML tags never overflow max_len (4096 Telegram ceiling);
        # plain/markdown splits honor exact max_len boundaries unless a closing tag would overflow.
        effective_limit = (max(64, max_len - 96) if max_len > 128 else max(16, max_len - 16)) if is_html else max_len
        chunks = []
        remaining = text
        while remaining:
            if len(remaining) <= max_len:
                last_balanced = balance_fn(remaining)
                if len(last_balanced) <= max_len:
                    chunks.append(last_balanced)
                    break
            cut_ceiling = min(len(remaining), effective_limit)
            split_at = remaining.rfind("\n\n", 0, cut_ceiling)
            if split_at != -1 and split_at >= cut_ceiling // 2:
                split_len = split_at + 2
            else:
                split_at = remaining.rfind("\n", 0, cut_ceiling)
                if split_at != -1 and split_at >= cut_ceiling // 3:
                    split_len = split_at + 1
                else:
                    split_at = remaining.rfind(" ", 0, cut_ceiling)
                    split_len = split_at + 1 if (split_at != -1 and split_at >= cut_ceiling // 3) else cut_ceiling

            if is_html:
                # Never sever inside an opening/closing HTML tag (<...>)
                lt_idx = remaining.rfind("<", 0, split_len)
                gt_idx = remaining.rfind(">", 0, split_len)
                if lt_idx > gt_idx and lt_idx > 0:
                    split_len = lt_idx

            chunk = remaining[:split_len].rstrip()
            next_remaining = remaining[split_len:].lstrip()
            if is_html:
                chunk, reopen_prefix = TelegramFormatter._balance_html_chunk(chunk)
                if reopen_prefix:
                    next_remaining = reopen_prefix + next_remaining
            else:
                cb_matches = re.findall(r"```(\w*)", chunk)
                if len(cb_matches) % 2 == 1:
                    last_cb = list(re.finditer(r"```(\w*)", chunk))[-1]
                    chunk += "\n```"
                    next_remaining = f"```{last_cb.group(1) or ''}\n" + next_remaining
                no_cb = re.sub(r"```.*$", "", re.sub(r"```.*?```", "", chunk, flags=re.DOTALL), flags=re.DOTALL)
                if no_cb.count("`") % 2 == 1:
                    chunk += "`"
                    next_remaining = "`" + next_remaining
                no_inline = re.sub(r"`.*?`", "", no_cb)
                if no_inline.count("*") % 2 == 1:
                    chunk += "*"
                    next_remaining = "*" + next_remaining
                if no_inline.count("_") % 2 == 1:
                    chunk += "_"
                    next_remaining = "_" + next_remaining
                if len(chunk) > max_len:
                    overflow = len(chunk) - max_len
                    trimmed = max(16, split_len - overflow - 4)
                    chunk = TelegramFormatter._balance_markdown_chunk(remaining[:trimmed].rstrip())
                    next_remaining = remaining[trimmed:].lstrip()
            chunks.append(chunk)
            remaining = next_remaining
        return chunks


__all__ = ["TelegramFormatter", "TelegramFormatterMixin"]

TelegramFormatterMixin = TelegramFormatter
