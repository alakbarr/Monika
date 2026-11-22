# ==============================================================================
# File: interfaces/telegram/handlers/market_commands.py
# ==============================================================================

"""
Market Intelligence & Quantitative Commands Group Descriptors & Forwarding Adapter.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

from telegram import Update

from monika.interfaces.telegram.base import _TelegramBotMixinBase
from monika.interfaces.telegram.controllers import market_charts, market_intel


@dataclass(frozen=True)
class MarketCommandDescriptor:
    name: str
    admin_only: bool
    description: str
    usage: str


MARKET_COMMAND_DESCRIPTORS: Dict[str, MarketCommandDescriptor] = {
    "status": MarketCommandDescriptor(
        "status", False, "Status portofolio, agent state, dan risk invariants", "/status"
    ),
    "positions": MarketCommandDescriptor(
        "positions", False, "Daftar posisi aktif di MT5 dan unrealized PnL", "/positions"
    ),
    "brief": MarketCommandDescriptor("brief", False, "Fundamental brief makroekonomi terkini", "/brief"),
    "analysis": MarketCommandDescriptor(
        "analysis", False, "Analisis teknikal dan fundamental mendalam per simbol", "/analysis <simbol>"
    ),
    "pipeline": MarketCommandDescriptor("pipeline", False, "Status pipeline siklus LangGraph", "/pipeline"),
    "vix": MarketCommandDescriptor("vix", False, "Volatilitas pasar dan level VIX terkini", "/vix"),
    "fedwatch": MarketCommandDescriptor("fedwatch", False, "Probabilitas suku bunga FedWatch CME", "/fedwatch"),
    "yields": MarketCommandDescriptor("yields", False, "Kurva yield US Treasury dan spread 10Y-2Y", "/yields"),
    "macro_weekly": MarketCommandDescriptor(
        "macro_weekly", False, "Outlook makroekonomi mingguan terperinci", "/macro_weekly"
    ),
    "weekly_macro": MarketCommandDescriptor(
        "weekly_macro", False, "Alias untuk outlook makro mingguan", "/weekly_macro"
    ),
    "fear_greed": MarketCommandDescriptor("fear_greed", False, "Indeks Fear & Greed pasar global", "/fear_greed"),
    "cot": MarketCommandDescriptor("cot", False, "Laporan CFTC Commitments of Traders terkini", "/cot <simbol>"),
    "calendar": MarketCommandDescriptor("calendar", False, "Kalender rilis data ekonomi high-impact", "/calendar"),
    "smc": MarketCommandDescriptor("smc", False, "Zona Smart Money Concepts: Order Blocks dan FVG", "/smc <simbol>"),
    "factors": MarketCommandDescriptor(
        "factors", False, "Faktor konfluensi dan scoring multi-timeframe", "/factors <simbol>"
    ),
    "alpha": MarketCommandDescriptor("alpha", False, "Sinyal Alpha Zoo formula kuantitatif", "/alpha <simbol>"),
    "chart": MarketCommandDescriptor("chart", False, "Generate chart dan visualisasi harga", "/chart <simbol>"),
}


class TelegramMarketCommandsMixin(_TelegramBotMixinBase):
    """Thin backward-compatible forwarding mixin delegating to market controllers."""

    async def _run_backtest_and_notify(
        self, update: Update, days: int, mode: str = "full", initial_equity: float = 10000
    ) -> None:
        await market_charts.run_backtest_and_notify(self, update, days, mode=mode, initial_equity=initial_equity)


for _mod in (market_intel, market_charts):
    for _name in dir(_mod):
        if _name.startswith("cmd_"):
            _fn = getattr(_mod, _name)
            if callable(_fn):
                setattr(TelegramMarketCommandsMixin, f"_{_name}", _fn)

__all__ = ["MARKET_COMMAND_DESCRIPTORS", "MarketCommandDescriptor", "TelegramMarketCommandsMixin"]
