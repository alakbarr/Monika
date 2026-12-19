"""Optional Linux/WSL2 Copy-on-Write fork-server zygote pytest runner.

Pre-imports heavy shared dependencies once in the parent process, then forks N CoW workers
for non-Windows test shards so RSS stays ~1.2-2.0 GB total and collection overhead collapses.
"""

from __future__ import annotations

import argparse
import json
import os
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def _preload_common_libs() -> None:
    for mod_name in ("pytest", "numpy", "pandas", "polars", "sqlalchemy", "pydantic", "fastapi", "yaml"):
        try:
            __import__(mod_name)
        except ImportError:
            continue


def _run_child(shard_files: list[str], marker: str, out_path: Path, worker_idx: int) -> int:
    import pytest

    os.environ["PYTEST_XDIST_WORKER"] = f"gw{worker_idx}"
    os.environ["MONIKA_RUST_THREADS"] = "1"
    os.environ["MONIKA_FAST_REPORT_OUT"] = str(out_path)
    return int(
        pytest.main(
            ["-n", "0", "-q", "--no-header", "-m", marker, "-p", "tests.support.monika_fast_plugin", *shard_files]
        )
    )


def main(argv: list[str] | None = None) -> int:
    if not hasattr(os, "fork"):
        print("[WSL/ZYGOTE] os.fork() is unavailable on this OS. Run scripts/fast_pytest.py --cold instead.")
        return 2
    parser = argparse.ArgumentParser(description="Fork-server CoW zygote pytest runner for Linux/WSL2.")
    parser.add_argument("--workers", type=int, default=min(12, os.cpu_count() or 4))
    parser.add_argument("--marker", default="not live and not network")
    args = parser.parse_args(argv)

    t0 = time.perf_counter()
    _preload_common_libs()
    preload_s = time.perf_counter() - t0

    files = sorted(p.relative_to(REPO_ROOT).as_posix() for p in (REPO_ROOT / "tests").rglob("test_*.py"))
    n_workers = max(1, min(args.workers, len(files)))
    shards: list[list[str]] = [files[i::n_workers] for i in range(n_workers)]

    exit_code = 0
    with tempfile.TemporaryDirectory(prefix="monika_zygote_") as tmp:
        pids: list[tuple[int, Path]] = []
        for idx, shard_files in enumerate(shards):
            out_path = Path(tmp) / f"z_{idx}.json"
            pid = os.fork()
            if pid == 0:
                code = _run_child(shard_files, args.marker, out_path, idx)
                os._exit(code)
            pids.append((pid, out_path))

        passed = failed = errors = 0
        for pid, out_path in pids:
            _, status = os.waitpid(pid, 0)
            rc = os.waitstatus_to_exitcode(status)
            if rc not in (0, 5):
                exit_code = rc or 1
            if out_path.is_file():
                data = json.loads(out_path.read_text(encoding="utf-8"))
                passed += int(data.get("passed", 0))
                failed += int(data.get("failed", 0))
                errors += int(data.get("errors", 0))

    wall_s = time.perf_counter() - t0
    print(
        f"ZYGOTE SUITE (rc={exit_code}): preload={preload_s:.2f}s wall={wall_s:.2f}s "
        f"passed={passed} failed={failed} errors={errors} workers={n_workers}"
    )
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
