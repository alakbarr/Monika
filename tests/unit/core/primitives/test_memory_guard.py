"""100% statement + branch tests for `monika.core.primitives.memory_guard`."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import monika.core.primitives.memory_guard as mg


def test_read_win32_commit_memory_all_branches(monkeypatch) -> None:
    # Non-Windows platform guard
    monkeypatch.setattr(mg.sys, "platform", "linux")
    assert mg._read_win32_commit_memory() is None

    # No windll attribute on Windows
    monkeypatch.setattr(mg.sys, "platform", "win32")
    monkeypatch.setattr(mg.ctypes, "windll", None, raising=False)
    assert mg._read_win32_commit_memory() is None

    # GlobalMemoryStatusEx returns False
    fake_k32_fail = SimpleNamespace(GlobalMemoryStatusEx=lambda _ptr: 0)
    monkeypatch.setattr(mg.ctypes, "windll", SimpleNamespace(kernel32=fake_k32_fail), raising=False)
    assert mg._read_win32_commit_memory() is None

    # GlobalMemoryStatusEx succeeds with ullTotalPageFile == 0
    def _fill_zero(ptr) -> int:
        obj = ptr._obj
        obj.ullTotalPageFile = 0
        obj.ullAvailPageFile = 0
        return 1

    monkeypatch.setattr(
        mg.ctypes,
        "windll",
        SimpleNamespace(kernel32=SimpleNamespace(GlobalMemoryStatusEx=_fill_zero)),
        raising=False,
    )
    assert mg._read_win32_commit_memory() is None

    # GlobalMemoryStatusEx succeeds with valid commit values
    mb = 1024 * 1024

    def _fill_ok(ptr) -> int:
        obj = ptr._obj
        obj.ullTotalPageFile = 4000 * mb
        obj.ullAvailPageFile = 1000 * mb
        return 1

    monkeypatch.setattr(
        mg.ctypes,
        "windll",
        SimpleNamespace(kernel32=SimpleNamespace(GlobalMemoryStatusEx=_fill_ok)),
        raising=False,
    )
    res = mg._read_win32_commit_memory()
    assert res is not None
    assert abs(res[0] - 1000.0) < 1e-6
    assert abs(res[1] - 75.0) < 1e-6


def test_get_host_memory_snapshot_win32_posix_and_error(monkeypatch) -> None:
    mb = 1024 * 1024
    vm = SimpleNamespace(available=2048 * mb, total=8192 * mb)
    sm = SimpleNamespace(free=4096 * mb, total=8192 * mb)

    # Win32 path with valid commit tuple
    monkeypatch.setattr(mg.sys, "platform", "win32")
    with monkeypatch.context() as mp, patch.object(mg.psutil, "virtual_memory", return_value=vm):
        mp.setattr(mg, "_read_win32_commit_memory", lambda: (3000.0, 62.5))
        snap = mg.get_host_memory_snapshot()
    assert snap.available_ram_mb == 2048.0
    assert snap.total_ram_mb == 8192.0
    assert snap.commit_free_mb == 3000.0
    assert snap.commit_percent == 62.5

    # Non-Windows fallback using psutil.swap_memory()
    monkeypatch.setattr(mg.sys, "platform", "linux")
    with (
        patch.object(mg.psutil, "virtual_memory", return_value=vm),
        patch.object(mg.psutil, "swap_memory", return_value=sm),
    ):
        snap_lx = mg.get_host_memory_snapshot()
    assert snap_lx.commit_free_mb == 6144.0
    assert abs(snap_lx.commit_percent - 62.5) < 1e-6

    # Non-Windows zero total commit branch
    vm_zero = SimpleNamespace(available=0, total=0)
    sm_zero = SimpleNamespace(free=0, total=0)
    with (
        patch.object(mg.psutil, "virtual_memory", return_value=vm_zero),
        patch.object(mg.psutil, "swap_memory", return_value=sm_zero),
    ):
        snap_zero = mg.get_host_memory_snapshot()
    assert snap_zero.commit_percent == 0.0

    # Exception fail-open to +inf
    with patch.object(mg.psutil, "virtual_memory", side_effect=OSError("probe failed")):
        snap_err = mg.get_host_memory_snapshot()
    assert snap_err.available_ram_mb == float("inf")
    assert snap_err.commit_free_mb == float("inf")
    assert snap_err.commit_percent == 0.0


def test_has_sufficient_host_memory_thresholds() -> None:
    rich = mg.HostMemorySnapshot(
        available_ram_mb=4096.0, total_ram_mb=16384.0, commit_free_mb=8192.0, commit_percent=20.0
    )
    low_ram = mg.HostMemorySnapshot(
        available_ram_mb=128.0, total_ram_mb=16384.0, commit_free_mb=8192.0, commit_percent=20.0
    )
    low_commit = mg.HostMemorySnapshot(
        available_ram_mb=4096.0, total_ram_mb=16384.0, commit_free_mb=512.0, commit_percent=95.0
    )

    with patch.object(mg, "get_host_memory_snapshot", return_value=rich):
        ok, snap = mg.has_sufficient_host_memory(512.0, 1024.0)
        assert ok is True and snap is rich

    with patch.object(mg, "get_host_memory_snapshot", return_value=low_ram):
        ok, _ = mg.has_sufficient_host_memory(512.0, 1024.0)
        assert ok is False

    with patch.object(mg, "get_host_memory_snapshot", return_value=low_commit):
        ok, _ = mg.has_sufficient_host_memory(512.0, 1024.0)
        assert ok is False
