"""Startup latency and import-isolation budget tests for Monika CLI."""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import time


def _clean_cli_env() -> dict[str, str]:
    """Strip coverage subprocess hooks so cold-start import & latency probes remain hermetic under CI coverage."""
    env = os.environ.copy()
    env.pop("COVERAGE_PROCESS_START", None)
    env.pop("COVERAGE_FILE", None)
    return env


def test_cli_help_does_not_import_heavy_modules() -> None:
    """Running parse_args(['--help']) in a clean process must not load heavy or logging modules."""
    probe = (
        "import json, sys\n"
        "from monika.interfaces.cli.commands.parser import parse_args\n"
        "try:\n"
        "    parse_args(['--help'])\n"
        "except SystemExit:\n"
        "    pass\n"
        "forbidden = ['logging', 'traceback', 'difflib', 'threading', 'shutil', 'sqlalchemy', "
        "'pydantic', 'aiohttp', 'rich', 'monika.infrastructure']\n"
        "loaded = [m for m in forbidden if any(k == m or k.startswith(m + '.') for k in sys.modules)]\n"
        "print(json.dumps(loaded))\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=True,
        env=_clean_cli_env(),
    )
    last_line = res.stdout.strip().splitlines()[-1]
    loaded_forbidden = json.loads(last_line)
    assert loaded_forbidden == [], f"Forbidden heavy modules loaded on --help: {loaded_forbidden}"


def test_cli_main_help_does_not_import_heavy_modules() -> None:
    """Running monika.interfaces.cli.main.run() with --help must not load logging or heavy modules."""
    probe = (
        "import json, sys\n"
        "sys.argv = ['monika', '--help']\n"
        "from monika.interfaces.cli.main import run\n"
        "try:\n"
        "    run()\n"
        "except SystemExit:\n"
        "    pass\n"
        "forbidden = ['logging', 'traceback', 'difflib', 'threading', 'shutil', 'sqlalchemy', "
        "'pydantic', 'aiohttp', 'rich', 'monika.infrastructure']\n"
        "loaded = [m for m in forbidden if any(k == m or k.startswith(m + '.') for k in sys.modules)]\n"
        "print(json.dumps(loaded))\n"
    )
    res = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        check=True,
        env=_clean_cli_env(),
    )
    last_line = res.stdout.strip().splitlines()[-1]
    loaded_forbidden = json.loads(last_line)
    assert loaded_forbidden == [], f"Forbidden heavy modules loaded on cli.main --help: {loaded_forbidden}"


def test_cli_help_wall_clock_budget() -> None:
    """Median wall-clock startup latency of `monika --help` across 3 runs must stay within 400 ms budget."""
    env = _clean_cli_env()
    # Warm OS filesystem cache once before measuring 3 runs
    subprocess.run(
        [sys.executable, "-m", "monika.interfaces.cli.main", "--help"],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    timings_ms: list[float] = []
    for _ in range(3):
        t0 = time.perf_counter()
        res = subprocess.run(
            [sys.executable, "-m", "monika.interfaces.cli.main", "--help"],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert "AI Trading Agent CLI Interface" in res.stdout
        timings_ms.append(elapsed_ms)

    median_ms = statistics.median(timings_ms)
    assert median_ms < 400.0, f"CLI --help median {median_ms:.1f}ms exceeded 400ms budget (runs={timings_ms})"


def test_cli_version_fast_path() -> None:
    """CLI --version exits 0 quickly and prints package version."""
    res = subprocess.run(
        [sys.executable, "-m", "monika.interfaces.cli.main", "--version"],
        capture_output=True,
        text=True,
        check=True,
        env=_clean_cli_env(),
    )
    assert "monika" in res.stdout.lower()
