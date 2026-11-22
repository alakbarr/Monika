# ==============================================================================
# File: interfaces/telegram/handlers/system_commands.py
# ==============================================================================

"""
System, Analytics, and Governance Commands Group Descriptors & Forwarding Adapter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

from telegram import Update
from telegram.ext import ContextTypes

from monika.interfaces.telegram.base import _TelegramBotMixinBase
from monika.interfaces.telegram.controllers import system_analytics, system_ops


@dataclass(frozen=True)
class SystemCommandDescriptor:
    name: str
    admin_only: bool
    description: str
    usage: str


SYSTEM_COMMAND_DESCRIPTORS: Dict[str, SystemCommandDescriptor] = {
    "start": SystemCommandDescriptor("start", False, "Inisialisasi bot dan panduan awal", "/start"),
    "help": SystemCommandDescriptor("help", False, "Daftar panduan seluruh perintah bot", "/help"),
    "stats": SystemCommandDescriptor("stats", False, "Statistik performa trading dan metrik akurasi", "/stats"),
    "cost": SystemCommandDescriptor("cost", False, "Rincian biaya API token LLM", "/cost"),
    "credits": SystemCommandDescriptor("credits", False, "Sisa kuota dan billing provider LLM", "/credits"),
    "edge": SystemCommandDescriptor("edge", False, "Evaluasi edge kuantitatif dan expectancy R", "/edge"),
    "calibration": SystemCommandDescriptor(
        "calibration", False, "Kalibrasi probabilitas dan Brier score", "/calibration"
    ),
    "tokens": SystemCommandDescriptor("tokens", False, "Penggunaan token per provider dan model", "/tokens"),
    "report": SystemCommandDescriptor("report", False, "Laporan mingguan ringkas performa agent", "/report"),
    "tearsheet": SystemCommandDescriptor(
        "tearsheet", False, "Quant tearsheet institusional: Sharpe, Sortino, Calmar", "/tearsheet"
    ),
    "history": SystemCommandDescriptor("history", False, "Riwayat 10 transaksi dan aktivitas terakhir", "/history"),
    "risk": SystemCommandDescriptor("risk", False, "Ringkasan metrik risiko dan drawdown", "/risk"),
    "risk_deep": SystemCommandDescriptor(
        "risk_deep", False, "Audit risiko mendalam: VaR, CVaR, dan margin", "/risk_deep"
    ),
    "approvals": SystemCommandDescriptor(
        "approvals", True, "Daftar proposal trade yang memerlukan approval", "/approvals"
    ),
    "backtest": SystemCommandDescriptor(
        "backtest", True, "Jalankan simulasi backtest historis", "/backtest [simbol] [hari]"
    ),
    "profile": SystemCommandDescriptor(
        "profile", True, "Lihat atau pilih profil strategi quant", "/profile [a|b|c|ai_only] [hybrid|quant_profile]"
    ),
    "pair": SystemCommandDescriptor("pair", False, "Otentikasi dan pairing akun Telegram dengan bot", "/pair [kode]"),
}


class TelegramSystemCommandsMixin(_TelegramBotMixinBase):
    """Thin backward-compatible forwarding mixin delegating to system controllers."""

    async def _cmd_status(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await system_ops.cmd_status(self, update, ctx)

    async def _cmd_positions(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        await system_ops.cmd_positions(self, update, ctx)


for _mod in (system_ops, system_analytics):
    for _name in dir(_mod):
        if _name.startswith("cmd_"):
            _fn = getattr(_mod, _name)
            if callable(_fn):
                setattr(TelegramSystemCommandsMixin, f"_{_name}", _fn)

__all__ = ["SYSTEM_COMMAND_DESCRIPTORS", "SystemCommandDescriptor", "TelegramSystemCommandsMixin"]
