"""Zero-copy/minimal-copy ctypes wrappers for native text and security kernels."""

from __future__ import annotations

from collections.abc import Sequence, Set as AbstractSet
import ctypes
import hashlib
from typing import Optional

import monika.core.native._ffi_loader as _ffi_loader
from monika.core.native._ffi_loader import _load_library


def register_signatures(lib: ctypes.CDLL) -> None:
    """Register argument and return types for text and security C-ABI kernels."""
    u8_ptr = ctypes.POINTER(ctypes.c_uint8)
    u32_ptr = ctypes.POINTER(ctypes.c_uint32)
    u64_ptr = ctypes.POINTER(ctypes.c_uint64)
    size_ptr = ctypes.POINTER(ctypes.c_size_t)
    i32_ptr = ctypes.POINTER(ctypes.c_int32)
    f64_ptr = ctypes.POINTER(ctypes.c_double)

    lib.monika_strip_html_utf8.argtypes = [
        u8_ptr,
        ctypes.c_size_t,
        ctypes.c_size_t,
        u8_ptr,
        ctypes.c_size_t,
        size_ptr,
    ]
    lib.monika_strip_html_utf8.restype = ctypes.c_int

    lib.monika_scan_text_prefilter.argtypes = [
        u8_ptr,
        ctypes.c_size_t,
        u32_ptr,
        u32_ptr,
        u32_ptr,
    ]
    lib.monika_scan_text_prefilter.restype = ctypes.c_int

    lib.monika_jaccard_matrix_u64.argtypes = [
        u64_ptr,
        ctypes.c_size_t,
        size_ptr,
        ctypes.c_size_t,
        i32_ptr,
        f64_ptr,
    ]
    lib.monika_jaccard_matrix_u64.restype = ctypes.c_int


def _to_u8_array(data: bytes):
    length = len(data)
    if length == 0:
        return None, 0
    return (ctypes.c_uint8 * length).from_buffer_copy(data), length


def strip_html_utf8(raw_text: str, max_chars: int = 1000) -> Optional[str]:
    """Strip HTML tags/entities via native Rust kernel; returns None on fallback/error."""
    if not raw_text or max_chars <= 0:
        return ""
    lib = _load_library()
    if lib is None:
        return None
    encoded = raw_text.encode("utf-8", errors="replace")
    in_buf, in_len = _to_u8_array(encoded)
    out_cap = max(in_len, 64)
    out_buf = (ctypes.c_uint8 * out_cap)()
    written = ctypes.c_size_t(0)
    rc = int(lib.monika_strip_html_utf8(in_buf, in_len, max_chars, out_buf, out_cap, ctypes.byref(written)))
    if rc == -2:
        out_cap = int(written.value)
        out_buf = (ctypes.c_uint8 * out_cap)()
        rc = int(lib.monika_strip_html_utf8(in_buf, in_len, max_chars, out_buf, out_cap, ctypes.byref(written)))
    if rc != 0:
        return None
    return bytes(out_buf[: int(written.value)]).decode("utf-8")


def scan_text_prefilter(text: str) -> Optional[tuple[int, int, bool]]:
    """Run single-pass Rust injection prefilter; returns (invisible_count, rule_mask, has_non_ascii) or None."""
    lib = _load_library()
    if lib is None:
        return None
    encoded = text.encode("utf-8", errors="replace")
    in_buf, in_len = _to_u8_array(encoded)
    invisible_count = ctypes.c_uint32(0)
    rule_mask = ctypes.c_uint32(0)
    has_non_ascii = ctypes.c_uint32(0)
    rc = int(
        lib.monika_scan_text_prefilter(
            in_buf,
            in_len,
            ctypes.byref(invisible_count),
            ctypes.byref(rule_mask),
            ctypes.byref(has_non_ascii),
        )
    )
    if rc != 0:
        return None
    return int(invisible_count.value), int(rule_mask.value), bool(has_non_ascii.value)


def jaccard_matrix_u64(
    token_sets: Sequence[AbstractSet[str]],
    polarity_groups: Sequence[Optional[str]],
) -> Optional[list[list[float]]]:
    """Compute symmetric Jaccard similarity matrix via native Rust kernel; returns None on fallback/error."""
    n_sets = len(token_sets)
    if n_sets == 0 or len(polarity_groups) != n_sets:
        return None
    lib = _load_library()
    if lib is None:
        return None

    flat_hashes: list[int] = []
    offsets: list[int] = [0]
    group_map: dict[str, int] = {}
    polarity_ids: list[int] = []

    for tok_set, group in zip(token_sets, polarity_groups, strict=True):
        if group:
            polarity_ids.append(group_map.setdefault(group, len(group_map)))
        else:
            polarity_ids.append(-1)
        hashed = sorted(
            int.from_bytes(hashlib.blake2b(tok.encode("utf-8", errors="replace"), digest_size=8).digest(), "little")
            for tok in tok_set
        )
        flat_hashes.extend(hashed)
        offsets.append(len(flat_hashes))

    hashes_len = len(flat_hashes)
    hashes_buf = (ctypes.c_uint64 * hashes_len)(*flat_hashes) if hashes_len > 0 else None
    offsets_buf = (ctypes.c_size_t * (n_sets + 1))(*offsets)
    pol_buf = (ctypes.c_int32 * n_sets)(*polarity_ids)
    out_buf = (ctypes.c_double * (n_sets * n_sets))()

    rc = int(
        lib.monika_jaccard_matrix_u64(
            hashes_buf,
            hashes_len,
            offsets_buf,
            n_sets,
            pol_buf,
            out_buf,
        )
    )
    if rc != 0:
        return None
    return [[float(out_buf[i * n_sets + j]) for j in range(n_sets)] for i in range(n_sets)]


_ffi_loader.register_signature_binder(register_signatures)
