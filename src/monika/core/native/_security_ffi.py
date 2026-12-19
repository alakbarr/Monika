# ==============================================================================
# File: core/native/_security_ffi.py
# Description: FFI bindings for Wave 5 zero-FN security prefilters, inverted-index
#              dedup/clustering, Aho-Corasick news/currency tags, emoji strip,
#              and markdown section scoring.
# ==============================================================================

from __future__ import annotations

from collections.abc import Sequence
import ctypes
from typing import Any, Optional

import monika.core.native._ffi_loader as _ffi_loader
from monika.core.native._ffi_loader import bind_fast_fn

_VP = ctypes.c_void_p
_SZ = ctypes.c_size_t
_I32 = ctypes.c_int32
_F64 = ctypes.c_double

CCY_BIT_NAMES: tuple[str, ...] = ("USD", "EUR", "GBP", "JPY", "AUD", "XAU", "XTI", "BTC")


def _pack_csr_utf8(items: Sequence[str]) -> tuple[bytes, Any, int, int]:
    """Pack UTF-8 strings into contiguous CSR bytes + size_t offsets array."""
    buf = bytearray()
    offsets = [0]
    for s in items:
        buf.extend(s.encode("utf-8", errors="replace"))
        offsets.append(len(buf))
    off_arr = (_SZ * (len(items) + 1))(*offsets)
    return bytes(buf), off_arr, len(buf), len(items)


def _u8_buf(data: bytes) -> tuple[Any, int]:
    if not data:
        return None, 0
    return (ctypes.c_uint8 * len(data)).from_buffer_copy(data), len(data)


def register_signatures(lib: Any) -> None:
    """Register ctypes signatures for Wave 5 security and text kernels."""
    if hasattr(lib, "monika_log_redact_needs_scan_utf8"):
        bind_fast_fn(lib, "monika_log_redact_needs_scan_utf8", _I32, (_VP, _SZ))
    if hasattr(lib, "monika_terminal_guard_needs_check_utf8"):
        bind_fast_fn(lib, "monika_terminal_guard_needs_check_utf8", _I32, (_VP, _SZ))
    if hasattr(lib, "monika_dedup_titles_utf8"):
        bind_fast_fn(lib, "monika_dedup_titles_utf8", _I32, (_VP, _SZ, _VP, _SZ, _F64, _VP, _SZ))
    if hasattr(lib, "monika_cluster_lessons_utf8"):
        bind_fast_fn(lib, "monika_cluster_lessons_utf8", _I32, (_VP, _SZ, _VP, _SZ, _F64, _VP, _SZ))
    if hasattr(lib, "monika_currency_tags_utf8"):
        bind_fast_fn(lib, "monika_currency_tags_utf8", _I32, (_VP, _SZ, _VP))
    if hasattr(lib, "monika_keyword_classify_batch_utf8"):
        bind_fast_fn(
            lib,
            "monika_keyword_classify_batch_utf8",
            _I32,
            (_VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _VP, _SZ),
        )
    if hasattr(lib, "monika_strip_unicode_emojis_utf8"):
        bind_fast_fn(lib, "monika_strip_unicode_emojis_utf8", _I32, (_VP, _SZ, _VP, _SZ, _VP))
    if hasattr(lib, "monika_score_sections_utf8"):
        bind_fast_fn(
            lib,
            "monika_score_sections_utf8",
            _I32,
            (_VP, _SZ, _VP, _SZ, _VP, _VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _SZ),
        )


def log_redact_needs_scan_utf8(text: str) -> Optional[bool]:
    """Return False if guaranteed clean of static redaction regexes, True if candidate, None on fallback."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_log_redact_needs_scan_utf8"):
        return None
    raw = text.encode("utf-8", errors="replace")
    buf, n = _u8_buf(raw)
    fn = bind_fast_fn(lib, "monika_log_redact_needs_scan_utf8", _I32, (_VP, _SZ))
    rc = int(fn(buf, n))
    if rc < 0:
        return None
    return rc == 1


def terminal_guard_needs_check_utf8(cmd: str) -> Optional[bool]:
    """Return False if guaranteed clean of hardline blocklist triggers, True if candidate, None on fallback."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_terminal_guard_needs_check_utf8"):
        return None
    raw = cmd.encode("utf-8", errors="replace")
    buf, n = _u8_buf(raw)
    fn = bind_fast_fn(lib, "monika_terminal_guard_needs_check_utf8", _I32, (_VP, _SZ))
    rc = int(fn(buf, n))
    if rc < 0:
        return None
    return rc == 1


def dedup_titles_utf8(titles: Sequence[str], threshold: float = 0.78) -> Optional[list[bool]]:
    """Inverted-index polarity-aware title deduplication returning keep mask."""
    n = len(titles)
    if n == 0:
        return []
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_dedup_titles_utf8"):
        return None
    raw, offs, total, _ = _pack_csr_utf8(titles)
    buf, _ = _u8_buf(raw)
    out = (ctypes.c_uint8 * n)()
    fn = bind_fast_fn(lib, "monika_dedup_titles_utf8", _I32, (_VP, _SZ, _VP, _SZ, _F64, _VP, _SZ))
    rc = int(fn(buf, total, offs, n, float(threshold), out, n))
    if rc != 0:
        return None
    return [bool(out[i]) for i in range(n)]


