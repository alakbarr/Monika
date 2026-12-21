"""Cross-layer host RAM and OS virtual commit headroom probes.

Clean Architecture compliant: lives in `monika.core.primitives` with zero outer-layer
dependencies so `application` monitors/scrapers and `infrastructure` sidecars share
one deterministic memory pre-flight contract.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import sys

import psutil

_BYTES_PER_MB: float = 1024.0 * 1024.0


@dataclass(frozen=True)
class HostMemorySnapshot:
    """Point-in-time host physical RAM and OS virtual commit headroom."""

    available_ram_mb: float
    total_ram_mb: float
    commit_free_mb: float
    commit_percent: float


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _read_win32_commit_memory() -> tuple[float, float] | None:
    """Return `(commit_free_mb, commit_percent)` via Win32 GlobalMemoryStatusEx."""
    if sys.platform != "win32":
        return None
    windll = ctypes.__dict__.get("windll")
    if windll is None:
        return None
    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(_MemoryStatusEx)
    if not windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    total_commit = int(status.ullTotalPageFile)
    if total_commit <= 0:
        return None
    avail_commit = max(0, int(status.ullAvailPageFile))
    used_commit = max(0, total_commit - avail_commit)
    return (avail_commit / _BYTES_PER_MB, (used_commit / total_commit) * 100.0)


def get_host_memory_snapshot() -> HostMemorySnapshot:
    """Capture host physical RAM and OS commit headroom (fail-open to +inf if probe fails)."""
    try:
        vm = psutil.virtual_memory()
        avail_ram_mb = float(vm.available) / _BYTES_PER_MB
        total_ram_mb = float(vm.total) / _BYTES_PER_MB
        win_commit = _read_win32_commit_memory()
        if win_commit is not None:
            commit_free_mb, commit_pct = win_commit
        else:
            sm = psutil.swap_memory()
            total_commit = float(vm.total) + float(sm.total)
            avail_commit = float(vm.available) + float(sm.free)
            commit_free_mb = avail_commit / _BYTES_PER_MB
            commit_pct = ((total_commit - avail_commit) / total_commit * 100.0) if total_commit > 0.0 else 0.0
        return HostMemorySnapshot(
            available_ram_mb=avail_ram_mb,
            total_ram_mb=total_ram_mb,
            commit_free_mb=commit_free_mb,
            commit_percent=max(0.0, min(100.0, commit_pct)),
        )
    except Exception:
        return HostMemorySnapshot(
            available_ram_mb=float("inf"),
            total_ram_mb=0.0,
            commit_free_mb=float("inf"),
            commit_percent=0.0,
        )


def has_sufficient_host_memory(
    min_available_ram_mb: float = 512.0,
    min_commit_free_mb: float = 1024.0,
) -> tuple[bool, HostMemorySnapshot]:
    """Return `(is_sufficient, snapshot)` against physical RAM and OS commit floors."""
    snap = get_host_memory_snapshot()
    sufficient = snap.available_ram_mb >= min_available_ram_mb and snap.commit_free_mb >= min_commit_free_mb
    return sufficient, snap


__all__ = [
    "HostMemorySnapshot",
    "get_host_memory_snapshot",
    "has_sufficient_host_memory",
]
