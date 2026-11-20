# ==============================================================================
# File: cli/subcommands/mcp.py
# ==============================================================================

"""
MCP Server Subcommand for Monika.
Exposes Monika trading capabilities to external MCP clients (Cursor, Claude Desktop, Antigravity).
"""

import argparse

from monika.interfaces.cli.subcommands.base import Subcommand


class McpSubcommand(Subcommand):
    name = "mcp"
    description = "Expose Monika as a Model Context Protocol (MCP) server."

    def register_subparser(self, subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
        if "mcp" in subparsers.choices:
            return subparsers.choices["mcp"]
        parser = subparsers.add_parser("mcp", help="Start Monika MCP stdio server.")
        parser.add_argument("--config", default=None, help="Custom settings YAML path.")
        return parser

    async def execute(self, args: argparse.Namespace) -> int:
        import logging
        import sys

        from monika.interfaces.cli.context import silence_cli_console_logs

        silence_cli_console_logs()
        for handler in logging.getLogger().handlers:
            if isinstance(handler, logging.StreamHandler) and not isinstance(handler, logging.FileHandler):
                handler.setStream(sys.stderr)

        from monika.application.bootstrap import ensure_infra_ports_registered
        from monika.core.config.settings import load_settings
        from monika.infrastructure.mcp.dispatcher import MonikaMcpDispatcher

        cfg = load_settings(getattr(args, "config", None))
        ensure_infra_ports_registered(cfg)
        dispatcher = MonikaMcpDispatcher(settings=cfg)
        await dispatcher.run_stdio()
        return 0