def cluster_lessons_utf8(texts: Sequence[str], threshold: float = 0.6) -> Optional[list[int]]:
    """Cluster lessons using Overlap/Simpson mean similarity across all cluster members."""
    n = len(texts)
    if n == 0:
        return []
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_cluster_lessons_utf8"):
        return None
    raw, offs, total, _ = _pack_csr_utf8(texts)
    buf, _ = _u8_buf(raw)
    out = (_I32 * n)()
    fn = bind_fast_fn(lib, "monika_cluster_lessons_utf8", _I32, (_VP, _SZ, _VP, _SZ, _F64, _VP, _SZ))
    rc = int(fn(buf, total, offs, n, float(threshold), out, n))
    if rc != 0:
        return None
    return [int(out[i]) for i in range(n)]


def currency_tags_utf8(text: str) -> Optional[list[str]]:
    """Extract canonical currency/asset tags using single-pass Aho-Corasick automaton."""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_currency_tags_utf8"):
        return None
    raw = text.encode("utf-8", errors="replace")
    buf, n = _u8_buf(raw)
    out_mask = ctypes.c_uint32(0)
    fn = bind_fast_fn(lib, "monika_currency_tags_utf8", _I32, (_VP, _SZ, _VP))
    rc = int(fn(buf, n, ctypes.addressof(out_mask)))
    if rc != 0:
        return None
    mask = int(out_mask.value)
    return [name for bit, name in enumerate(CCY_BIT_NAMES) if mask & (1 << bit)]


def keyword_classify_batch_utf8(
    texts: Sequence[str],
    shock_keywords: Sequence[str],
    high_keywords: Sequence[str],
) -> Optional[tuple[list[int], list[list[str]]]]:
    """Batch-classify news impact (0=LOW, 1=MEDIUM, 2=HIGH) and currency tags via Aho-Corasick."""
    n = len(texts)
    if n == 0:
        return [], []
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_keyword_classify_batch_utf8"):
        return None
    i_raw, i_off, i_tot, _ = _pack_csr_utf8(texts)
    s_raw, s_off, s_tot, n_s = _pack_csr_utf8(shock_keywords)
    h_raw, h_off, h_tot, n_h = _pack_csr_utf8(high_keywords)
    i_buf, _ = _u8_buf(i_raw)
    s_buf, _ = _u8_buf(s_raw)
    h_buf, _ = _u8_buf(h_raw)
    out_imp = (ctypes.c_uint8 * n)()
    out_ccy = (ctypes.c_uint32 * n)()
    fn = bind_fast_fn(
        lib,
        "monika_keyword_classify_batch_utf8",
        _I32,
        (_VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _VP, _SZ),
    )
    rc = int(fn(i_buf, i_tot, i_off, n, s_buf, s_tot, s_off, n_s, h_buf, h_tot, h_off, n_h, out_imp, out_ccy, n))
    if rc != 0:
        return None
    impacts = [int(out_imp[i]) for i in range(n)]
    tags = [[name for bit, name in enumerate(CCY_BIT_NAMES) if int(out_ccy[i]) & (1 << bit)] for i in range(n)]
    return impacts, tags


def strip_unicode_emojis_utf8(text: str) -> Optional[str]:
    """Strip ONLY the 16 Unicode emoji ranges matching EMOJI_PATTERN."""
    if not text:
        return ""
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_strip_unicode_emojis_utf8"):
        return None
    raw = text.encode("utf-8", errors="replace")
    buf, in_len = _u8_buf(raw)
    out_buf = (ctypes.c_uint8 * in_len)()
    written = _SZ(0)
    fn = bind_fast_fn(lib, "monika_strip_unicode_emojis_utf8", _I32, (_VP, _SZ, _VP, _SZ, _VP))
    rc = int(fn(buf, in_len, out_buf, in_len, ctypes.addressof(written)))
    if rc != 0:
        return None
    return bytes(out_buf[: int(written.value)]).decode("utf-8")


def score_sections_utf8(
    rel_path_low: str,
    headings_low: Sequence[str],
    bodies_low: Sequence[str],
    terms_low: Sequence[str],
) -> Optional[list[float]]:
    """Score pre-lowercased markdown sections matching `doc_index_tool.py`."""
    n = len(headings_low)
    if n == 0 or len(bodies_low) != n:
        return [] if n == 0 else None
    lib = _ffi_loader._load_library()
    if lib is None or not hasattr(lib, "monika_score_sections_utf8"):
        return None
    p_raw = rel_path_low.encode("utf-8", errors="replace")
    p_buf, p_len = _u8_buf(p_raw)
    h_raw, h_off, h_tot, _ = _pack_csr_utf8(headings_low)
    b_raw, b_off, b_tot, _ = _pack_csr_utf8(bodies_low)
    t_raw, t_off, t_tot, n_t = _pack_csr_utf8(terms_low)
    h_buf, _ = _u8_buf(h_raw)
    b_buf, _ = _u8_buf(b_raw)
    t_buf, _ = _u8_buf(t_raw)
    out = (_F64 * n)()
    fn = bind_fast_fn(
        lib,
        "monika_score_sections_utf8",
        _I32,
        (_VP, _SZ, _VP, _SZ, _VP, _VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _SZ, _VP, _SZ),
    )
    rc = int(fn(p_buf, p_len, h_buf, h_tot, h_off, b_buf, b_tot, b_off, n, t_buf, t_tot, t_off, n_t, out, n))
    if rc != 0:
        return None
    return [float(out[i]) for i in range(n)]


_ffi_loader.register_signature_binder(register_signatures)

__all__ = [
    "CCY_BIT_NAMES",
    "cluster_lessons_utf8",
    "currency_tags_utf8",
    "dedup_titles_utf8",
    "keyword_classify_batch_utf8",
    "log_redact_needs_scan_utf8",
    "register_signatures",
    "score_sections_utf8",
    "strip_unicode_emojis_utf8",
    "terminal_guard_needs_check_utf8",
]
