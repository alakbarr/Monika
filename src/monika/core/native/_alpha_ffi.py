# ==============================================================================
# File: core/native/_alpha_ffi.py
# Description: FFI bindings for Wave 3 pure-Rust cross-sectional 2D operators
#              and fused 27-factor live 1D alpha batch kernel.
# ==============================================================================

from __future__ import annotations

import ctypes
from typing import Any, Optional, Sequence

import numpy as np

import monika.core.native._ffi_loader as _ffi_loader
from monika.core.native._ffi_loader import as_contiguous_f64, bind_fast_fn

ALPHA1D_FACTOR_NAMES: tuple[str, ...] = (
    "academic_idiosyncratic_volatility",
    "alpha101_006",
    "alpha101_007",
    "alpha101_009",
    "alpha101_012",
    "alpha101_021",
    "alpha101_023",
    "alpha101_024",
    "alpha101_026",
    "alpha101_035",
    "alpha101_041",
    "alpha101_043",
    "alpha101_046",
    "alpha101_048",
    "alpha101_049",
    "alpha101_051",
    "alpha101_053",
    "alpha101_054",
    "alpha101_058",
    "alpha101_059",
    "alpha101_084",
    "alpha101_089",
    "alpha101_101",
    "microstructure_range_dispersion",
    "microstructure_shadow_asymmetry",
    "microstructure_volume_price_rank_divergence",
    "microstructure_volume_weighted_momentum",
)

ALPHA1D_FACTOR_INDEX: dict[str, int] = {name: idx for idx, name in enumerate(ALPHA1D_FACTOR_NAMES)}

_VP = ctypes.c_void_p
_SZ = ctypes.c_size_t
_I32 = ctypes.c_int32
_U32 = ctypes.c_uint32
_F64 = ctypes.c_double

_CS_2D_ARGS = (_VP, _SZ, _SZ, _VP, _SZ)
_CS_SCALE_ARGS = (_VP, _SZ, _SZ, _F64, _VP, _SZ)
_CS_IND_ARGS = (_VP, _VP, _SZ, _SZ, _SZ, _U32, _VP, _SZ)
_ALPHA1D_ARGS = (_VP, _VP, _VP, _VP, _VP, _VP, _SZ, _VP, _SZ, _VP, _SZ)


def register_signatures(lib: Any) -> None:
    """Register ctypes signatures for Wave 3 cross-sectional and 1D alpha batch kernels."""
    if hasattr(lib, "monika_cs_rank_2d_f64"):
        bind_fast_fn(lib, "monika_cs_rank_2d_f64", _I32, _CS_2D_ARGS)
    if hasattr(lib, "monika_cs_zscore_2d_f64"):
        bind_fast_fn(lib, "monika_cs_zscore_2d_f64", _I32, _CS_2D_ARGS)
    if hasattr(lib, "monika_cs_scale_2d_f64"):
        bind_fast_fn(lib, "monika_cs_scale_2d_f64", _I32, _CS_SCALE_ARGS)
    if hasattr(lib, "monika_cs_indneutralize_2d_f64"):
        bind_fast_fn(lib, "monika_cs_indneutralize_2d_f64", _I32, _CS_IND_ARGS)
    if hasattr(lib, "monika_alpha_1d_batch_f64"):
        bind_fast_fn(lib, "monika_alpha_1d_batch_f64", _I32, _ALPHA1D_ARGS)


def _run_cs_2d(symbol: str, arr: Any) -> Optional[np.ndarray]:
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, symbol):
        return None
    packed = as_contiguous_f64(arr, ndim=2)
    if packed is None:
        return None
    mat, mat_ptr = packed
    n_rows, n_cols = int(mat.shape[0]), int(mat.shape[1])
    total = n_rows * n_cols
    out = np.empty((n_rows, n_cols), dtype=np.float64)
    fn = bind_fast_fn(lib, symbol, _I32, _CS_2D_ARGS)
    rc = int(fn(mat_ptr, n_rows, n_cols, int(out.ctypes.data) if total else 0, total))
    return out if rc == 0 else None


def cs_rank_2d_f64(arr: Any) -> Optional[np.ndarray]:
    """Row-wise average percentile rank matching pandas `.rank(axis=1, pct=True)`."""
    return _run_cs_2d("monika_cs_rank_2d_f64", arr)


def cs_zscore_2d_f64(arr: Any) -> Optional[np.ndarray]:
    """Row-wise sample z-score (ddof=1) with exact pandas +/-Inf -> NaN propagation."""
    return _run_cs_2d("monika_cs_zscore_2d_f64", arr)


