# ==============================================================================
# File: interfaces/cli/harness_audit.py
# ==============================================================================

"""Standalone CLI entry point for the hermetic agent-harness audit suite.

Examples:
    python -m monika.interfaces.cli.harness_audit
    python -m monika.interfaces.cli.harness_audit --json --output harness_audit.json
    python -m monika.interfaces.cli.harness_audit --strict   # CI gate after ratchet
"""

from __future__ import annotations

import argparse
from dataclasses import replace
import sys
from pathlib import Path

from monika.application.evals.harness_audit import (
    report_to_json,
    run_full_harness_audit,
    run_harness_audit,
    run_sandboxed_evals_audit,
)
from monika.interfaces.cli.platform_compat import ensure_utf8_streams


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Hermetic agent-harness invariant audit")
    parser.add_argument("--json", action="store_true", help="Print the full report as JSON")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero when any invariant fails")
    parser.add_argument(
        "--include-wiring",
        action="store_true",
        help="Also run extended Wave 1-4 runtime wiring and capability probes",
    )
    parser.add_argument(
        "--include-sandboxed",
        action="store_true",
        help="Also run 8 sandboxed E2E eval scenarios, MAST-14 gate, and Probes 1-28",
    )
    parser.add_argument("--output", default=None, help="Write the JSON report to this path")
    return parser


async def async_main(argv: list[str] | None = None) -> int:
    """Async entry point safe for invocation inside an active CLI event loop."""
    args = _build_parser().parse_args(argv)

    ensure_utf8_streams()
    from monika.application.bootstrap import ensure_risk_ports_registered

    ensure_risk_ports_registered()
    report = await (run_full_harness_audit() if args.include_wiring else run_harness_audit())
    if getattr(args, "include_sandboxed", False):
        sbx = await run_sandboxed_evals_audit()
        report = replace(
            report,
            checks=[*report.checks, *sbx.checks],
            duration_ms=round(report.duration_ms + sbx.duration_ms, 2),
        )
    payload = report_to_json(report)

    if args.output:
        from monika.interfaces.cli.context import validate_cli_export_path

        out_path = validate_cli_export_path(str(args.output))
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(payload, encoding="utf-8")

    if args.json:
        print(payload)
    else:
        print(f"Harness audit v1 — {report.passed}/{len(report.checks)} checks passed in {report.duration_ms} ms")
        for check in report.checks:
            marker = "PASS" if check.passed else "FAIL"
            print(f"[{marker}] {check.check_id}: {check.title}")
            if not check.passed:
                print(f"       {check.detail}")

    return 1 if args.strict and not report.all_passed else 0


def main(argv: list[str] | None = None) -> int:
    """Synchronous entry point for standalone invocation."""
    import asyncio

    return asyncio.run(async_main(argv))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
