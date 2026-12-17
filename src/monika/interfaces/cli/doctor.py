# ==============================================================================
# Package: monika.interfaces.cli
# File: doctor.py
# Description: Comprehensive CLI diagnostic and self-healing telemetry presentation.
# ==============================================================================

"""
CLI presentation layer for Monika System Doctor.
Delegates diagnostic checks to `monika.application.diagnostics.doctor.SystemDoctor` and renders
rich console tables and stamps.
"""

from __future__ import annotations

import logging
from typing import List, Optional

from monika.application.diagnostics.doctor import (
    DiagnosticItem,
    SystemDoctor as CoreSystemDoctor,
)
from monika.interfaces.cli.theme import (
    BRASS,
    LEDGER_BOX,
    PAPER,
    PHOSPHOR_AMBER,
    get_console,
    stamp_err,
    stamp_info,
    stamp_ok,
    stamp_warn,
)

logger = logging.getLogger("Monika.Interfaces.CLI.Doctor")


class CliSystemDoctor(CoreSystemDoctor):
    """CLI specialization of SystemDoctor that renders rich terminal reports."""

    def render_report(self, *, json_output: bool = False) -> int:
        """Render rich console report (or pure JSON). Returns exit code (0 if OK/WARN, 1 if any FAIL)."""
        has_fail = any(item.status not in ("OK", "FIXED", "WARN", "INFO") for item in self.diagnostics)
        if json_output:
            import json
            import sys

            payload = {
                "healthy": not has_fail,
                "diagnostics": [
                    {
                        "category": item.category,
                        "name": item.name,
                        "status": item.status,
                        "message": item.message,
                        "details": item.details,
                    }
                    for item in self.diagnostics
                ],
            }
            sys.stdout.write(json.dumps(payload, indent=2) + "\n")
            return 1 if has_fail else 0

        from rich.markup import escape
        from rich.table import Table

        console = get_console()
        is_compact = console.width < 85
        table = Table(
            title=f"[{PHOSPHOR_AMBER}]MONIKA SYSTEM DOCTOR (UNIFIED DIAGNOSTIC REPORT)[/]",
            box=LEDGER_BOX,
            header_style=f"bold {PHOSPHOR_AMBER}",
        )
        if is_compact:
            table.add_column("Cat", style=f"bold {BRASS}", width=8, no_wrap=True)
            table.add_column("Check", style=PAPER, width=14, no_wrap=True)
            table.add_column("Stat", justify="center", width=8, no_wrap=True)
            table.add_column("Details", style=PAPER, no_wrap=False, ratio=3)
        else:
            table.add_column("Category", style=f"bold {BRASS}", width=14)
            table.add_column("Component", style=PAPER, width=24)
            table.add_column("Status", justify="center", width=12)
            table.add_column("Message", style=PAPER, no_wrap=False, ratio=3)

        for item in self.diagnostics:
            if item.status == "OK":
                st = stamp_ok("PASS")
            elif item.status == "FIXED":
                st = stamp_ok("FIXED")
            elif item.status == "WARN":
                st = stamp_warn("WARN")
            elif item.status == "INFO":
                st = stamp_info("INFO")
            else:
                st = stamp_err("FAIL")

            table.add_row(
                escape(str(item.category)),
                escape(str(item.name)),
                st,
                escape(str(item.message)),
            )
            if item.details and (self.verbose or item.status in ("FAIL", "WARN")):
                table.add_row("", "", "", f"[dim]{escape(str(item.details))}[/]")

        console.print()
        console.print(table)
        console.print()

        if has_fail:
            console.print(
                f"[{PHOSPHOR_AMBER}]One or more critical checks failed. Resolve FAIL items before starting live trading.[/]\n"
            )
            return 1
        else:
            console.print(f"{stamp_ok('SYSTEM HEALTHY')} All core diagnostic checks passed. System ready.\n")
            return 0


__all__ = ["DiagnosticItem", "CliSystemDoctor"]
