# ==============================================================================
# File: interfaces/telegram/handlers/__init__.py
# ==============================================================================

"""
Telegram Bot Handlers Package.
Provides modular command descriptors, categories, and routing maps.
"""

from monika.interfaces.telegram.handlers.trading_commands import (
    TRADING_COMMAND_DESCRIPTORS,
    CommandDescriptor,
    TelegramTradingCommands,
    execute_trading_command,
)

__all__ = [
    "CommandDescriptor",
    "TRADING_COMMAND_DESCRIPTORS",
    "execute_trading_command",
    "TelegramTradingCommands",
    "TelegramTradingCommandsMixin",
]

TelegramTradingCommandsMixin = TelegramTradingCommands
