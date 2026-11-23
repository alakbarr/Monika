# ==============================================================================
# File: interfaces/telegram/handlers/trading_commands.py
# ==============================================================================

"""
Trading Operations Command Group Descriptors & Forwarding Adapter for Telegram Bot.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict

from monika.interfaces.telegram.base import _TelegramBotBase
from monika.interfaces.telegram.controllers import trading_control, trading_orders, trading_overrides


@dataclass(frozen=True)
class CommandDescriptor:
    name: str
    admin_only: bool
    description: str
    usage: str


TRADING_COMMAND_DESCRIPTORS: Dict[str, CommandDescriptor] = {
    "pause": CommandDescriptor("pause", True, "Jeda seluruh eksekusi trading otomatis", "/pause [durasi] [alasan]"),
    "resume": CommandDescriptor("resume", True, "Lanjutkan eksekusi trading setelah dijeda", "/resume"),
    "suspend": CommandDescriptor(
        "suspend", True, "Tangguhkan trading pada simbol tertentu", "/suspend <simbol> [alasan]"
    ),
    "unsuspend": CommandDescriptor("unsuspend", True, "Cabut penangguhan trading pada simbol", "/unsuspend <simbol>"),
    "kill": CommandDescriptor("kill", True, "Emergency liquidation: tutup semua posisi dan jeda sistem", "/kill"),
    "emergency": CommandDescriptor("emergency", True, "Alias untuk kill switch darurat", "/emergency"),
    "close": CommandDescriptor("close", True, "Tutup posisi trading tertentu berdasarkan tiket", "/close <ticket>"),
    "closeall": CommandDescriptor("closeall", True, "Tutup semua posisi terbuka dengan konfirmasi", "/closeall"),
    "override": CommandDescriptor("override", True, "Override status intervensi manual", "/override <alasan>"),
    "run": CommandDescriptor("run", True, "Jalankan siklus analisis dan trading manual secara paksa", "/run"),
    "orders": CommandDescriptor("orders", False, "Daftar order aktif dan pending", "/orders"),
    "trailing": CommandDescriptor("trailing", True, "Status dan pengaturan trailing stop", "/trailing [simbol]"),
    "reconcile": CommandDescriptor("reconcile", True, "Rekonsiliasi posisi antara DB dan broker MT5", "/reconcile"),
}


async def execute_trading_command(
    command: str,
    args: list[str],
    session: Any,
    actor: str = "telegram_operator",
    broker_adapter: Any = None,
) -> Dict[str, Any]:
    """Execute trading operational command through TradingService and PortfolioService."""
    from monika.application.services.portfolio_service import PortfolioService
    from monika.application.services.trading_service import TradingService

    cmd = command.lower().strip()
    if cmd in ("kill", "emergency"):
        reason = " ".join(args) if args else "Emergency stop via Telegram"
        return await TradingService.emergency_kill(session, reason=reason, actor=actor)
    if cmd == "close":
        if not args:
            return {"success": False, "message": "Usage: /close <ticket>"}
        try:
            ticket = int(args[0])
            ok = await TradingService.close_position(
                session=session,
                ticket=ticket,
                reason="Telegram operator close",
                actor=actor,
                broker_adapter=broker_adapter,
            )
            return {"success": ok, "ticket": ticket}
        except ValueError:
            return {"success": False, "message": f"Invalid ticket: {args[0]}"}
    if cmd == "positions":
        positions = await PortfolioService.get_open_positions(session)
        return {"success": True, "count": len(positions), "positions": positions}
    return {"success": False, "message": f"Unknown trading command: {command}"}


class TelegramTradingCommands(_TelegramBotBase):
    """Thin backward-compatible forwarding mixin delegating to trading controllers."""

    async def _run_cycle_and_notify(self, update: Any) -> None:
        await trading_overrides.run_cycle_and_notify(self, update)


for _mod in (trading_control, trading_overrides, trading_orders):
    for _name in dir(_mod):
        if _name.startswith("cmd_"):
            _fn = getattr(_mod, _name)
            if callable(_fn):
                setattr(TelegramTradingCommands, f"_{_name}", _fn)

__all__ = [
    "CommandDescriptor",
    "TRADING_COMMAND_DESCRIPTORS",
    "TelegramTradingCommands",
    "TelegramTradingCommandsMixin",
    "execute_trading_command",
]

TelegramTradingCommandsMixin = TelegramTradingCommands
