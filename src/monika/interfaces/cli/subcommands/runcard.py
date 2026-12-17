# ==============================================================================
# File: cli/subcommands/runcard.py
# ==============================================================================

"""
Cryptographic Run Card Subcommand.
Generates and verifies tamper-evident execution run cards.
"""

import argparse
import asyncio
import json
from pathlib import Path

from monika.interfaces.cli.subcommands.base import Subcommand
from monika.interfaces.cli.theme import get_console, stamp_err, stamp_info, stamp_ok, stamp_warn


class RunCardSubcommand(Subcommand):
    name = "runcard"
    description = "Generate and verify cryptographic execution run cards."

    def register_subparser(self, subparsers: argparse._SubParsersAction) -> argparse.ArgumentParser:
        parser = subparsers.add_parser("runcard", help="Cryptographic Run Card management.")
        sub = parser.add_subparsers(dest="runcard_action")

        gen_p = sub.add_parser("generate", help="Generate signed cryptographic run card.")
        gen_p.add_argument("--output", default="run_card.json", help="Destination path for run_card.json.")

        ver_p = sub.add_parser("verify", help="Verify integrity and signature of a run card.")
        ver_p.add_argument("--input", default="run_card.json", help="Path to run_card.json.")

        return parser

    async def execute(self, args: argparse.Namespace) -> int:
        from rich.markup import escape

        action = getattr(args, "runcard_action", None) or "generate"
        console = get_console()

        from monika.core.config.settings import load_settings
        from monika.core.telemetry.run_card import RunCardGenerator

        if action == "generate":
            out_path = getattr(args, "output", "run_card.json")
            console.print(f"{stamp_info('RUNCARD')} Generating signed execution run card...")
            try:
                cfg = load_settings(getattr(args, "config", None)) if getattr(args, "config", None) else load_settings()
            except Exception as exc:
                console.print(f"{stamp_err('ERROR')} Failed to load configuration (fail-closed): {escape(str(exc))}")
                return 1

            card = RunCardGenerator.generate(settings=cfg, output_path=out_path)
            console.print(f"{stamp_ok('SUCCESS')} Run card created at `{escape(str(out_path))}`.")
            console.print(f"  • Run ID: [bold cyan]{escape(str(card['run_id']))}[/bold cyan]")
            console.print(f"  • Git Commit: {escape(str(card.get('git_info', {}).get('commit_hash', '')[:8]))}")
            console.print(f"  • Signature: [green]{escape(str(card.get('signature', '')[:16]))}...[/green]")
            return 0

        elif action == "verify":
            in_path = getattr(args, "input", "run_card.json")
            p = Path(in_path)
            if not await asyncio.to_thread(lambda path=p: path.exists() and path.is_file()):
                console.print(f"{stamp_err('ERROR')} File not found: `{escape(str(in_path))}`.")
                return 1

            console.print(f"{stamp_info('RUNCARD')} Verifying `{escape(str(in_path))}`...")
            try:
                card = RunCardGenerator.load(in_path)
                ok, reason = RunCardGenerator.verify(card)
            except Exception as exc:
                console.print(f"{stamp_err('FAILED')} Could not parse run card: {escape(str(exc))}")
                return 1
            if ok:
                console.print(f"{stamp_ok('VERIFIED')} {escape(str(reason))}")
                console.print(f"  • Run ID: {escape(str(card.get('run_id')))}")
                console.print(f"  • Timestamp: {escape(str(card.get('timestamp')))}")
                console.print(f"  • Mode: {escape(str(card.get('config_fingerprint', {}).get('trading_mode')))}")
                return 0
            else:
                console.print(f"{stamp_err('FAILED')} {escape(str(reason))}")
                return 1

        else:
            console.print(
                f"{stamp_warn('UNKNOWN')} Unknown runcard action: '{escape(str(action))}'. Use generate or verify."
            )
            return 2
