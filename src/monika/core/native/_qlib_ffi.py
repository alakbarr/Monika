# ==============================================================================
# File: core/native/_qlib_ffi.py
# Description: FFI bindings for fused batch Qlib-158 alpha factor kernel.
# ==============================================================================

from __future__ import annotations

import ctypes
from typing import Dict, Optional, Sequence, Tuple

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader

_F64_P = ctypes.POINTER(ctypes.c_double)
_U8_P = ctypes.POINTER(ctypes.c_uint8)

QLIB158_WINDOWS: Tuple[int, ...] = (5, 10, 20, 30, 60)

_KBAR_NAMES: Tuple[str, ...] = (
    "qlib158_kmid",
    "qlib158_kmid2",
    "qlib158_klen",
    "qlib158_kup",
    "qlib158_kup2",
    "qlib158_klow",
    "qlib158_klow2",
    "qlib158_ksft",
    "qlib158_ksft2",
)

_ROLLING_BASES: Tuple[str, ...] = (
    "roc",
    "ma",
    "std",
    "beta",
    "rsqr",
    "resi",
    "max",
    "min",
    "qtlu",
    "qtld",
    "rank",
    "rsv",
    "imax",
    "imin",
    "imxd",
    "corr",
    "cord",
    "cntp",
    "cntn",
    "cntd",
    "sump",
    "sumn",
    "sumd",
    "vma",
    "vstd",
    "wvma",
    "vsump",
    "vsumn",
    "vsumd",
)

QLIB158_FACTOR_NAMES: Tuple[str, ...] = _KBAR_NAMES + tuple(
    f"qlib158_{base}{w}" for base in _ROLLING_BASES for w in QLIB158_WINDOWS
)
QLIB158_FACTOR_COUNT: int = len(QLIB158_FACTOR_NAMES)
QLIB158_FACTOR_INDEX: Dict[str, int] = {name: idx for idx, name in enumerate(QLIB158_FACTOR_NAMES)}


def register_signatures(lib: ctypes.CDLL) -> None:
    """Register ctypes signatures for fused Qlib-158 batch factor evaluation."""
    f64_p = ctypes.POINTER(ctypes.c_double)
    u8_p = ctypes.POINTER(ctypes.c_uint8)
    c_sz = ctypes.c_size_t
    c_i32 = ctypes.c_int32

    if hasattr(lib, "monika_qlib158_factor_count"):
        lib.monika_qlib158_factor_count.argtypes = []
        lib.monika_qlib158_factor_count.restype = c_sz
        native_count = int(lib.monika_qlib158_factor_count())
        if native_count != QLIB158_FACTOR_COUNT:
            _ffi_loader.logger.warning(
                "Qlib-158 ABI slot count mismatch: native=%d python=%d",
                native_count,
                QLIB158_FACTOR_COUNT,
            )

    if hasattr(lib, "monika_qlib158_batch_f64"):
        lib.monika_qlib158_batch_f64.argtypes = [
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            f64_p,
            c_sz,
            u8_p,
            f64_p,
            c_sz,
        ]
        lib.monika_qlib158_batch_f64.restype = c_i32


def qlib158_factor_count() -> Optional[int]:
    """Query native Rust kernel for compiled Qlib-158 factor slot count."""
    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_qlib158_factor_count"):
        return int(lib.monika_qlib158_factor_count())
    return None


def qlib158_batch_f64(
    open_arr: np.ndarray,
    high_arr: np.ndarray,
    low_arr: np.ndarray,
    close_arr: np.ndarray,
    volume_arr: np.ndarray,
    factor_names: Optional[Sequence[str]] = None,
) -> Optional[Tuple[Tuple[str, ...], np.ndarray]]:
    """Evaluate selected (or all 154) Qlib-158 factors in one native C-ABI call."""
    o_a = np.ascontiguousarray(open_arr, dtype=np.float64)
    h_a = np.ascontiguousarray(high_arr, dtype=np.float64)
    l_a = np.ascontiguousarray(low_arr, dtype=np.float64)
    c_a = np.ascontiguousarray(close_arr, dtype=np.float64)
    v_a = np.ascontiguousarray(volume_arr, dtype=np.float64)

    n = len(c_a)
    if (
        n == 0
        or o_a.ndim != 1
        or h_a.ndim != 1
        or l_a.ndim != 1
        or c_a.ndim != 1
        or v_a.ndim != 1
        or len(o_a) != n
        or len(h_a) != n
        or len(l_a) != n
        or len(v_a) != n
    ):
        return None

    mask = np.zeros(QLIB158_FACTOR_COUNT, dtype=np.uint8)
    if factor_names is None:
        mask.fill(1)
        ordered_names = QLIB158_FACTOR_NAMES
    else:
        for name in factor_names:
            idx = QLIB158_FACTOR_INDEX.get(name)
            if idx is None:
                return None
            mask[idx] = 1
        out_rows_chk = int(np.sum(mask))
        if out_rows_chk == 0:
            return None
        ordered_names = tuple(QLIB158_FACTOR_NAMES[i] for i in range(QLIB158_FACTOR_COUNT) if mask[i] == 1)

    out_rows = len(ordered_names)
    lib = _ffi_loader._load_library()
    if lib is not None and hasattr(lib, "monika_qlib158_batch_f64"):
        out = np.empty((out_rows, n), dtype=np.float64)
        res = lib.monika_qlib158_batch_f64(
            o_a.ctypes.data_as(_F64_P),
            h_a.ctypes.data_as(_F64_P),
            l_a.ctypes.data_as(_F64_P),
            c_a.ctypes.data_as(_F64_P),
            v_a.ctypes.data_as(_F64_P),
            ctypes.c_size_t(n),
            mask.ctypes.data_as(_U8_P),
            out.ctypes.data_as(_F64_P),
            ctypes.c_size_t(out_rows),
        )
        if res == 0:
            return ordered_names, out
        return None

    return None


__all__ = [
    "QLIB158_FACTOR_COUNT",
    "QLIB158_FACTOR_INDEX",
    "QLIB158_FACTOR_NAMES",
    "QLIB158_WINDOWS",
    "qlib158_batch_f64",
    "qlib158_factor_count",
    "register_signatures",
]


_ffi_loader.register_signature_binder(register_signatures)