def cs_scale_2d_f64(arr: Any, a: float = 1.0) -> Optional[np.ndarray]:
    """Row-wise L1 scaling so sum(|x|) == a with exact pandas +/-Inf propagation."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_cs_scale_2d_f64"):
        return None
    packed = as_contiguous_f64(arr, ndim=2)
    if packed is None:
        return None
    mat, mat_ptr = packed
    n_rows, n_cols = int(mat.shape[0]), int(mat.shape[1])
    total = n_rows * n_cols
    out = np.empty((n_rows, n_cols), dtype=np.float64)
    fn = bind_fast_fn(lib, "monika_cs_scale_2d_f64", _I32, _CS_SCALE_ARGS)
    rc = int(fn(mat_ptr, n_rows, n_cols, float(a), int(out.ctypes.data) if total else 0, total))
    return out if rc == 0 else None


def cs_indneutralize_2d_f64(
    arr: Any,
    sector_codes: np.ndarray,
    n_groups: int,
    *,
    is_static: bool = True,
) -> Optional[np.ndarray]:
    """Row-wise sector demeaning in Rust; negative codes leave cells unchanged."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_cs_indneutralize_2d_f64"):
        return None
    packed = as_contiguous_f64(arr, ndim=2)
    if packed is None:
        return None
    mat, mat_ptr = packed
    n_rows, n_cols = int(mat.shape[0]), int(mat.shape[1])
    total = n_rows * n_cols
    codes = np.ascontiguousarray(sector_codes, dtype=np.int32)
    expected_codes = n_cols if is_static else total
    if codes.size != expected_codes:
        return None
    out = np.empty((n_rows, n_cols), dtype=np.float64)
    fn = bind_fast_fn(lib, "monika_cs_indneutralize_2d_f64", _I32, _CS_IND_ARGS)
    rc = int(
        fn(
            mat_ptr,
            int(codes.ctypes.data) if expected_codes else 0,
            n_rows,
            n_cols,
            int(n_groups),
            1 if is_static else 0,
            int(out.ctypes.data) if total else 0,
            total,
        )
    )
    return out if rc == 0 else None


def alpha_1d_batch_f64(
    opens: Any,
    highs: Any,
    lows: Any,
    closes: Any,
    volumes: Any,
    factor_names: Sequence[str],
    *,
    vwap: Optional[Any] = None,
) -> Optional[tuple[list[str], np.ndarray]]:
    """Evaluate selected live 1D alpha factors in one multi-core Rust batch call."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_alpha_1d_batch_f64"):
        return None
    ordered: list[str] = []
    fids: list[int] = []
    for name in factor_names:
        fid = ALPHA1D_FACTOR_INDEX.get(name)
        if fid is not None:
            ordered.append(name)
            fids.append(fid)
    if not fids:
        return None

    po = as_contiguous_f64(opens, ndim=1)
    ph = as_contiguous_f64(highs, ndim=1)
    pl = as_contiguous_f64(lows, ndim=1)
    pc = as_contiguous_f64(closes, ndim=1)
    pv = as_contiguous_f64(volumes, ndim=1)
    if po is None or ph is None or pl is None or pc is None or pv is None:
        return None
    ao, op = po
    ah, hp = ph
    al, lp = pl
    ac, cp = pc
    av, vp = pv
    n = int(ac.size)
    if n == 0 or not (ao.size == ah.size == al.size == av.size == n):
        return None

    vwap_ptr = 0
    if vwap is not None:
        pw = as_contiguous_f64(vwap, ndim=1)
        if pw is None or pw[0].size != n:
            return None
        vwap_ptr = pw[1]

    fid_arr = np.ascontiguousarray(fids, dtype=np.uint32)
    n_fac = len(fids)
    out = np.empty((n_fac, n), dtype=np.float64)
    fn = bind_fast_fn(lib, "monika_alpha_1d_batch_f64", _I32, _ALPHA1D_ARGS)
    rc = int(
        fn(
            op,
            hp,
            lp,
            cp,
            vp,
            vwap_ptr,
            n,
            int(fid_arr.ctypes.data),
            n_fac,
            int(out.ctypes.data),
            n_fac * n,
        )
    )
    if rc != 0:
        return None
    return ordered, out


_ffi_loader.register_signature_binder(register_signatures)

__all__ = [
    "ALPHA1D_FACTOR_INDEX",
    "ALPHA1D_FACTOR_NAMES",
    "alpha_1d_batch_f64",
    "cs_indneutralize_2d_f64",
    "cs_rank_2d_f64",
    "cs_scale_2d_f64",
    "cs_zscore_2d_f64",
    "register_signatures",
]
