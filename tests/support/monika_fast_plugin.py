"""Lightweight pytest plugin recording per-file durations, outcomes, and Python 3.14 dynamic dependencies."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_REPO_PREFIXES = (
    str((_REPO_ROOT / "src").resolve()) + os.sep,
    str((_REPO_ROOT / "scripts").resolve()) + os.sep,
    str((_REPO_ROOT / "tests").resolve()) + os.sep,
)
_REPO_ROOT_STR = str(_REPO_ROOT.resolve()) + os.sep


class _FastTelemetryPlugin:
    def __init__(self, *, record_deps: bool, report_path: str) -> None:
        self._t0 = time.perf_counter()
        self._collect_s = 0.0
        self._report_path = report_path
        self._record_deps = record_deps
        self._tool_id: int | None = None
        self._filename_cache: dict[str, str | None] = {}
        self._active_file: str | None = None
        self._active_deps: set[str] = set()
        self._file_stats: dict[str, dict[str, Any]] = {}
        self._deselected_files: set[str] = set()
        self.passed = 0
        self.failed = 0
        self.skipped = 0
        self.errors = 0

    def _map_filename(self, raw_filename: str) -> str | None:
        if raw_filename in self._filename_cache:
            return self._filename_cache[raw_filename]
        mapped: str | None = None
        if raw_filename.endswith(".py") and not raw_filename.startswith("<"):
            try:
                norm = os.path.normcase(os.path.abspath(raw_filename))
                if any(norm.startswith(os.path.normcase(pfx)) for pfx in _REPO_PREFIXES):
                    rel = norm[len(os.path.normcase(_REPO_ROOT_STR)) :].replace("\\", "/")
                    # Preserve canonical casing using original absolute path slice
                    abs_orig = os.path.abspath(raw_filename)
                    mapped = (
                        abs_orig[len(_REPO_ROOT_STR) :].replace("\\", "/")
                        if len(abs_orig) > len(_REPO_ROOT_STR)
                        else rel
                    )
            except OSError:
                mapped = None
        self._filename_cache[raw_filename] = mapped
        return mapped

    def _install_monitor(self) -> None:
        if not self._record_deps or not hasattr(sys, "monitoring"):
            return
        mon = sys.monitoring
        for candidate in (4, 3, 2, 5):
            if mon.get_tool(candidate) is None:
                self._tool_id = candidate
                break
        if self._tool_id is None:
            return
        mon.use_tool_id(self._tool_id, "monika_fast_deps")

        def _on_py_start(code: Any, _offset: int) -> Any:
            mapped = self._map_filename(code.co_filename)
            if mapped is not None and mapped != self._active_file:
                self._active_deps.add(mapped)
            return mon.DISABLE

        mon.register_callback(self._tool_id, mon.events.PY_START, _on_py_start)
        mon.set_events(self._tool_id, mon.events.PY_START)

    def _remove_monitor(self) -> None:
        if self._tool_id is None or not hasattr(sys, "monitoring"):
            return
        mon = sys.monitoring
        try:
            mon.set_events(self._tool_id, 0)
            mon.register_callback(self._tool_id, mon.events.PY_START, None)
            mon.free_tool_id(self._tool_id)
        except ValueError:
            pass
        self._tool_id = None

    def _flush_active_file(self) -> None:
        if self._active_file is None:
            return
        entry = self._file_stats.setdefault(
            self._active_file,
            {"duration_s": 0.0, "outcome": "passed", "count": 0, "deps": []},
        )
        merged = set(entry["deps"]) | self._active_deps
        entry["deps"] = sorted(merged)
        self._active_deps.clear()

    def pytest_sessionstart(self, session: Any) -> None:
        del session
        self._install_monitor()

    def pytest_collection_finish(self, session: Any) -> None:
        del session
        self._collect_s = time.perf_counter() - self._t0

    def pytest_deselected(self, items: list[Any]) -> None:
        for item in items:
            rel_file = item.nodeid.split("::", 1)[0].replace("\\", "/")
            if rel_file:
                self._deselected_files.add(rel_file)

    def pytest_runtest_protocol(self, item: Any, nextitem: Any) -> None:
        del nextitem
        rel_file = item.nodeid.split("::", 1)[0].replace("\\", "/")
        if rel_file != self._active_file:
            self._flush_active_file()
            self._active_file = rel_file
            self._file_stats.setdefault(
                rel_file,
                {"duration_s": 0.0, "outcome": "passed", "count": 0, "deps": []},
            )
            if self._tool_id is not None and hasattr(sys, "monitoring"):
                sys.monitoring.restart_events()

    def pytest_runtest_logreport(self, report: Any) -> None:
        rel_file = report.nodeid.split("::", 1)[0].replace("\\", "/")
        entry = self._file_stats.setdefault(
            rel_file,
            {"duration_s": 0.0, "outcome": "passed", "count": 0, "deps": []},
        )
        entry["duration_s"] += float(report.duration)
        if report.when == "call":
            entry["count"] += 1
            if report.passed:
                self.passed += 1
            elif report.failed:
                self.failed += 1
                entry["outcome"] = "failed"
            elif report.skipped:
                self.skipped += 1
        elif report.failed:
            self.errors += 1
            entry["outcome"] = "failed"
        elif report.skipped and report.when == "setup":
            self.skipped += 1

    def pytest_sessionfinish(self, session: Any, exitstatus: int) -> None:
        del session
        self._flush_active_file()
        self._remove_monitor()
        if not self._report_path:
            return
        rss_mb = 0.0
        try:
            import psutil

            rss_mb = round(psutil.Process().memory_info().rss / (1024 * 1024), 1)
        except Exception:
            rss_mb = 0.0
        for rel_file in self._deselected_files:
            if rel_file not in self._file_stats:
                self._file_stats[rel_file] = {"duration_s": 0.0, "outcome": "deselected", "count": 0, "deps": []}
        for info in self._file_stats.values():
            info["duration_s"] = round(float(info["duration_s"]), 4)
        payload = {
            "worker": os.environ.get("PYTEST_XDIST_WORKER", "master"),
            "wall_s": round(time.perf_counter() - self._t0, 3),
            "collect_s": round(self._collect_s, 3),
            "exitstatus": int(exitstatus),
            "rss_mb": rss_mb,
            "passed": self.passed,
            "failed": self.failed,
            "skipped": self.skipped,
            "errors": self.errors,
            "files": self._file_stats,
        }
        out = Path(self._report_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload), encoding="utf-8")


def pytest_configure(config: Any) -> None:
    report_path = os.environ.get("MONIKA_FAST_REPORT_OUT", "")
    record_deps = os.environ.get("MONIKA_RECORD_DEPS", "0") == "1"
    if report_path or record_deps:
        config.pluginmanager.register(
            _FastTelemetryPlugin(record_deps=record_deps, report_path=report_path),
            name="monika_fast_telemetry",
        )
