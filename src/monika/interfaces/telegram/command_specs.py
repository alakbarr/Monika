"""
SSOT CommandSpec Definitions & CommandType Enum for Telegram Bot.
Re-exports canonical definitions from `monika.core.config.operator_commands`.
"""

from __future__ import annotations

from monika.core.config.operator_commands import (
    CLI_COMMAND_SPECS,
    CliCommandSpec,
    CommandSpec,
    CommandType,
    DEFAULT_COMMAND_SPECS,
    catalog_for_operator,
    format_quick_operator_commands,
)

__all__ = [
    "CLI_COMMAND_SPECS",
    "CliCommandSpec",
    "CommandSpec",
    "CommandType",
    "DEFAULT_COMMAND_SPECS",
    "catalog_for_operator",
    "format_quick_operator_commands",
]
