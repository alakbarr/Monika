"""Duration-balanced LPT file-sharded pytest runner with honest Merkle-cached smart mode.

Usage:
    venv\\Scripts\\python.exe scripts/fast_pytest.py --cold
    venv\\Scripts\\python.exe scripts/fast_pytest.py --smart
    venv\\Scripts\\python.exe scripts/fast_pytest.py --cold --cov --workers 8
    venv\\Scripts\\python.exe scripts/fast_pytest.py --wsl
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_smart_cache() -> Any:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from tests.support import smart_cache

    return smart_cache


def _detect_free_ram_gb() -> float:
    try:
        import psutil

        return float(psutil.virtual_memory().available) / (1024**3)
    except Exception:
        return 6.0


def choose_worker_count(requested: int | None, num_files: int) -> int:
    """Pick a safe worker count that maximizes CPU utilization without Windows RAM/commit thrashing."""
    if num_files <= 1:
        return 1
    if requested is not None and requested >= 1:
        return min(requested, num_files)
    cpu_cnt = os.cpu_count() or 4
    free_gb = _detect_free_ram_gb()
    # Reserve >=3.6 GB commit/RAM headroom on Windows (e.g., TimesFM headroom guards + OS).
    if sys.platform == "win32":
        ram_cap = max(2, int(max(0.0, free_gb - 1.5) // 0.85))
        cpu_cap = max(2, min(6, cpu_cnt // 2))
    else:
        ram_cap = max(2, int(free_gb // 0.65))
        cpu_cap = max(2, min(12, cpu_cnt))
    return min(num_files, ram_cap, cpu_cap)


def discover_test_files(repo_root: Path) -> list[str]:
    tests_dir = repo_root / "tests"
    return sorted(p.relative_to(repo_root).as_posix() for p in tests_dir.rglob("test_*.py"))


def lpt_pack_shards(
    files: list[str],
    durations: dict[str, float],
    n_workers: int,
    repo_root: Path,
) -> list[list[str]]:
    """Assign test files to workers using Longest Processing Time bin-packing."""
    if n_workers <= 1 or len(files) <= 1:
        return [list(files)] if files else []

    def _weight(rel: str) -> float:
        if rel in durations:
            return max(0.05, durations[rel])
        try:
            # Cold-start heuristic: ~0.04s per KB when historical duration is unknown
            return max(0.05, (repo_root / rel).stat().st_size / 25_000.0)
        except OSError:
            return 0.1

    weighted = sorted(((rel, _weight(rel)) for rel in files), key=lambda kv: kv[1], reverse=True)
    shards: list[list[str]] = [[] for _ in range(n_workers)]
    loads = [0.0] * n_workers
    for rel, w in weighted:
        idx = min(range(n_workers), key=lambda i: loads[i])
        shards[idx].append(rel)
        loads[idx] += w
    return [s for s in shards if s]


def _run_wsl_mode(marker: str) -> int:
    """Delegate non-Win32 shards to WSL2 Linux CoW zygote runner when a Linux distro with venv exists."""
    wsl_exe = shutil.which("wsl")
    if not wsl_exe:
        print("[WSL] `wsl` executable not found. Use `--cold` or `--smart` natively on Windows.")
        return 2
    probe = subprocess.run(
        [wsl_exe, "-e", "bash", "-lc", "test -x /usr/bin/python3 && command -v uname"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    if probe.returncode != 0:
        print(
            "[WSL] No standard Linux WSL2 distro (e.g., Ubuntu with Python 3.14 venv) is configured as default.\n"
            "      Install Ubuntu in WSL2, clone Monika into ext4 (e.g. ~/monika), then re-run `--wsl`.\n"
            "      Honest fallback: run `--cold` natively on Windows."
        )
        return 2
    cmd = [wsl_exe, "-e", "python3", "scripts/wsl_zygote_pytest.py", "--marker", marker]
    return subprocess.run(cmd, cwd=str(REPO_ROOT), check=False).returncode


def _run_shards(
    shards: list[list[str]],
    *,
    marker: str,
    with_cov: bool,
    record_deps: bool,
    extra_pytest_args: list[str],
) -> tuple[int, dict[str, object]]:
    tmp_dir = Path(tempfile.mkdtemp(prefix="monika_fast_pytest_"))
    t0 = time.perf_counter()
    procs: list[tuple[int, subprocess.Popen[bytes], Path, Path]] = []
    cov_files: list[Path] = []
    try:
        for idx, shard_files in enumerate(shards):
            argfile = tmp_dir / f"shard_{idx}.args"
            argfile.write_text("\n".join(shard_files) + "\n", encoding="utf-8")
            report_json = tmp_dir / f"shard_{idx}.json"
            log_path = tmp_dir / f"shard_{idx}.log"

            env = os.environ.copy()
            env["PYTEST_XDIST_WORKER"] = f"gw{idx}"
            env["MONIKA_RUST_THREADS"] = "1"
            env["MONIKA_FAST_REPORT_OUT"] = str(report_json)
            env["MONIKA_RECORD_DEPS"] = "1" if record_deps else "0"
            prev_pp = env.get("PYTHONPATH", "")
            base_pp = f"{REPO_ROOT / 'src'}{os.pathsep}{REPO_ROOT}"
            env["PYTHONPATH"] = f"{base_pp}{os.pathsep}{prev_pp}" if prev_pp else base_pp

            cmd = [
                sys.executable,
                "-m",
                "pytest",
                "-n",
                "0",
                "-q",
                "--no-header",
                "-m",
                marker,
                "-p",
                "tests.support.monika_fast_plugin",
            ]
            if with_cov:
                cov_file = REPO_ROOT / f".coverage.fast_gw{idx}"
                env["COVERAGE_FILE"] = str(cov_file)
                cov_files.append(cov_file)
                cmd.extend(["--cov=src/monika", "--cov-branch", "--cov-report="])
            cmd.extend(extra_pytest_args)
            cmd.append(f"@{argfile}")

            with log_path.open("wb") as log_fh:
                proc = subprocess.Popen(cmd, cwd=str(REPO_ROOT), env=env, stdout=log_fh, stderr=subprocess.STDOUT)
            procs.append((idx, proc, report_json, log_path))

        exit_code = 0
        total_passed = 0
        total_failed = 0
        total_skipped = 0
        total_errors = 0
        peak_rss_mb = 0.0
        merged_files: dict[str, dict[str, object]] = {}
        shard_summaries: list[str] = []

        for idx, proc, report_json, log_path in procs:
            rc = proc.wait()
            if rc not in (0, 5):  # 5 = no tests collected (e.g., all deselected by marker)
                exit_code = rc or 1
            if report_json.is_file():
                data = json.loads(report_json.read_text(encoding="utf-8"))
                total_passed += int(data.get("passed", 0))
                total_failed += int(data.get("failed", 0))
                total_skipped += int(data.get("skipped", 0))
                total_errors += int(data.get("errors", 0))
                rss = float(data.get("rss_mb", 0.0))
                peak_rss_mb = max(peak_rss_mb, rss)
                shard_summaries.append(
                    f"gw{idx}: rc={rc} wall={data.get('wall_s')}s collect={data.get('collect_s')}s "
                    f"rss={rss:.0f}MB p={data.get('passed')} f={data.get('failed')} e={data.get('errors')}"
                )
                for rel, info in data.get("files", {}).items():
                    merged_files[str(rel)] = dict(info)
                if rc in (0, 5):
                    for rel in shards[idx]:
                        if rel not in merged_files:
                            merged_files[rel] = {"duration_s": 0.0, "outcome": "deselected", "count": 0, "deps": []}
            else:
                exit_code = rc or 1
                shard_summaries.append(f"gw{idx}: rc={rc} (missing telemetry JSON)")

            if rc not in (0, 5) and log_path.is_file():
                print(f"\n--- SHARD gw{idx} FAILURE LOG (rc={rc}) ---")
                print(log_path.read_text(encoding="utf-8", errors="replace")[-6000:])

        if with_cov and cov_files:
            subprocess.run(
                [sys.executable, "-m", "coverage", "combine", *[str(p) for p in cov_files if p.exists()]],
                cwd=str(REPO_ROOT),
                check=False,
            )
            cov_rc = subprocess.run(
                [sys.executable, "-m", "coverage", "report", "--skip-covered"], cwd=str(REPO_ROOT), check=False
            ).returncode
            if cov_rc != 0 and exit_code == 0:
                exit_code = cov_rc

        wall_s = time.perf_counter() - t0
        return exit_code, {
            "wall_s": round(wall_s, 2),
            "passed": total_passed,
            "failed": total_failed,
            "skipped": total_skipped,
            "errors": total_errors,
            "peak_rss_mb": round(peak_rss_mb, 1),
            "shards": shard_summaries,
            "files": merged_files,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Monika duration-balanced file-sharded & Merkle-cached pytest runner.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--cold", action="store_true", help="Run ALL test files fresh (no cache).")
    mode.add_argument("--smart", action="store_true", help="Run only Merkle-invalidated test files (fail-closed).")
    mode.add_argument("--wsl", action="store_true", help="Run non-Win32 shards via WSL2 Linux CoW zygote runner.")
    parser.add_argument("--workers", type=int, default=None, help="Explicit worker shard count.")
    parser.add_argument("--marker", default="not live and not network", help="Pytest -m expression.")
    parser.add_argument("--cov", action="store_true", help="Collect and combine branch coverage across shards.")
    parser.add_argument("--no-record-deps", action="store_true", help="Skip sys.monitoring dependency recording.")
    parser.add_argument("pytest_args", nargs="*", help="Extra pytest args forwarded to each shard (after --).")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.wsl:
        return _run_wsl_mode(args.marker)

    smart_cache = _load_smart_cache()
    all_files = discover_test_files(REPO_ROOT)
    durations = smart_cache.load_file_durations(REPO_ROOT)
    global_salt = smart_cache.compute_global_salt(REPO_ROOT)
    smart_mode = bool(args.smart and not args.cold)

    cached_count = 0
    baseline_commit = "unknown"
    full_cold_run = not smart_mode
    if smart_mode:
        plan = smart_cache.plan_smart_run(REPO_ROOT, all_files, marker=args.marker)
        if plan.mode == "cold_fallback":
            print(f"[SMART -> COLD FALLBACK] {plan.fallback_reason}")
            target_files = list(plan.to_run)
            full_cold_run = True
        else:
            target_files = list(plan.to_run)
            cached_count = plan.cached_count
            baseline_commit = plan.baseline_commit
            full_cold_run = False
            if not target_files:
                print(
                    f"SMART VERIFICATION: 0 files executed in 0.00s | "
                    f"{cached_count} files Merkle-cached (unchanged vs green baseline {baseline_commit}) | "
                    f"Run --cold for full uncached proof."
                )
                return 0
    else:
        target_files = all_files

    n_workers = choose_worker_count(args.workers, len(target_files))
    shards = lpt_pack_shards(target_files, durations, n_workers, REPO_ROOT)
    record_deps = not args.no_record_deps

    rc, summary = _run_shards(
        shards,
        marker=args.marker,
        with_cov=args.cov,
        record_deps=record_deps,
        extra_pytest_args=list(args.pytest_args),
    )

    merged_files = summary["files"]
    if isinstance(merged_files, dict) and merged_files:
        smart_cache.save_file_durations(
            REPO_ROOT,
            {rel: float(info.get("duration_s", 0.0)) for rel, info in merged_files.items() if isinstance(info, dict)},
        )
        if record_deps:
            smart_cache.update_smart_cache(
                REPO_ROOT,
                global_salt,
                merged_files,
                full_cold_run=full_cold_run,
                marker=args.marker,
            )

    wall_s = summary["wall_s"]
    passed = summary["passed"]
    failed = summary["failed"]
    skipped = summary["skipped"]
    errors = summary["errors"]
    peak_rss = summary["peak_rss_mb"]

    for line in summary["shards"]:
        print(f"  {line}")

    if isinstance(merged_files, dict) and merged_files:
        slowest = sorted(
            ((rel, float(info.get("duration_s", 0.0))) for rel, info in merged_files.items() if isinstance(info, dict)),
            key=lambda kv: kv[1],
            reverse=True,
        )[:5]
        print("Slowest 5 files:")
        for rel, dur in slowest:
            print(f"  {dur:6.2f}s  {rel}")

    if smart_mode and not full_cold_run:
        print(
            f"\nSMART VERIFICATION (rc={rc}): {len(target_files)} files executed "
            f"({passed} passed, {failed} failed, {errors} errors, {skipped} skipped) in {wall_s:.2f}s | "
            f"{cached_count} files Merkle-cached (unchanged vs green baseline {baseline_commit}) | "
            f"peak_rss={peak_rss:.0f}MB | Run --cold for full uncached proof."
        )
    else:
        print(
            f"\nCOLD FULL SUITE (rc={rc}): {len(target_files)} files across {len(shards)} shards — "
            f"{passed} passed, {failed} failed, {errors} errors, {skipped} skipped in {wall_s:.2f}s "
            f"(peak_rss={peak_rss:.0f}MB)."
        )
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
