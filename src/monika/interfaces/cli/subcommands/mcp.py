# ==============================================================================
# File: cli/subcommands/mcp.py
# ==============================================================================

"""
MCP Server Subcommand for Monika.
Exposes Monika trading capabilities to external MCP clients (Cursor, Claude Desktop, Antigravity).
"""

import argparse

from monika.interfaces.cli.subcommands._parsers import build_mcp_subparser
from monika.interfaces.cli.subcommands.base import Subcommand


class McpSubcommand(Subcommand):
    name = "mcp"
    description = "Expose Monika as a Model Context Protocol (MCP) server."

    def register_subparser(self, subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
        return build_mcp_subparser(subparsers)

    async def execute(self, args: argparse.Namespace) -> int:
        import logging
        import sys

        from monika.interfaces.cli.context import silence_cli_console_logs

        silence_cli_console_logs()
        for handler in logging.getLogger().handlers:
            if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
                handler.setStream(sys.stderr)

        from monika.application.services.onboarding_service import OnboardingService
        from monika.core.config.settings import load_settings

        cfg = load_settings(getattr(args, "config", None))
        await OnboardingService.run_mcp_stdio(cfg)
        return 0
