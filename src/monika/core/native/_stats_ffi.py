# ==============================================================================
# File: core/native/_stats_ffi.py
# Description: FFI bindings for copula dependency and rank statistics kernels.
# ==============================================================================

from __future__ import annotations

import ctypes
from typing import Optional

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader

_F64_P = ctypes.POINTER(ctypes.c_double)


def register_signatures(lib: ctypes.CDLL) -> None:
    """Register ctypes argtypes and restype for copula and rank statistics kernels."""
    f64_p = ctypes.POINTER(ctypes.c_double)
    c_sz = ctypes.c_size_t
    c_i32 = ctypes.c_int32

    if hasattr(lib, "monika_kendall_tau_f64"):
        lib.monika_kendall_tau_f64.argtypes = [f64_p, f64_p, c_sz, f64_p]
        lib.monika_kendall_tau_f64.restype = c_i32

    if hasattr(lib, "monika_average_ranks_f64"):
        lib.monika_average_ranks_f64.argtypes = [f64_p, c_sz, f64_p]
        lib.monika_average_ranks_f64.restype = c_i32

    if hasattr(lib, "monika_ts_skew_2d_f64"):
        _ffi_loader.bind_fast_fn(
            lib,
            "monika_ts_skew_2d_f64",
            c_i32,
            (ctypes.c_void_p, c_sz, c_sz, c_sz, ctypes.c_void_p, c_sz),
        )


def kendall_tau_f64(x: np.ndarray, y: np.ndarray) -> Optional[float]:
    """Compute exact Kendall's tau-a `(C - D) / (n * (n - 1) / 2)` via native Rust kernel."""
    x_arr = np.ascontiguousarray(x, dtype=np.float64)
    y_arr = np.ascontiguousarray(y, dtype=np.float64)
    n = len(x_arr)
    if n != len(y_arr) or n == 0:
        return None
    if n < 2:
        return 0.0 if (np.isfinite(x_arr[0]) and np.isfinite(y_arr[0])) else None

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_kendall_tau_f64"):
        out_tau = ctypes.c_double(0.0)
        res = lib.monika_kendall_tau_f64(
            x_arr.ctypes.data_as(_F64_P),
            y_arr.ctypes.data_as(_F64_P),
            ctypes.c_size_t(n),
            ctypes.byref(out_tau),
        )
        if res == 0:
            return float(out_tau.value)
        return None

    return None


def average_ranks_f64(arr: np.ndarray) -> Optional[np.ndarray]:
    """Compute 1-based average ranks via native Rust kernel (NaN-free finite 1D array)."""
    vals = np.ascontiguousarray(arr, dtype=np.float64)
    n = len(vals)
    if n == 0:
        return None

    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_average_ranks_f64"):
        out = np.empty(n, dtype=np.float64)
        res = lib.monika_average_ranks_f64(
            vals.ctypes.data_as(_F64_P),
            ctypes.c_size_t(n),
            out.ctypes.data_as(_F64_P),
        )
        if res == 0:
            return out
        return None

    return None


def ts_skew_2d_f64(arr: np.ndarray, window: int) -> Optional[np.ndarray]:
    """Rolling Fisher-Pearson sample skewness per column matching pandas `.rolling(w).skew()`."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_ts_skew_2d_f64") or window < 3:
        return None
    packed = _ffi_loader.as_contiguous_f64(arr, ndim=2)
    if packed is None:
        return None
    mat, mat_ptr = packed
    n_rows, n_cols = int(mat.shape[0]), int(mat.shape[1])
    total = n_rows * n_cols
    out = np.empty((n_rows, n_cols), dtype=np.float64)
    fn = _ffi_loader.bind_fast_fn(
        lib,
        "monika_ts_skew_2d_f64",
        ctypes.c_int32,
        (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t),
    )
    rc = int(fn(mat_ptr, n_rows, n_cols, int(window), int(out.ctypes.data) if total else 0, total))
    return out if rc == 0 else None


__all__ = [
    "average_ranks_f64",
    "kendall_tau_f64",
    "register_signatures",
    "ts_skew_2d_f64",
]


_ffi_loader.register_signature_binder(register_signatures)
